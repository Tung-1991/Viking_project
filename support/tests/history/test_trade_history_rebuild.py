"""History regressions: daily scope, partial sells, missing evidence and UI state."""
from copy import deepcopy
from types import SimpleNamespace

import customtkinter as ctk
import pytest
from tkinter import ttk

from support.tests.history.test_trade_history_display import broker, cycle, epoch, local
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.dashboard.trade_history import history_groups
from viking_v2.dashboard.ui_compat import NativeFontMetrics
from viking_v2.dashboard.windows import HistoryPopup
from viking_v2.models import TradeCycle
from viking_v2.storage import CSVOrderJournal


def orders(groups):
    return [order for day in groups for trade in day["trades"] for order in trade["events"]]


def test_buy_and_partial_sells_keep_their_actual_days_and_current_remaining_stock():
    rows = [local("FILLED", day=14, fill=600, fill_price_vnd=22650),
            local("FILLED", day=15, fill=100, broker_order_id="163842", cache_id="S1", side="SELL",
                  quantity=100, timestamp=epoch(15, "13:00:08"), fill_price_vnd=23150),
            local("FILLED", day=15, fill=100, broker_order_id="164322", cache_id="S2", side="SELL",
                  quantity=100, timestamp=epoch(15, "13:00:33"), fill_price_vnd=23150)]
    position = cycle(sold_quantity=200)
    position.open_quantity = 400
    before = deepcopy((rows, position.to_dict()))
    groups = history_groups(rows, [], [position], "REAL")
    assert [day["id"] for day in groups] == ["day:2026-10-15", "day:2026-10-14"]
    assert [len(orders([day])) for day in groups] == [2, 1]
    assert [row["values"][1] for row in orders(groups)] == ["164322", "163842", "236032"]
    assert groups[0]["trades"][0]["values"][8] == "ĐANG GIỮ 400 CP"
    assert "mua 600 · bán 200 · còn 400 CP" in groups[0]["trades"][0]["detail"]
    assert (rows, position.to_dict()) == before


def test_closed_trade_pnl_is_counted_once_and_daily_costs_do_not_repeat_lifetime_fees():
    rows = [local("FILLED", day=14, fill=600, fee=16000, fee_known=True, fill_price_vnd=22650),
            local("FILLED", day=15, fill=600, side="SELL", broker_order_id="SELL", cache_id="S1",
                  fee=17000, tax=13000, fee_known=True, tax_known=True, fill_price_vnd=23150)]
    position = TradeCycle("T1", "HDB", execution_mode="REAL", entry_quantity=600, sold_quantity=600,
                          status="CLOSED", avg_entry_price=22.65, avg_exit_price=23.15,
                          buy_notional=13590000, sell_notional=13890000, fees_paid=46000,
                          net_pnl=254000, opened_at=epoch(14), closed_at=epoch(15))
    groups = history_groups(rows, [], [position], "REAL")
    assert [day["values"][6] for day in groups] == ["30,000", "16,000"]
    assert [day["values"][7] for day in groups] == ["254,000", "CHƯA CHỐT"]
    assert sum(trade["closed"] for day in groups for trade in day["trades"]) == 1


def test_next_day_cost_adjustment_stays_with_original_order_and_full_dates_are_available():
    rows = [local("FILLED", day=14, fill=600, fee=16000, fill_price_vnd=22650),
            local("COST_ADJUSTMENT", day=15, fee=-1000, event_id="cost")]
    groups = history_groups(rows, [], [cycle(fees_paid=15000)], "REAL")
    assert [day["id"] for day in groups] == ["day:2026-10-14"]
    order, = orders(groups)
    assert order["filled"] == 600 and order["costs"] == 15000
    assert "14/10/2026" in order["detail"] and "15/10/2026" in order["detail"]
    assert order["values"][8] == "KHỚP HẾT"


