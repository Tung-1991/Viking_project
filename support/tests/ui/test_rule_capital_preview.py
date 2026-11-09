"""P1/P3 explanations and amounts use the viewed book without broker writes."""
from types import SimpleNamespace
import time

import pytest

from viking_v2.config import AppSettings
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.dashboard.panels import DashboardPanelsMixin
from viking_v2.dashboard.view import COL_GREEN, COL_MUTED, COL_PREVIEW_TEXT, COL_RED, COL_TEXT, COL_WARN


class Value:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


class Label:
    def __init__(self):
        self.options = {}

    def configure(self, **options):
        self.options.update(options)

    def grid(self, **_options):
        pass

    def grid_remove(self):
        pass

    def winfo_width(self):
        return 1  # This label is not mapped; native geometry is tested separately.


def subject(mode="REAL"):
    view = DashboardPanelsMixin()
    view._layout_preview_pages = lambda *_args: None
    view._ticket_money_preview = lambda *args: DashboardActionsMixin._ticket_money_preview(view, *args)
    view.settings = AppSettings()
    view.mode = Value(mode)
    view.rule_state = SimpleNamespace(confirmed_market_state=lambda: "UPTREND")
    view.snapshots = {
        "REAL": ({"equity": 50_000_000, "availableCash": 40_000_000}, [], []),
        "PAPER": ({"equity": 100_000_000, "availableCash": 90_000_000}, [], []),
    }
    return view


@pytest.mark.parametrize("mode,nav,stocks,cash", [
    ("REAL", 50_000_000, 45_000_000, 5_000_000),
    ("PAPER", 100_000_000, 90_000_000, 10_000_000),
])
def test_p1_percentages_translate_to_nav_of_viewed_book(mode, nav, stocks, cash):
    view = subject(mode)
    # Old decision money cannot overwrite the current snapshot/confirmed P1.
    amounts = view._phase1_capital_preview({"exposure": 0.1, "entry_checks": {"nav": 900_000_000}})
    assert amounts["nav"] == nav
    assert amounts["exposure_pct"] == 90
    assert amounts["stock_limit"] == stocks
    assert amounts["cash_reserve"] == cash
    assert view.snapshots[mode][0]["availableCash"] != cash  # Target is not actual cash.


@pytest.mark.parametrize("pct,stocks,cash", [(100, 50_000_000, 0), (0, 0, 50_000_000),
                                           (50, 25_000_000, 25_000_000)])
def test_override_zero_and_full_allocation_are_shown_without_waiting_for_decision(pct, stocks, cash):
    view = subject()
    view.settings.market_phase_override_enabled = True
    view.settings.market_phase_override_exposure_pct = pct
    amounts = view._phase1_capital_preview({"exposure": 0.9})
    assert amounts["stock_limit"] == stocks
    assert amounts["cash_reserve"] == cash
    assert amounts["exposure_pct"] == pct


def test_nav_includes_stock_value_when_balance_does_not_supply_nav():
    view = subject()
    view.snapshots["REAL"] = ({"availableCash": 20_000_000},
                              [{"symbol": "AAA", "quantity": 1000, "marketPrice": 30}], [])
    amounts = view._phase1_capital_preview({})
    assert amounts["nav"] == 50_000_000


def test_missing_snapshot_never_borrows_nav_from_other_book_or_old_decision():
    view = subject()
    view.snapshots.pop("REAL")
    amounts = view._phase1_capital_preview({"entry_checks": {"nav": 500_000_000}})
    assert amounts["nav"] is amounts["stock_limit"] is amounts["cash_reserve"] is None


def test_unconfirmed_p1_does_not_reuse_exposure_from_old_decision():
    view = subject()
    view.rule_state.confirmed_market_state = lambda: "UNKNOWN"
    amounts = view._phase1_capital_preview({"exposure": 0.9})
    assert amounts["exposure_pct"] == amounts["stock_limit"] == 0
    assert amounts["cash_reserve"] == 50_000_000
    assert amounts["state_authoritative"]


