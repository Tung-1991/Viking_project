"""Related regression cases; fixtures and assertions are preserved."""
from copy import deepcopy
from concurrent.futures import Future
from datetime import datetime
from types import SimpleNamespace
from tkinter import ttk
import pytest
from support.tests.signals.test_buy_remainder import Broker, timestamp
from viking_v2.models import OrderIntent, StrategyDecision
from viking_v2.rules.planner import StrategyOrderPlanner
from viking_v2.rules.state import RuleStateStore
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.dashboard.buy_watch import show_arm_buy
from support.tests.ui.test_demo_order_display import table_subject
from viking_v2.storage import JSONLineJournal
from viking_v2.trading.buy_watch import watch_visible, watch_armable
from viking_v2.trading.execution import ExecutionService
from viking_v2.trading.orders import OrderQueue
from viking_v2.trading.portfolio import PortfolioContextBuilder, priority_entry_orders
from viking_v2.trading.state import TradeStateStore
import customtkinter as ctk
from viking_v2.dashboard.buy_watch import show_reference_price
from viking_v2.dashboard.buy_watch_preview import reference_cells
from viking_v2.rules.business import protect_level
from viking_v2.services.daemon import active_runtime_symbols
from viking_v2.trading.buy_watch_preview import reference_price, reference_levels, update_reference_previews, set_reference_price


# buy watch
@pytest.fixture(params=["REAL", "PAPER"])
def watch(tmp_path, monkeypatch, request):
    clock = [timestamp(16)]
    monkeypatch.setattr("viking_v2.trading.execution.time.time", lambda: clock[0])
    broker = Broker()
    queue, trades = OrderQueue(tmp_path / "orders.json", now=lambda: clock[0]), TradeStateStore(tmp_path / "trades.json")
    rules = RuleStateStore(tmp_path / "rules.json")
    dates = ["2026-10-16", "2026-10-20", "2026-10-21"]
    service = ExecutionService(broker, broker, queue, JSONLineJournal(tmp_path / "journal.jsonl"),
        trade_state=trades, rule_state=rules, working_dates_provider=lambda: dates,
        bot_buy_allowed_provider=lambda mode: False)
    intent = queue.add(OrderIntent("ZERO-CTS", "CTS", "BUY", 300, "MARKET", source="BOT",
        execution_mode=request.param, trade_id="OLD-ZERO", created_at=clock[0],
        em_modes=["TP", "NORMAL", "IND_EXIT"], entry_market_state="UPTREND", entry_exposure=0.9))
    queue._update(intent.id, status="WORKING", broker_order_id="B1", handed_off_at=clock[0])
    row = {"orderId": "B1", "symbol": "CTS", "side": "NB", "quantity": 300, "fillQuantity": 0,
           "averagePrice": 0, "price": 0, "orderType": "MTL", "orderStatus": "Cancelled", "price_unit": "VND"}
    broker.orders, broker.history = [deepcopy(row)], [{**row, "orderId": "20261016_B1"}]
    service.reconcile_working(request.param)
    return SimpleNamespace(clock=clock, broker=broker, queue=queue, trades=trades, rules=rules, dates=dates,
                           service=service, intent=intent, row=row, mode=request.param)


def arm(watch, **kwargs):
    return watch.service.arm_zero_fill_buy(watch.intent.id, quantity=kwargs.get("quantity", 300),
        limit_price=kwargs.get("limit_price", 20.45))


def open_next_session(watch):
    watch.clock[0] = timestamp(20, "09:20")
    watch.broker.orders = []
    watch.service.reconcile_working(watch.mode)


def count(watch):
    return priority_entry_orders("CTS", watch.mode, watch.trades, watch.queue, True,
                                 ["CTS"], {"CTS": {"max_orders": 1}})


def test_passive_record_reserves_no_cash_slot_or_entry_and_never_posts(watch):
    p = watch
    item = p.queue.get(p.intent.id)
    assert watch_armable(item, p.clock[0]) and item.status == "CANCELLED"
    assert not p.queue.find_active("CTS", execution_mode=p.mode) and count(p)["entry_orders_used"] == 0
    builder = PortfolioContextBuilder(p.queue, p.trades, p.rules)
    context = builder.build("CTS", execution_mode=p.mode, balance={"equity": 20_000_000, "availableCash": 20_000_000},
        positions=[], tick={"price": 20.45}, exposure=0.9, max_positions=1, budget_only=True)
    assert context["pending_buy_value"] == context["pending_buy_cash"] == 0
    open_next_session(p)
    p.service.process_due(phase="OPEN", execution_mode=p.mode, allow_bot_buys=True)
    assert not p.broker.sent and not p.trades.list_cycles()


