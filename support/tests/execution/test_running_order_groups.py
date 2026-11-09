"""Order grouping and cancellation checks using fake snapshots, no broker IO."""
from copy import deepcopy
from types import SimpleNamespace
from tkinter import ttk

import pytest

from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.dashboard.tables import DashboardTablesMixin
from viking_v2.models import BrokerOrderResult, OrderIntent, TradeCycle
from viking_v2.trading.orders import OrderQueue
from viking_v2.trading.state import TradeStateStore
from viking_v2.services.sell_display import sell_fill_costs


def partial_subject(root, mode="REAL"):
    intent = OrderIntent(
        "buy-500", "FPT", "BUY", 500, "MARKET", execution_mode=mode,
        source="BOT", trade_id="T1", loan_package_id="1", status="PARTIAL",
        broker_order_id="B1", filled_quantity=400, remaining_quantity=100,
    )
    cycle = TradeCycle(
        "T1", "FPT", mode, source="BOT", loan_package_id="1",
        entry_quantity=400, open_quantity=400, avg_entry_price=100,
    )
    position = {
        "symbol": "FPT", "tradeId": "T1", "loanPackageId": "1",
        "openQuantity": 400, "tradeQuantity": 0,
        "costPrice": 100000, "marketPrice": 100000, "price_unit": "VND",
    }
    tree = ttk.Treeview(root, show="headings")
    subject = DashboardTablesMixin()
    subject.trees = {mode: tree}
    subject._running_row_actions = {}
    items, cycles = [intent], [cycle]
    subject.queue = SimpleNamespace(list_all=lambda: list(items))
    subject.snapshots = {mode: ({}, [position], [])}
    subject.settings = SimpleNamespace(rule_parameters={}, paper_mode=mode == "PAPER")
    subject.trade_state = SimpleNamespace(list_cycles=lambda: list(cycles))
    subject.rule_state = SimpleNamespace(position_metrics=lambda *_: {})
    subject._cached_fee_rate = lambda *_: 0.0
    subject._preview_buy_fee = lambda *_: 0.0
    subject._row_time = lambda value: str(value)
    subject._sync_cancel_button = lambda: None
    return subject, tree, intent, cycle, position, items, cycles


