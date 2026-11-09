"""Related regression cases; fixtures and assertions are preserved."""
import time
from types import SimpleNamespace
import pytest
from support.tests.execution.test_live_safety import service
from support.tests.execution.test_running_order_groups import partial_subject
from support.tests.signals.test_strategy_planner import _planner
from support.tests.telegram.test_telegram_buy_lost import subject
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.models import OrderIntent, StrategyDecision
from viking_v2.trading.orders import OrderQueue
from viking_v2.trading.state import TradeStateStore
from viking_v2.rules.planner import StrategyOrderPlanner


# sell position allocation
@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_planner_caps_stale_portfolio_at_ledger_remainder_and_records_percentage(tmp_path, mode):
    planner, queue = _planner(tmp_path)
    planner.trades.create("FPT", mode, trade_id="T1")
    planner.trades.record_buy_fill("T1", 200, 100)
    planner.trades.record_sell_fill("T1", 100, 101)
    result = planner.plan(StrategyDecision("SELL", "FPT", "STOP_LOSS", event="STOP_LOSS", quantity_fraction=1),
        execution_mode=mode, execution_style="MARKET", tick={"bid": 95},
        portfolio={"position_quantity": 200, "trade_id": "T1"}, candle_key="SL")
    assert result.intent.quantity == 100
    assert result.intent.details["exit_allocation"] == {
        "requested_pct": 100, "basis": "REMAINING", "held_quantity": 100,
        "entry_quantity": 200, "sold_quantity": 100, "reserved_quantity": 0, "entry_order_ids": [], "entry_price": 100}
    again = planner.plan(StrategyDecision("SELL", "FPT", "STOP_LOSS", event="STOP_LOSS"),
        execution_mode=mode, execution_style="MARKET", tick={"bid": 95},
        portfolio={"position_quantity": 200, "trade_id": "T1"}, candle_key="SL2")
    assert not again.intent and len(queue.find_active("FPT", side="SELL", execution_mode=mode)) == 1
    planner.trades.record_buy_fill("T1", 100, 200)
    assert result.intent.details["exit_allocation"]["entry_price"] == 100


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_four_legacy_full_sells_keep_one_request_and_submit_once(tmp_path, mode):
    engine, broker, queue, trades, _ = service(tmp_path,
        sell_decision_provider=lambda *_: {"action": "SELL", "event": "INDICATOR_EXIT", "quantity_fraction": 1})
    trades.create("FPT", mode, trade_id="T1", em_modes=["IND_EXIT"])
    trades.record_buy_fill("T1", 200, 100)
    broker.positions = [{"symbol": "FPT", "openQuantity": 200, "tradeQuantity": 0}]
    for index in range(4):
        row = OrderIntent.create("FPT", "SELL", 200, "MARKET", source="EM", execution_mode=mode,
                                 trade_id="T1", action="CLOSE", reason="INDICATOR_EXIT")
        row.created_at = time.time() + index
        queue.add(row)
    engine.process_due(phase="OPEN", execution_mode=mode)
    active = queue.find_active("FPT", side="SELL", execution_mode=mode)
    assert len(active) == 1 and active[0].remaining_quantity == 200
    assert sum(row.status == "CANCELLED" for row in queue.list_all()) == 3
    assert not broker.sent
    broker.positions[0]["tradeQuantity"] = 200
    for _ in range(3):
        engine.process_due(phase="OPEN", execution_mode=mode)
    assert [row.quantity for row in broker.sent] == [200]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_stronger_exit_covers_only_unreserved_shares_and_recheck_cannot_expand_it(tmp_path, mode):
    engine, broker, queue, trades, rules = service(tmp_path,
        sell_decision_provider=lambda *_: {"action": "SELL", "event": "INDICATOR_EXIT", "quantity_fraction": 1})
    trades.create("FPT", mode, trade_id="T1", em_modes=["NORMAL", "IND_EXIT"])
    trades.record_buy_fill("T1", 200, 100)
    old = OrderIntent.create("FPT", "SELL", 100, "MARKET", source="EM", execution_mode=mode,
                             trade_id="T1", action="CLOSE", reason="NORMAL_PROTECTION")
    old.status, old.broker_order_id, old.working_quantity = "WORKING", "PROTECT", 100
    queue.add(old)
    planner = StrategyOrderPlanner(queue, trades, rules)
    result = planner.plan(StrategyDecision("SELL", "FPT", "SELL_SIGNAL", event="INDICATOR_EXIT",
        quantity_fraction=1, scope="POSITION_MANAGEMENT"), execution_mode=mode, execution_style="MARKET",
        tick={"bid": 95}, portfolio={"position_quantity": 200, "trade_id": "T1"}, candle_key="E")
    assert result.intent.quantity == 100
    engine.process_due(phase="OPEN", execution_mode=mode)
    active = queue.find_active("FPT", side="SELL", execution_mode=mode)
    assert sum(row.remaining_quantity for row in active) == 200
    assert queue.get(result.intent.id).quantity == 100
    assert [row.quantity for row in broker.sent] == [100]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_legacy_unbound_orders_share_the_same_broker_sell_budget(tmp_path, mode):
    engine, broker, queue, _, _ = service(tmp_path)
    broker.positions = [{"symbol": "FPT", "openQuantity": 200, "tradeQuantity": 200}]
    for _ in range(4):
        queue.add(OrderIntent.create("FPT", "SELL", 200, "MARKET", execution_mode=mode, source="MANUAL"))
    engine.process_due(phase="OPEN", execution_mode=mode)
    assert [row.quantity for row in broker.sent] == [200]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_cleanup_preserves_manual_and_unknown_reservations_and_never_oversells(tmp_path, mode):
    engine, broker, queue, trades, _ = service(tmp_path,
        sell_decision_provider=lambda *_: {"action": "SELL", "event": "STOP_LOSS"})
    trades.create("FPT", mode, trade_id="T1")
    trades.record_buy_fill("T1", 200, 100)
    manual = OrderIntent.create("FPT", "SELL", 100, "MARKET", source="MANUAL", execution_mode=mode, trade_id="T1")
    manual.status = "PAUSED"
    queue.add(manual)
    unknown = OrderIntent.create("FPT", "SELL", 100, "MARKET", source="EM", execution_mode=mode,
                                 trade_id="T1", reason="NORMAL_PROTECTION")
    unknown.status, unknown.broker_order_id, unknown.handed_off_at = "UNKNOWN", "MAYBE-ACCEPTED", time.time()
    queue.add(unknown)
    before = queue.get(manual.id).to_dict(), queue.get(unknown.id).to_dict()
    for _ in range(4):
        queue.add(OrderIntent.create("FPT", "SELL", 200, "MARKET", source="EM", execution_mode=mode,
                                     trade_id="T1", reason="STOP_LOSS"))
    engine.process_due(phase="OPEN", execution_mode=mode)
    assert not broker.sent
    assert (queue.get(manual.id).to_dict(), queue.get(unknown.id).to_dict()) == before
    assert sum(row.remaining_quantity for row in queue.find_active("FPT", side="SELL", execution_mode=mode)) == 200


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_all_sell_requests_are_children_in_time_order_with_buy_sell_totals(ui_root, mode):
    app, tree, _, cycle, position, items, _ = partial_subject(ui_root, mode)
    cycle.entry_quantity, cycle.sold_quantity, cycle.open_quantity = 400, 100, 300
    position.update(openQuantity=300, tradeQuantity=300)
    items.clear()
    for index, status in enumerate(("FILLED", "WAITING_SETTLEMENT")):
        row = OrderIntent.create("FPT", "SELL", 100, "MARKET", source="EM", execution_mode=mode,
                                 trade_id="T1", action="CLOSE", reason="NORMAL_PROTECTION")
        row.loan_package_id = "1"
        row.created_at = time.time() - 120 + index * 60
        row.status = status
        if status == "FILLED":
            row.filled_quantity, row.remaining_quantity = 100, 0
        row.details["exit_allocation"] = {"requested_pct": 33, "basis": "ORIGINAL", "held_quantity": 400,
                                           "entry_quantity": 400, "sold_quantity": 0, "reserved_quantity": 0}
        items.append(row)
    try:
        app._render_tables({})
        parent, = tree.get_children()
        children = tree.get_children(parent)
        assert children == tuple("LOCAL:" + row.id for row in items)
        assert [tree.set(row, "STT") for row in children] == ["1.1", "1.2"]
        assert "MUA 400 · BÁN 100 · CHỜ 100 CP (1 lệnh)" in tree.item(parent, "values")[2]
        assert tree.item(children[0], "tags") == ("filled_order",)
        assert "ĐÃ KHỚP ĐỦ" in tree.item(children[0], "values")[2]
        assert "PROTECT" in tree.item(children[1], "values")[3] and "33%" in tree.item(children[1], "values")[3]
        assert "THỰC 25%" in tree._viking_row_hints[children[1]]["Targets"]
        assert not app._running_row_actions[mode][children[0]]["cancellable"]
        assert app._running_row_actions[mode][children[1]]["cancellable"]
    finally:
        tree.destroy()


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_parent_and_child_selection_cancel_each_sell_once_and_pause_only_its_buy_cycle(ui_root, tmp_path, monkeypatch, mode):
    app, tree, _, _, _, _, _ = partial_subject(ui_root, mode)
    app.queue = OrderQueue(tmp_path / "orders.json")
    app.trade_state = TradeStateStore(tmp_path / "trades.json")
    app.trade_state.create("FPT", mode, trade_id="T1", loan_package_id="1")
    app.trade_state.record_buy_fill("T1", 400, 100)
    app.trade_state.create("FPT", "REAL" if mode == "PAPER" else "PAPER", trade_id="OTHER")
    for index in range(2):
        row = OrderIntent.create("FPT", "SELL", 100, "MARKET", source="EM", execution_mode=mode,
                                 trade_id="T1", action="CLOSE", reason="NORMAL_PROTECTION")
        row.loan_package_id = "1"
        app.queue.add(row)
    app.tabs = SimpleNamespace(get=lambda: "CKCS " + mode)
    app._io_executor = SimpleNamespace(submit=lambda callback: callback())
    app._post_ui = lambda callback: callback()
    app._log = lambda *_: None
    app._refresh_local = lambda: app._render_tables({})
    questions = []
    monkeypatch.setattr("viking_v2.dashboard.actions.messagebox.askyesno",
                        lambda _title, message, **_: questions.append(message) or True)
    try:
        app._render_tables({})
        parent, = tree.get_children()
        tree.selection_set(parent, *tree.get_children(parent))
        DashboardActionsMixin._cancel_selected(app)
        assert questions[0].startswith("Hủy 2 lệnh")
        assert all(row.status == "CANCELLED" for row in app.queue.list_all())
        assert not app.trade_state.get("T1").auto_sell_enabled
        assert app.trade_state.get("OTHER").auto_sell_enabled
    finally:
        tree.destroy()


