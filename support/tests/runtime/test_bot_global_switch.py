"""Global BOT authority, tested offline without account credentials or Telegram."""
from __future__ import annotations

import time
import threading
from types import SimpleNamespace

import pytest

from support.tests.execution.test_execution_regressions import FakeBroker, service_at
from support.tests.integration.test_business_flow_safety_regressions import headless_app, tick
from viking_v2.models import OrderIntent, StrategyDecision
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.services.runtime import RuntimeConfig


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("side,source,reason", [
    ("BUY", "BOT", "BUY_SIGNAL"),
    ("SELL", "BOT", "STOP_LOSS"),
    ("SELL", "EM", "STOP_LOSS"),
    ("SELL", "EM", "TAKE_PROFIT"),
    ("SELL", "EM", "INDICATOR_EXIT"),
    ("SELL", "EM", "NORMAL_PROTECTION"),
    ("SELL", "EM", "DYNAMIC_PROTECTION"),
])
@pytest.mark.parametrize("on", [False, True])
def test_global_switch_covers_both_books_and_all_automatic_exits(tmp_path, mode, side, source, reason, on):
    broker = FakeBroker(positions=[{"symbol": "FPT", "quantity": 100, "tradeQuantity": 100}])
    service, queue, _ = service_at(tmp_path, broker, bot_orders_allowed_provider=lambda _mode: on,
        sell_decision_provider=lambda *_args: {"action": "SELL", "event": reason})
    intent = queue.add(OrderIntent.create("FPT", side, 100, "MARKET", source=source,
        reason=reason, execution_mode=mode))
    service.process_due(phase="OPEN", execution_mode=mode)
    assert len(broker.sent) == int(on)
    assert queue.get(intent.id).status == ("WORKING" if on else "CANCELLED")


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_manual_orders_remain_authorized_while_global_bot_off(tmp_path, mode, side):
    broker = FakeBroker(positions=[{"symbol": "FPT", "quantity": 100, "tradeQuantity": 100}])
    service, queue, _ = service_at(tmp_path, broker, bot_orders_allowed_provider=lambda _mode: False)
    intent = queue.add(OrderIntent.create("FPT", side, 100, "MARKET", source="MANUAL", execution_mode=mode))
    service.process_due(phase="OPEN", execution_mode=mode, allow_bot_orders=False, allow_bot_buys=False)
    assert [item.id for item in broker.sent] == [intent.id]


@pytest.mark.parametrize("status", ["PENDING", "WAITING_TOKEN", "WAITING_SETTLEMENT", "PAUSED", "SENDING"])
def test_off_cancels_unsent_exits_including_local_partial_remainder(tmp_path, status):
    broker = FakeBroker()
    service, queue, _ = service_at(tmp_path, broker)
    intent = queue.add(OrderIntent.create("FPT", "SELL", 200, "MARKET", source="EM"))
    queue._update(intent.id, status=status, filled_quantity=100, remaining_quantity=100,
        settlement_waited=True, details={"claim_protocol": "durable-v1"})
    cancelled, managed = service.cancel_unsubmitted_bot_orders("PAPER")
    assert [item.id for item in cancelled] == [intent.id] and managed == []
    saved = queue.get(intent.id)
    assert saved.status == "CANCELLED" and saved.filled_quantity == 100
    assert not broker.sent


@pytest.mark.parametrize("status", ["WORKING", "PARTIAL", "UNKNOWN", "SENDING", "CANCEL_PENDING", "REPLACE_PENDING"])
def test_off_preserves_broker_orders_and_fill_reconciliation(tmp_path, status):
    broker = FakeBroker()
    service, queue, trades = service_at(tmp_path, broker)
    intent = queue.add(OrderIntent.create("FPT", "SELL", 100, "MARKET", source="EM", execution_mode="REAL"))
    queue._update(intent.id, status=status, handed_off_at=time.time(), broker_order_id="AUDIT-1", working_quantity=100)
    cancelled, managed = service.cancel_unsubmitted_bot_orders("REAL")
    assert cancelled == [] and [item.id for item in managed] == [intent.id]
    assert queue.get(intent.id).status == status and not broker.sent
    trades.create("FPT", "REAL", trade_id="T1")
    trades.record_buy_fill("T1", 100, 100)
    queue._update(intent.id, trade_id="T1")
    broker.orders = [{"id": "AUDIT-1", "orderStatus": "Filled", "fillQuantity": 100, "averagePrice": 100_000}]
    service.reconcile_working("REAL")
    assert queue.get(intent.id).status == "FILLED" and trades.get("T1").open_quantity == 0
    assert not broker.sent