@pytest.mark.parametrize("status,caption", [("PendingCancel", "CHỜ XÁC NHẬN HỦY"),
                                           ("Cancelled", "ĐÃ HỦY PHẦN DƯ"), ("Expired", "HẾT HIỆU LỰC PHẦN DƯ")])
def test_partial_cancel_keeps_filled_stock_and_distinguishes_pending_confirmation(status, caption):
    row = local(status, fill=200, fill_delta_quantity=200, fill_price_vnd=22650)
    order, = orders(history_groups([row], [], [cycle()], "REAL"))
    assert order["values"][3:6] == ("600", "200", "400")
    assert order["values"][8] == caption
    if status != "PendingCancel":
        assert "không còn chờ khớp" in order["detail"]


def test_remote_fee_is_used_once_even_when_local_fee_missing_and_mirrors_repeat():
    row = local("FILLED", fill=600)
    remote = broker(fee=16308)
    order, = orders(history_groups([row], [remote, deepcopy(remote)], [cycle()], "REAL"))
    assert order["costs"] == 16308 and order["values"][6] == "16,308"
    assert len(order["details"]) == 2


def test_pending_zero_cost_does_not_confirm_costs_for_later_fill_and_sell_tax_is_separate():
    rows = [local(fee_known=True), local("FILLED", fill=600, fee_known=False)]
    order, = orders(history_groups(rows, [], [cycle()], "REAL"))
    assert order["values"][6] == "CHỜ DNSE"
    order, = orders(history_groups([local("FILLED", fill=600, side="SELL", fee=1000, fee_known=True)], [], [cycle()], "REAL"))
    assert order["values"][6] == "1,000 + CHỜ" and "thuế" in order["detail"]


def test_unknown_fill_price_is_not_replaced_with_limit_or_position_average():
    row = local("FILLED", fill=600, limit_price=23.5)
    order, = orders(history_groups([row], [], [cycle()], "REAL"))
    assert order["values"][2] == "—" and "Chưa có giá khớp" in order["detail"]
    assert "23,500" in order["detail"]


def test_overfilled_evidence_is_not_silently_clamped():
    row = local("PARTIAL", fill=700, fill_delta_quantity=700)
    order, = orders(history_groups([row], [], [cycle()], "REAL"))
    assert order["values"][4] == "700" and order["reconcile"]


def test_same_id_different_loan_package_is_not_attached_to_local_trade():
    position = cycle(loan_package_id="CASH")
    groups = history_groups([local()], [broker(loanPackageId="MARGIN")], [position], "REAL")
    assert sum(len(day["trades"]) for day in groups) == 2
    assert len(orders(groups)) == 2


def test_cycle_with_rotated_journal_still_shows_and_explains_missing_orders():
    position = cycle(opened_at=epoch(12))
    groups = history_groups([], [], [position], "REAL")
    assert groups[0]["id"] == "day:2026-10-12"
    assert "Thiếu nhật ký" in groups[0]["trades"][0]["detail"]
    assert groups[0]["trades"][0]["values"][6] == "—"
    assert groups[0]["values"][6] == "—"


def test_later_local_cost_correction_is_not_replaced_by_stale_broker_cost():
    rows = [local("FILLED", fill=600, fee=16000, fill_price_vnd=22650),
            local("COST_ADJUSTMENT", day=13, fee=-1000, fee_known=True)]
    order, = orders(history_groups(rows, [broker(fee=16000)], [cycle()], "REAL"))
    assert order["costs"] == 15000 and order["values"][6] == "15,000"


def test_local_request_id_is_not_presented_as_dnse_order_id():
    order, = orders(history_groups([local("CANCELLED", broker_order_id="", cache_id="LOCAL-REQUEST")], [], [cycle()], "REAL"))
    assert order["values"][1] == "—" and "LOCAL-REQUEST" in order["detail"]