def test_passive_record_does_not_block_a_new_automatic_buy_signal(watch):
    p = watch
    planner = StrategyOrderPlanner(p.queue, p.trades, p.rules)
    result = planner.plan(StrategyDecision("BUY", "CTS", "BUY_SIGNAL", signal="BUY"),
        execution_mode=p.mode, execution_style="MARKET", tick={"ask": 20.45},
        portfolio={"order_budget": 7_000_000}, candle_key="fresh-signal")
    assert result.intent and result.intent.id != p.intent.id
    with pytest.raises(ValueError, match="lệnh chờ"):
        arm(p)


def test_dismiss_reference_survives_restart_reconciliation_and_removes_table_row(ui_root, watch):
    p = watch
    before = p.queue.get(p.intent.id).to_dict()
    assert p.queue.dismiss_buy_watch(p.intent.id)
    p.service.reconcile_working(p.mode)
    restored = OrderQueue(p.queue.store.path, now=lambda: p.clock[0])
    item = restored.get(p.intent.id)
    assert not watch_visible(item, p.clock[0]) and not watch_armable(item, p.clock[0])
    assert item.status == before["status"] and item.broker_order_id == before["broker_order_id"]
    assert item.filled_quantity == 0 and not p.broker.sent
    subject, tree = table_subject(ui_root, p.mode, items=restored.list_all())
    try:
        subject._render_tables({})
        assert not tree.get_children()
    finally:
        tree.destroy()
    with pytest.raises(ValueError):
        arm(p)


def test_dismiss_reference_never_cancels_an_active_or_unknown_order(watch):
    p = watch
    for status in ("WORKING", "UNKNOWN", "CANCEL_PENDING"):
        p.queue._update(p.intent.id, status=status)
        before = p.queue.get(p.intent.id).to_dict()
        assert p.queue.dismiss_buy_watch(p.intent.id) is None
        assert p.queue.get(p.intent.id).to_dict() == before


@pytest.mark.parametrize("status", ["CANCELLED", "EXPIRED", "REJECTED", "FAILED"])
def test_local_zero_fill_result_without_watch_can_be_hidden_through_restart(ui_root, watch, status):
    p = watch
    p.queue._update(p.intent.id, status=status, broker_order_id="", broker_order_ids=[], handed_off_at=0, details={})
    assert p.queue.dismiss_buy_watch(p.intent.id)
    p.service.recover_results()
    p.service._prepare_zero_fill_watches(p.mode)
    restored = OrderQueue(p.queue.store.path, now=lambda: p.clock[0])
    item = restored.get(p.intent.id)
    assert item.status == status and not item.broker_order_id and item.filled_quantity == 0
    assert not watch_visible(item, p.clock[0]) and not watch_armable(item, p.clock[0])
    assert item.details["buy_watch"]["dismissed_at"] and not p.broker.sent
    subject, tree = table_subject(ui_root, p.mode, items=restored.list_all())
    try:
        subject._render_tables({})
        assert not tree.get_children()
    finally:
        tree.destroy()


def test_dismiss_does_not_hide_partial_fills_or_executed_sells(watch):
    p = watch
    for side, filled in (("BUY", 100), ("SELL", 0), ("SELL", 100)):
        p.queue._update(p.intent.id, side=side, filled_quantity=filled, status="CANCELLED")
        before = p.queue.get(p.intent.id).to_dict()
        assert p.queue.dismiss_buy_watch(p.intent.id) is None
        assert p.queue.get(p.intent.id).to_dict() == before


def test_hidden_origin_is_retained_until_deadline_for_an_already_authorized_manual_buy(watch):
    p = watch
    manual = arm(p)
    assert p.queue.dismiss_buy_watch(p.intent.id)
    p.clock[0] = timestamp(20, "14:30")  # More than 24h, still within the next trading session.
    p.queue.expire()
    assert p.queue.get(p.intent.id) and p.queue.get(manual.id)
    assert not watch_visible(p.queue.get(p.intent.id), p.clock[0])
    assert p.queue.get(manual.id).status == "PENDING"


