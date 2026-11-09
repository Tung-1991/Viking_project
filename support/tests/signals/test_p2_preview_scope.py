"""A retained VA cross must not look like a zero lifetime count in Preview."""
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace

import customtkinter as ctk
import pytest

from viking_v2.config import AppSettings
from viking_v2.dashboard.ema_history import display_counts, preview_anchor
from viking_v2.dashboard.panels import DashboardPanelsMixin
from viking_v2.trading.market import VN_TZ


NOW = datetime(2026, 10, 20, 10, 59, tzinfo=VN_TZ)


def source():
    return dict(tracking_version=2, profile="3/6", watch_id="CTS-WATCH", mode="VA",
                initialized=True, current_ready=True, current_fast=20.94, current_slow=20.60,
                started_at="2026-10-15T09:15:00+07:00", observed_at=NOW.isoformat(),
                cross_id="CTS-UP-15", cross_source="LIVE", cross_at="2026-10-15T11:16:00+07:00",
                up_count=1, down_count=0, used=True, used_phase="FILLED",
                va_count_reset=dict(up=1, down=0, at="2026-10-16T14:05:00+07:00"),
                count_days={"2026-10-15": dict(up=1, down=0)},
                daily_count_day="2026-10-20", daily_up_count=0, daily_down_count=0)


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
@pytest.mark.parametrize("scale", [1., 1.5])
@pytest.mark.parametrize("anchor", ["admission", "sell", "sell_before_latest_buy"])
def test_p2_shows_tracking_or_latest_full_sale_without_changing_entry_rights(ui_root, monkeypatch, book, scale, anchor):
    from viking_v2.dashboard.ui_compat import NativeFontMetrics
    now = datetime(2026, 11, 4, 17, 32, tzinfo=VN_TZ)
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: now)
    ctk.set_widget_scaling(scale)
    top = ctk.CTkToplevel(ui_root)
    top.geometry("1040x480")
    view = DashboardPanelsMixin()
    view.settings = AppSettings()
    view.settings.rule_parameters.update(buy_ema_fast=2, buy_ema_slow=6, buy_ema_cross_mode="VA")
    view.symbol, view.mode = SimpleNamespace(get=lambda: "HCM"), SimpleNamespace(get=lambda: book)
    view._build_order_preview_tab(top)
    raw = dict(tracking_version=2, profile="2/6", watch_id="HCM-WATCH", initialized=True,
               current_ready=True, current_fast=24, current_slow=23,
               started_at="2026-11-04T15:06:00+07:00", observed_at=now.isoformat(), up_count=0, down_count=0)
    scan = dict(ready=True, complete_window=True, start="2026-11-02", end="2026-11-04", up=3, down=2,
                counted_through=now.timestamp(), cross=dict(cross_id="BEFORE-ADMISSION", cross_at="2026-11-04T09:33:00+07:00"))
    view._alternate_ema_history = lambda _: scan
    expected = "TỪ 04/11"
    if anchor == "sell":
        raw["started_at"] = "2026-10-20T15:06:00+07:00"
        raw["last_fill"] = dict(side="SELL", at="2026-11-03T14:01:02+07:00")
        expected = "BÁN 03/11"
    elif anchor == "sell_before_latest_buy":
        raw["started_at"] = "2026-10-20T15:06:00+07:00"
        raw["last_fill"] = dict(side="BUY", at="2026-11-04T14:01:00+07:00")
        sold = now.replace(day=3, hour=14).timestamp()
        def cycle(symbol="HCM", mode=book, state="CLOSED", remaining=0, stamp=sold):
            return SimpleNamespace(symbol=symbol, execution_mode=mode, status=state,
                                   open_quantity=remaining, sold_quantity=100, closed_at=stamp)
        view._account_trade_cycles = [cycle(), cycle(mode="PAPER" if book == "REAL" else "REAL", stamp=now.timestamp()),
                                     cycle(symbol="VPB", stamp=now.timestamp()), cycle(state="OPEN", remaining=100),
                                     cycle(stamp=now.timestamp() + 86400)]
        expected = "BÁN 03/11"
    before = deepcopy((raw, view.settings.to_dict()))
    try:
        view._render_ema_cross_preview(dict(ema_cross=raw, indicators=dict(buy_ema_fast=24, buy_ema_slow=23)))
        top.update()
        assert view.preview_rule_cross_scope.cget("text") == f"02–04/11 · {expected}"
        assert view.preview_rule_cross_counts.cget("text") == "0 CP · 5 LẦN CẮT"
        assert view._preview_ema_gate_evidence["state"] == "WAIT_DOWN"  # A date label never imports the old cross.
        assert view.preview_ema_entry_gate._viking_status_icon[0] == "×"
        assert "2026" in view._preview_ema_scope_hint and "HCM" in view._preview_ema_scope_hint
        label = view.preview_rule_cross_scope
        assert NativeFontMetrics(label, label._label.cget("font")).measure(label.cget("text")) <= label.winfo_width()
        assert (raw, view.settings.to_dict()) == before
    finally:
        top.destroy()
        ctk.set_widget_scaling(1.)