def test_old_fee_confirmation_does_not_confirm_a_later_partial_fill():
    rows = [local("PARTIAL", fill=100, fee=0, fee_known=False, timestamp=epoch(12, "14:00:00")),
            local("COST_ADJUSTMENT", fee=0, fee_known=True, timestamp=epoch(12, "14:01:00")),
            local("PARTIAL", fill=100, fee=0, fee_known=False, timestamp=epoch(12, "14:02:00"))]
    order, = orders(history_groups(rows, [], [cycle()], "REAL"))
    assert order["filled"] == 200 and order["pending_fee"]


@pytest.mark.parametrize("book,unit,price,expected", [("REAL", "VND", 500, "500"),
                                                    ("PAPER", "BOARD", 22.65, "22,650")])
def test_broker_price_units_are_explicit_including_stocks_under_1000_vnd(book, unit, price, expected):
    order, = orders(history_groups([], [broker(averagePrice=price, price_unit=unit)], [], book))
    assert order["values"][2] == expected


def test_remote_missing_fill_quantity_is_not_displayed_as_confirmed_zero():
    raw = broker(orderStatus="Partial")
    del raw["fillQuantity"]
    order, = orders(history_groups([], [raw], [], "REAL"))
    assert order["values"][4:6] == ("—", "—")


def test_cancelled_broker_partial_fill_keeps_cancellation_when_local_fill_is_missing():
    order, = orders(history_groups([local()], [broker(fillQuantity=200, orderStatus="Cancelled")], [cycle()], "REAL"))
    assert order["values"][8] == "ĐÃ HỦY · CHỜ ĐỐI SOÁT" and order["filled"] == 200


def test_provider_reads_all_retained_events_and_combines_history_with_current_snapshot(tmp_path):
    journal = CSVOrderJournal(tmp_path / "orders.csv")
    import csv
    rows = [local("FILLED", fill=600, fill_delta_quantity=600, fill_price_vnd=22650, fee=16308, fee_known=True)]
    rows.extend(local("COST_ADJUSTMENT", event_id=f"cost:{index}") for index in range(305))
    with journal.path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=journal.FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    app = DashboardActionsMixin()
    app.bridge = SimpleNamespace(history_csv_path=journal.path)
    app.trade_state = SimpleNamespace(list_cycles=lambda: [cycle()])
    app.histories = {"REAL": [broker()]}
    app.snapshots = {"REAL": ({}, [], [broker(id="20261012_999", side="NS", fillQuantity=0, orderStatus="Pending")])}
    result = app._history_popup_groups("REAL")
    displayed = orders(result)
    assert len(displayed) == 2
    buy = next(order for order in displayed if order["side"] == "BUY")
    assert buy["filled"] == 600 and buy["costs"] == 16308 and len(buy["details"]) == 307