def sell_subject(root, mode="REAL", *, status="FILLED", filled=100):
    subject, tree, intent, cycle, position, items, cycles = partial_subject(root, mode)
    intent.side, intent.action, intent.source, intent.reason = "SELL", "CLOSE", "EM", "NORMAL_PROTECTION"
    intent.quantity, intent.filled_quantity, intent.remaining_quantity = 100, filled, 100 - filled
    intent.status = status
    intent.details = {"broker_progress": {"B1": dict(filled=filled, notional=filled * 102_000,
        fee=filled * 100, tax=filled * 102, fee_known=True, tax_known=True)},
        "exit_allocation": dict(requested_pct=33, basis="ORIGINAL", held_quantity=400,
                                entry_quantity=400, sold_quantity=0)}
    if filled:
        cycle.record_sell_fill(filled, 102)
    position.update(openQuantity=400 - filled, tradeQuantity=400 - filled)
    return subject, tree, intent, cycle, position


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("status,filled", [("PENDING", 0), ("PARTIAL", 50), ("FILLED", 100), ("UNKNOWN", 0)])
def test_sell_child_shows_explicit_fill_pnl_and_costs_without_expiry_or_dashes(ui_root, mode, status, filled):
    subject, tree, intent, cycle, position = sell_subject(ui_root, mode, status=status, filled=filled)
    before = deepcopy(intent.to_dict()), deepcopy(cycle.to_dict()), deepcopy(position)
    try:
        subject._render_tables({})
        parent, = tree.get_children()
        child, = tree.get_children(parent)
        assert tree.set(child, "STT") == "1.1"
        cost, progress = tree.set(child, "CostInfo"), tree.set(child, "PnL_MAE_MFE")
        assert "HẾT HẠN" not in cost and "--" not in progress
        assert "PnL CHỐT:" in progress and "xem LỊCH SỬ" not in progress
        if filled:
            assert f"KHỚP {filled}/100 CP @102,000" in progress
            assert f"KHỚP {filled * 102 / 1000:.2f}tr" in tree.set(child, "Order").splitlines()[0]
            hint = tree._viking_row_hints[child]["Order"].splitlines()
            assert f"KHỚP {filled}/100 CP @102,000" == hint[1]
            assert f"TIỀN BÁN KHỚP: {filled * 102_000:,.0f}đ · CHƯA TRỪ PHÍ/THUẾ" == hint[2]
            assert "MARKET" in tree._viking_row_hints[child]["Order"]
            assert "THIẾU DỮ LIỆU" in progress and "PHÍ" in cost and "THUẾ" in cost
            assert "CHỜ" not in cost
        else:
            assert "CHỜ ĐỐI SOÁT" in progress if status == "UNKNOWN" else "CHƯA PHÁT SINH" in progress
        if status == "FILLED":
            assert tree.item(child, "tags") == ("filled_order",)
            assert "✓ ĐÃ KHỚP ĐỦ" in tree.set(child, "Order")
            assert not subject._running_row_actions[mode][child]["cancellable"]
        assert before == (intent.to_dict(), cycle.to_dict(), position)
    finally:
        tree.destroy()


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_partial_exit_caption_shows_remaining_purchase_value_and_child_proceeds(ui_root, mode):
    subject, tree, intent, cycle, position = sell_subject(ui_root, mode, filled=100)
    cycle.entry_quantity, cycle.open_quantity, cycle.sold_quantity = 600, 400, 200
    position.update(openQuantity=400, tradeQuantity=400)
    intent.quantity, intent.filled_quantity, intent.remaining_quantity = 200, 200, 0
    intent.details["broker_progress"]["B1"].update(filled=200, notional=20_400_000)
    before = deepcopy((cycle.to_dict(), intent.to_dict(), position))
    try:
        subject._render_tables({})
        parent, = tree.get_children()
        child, = tree.get_children(parent)
        assert "KL 400/600 @ 100,000 · 40.00tr" in tree.set(parent, "Order")
        assert "KL 200" in tree.set(child, "Order")
        assert "KHỚP 20.40tr" in tree.set(child, "Order").splitlines()[0]
        assert "TIỀN BÁN KHỚP: 20,400,000đ" in tree._viking_row_hints[child]["Order"]
        assert tree.set(child, "STT") == "1.1"
        assert before == (cycle.to_dict(), intent.to_dict(), position)
    finally:
        tree.destroy()


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("status,filled", [("FILLED", 100), ("CANCELLED", 50), ("EXPIRED", 50)])
def test_executed_sell_stays_on_next_vietnam_date_with_collapse_and_selection(ui_root, monkeypatch, mode, status, filled):
    from datetime import datetime, timedelta
    from viking_v2.trading.market import VN_TZ
    subject, tree, intent, cycle, _position = sell_subject(ui_root, mode, status=status, filled=filled)
    today = datetime.now(VN_TZ).replace(hour=13, minute=30)
    intent.details["finished_at"] = today.timestamp()
    class Tomorrow(datetime):
        @classmethod
        def now(cls, tz=None):
            return (today + timedelta(days=1)).astimezone(tz)
    try:
        subject._render_tables({})
        parent, = tree.get_children()
        child, = tree.get_children(parent)
        assert child == "LOCAL:buy-500"
        tree.selection_set(child)
        tree.item(parent, open=False)
        before = deepcopy(intent.to_dict()), deepcopy(cycle.to_dict())
        monkeypatch.setattr("viking_v2.dashboard.tables.datetime", Tomorrow)
        for _ in range(3):
            subject._render_tables({})
            assert tree.get_children(parent) == (child,) and tree.set(child, "STT") == "1.1"
            assert tree.selection() == (child,) and not tree.item(parent, "open")
            assert not subject._running_row_actions[mode][child]["cancellable"]
        tree.item(parent, open=True)
        subject._render_tables({})
        assert tree.item(parent, "open") and tree.selection() == (child,)
        assert before == (intent.to_dict(), cycle.to_dict())
    finally:
        tree.destroy()


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_multiple_sell_children_reopen_in_time_order_after_queue_cleanup_and_restart(ui_root, tmp_path, mode):
    import time
    subject, tree, _intent, _cycle, position, _items, _cycles = partial_subject(ui_root, mode)
    clock = [time.time()]
    trades = TradeStateStore(tmp_path / "trades.json")
    trades.create("FPT", mode, trade_id="T1", loan_package_id="1")
    trades.record_buy_fill("T1", 400, 100)
    queue = OrderQueue(tmp_path / "queue.json", now=lambda: clock[0], trade_state=trades)
    for number in (1, 2):
        trades.record_sell_fill("T1", 100, 102)
        queue.add(OrderIntent(f"SELL-{number}", "FPT", "SELL", 100, "MARKET", execution_mode=mode,
            action="CLOSE", source="EM", status="FILLED", filled_quantity=100, trade_id="T1", loan_package_id="1",
            created_at=clock[0] - (4-number)*86400, details={"finished_at": clock[0] - (4-number)*86400}))
    clock[0] += 3*86400
    assert queue.claim_due(phase="OPEN", execution_mode=mode, token_ready=True) == []
    subject.queue = OrderQueue(tmp_path / "queue.json", trade_state=TradeStateStore(tmp_path / "trades.json"))
    subject.trade_state = TradeStateStore(tmp_path / "trades.json")
    position.update(openQuantity=200, tradeQuantity=200)
    try:
        subject._render_tables({})
        parent, = tree.get_children()
        children = tree.get_children(parent)
        assert children == ("LOCAL:SELL-1", "LOCAL:SELL-2")
        assert [tree.set(child, "STT") for child in children] == ["1.1", "1.2"]
        tree.selection_set(children[1])
        tree.item(parent, open=False)
        subject._render_tables({})
        assert not tree.item(parent, "open") and tree.selection() == (children[1],)
        tree.item(parent, open=True)
        subject._render_tables({})
        assert tree.get_children(parent) == children and tree.item(parent, "open")
        assert all(not subject._running_row_actions[mode][child]["cancellable"] for child in children)
        assert subject.trade_state.get("T1").sold_quantity == 200
        assert len(subject.queue.list_all()) == 2
    finally:
        tree.destroy()


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_filled_sell_with_missing_price_and_costs_shows_wait_instead_of_zero(ui_root, mode):
    subject, tree, intent, _cycle, _position = sell_subject(ui_root, mode)
    intent.details.pop("broker_progress")
    try:
        subject._render_tables({})
        progress = tree.set("LOCAL:buy-500", "PnL_MAE_MFE")
        assert "KHỚP 100/100 CP · GIÁ CHỜ ĐỐI SOÁT" in progress
        assert "@" not in progress
        assert "KHỚP 0.00tr" not in tree.set("LOCAL:buy-500", "Order")
        assert "tr" not in tree.set("LOCAL:buy-500", "Order")
        hint = tree._viking_row_hints["LOCAL:buy-500"]["Order"]
        assert "TIỀN BÁN: CHỜ GIÁ KHỚP" in hint
        assert "TIỀN BÁN KHỚP:" not in hint
        assert tree.set("LOCAL:buy-500", "CostInfo") == "PHÍ CHỜ GIÁ KHỚP\nTHUẾ CHỜ GIÁ KHỚP\nCHƯA ĐỦ DỮ LIỆU"
    finally:
        tree.destroy()


