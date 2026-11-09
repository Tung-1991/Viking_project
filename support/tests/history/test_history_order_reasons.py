"""History reasons come from the original order, not current rules or status."""
from copy import deepcopy
import csv
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from support.tests.history.test_trade_history_display import broker, cycle, epoch, local
from viking_v2.dashboard.trade_history import history_groups
from viking_v2.dashboard.windows import HistoryPopup
from viking_v2.models import OrderIntent
from viking_v2.storage import CSVOrderJournal


def first_order(groups):
    return groups[0]["trades"][0]["events"][0]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("reason,caption", [
    ("STOP_LOSS", "SL · Cắt lỗ"), ("TAKE_PROFIT", "TP · Chốt lời"),
    ("INDICATOR_EXIT", "E · Thoát theo chỉ báo"),
    ("DYNAMIC_PROTECTION", "DYNAMIC · Bảo vệ lãi"),
    ("NORMAL_PROTECTION", "ARM · Bảo vệ lãi"),
    ("MANUAL_CLOSE_SELECTED", "Bán tay · Bán đã chọn"),
    ("MANUAL_BUY", "Mua tay"), ("CUSTOM_REASON", "CUSTOM_REASON"),
    ("STOP_LOSS+INDICATOR_EXIT", "SL · Cắt lỗ + E · Thoát theo chỉ báo"),
])
def test_original_reason_is_visible_on_order_audit_and_collapsed_groups(mode, reason, caption):
    row = local("FILLED", fill=600, execution_mode=mode, reason=reason)
    position = cycle()
    position.execution_mode = mode
    before = deepcopy(row), position.to_dict()
    day, = history_groups([row], [], [position], mode)
    trade, = day["trades"]
    order, = trade["events"]
    assert all(item["values"][9] == caption for item in [day, trade, order, *order["details"]])
    assert f"Mã lý do đã lưu: {reason}" in order["detail"]
    assert (row, position.to_dict()) == before


def test_old_or_remote_only_orders_do_not_invent_reason_from_filled_status_or_message():
    groups = history_groups([local("FILLED", fill=600)], [broker(message="Success")], [cycle()], "REAL")
    order = first_order(groups)
    assert order["values"][9] == "Chưa lưu lý do"
    assert "không suy đoán" in order["detail"]
    assert order["values"][8] == "KHỚP HẾT" and "Success" in order["detail"]


@pytest.mark.parametrize("change,linked", [({}, True), ({"execution_mode": "PAPER"}, False),
                                         ({"symbol": "CTS"}, False), ({"side": "SELL"}, False),
                                         ({"trade_id": "OTHER"}, False), ({"id": "OTHER"}, False)])
def test_legacy_journal_gets_reason_only_from_matching_persisted_request(change, linked):
    data = dict(id="C1", symbol="HDB", side="BUY", quantity=600, order_type="MARKET",
                execution_mode="REAL", trade_id="T1", source="BOT", reason="BUY_SIGNAL")
    intent = OrderIntent(**{**data, **change})
    before = intent.to_dict()
    order = first_order(history_groups([local("FILLED", fill=600)], [], [cycle()], "REAL", intents=[intent]))
    assert order["values"][9] == ("Mua · Tín hiệu BUY" if linked else "Chưa lưu lý do")
    assert intent.to_dict() == before


def test_different_order_reasons_are_kept_in_daily_summary_and_details():
    rows = [local("FILLED", fill=600, reason="BUY_SIGNAL"),
            local("FILLED", side="SELL", cache_id="SELL", broker_order_id="99", fill=600,
                  timestamp=epoch(clock="14:20:00"), reason="INDICATOR_EXIT")]
    day, = history_groups(rows, [], [cycle()], "REAL")
    trade, = day["trades"]
    assert day["values"][9] == trade["values"][9] == "Nhiều lý do (2)"
    assert "Mua · Tín hiệu BUY" in trade["detail"] and "E · Thoát theo chỉ báo" in trade["detail"]
    assert {order["values"][9] for order in trade["events"]} == {"Mua · Tín hiệu BUY", "E · Thoát theo chỉ báo"}


def test_new_reason_survives_old_csv_and_monthly_archive_schema_upgrade(tmp_path):
    path = tmp_path / "orders.csv"
    old_fields = CSVOrderJournal.FIELDS[:-1]
    old = {key: local("FILLED", fill=600).get(key, "") for key in old_fields}
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=old_fields)
        writer.writeheader()
        writer.writerow(old)
    from viking_v2.storage import MonthlyExcelArchive
    archive = MonthlyExcelArchive(path, old_fields, "LỆNH")
    assert archive.append(old)
    archive.marker_path.write_text("already bootstrapped", encoding="utf-8")
    journal = CSVOrderJournal(path)
    intent = OrderIntent("SELL", "HDB", "SELL", 400, "MARKET", execution_mode="REAL",
                         trade_id="T1", reason="INDICATOR_EXIT")
    journal.append_event(dict(ts=epoch(16, "13:45:52"), intent=intent.to_dict(),
                              result=dict(order_id="215832", status="FILLED", message="FILLED")))
    rows = CSVOrderJournal(path).read_all()
    assert len(rows) == 2 and rows[0]["reason"] == "" and rows[1]["reason"] == "INDICATOR_EXIT"
    assert all(rows[0][key] == str(value) for key, value in old.items())
    order = first_order(history_groups(rows, [], [cycle()], "REAL"))
    assert order["values"][9] == "E · Thoát theo chỉ báo"  # No surviving queue is needed.
    book = load_workbook(journal.excel_archive.path_for(epoch()), read_only=True)
    try:
        sheet = book["LỆNH"]
        assert tuple(cell.value for cell in sheet[1]) == CSVOrderJournal.FIELDS
        assert sheet.max_row == 3 and sheet.cell(3, len(CSVOrderJournal.FIELDS)).value == "INDICATOR_EXIT"
    finally:
        book.close()


def test_history_reason_column_and_full_copy_survive_refresh_without_changing_signal_tab(ui_root, tmp_path):
    reason = ("Lý do đã ghi " + "chi tiết " * 20).rstrip()
    groups = history_groups([local("FILLED", fill=600, reason=reason)], [], [cycle()], "REAL")
    trace = SimpleNamespace(path=tmp_path / "trace.sqlite3", read=lambda **_: [])
    popup = HistoryPopup(ui_root, lambda mode: groups if mode == "REAL" else [], trace_store=trace)
    try:
        tree = popup.trees["REAL"]
        signal_columns = popup.signal_tree.cget("columns")
        assert tree.heading("reason", "text") == "LÝ DO"
        order = first_order(groups)["id"]
        assert tree.set(order, "reason").endswith("…")
        tree.selection_set(order)
        tree.item(order, open=True)
        popup._trade_selection_changed("REAL")
        assert reason in popup.trade_details["REAL"].get("1.0", "end")
        popup._copy_trade_row("REAL")
        assert reason in popup.top.clipboard_get()
        popup.refresh()
        assert tree.selection() == (order,) and tree.item(order, "open")
        assert popup.signal_tree.cget("columns") == signal_columns
        assert reason in popup.trade_details["REAL"].get("1.0", "end")
    finally:
        popup.close()