@pytest.mark.parametrize("toggle_at", ["snapshot", "quote", "decision", "batch"])
def test_off_during_slow_call_or_batch_blocks_next_handoff(tmp_path, toggle_at):
    on = [True]
    broker = FakeBroker(positions=[{"symbol": "FPT", "quantity": 200, "tradeQuantity": 200}])
    calls = {"quote": 0, "decision": 0}

    def quote(_symbol):
        calls["quote"] += 1
        if toggle_at == "quote" and calls["quote"] == 2:
            on[0] = False
        return tick("FPT", 100)

    def decision(*_args):
        calls["decision"] += 1
        # RECHECK runs at eligibility and again at durable hand-off.
        if toggle_at == "decision" and calls["decision"] == 2:
            on[0] = False
        return {"action": "SELL", "event": "STOP_LOSS"}

    service, queue, _ = service_at(tmp_path, broker, bot_orders_allowed_provider=lambda _mode: on[0],
        sell_decision_provider=decision, quote_provider=quote)
    original_positions = broker.get_positions
    def positions(**kwargs):
        if toggle_at == "snapshot":
            on[0] = False
        return original_positions(**kwargs)
    broker.get_positions = positions
    original_place = broker.place_order
    def place(intent):
        result = original_place(intent)
        if toggle_at == "batch":
            on[0] = False
        return result
    broker.place_order = place
    first = queue.add(OrderIntent.create("FPT", "SELL", 100, "MARKET", source="EM",
        reason="STOP_LOSS", execution_mode="REAL"))
    second = queue.add(OrderIntent.create("VIX", "BUY", 100, "MARKET", source="BOT", execution_mode="REAL"))
    service.process_due(phase="OPEN", execution_mode="REAL", allow_bot_orders=True)
    assert len(broker.sent) == (1 if toggle_at == "batch" else 0)
    assert queue.get(second.id).status == "CANCELLED"
    assert queue.get(first.id).status == ("WORKING" if toggle_at == "batch" else "CANCELLED")


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_off_prevents_management_sell_from_stale_daemon_snapshot(tmp_path, mode):
    app = headless_app(tmp_path, balance={}, positions=[], symbols=["FPT"])
    app.bridge = SimpleNamespace(read_config=lambda: SimpleNamespace(bot_enabled=False, paper_mode=(mode == "PAPER")))
    app.snapshots[mode] = ({}, [], [])
    planned, recorded = [], []
    app._plan_rule_decision = lambda *args, **kwargs: planned.append(args)
    app._record_signal_decision = lambda decision, *args: recorded.append(decision)
    decision = StrategyDecision("SELL", "FPT", "STOP_LOSS", event="STOP_LOSS", scope="POSITION_MANAGEMENT",
        details={"updated_at": time.time(), "execution_mode": mode})
    app._consume_book_decisions({"bot_enabled": True, "decisions": {"FPT": decision.to_dict()},
        "ticks": {"FPT": tick()}}, "RUNNING", mode, True)
    assert not planned and not app.queue.list_all()
    assert len(recorded) == 1 and recorded[0].reason == "BOT_OFF"


def test_restart_with_off_does_not_replay_old_exit_when_reenabled(tmp_path):
    broker = FakeBroker()
    service, queue, _ = service_at(tmp_path, broker, bot_orders_allowed_provider=lambda _mode: False)
    intent = queue.add(OrderIntent.create("FPT", "SELL", 100, "MARKET", source="EM"))
    queue.recover_claims()
    service.process_due(phase="CLOSED", execution_mode="PAPER")
    assert queue.get(intent.id).status == "CANCELLED"
    service.bot_orders_allowed_provider = lambda _mode: True
    service.process_due(phase="OPEN", execution_mode="PAPER")
    assert not broker.sent


def test_manual_sell_pause_does_not_disable_automatic_exits(tmp_path):
    broker = FakeBroker(positions=[{"symbol": "FPT", "quantity": 100, "tradeQuantity": 100}])
    service, queue, _ = service_at(tmp_path, broker, bot_orders_allowed_provider=lambda _mode: True,
        sell_decision_provider=lambda *_args: {"action": "SELL", "event": "STOP_LOSS"})
    queue.add(OrderIntent.create("FPT", "SELL", 100, "MARKET", source="EM", reason="STOP_LOSS"))
    buy = queue.add(OrderIntent.create("VIX", "BUY", 100, "MARKET", source="BOT"))
    service.process_due(phase="OPEN", execution_mode="PAPER", allow_bot_buys=False)
    assert [item.side for item in broker.sent] == ["SELL"]
    assert queue.get(buy.id).status == "CANCELLED"


def test_unreadable_global_switch_cannot_authorize_an_order(tmp_path):
    def unavailable(_mode):
        raise OSError("runtime unavailable")
    broker = FakeBroker()
    service, queue, _ = service_at(tmp_path, broker, bot_orders_allowed_provider=unavailable)
    intent = service.submit(OrderIntent.create("FPT", "SELL", 100, "MARKET", source="EM"), phase="OPEN")
    assert intent.status == "CANCELLED" and not broker.sent


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_queue_claim_cannot_bypass_off_with_automatic_sell(tmp_path, mode):
    _service, queue, _trades = service_at(tmp_path, FakeBroker())
    auto = queue.add(OrderIntent.create("FPT", "SELL", 100, "MARKET", source="EM", execution_mode=mode))
    manual = queue.add(OrderIntent.create("VIX", "BUY", 100, "MARKET", execution_mode=mode))
    assert [item.id for item in queue.claim_due(phase="OPEN", execution_mode=mode,
        token_ready=True, allow_bot_orders=False)] == [manual.id]
    assert queue.get(auto.id).status == "CANCELLED"


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_rule_planning_rechecks_live_switch_before_creating_order(tmp_path, side):
    app = headless_app(tmp_path, balance={}, positions=[], symbols=["FPT"])
    app.bridge = SimpleNamespace(read_config=lambda: SimpleNamespace(bot_enabled=False))
    decision = StrategyDecision(side, "FPT", "SIGNAL")
    result = app._plan_rule_decision(decision, tick(), "REAL")
    assert result.reason == "BOT_OFF" and result.intent is None and not app.queue.list_all()


