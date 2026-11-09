"""Related regression cases; fixtures and assertions are preserved."""
from copy import deepcopy
from types import SimpleNamespace
import pytest
from support.tests.telegram.test_telegram_buy_lost import subject
from viking_v2.models import OrderIntent, TradeCycle
from viking_v2.services.position_notifications import closed_sale_context
from datetime import datetime
from support.tests.signals.test_strategy_planner import _planner
from support.tests.telegram.helpers import TELEGRAM_START
from viking_v2.connections.telegram import SignalTelegramService
from viking_v2.models import BrokerOrderResult, StrategyDecision
from viking_v2.services.position_notifications import order_fill_price
from viking_v2.trading.market import VN_TZ
from viking_v2.trading.orders import OrderQueue
from viking_v2.rules.state import RuleStateStore
from viking_v2.connections.telegram import TelegramMessageUnavailable


# telegram closed quantities
def holding(mode="REAL"):
    cycle = TradeCycle("T1", "HDB", execution_mode=mode, em_modes=["NORMAL", "IND_EXIT"])
    cycle.record_buy_fill(600, 22.65)
    cycle.record_sell_fill(200, 23.15)
    return cycle


def last_sale(mode="REAL", **changes):
    return OrderIntent(**dict(id="SELL", symbol="HDB", side="SELL", quantity=400, order_type="MARKET",
                              execution_mode=mode, trade_id="T1", filled_quantity=400,
                              broker_filled_quantity=400, broker_notional_logged=8_820_000,
                              reason="INDICATOR_EXIT", **changes))


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_closed_shows_600_bought_200_previously_sold_and_400_last_without_rewriting_ledger(subject, mode):
    app, client = subject
    cycle = holding(mode)
    cycle.record_sell_fill(400, 22.05)
    intent = last_sale(mode)
    before = cycle.to_dict(), intent.to_dict()
    context = closed_sale_context(cycle, intent)
    assert context == dict(quantity=400, previous_quantity=200, price=22.05, previous_price=23.15)
    assert app.telegram.notify_closed(cycle=cycle, reason=intent.reason, closing_sale=context)
    text, = client.sent
    assert "MUA BQ 22,650đ" in text
    assert "TRƯỚC 200 CP @23,150đ" in text
    assert "CUỐI 400 CP @22,050đ" in text
    assert "ĐÓNG 600/600 CP" in text
    assert "BÁN BQ 22,417đ" in text
    assert "Bán: 600 CP @" not in text
    if mode == "REAL":
        assert "PHÍ CHỜ DNSE" in text and "PNL -140,000đ" in text
        assert "ròng" not in text
    assert (cycle.to_dict(), intent.to_dict()) == before


def test_same_last_request_partial_fills_and_reissues_are_aggregated_without_double_counting():
    cycle = holding()
    cycle.record_sell_fill(100, 22.1)
    cycle.record_sell_fill(300, 22.0)
    intent = last_sale()
    intent.broker_order_id = "FINAL"
    intent.broker_filled_quantity, intent.broker_notional_logged = 300, 6_600_000
    intent.details["broker_progress"] = {"PREVIOUS": dict(filled=100, notional=2_210_000)}
    before = deepcopy(intent.to_dict())
    summary = closed_sale_context(cycle, intent)
    assert summary == dict(quantity=400, previous_quantity=200, price=22.025, previous_price=23.15)
    intent.details["broker_progress"]["FINAL"] = dict(filled=300, notional=6_600_000)
    assert closed_sale_context(cycle, intent) == summary
    assert before["details"]["broker_progress"] == {"PREVIOUS": dict(filled=100, notional=2_210_000)}


def test_buying_more_after_a_partial_sale_uses_lifetime_buy_average_in_closed(subject):
    app, client = subject
    cycle = holding()
    cycle.record_buy_fill(200, 22.0)
    cycle.record_sell_fill(600, 22.05)
    intent = last_sale()
    intent.quantity = intent.filled_quantity = intent.broker_filled_quantity = 600
    intent.broker_notional_logged = 13_230_000
    assert app.telegram.notify_closed(cycle=cycle, closing_sale=closed_sale_context(cycle, intent))
    text, = client.sent
    assert "MUA BQ 22,488đ" in text
    assert "CUỐI 600 CP @22,050đ" in text
    assert "ĐÓNG 800/800 CP" in text
    assert "-130,000đ (-0.72%)" in text


@pytest.mark.parametrize("change", [dict(side="BUY"), dict(symbol="CTS"), dict(execution_mode="PAPER"),
                                    dict(trade_id="OTHER"), dict(filled_quantity=0), dict(filled_quantity=700)])
def test_mismatched_request_cannot_supply_last_sale_quantities(change):
    cycle, intent = holding(), last_sale()
    cycle.record_sell_fill(400, 22.05)
    for key, value in change.items():
        setattr(intent, key, value)
    assert closed_sale_context(cycle, intent) == {}


@pytest.mark.parametrize("progress", [{"x": dict(filled="bad", notional=1)},
                                       {"x": dict(filled=400, notional=float("nan"))},
                                       {"x": dict(filled=400, notional=99_999_999)}])
def test_invalid_price_audit_does_not_erase_known_quantities_or_use_lifetime_average(progress):
    cycle, intent = holding(), last_sale()
    cycle.record_sell_fill(400, 22.05)
    intent.broker_filled_quantity, intent.broker_notional_logged = 0, 0
    intent.details["broker_progress"] = progress
    assert closed_sale_context(cycle, intent) == dict(quantity=400, previous_quantity=200)


def test_missing_legacy_context_and_partial_exit_never_invent_last_order(subject):
    app, client = subject
    cycle = holding()
    assert not app.telegram.notify_closed(cycle=cycle)
    cycle.record_sell_fill(400, 22.05)
    assert app.telegram.notify_closed(cycle=cycle)
    text, = client.sent
    assert "LẦN CUỐI: THIẾU DỮ LIỆU" in text
    assert "ĐÓNG 600/600 CP" in text
    assert "Bán lần này: 600" not in text