def test_watch_lasts_through_weekend_and_holiday_then_disappears(watch):
    p = watch
    for day in (17, 18, 19, 20):
        p.clock[0] = timestamp(day, "10:00")
        p.queue.expire()
        assert watch_visible(p.queue.get(p.intent.id), p.clock[0])
    p.clock[0] = timestamp(20, "15:00")
    p.queue.expire()
    assert p.queue.get(p.intent.id) is None


def test_explicit_activation_is_one_new_manual_buy_and_waits_for_next_session(watch):
    p = watch
    intent = arm(p)
    assert intent.id != p.intent.id and intent.trade_id != p.intent.trade_id
    assert intent.source == "MANUAL" and intent.order_type == "LO" and intent.limit_price == 20.45
    assert intent.buy_window_date == "2026-10-20" and intent.buy_window_start == "09:00"
    assert intent.em_modes == ["TP", "NORMAL", "IND_EXIT"] and count(p)["entry_orders_used"] == 1
    assert p.rules.active_telegram_signal("CTS", p.mode)["id"] == intent.trade_id
    p.service.process_due(phase="OPEN", execution_mode=p.mode, allow_bot_buys=False)
    assert not p.broker.sent and p.queue.get(intent.id).status == "PENDING"
    with pytest.raises(ValueError, match="đã được bật mua"):
        arm(p)


def test_operator_armed_buy_executes_before_14_with_bot_off_and_has_one_managed_entry(watch):
    p = watch
    intent = arm(p)
    open_next_session(p)
    p.service.process_due(phase="OPEN", execution_mode=p.mode, allow_bot_buys=False)
    sent, = p.broker.sent
    assert sent.id == intent.id and sent.quantity == 300 and sent.order_type == "LO" and sent.limit_price == 20.45
    p.broker.orders = [{**p.row, "orderId": "B2", "fillQuantity": 300, "averagePrice": 20450,
                        "price": 20450, "orderType": "LO", "orderStatus": "Filled"}]
    p.service.reconcile_working(p.mode)
    cycle = p.trades.get(intent.trade_id)
    assert cycle.source == "BOT" and cycle.open_quantity == 300 and cycle.entry_order_ids == [intent.id]
    assert cycle.em_modes == ["TP", "NORMAL", "IND_EXIT"] and cycle.sl_enabled
    assert count(p)["entry_orders_used"] == 1 and p.queue.get(p.intent.id).filled_quantity == 0
    assert p.rules.claim_closed_telegram_signal("CTS", intent.trade_id, p.mode)["id"] == intent.trade_id


def test_manual_authorization_survives_restart_without_turning_bot_on(watch):
    p = watch
    intent = arm(p)
    p.queue.discard_unsubmitted_bot_buys("Restart")
    p.queue.recover_claims()
    assert p.queue.get(intent.id).status == "PENDING"
    p.queue._update(intent.id, status="SENDING", details={**intent.details, "claim_protocol": "durable-v1"})
    p.queue.recover_claims()
    assert p.queue.get(intent.id).status == "PENDING"


@pytest.mark.parametrize("quantity,price", [(0, 20.45), (150, 20.45), (300, 0), (300, float("nan"))])
def test_activation_rejects_invalid_reviewed_values(watch, quantity, price):
    with pytest.raises(ValueError):
        arm(watch, quantity=quantity, limit_price=price)
    assert len(watch.queue.list_all()) == 1 and not watch.broker.sent


def test_unresolved_original_or_late_fill_prevents_activation(watch):
    p = watch
    p.queue._update(p.intent.id, details={"buy_watch": p.queue.get(p.intent.id).details["buy_watch"]})
    p.broker.orders, p.broker.history = [], []
    p.service._finished_histories = {}
    with pytest.raises(ValueError, match="Chưa xác nhận"):
        arm(p)
    assert not p.broker.sent


def test_late_original_fill_after_arming_prevents_duplicate_purchase(watch):
    p = watch
    intent = arm(p)
    p.broker.history[0].update(fillQuantity=100, averagePrice=20450)
    open_next_session(p)
    p.service.process_due(phase="OPEN", execution_mode=p.mode, allow_bot_buys=False)
    assert not p.broker.sent and p.queue.get(intent.id).status == "CANCELLED"
    assert p.trades.get(p.intent.trade_id).open_quantity == 100