def test_unknown_or_future_anchor_never_invents_a_date():
    assert preview_anchor({}, now=NOW) == ("", "Chưa có bằng chứng về mốc theo dõi hoặc lần bán hết gần nhất.")
    text, _ = preview_anchor(dict(started_at="2027-01-01T00:00:00+07:00", last_fill=dict(side="SELL", at="bad")), now=NOW)
    assert text == ""
    text, _ = preview_anchor(dict(started_at="2026-10-20T09:00:00+07:00",
        last_fill=dict(side="SELL", at="2026-10-19T14:00:00+07:00")), now=NOW)
    assert text == "TỪ 20/10"  # A sale before the current admission cannot replace its date.


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
def test_preview_separates_window_from_retained_cross_and_restores_view_switch(ui_root, monkeypatch, book):
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: NOW)
    monkeypatch.setattr("viking_v2.dashboard.ema_status.preview_entry_context",
                        lambda *_: dict(label="ĐANG GIỮ", role="wait", count="300 CP", info="", hint="Đang giữ"))
    top = ctk.CTkToplevel(ui_root)
    top.withdraw()
    view = DashboardPanelsMixin()
    view.settings = AppSettings()
    view.settings.rule_parameters.update(buy_ema_cross_mode="VA", buy_ema_cross_sessions=3)
    view.mode = SimpleNamespace(get=lambda: book)
    view.symbol = SimpleNamespace(get=lambda: "CTS")
    view._build_order_preview_tab(top)
    scan = dict(ready=True, complete_window=True, start="2026-10-16", end="2026-10-20",
                up=0, down=0, cross={}, count_days={}, counted_through=NOW.timestamp())
    view._alternate_ema_history = lambda _: deepcopy(scan)
    details = dict(ema_cross=source(), _preview_symbol="CTS", _preview_book=book)
    before = deepcopy((details, view.settings.to_dict()))
    try:
        view._render_ema_cross_preview(details)
        active = deepcopy(view._preview_ema_gate_evidence)
        assert view.preview_rule_cross_counts.cget("text") == "300 CP · 0 LẦN CẮT"
        assert view.preview_rule_cross_title.cget("text") == "3 PHIÊN GẦN NHẤT"
        assert view.preview_rule_cross_detail.cget("text") == "15/10 11:16"
        assert view.preview_rule_cross_scope.cget("text") == "16–20/10 · TỪ 15/10"
        assert "ngoài" in view._ema_cross_hint().lower()
        assert "RULE: VA" in view._ema_memory_preview_hint()

        view.preview_ema_view_swap.invoke()
        assert view.preview_rule_cross_title.cget("text") == "TỔNG TỪ KHI THEO DÕI"
        assert view.preview_rule_cross_counts.cget("text") == "300 CP · 1 LẦN CẮT"
        assert "15/10" in view.preview_rule_cross_scope.cget("text")
        assert view._preview_ema_gate_evidence == active
        assert view.preview_ema_entry_gate._viking_status_icon == ("=", "#F59E0B")
        view.preview_ema_swap.invoke()  # Refresh keeps the selected view and consumed ID.
        assert view.preview_rule_cross_title.cget("text") == "TỔNG TỪ KHI THEO DÕI"
        assert view._preview_ema_gate_evidence == active
        view.preview_ema_view_swap.invoke()
        assert view.preview_rule_cross_counts.cget("text") == "300 CP · 0 LẦN CẮT"
        assert (details, view.settings.to_dict()) == before
    finally:
        top.destroy()


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
@pytest.mark.parametrize("initial_view", ["SESSIONS", "VA"])
def test_msn_37_lifetime_crosses_never_swap_with_zero_recent_crosses_after_delayed_load(
        ui_root, monkeypatch, book, initial_view):
    now = datetime(2026, 10, 26, 15, 36, tzinfo=VN_TZ)
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: now)
    monkeypatch.setattr("viking_v2.dashboard.ema_status.preview_entry_context",
                        lambda *_: dict(label="ĐANG GIỮ", role="muted", count="200 CP", info="", hint=""))
    top = ctk.CTkToplevel(ui_root)
    top.withdraw()
    view = DashboardPanelsMixin()
    view.settings = AppSettings()
    view.settings.rule_parameters.update(buy_ema_cross_mode="VA", buy_ema_cross_sessions=3)
    view.mode, view.symbol = SimpleNamespace(get=lambda: book), SimpleNamespace(get=lambda: "MSN")
    view._ema_preview_view_mode = initial_view
    view._build_order_preview_tab(top)
    raw = {**source(), "watch_id": "MSN-WATCH", "started_at": "2026-10-13T12:09:00+07:00",
           "cross_at": "2026-10-20T13:31:00+07:00", "observed_at": now.isoformat(),
           "current_fast": 73.44, "current_slow": 73.28, "up_count": 19, "down_count": 18,
           "daily_count_day": "2026-10-26", "daily_up_count": 0, "daily_down_count": 0}
    details = dict(ema_cross=raw, _preview_symbol="MSN", _preview_book=book)
    before = deepcopy((details, view.settings.to_dict()))
    scan = dict(ready=False, pending=True)
    view._alternate_ema_history = lambda _: deepcopy(scan)

    def assert_visible():
        if view._ema_preview_view_mode == "VA":
            assert view.preview_rule_cross_title.cget("text") == "TỔNG TỪ KHI THEO DÕI"
            assert view.preview_rule_cross_counts.cget("text") == "200 CP · 37 LẦN CẮT"
            assert view.preview_rule_cross_scope.cget("text") == "TỪ 13/10 · CẮT GẦN NHẤT 20/10 13:31"
        else:
            assert view.preview_rule_cross_title.cget("text") == "3 PHIÊN GẦN NHẤT"
            assert view.preview_rule_cross_counts.cget("text") == "200 CP · 0 LẦN CẮT"
            assert view.preview_rule_cross_scope.cget("text") == (
                "22–26/10 · TỪ 13/10" if scan.get("ready") else "ĐANG TẢI 3P · TỪ 13/10")

    try:
        view._render_ema_cross_preview(details)
        assert_visible()
        def finish_loading():
            scan.clear()
            scan.update(ready=True, complete_window=True, start="2026-10-22", end="2026-10-26",
                        up=0, down=0, cross={}, samples=661, counted_through=now.timestamp())
            view._render_ema_cross_preview(details)
        # Completion arrives after the operator has changed the selected view.
        top.after_idle(finish_loading)
        view.preview_ema_view_swap.invoke()
        assert_visible()
        top.update_idletasks()
        assert_visible()
        for _ in range(6):
            view.preview_ema_view_swap.invoke()
            assert_visible()
            view.preview_ema_swap.invoke()
            assert_visible()
        assert (details, view.settings.to_dict()) == before
    finally:
        top.destroy()