def test_outbox_persists_committed_last_sale_before_retry_and_deduplicates_closed(subject, monkeypatch):
    app, client = subject
    cycle = holding()
    cycle.record_sell_fill(400, 22.05)
    intent = last_sale()
    stale = OrderIntent.from_dict({**intent.to_dict(), "filled_quantity": 0,
                                  "broker_filled_quantity": 0, "broker_notional_logged": 0})
    app.queue = SimpleNamespace(get=lambda _: intent)
    app.rule_state.open_telegram_signal("HDB", "A", price=22.65, market_state="UPTREND",
                                        signal_id=cycle.id, stream="REAL")
    original_send = app.telegram.notify_closed
    app.telegram.notify_closed = lambda **_: False
    app._notify_bot_trade_event("CLOSED", cycle, stale)
    notice, = app.rule_state.pending_telegram_notices()
    assert notice["payload"]["closing_sale"]["quantity"] == 400
    # Retry uses the immutable display snapshot, even if the queue is unavailable.
    app.queue = None
    app.telegram.notify_closed = original_send
    from viking_v2.rules.state import RuleStateStore
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    monkeypatch.setattr("viking_v2.rules.state.time.time", lambda: notice["retry_at"] + 1)
    app._dispatch_telegram_notice(notice["id"], app.telegram)
    assert len(client.sent) == 1 and "CUỐI 400 CP @22,050đ" in client.sent[0]
    assert not app.rule_state.pending_telegram_notices()
    app._notify_bot_trade_event("CLOSED", cycle, stale)
    assert len(client.sent) == 1


# telegram order prices
OBSERVED = datetime(2026, 10, 16, 14, 5, 5, tzinfo=VN_TZ).timestamp()
MARKS = {"buy_ema_fast_period": 3, "buy_ema_slow_period": 6, "buy_ema_fast": 20.5036,
         "buy_ema_slow": 20.1521, "rsi_period": 14, "rsi": 55.11, "rsi_previous": 47.7}


def buy(mode="REAL", **changes):
    return OrderIntent(**{**dict(id="CTS-ID", symbol="CTS", side="BUY", quantity=300,
        order_type="MARKET", source="BOT", execution_mode=mode, status="WORKING", reason="ENTRY_BUY",
        broker_order_id="B1", details={"signal_price": 21.15, "reservation_price": 22.6,
            "order_signal": {"ema_enabled": True, "rsi_enabled": True, "indicators": dict(MARKS)}}), **changes})


def render(intent, **kwargs):
    messages = []
    service = SignalTelegramService(SimpleNamespace(send_message=lambda _, text: messages.append(text)), chat_id="offline")
    before = deepcopy(intent.to_dict())
    assert service.notify_buy_progress(intent, observed_at=OBSERVED, **kwargs)
    assert intent.to_dict() == before
    return messages[0]


class EditableTelegram:
    """Telegram's send/edit contract with durable, per-chat message IDs."""
    token = "OFFLINE_BOT"

    def __init__(self):
        self.sent, self.edited, self.messages = [], [], {}
        self.failure = None

    def send_message(self, chat, text):
        if self.failure:
            raise self.failure
        message_id = len(self.sent) + 1
        self.sent.append(text)
        self.messages[(chat, message_id)] = text
        return {"message_id": message_id}

    def edit_message(self, chat, message_id, text):
        if self.failure:
            raise self.failure
        if (chat, message_id) not in self.messages:
            raise TelegramMessageUnavailable("deleted")
        self.messages[(chat, message_id)] = text
        self.edited.append((message_id, text))
        return {"message_id": message_id}


@pytest.fixture
def progress_subject(subject, monkeypatch):
    app, _ = subject
    clock = [TELEGRAM_START]
    monkeypatch.setattr("viking_v2.dashboard.actions.time.time", lambda: clock[0])
    client = EditableTelegram()
    app.telegram = SignalTelegramService(client, chat_id="offline")
    return app, client, clock


def progress_tick(app, clock, seconds=10):
    clock[0] += seconds
    app._retry_telegram_notices()


@pytest.mark.parametrize("symbol", ["CTS", "IDC", "MSN", "VPB", "QCG"])
@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_quick_order_sends_only_latest_final_for_every_symbol_and_book(progress_subject, symbol, mode, side):
    app, client, clock = progress_subject
    item = cts_sell(mode, status="PENDING", filled=0)
    item.symbol, item.side = symbol, side
    if side == "BUY":
        item.source, item.details["operator_armed_buy"] = "BOT", {"session_date": "2026-10-12"}
    for status, filled in [("PENDING", 0), ("WORKING", 0), ("PARTIAL", 50), ("FILLED", 100)]:
        item.status, item.filled_quantity, item.broker_filled_quantity = status, filled, filled
        item.remaining_quantity, item.broker_notional_logged = 100 - filled, filled * 21_550
        before = deepcopy(item.to_dict())
        app._notify_buy_order_progress(item)
        assert item.to_dict() == before
        clock[0] += 1
    assert len(client.sent) == 1 and f"{symbol} {mode} · {side}" in client.sent[0]
    assert "KHỚP ĐỦ" in client.sent[0] and "KHỚP 100/100 CP @21,550đ" in client.sent[0]
    progress_tick(app, clock, 100)
    assert len(client.sent) == 1 and app.rule_state.pending_telegram_notices() == []


def test_waiting_message_is_edited_across_days_and_restart_then_final_notifies(progress_subject):
    app, client, clock = progress_subject
    item = cts_sell(status="PENDING", filled=0)
    app._notify_buy_order_progress(item)
    progress_tick(app, clock, 9)
    assert not client.sent
    progress_tick(app, clock, 1)
    assert len(client.sent) == 1 and "CHỜ GỬI" in client.sent[0]
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    app.telegram = SignalTelegramService(client, chat_id="offline")
    clock[0] += 3 * 86400
    item.status = "WORKING"
    app._notify_buy_order_progress(item)
    progress_tick(app, clock)
    assert len(client.sent) == 1 and "ĐÃ GỬI" in client.messages[("offline", 1)]
    for filled in (20, 50, 80):
        item.status, item.filled_quantity, item.broker_filled_quantity = "PARTIAL", filled, filled
        item.remaining_quantity, item.broker_notional_logged = 100 - filled, filled * 21_550
        app._notify_buy_order_progress(item)
        clock[0] += 1
    progress_tick(app, clock)
    assert len(client.sent) == 1 and "KHỚP 80/100 CP" in client.messages[("offline", 1)]
    item.status, item.filled_quantity, item.broker_filled_quantity = "FILLED", 100, 100
    item.remaining_quantity, item.broker_notional_logged = 0, 2_155_000
    app._notify_buy_order_progress(item)
    assert len(client.sent) == 2 and "KHỚP ĐỦ" in client.sent[1]
    assert "KHỚP ĐỦ" in client.messages[("offline", 1)]  # Old waiting text is retired.
    app._notify_buy_order_progress(item)
    assert len(client.sent) == 2


@pytest.mark.parametrize("status", ["CANCELLED", "EXPIRED", "REJECTED", "FAILED", "UNKNOWN", "WAITING_TOKEN", "PAUSED"])
def test_attention_and_terminal_states_bypass_delay_and_status_cooldown(progress_subject, status):
    app, client, clock = progress_subject
    app.settings.telegram_cooldown_minutes["sell_queued"] = 30
    item = cts_sell(status="WORKING", filled=0)
    app._notify_buy_order_progress(item)
    progress_tick(app, clock)
    item.status, item.result = status, "offline reason"
    app._notify_buy_order_progress(item)
    assert len(client.sent) == 2 and app.telegram._order_status(status) in client.sent[-1]