def test_armed_buy_still_passes_current_capital_guard(watch):
    p = watch
    intent = arm(p)
    open_next_session(p)
    p.service.bot_entry_guard = lambda item, quote: "PRIORITY_CAPITAL_LIMIT"
    p.service.process_due(phase="OPEN", execution_mode=p.mode, allow_bot_buys=False)
    assert not p.broker.sent and p.queue.get(intent.id).status == "CANCELLED"


def test_expired_armed_buy_does_not_create_another_passive_retry(watch):
    p = watch
    intent = arm(p)
    p.clock[0] = timestamp(20, "15:00")
    p.service.process_due(phase="OPEN", execution_mode=p.mode, allow_bot_buys=False)
    item = p.queue.get(intent.id)
    assert item.status == "EXPIRED" and "buy_watch" not in item.details and not p.broker.sent


def test_passive_watch_row_and_right_click_offer_explicit_activation(ui_root, watch, monkeypatch):
    p = watch
    class Menu:
        _viking_icons = [None, None, None, None]
        def __init__(self): self.commands = []
        def delete(self, *args): self.commands = []
        def add_command(self, **kwargs): self.commands.append(kwargs)
        def post(self, *args): pass
    menu = Menu()
    subject, tree = table_subject(ui_root, p.mode, items=p.queue.list_all())
    try:
        subject._render_tables({})
        iid, = tree.get_children()
        text = tree.item(iid, "values")[7]
        assert "LƯU THAM KHẢO" in text and "CHƯA BẬT MUA" in text
        assert "CHUỘT PHẢI" not in text and "GIỮ VỐN" not in text
        detail = tree._viking_row_hints[iid]["Status"]
        assert "không giữ vốn/lượt" in detail and "Bật mua…" in detail
        assert len(detail.splitlines()) <= 6
        assert "LƯU ĐẾN 20/10 15:00" in tree.item(iid, "values")[4]
        action = subject._running_row_actions[p.mode][iid]
        assert action["armable"] and action["cancellable"] and not action["editable"]
        tree.selection_set(iid)
        monkeypatch.setattr(tree, "identify_row", lambda y: iid)
        monkeypatch.setattr(DashboardActionsMixin, "_running_menu", lambda app, widget: menu)
        subject._arm_running_buy = lambda chosen: chosen
        DashboardActionsMixin._running_right_click(subject, SimpleNamespace(widget=tree, y=1, x_root=0, y_root=0))
        command = next(row for row in menu.commands if row["label"] == "Bật mua…")
        assert command["state"] == "normal" and command["command"]() == action
    finally:
        tree.destroy()


def test_next_day_reused_broker_id_is_not_hidden_by_old_passive_record(ui_root, watch, monkeypatch):
    p = watch
    open_next_session(p)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None): return datetime.fromtimestamp(p.clock[0], tz)
    monkeypatch.setattr("viking_v2.dashboard.tables.datetime", Clock)
    row = {"orderId": "B1", "symbol": "MSN", "side": "NB", "quantity": 100,
           "price": 73000, "orderType": "LO", "orderStatus": "New"}
    subject, tree = table_subject(ui_root, p.mode, items=p.queue.list_all(), orders=[row])
    try:
        subject._render_tables({})
        assert set(tree.get_children()) == {"LOCAL:ZERO-CTS", f"BROKER:{p.mode}:B1"}
    finally:
        tree.destroy()


def test_partial_fill_of_armed_manual_buy_keeps_same_entry_for_remainder(watch):
    p = watch
    intent = arm(p)
    open_next_session(p)
    p.service.process_due(phase="OPEN", execution_mode=p.mode, allow_bot_buys=False)
    p.broker.orders = [{**p.row, "orderId": "B2", "fillQuantity": 100, "averagePrice": 20450,
                       "price": 20450, "orderType": "LO", "orderStatus": "Expired"}]
    p.service.reconcile_working(p.mode)
    assert p.queue.get(intent.id).status == "WAITING_REMAINDER"
    p.clock[0] = timestamp(21, "09:20")
    p.broker.orders = []
    def history(start, end):
        return [{**p.row, "orderId": "20261020_B2", "fillQuantity": 100, "averagePrice": 20450,
                 "price": 20450, "orderType": "LO", "orderStatus": "Expired"}] if start == "2026-10-20" else deepcopy(p.broker.history)
    p.broker.get_order_history = history
    p.service.reconcile_working(p.mode)
    p.service.process_due(phase="OPEN", execution_mode=p.mode, allow_bot_buys=False)
    assert [row.quantity for row in p.broker.sent] == [300, 200]
    assert {row.id for row in p.broker.sent} == {intent.id} and count(p)["entry_orders_used"] == 1