@pytest.mark.parametrize("status,filled", [("FILLED", 100), ("CANCELLED", 50), ("EXPIRED", 50)])
def test_executed_sell_hides_when_position_closes_without_deleting_history(ui_root, status, filled):
    subject, tree, intent, cycle, position = sell_subject(ui_root, status=status, filled=filled)
    try:
        subject._render_tables({})
        assert tree.exists("LOCAL:buy-500")
        cycle.record_sell_fill(cycle.open_quantity, 102)
        position["openQuantity"] = 0
        before = deepcopy(intent.to_dict()), deepcopy(cycle.to_dict())
        subject._render_tables({})
        assert tree.get_children() == () and not tree.exists("LOCAL:buy-500")
        assert before == (intent.to_dict(), cycle.to_dict())
    finally:
        tree.destroy()


@pytest.mark.parametrize("progress,expected", [
    ({"B1": dict(filled=100, fee=0, tax=0, fee_known=True, tax_known=True)}, (0, 0)),
    ({"B1": dict(filled=100, fee=0, tax=0)}, (None, None)),
    ({"B1": dict(filled=100, fee=1000, tax=0, fee_known=True, tax_known=False)}, (1000, None)),
    ({"B1": dict(filled=50, fee=1000, tax=1000, fee_known=True, tax_known=True)}, (None, None)),
    ({"B1": dict(filled=100, fee=float("nan"), tax=1000, fee_known=True, tax_known=True)}, (None, 1000)),
    ({"B1": dict(filled="bad", fee=1000, tax=1000)}, (None, None)),
    ({"B1": dict(filled=50, fee=100, tax=200, fee_known=True, tax_known=True),
      "B2": dict(filled=50, fee=300, tax=400, fee_known=True, tax_known=True)}, (400, 600)),
])
def test_sell_costs_need_complete_fill_coverage_and_explicit_zero_confirmation(progress, expected):
    intent = OrderIntent("S", "CTS", "SELL", 100, "MARKET", filled_quantity=100,
                         details={"broker_progress": progress})
    before = deepcopy(intent.to_dict())
    assert sell_fill_costs(intent) == expected
    assert before == intent.to_dict()


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_partial_market_buy_groups_under_position_without_counting_pending_as_owned(ui_root, mode):
    subject, tree, intent, cycle, position, _items, _cycles = partial_subject(ui_root, mode)
    before = (deepcopy(intent.to_dict()), deepcopy(cycle.to_dict()), deepcopy(position))
    try:
        subject._render_tables({})
        parent, = tree.get_children()
        child, = tree.get_children(parent)
        assert child == "LOCAL:buy-500"
        assert "tree" in tuple(map(str, tree["show"]))
        assert tree.item(parent, "open")
        assert "KL 400" in tree.item(parent, "values")[2]
        assert "BÁN ĐƯỢC 0 CP · CHỜ VỀ 400 CP" in tree.item(parent, "values")[7]
        assert "KL 500" in tree.item(child, "values")[2]
        progress = tree.item(child, "values")[7].splitlines()
        assert progress[0].endswith("Khớp 400/500")
        assert progress[1].startswith("CÒN 100 CHỜ KHỚP")
        actions = subject._running_row_actions[mode]
        assert actions[parent]["kind"] == "position" and not actions[parent]["cancellable"]
        assert actions[child]["broker_order_id"] == "B1"
        assert actions[child]["cancellable"] == (mode == "REAL")
        assert before == (intent.to_dict(), cycle.to_dict(), position)
    finally:
        tree.destroy()