def test_edit_timeout_retries_same_message_and_deleted_message_is_replaced_once(progress_subject):
    app, client, clock = progress_subject
    item = cts_sell(status="WORKING", filled=0)
    app._notify_buy_order_progress(item)
    progress_tick(app, clock)
    item.status, item.filled_quantity = "PARTIAL", 50
    item.broker_filled_quantity, item.broker_notional_logged = 50, 1_077_500
    app._notify_buy_order_progress(item)
    client.failure = TimeoutError("offline")
    progress_tick(app, clock)
    assert len(client.sent) == 1 and len(app.rule_state.pending_telegram_notices()) == 1
    client.failure = None
    progress_tick(app, clock, 60)
    assert len(client.sent) == 1 and "KHỚP 50/100" in client.messages[("offline", 1)]
    client.messages.clear()
    item.filled_quantity, item.broker_filled_quantity, item.broker_notional_logged = 80, 80, 1_724_000
    app._notify_buy_order_progress(item)
    progress_tick(app, clock)
    assert len(client.sent) == 2 and "KHỚP 80/100" in client.sent[-1]
    app._notify_buy_order_progress(item)
    progress_tick(app, clock, 100)
    assert len(client.sent) == 2


def test_old_lease_cannot_send_after_a_newer_final_snapshot(progress_subject, monkeypatch):
    app, client, clock = progress_subject
    jobs = []
    class ParkedThread:
        def __init__(self, *, target, kwargs, daemon):
            jobs.append(lambda: target(**kwargs))
        def start(self):
            pass
    monkeypatch.setattr("viking_v2.dashboard.actions.threading.Thread", ParkedThread)
    item = cts_sell(status="WORKING", filled=0)
    app._notify_buy_order_progress(item)
    progress_tick(app, clock)
    assert len(jobs) == 1
    app._notify_buy_order_progress(cts_sell())
    jobs.pop(0)()
    assert not client.sent and len(jobs) == 1
    jobs.pop(0)()
    assert len(client.sent) == 1 and "KHỚP ĐỦ" in client.sent[0]
    assert not app.rule_state.pending_telegram_notices()


def test_request_results_stay_separate_for_same_symbol_book_and_other_destination(progress_subject):
    app, client, clock = progress_subject
    for mode in ("REAL", "PAPER"):
        for order_id in ("A", "B"):
            item = cts_sell(mode, status="WORKING", filled=0)
            item.id = order_id
            app._notify_buy_order_progress(item)
    progress_tick(app, clock)
    assert len(client.sent) == 4
    app.rule_state.configure_telegram_delivery(True, "other", replay_missed=True)
    app.telegram = SignalTelegramService(client, chat_id="other")
    item = cts_sell(status="PARTIAL", filled=50)
    item.id = "A"
    app._notify_buy_order_progress(item)
    progress_tick(app, clock)
    assert len(client.sent) == 5 and not client.edited


@pytest.mark.parametrize("wait_first", [False, True])
@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_final_sell_and_closed_position_share_one_result_with_pnl(progress_subject, wait_first, mode):
    app, client, clock = progress_subject
    cycle = TradeCycle("c41c1e1c", "CTS", execution_mode=mode)
    cycle.record_buy_fill(300, 21.15)
    cycle.record_sell_fill(200, 21.8)
    item = cts_sell(mode, status="WORKING", filled=0)
    app.trade_state = SimpleNamespace(get=lambda _: cycle)
    app._notify_buy_order_progress(item)
    if wait_first:
        progress_tick(app, clock)
    cycle.record_sell_fill(100, 21.55)
    item = cts_sell(mode)
    app.queue = SimpleNamespace(get=lambda _: item)
    app._notify_bot_trade_event("CLOSED", cycle, item)
    app._notify_buy_order_progress(item)
    app._notify_bot_trade_event("CLOSED", cycle, item)
    app._notify_buy_order_progress(item)
    progress_tick(app, clock, 86400)
    assert len(client.sent) == 1 + wait_first
    assert "ĐÓNG 300/300 CP" in client.sent[-1] and "PNL +170,000đ" in client.sent[-1]
    assert "CUỐI 100 CP @21,550đ" in client.sent[-1]
    assert "SELL #88d76c40" in client.sent[-1]
    assert "KHỚP ĐỦ" not in client.sent[-1]
    assert not app.rule_state.pending_telegram_notices()
    if wait_first:
        assert "ĐÓNG 300/300 CP" in client.messages[("offline", 1)]


def test_result_arriving_during_transport_is_delivered_after_old_lease_releases(progress_subject):
    app, client, clock = progress_subject
    send = client.send_message
    def acknowledge_after_fill(chat, text):
        client.send_message = send
        app._notify_buy_order_progress(cts_sell())
        return send(chat, text)
    client.send_message = acknowledge_after_fill
    app._notify_buy_order_progress(cts_sell(status="WORKING", filled=0))
    progress_tick(app, clock)
    assert len(client.sent) == 2 and "KHỚP ĐỦ" in client.sent[-1]
    assert not app.rule_state.pending_telegram_notices()


def test_failed_waiting_delivery_does_not_hold_back_cancellation_or_replay_old_text(progress_subject):
    app, client, clock = progress_subject
    client.failure = TimeoutError("offline")
    app._notify_buy_order_progress(cts_sell(status="WORKING", filled=0))
    progress_tick(app, clock)
    assert len(app.rule_state.pending_telegram_notices()) == 1
    client.failure = None
    item = cts_sell(status="CANCELLED", filled=50)
    app._notify_buy_order_progress(item)
    assert len(client.sent) == 1 and "ĐÃ HỦY" in client.sent[-1]
    assert "KHỚP 50/100 CP" in client.sent[-1] and "KHÔNG KHỚP 50 CP" in client.sent[-1]
    progress_tick(app, clock, 100)
    assert not app.rule_state.pending_telegram_notices() and len(client.sent) == 1


@pytest.mark.parametrize("event", ["NORMAL_PROTECTION", "DYNAMIC_PROTECTION", "STOP_LOSS", "TAKE_PROFIT", "INDICATOR_EXIT"])
def test_rule_observation_and_broker_progress_do_not_double_report_same_sell(progress_subject, event):
    app, client, clock = progress_subject
    item = cts_sell(status="WORKING", filled=0)
    item.reason = event
    decision = StrategyDecision("SELL", "CTS", event, event=event)
    app._notify_rule_signal("CTS", decision, {"price": 21.55}, execution_mode="REAL", order_intent=item)
    app._notify_buy_order_progress(item)
    progress_tick(app, clock)
    assert len(client.sent) == 1 and "ĐÃ GỬI" in client.sent[-1]