@pytest.mark.parametrize("budget", [4_000_000, 0, None])
def test_rule_preview_keeps_current_money_in_hint_not_an_extra_row(budget):
    view = subject()
    for name in ("market", "market_detail", "title", "ema", "sell_ema", "rsi",
                 "phase3", "phase3_detail", "phase3_guard", "reason"):
        setattr(view, f"preview_rule_{name}", Label())
    view._em_states = {}
    view._render_exit_sell_preview = lambda *_args: None
    view._slot_summary = {"mode": "REAL", "used": 0, "max": 5}
    view._preview_entry_checks = lambda *_args: ({"order_budget": budget, "available_cash": 40_000_000,
                                                  "nav": 50_000_000} if budget is not None else {})
    status = {"execution_mode": "REAL", "bot_enabled": True, "ticks": {"AAA": {"price": 7.25}},
              "decisions": {"AAA": {"market_state": "UPTREND", "action": "WAIT", "details": {
                  "exposure": 0.9, "entry_checks": {"order_budget": 9_000_000,
                                                    "available_capital": 9_000_000},
                  "market": {"confirmation_pending": True, "candidate_state": "DOWNTREND",
                             "confirmation_count": 1, "confirmation_required": 3},
              }}}}
    view._refresh_rule_preview(status, "AAA")
    assert "CP: 90% · TIỀN: 10%" in view.preview_rule_market.options["text"]
    assert not hasattr(view, "preview_rule_market_money")
    assert "XÁC NHẬN GIẢM · 1/3 PHIÊN" in view.preview_rule_market_detail.options["text"]
    expected = "4.00 tr" if budget else "0 đ" if budget == 0 else "—"
    assert f"Vốn mua: {expected}" in view.preview_rule_phase3.options["text"]
    hint = view._market_confirmation_hint()
    assert "NAV" in hint and "45.00 tr" in hint and "5.00 tr" in hint
    assert "⇄ chỉ đổi góc xem" in hint
    assert "1/3" in hint
    assert hint.startswith("ĐANG DÙNG: TĂNG")
    assert "đang chờ vẫn dùng TĂNG" in hint
    assert "CP 10% / TIỀN 90%" in hint
    assert len(hint.splitlines()) <= 5
    assert "ngân sách mã đang chọn" in view._entry_capital_hint()
    assert f"Vốn mua: {expected}" in view._entry_capital_hint()
    assert "MANUAL" in view._entry_capital_hint()


@pytest.mark.parametrize("signal", ["", "BUY", "SELL"])
@pytest.mark.parametrize("current,previous,expected,color", [
    (67.2, None, "-- → 67.20", COL_PREVIEW_TEXT),
    (67.2, float("inf"), "-- → 67.20", COL_PREVIEW_TEXT),
    (67.2, 65, "65.00 → 67.20 ↑", COL_GREEN),
    (67.2, 70, "70.00 → 67.20 ↓", COL_RED),
    (0, 0, "0.00 → 0.00", COL_TEXT),
    (float("nan"), 65, "65.00 → --", COL_PREVIEW_TEXT),
    (float("inf"), 65, "65.00 → --", COL_PREVIEW_TEXT),
    (101, 65, "65.00 → --", COL_PREVIEW_TEXT),
])
def test_rsi_preview_shows_daily_comparison_not_the_overall_signal_color(current, previous, expected, color, signal):
    view = subject()
    for name in ("market", "market_detail", "title", "ema", "sell_ema", "rsi",
                 "phase3", "phase3_detail", "phase3_guard", "reason",
                 "buy_ema_key", "sell_ema_key", "rsi_key"):
        setattr(view, f"preview_rule_{name}", Label())
    view._em_states = {"indicator_exit": False}
    view._render_exit_sell_preview = lambda *_args: None
    status = {"execution_mode": "REAL", "decisions": {"AAA": {"signal": signal, "details": {"indicators": {
        "buy_ema_fast": 73.76, "buy_ema_slow": 72.7,
        "sell_ema_fast": float("nan"), "sell_ema_slow": 72.7,
        "rsi": current, "rsi_previous": previous,
    }}}}}
    view._refresh_rule_preview(status, "AAA")
    assert view.preview_rule_rsi.options["text"] == expected
    assert view.preview_rule_rsi.options["text_color"] == color
    assert view.preview_rule_ema.options["text"] == "73.76 > 72.70"
    assert view.preview_rule_sell_ema.options["text"] == "-- / --"
    assert view.preview_rule_buy_ema_key.options["text"] == "EMA BUY 3/6:"
    assert view.preview_rule_rsi_key.options["text"] == "RSI14:"
    assert "không tạo tín hiệu hoặc đặt lệnh" in view._indicator_preview_hint()