@pytest.mark.parametrize("mismatch", ["trade", "package", "ambiguous", "unbound"])
def test_order_is_not_grouped_with_unverified_or_ambiguous_position(ui_root, mismatch):
    subject, tree, intent, _cycle, position, _items, _cycles = partial_subject(ui_root)
    if mismatch == "trade":
        intent.trade_id = "different-trade"
    elif mismatch == "package":
        intent.loan_package_id = "2"
    elif mismatch == "ambiguous":
        intent.loan_package_id = ""
        subject.snapshots["REAL"][1].append({**position, "loanPackageId": "2"})
    else:
        intent.trade_id = ""
    try:
        subject._render_tables({})
        assert tree.parent("LOCAL:buy-500") == ""
        assert "LOCAL:buy-500" in tree.get_children()
    finally:
        tree.destroy()


def test_collapsed_group_keeps_child_selection_and_updates_cancel_permission(ui_root, monkeypatch):
    subject, tree, intent, _cycle, _position, _items, _cycles = partial_subject(ui_root)
    try:
        subject._render_tables({})
        parent, = tree.get_children()
        child, = tree.get_children(parent)
        tree.selection_set(child)
        tree.focus(child)
        tree.item(parent, open=False)
        monkeypatch.setattr(tree, "insert", lambda *_args, **_kwargs: pytest.fail("reinserted child"))
        monkeypatch.setattr(tree, "delete", lambda *_args: pytest.fail("deleted child"))
        for _ in range(3):
            subject._render_tables({})
        intent.status = "CANCEL_PENDING"
        subject._render_tables({})
        assert not tree.item(parent, "open")
        assert tree.selection() == (child,) and tree.focus() == child
        assert tree.get_children(parent) == (child,)
        assert "CHỜ XÁC NHẬN HỦY" in tree.item(child, "values")[7]
        assert "CÒN 100" in tree.item(child, "values")[7]
        assert not subject._running_row_actions["REAL"][child]["cancellable"]
    finally:
        tree.destroy()


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_parent_exit_child_shows_cancel_pending_and_locked_remainder(ui_root, mode):
    subject, tree, intent, cycle, _position, _items, _cycles = partial_subject(ui_root, mode)
    intent.status = "CANCEL_PENDING"
    intent.cancel_requested = True
    intent.details = {"parent_exit_order_id": "E-SELL", "buy_remainder_closed": True}
    try:
        subject._render_tables({})
        parent, = tree.get_children()
        child, = tree.get_children(parent)
        status = tree.item(child, "values")[7]
        assert "LƯỢT MẸ ĐANG THOÁT" in status and "CHỜ XÁC NHẬN HỦY" in status
        assert "CÒN 100" in status and "KHÓA MUA NỐT" in status
        assert cycle.open_quantity == 400
        assert not subject._running_row_actions[mode][child]["cancellable"]
    finally:
        tree.destroy()