def test_pending_clock_survives_restart_and_many_observations_without_sliding(progress_subject):
    app, client, clock = progress_subject
    app._notify_buy_order_progress(cts_sell(status="PENDING", filled=0))
    clock[0] += 5
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    app._notify_buy_order_progress(cts_sell(status="WORKING", filled=0))
    progress_tick(app, clock, 5)
    assert len(client.sent) == 1 and "ĐÃ GỬI" in client.sent[0]


def test_changing_bot_in_same_chat_does_not_edit_other_bots_message(progress_subject):
    app, client, clock = progress_subject
    app._notify_buy_order_progress(cts_sell(status="WORKING", filled=0))
    progress_tick(app, clock)
    other = EditableTelegram()
    other.token = "OTHER_OFFLINE_BOT"
    app.telegram = SignalTelegramService(other, chat_id="offline")
    app._notify_buy_order_progress(cts_sell(status="PARTIAL", filled=50))
    progress_tick(app, clock)
    assert len(other.sent) == 1 and not client.edited and not other.edited


@pytest.mark.parametrize("replay", [False, True])
def test_waiting_message_receipt_respects_off_replay_boundary(progress_subject, replay):
    app, client, clock = progress_subject
    app.rule_state.configure_telegram_delivery(True, "offline", replay_missed=replay)
    app._notify_buy_order_progress(cts_sell(status="WORKING", filled=0))
    progress_tick(app, clock)
    clock[0] += 1
    app.rule_state.configure_telegram_delivery(False, "offline", replay_missed=replay)
    clock[0] += 1
    app.rule_state.configure_telegram_delivery(True, "offline", replay_missed=replay)
    app._notify_buy_order_progress(cts_sell(status="PARTIAL", filled=50))
    progress_tick(app, clock)
    assert len(client.sent) == (1 if replay else 2)
    assert bool(client.edited) is replay


@pytest.mark.parametrize("kind", ["SELL_REQUEST", "PROTECT_HIT"])
def test_upgrade_discards_duplicate_legacy_sell_notice_but_keeps_pure_alerts(progress_subject, kind):
    app, client, clock = progress_subject
    app._notify_buy_order_progress(cts_sell())
    identity = app.rule_state.queue_telegram_notice("LEGACY", "OLD", {
        "category": "sell_queued", "symbol": "CTS", "execution_mode": "REAL", "destination": "offline",
        "payload": {"notice_kind": kind, "order_id": "88d76c40"}})
    app._dispatch_telegram_notice(identity, app.telegram)
    assert len(client.sent) == 1 and not app.rule_state.pending_telegram_notices()


@pytest.mark.parametrize("already_delivered", [False, True])
def test_legacy_closed_summary_is_not_reannounced_after_upgrade(progress_subject, already_delivered):
    app, client, clock = progress_subject
    cycle = TradeCycle("c41c1e1c", "CTS", execution_mode="REAL")
    cycle.record_buy_fill(100, 21.15)
    cycle.record_sell_fill(100, 21.55)
    item = cts_sell()
    key = f"TELEGRAM|CLOSED|REAL|{cycle.id}|CTS"
    identity = app.rule_state.queue_telegram_notice(key, cycle.id, {
        "category": "closed", "symbol": "CTS", "execution_mode": "REAL", "destination": "offline",
        "payload": {"cycle": cycle.to_dict(), "reason": item.reason, "closing_sale": {"quantity": 100, "price": 21.55}}})
    if already_delivered:
        app._dispatch_telegram_notice(identity, app.telegram)
    app.trade_state = SimpleNamespace(get=lambda _: cycle)
    app.queue = SimpleNamespace(get=lambda _: item)
    app._notify_buy_order_progress(item)
    app._notify_bot_trade_event("CLOSED", cycle, item)
    app._retry_telegram_notices()
    assert len(client.sent) == 1 and "PNL +40,000đ" in client.sent[-1]


def test_two_live_sessions_of_buy_remainder_edit_one_waiting_message(progress_subject):
    app, client, clock = progress_subject
    item = buy(status="WORKING")
    app._notify_buy_order_progress(item)
    progress_tick(app, clock)
    item.status = "WAITING_REMAINDER"
    item.filled_quantity, item.broker_filled_quantity = 100, 100
    item.broker_notional_logged, item.remaining_quantity = 2_115_000, 200
    app._notify_buy_order_progress(item)
    progress_tick(app, clock)
    clock[0] += 86400
    item.status, item.attempt, item.broker_order_id = "WORKING", 2, "B2"
    item.details["broker_progress"] = {"B1": {"filled": 100, "notional": 2_115_000}}
    item.broker_filled_quantity, item.broker_notional_logged = 0, 0
    app._notify_buy_order_progress(item)
    progress_tick(app, clock)
    item.status, item.filled_quantity, item.remaining_quantity = "FILLED", 300, 0
    item.broker_filled_quantity, item.broker_notional_logged = 200, 4_240_000
    app._notify_buy_order_progress(item)
    assert len(client.sent) == 2 and "KHỚP 300/300 CP @21,183đ" in client.sent[-1]
    assert "CÒN 0 CP" in client.sent[-1] and len(client.edited) >= 2


@pytest.mark.parametrize("closed,sell", [(True, True), (True, False), (False, True), (False, False)])
def test_closed_and_sell_notification_switches_preserve_one_enabled_result(progress_subject, closed, sell):
    app, client, clock = progress_subject
    app.settings.telegram_notifications.update(closed=closed, sell_queued=sell)
    cycle = TradeCycle("c41c1e1c", "CTS", execution_mode="REAL")
    cycle.record_buy_fill(100, 21.15)
    cycle.record_sell_fill(100, 21.55)
    item = cts_sell()
    app.trade_state = SimpleNamespace(get=lambda _: cycle)
    app._notify_bot_trade_event("CLOSED", cycle, item)
    app._notify_buy_order_progress(item)
    assert len(client.sent) == int(closed or sell)
    if client.sent:
        assert ("ĐÓNG 100/100" if closed else "KHỚP ĐỦ") in client.sent[-1]


def test_final_delivery_is_committed_before_cosmetic_old_message_edit(progress_subject):
    app, client, clock = progress_subject
    app._notify_buy_order_progress(cts_sell(status="WORKING", filled=0))
    progress_tick(app, clock)
    def failed_cosmetic_edit(*_):
        assert not app.rule_state.pending_telegram_notices()
        raise TimeoutError("offline cosmetic edit")
    client.edit_message = failed_cosmetic_edit
    app._notify_buy_order_progress(cts_sell())
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    progress_tick(app, clock, 100)
    app._notify_buy_order_progress(cts_sell())
    assert len(client.sent) == 2 and not app.rule_state.pending_telegram_notices()


