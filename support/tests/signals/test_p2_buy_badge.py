"""P2 colours summarize EMA/entry slots, not all trading execution guards."""
from copy import deepcopy
from datetime import datetime, timedelta

import customtkinter as ctk
import pytest

from viking_v2.config import AppSettings
from viking_v2.dashboard.ema_status import p2_entry_status
from viking_v2.dashboard.ema_history import display_counts, view_counts
from viking_v2.dashboard.panels import DashboardPanelsMixin
from viking_v2.dashboard.view import COL_SURFACE_2
from viking_v2.rules.ema_memory import advance_memory
from viking_v2.trading.market import VN_TZ


def test_display_total_survives_buy_while_rule_cycle_keeps_its_own_reset():
    now = datetime(2026, 10, 19, 14, tzinfo=VN_TZ)
    row = dict(mode="VA", started_at="2026-10-15T09:00:00+07:00",
               up_count=2, down_count=3, used=True)
    before = deepcopy(row)
    assert view_counts(row, now=now, prior_sessions=0, holidays=[])["up"] is None
    counts = display_counts(row, now=now, prior_sessions=0, holidays=[])
    assert (counts["up"], counts["down"], counts["start"]) == (2, 3, "2026-10-15")
    assert row == before
    row["va_count_reset"] = dict(up=2, down=3, at=now.isoformat())
    assert view_counts(row, now=now, prior_sessions=0, holidays=[])["up"] == 0
    assert display_counts(row, now=now, prior_sessions=0, holidays=[])["up"] == 2
    for missing in ({"mode": "VA"}, {**row, "counts_unknown": True}):
        assert display_counts(missing, now=now, prior_sessions=0, holidays=[])["up"] is None