def test_telegram_reports_compact_requested_and_rounded_percentage_and_order_identity(subject, monkeypatch):
    app, client = subject
    row = OrderIntent.create("HDB", "SELL", 100, "MARKET", source="EM", execution_mode="REAL",
        trade_id="BUY-HDB-1", reason="NORMAL_PROTECTION", details={
            "exit_allocation": {"requested_pct": 33, "basis": "REMAINING", "held_quantity": 200,
                                "entry_quantity": 200, "sold_quantity": 0},
            "normal_trigger_price": 23.1, "normal_repeat_enabled": True, "normal_repeat_step_pct": 2.8})
    app._notify_buy_order_progress(row)
    from support.tests.telegram.helpers import advance_order_notices
    advance_order_notices(app, monkeypatch)
    assert len(client.sent) == 1 and len(client.sent[0].splitlines()) == 3
    assert "ARM 33% CÒN GIỮ" in client.sent[0] and "THỰC 50%" in client.sent[0]
    assert f"#{row.id[:8]}" in client.sent[0] and "MỐC 23,100đ" in client.sent[0]
    assert "CÒN GIỮ 200 CP" in client.sent[0] and "ĐÃ BÁN 0" not in client.sent[0]


def test_cancel_partial_settlement_remainder_is_local_and_preserves_accounted_fill(ui_root, tmp_path, monkeypatch):
    app, tree, _, _, _, _, _ = partial_subject(ui_root)
    app.queue = OrderQueue(tmp_path / "orders.json")
    app.trade_state = TradeStateStore(tmp_path / "trades.json")
    app.trade_state.create("FPT", "REAL", trade_id="T1", loan_package_id="1")
    app.trade_state.record_buy_fill("T1", 400, 100)
    app.trade_state.record_sell_fill("T1", 100, 101)
    row = OrderIntent.create("FPT", "SELL", 200, "MARKET", source="EM", execution_mode="REAL",
                             trade_id="T1", action="CLOSE", reason="STOP_LOSS")
    row.status, row.loan_package_id, row.settlement_waited = "WAITING_SETTLEMENT", "1", True
    row.filled_quantity, row.remaining_quantity = 100, 100
    row.broker_order_id, row.handed_off_at = "OLD-FILLED-BROKER-ORDER", time.time()
    app.queue.add(row)
    app.real = SimpleNamespace(has_trading_token=lambda: pytest.fail("Local remainder needs no OTP"),
                               cancel_order=lambda *_: pytest.fail("Old broker slice must remain intact"))
    app.tabs = SimpleNamespace(get=lambda: "CKCS REAL")
    app._io_executor = SimpleNamespace(submit=lambda callback: callback())
    app._post_ui = lambda callback: callback()
    app._log, app._refresh_local = lambda *_: None, lambda: None
    monkeypatch.setattr("viking_v2.dashboard.actions.messagebox.askyesno", lambda *_, **__: True)
    try:
        app._render_tables({})
        tree.selection_set("LOCAL:" + row.id)
        DashboardActionsMixin._cancel_selected(app)
        saved = app.queue.get(row.id)
        assert saved.status == "CANCELLED" and saved.filled_quantity == 100
        assert app.trade_state.get("T1").open_quantity == 300
    finally:
        tree.destroy()