def test_partial_arriving_during_send_edits_status_without_inheriting_active_lease_backoff(progress_subject):
    app, client, clock = progress_subject
    send = client.send_message
    def partial_during_send(chat, text):
        client.send_message = send
        app._notify_buy_order_progress(cts_sell(status="PARTIAL", filled=50))
        return send(chat, text)
    client.send_message = partial_during_send
    app._notify_buy_order_progress(cts_sell(status="WORKING", filled=0))
    progress_tick(app, clock)
    assert len(client.sent) == 1 and "KHỚP 50/100" in client.messages[("offline", 1)]
    assert not app.rule_state.pending_telegram_notices()


def test_stale_queued_and_lower_fill_observations_cannot_replace_newer_status(progress_subject):
    app, client, clock = progress_subject
    app._notify_buy_order_progress(cts_sell(status="WORKING", filled=0))
    progress_tick(app, clock)
    app._notify_buy_order_progress(cts_sell(status="PENDING", filled=0))
    app._notify_buy_order_progress(cts_sell(status="PARTIAL", filled=80))
    app._notify_buy_order_progress(cts_sell(status="PARTIAL", filled=20))
    progress_tick(app, clock)
    assert len(client.sent) == 1 and "KHỚP 80/100" in client.messages[("offline", 1)]
    assert not app.rule_state.pending_telegram_notices()


def test_combined_closed_result_preserves_pnl_snapshot_through_retry_and_restart(progress_subject):
    app, client, clock = progress_subject
    cycle = TradeCycle("c41c1e1c", "CTS", execution_mode="REAL")
    cycle.record_buy_fill(100, 21.15)
    cycle.record_sell_fill(100, 21.55)
    item = cts_sell()
    app.trade_state = SimpleNamespace(get=lambda _: cycle)
    client.failure = TimeoutError("offline")
    app._notify_bot_trade_event("CLOSED", cycle, item)
    notice, = app.rule_state.pending_telegram_notices()
    assert notice["payload"]["closed_cycle"]["fees_paid"] == 0
    cycle.fees_paid = 99_999
    app._notify_bot_trade_event("CLOSED", cycle, item)
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    app.trade_state = None
    client.failure = None
    progress_tick(app, clock, 60)
    assert len(client.sent) == 1 and "PNL +40,000đ" in client.sent[0]
    assert "TẠM TÍNH" in client.sent[0] and "99,999" not in client.sent[0]


def test_late_earlier_child_cannot_be_mistaken_for_the_position_closing_sale(progress_subject):
    app, client, clock = progress_subject
    cycle = TradeCycle("c41c1e1c", "CTS", execution_mode="REAL")
    cycle.record_buy_fill(300, 21.15)
    cycle.record_sell_fill(100, 21.8)
    earlier = cts_sell(status="WORKING", filled=0)
    app._notify_buy_order_progress(earlier)
    cycle.record_sell_fill(200, 21.55)
    last = cts_sell()
    last.id, last.quantity, last.filled_quantity = "LAST", 200, 200
    last.broker_filled_quantity, last.broker_notional_logged = 200, 4_310_000
    app._notify_bot_trade_event("CLOSED", cycle, last)
    app.trade_state = SimpleNamespace(get=lambda _: cycle)
    app._notify_buy_order_progress(cts_sell())
    progress_tick(app, clock)
    assert len(client.sent) == 1 and "CUỐI 200 CP @21,550đ" in client.sent[0]
    assert "TRƯỚC 100 CP @21,800đ" in client.sent[0] and "SELL #LAST" in client.sent[0]
    assert not app.rule_state.pending_telegram_notices()


def test_filled_child_without_actual_close_event_never_invents_last_sale_context(progress_subject):
    app, client, clock = progress_subject
    cycle = TradeCycle("c41c1e1c", "CTS", execution_mode="REAL")
    cycle.record_buy_fill(300, 21.15)
    cycle.record_sell_fill(300, 21.55)
    app.trade_state = SimpleNamespace(get=lambda _: cycle)
    app._notify_buy_order_progress(cts_sell())
    assert len(client.sent) == 1 and "KHỚP ĐỦ" in client.sent[0] and "ĐÓNG 300" not in client.sent[0]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_waiting_notice_has_signal_reason_and_time_but_no_fictional_fill(mode):
    text = render(buy(mode))
    assert f"CTS {mode} · BUY" in text and "16/10 14:05:05" not in text
    assert "ĐÃ GỬI · CHỜ KHỚP" in text and "KHỚP 0/300 CP · CÒN 300 CP" in text
    assert "Giá tín hiệu 21,150đ" in text and "@21,150đ" not in text
    assert "22,600" not in text and "Giá khớp BQ" not in text
    assert len(text.splitlines()) == 2
    assert "#CTS-ID" in text
    assert "EMA3/6 20.504 > 20.152" in text and "RSI14 55.11 > 47.70" in text


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("filled,status", [(100, "PARTIAL"), (300, "FILLED")])
def test_confirmed_average_uses_accounted_notional_instead_of_signal_limit_or_reservation(mode, filled, status):
    intent = buy(mode, filled_quantity=filled, status=status, order_type="LO", limit_price=21.15)
    intent.details.update(broker_order_type="MTL", broker_progress={"B1": dict(filled=filled, notional=filled * 21_100)})
    text = render(intent)
    assert "LO 21,150đ" in text
    assert "@21,100đ" in text and f"KHỚP {filled}/300" in text
    assert "22,600" not in text


def test_reissued_orders_and_next_session_with_reused_broker_id_are_counted_once_each():
    intent = buy(filled_quantity=300, status="FILLED", broker_filled_quantity=100, broker_notional_logged=2_090_000)
    intent.details.update(buy_remainder_history=[{"broker_progress": {"B1": dict(filled=100, notional=2_110_000)}}],
                          broker_progress={"B0": dict(filled=100, notional=2_100_000)})
    assert order_fill_price(intent) == 21
    assert "@21,000đ" in render(intent)
    intent.details["broker_progress"]["B1"] = dict(filled=100, notional=2_090_000)
    assert order_fill_price(intent) == 21  # The same current POST fill is not added twice.


@pytest.mark.parametrize("progress", [None, {"B1": dict(filled=200, notional=4_220_000)},
    {"B1": dict(filled=300, notional=0)}, {"B1": dict(filled=300, notional=float("nan"))},
    {"B1": dict(filled=300, notional=float("inf"))}, {"B1": dict(filled="bad", notional=6_330_000)}])