def test_three_session_fallback_does_not_count_a_fourth_session_cross():
    row = source()
    counts = display_counts(row, now=NOW, prior_sessions=3, holidays=[])
    assert counts["start"] == "2026-10-16"
    assert counts["up"] == counts["down"] == 0


@pytest.mark.parametrize("hour,signal,sessions,expected", [
    (10, "REALTIME", 3, ("2026-10-16", "2026-10-20", 1, 2)),
    (8, "REALTIME", 3, ("2026-10-15", "2026-10-19", 2, 1)),
    (10, "CLOSED", 3, ("2026-10-15", "2026-10-19", 2, 1)),
    (10, "REALTIME", 1, ("2026-10-20", "2026-10-20", 0, 1)),
])
def test_local_window_uses_the_same_session_boundary_as_api(hour, signal, sessions, expected):
    now = NOW.replace(hour=hour)
    days = {"2026-10-15": dict(up=1, down=0), "2026-10-16": dict(up=0, down=1),
            "2026-10-19": dict(up=1, down=0)}
    if expected[1] == "2026-10-20":
        days["2026-10-20"] = dict(up=0, down=1)
    last = max(days)
    row = {**source(), "used": False, "observed_at": f"{last}T10:00:00+07:00",
           "_preview_signal_mode": signal, "count_days": days,
           "up_count": sum(d["up"] for d in days.values()),
           "down_count": sum(d["down"] for d in days.values()),
           "daily_count_day": last, "daily_up_count": days[last]["up"], "daily_down_count": days[last]["down"]}
    counts = display_counts(row, now=now, prior_sessions=sessions, holidays=[])
    assert (counts["start"], counts["end"], counts["up"], counts["down"]) == expected