def test_popup_only_arms_after_explicit_button_press(ui_root, watch, monkeypatch):
    import customtkinter as ctk
    p = watch
    def submit(fn):
        future = Future()
        try:
            future.set_result(fn())
        except Exception as exc:
            future.set_exception(exc)
        return future
    for name, value in {
        "queue": p.queue, "execution": p.service, "_shared_tick": lambda symbol: {"price": 20.45},
        "settings": SimpleNamespace(bot_em_modes=["TP", "NORMAL", "IND_EXIT"], bot_sl_enabled=True),
        "_io_executor": SimpleNamespace(submit=submit), "_post_ui": lambda callback: callback(),
        "_refresh_local": lambda: None, "_log": lambda message: None,
    }.items():
        monkeypatch.setattr(ui_root, name, value, raising=False)
    before = set(ui_root.winfo_children())
    show_arm_buy(ui_root, {"local_id": p.intent.id})
    top, = [child for child in ui_root.winfo_children() if child not in before]
    top.withdraw()
    try:
        assert len(p.queue.list_all()) == 1 and not p.broker.sent
        button = next(child for child in top.winfo_children() if isinstance(child, ctk.CTkButton)
                      and child.cget("text") == "BẬT MUA TAY")
        button.invoke()
        assert len(p.queue.list_all()) == 2 and not p.broker.sent
        new = next(item for item in p.queue.list_all() if item.id != p.intent.id)
        assert new.source == "MANUAL" and new.quantity == 300 and new.limit_price == 20.45
    finally:
        if top.winfo_exists():
            top.destroy()


# buy watch preview
def quote(p, price, **changes):
    return dict(symbol="CTS", boardId="G1", price_source="MATCH", source="WS",
                price=price, timestamp=p.clock[0], **changes)


def seed(p, price=20.45):
    item = p.queue.get(p.intent.id)
    return p.queue._update(item.id, details={**item.details, "signal_price": price, "reservation_price": 25.0})


def observe(p, price, params=None, **changes):
    p.clock[0] += 2
    update_reference_previews(p.queue, {"ticks": {"CTS": quote(p, price, **changes)}}, params or {})
    return p.queue.get(p.intent.id)


def test_reference_uses_original_signal_not_ceiling_reservation_or_future_market_price(watch):
    p = watch
    item = seed(p)
    assert reference_price(item) == (20.45, "GIA_TIN_HIEU")
    item = observe(p, 21)
    assert reference_price(item)[0] == 20.45
    p.queue._update(item.id, order_type="LO", limit_price=20)
    # Persisted hypothetical basis stays fixed once observation has started.
    assert reference_price(p.queue.get(item.id))[0] == 20.45


def test_original_lo_is_preferred_to_signal_price(watch):
    p = watch
    item = seed(p)
    item = p.queue._update(item.id, order_type="LO", limit_price=20)
    assert reference_price(item) == (20, "LO_GOC")


def test_reference_extrema_only_use_admitted_samples_and_survive_restart(watch):
    p = watch
    seed(p, 20)
    observe(p, 21, high=99, low=1)
    observe(p, 19)
    item = observe(p, 20.5)
    simulation = item.details["buy_watch"]["simulation"]
    assert (simulation["low_price"], simulation["high_price"], simulation["last_price"]) == (19, 21, 20.5)
    restored = OrderQueue(p.queue.store.path, now=lambda: p.clock[0])
    assert restored.get(item.id).details["buy_watch"]["simulation"] == simulation
    cells = reference_cells(item, {}, lambda *_: 0)
    assert "MAE GĐ -5.00%" in cells["pnl"] and "MFE GĐ +5.00%" in cells["pnl"]
    assert ("+143.8K (+2.40%)" if p.mode == "REAL" else "+138.4K (+2.31%)") in cells["pnl"]
    assert "GIẢ ĐỊNH" in cells["hint"] and "không bù" not in cells["pnl"]