@pytest.mark.parametrize("scale", [1., 1.5])
def test_history_columns_details_copy_refresh_and_dpi_preserve_signal_tab(ui_root, tmp_path, scale):
    original_tk_scale = ui_root.tk.call("tk", "scaling")
    ctk.set_widget_scaling(scale)
    trace = SimpleNamespace(path=tmp_path / "trace.sqlite3", read=lambda **_: [])
    calls = []
    groups = history_groups([local(), local("FILLED", fill=600)], [broker()], [cycle()], "REAL")
    popup = HistoryPopup(ui_root, lambda mode: groups if mode == "REAL" else [], initial_mode="REAL",
                         trace_store=trace, on_refresh=lambda: calls.append("refresh"))
    try:
        tree = popup.trees["REAL"]
        ui_root.update()
        order = orders(groups)[0]["id"]
        audit = tree.get_children(order)[0]
        tree.item(order, open=True)
        tree.selection_set(audit)
        tree.focus(audit)
        popup._trade_selection_changed("REAL")
        assert "12/10/2026" in popup.trade_details["REAL"].get("1.0", "end")
        popup._copy_trade_row("REAL")
        assert "236032" in popup.top.clipboard_get()
        popup._request_history_refresh()
        assert calls == ["refresh"] and tree.selection() == (audit,) and tree.focus() == audit
        assert tree.item(order, "open")
        font = NativeFontMetrics(tree, ttk.Style().lookup("History.Treeview", "font"))
        heading = NativeFontMetrics(tree, ttk.Style().lookup("History.Treeview.Heading", "font"))
        for key, title, _width, _anchor in popup.COLUMNS:
            assert font.measure(tree.set(order, key)) + 12 <= tree.column(key, "width")
            assert heading.measure(title) + 12 <= tree.column(key, "width")
        signal_columns = popup.signal_tree.cget("columns")
        signal_style = ttk.Style().lookup("Signal.Treeview", "font")
        ui_root.tk.call("tk", "scaling", 2.5)
        ctk.set_widget_scaling(scale * 1.2)
        popup._style_trade_history()
        assert popup.signal_tree.cget("columns") == signal_columns
        assert ttk.Style().lookup("Signal.Treeview", "font") == signal_style
        popup.tabs.set("TÍN HIỆU")
        popup._request_history_refresh()
        assert calls == ["refresh"]
    finally:
        popup.close()
        ctk.set_widget_scaling(1.)
        ui_root.tk.call("tk", "scaling", original_tk_scale)


def test_screenshot_scenario_is_split_into_days_with_current_stock_and_readable_details(ui_root, tmp_path):
    rows = [local("FILLED", day=14, fill=600, fill_price_vnd=22650, timestamp=epoch(14, "14:09:49")),
            local("CANCELLED", day=15, side="SELL", broker_order_id="", cache_id="CANCEL1", timestamp=epoch(15, "13:00:00")),
            local("CANCELLED", day=15, side="SELL", broker_order_id="", cache_id="CANCEL2", timestamp=epoch(15, "13:44:20")),
            local("FILLED", day=15, fill=100, side="SELL", broker_order_id="163842", cache_id="S1",
                  quantity=100, fill_price_vnd=23150, timestamp=epoch(15, "13:00:08")),
            local("FILLED", day=15, fill=100, side="SELL", broker_order_id="164322", cache_id="S2",
                  quantity=100, fill_price_vnd=23150, timestamp=epoch(15, "13:00:33")),
            local("PENDING", day=15, symbol="CTS", trade_id="T2", cache_id="CTS1", broker_order_id="278252",
                  quantity=300, timestamp=epoch(15, "14:00:02"))]
    position = cycle(sold_quantity=200, opened_at=epoch(14, "14:09:49"))
    position.open_quantity = 400
    groups = history_groups(rows, [], [position], "REAL")
    trace = SimpleNamespace(path=tmp_path / "trace.sqlite3", read=lambda **_: [])
    popup = HistoryPopup(ui_root, lambda book: groups if book == "REAL" else [], initial_mode="REAL", trace_store=trace)
    try:
        tree = popup.trees["REAL"]
        tree.selection_set("trade:2026-10-15:T1")
        popup._trade_selection_changed("REAL")
        assert "mua 600 · bán 200 · còn 400 CP" in popup.trade_details["REAL"].get("1.0", "end")
        assert "ĐANG GIỮ 400 CP" == tree.set("trade:2026-10-15:T1", "status")
        assert len(tree.get_children("trade:2026-10-15:T1")) == 4
        assert len(tree.get_children("trade:2026-10-14:T1")) == 1
        import os
        if folder := os.environ.get("VIKING_TRADE_HISTORY_PREVIEW"):
            from pathlib import Path
            from PIL import ImageGrab
            import time
            target = Path(folder)
            target.mkdir(parents=True, exist_ok=True)
            popup.top.geometry("1220x660+10+10")
            popup.top.lift()
            popup.top.update()
            time.sleep(.3)
            popup.top.update()
            ImageGrab.grab(window=int(popup.top.wm_frame(), 0)).save(target / "history.png")
    finally:
        popup.close()