# sell recheck safety
def pending_exit(queue, mode, status="PENDING"):
    item = OrderIntent.create("FPT", "SELL", 200, "MARKET", execution_mode=mode,
                              trade_id="T1", source="EM", action="CLOSE",
                              reason="STOP_LOSS", sell_wait_policy="RECHECK")
    item.status = status
    item.settlement_waited = status == "WAITING_SETTLEMENT"
    return queue.add(item)


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("status", ["PENDING", "WAITING_TOKEN", "WAITING_SETTLEMENT"])
def test_false_recheck_cancels_even_outside_session_with_positions_unavailable(tmp_path, mode, status):
    engine, broker, queue, _, _ = service(tmp_path, sell_decision_provider=lambda *_: {"action": "WAIT"})
    item = pending_exit(queue, mode, status)
    broker.get_positions = lambda **_: (_ for _ in ()).throw(OSError("snapshot unavailable"))
    engine.process_due(phase="CLOSED", execution_mode=mode)
    assert queue.get(item.id).status == "CANCELLED"
    assert "RECHECK" in queue.get(item.id).result
    assert not broker.sent


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("lost", ["WAIT", "missing", "error", "different_trade"])
def test_recheck_is_repeated_after_quote_io_before_handoff(tmp_path, mode, lost):
    latest = {"action": "SELL", "event": "STOP_LOSS"}
    changed = False

    def current(*_):
        if changed and lost == "missing":
            return None
        if changed and lost == "error":
            raise OSError("decision unavailable")
        return dict(latest)

    engine, broker, queue, trades, _ = service(tmp_path, sell_decision_provider=current)
    trades.create("FPT", mode, trade_id="T1")
    trades.record_buy_fill("T1", 200, 100)
    item = pending_exit(queue, mode, "WAITING_SETTLEMENT")

    def quote(_symbol):
        nonlocal changed
        changed = True
        if lost == "WAIT":
            latest.update(action="WAIT", event="")
        elif lost == "different_trade":
            latest["details"] = {"trade_id": "another-position"}
        return {"symbol": "FPT", "price": 95, "bid": 95, "timestamp": time.time()}

    engine.quote_provider = quote
    engine.process_due(phase="OPEN", execution_mode=mode)
    assert not broker.sent
    assert queue.get(item.id).status == ("CANCELLED" if lost == "WAIT" else "WAITING_SETTLEMENT")
    assert trades.get("T1").open_quantity == 200


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("status", ["PENDING", "WAITING_TOKEN", "WAITING_SETTLEMENT"])
def test_missing_decision_provider_never_authorizes_cached_recheck_sell(tmp_path, mode, status):
    engine, broker, queue, trades, _ = service(tmp_path)
    trades.create("FPT", mode, trade_id="T1")
    trades.record_buy_fill("T1", 200, 100)
    item = pending_exit(queue, mode, status)
    engine.process_due(phase="OPEN", execution_mode=mode)
    assert not broker.sent
    assert queue.get(item.id).status not in {"FILLED", "WORKING", "UNKNOWN"}


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_repeated_exit_keeps_one_active_sell_per_position(tmp_path, mode):
    planner, queue = _planner(tmp_path)
    for index in range(25):
        planner.plan(StrategyDecision("SELL", "FPT", "STOP_LOSS", event="STOP_LOSS"),
                     execution_mode=mode, execution_style="MARKET", tick={"bid": 95},
                     portfolio={"position_quantity": 200, "trade_id": "T1"}, candle_key=str(index))
    assert len(queue.list_all()) == len(queue.find_active("FPT", side="SELL", execution_mode=mode)) == 1


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_auto_exit_cancelled_without_handoff_leaves_running_table_but_stays_in_queue(ui_root, mode):
    app, tree, _, _, _, items, _ = partial_subject(ui_root, mode)
    items.clear()
    for index in range(4):
        item = OrderIntent.create("FPT", "SELL", 200, "MARKET", execution_mode=mode,
                                  trade_id="T1", source="EM", action="CLOSE", reason="STOP_LOSS")
        item.status = "CANCELLED"
        item.result = "RECHECK: điều kiện SELL không còn đúng; huỷ yêu cầu chưa gửi"
        item.details["finished_at"] = time.time()
        items.append(item)
    try:
        app._render_tables({})
        assert not any(key.startswith("LOCAL:") for key in app._running_row_actions[mode])
        assert len(app.queue.list_all()) == 4
    finally:
        tree.destroy()