def test_missing_or_incomplete_fill_evidence_never_uses_lo_as_fill_price(progress):
    intent = buy(filled_quantity=300, status="FILLED", order_type="LO", limit_price=21.15)
    if progress is not None:
        intent.details["broker_progress"] = progress
    assert order_fill_price(intent) is None
    assert "GIÁ CHỜ ĐỐI SOÁT" in render(intent)


def test_immediate_post_fill_is_available_before_any_get(tmp_path):
    queue = OrderQueue(tmp_path / "queue.json")
    intent = queue.add(buy())
    confirmed = queue.finish(intent, BrokerOrderResult(True, "Filled", order_id="B1", raw={
        "fillQuantity": 300, "averagePrice": 21_100, "price_unit": "VND"}))
    assert confirmed.status == "FILLED" and confirmed.filled_quantity == 300
    assert "@21,100đ" in render(confirmed)


def test_mtl_remaining_limit_is_separate_from_signal_and_average_fill():
    intent = buy(filled_quantity=100, status="PARTIAL", broker_filled_quantity=100,
                 broker_notional_logged=2_110_000)
    intent.details.update(broker_order_type="MTL", remainder_limit_price=21.2)
    text = render(intent)
    assert "MTL" in text and "LO DƯ 21,200đ" in text
    assert "@21,100đ" in text and "21,200đ" in text
    intent.details.pop("remainder_limit_price")
    assert "LO DƯ" not in render(intent)


def test_queued_buy_signal_evidence_is_frozen_until_a_digest_is_delivered():
    messages = []
    service = SignalTelegramService(SimpleNamespace(send_message=lambda _, text: messages.append(text)),
                                    chat_id="offline")
    info = dict(order_id="Q1", created_at=OBSERVED, order_type="MARKET", quantity=300,
                fee_vnd=7_000, gross_vnd=6_352_000, budget_vnd=7_000_000, budget_price=22.6,
                reason="ENTRY_BUY", order_signal=buy().details["order_signal"])
    service.buy_batch_seconds = 1
    # Retain in RAM without starting an actual delivery timer.
    from unittest.mock import patch
    with patch("viking_v2.connections.telegram.threading.Timer"):
        assert service.notify_buy(symbol="CTS", signal_id="Q1", price=21.15, market_state="ACCUMULATION",
                                   execution_mode="REAL", order_info=info)
        info["order_signal"]["indicators"]["rsi"] = 1
        assert service.flush_buys()
    assert "RSI14 55.11 > 47.70" in messages[0] and "RSI14 1.00" not in messages[0]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_accepted_order_persists_signal_snapshot_without_retaining_later_decision_edits(tmp_path, mode):
    planner, queue = _planner(tmp_path)
    decision = StrategyDecision("BUY", "CTS", "BUY_SIGNAL", event="ENTRY_BUY", signal="BUY", details={
        "indicators": dict(MARKS), "entry_checks": {"buy_budget_price": 22.6,
            "buy_signal_use_ema": True, "buy_signal_use_rsi": False}})
    before = deepcopy(decision.details)
    planned = planner.plan(decision, execution_mode=mode, execution_style="MARKET", tick={"ask": 21.15},
                           portfolio={"order_budget": 7_000_000}, candle_key="order-price").intent
    assert decision.details == before
    assert planned.quantity == 300 and planned.details["reservation_price"] == 22.6
    decision.details["indicators"]["buy_ema_fast"] = 99
    planned = queue.get(planned.id)
    planned.status = "WORKING"
    text = render(planned)
    assert "Giá tín hiệu 21,150đ" in text
    assert planned.details["order_signal"]["indicators"]["buy_ema_fast"] == MARKS["buy_ema_fast"]
    assert "EMA3/6 20.504 > 20.152" in text
    assert "RSI14" not in text  # A disabled filter is not claimed as the order's reason.


def test_legacy_order_does_not_invent_reason_signal_or_indicators():
    intent = buy(reason="", details={})
    text = render(intent)
    assert "Giá tín hiệu: CHƯA LƯU" in text and "KHỚP 0/300" in text
    assert "EMA" not in text and "RSI" not in text


def test_unknown_order_never_confirms_zero_fill():
    text = render(buy(status="UNKNOWN"))
    assert "KHỚP: CHƯA XÁC NHẬN" in text
    assert "KHỚP 0/300" not in text


def test_durable_retry_preserves_first_observed_time_and_original_price(subject, monkeypatch):
    app, client = subject
    clock, attempts = [TELEGRAM_START], []
    monkeypatch.setattr("viking_v2.dashboard.actions.time.time", lambda: clock[0])
    def deliver(chat, text):
        attempts.append(text)
        if len(attempts) == 1:
            raise RuntimeError("offline simulated delivery failure")
        client.sent.append(text)
    client.send_message = deliver
    intent = buy()
    app._notify_buy_order_progress(intent)
    pending, = app.rule_state.pending_telegram_notices()
    assert pending["payload"]["observed_at"] == clock[0]
    clock[0] += 10
    app._dispatch_telegram_notice(pending["id"], app.telegram)
    assert len(attempts) == 1 and not client.sent
    intent.details["signal_price"] = 99
    intent.details["order_signal"]["indicators"]["rsi"] = 1
    clock[0] += 70
    app._dispatch_telegram_notice(pending["id"], app.telegram)
    assert attempts[0] == attempts[1] and client.sent == [attempts[0]]
    assert not app.rule_state.pending_telegram_notices()


def test_sell_queued_preserves_price_time_and_exit_reason_without_claiming_a_fill():
    messages = []
    service = SignalTelegramService(SimpleNamespace(send_message=lambda _, text: messages.append(text)), chat_id="offline")
    assert service.notify_sell_request(symbol="HDB", execution_mode="REAL", order_id="S1", quantity=400,
                                       status="PENDING", reason="INDICATOR_EXIT", price=22.05, observed_at=OBSERVED)
    text = messages[0]
    assert "Giá tín hiệu 22,050đ" in text and "16/10 14:05:05" not in text
    assert "E" in text and "CHỜ GỬI" in text and len(text.splitlines()) == 2
    assert "Giá khớp BQ" not in text


def cts_sell(mode="REAL", *, status="FILLED", filled=100):
    return OrderIntent("88d76c40", "CTS", "SELL", 100, "MARKET", execution_mode=mode,
        source="EM", action="CLOSE", trade_id="c41c1e1c", status=status, filled_quantity=filled,
        remaining_quantity=100 - filled, broker_order_id="CTS-SELL", broker_filled_quantity=filled,
        broker_notional_logged=filled * 21_550, reason="NORMAL_PROTECTION", details={
            "signal_price": 21.55, "normal_trigger_price": 21.5784,
            "normal_repeat_enabled": True, "normal_repeat_step_pct": 2.8,
            "exit_allocation": {"requested_pct": 33, "basis": "ORIGINAL", "held_quantity": 300,
                                "entry_quantity": 300, "sold_quantity": 0, "reserved_quantity": 0}})


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("status,filled,caption", [("PENDING", 0, "CHỜ GỬI"),
    ("WORKING", 0, "ĐÃ GỬI · CHỜ KHỚP"), ("FILLED", 100, "KHỚP ĐỦ")])