@pytest.mark.parametrize("change", [
    {"boardId": "G4"}, {"price_source": "EXPECTED"}, {"symbol": "HDB"},
    {"health": "ERROR"}, {"stale": True}, {"price_frozen": True}, {"timestamp": 0},
    {"price": float("nan")}, {"price": float("inf")}, {"price": 0},
])
def test_invalid_quotes_never_change_reference_extrema(watch, change):
    p = watch
    seed(p, 20)
    item = observe(p, 20)
    before = deepcopy(item.details["buy_watch"]["simulation"])
    p.clock[0] += 2
    tick = {**quote(p, 99), **change}
    update_reference_previews(p.queue, {"ticks": {"CTS": tick}}, {})
    assert p.queue.get(item.id).details["buy_watch"]["simulation"] == before


def test_old_out_of_order_future_and_daily_close_values_are_not_measurements(watch):
    p = watch
    seed(p, 20)
    item = observe(p, 21)
    before = deepcopy(item.details["buy_watch"]["simulation"])
    for tick in (
        {**quote(p, 99), "timestamp": p.intent.created_at - 1},
        {**quote(p, 99), "timestamp": p.clock[0] + 100},
        {**quote(p, 99), "timestamp": p.clock[0] - 1},
        {**quote(p, 99), "timestamp": p.clock[0] - 200},
        {**quote(p, 99), "source": "CLOSE", "frozen": True},
    ):
        update_reference_previews(p.queue, {"ticks": {"CTS": tick}}, {})
        assert p.queue.get(item.id).details["buy_watch"]["simulation"] == before


def test_closed_session_can_reuse_last_valid_g1_match_without_daily_high_low(watch):
    p = watch
    seed(p, 20)
    p.clock[0] += 10
    saved = quote(p, 21, high=99, low=1)
    p.clock[0] += 300
    status = {"market_status": "CLOSED", "ticks": {"CTS": {"source": "CLOSE", "frozen": True, "price": 99}},
              "last_valid_ticks": {"CTS": saved}}
    update_reference_previews(p.queue, status, {})
    item = p.queue.get(p.intent.id)
    assert item.details["buy_watch"]["simulation"]["high_price"] == 21
    assert item.details["buy_watch"]["simulation"]["low_price"] == 20
    before = deepcopy(item.details)
    update_reference_previews(p.queue, status, {})
    assert p.queue.get(item.id).details == before


def test_missing_legacy_entry_is_labelled_as_first_observed_price(watch):
    p = watch
    assert reference_price(p.queue.get(p.intent.id))[0] == 0
    item = observe(p, 20.45)
    assert reference_price(item) == (20.45, "GIA_BAT_DAU_THEO_DOI")
    assert "giá khi bắt đầu theo dõi" in reference_cells(item, {}, lambda *_: None)["hint"]


def test_custom_reference_resets_measurements_but_not_the_real_order_or_permission(watch):
    p = watch
    seed(p, 20)
    observe(p, 22)
    old = p.queue.get(p.intent.id)
    new = set_reference_price(p.queue, old.id, 21)
    before, after = old.to_dict(), new.to_dict()
    before.pop("details")
    after.pop("details")
    assert before == after
    assert reference_price(new) == (21, "LO_GIA_DINH")
    assert "armed_order_id" not in new.details["buy_watch"]
    assert "last_price" not in new.details["buy_watch"]["simulation"]
    item = observe(p, 20)
    assert item.details["buy_watch"]["simulation"]["high_price"] == 21
    assert not p.broker.sent and not p.trades.list_cycles() and count(p)["entry_orders_used"] == 0


def test_saving_the_same_reference_price_preserves_observed_extrema(watch):
    p = watch
    seed(p, 20)
    item = observe(p, 22)
    assert set_reference_price(p.queue, item.id, 20).to_dict() == item.to_dict()


@pytest.mark.parametrize("price", [0, -1, float("nan"), float("inf"), "bad"])
def test_reference_edit_requires_a_valid_positive_price(watch, price):
    with pytest.raises(ValueError):
        set_reference_price(watch.queue, watch.intent.id, price)