def test_sell_cancellation_notice_explains_recheck_and_retains_delivery_receipt(subject):
    app, client = subject
    item = OrderIntent.create("FPT", "SELL", 200, "MARKET", execution_mode="REAL",
                              source="EM", reason="STOP_LOSS")
    item.status = "CANCELLED"
    item.result = "RECHECK: điều kiện SELL không còn đúng; huỷ yêu cầu chưa gửi"
    app._notify_buy_order_progress(item)
    app._notify_buy_order_progress(item)
    assert len(client.sent) == 1
    assert "RECHECK" in client.sent[0] and "ĐÃ HỦY" in client.sent[0]
    assert "SL" in client.sent[0]


def test_failed_queued_sell_notice_cannot_reappear_after_recheck_cancellation(subject, monkeypatch):
    app, client = subject
    item = OrderIntent.create("FPT", "SELL", 200, "MARKET", execution_mode="REAL",
                              source="EM", reason="STOP_LOSS")
    notify = app.telegram.notify_buy_progress
    monkeypatch.setattr(app.telegram, "notify_buy_progress", lambda *_, **__: False)
    app._notify_buy_order_progress(item)
    assert len(app.rule_state.pending_telegram_notices()) == 1
    monkeypatch.setattr(app.telegram, "notify_buy_progress", notify)
    item.status, item.result = "CANCELLED", "RECHECK: điều kiện SELL không còn đúng"
    app._notify_buy_order_progress(item)
    app._retry_telegram_notices()
    assert len(client.sent) == 1 and "ĐÃ HỦY" in client.sent[0]
    assert not app.rule_state.pending_telegram_notices()