def test_cts_sell_progress_stays_compact_and_separates_unfilled_order_from_held_shares(mode, status, filled, caption):
    text = render(cts_sell(mode, status=status, filled=filled))
    assert f"CTS {mode} · SELL" in text and "#88d76c40" in text and caption in text
    assert "ARM 33% GỐC" in text and "MỐC 21,578đ" in text
    assert f"KHỚP {filled}/100 CP" in text and f"CÒN GIỮ {300 - filled} CP" in text
    assert "THỰC 33.333" not in text and "ĐÃ BÁN 0" not in text and "MUA 300" not in text
    assert "VỊ THẾ" not in text and len(text.splitlines()) == 3
    assert max(map(len, text.splitlines())) < 240
    if filled:
        assert "@21,550đ" in text and "CHƯA KHỚP" not in text and "CÒN 0 CP" not in text
    else:
        assert "Giá tín hiệu 21,550đ" in text and "CHƯA KHỚP 100 CP" in text
        assert "@21,550đ" not in text


@pytest.mark.parametrize("status", ["PARTIAL", "CANCELLED"])
def test_sell_partial_fill_retains_average_and_distinct_remaining_quantities(status):
    intent = cts_sell(status=status, filled=50)
    text = render(intent)
    assert "KHỚP 50/100 CP @21,550đ" in text and "CÒN GIỮ 250 CP" in text
    assert ("KHÔNG KHỚP" if status == "CANCELLED" else "CHƯA KHỚP") + " 50 CP" in text


def test_sell_lot_rounding_is_shown_when_actual_share_differs_materially():
    intent = cts_sell()
    intent.details["exit_allocation"].update(basis="REMAINING", held_quantity=200)
    text = render(intent)
    assert "ARM 33% CÒN GIỮ" in text and "THỰC 50%" in text and "CÒN GIỮ 100 CP" in text


@pytest.mark.parametrize("filled", [0, 100])
def test_unknown_sell_never_claims_remaining_holdings_or_exact_unfilled_quantity(filled):
    text = render(cts_sell(status="UNKNOWN", filled=filled))
    assert "CHỜ ĐỐI SOÁT" in text and "CÒN GIỮ" not in text and "CHƯA KHỚP 100" not in text


def test_legacy_sell_keeps_missing_evidence_explicit_without_using_current_rules():
    intent = cts_sell()
    intent.details = {}
    text = render(intent)
    assert "TỶ LỆ CHƯA LƯU" in text and "CÒN GIỮ" not in text and "MỐC" not in text
    assert "33%" not in text


def test_concurrent_sell_snapshot_does_not_claim_to_be_current_holdings():
    intent = cts_sell()
    intent.details["exit_allocation"]["reserved_quantity"] = 100
    text = render(intent)
    assert "SELL KHÁC CHỜ 100 CP" in text and "CÒN GIỮ" not in text


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("sell_price", [21.55, 20.5, 21.15])
def test_sell_result_always_has_acquisition_sale_price_and_signed_price_pnl(mode, sell_price):
    from viking_v2.services.position_notifications import sale_financial_context
    cycle = TradeCycle("c41c1e1c", "CTS", execution_mode=mode)
    cycle.record_buy_fill(300, 21.15)
    cycle.record_sell_fill(100, sell_price)
    intent = cts_sell(mode)
    intent.broker_notional_logged = 100 * sell_price * 1000
    before = deepcopy((cycle.to_dict(), intent.to_dict()))
    text = render(intent, sale_financial=sale_financial_context(intent, cycle))
    assert "MUA BQ 21,150đ" in text and f"BÁN BQ {sell_price * 1000:,.0f}đ" in text
    assert f"PNL {(sell_price - 21.15) * 100000:+,.0f}đ" in text
    assert "TRƯỚC PHÍ" in text and "SAU PHÍ" not in text
    if mode == "PAPER":
        assert "DNSE" not in text
    assert "GIÁ MUA: CHƯA ĐỦ" not in text and "PNL: CHƯA ĐỦ" not in text
    assert (cycle.to_dict(), intent.to_dict()) == before


@pytest.mark.parametrize("net", [32724, 0, -1200])
def test_sell_net_pnl_reuses_history_cost_allocation_and_preserves_confirmed_zero(net):
    from viking_v2.services.position_notifications import sale_financial_context
    cycle = TradeCycle("c41c1e1c", "CTS", execution_mode="REAL")
    cycle.record_buy_fill(300, 21.15)
    cycle.record_sell_fill(100, 21.55)
    intent = cts_sell()
    value = dict(basis=2115000, gross=40000, pnl=net, pending=False, fill_price=21.55)
    text = render(intent, sale_financial=sale_financial_context(intent, cycle, value))
    assert f"PNL {net:+,.0f}đ ({net / 2115000 * 100:+.2f}%) · SAU PHÍ" in text
    assert "PHÍ CHỜ" not in text


def test_legacy_sell_never_uses_later_buy_average_or_whole_cycle_pnl_for_an_earlier_child():
    from viking_v2.services.position_notifications import sale_financial_context
    cycle = TradeCycle("c41c1e1c", "CTS", execution_mode="REAL")
    cycle.record_buy_fill(300, 21.15)
    cycle.record_sell_fill(100, 21.55)
    earlier = cts_sell()
    cycle.record_buy_fill(100, 30)
    cycle.record_sell_fill(100, 25)
    assert sale_financial_context(earlier, cycle) == {}
    text = render(earlier, sale_financial=sale_financial_context(earlier, cycle))
    assert "GIÁ MUA: CHƯA ĐỦ DỮ LIỆU" in text and "PNL: CHƯA ĐỦ DỮ LIỆU" in text


@pytest.mark.parametrize("field,value", [("symbol", "MSN"), ("id", "OTHER"), ("execution_mode", "PAPER")])
def test_financial_context_rejects_wrong_parent_binding(field, value):
    from viking_v2.services.position_notifications import sale_financial_context
    cycle = TradeCycle("c41c1e1c", "CTS", execution_mode="REAL")
    cycle.record_buy_fill(300, 21.15)
    setattr(cycle, field, value)
    assert sale_financial_context(cts_sell(), cycle) == {}


