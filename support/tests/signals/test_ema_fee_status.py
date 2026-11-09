"""Synthetic offline cases for the ambiguous EMA / fee labels in the 16-Oct UI."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from support.tests.signals.test_ema_fill_consumption import setup, submission
from support.tests.history.test_trade_history_display import epoch
from support.tests.signals.test_va_scan_cycle import BUY
from viking_v2.config import AppSettings
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.dashboard.ema_status import cross_order_status
from viking_v2.storage import DailyFeeTracker, CSVOrderJournal


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
def test_legacy_cross_can_explain_an_accounted_fill_without_resetting_unknown_counts(tmp_path, monkeypatch, book):
    planner, queue, row, plan, execution = setup(tmp_path, monkeypatch, book)
    intent = plan().intent
    submission(execution, intent, "PARTIAL", filled=100)
    legacy = {**row, "used": True, "state": "SESSION_USED"}
    orders, cycles = queue.list_all(), planner.trades.list_cycles()
    before = deepcopy((legacy, [o.to_dict() for o in orders], [c.to_dict() for c in cycles]))
    status = cross_order_status(legacy, symbol="TEST", book=book, orders=orders, cycles=cycles)
    assert status["label"] == "ĐÃ MUA" and "100 CP" in status["hint"]
    assert (legacy, [o.to_dict() for o in orders], [c.to_dict() for c in cycles]) == before
    assert "va_count_reset" not in legacy


@pytest.mark.parametrize("mismatch", ["watch", "cross", "book", "symbol", "order", "trade", "ledger", "unaccounted"])
def test_legacy_fill_label_requires_exact_crossing_order_and_ledger(tmp_path, monkeypatch, mismatch):
    planner, queue, row, plan, execution = setup(tmp_path, monkeypatch, "REAL")
    intent = plan().intent
    submission(execution, intent, "FILLED", filled=intent.quantity)
    legacy = {**row, "used": True}
    orders, cycles = queue.list_all(), planner.trades.list_cycles()
    if mismatch == "watch":
        legacy["watch_id"] = "other"
    elif mismatch == "cross":
        legacy["cross_id"] = "other"
    elif mismatch == "book":
        orders[0].execution_mode = "PAPER"
    elif mismatch == "symbol":
        orders[0].symbol = "HDB"
    elif mismatch == "order":
        legacy["used_order_id"] = "other"
    elif mismatch == "trade":
        orders[0].trade_id = "other"
    elif mismatch == "ledger":
        cycles[0].entry_order_ids = []
    else:
        orders[0].details["fill_accounting_reconcile_required"] = True
    result = cross_order_status(legacy, symbol="TEST", book="REAL", orders=orders, cycles=cycles)
    assert result["label"] == "LỆNH CŨ CHƯA RÕ"


@pytest.mark.parametrize("status,caption", [("PENDING", "BUY ĐÃ XẾP"), ("WORKING", "BUY CHỜ KHỚP"),
                                          ("UNKNOWN", "LỆNH CHƯA RÕ"), ("CANCELLED", None),
                                          ("REJECTED", None), ("EXPIRED", None)])
def test_zero_fill_order_status_does_not_claim_signal_consumption(tmp_path, monkeypatch, status, caption):
    planner, queue, row, plan, _ = setup(tmp_path, monkeypatch, "REAL")
    intent = plan().intent
    queue._update(intent.id, status=status)
    before = deepcopy(planner.rule_state.session_cross("TEST", "REAL"))
    result = cross_order_status(row, symbol="TEST", book="REAL", orders=queue.list_all())
    assert result.get("label") == caption
    assert planner.rule_state.session_cross("TEST", "REAL") == before and not before.get("used")


def test_native_legacy_preview_joins_fill_and_explains_missing_counter(ui_root, tmp_path, monkeypatch):
    import customtkinter as ctk
    from viking_v2.dashboard.panels import DashboardPanelsMixin
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: BUY)
    planner, queue, row, plan, execution = setup(tmp_path, monkeypatch, "REAL")
    intent = plan().intent
    submission(execution, intent, "FILLED", filled=intent.quantity)
    top = ctk.CTkToplevel(ui_root)
    view = DashboardPanelsMixin()
    view.settings = AppSettings()
    view.symbol, view.mode = SimpleNamespace(get=lambda: "TEST"), SimpleNamespace(get=lambda: "REAL")
    view.queue, view.trade_state = queue, planner.trades
    view._build_order_preview_tab(top)
    try:
        view._render_ema_cross_preview({"ema_cross": {**row, "used": True}})
        assert view.preview_ema_entry_gate._viking_full_gate_text == "EMA CẮT: ĐÃ MUA"
        assert view.preview_rule_cross_counts.cget("text") == "0 CP · 0 LẦN CẮT"
        assert view.preview_rule_cross_scope.cget("text") == "14–16/10 · TỪ 10/10"
        view.preview_ema_view_swap.invoke()  # The retained 13-Oct crossing is outside the X=3 window.
        assert view.preview_rule_cross_counts.cget("text") == "0 CP · 1 LẦN CẮT"
        assert "đã ghi nhận khớp" in view._ema_cross_hint()
        assert "1 lên + 0 xuống" in view._ema_memory_preview_hint()
    finally:
        top.destroy()


def test_two_filled_orders_with_missing_costs_show_count_then_confirmed_total(tmp_path, monkeypatch):
    # These are synthetic journal events, not a DNSE snapshot from the user's VM.
    journal = CSVOrderJournal(tmp_path / "orders.csv")
    now = epoch(16, "14:10:00")
    from datetime import datetime
    from viking_v2.trading.market import VN_TZ
    monkeypatch.setattr("viking_v2.dashboard.daily_costs.datetime", SimpleNamespace(
        now=lambda *_: datetime.fromtimestamp(now, VN_TZ)))
    for oid, symbol, quantity in (("BUYHDB", "HDB", 200), ("BUYCTS", "CTS", 300)):
        journal.append_event(dict(ts=now - 60, intent=dict(execution_mode="REAL", id=oid, symbol=symbol, side="BUY", filled_quantity=quantity),
            result=dict(order_id=oid, status="FILLED", raw=dict(fillQuantity=quantity, fee_known=False,
                        averagePrice=22750 if symbol == "HDB" else 21150, price_unit="VND"))))
    tracker = DailyFeeTracker(journal.path, tmp_path / "stats.json")
    app = DashboardActionsMixin()
    app.mode = SimpleNamespace(get=lambda: "REAL")
    app.settings, app.account_id = AppSettings(), "OFFLINE"
    app.snapshots = {"REAL": ({"netAssetValue": 50_000_000, "availableCash": 30_097_511}, [], [])}
    app.trade_state = SimpleNamespace(list_cycles=lambda: [])
    app.daily_fees = SimpleNamespace(history=tracker.history,
                                    summary=lambda *_a, **_kw: tracker.display_summary("REAL", now=now))
    app._fee_rates = {("HDB", "BUY"): .0012, ("CTS", "BUY"): .0012}
    class Label:
        def configure(self, **values):
            self.values = values
    for name in ("equity", "equity_title", "account", "pnl", "cash"):
        setattr(app, f"lbl_{name}", Label())
    app._paint_account()
    assert app.lbl_cash.values["text"] == "PHÍ NGÀY: ~13,074đ"
    assert "Thiếu phí không có nghĩa chưa khớp" in app._account_stats_hint()
    for oid, fee in (("BUYHDB", 5460), ("BUYCTS", 7614)):
        journal.append_event(dict(ts=now - 1, intent=dict(execution_mode="REAL", id=oid, side="BUY",
                                                        symbol="HDB" if oid == "BUYHDB" else "CTS"),
            result=dict(order_id=oid, status="COST_ADJUSTMENT", raw=dict(fee=fee, fee_known=True))))
    app._paint_account()
    assert app.lbl_cash.values["text"] == "PHÍ NGÀY: 13,074đ"
    assert app._last_daily_stats_summary["fees_pending"] == 0