@pytest.mark.parametrize("enabled,crosses,expected", [
    (True, 2, "WHIPSAW: 2/3 · 7 phiên · OK"),
    (True, 3, "WHIPSAW: 3/3 · 7 phiên · KHÓA BUY"),
    (True, 4, "WHIPSAW: 4/3 · 7 phiên · KHÓA BUY"),
    (False, 3, "WHIPSAW: 3/3 · 7 phiên · OFF"),
    (True, None, "WHIPSAW: --/3 · 7 phiên · THIẾU NẾN"),
])
def test_whipsaw_preview_shows_actual_count_window_and_lock_without_mutating_rule(enabled, crosses, expected):
    from copy import deepcopy
    view = subject()
    view.settings.rule_parameters["whipsaw_enabled"] = enabled
    for name in ("market", "market_detail", "title", "ema", "sell_ema", "rsi",
                 "phase3", "phase3_detail", "phase3_guard", "reason"):
        setattr(view, f"preview_rule_{name}", Label())
    view._em_states = {}
    view._render_exit_sell_preview = lambda *_args: None
    checks = {"whipsaw_enabled": enabled, "whipsaw_crossovers": crosses,
              "whipsaw_limit": 3, "whipsaw_window": 7,
              "loss_streak": 0, "loss_lock_count": 3}
    status = {"execution_mode": "REAL", "decisions": {"AAA": {"action": "WAIT",
              "details": {"entry_checks": checks}}}}
    before = deepcopy(status)
    settings_before = view.settings.to_dict()
    view._refresh_rule_preview(status, "AAA")
    assert view.preview_rule_phase3_detail.options["text"] == expected
    assert view.preview_rule_phase3_guard.options["text"].startswith(expected)
    assert expected in view._whipsaw_preview_hint()
    assert "không cộng từng tick" in view._whipsaw_preview_hint()
    assert status == before
    assert view.settings.to_dict() == settings_before
    if enabled and crosses is not None and crosses >= 3:
        assert view.preview_rule_phase3_detail.options["text_color"] == COL_RED
    elif not enabled:
        assert view.preview_rule_phase3_detail.options["text_color"] == COL_MUTED
    elif crosses is None:
        assert view.preview_rule_phase3_detail.options["text_color"] == COL_WARN
    else:
        assert view.preview_rule_phase3_detail.options["text_color"] == COL_GREEN


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("losses,limit,blocked", [
    (None, 3, False), (0, 3, False), (2, 5, False),
    (3, 3, False), (1, 3, True), (None, 3, True),
])
def test_loss_count_stays_in_hint_and_actual_lock_remains_visible(mode, losses, limit, blocked):
    from copy import deepcopy
    view = subject(mode)
    for name in ("market", "market_detail", "title", "ema", "sell_ema", "rsi",
                 "phase3", "phase3_detail", "phase3_guard", "reason"):
        setattr(view, f"preview_rule_{name}", Label())
    view._em_states = {}
    view._render_exit_sell_preview = lambda *_args: None
    view.settings.rule_parameters.update(whipsaw_enabled=True, whipsaw_n=3, whipsaw_x=7,
                                         loss_lock_count=limit)
    checks = {} if losses is None else {"loss_streak": losses}
    if blocked:
        checks["loss_blocked"] = True
    selected = {"AAA": {"details": {"entry_checks": checks}}} if checks else {}
    other = "PAPER" if mode == "REAL" else "REAL"
    status = {"bot_enabled": True, "decisions_by_mode": {mode: selected, other: {
        "AAA": {"action": "BUY", "reason": "BUY_SIGNAL", "details": {"entry_checks": {
            "loss_streak": 9, "loss_lock_count": 9, "whipsaw_crossovers": 9,
        }}},
    }}}
    before = deepcopy(status)
    view._refresh_rule_preview(status, "AAA")
    text = view.preview_rule_phase3_detail.options["text"]
    assert "WHIPSAW: --/3 · 7 phiên · THIẾU NẾN" in text
    assert "LỖ:" not in text and "LOSS:" not in text
    assert f"Chuỗi lệnh lỗ: {'--' if losses is None else losses}/{limit}" in view._whipsaw_preview_hint()
    locked = blocked or (losses is not None and losses >= limit)
    assert "CHUỖI LỖ" not in text  # Loss lock has its own label to the right.
    assert ("KHÓA BUY: CHUỖI LỖ" in view.preview_rule_phase3_guard.options["text"]) == locked
    assert view.preview_rule_phase3_detail.options["text_color"] == COL_WARN  # WHIPSAW is awaiting its own count.
    assert view.preview_rule_title.options["text"] == "BOT · ON"
    assert "không phải 0" in view._whipsaw_preview_hint()
    assert status == before


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("phase,kind,expected,explanation", [
    ("ATO", "expected", "CHỜ GIÁ HỢP LỆ", "Giá dự kiến đấu giá"),
    ("OPEN", "stale", "CHỜ GIÁ HỢP LỆ", "Giá quá thời gian cho phép"),
    ("OPEN", "missing", "CHỜ GIÁ HỢP LỆ", "Chưa nhận được giá mới"),
    ("OPEN", "fresh", "CHỜ QUYẾT ĐỊNH", "Chưa nhận quyết định của daemon"),
    ("CLOSED", "stale", "CHỜ QUYẾT ĐỊNH", "Chưa nhận quyết định của daemon"),
])
def test_missing_decision_explains_price_guard_even_when_ws_connected(mode, phase, kind, expected, explanation):
    from copy import deepcopy
    import time
    view = subject(mode)
    for name in ("market", "market_detail", "title", "ema", "sell_ema", "rsi",
                 "phase3", "phase3_detail", "phase3_guard", "reason"):
        setattr(view, f"preview_rule_{name}", Label())
    view._em_states = {}
    view._render_exit_sell_preview = lambda *_args: None
    # Cached indicator values cannot stand in for a daemon decision.
    view._preview_indicator_details = lambda *_args: {"indicators": {
        "buy_ema_fast": 71.2, "buy_ema_slow": 71.76, "rsi": 48.86,
    }}
    tick = {"symbol": "AAA", "price": 70.7, "received_at": time.time()}
    if kind == "expected":
        tick["price_source"] = "EXPECTED"
    elif kind == "stale":
        tick["received_at"] -= 3600
    status = {"execution_mode": mode, "bot_enabled": True, "market_status": phase,
              "ws": {"connected": True, "authenticated": True},
              "ticks": {} if kind == "missing" else {"AAA": tick}, "decisions": {}}
    before = deepcopy(status)
    view._refresh_rule_preview(status, "AAA")
    assert view.preview_rule_reason.options["text"] == expected
    assert explanation in view._rule_decision_hint()
    assert view.preview_rule_ema.options["text"] == "EMA BUY 3/6: 71.20 < 71.76"
    if expected == "CHỜ GIÁ HỢP LỆ":
        assert "WS OK chỉ xác nhận kết nối" in view._rule_decision_hint()
    assert status == before