@pytest.mark.parametrize("event,label", [("STOP_LOSS", "SL"), ("INDICATOR_EXIT", "E"),
                                         ("TAKE_PROFIT", "TP")])
def test_new_em_sell_reports_reason_while_still_in_local_queue_once(subject, event, label, monkeypatch):
    app, client = subject
    item = OrderIntent.create("FPT", "SELL", 200, "MARKET", execution_mode="REAL",
                              source="EM", reason=event, details={"signal_price": 95})
    decision = StrategyDecision("SELL", "FPT", event, event=event)
    for _ in range(3):
        app._notify_rule_signal("FPT", decision, {"price": 95}, execution_mode="REAL", order_intent=item)
    from support.tests.telegram.helpers import advance_order_notices
    advance_order_notices(app, monkeypatch)
    assert len(client.sent) == 1
    assert "CHỜ GỬI" in client.sent[0] and label in client.sent[0]
    assert "KHỚP 0/200" in client.sent[0]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("control", ["button", "right_click"])
@pytest.mark.parametrize("grouped", [False, True])
def test_waiting_sell_can_be_cancelled_through_button_or_context_menu(ui_root, tmp_path, monkeypatch, mode, control, grouped):
    app, tree, _, _, _, _, _ = partial_subject(ui_root, mode)
    app.queue = OrderQueue(tmp_path / "orders.json")
    app.trade_state = TradeStateStore(tmp_path / "trades.json")
    app.trade_state.create("FPT", mode, trade_id="T1")
    app.trade_state.record_buy_fill("T1", 400, 100)
    item = pending_exit(app.queue, mode, "WAITING_SETTLEMENT")
    if not grouped:
        app.snapshots[mode] = ({}, [], [])
    app.tabs = SimpleNamespace(get=lambda: "CKCS " + mode)
    app._io_executor = SimpleNamespace(submit=lambda callback: callback())
    app._post_ui = lambda callback: callback()
    app._log = lambda *_: None
    app._refresh_local = lambda: app._render_tables({})
    app._cancel_selected = lambda: DashboardActionsMixin._cancel_selected(app)
    app._close_running_selection = lambda actions: DashboardActionsMixin._close_running_selection(app, actions)
    monkeypatch.setattr("viking_v2.dashboard.actions.messagebox.askyesno", lambda *_, **__: True)
    menu = SimpleNamespace(entries=[], _viking_icons=[None, None, None, None],
                           delete=lambda *_: menu.entries.clear(), post=lambda *_: None,
                           add_command=lambda **entry: menu.entries.append(entry))
    monkeypatch.setattr(DashboardActionsMixin, "_running_menu", lambda *_: menu)
    try:
        app._render_tables({})
        iid, = [key for key, action in app._running_row_actions[mode].items()
                if action.get("local_id") == item.id and action.get("kind") == ("position" if grouped else "local")]
        assert app._running_row_actions[mode][iid]["cancellable"]
        if not grouped:
            assert "CHỜ CỔ VỀ" in tree.item(iid, "values")[2]
        if control == "button":
            tree.selection_set(iid)
            DashboardActionsMixin._cancel_selected(app)
        else:
            monkeypatch.setattr(tree, "identify_row", lambda _: iid)
            DashboardActionsMixin._running_right_click(app, SimpleNamespace(widget=tree, y=1, x_root=0, y_root=0))
            close, = [entry for entry in menu.entries if entry["label"] == "Hủy lệnh chờ"]
            assert close.get("state", "normal") == "normal"
            close["command"]()
        assert app.queue.get(item.id).status == "CANCELLED"
        assert not app.trade_state.get("T1").auto_sell_enabled
        assert not TradeStateStore(tmp_path / "trades.json").get("T1").auto_sell_enabled
        if grouped:
            assert not app._running_row_actions[mode][iid]["local_id"]
        else:
            assert not tree.exists(iid)
    finally:
        tree.destroy()