def test_hypothetical_exits_and_fee_estimates_do_not_post_or_reserve_anything(watch):
    p = watch
    seed(p, 20)
    params = {"normal_arm_pct": 7, "normal_dynamic_enabled": True,
              "normal_atr_activation_enabled": False, "normal_retention_enabled": True, "normal_retention_pct": 70}
    item = observe(p, 22, params)
    item = observe(p, 19, params)
    cells = reference_cells(item, params, lambda symbol, side: .001 if side == "BUY" else .002)
    assert "CHẠM SL" in cells["hits"] and "CHẠM PROTECT" in cells["hits"]
    assert "SL -3.5%" in cells["targets"] and "TP +7%" in cells["targets"]
    assert ("-323.1K" if p.mode == "REAL" else "-311.0K") in cells["pnl"]
    p.service.process_due(phase="OPEN", execution_mode=p.mode, allow_bot_buys=True)
    assert p.queue.find_active("CTS", execution_mode=p.mode) == []
    assert count(p)["entry_orders_used"] == 0 and not p.trades.list_cycles() and not p.broker.sent


def test_protect_reuses_rule_formula_and_does_not_take_real_trade_metrics(watch):
    p = watch
    seed(p, 20)
    params = {"normal_arm_pct": 7, "normal_dynamic_enabled": True, "normal_atr_multiplier": .6,
              "normal_atr_activation_multiplier": .8, "normal_retention_pct": 70}
    p.clock[0] += 2
    status = {"ticks": {"CTS": quote(p, 20.5)}, "decisions_by_mode": {p.mode: {"CTS": {"symbol": "CTS",
        "details": {"execution_mode": p.mode, "atr14_daily_pct": 2, "normal_trigger_price": 99, "normal_mfe_pct": 50}}}}}
    update_reference_previews(p.queue, status, params)
    item = p.queue.get(p.intent.id)
    level = reference_levels(item, params)
    expected = protect_level(20, 2.5, 7, 2.5, dynamic_enabled=True, sl_price=19.3, atr_pct=2,
                             atr_multiplier=.6, atr_activation_multiplier=.8, retention_pct=70)
    assert level["protect"] == pytest.approx(expected.trigger_price)
    assert level["start"] == pytest.approx(20 * 1.016)
    assert level["arm"] == pytest.approx(21.4)


def test_armed_fill_starts_actual_metrics_separately_and_uses_reviewed_lo(watch):
    p = watch
    seed(p, 20)
    observe(p, 22)
    set_reference_price(p.queue, p.intent.id, 21)
    intent = arm(p, limit_price=20.45)
    assert intent.limit_price == 20.45 and "simulation" not in intent.details
    open_next_session(p)
    p.service.process_due(phase="OPEN", execution_mode=p.mode, allow_bot_buys=False)
    assert [row.limit_price for row in p.broker.sent] == [20.45]
    assert not p.rules.position_metrics("CTS", intent.trade_id)


def test_order_worker_observes_reference_with_automatic_buy_off(watch):
    from viking_v2.dashboard.actions import DashboardActionsMixin

    p = watch
    seed(p, 20)
    p.clock[0] += 2

    def submit(work):
        future = Future()
        future.set_result(work())
        return future

    view = SimpleNamespace(running=True, _order_worker_busy=False,
        _current_market_phase=lambda: "OPEN", queue=p.queue, execution=p.service,
        settings=SimpleNamespace(rule_parameters={}), rule_state=p.rules,
        bridge=SimpleNamespace(
            read_status=lambda: {"symbol_phases": {"CTS": "OPEN"}, "ticks": {"CTS": quote(p, 21)}},
            read_config=lambda: SimpleNamespace(bot_enabled=False)),
        _io_executor=SimpleNamespace(submit=submit), _post_ui=lambda callback: None)
    DashboardActionsMixin._process_orders(view)
    item = p.queue.get(p.intent.id)
    assert item.details["buy_watch"]["simulation"]["last_price"] == 21
    assert not p.broker.sent and not p.trades.list_cycles() and count(p)["entry_orders_used"] == 0