def test_preview_status_has_only_one_hover_handler(ui_root, monkeypatch):
    import customtkinter as ctk
    import viking_v2.dashboard.panels as module
    registrations = []
    def hover_hint(widget, *_args, **_kwargs):
        registrations.append(widget)
        return SimpleNamespace(_show=lambda: None)
    monkeypatch.setattr(module, "_HoverHint", hover_hint)
    top = ctk.CTkToplevel(ui_root)
    try:
        view = subject()
        view._build_order_preview_tab(top)
        assert sum(widget is view.preview_status_reason for widget in registrations) == 1
    finally:
        top.destroy()


@pytest.mark.parametrize("state,pct", [("UPTREND", 90), ("ACCUMULATION", 100), ("DISTRIBUTION", 10)])
@pytest.mark.parametrize("scaling", [1.0, 1.5])
@pytest.mark.parametrize("width", [720, 1100])
def test_compact_rule_card_keeps_confirmation_and_guards_visible(ui_root, state, pct, scaling, width):
    import customtkinter as ctk
    import tkinter as tk
    top = ctk.CTkToplevel(ui_root)
    top.geometry(f"{width}x640+0+0")
    top.title("VIKING · OFFLINE PREVIEW")
    view = subject()
    ctk.set_widget_scaling(scaling)
    view.settings.market_phase_override_enabled = state != "UPTREND"
    view.settings.market_phase_override = state
    view.settings.market_phase_override_exposure_pct = pct
    try:
        view._build_order_preview_tab(top)
        view._em_states = {"normal_protection": True, "indicator_exit": True}
        view._slot_summary = {"mode": "REAL", "used": 0, "max": 5}
        view._preview_entry_checks = lambda *_args: {"order_budget": 9_000_000,
                                                    "nav": 50_000_000, "available_cash": 40_000_000}
        from datetime import datetime, timedelta
        from viking_v2.trading.market import VN_TZ, market_now
        from viking_v2.dashboard.actions import DashboardActionsMixin
        view._preview_bars_symbol = "AAA"
        view._preview_bars = [
            {"time": int(datetime.combine(market_now().date() - timedelta(days=30-i), datetime.min.time(), VN_TZ).timestamp()),
             "open": 7+i*.01, "high": 7.2+i*.01, "low": 6.8+i*.01, "close": 7+i*.01, "closed": True}
            for i in range(30)
        ]
        view.symbol, view.order_type = Value("AAA"), Value("MARKET")
        view.quantity, view.tp, view.sl = Value("100"), Value("7%"), Value("-3.5%")
        view._current_tick_price = 7.25
        view._current_tick = {"symbol": "AAA", "price": 7.25, "timestamp": time.time()}
        view._symbol_exchange = lambda *_args: "HOSE"
        view._preview_buy_fee = lambda gross, *_args: gross * .00045
        view._buy_button_presentation = DashboardActionsMixin._buy_button_presentation
        view.real = SimpleNamespace(has_trading_token=lambda: False)
        view.execute_button = Label()
        status = {"execution_mode": "REAL", "decisions": {"AAA": {
            "market_state": "UPTREND", "details": {"exposure": .9,
                "entry_checks": {"whipsaw_enabled": True, "whipsaw_crossovers": 3,
                                 "whipsaw_limit": 3, "whipsaw_window": 7,
                                 "loss_streak": 0, "loss_lock_count": 3},
                "market": {"confirmation_pending": True, "candidate_state": "DOWNTREND",
                           "confirmation_count": 1, "confirmation_required": 3},
                "indicators": {"buy_ema_fast": 7.159, "buy_ema_slow": 7.156,
                               "sell_ema_fast": 7.159, "sell_ema_slow": 7.156,
                               "rsi": 48.7, "rsi_previous": 49.2,
                               "indicator_price": 7.25, "indicator_observed_at": market_now().isoformat()},
            }}}}
        view._refresh_full_order_preview(status)
        assert view.preview_atr.cget("text") != "--"
        assert "START --" not in view.preview_atr_detail.cget("text")
        assert "--/--" not in view.preview_rule_ema.cget("text")
        settled = tk.BooleanVar(master=ui_root, value=False)
        ui_root.after(220, lambda: settled.set(True))
        ui_root.wait_variable(settled)
        ui_root.update_idletasks()
        card = view.preview_rule_market.master
        from tkinter import font as tkfont
        for label in (view.preview_rule_market, view.preview_rule_phase3, view.preview_rule_phase3_detail,
                      view.preview_rule_ema, view.preview_rule_sell_ema, view.preview_rule_rsi):
            rendered_font = tkfont.Font(root=ui_root, font=label._label.cget("font"))
            assert rendered_font.measure(label.cget("text")) <= label.winfo_width(), (
                label.cget("text"), label.cget("font"), rendered_font.actual(), label.winfo_width())
            assert label.cget("wraplength") == 0
        assert "TIỀN" in view.preview_rule_market.cget("text")
        if view.settings.market_phase_override_enabled:
            assert state not in view.preview_rule_market.cget("text")
            assert "TỶ TRỌNG CHỌN TAY" in view.preview_rule_market_detail.cget("text")
            assert view._market_confirmation_hint().startswith("TỶ TRỌNG CHỌN TAY:")
        assert "WHIPSAW:" in view.preview_rule_phase3_detail.cget("text")
        assert "3/3 · 7 phiên · KHÓA BUY" in view.preview_rule_phase3_detail.cget("text")
        assert "E BẬT" not in view.preview_rule_rsi.cget("text")
        for name, value in (("buy_ema", view.preview_rule_ema), ("sell_ema", view.preview_rule_sell_ema),
                            ("rsi", view.preview_rule_rsi)):
            key = getattr(view, f"preview_rule_{name}_key")
            assert int(key.grid_info()["column"]) == 0 and int(value.grid_info()["column"]) == 1
            assert key.winfo_x() + key.winfo_width() <= value.winfo_x()
        assert not hasattr(view, "preview_rule_market_money")
        assert view.preview_pages["HỆ THỐNG"] is view.preview_rule_market.master.master
        assert view.preview_pages["LỆNH"].master is view.preview_pages["HỆ THỐNG"].master
        panel_geometry = (view.preview_focus_panel.winfo_width(), view.preview_focus_panel.winfo_height())
        assert view.preview_health_group.winfo_y() >= (
            view.preview_focus_panel.winfo_y() + view.preview_focus_panel.winfo_height()
        )
        assert int(view.preview_rule_market_detail.grid_info()["row"]) == 1
        assert view.preview_rule_market_detail.winfo_y() + view.preview_rule_market_detail.winfo_height() <= card.winfo_height()
        assert view.preview_rule_reason.winfo_y() + view.preview_rule_reason.winfo_height() <= view.preview_rule_reason.master.winfo_height()
        assert not hasattr(view, "preview_indicator_sample")
        assert "7,250đ" in view._indicator_preview_hint()
        for value in (view.preview_tp_value, view.preview_sl_value, view.preview_atr,
                      view.preview_normal_value, view.preview_exit_value):
            content_bottom = max(child.winfo_y() + child.winfo_height() for child in value.master.winfo_children())
            assert content_bottom <= value.master.winfo_height()
        assert view.preview_normal_value.cget("text").startswith("ARM:")
        assert "BÁN:" in view.preview_normal_value.cget("text")
        assert view.preview_exit_value.cget("text") == "TT: 7,250"
        content = (view.preview_normal_value, view.preview_normal_detail,
                   view.preview_exit_value, view.preview_exit_detail)
        preview_on = tuple(label.cget("text") for label in content)
        settings_before = view.settings.to_dict()
        view._em_states = {"normal_protection": False, "indicator_exit": False}
        view._refresh_full_order_preview(status)
        ui_root.update_idletasks()
        assert tuple(label.cget("text") for label in content) == preview_on
        assert view.preview_em_normal.cget("text") == "PROTECT · OFF · ARM AUTO"
        assert view.preview_em_exit.cget("text") == "E · OFF"
        assert view.settings.to_dict() == settings_before
        for alternate in (True, False):
            view.preview_p1_swap.invoke()
            ui_root.update_idletasks()
            assert view._preview_p1_alternate == alternate
            for label in (view.preview_rule_market, view.preview_rule_market_detail,
                          view.preview_normal_value, view.preview_normal_detail,
                          view.preview_exit_value, view.preview_exit_detail):
                rendered_font = tkfont.Font(root=ui_root, font=label._label.cget("font"))
                assert rendered_font.measure(label.cget("text")) <= label.winfo_width(), (
                    label.cget("text"), label.winfo_width())
            assert view.preview_p1_swap.winfo_x() + view.preview_p1_swap.winfo_width() <= card.winfo_width()
            assert (view.preview_focus_panel.winfo_width(), view.preview_focus_panel.winfo_height()) == panel_geometry
        # OFF must not hide the available threshold of an existing position.
        status["decisions"]["AAA"]["details"].update(
            current_profit_pct=8, normal_trigger_price=7.7, normal_state="ARM",
        )
        view._refresh_full_order_preview(status)
        assert view.preview_normal_value.cget("text") == "ĐÃ ARM · BÁN: 7,700"
        assert view.preview_em_normal.cget("text") == "PROTECT · OFF · ARM AUTO"
        assert "MỐC 7,700đ" in view._protect_preview_hint()
        assert "ARM AUTO" in view._protect_preview_hint()
        status["decisions"]["AAA"]["details"]["normal_trigger_price"] = 0
        view._refresh_full_order_preview(status)
        assert view.preview_normal_value.cget("text").startswith("ARM:")
        assert "BÁN:" in view.preview_normal_value.cget("text")
        import os
        if os.getenv("VIKING_CAPTURE_UI") == "1":
            import ctypes
            from pathlib import Path
            from PIL import ImageGrab
            from viking_v2.dashboard.windows import _HoverHint
            directory = Path(__file__).resolve().parents[3] / ".artifacts" / "ui-review"
            directory.mkdir(parents=True, exist_ok=True)
            hwnd = ctypes.windll.user32.GetParent(top.winfo_id())
            ImageGrab.grab(window=hwnd).save(directory / "rule-capital-preview.png")
            hint = _HoverHint(view.preview_rule_market_detail, view._market_confirmation_hint)
            hint._show()
            ui_root.update_idletasks()
            ImageGrab.grab(window=hwnd).save(directory / "rule-capital-hint.png")
            hint._hide()
    finally:
        top.destroy()
        ctk.set_widget_scaling(1.0)