def test_child_stays_visible_when_position_snapshot_disappears_then_returns(ui_root):
    subject, tree, intent, _cycle, position, _items, _cycles = partial_subject(ui_root)
    try:
        subject._render_tables({})
        child = "LOCAL:buy-500"
        tree.selection_set(child)
        subject.snapshots["REAL"] = ({}, [], [])
        subject._render_tables({})
        assert tree.get_children() == (child,)
        assert tree.selection() == (child,)
        assert subject._running_row_actions["REAL"][child]["broker_order_id"] == "B1"
        subject.snapshots["REAL"] = ({}, [position], [])
        subject._render_tables({})
        parent, = tree.get_children()
        assert tree.get_children(parent) == (child,)
        assert tree.selection() == (child,)
        assert tree.item(parent, "open")
        intent.status = "FILLED"
        subject.snapshots["REAL"] = ({}, [], [])
        subject._render_tables({})
        assert not tree.get_children() and not tree.exists(child)
        assert not tree.selection()
    finally:
        tree.destroy()


@pytest.mark.parametrize("status", ["FILLED", "CANCELLED"])
def test_filled_child_disappears_but_cancelled_result_stays_visible(ui_root, status):
    subject, tree, intent, _cycle, position, _items, _cycles = partial_subject(ui_root)
    try:
        subject._render_tables({})
        parent, = tree.get_children()
        tree.selection_set(parent, "LOCAL:buy-500")
        intent.status = status
        if status == "FILLED":
            intent.filled_quantity, intent.remaining_quantity = 500, 0
            position["openQuantity"] = 500
        subject._render_tables({})
        assert tree.get_children() == (parent,)
        if status == "FILLED":
            assert not tree.get_children(parent) and not tree.exists("LOCAL:buy-500")
            assert tree.selection() == (parent,)
            assert set(subject._running_row_actions["REAL"]) == {parent}
        else:
            assert tree.get_children(parent) == ("LOCAL:buy-500",)
            assert "ĐÃ HỦY" in tree.item("LOCAL:buy-500", "values")[7]
            assert not subject._running_row_actions["REAL"]["LOCAL:buy-500"]["cancellable"]
        assert f"KL {500 if status == 'FILLED' else 400}" in tree.item(parent, "values")[2]
    finally:
        tree.destroy()