def test_button_off_cancels_both_books_but_preserves_manual_and_broker_orders(tmp_path):
    broker = FakeBroker()
    service, queue, _trades = service_at(tmp_path, broker)
    app = DashboardActionsMixin()
    runtime = [RuntimeConfig(["FPT"], False, True)]
    done = threading.Event()
    app.queue, app.execution = queue, service
    app.bridge = SimpleNamespace(read_config=lambda: runtime[0], write_config=lambda value: runtime.__setitem__(0, value))
    app._bot_enabled, app._bot_toggle_busy = True, False
    app._paint_bot = lambda enabled, **_kwargs: setattr(app, "_bot_enabled", enabled)
    app._log = lambda *_args: None
    def finish(callback):
        callback()
        done.set()
    app._post_ui = finish
    automatic = []
    for mode in ("REAL", "PAPER"):
        for side, source in (("BUY", "BOT"), ("SELL", "EM")):
            automatic.append(queue.add(OrderIntent.create("FPT", side, 100, "MARKET", source=source, execution_mode=mode)))
    manual = queue.add(OrderIntent.create("FPT", "SELL", 100, "MARKET", source="MANUAL"))
    sent = queue.add(OrderIntent.create("FPT", "SELL", 100, "MARKET", source="EM"))
    queue._update(sent.id, status="UNKNOWN", handed_off_at=time.time())
    app._toggle_bot()
    assert done.wait(5), "toggle worker did not finish"
    assert not runtime[0].bot_enabled and not app._bot_enabled
    assert all(queue.get(item.id).status == "CANCELLED" for item in automatic)
    assert queue.get(manual.id).status == "PENDING" and queue.get(sent.id).status == "UNKNOWN"
    assert not broker.sent


def test_mode_edit_cannot_overwrite_concurrent_off_with_old_on(tmp_path, monkeypatch):
    from viking_v2.dashboard import actions
    broker = FakeBroker()
    service, queue, _trades = service_at(tmp_path, broker)
    runtime = [RuntimeConfig(["FPT"], False, True)]
    edit_read, release_edit, toggle_started, finished = (threading.Event() for _ in range(4))
    errors = []
    app = DashboardActionsMixin()
    app.queue, app.execution = queue, service
    app.settings, app.account_id = SimpleNamespace(paper_mode=False), "OFFLINE"
    app._bot_enabled, app._bot_toggle_busy = True, False
    app._paint_bot = lambda enabled, **_kwargs: setattr(app, "_bot_enabled", enabled)
    app._log = lambda *_args: None
    app._paint_account = app._sync_default_sl = lambda **_kwargs: None
    monkeypatch.setattr(actions, "save_settings", lambda *_args: None)

    def read():
        value = runtime[0]
        if threading.current_thread().name == "offline-mode-edit":
            edit_read.set()
            assert release_edit.wait(5)
        return value

    def write(value):
        runtime[0] = value

    def paint(enabled, **_kwargs):
        app._bot_enabled = enabled
        if not enabled:
            toggle_started.set()

    def post(callback):
        callback()
        finished.set()

    app.bridge = SimpleNamespace(read_config=read, write_config=write)
    app._paint_bot, app._post_ui = paint, post
    def edit():
        try:
            app._mode_changed("PAPER")
        except Exception as exc:
            errors.append(exc)
    worker = threading.Thread(target=edit, name="offline-mode-edit", daemon=True)
    worker.start()
    assert edit_read.wait(5)
    app._toggle_bot()
    assert toggle_started.wait(5)
    release_edit.set()
    worker.join(5)
    assert finished.wait(5) and not worker.is_alive() and not errors
    assert runtime[0].paper_mode and not runtime[0].bot_enabled


@pytest.mark.parametrize("requested_on", [False, True])
def test_failed_toggle_keeps_local_gate_off_despite_stale_on_status(requested_on):
    app = DashboardActionsMixin()
    app._bot_enabled, app._bot_toggle_busy = True, True
    app.bot_button = SimpleNamespace(configure=lambda **_kwargs: None)
    app._log = lambda *_args: None
    app._finish_bot_toggle(requested_on, "offline simulated write failure")
    assert not app._bot_enabled and not app._bot_toggle_busy
    app._paint_bot(True)  # A stale daemon snapshot cannot rearm the failed OFF.
    assert not app._bot_enabled