@pytest.mark.parametrize("phase", ["ATO", "ATC"])
def test_waiting_sell_shows_session_recheck_and_only_estimated_pnl(progress_subject, phase):
    app, client, clock = progress_subject
    cycle = TradeCycle("c41c1e1c", "CTS", execution_mode="REAL")
    cycle.record_buy_fill(300, 21.15)
    app.trade_state = SimpleNamespace(get=lambda _: cycle)
    app._technical_signal_status["symbol_phases"] = {"CTS": phase}
    intent = cts_sell(status="PENDING", filled=0)
    intent.broker_order_id = ""
    app._notify_buy_order_progress(intent)
    progress_tick(app, clock)
    text = client.sent[-1]
    assert f"CHỜ HẾT {phase}" in text and "CHƯA GỬI SÀN" in text and "RECHECK:" in text
    assert "MUA BQ 21,150đ" in text and "PNL DỰ KIẾN +40,000đ" in text
    assert "BÁN BQ" not in text and "SAU PHÍ" not in text


def test_sell_progress_freezes_financial_context_before_failed_transport_and_restart(progress_subject):
    app, client, clock = progress_subject
    cycle = TradeCycle("c41c1e1c", "CTS", execution_mode="REAL")
    cycle.record_buy_fill(300, 21.15)
    cycle.record_sell_fill(100, 21.55)
    app.trade_state = SimpleNamespace(get=lambda _: cycle)
    client.failure = RuntimeError("offline")
    app._notify_buy_order_progress(cts_sell())
    pending = app.rule_state.pending_telegram_notices()
    assert pending[0]["payload"]["sale_financial"]["gross"] == pytest.approx(40000)
    cycle.record_buy_fill(100, 30)
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    client.failure = None
    progress_tick(app, clock, 61)
    assert len(client.sent) == 1
    assert "MUA BQ 21,150đ" in client.sent[0] and "PNL +40,000đ" in client.sent[0]


def test_finished_waiting_message_points_to_new_result_without_copying_its_financial_details(progress_subject):
    app, client, clock = progress_subject
    app._notify_buy_order_progress(cts_sell(status="WORKING", filled=0))
    progress_tick(app, clock)
    app._notify_buy_order_progress(cts_sell())
    assert len(client.sent) == 2
    retired = client.messages[("offline", 1)]
    assert "ĐÃ CÓ TIN KẾT QUẢ MỚI" in retired
    assert "BÁN BQ" not in retired and retired != client.sent[-1]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("fees_known", [False, True])
def test_delivered_sell_pnl_matches_history_for_prior_sale_and_interleaved_buy(progress_subject, mode, fees_known):
    from support.tests.history.test_history_realized_pnl import scenario
    from viking_v2.dashboard.sell_pnl import sell_pnl_projection
    app, client, _ = progress_subject
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 21150, 7605, 0, "B1"),
        (15, "13:30:00", "SELL", 100, 21550, 2586, 2155, "S1"),
        (16, "14:05:00", "BUY", 100, 30000, 3000, 0, "B2"),
        (19, "13:30:00", "SELL", 100, 25000, 2500, 2500, "S2")])
    cycle.execution_mode = mode
    for row in rows:
        row.update(execution_mode=mode, fee_known=fees_known, tax_known=fees_known)
        if not fees_known:
            row.update(fee=0, tax=0)
    if not fees_known:
        cycle.fees_paid = 0
        cycle.refresh_pnl()
    intent = OrderIntent("cache:S2", "HDB", "SELL", 100, "MARKET", source="EM",
        trade_id=cycle.id, execution_mode=mode, status="FILLED", filled_quantity=100,
        broker_order_id="S2", broker_filled_quantity=100, broker_notional_logged=2500000,
        reason="INDICATOR_EXIT")
    app.trade_state = SimpleNamespace(get=lambda _: cycle)
    app.queue = SimpleNamespace(list_all=lambda: [intent])
    app.daily_fees = SimpleNamespace(history=SimpleNamespace(read_all=lambda: deepcopy(rows)))
    expected = sell_pnl_projection(rows, {}, [cycle], [intent])[mode, intent.id]
    before = deepcopy((rows, cycle.to_dict(), intent.to_dict()))
    app._notify_buy_order_progress(intent)
    text = client.sent[-1]
    amount = expected["gross"] if expected["pending"] else expected["pnl"]
    assert f"PNL {amount:+,.0f}đ" in text
    assert f"MUA BQ {expected['basis'] / 100:,.0f}đ" in text
    assert "BÁN BQ 25,000đ" in text
    assert ("TRƯỚC PHÍ" if expected["pending"] else "SAU PHÍ") in text
    assert (rows, cycle.to_dict(), intent.to_dict()) == before


def test_pnl_journal_is_read_only_in_delivery_worker_not_while_observing_order(progress_subject, monkeypatch):
    app, client, clock = progress_subject
    waiting, reads = [], []
    class DelayedThread:
        def __init__(self, *, target, kwargs, daemon):
            self.target, self.kwargs = target, kwargs
        def start(self):
            waiting.append(lambda: self.target(**self.kwargs))
    monkeypatch.setattr("viking_v2.dashboard.actions.threading.Thread", DelayedThread)
    cycle = TradeCycle("c41c1e1c", "CTS", execution_mode="REAL")
    cycle.record_buy_fill(300, 21.15)
    cycle.record_sell_fill(100, 21.55)
    app.trade_state = SimpleNamespace(get=lambda _: cycle)
    def read():
        reads.append(True)
        return []
    app.daily_fees = SimpleNamespace(history=SimpleNamespace(read_all=read))
    app._notify_buy_order_progress(cts_sell())
    assert waiting and not reads and not client.sent
    waiting.pop(0)()
    assert reads and "PNL +40,000đ" in client.sent[-1]


def test_new_fill_during_pnl_read_retires_old_leased_progress_before_transport(progress_subject):
    app, client, clock = progress_subject
    cycle = TradeCycle("c41c1e1c", "CTS", execution_mode="REAL")
    cycle.record_buy_fill(300, 21.15)
    cycle.record_sell_fill(50, 21.55)
    app.trade_state = SimpleNamespace(get=lambda _: cycle)
    advanced = []
    def read():
        if not advanced:
            advanced.append(True)
            cycle.record_sell_fill(50, 21.55)
            app._notify_buy_order_progress(cts_sell())
        return []
    app.daily_fees = SimpleNamespace(history=SimpleNamespace(read_all=read))
    app._notify_buy_order_progress(cts_sell(status="PARTIAL", filled=50))
    progress_tick(app, clock)
    assert len(client.sent) == 1 and "KHỚP 100/100 CP" in client.sent[0]
    assert "KHỚP 50/100 CP" not in client.sent[0]