def test_settlement_wait_is_not_presented_as_unfilled_order(ui_root):
    subject, tree, _intent, _cycle, position, items, _cycles = partial_subject(ui_root)
    items.clear()
    position.update(openQuantity=500, tradeQuantity=400)
    try:
        subject._render_tables({})
        parent, = tree.get_children()
        text = tree.item(parent, "values")[7]
        assert "BÁN ĐƯỢC 400 CP · CHỜ VỀ 100 CP" in text
        assert "CHỜ KHỚP" not in text
        assert not tree.get_children(parent)
        assert not subject._running_row_actions["REAL"][parent]["cancellable"]
    finally:
        tree.destroy()


def test_multiple_children_reorder_without_losing_selection(ui_root):
    subject, tree, intent, _cycle, _position, items, _cycles = partial_subject(ui_root)
    another = OrderIntent.from_dict({**intent.to_dict(), "id": "another", "broker_order_id": "B2"})
    items.append(another)
    try:
        subject._render_tables({})
        parent, = tree.get_children()
        assert tree.get_children(parent) == ("LOCAL:another", "LOCAL:buy-500")
        tree.selection_set("LOCAL:buy-500")
        items.reverse()
        subject._render_tables({})
        assert tree.get_children(parent) == ("LOCAL:buy-500", "LOCAL:another")
        assert tree.selection() == ("LOCAL:buy-500",)
        assert subject._running_row_actions["REAL"]["LOCAL:buy-500"]["broker_order_id"] == "B1"
    finally:
        tree.destroy()


def test_cancel_selected_child_targets_original_broker_order_and_keeps_filled_stock(
    ui_root, tmp_path, monkeypatch,
):
    import viking_v2.dashboard.actions as actions_module

    subject, tree, intent, cycle, position, _items, _cycles = partial_subject(ui_root)
    queue = OrderQueue(tmp_path / "orders.json")
    queue.add(intent)
    subject.queue = queue
    cancelled = []

    def cancel_order(order_id):
        cancelled.append(order_id)
        return BrokerOrderResult(True, "Cancelled", order_id=order_id)

    subject.real = SimpleNamespace(has_trading_token=lambda: True, cancel_order=cancel_order)
    subject.tabs = SimpleNamespace(get=lambda: "CKCS REAL")
    subject._io_executor = SimpleNamespace(submit=lambda callback: callback())
    subject._post_ui = lambda callback: callback()
    subject._log = lambda *_: None
    subject._refresh_local = lambda: None
    monkeypatch.setattr(actions_module.messagebox, "askyesno", lambda *_args, **_kwargs: True)
    try:
        subject._render_tables({})
        parent, = tree.get_children()
        tree.selection_set(parent)
        DashboardActionsMixin._cancel_selected(subject)
        assert cancelled == []
        tree.selection_set("LOCAL:buy-500")
        DashboardActionsMixin._cancel_selected(subject)
        assert cancelled == ["B1"]
        pending = queue.get(intent.id)
        assert pending.status == "CANCEL_PENDING"
        assert pending.filled_quantity == 400 and pending.remaining_quantity == 100
        assert cycle.open_quantity == position["openQuantity"] == 400
        subject._render_tables({})
        DashboardActionsMixin._cancel_selected(subject)
        assert cancelled == ["B1"]
    finally:
        tree.destroy()