@pytest.mark.parametrize("ready,checks,context,used,expected", [
    (False, {}, {}, False, "×"),
    (True, {}, {}, False, "✓"),
    (True, {"entry_orders_used": 1, "entry_orders_max": 2}, {}, False, "✓"),
    (True, {"entry_orders_used": 2, "entry_orders_max": 2}, {}, False, "="),
    (False, {"entry_orders_available": False}, {}, False, "="),
    (False, {"pending_buy": True}, {}, False, "="),
    (True, {}, {"label": "BUY CHỜ KHỚP"}, False, "="),
    (True, {}, {"label": "KIỂM TRA LỆNH"}, False, "="),
    (True, {}, {}, True, "="),
    # MSN can hold 200 shares without a BOT entry ID; MAX=1 is still yellow.
    (False, {"entry_orders_used": 0, "entry_orders_max": 1}, {"label": "ĐANG GIỮ"}, False, "="),
    (True, {"entry_orders_used": 1, "entry_orders_max": 2, "scale_in_allowed": True},
     {"label": "ĐANG GIỮ"}, False, "✓"),
    (False, {"entry_orders_used": 1, "entry_orders_max": 2, "scale_in_allowed": True},
     {"label": "ĐANG GIỮ"}, False, "×"),
])
def test_p2_colour_depends_on_crossing_and_remaining_entries(ready, checks, context, used, expected):
    evidence = {"used": used}
    before = deepcopy((evidence, checks, context))
    assert p2_entry_status(evidence, checks, context, ema_ready=ready)[0] == expected
    assert (evidence, checks, context) == before


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
def test_native_p2_badge_is_always_present_and_msn_max_one_is_yellow(ui_root, monkeypatch, book):
    now = datetime(2026, 10, 19, 14, tzinfo=VN_TZ)
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: now)
    context = {}
    monkeypatch.setattr("viking_v2.dashboard.ema_status.preview_entry_context", lambda *_: dict(context))
    top = ctk.CTkToplevel(ui_root)
    top.withdraw()
    view = DashboardPanelsMixin()
    view.settings = AppSettings()
    view.settings.rule_parameters.update(buy_ema_cross_mode="VA")
    view._build_order_preview_tab(top)
    options = dict(pair="3/6", mode="VA", sessions=3, exchange="HOSE")
    below = advance_memory({}, {"buy_ema_fast": 71.3, "buy_ema_slow": 71.66}, now=now, **options)
    checks = dict(entry_orders_used=0, entry_orders_max=1, entry_orders_available=True)
    details = dict(_preview_symbol="MSN", _preview_book=book, ema_cross=below, entry_checks=checks)
    try:
        original = deepcopy(details)
        view._render_ema_cross_preview(details)
        assert view.preview_rule_cross.cget("text") == "CHƯA CÓ MỐC CẮT"
        assert view.preview_ema_entry_gate._viking_status_icon == ("×", "#DC2626")
        assert view.preview_ema_entry_gate.cget("text_color") == "#DC2626"
        assert view.preview_rule_phase2_card.cget("fg_color") == COL_SURFACE_2
        assert view.preview_rule_phase2_card.cget("border_width") == 0
        assert details == original

        above = advance_memory(below, {"buy_ema_fast": 72, "buy_ema_slow": 71.66},
                               now=now + timedelta(seconds=1), **options)
        monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: now + timedelta(seconds=1))
        details.update(ema_cross=above, ema_cross_preview_closed=True)
        view._render_ema_cross_preview(details)
        assert view.preview_ema_entry_gate._viking_status_icon == ("✓", "#15803D")
        assert view.preview_ema_entry_gate.cget("text_color") == "#15803D"
        assert view.preview_rule_phase2_card.cget("fg_color") == COL_SURFACE_2
        assert view.preview_rule_phase2_card.cget("border_width") == 0
        assert view.preview_ema_entry_gate.master.cget("bg_color") == COL_SURFACE_2
        assert view.preview_ema_entry_gate.cget("image").cget("size") == (14, 14)

        context.update(label="ĐANG GIỮ", role="muted", count="200 CP", info="", hint="")
        details["ema_cross"] = below
        view._render_ema_cross_preview(details)
        assert view.preview_ema_entry_gate.cget("text") == "EMA CẮT: ĐANG GIỮ"
        assert view.preview_rule_cross_counts.cget("text") == "200 CP · 0 LẦN CẮT"
        assert view.preview_ema_entry_gate._viking_status_icon == ("=", "#B45309")
        assert view.preview_ema_entry_gate.cget("text_color") == "#B45309"
        assert view.preview_rule_phase2_card.cget("fg_color") == COL_SURFACE_2
        assert view.preview_rule_phase2_card.cget("border_width") == 0
        assert view.preview_rule_cross_title.master.cget("bg_color") == COL_SURFACE_2
        # The next entry is visible for any MAX >= 2, while holdings stay visible.
        for maximum in (2, 3, 5):
            checks.update(entry_orders_used=1, entry_orders_max=maximum, scale_in_allowed=True)
            for cross, label, icon in ((below, "CHỜ MUA THÊM", "×"),
                                       (above, "EMA ĐẠT · MUA THÊM", "✓")):
                details["ema_cross"] = cross
                view._render_ema_cross_preview(details)
                assert view.preview_ema_entry_gate.cget("text") == f"EMA CẮT: {label}"
                assert view.preview_ema_entry_gate._viking_status_icon[0] == icon
                assert view.preview_rule_cross_counts.cget("text").startswith("200 CP · ")
            checks["entry_orders_used"] = maximum
            view._render_ema_cross_preview(details)
            assert view.preview_ema_entry_gate.cget("text") == "EMA CẮT: ĐANG GIỮ"
            assert view.preview_ema_entry_gate._viking_status_icon[0] == "="
        checks.update(entry_orders_used=0, entry_orders_max=1, scale_in_allowed=False)
        # A holding retains both the total and the latest down-cross direction.
        down = advance_memory(above, {"buy_ema_fast": 71.3, "buy_ema_slow": 71.66},
                              now=now + timedelta(seconds=2), **options)
        monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: now + timedelta(seconds=2))
        details["ema_cross"] = down
        view._render_ema_cross_preview(details)
        assert view.preview_rule_cross_counts.cget("text") == "200 CP · 2 LẦN CẮT"
        assert view.preview_rule_cross_detail.cget("text") == "19/10 14:00"
        assert view.preview_rule_cross_detail._viking_status_icon == ("↓", "#DC2626")
        assert view.preview_rule_cross_detail.cget("image").cget("size") == (20, 20)
        assert view.preview_ema_entry_gate._viking_status_icon == ("=", "#B45309")
        # Use the requested UI zero fallback without changing missing evidence.
        details["ema_cross"] = {}
        view._render_ema_cross_preview(details)
        assert view.preview_rule_cross_counts.cget("text") == "200 CP · 0 LẦN CẮT"
        assert display_counts({}, now=now, prior_sessions=0, holidays=[])["up"] is None
        assert view.preview_rule_cross_detail.cget("image") is None
    finally:
        top.destroy()