def test_passive_row_shows_lo_metrics_targets_costs_and_full_hover_details(ui_root, watch):
    p = watch
    seed(p, 20)
    observe(p, 21)
    observe(p, 19)
    subject, tree = table_subject(ui_root, p.mode, items=p.queue.list_all())
    try:
        subject._render_tables({})
        iid, = tree.get_children()
        caption = tree.set(iid, "Order").splitlines()
        assert caption[0] == "BUY CTS · LO GĐ 20,000"
        assert caption[1].startswith("KL 300 · ")
        assert "SL -3.5%" in tree.set(iid, "Targets")
        assert "PnL GĐ" in tree.set(iid, "PnL_MAE_MFE")
        assert "MAE GĐ -5.00%" in tree.set(iid, "PnL_MAE_MFE")
        assert "MFE GĐ +5.00%" in tree.set(iid, "PnL_MAE_MFE")
        assert "MUA GĐ" in tree.set(iid, "CostInfo")
        assert "CHƯA BẬT MUA" in tree.set(iid, "Status") and len(tree.set(iid, "Status").splitlines()) == 3
        assert "GIẢ ĐỊNH" in tree._viking_row_hints[iid]["PnL_MAE_MFE"]
        assert subject._running_row_actions[p.mode][iid]["kind"] == "local"
        assert subject._running_row_actions[p.mode][iid]["cancellable"]
    finally:
        tree.destroy()


def test_reference_symbol_stays_subscribed_until_expiry(watch):
    p = watch
    assert active_runtime_symbols([], [], [], p.queue.list_all(), p.mode) == ["CTS"]
    p.clock[0] = timestamp(20, "15:00")
    assert active_runtime_symbols([], [], [], p.queue.list_all(), p.mode) == []


def test_other_book_atr_and_inactive_reference_do_not_change_measurements(watch):
    p = watch
    seed(p, 20)
    item = observe(p, 21)
    before = deepcopy(item.details)
    other = "REAL" if p.mode == "PAPER" else "PAPER"
    update_reference_previews(p.queue, {"decisions_by_mode": {other: {"CTS": {
        "symbol": "CTS", "details": {"execution_mode": other, "atr14_daily_pct": 99}}}}}, {})
    assert p.queue.get(item.id).details == before
    p.clock[0] = timestamp(20, "15:00")
    update_reference_previews(p.queue, {"ticks": {"CTS": quote(p, 99)}}, {})
    assert p.queue.get(item.id).details == before
    with pytest.raises(ValueError, match="hết hạn"):
        set_reference_price(p.queue, item.id, 20.45)


def test_disabled_management_and_fixed_targets_are_respected(watch):
    p = watch
    item = seed(p, 20)
    item = p.queue._update(item.id, em_modes=[], sl_enabled=False, tp_mode="NONE")
    cells = reference_cells(item, {}, lambda *_: None)
    assert cells["targets"].splitlines() == ["SL OFF", "TP OFF", "PROTECT OFF"]
    item = p.queue._update(item.id, sl_enabled=True, sl_mode="PRICE", sl_value=19,
                           tp_mode="PRICE", tp_value=22)
    levels = reference_levels(item, {})
    assert levels["sl"] == 19 and levels["tp"] == 22
    assert levels["sl_pct"] == pytest.approx(-5) and levels["tp_pct"] == pytest.approx(10)


def test_reference_popup_changes_only_display_basis_without_creating_an_order(ui_root, watch, monkeypatch):
    p = watch
    seed(p, 20)
    def submit(fn):
        result = Future()
        try:
            result.set_result(fn())
        except Exception as exc:
            result.set_exception(exc)
        return result
    for name, value in {"queue": p.queue, "_io_executor": SimpleNamespace(submit=submit),
                        "_post_ui": lambda callback: callback(), "_refresh_local": lambda: None}.items():
        monkeypatch.setattr(ui_root, name, value, raising=False)
    before = set(ui_root.winfo_children())
    show_reference_price(ui_root, {"local_id": p.intent.id})
    top, = set(ui_root.winfo_children()) - before
    top.withdraw()
    try:
        entry = next(child for child in top.winfo_children() if isinstance(child, ctk.CTkEntry))
        entry.delete(0, "end")
        entry.insert(0, "20,450")
        button = next(child for child in top.winfo_children() if isinstance(child, ctk.CTkButton))
        button.invoke()
        assert len(p.queue.list_all()) == 1 and not p.broker.sent and not p.trades.list_cycles()
        assert reference_price(p.queue.get(p.intent.id)) == (20.45, "LO_GIA_DINH")
        assert "armed_order_id" not in p.queue.get(p.intent.id).details["buy_watch"]
    finally:
        if top.winfo_exists():
            top.destroy()