def test_va_counts_survive_a_history_failure_but_missing_va_evidence_stays_unknown(ui_root, monkeypatch):
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: NOW)
    top = ctk.CTkToplevel(ui_root)
    top.withdraw()
    view = DashboardPanelsMixin()
    view.settings = AppSettings()
    view._build_order_preview_tab(top)
    view._alternate_ema_history = lambda _: dict(ready=False, issue="MINUTE_HISTORY")
    try:
        view._render_ema_cross_preview(dict(ema_cross=source()))
        view.preview_ema_view_swap.invoke()
        assert view.preview_rule_cross_counts.cget("text") == "0 CP · 1 LẦN CẮT"
        assert "1 lên + 0 xuống" in view._ema_memory_preview_hint()
        unknown = {**source(), "counts_unknown": True}
        view._render_ema_cross_preview(dict(ema_cross=unknown))
        assert view._preview_ema_view_counts["up"] is None
        assert "CHƯA ĐỦ" in view.preview_rule_cross_scope.cget("text")
    finally:
        top.destroy()


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
@pytest.mark.parametrize("rule_mode", ["VA", "SESSIONS"])
def test_history_view_cannot_enable_va_buy_or_erase_sessions_buy(ui_root, monkeypatch, book, rule_mode):
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: NOW)
    top = ctk.CTkToplevel(ui_root)
    top.withdraw()
    view = DashboardPanelsMixin()
    view.settings = AppSettings()
    view.settings.rule_parameters.update(buy_ema_cross_mode=rule_mode, buy_ema_va_lookback_enabled=False)
    view.mode = SimpleNamespace(get=lambda: book)
    view._build_order_preview_tab(top)
    raw = {**source(), "cross_id": "", "cross_at": "", "used": False,
           "used_phase": "", "up_count": 0, "down_count": 0, "count_days": {}}
    view._alternate_ema_history = lambda _: dict(
        ready=True, complete_window=True, start="2026-10-16", end="2026-10-20", up=1, down=0,
        counted_through=NOW.timestamp(),
        cross=dict(cross_id="HIST-19", cross_at="2026-10-19T11:16:00+07:00", used=False))
    before = deepcopy((raw, view.settings.to_dict()))
    try:
        view._render_ema_cross_preview(dict(ema_cross=raw))
        gate = deepcopy(view._preview_ema_gate_evidence)
        badge = view.preview_ema_entry_gate._viking_status_icon
        assert badge == (("✓", "#22C55E") if rule_mode == "SESSIONS" else ("×", "#EF4444"))
        assert view.preview_rule_cross_counts.cget("text") == "0 CP · 1 LẦN CẮT"
        view.preview_ema_view_swap.invoke()
        assert view.preview_rule_cross_counts.cget("text") == "0 CP · 0 LẦN CẮT"
        assert view._preview_ema_gate_evidence == gate
        assert view.preview_ema_entry_gate._viking_status_icon == badge
        assert (raw, view.settings.to_dict()) == before
    finally:
        top.destroy()


@pytest.mark.parametrize("scale", [1.0, 1.5, 2.0])
@pytest.mark.parametrize("width", [1000, 1580])
def test_scope_and_view_switch_fit_at_native_dpi(ui_root, monkeypatch, scale, width):
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: NOW)
    ctk.set_widget_scaling(scale)
    top = ctk.CTkToplevel(ui_root)
    top.geometry(f"{width}x720+0+0")
    view = DashboardPanelsMixin()
    view.settings = AppSettings()
    view._build_order_preview_tab(top)
    view._select_preview_tab("TỔNG QUAN")
    view._alternate_ema_history = lambda _: dict(ready=True, complete_window=True,
        start="2026-10-16", end="2026-10-20", up=0, down=0, counted_through=NOW.timestamp())
    try:
        top.update()
        view._render_ema_cross_preview(dict(ema_cross=source()))
        for switch in (False, True, True):
            if switch:
                view.preview_ema_view_swap.invoke()
            top.update_idletasks()
            for widget in (view.preview_ema_view_swap, view.preview_ema_swap,
                           view.preview_rule_cross_title, view.preview_rule_cross_scope):
                assert widget.winfo_ismapped()
                assert widget.winfo_x() >= 0
                assert widget.winfo_x() + widget.winfo_width() <= widget.master.winfo_width()
            for label in (view.preview_rule_cross_title, view.preview_rule_cross_scope):
                assert label._label.winfo_reqwidth() <= label.winfo_width()
                assert label._label.winfo_reqheight() <= label.winfo_height()
                assert label.winfo_y() + label.winfo_height() <= label.master.winfo_height()
    finally:
        top.destroy()
        ctk.set_widget_scaling(1.0)
