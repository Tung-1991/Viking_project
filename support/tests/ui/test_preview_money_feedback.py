"""Related regression cases; fixtures and assertions are preserved."""
from copy import deepcopy
from types import SimpleNamespace
import time
import pytest
from viking_v2 import config
import os
from pathlib import Path
import subprocess
import sys
from support.tests.ui.test_app_startup import STARTUP_SMOKE
from datetime import datetime
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.dashboard.panels import DashboardPanelsMixin, _auto_quantity_feedback
from viking_v2.connections.dnse.client import DNSEClient
from viking_v2.rules.state import RuleStateStore
from viking_v2.models import OrderIntent
from viking_v2.services.daemon import tick_with_price_bound
from viking_v2.trading.market import VN_TZ
from viking_v2.trading.orders import OrderQueue
from viking_v2.trading.state import TradeStateStore


# compact ticket feedback
def idc_ticket(tmp_path, mode="REAL"):
    view, status = money_ticket(tmp_path, mode, quantity="")
    view.settings.priority_allocations = {
        symbol: dict(limit_vnd=limit * 1_000_000, use_pct=100)
        for symbol, limit in (("MSN", 16), ("CTS", 12), ("HDB", 15), ("IDC", 7))}
    # Reference display still applies when this code's own cap cannot buy a lot.
    view.settings.priority_allocations["IDC"]["limit_vnd"] = 3_000_000
    view.snapshots[mode] = (dict(equity=49_809_337, availableCash=41_008_527), [], [])
    view.symbol, view.price = value("IDC"), value("")
    view._current_tick_price = 33.5
    view._fee_rates[("IDC", "BUY")] = .0012
    for name in ("lbl_order_value_title", "lbl_fee_title", "preview_cash_title", "preview_fee_title"):
        setattr(view, name, Label())
    status.clear()
    status.update(market_status="OPEN", symbol_phases={"IDC": "OPEN"}, ticks={"IDC": {
        "symbol": "IDC", "price": 33.5, "ceiling_price": 37.0, "timestamp": time.time()}})
    return view, status


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_idc_zero_auto_shows_reference_cost_fee_and_targets_without_borrowing_reserved_capital(tmp_path, mode):
    view, status = idc_ticket(tmp_path, mode)
    before = deepcopy(view.settings.to_dict())
    view._update_order_preview()
    checks = view._preview_entry_checks("IDC", status)
    assert checks["priority_capital"]["reserved_cash"] == 4_000_000  # Explicitly unassigned, not other codes' BUY caps.
    assert view._suggested_order_quantity(33.5, status, "IDC")[0] == 0
    rate = .0012 if mode == "REAL" else config.PAPER_BUY_FEE_RATE
    assert view.lbl_order_value.options["text"] == f"{3_700_000 * (1 + rate):,.0f} ₫"
    assert view.lbl_order_value_title.options["text"] == "100 CP + PHÍ"
    assert view.lbl_fee_title.options["text"] == "PHÍ/100"
    assert view.lbl_tp_preview.options["text"] == "+234.5K*"
    assert view.lbl_sl_preview.options["text"] == "-117.2K*"
    assert view.preview_status_badge.options["text"] == "CHẶN"
    assert view.preview_status_reason.options["text"] == view.execute_button.options["text"] == "CHƯA ĐỦ 100 CP"
    assert "AUTO hiện 0" in view._ticket_money_hint()
    assert "100 CP" in view._ticket_fee_hint()
    assert view._preview_ticket_money["reference_quantity"] == 100
    assert view.settings.to_dict() == before
    assert not view.queue.list_all() and not view.trade_state.list_cycles()


def test_fee_for_new_symbol_is_requested_even_when_auto_is_zero(tmp_path):
    view, _status = idc_ticket(tmp_path)
    requested = []
    view._cached_fee_rate = lambda symbol, side: requested.append((symbol, side))
    view._update_order_preview()
    assert ("IDC", "BUY") in requested
    assert view.lbl_order_value.options["text"] == "CHỜ PHÍ"
    assert view.lbl_fee_preview.options["text"] == view.preview_fee_value.options["text"] == "CHỜ"
    assert view._suggested_order_quantity(33.5)[0] == 0


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_partial_tp_money_uses_original_lot_rounded_quantity_in_both_previews(tmp_path, mode):
    from viking_v2.dashboard.view import _compact_vnd
    view, _ = money_ticket(tmp_path, mode, quantity="600")
    view.settings.rule_parameters["take_profit_sell_pct"] = 35
    view._update_order_preview()
    # 600 x 35% = 210 -> 200 shares; SL still protects all 600 shares.
    expected = "+" + _compact_vnd(200 * 74200 * .07)
    assert view.lbl_tp_preview.options["text"] == expected
    assert view.preview_tp_detail.options["text"] == expected
    assert not view.queue.list_all() and not view.trade_state.list_cycles()


def test_switch_from_blocked_code_restores_actual_quantity_titles_and_current_fee(tmp_path):
    view, status = idc_ticket(tmp_path)
    view._update_order_preview()
    view.symbol = value("HDB")
    view._current_tick_price = 22.15
    view._fee_rates[("HDB", "BUY")] = .0012
    status["ticks"]["HDB"] = dict(symbol="HDB", price=22.15, ceiling_price=23.7, timestamp=time.time())
    view._update_order_preview()
    assert view._preview_ticket_money["reference_quantity"] == 0
    assert view.lbl_order_value_title.options["text"] == "VỐN + PHÍ"
    assert view.lbl_fee_title.options["text"] == "FEE"
    assert view.preview_qty_value.options["text"] == "600"
    assert view.lbl_order_value.options["text"] == "14,237,064 ₫"
    assert not view.lbl_tp_preview.options["text"].endswith("*")
    assert not view.queue.list_all()


def test_repeated_blocked_clicks_update_feedback_but_do_not_spam_log_or_submit(tmp_path, monkeypatch):
    view, _status = idc_ticket(tmp_path)
    view.settings.skip_order_popups = True
    view._update_order_preview()
    logged = []
    view._log = lambda *args: logged.append(args)
    view.execution = SimpleNamespace(submit=lambda *_a, **_kw: pytest.fail("AUTO = 0 must not send a BUY"))
    clock = [100.0]
    monkeypatch.setattr("viking_v2.dashboard.actions.time.monotonic", lambda: clock[0])
    for stamp in (100., 101., 110., 129.):
        clock[0] = stamp
        view._submit("BUY")
        assert view._manual_order_notice["summary"] == "CHƯA ĐỦ 100 CP"
    assert len(logged) == 1
    clock[0] = 131.
    view._submit("BUY")
    assert len(logged) == 2
    assert not view.queue.list_all()


@pytest.mark.parametrize("wrong", [False, True])
def test_selecting_a_symbol_immediately_uses_its_cached_quote_and_clears_old_feedback(tmp_path, wrong):
    view, status = idc_ticket(tmp_path)
    view.price = SimpleNamespace(delete=lambda *_args: None)
    view._current_tick = dict(symbol="HDB", price=22.15)
    view._current_tick_price = 22.15
    view._preview_auto_feedback = {"reason": "OLD HDB"}
    view._sync_default_sl = lambda **_: None
    if wrong:
        status["ticks"]["IDC"]["symbol"] = "HDB"
    before = deepcopy(status)
    view._symbol_changed("IDC")
    assert view._current_tick_price == (0 if wrong else 33.5)
    assert view._current_tick == ({} if wrong else status["ticks"]["IDC"])
    assert view._preview_auto_feedback == {} and view._current_market_status == "OPEN"
    assert status == before


# compact ticket startup
PROBE = r'''
        from types import SimpleNamespace
        from viking_v2.dashboard.ui_compat import NativeFontMetrics
        app.settings.priority_symbols = ["MSN", "CTS", "HDB", "IDC"]
        app.settings.priority_capital_enabled = True
        app.settings.priority_total_capital = 50_000_000
        app.settings.priority_allocations = {
            symbol: dict(limit_vnd=limit * 1_000_000, use_pct=100)
            for symbol, limit in (("MSN", 16), ("CTS", 12), ("HDB", 15), ("IDC", 7))}
        app.settings.priority_allocations["IDC"]["limit_vnd"] = 3_000_000
        app.settings.rule_parameters["max_positions"] = 4
        app.settings.market_phase_override_enabled = True
        app.settings.market_phase_override_exposure_pct = 100
        app.settings.skip_order_popups = True
        app._cached_fee_rate = lambda *_args: .0012
        app._symbol_exchange = lambda symbol: "HNX" if symbol == "IDC" else "HOSE"
        status = dict(market_status="OPEN", symbol_phases=dict(IDC="OPEN", HDB="OPEN"), ticks={
            "IDC": dict(symbol="IDC", price=33.5, ceiling_price=37.0, timestamp=time.time()),
            "HDB": dict(symbol="HDB", price=22.15, ceiling_price=23.7, timestamp=time.time())})
        app.bridge.read_status = lambda: status
        app.snapshots = {mode: (dict(netAssetValue=49_809_337, availableCash=41_008_527), [], [])
                         for mode in ("REAL", "PAPER")}
        app.daily_fees = SimpleNamespace(summary=lambda *_a, **_kw: dict(pnl=-140000, fees=13074,
            fees_pending=0, fees_pending_older=2, display_day="2026-10-16"))
        from viking_v2.dashboard.actions import DashboardActionsMixin
        def account_result(view, *_args):
            from datetime import datetime
            from viking_v2.trading.market import VN_TZ
            day = datetime.now(VN_TZ).date().isoformat()
            view._day_cost_value = dict(day=day, amount=13074, confirmed=13074, estimated=False, hint="OFFLINE")
            view._day_cost_value_scope = (view.account_id, view.mode.get(), day)
            return dict(amount=-140000, pending=False), False
        DashboardActionsMixin._account_realized_result = account_result
        app.mode.set(os.environ["STARTUP_SMOKE_MODE"])
        app.quantity.delete(0, tk.END)
        app.symbol.set("IDC")
        app._symbol_changed("IDC")
        app._paint_account(status=status)
        app.update()
        assert app.lbl_price.cget("text") == "33,500"
        assert app.lbl_order_value_title.cget("text") == "100 CP + PHÍ"
        assert app.lbl_fee_title.cget("text") == "PHÍ/100"
        assert app.execute_button.cget("text") == "CHƯA ĐỦ 100 CP"
        assert app.preview_status_reason.cget("text") == "CHƯA ĐỦ 100 CP"
        assert app.lbl_pnl.cget("text") == "PNL: -140,000đ"
        assert app.lbl_cash.cget("text") == "PHÍ NGÀY: 13,074đ"
        assert app.lbl_fee_preview.cget("text") != "—"
        for label in (app.lbl_pnl, app.lbl_cash, app.lbl_order_value_title, app.lbl_order_value,
                      app.lbl_fee_title, app.lbl_fee_preview):
            font = NativeFontMetrics(label, label._label.cget("font"))
            assert font.measure(label.cget("text")) <= label.winfo_width(), (label.cget("text"), label.winfo_width())
            assert label.winfo_x() + label.winfo_width() <= label.master.winfo_width(), label.cget("text")
        footer = app.lbl_cash.master
        button = app.btn_reset_daily_stats
        assert button.winfo_x() + button.winfo_width() <= footer.winfo_width()
        if int(app.lbl_cash.grid_info()["row"]) == 0:
            assert app.lbl_pnl.winfo_x() + app.lbl_pnl.winfo_width() <= app.lbl_cash.winfo_x()
            assert app.lbl_cash.winfo_x() + app.lbl_cash.winfo_width() <= button.winfo_x()
        stable_footer = (app.lbl_pnl.cget("text"), app.lbl_cash.cget("text"), app.lbl_cash.grid_info()["row"],
                         footer.winfo_height(), app._current_height)
        for _ in range(20):
            app._paint_account(status=status)
            app.update()
            assert (app.lbl_pnl.cget("text"), app.lbl_cash.cget("text"), app.lbl_cash.grid_info()["row"],
                    footer.winfo_height(), app._current_height) == stable_footer
        assert not app.quantity.get() and not app.queue.list_all()
        app.symbol.set("HDB")
        app._symbol_changed("HDB")
        app.update()
        assert app.lbl_price.cget("text") == "22,150"
        assert app.lbl_order_value_title.cget("text") == "VỐN + PHÍ"
        assert app.preview_qty_value.cget("text") == "600"
        assert not callback_errors, callback_errors
        print("COMPACT_TICKET_OK", flush=True)
'''


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("scaling", ["1.0", "1.5"])
def test_native_footer_and_switching_blocked_symbols_are_readable_without_live_services(mode, scaling):
    project = Path(__file__).resolve().parents[3]
    marker = '        # Native Tk typing must survive periodic AUTO refreshes.'
    cleanup = STARTUP_SMOKE[STARTUP_SMOKE.rindex('    finally:\n        for popup in popups:'):]
    script = STARTUP_SMOKE.split(marker)[0] + PROBE + cleanup
    result = subprocess.run([sys.executable, "-B", "-c", script], cwd=project,
        env={**os.environ, "STARTUP_SMOKE_MODE": mode, "STARTUP_SMOKE_SCALING": scaling},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=35)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "COMPACT_TICKET_OK" in result.stdout


# preview money feedback
class Label:
    def __init__(self):
        self.options = {}

    def configure(self, **options):
        self.options.update(options)

    def cget(self, key):
        return self.options.get(key)


def value(text):
    return SimpleNamespace(get=lambda: text)


@pytest.mark.parametrize("checks,budget,reason,waiting", [
    ({}, 0, "CHỜ TIỀN TÀI KHOẢN", True),
    ({"order_budget": 0, "available_cash": 0}, 0, "TIỀN KHẢ DỤNG = 0", False),
    ({"order_budget": 0, "available_cash": 50_000_000, "exposure": 0}, 0, "P1 CHƯA CHO PHÉP MUA", False),
    ({"order_budget": 0, "available_cash": 50_000_000, "exposure_room": 0}, 0, "HẾT ROOM P1", False),
    ({"order_budget": 0, "available_cash": 50_000_000, "no_compound_limited": True}, 0, "HẾT VỐN NO-COMPOUND", False),
    ({"order_budget": 0, "available_cash": 50_000_000}, 0, "NGÂN SÁCH MUA = 0", False),
    ({"order_budget": 1_000_000, "available_cash": 1_000_000}, 1_000_000, "THIẾU TIỀN CHO 100 CP", False),
    ({"order_budget": 1_000_000, "available_cash": 50_000_000}, 1_000_000, "VỐN AUTO CHƯA ĐỦ 100 CP", False),
])
def test_feedback_distinguishes_limits_from_missing_money(checks, budget, reason, waiting):
    feedback = _auto_quantity_feedback(checks, 74.2, budget, 0)
    assert feedback["reason"] == reason
    assert feedback["waiting"] is waiting


def ticket(tmp_path, mode="REAL", cash=50_000_000):
    class Ticket(DashboardPanelsMixin, DashboardActionsMixin):
        pass

    view = Ticket()
    view.settings = config.AppSettings.from_dict({
        "watchlist": ["MSN", "CTS", "HDB", "IDC"],
        "priority_symbols": ["MSN", "CTS", "HDB", "IDC"],
        "priority_capital_enabled": True, "priority_total_capital": 50_000_000,
        "priority_allocations": {symbol: {"limit_vnd": limit, "use_pct": 50}
                                 for symbol, limit in [("MSN", 15_000_000), ("CTS", 15_000_000),
                                                       ("HDB", 5_000_000), ("IDC", 15_000_000)]},
        "market_phase_override_enabled": True, "market_phase_override_exposure_pct": 100,
        "rule_parameters": {"max_positions": 4, "force_min_lot_enabled": True},
    })
    view.mode, view.symbol, view.order_type = value(mode), value("MSN"), value("MARKET")
    view.queue = OrderQueue(tmp_path / "queue.json")
    view.trade_state = TradeStateStore(tmp_path / "trades.json")
    view.rule_state = RuleStateStore(tmp_path / "rules.json")
    view.snapshots = {mode: ({"equity": cash, "availableCash": cash}, [], [])}
    view.quantity = Label()
    view.quantity.get = lambda: ""
    return view


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_msn_market_cap_50_percent_cannot_be_forced_over_budget(tmp_path, mode):
    view = ticket(tmp_path, mode)
    status = {"ticks": {"MSN": {"price": 74.2, "ceiling_price": 80.4}}}
    qty, budget, forced = view._suggested_order_quantity(74.2, status, "MSN")
    assert (qty, forced) == (0, False)
    assert budget == pytest.approx(7_500_000 / 1.00045)
    feedback = view._preview_auto_feedback
    assert feedback["reason"] == "HẠN MỨC CHƯA ĐỦ 100 CP"
    assert "80,400" in feedback["hint"]
    assert "15.00 tr × 50%" in feedback["hint"]
    assert "Để dành/chưa chia: 25.00 tr" in feedback["hint"]
    # A priced LO fits the same cap; no business rule or quantity was loosened.
    view.order_type = value("LO")
    assert view._suggested_order_quantity(74.2, status, "MSN")[0] == 100
    assert view.queue.list_all() == []
    assert view.trade_state.list_cycles() == []


def test_msn_keeps_own_cap_when_cash_is_below_the_total_priority_allocation(tmp_path):
    view = ticket(tmp_path, cash=40_000_000)
    qty, budget, forced = view._suggested_order_quantity(74.2, {"ticks": {"MSN": {"ceiling_price": 80.4}}}, "MSN")
    assert qty == 0 and not forced
    assert budget == pytest.approx(7_500_000 / 1.00045)
    assert view._preview_auto_feedback["reason"] == "HẠN MỨC CHƯA ĐỦ 100 CP"
    assert "40,000,000 đ" in view._preview_auto_feedback["hint"]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("pending_status", ["PENDING", "WAITING_TOKEN", "WORKING"])
def test_vps_pending_msn_buy_uses_remaining_cap_and_recovers_after_cancel(tmp_path, mode, pending_status):
    view = ticket(tmp_path, mode)
    view._fee_rates = {("MSN", "BUY"): 0.0012}
    fee_rate = 0.0012 if mode == "REAL" else config.PAPER_BUY_FEE_RATE
    pending_cost = 7_420_000 * (1 + fee_rate)
    view.settings.priority_allocations = {
        symbol: {"limit_vnd": (5 if symbol == "IDC" else 15) * 1_000_000, "use_pct": 100}
        for symbol in ("MSN", "CTS", "HDB", "IDC")
    }
    status = {"ticks": {"MSN": {"price": 74.2, "ceiling_price": 79.3}}}
    assert view._suggested_order_quantity(74.2, status, "MSN")[0] == 100
    intent = OrderIntent.create("MSN", "BUY", 100, "MARKET", execution_mode=mode, source="MANUAL")
    intent.details["reservation_price"] = 74.2
    intent.status = pending_status
    view.queue.add(intent)
    checks = view._preview_entry_checks("MSN", status)
    assert checks["available_cash"] == 50_000_000
    assert checks["symbol_pending_buy_count"] == 1
    assert checks["symbol_pending_buy_quantity"] == 100
    assert checks["priority_capital"]["pending_cost_vnd"] == pytest.approx(pending_cost)
    assert checks["priority_capital"]["holding_cost_vnd"] == 0
    quantity, budget, forced = view._suggested_order_quantity(74.2, status, "MSN")
    assert (quantity, forced) == (0, False)
    assert budget == pytest.approx((15_000_000 - pending_cost) / (1 + fee_rate))
    feedback = view._preview_auto_feedback
    assert feedback["reason"] == "BUY ĐANG CHỜ"
    assert feedback["pending"] is True
    assert "100 CP chưa khớp" in feedback["hint"]
    expected_money = ("7.43 tr", "7.57 tr", "7.94 tr") if mode == "REAL" else ("7.42 tr", "7.58 tr", "7.93 tr")
    assert all(value in feedback["hint"] for value in expected_money)
    assert "hủy yêu cầu cũ" in feedback["hint"]
    assert len(feedback["hint"].splitlines()) == 5
    assert len(view.queue.list_all()) == 1
    if pending_status == "WORKING":
        # A real in-flight order is released only by a confirmed broker outcome.
        view.queue._update(intent.id, status="CANCELLED")
    else:
        assert view.queue.cancel_local(intent.id)
    assert view._suggested_order_quantity(74.2, status, "MSN")[0] == 100
    assert view._preview_auto_feedback["pending"] is False
    assert view._preview_entry_checks("MSN", status)["symbol_pending_buy_count"] == 0


def test_pending_real_buy_does_not_reserve_paper_money(tmp_path):
    view = ticket(tmp_path, "PAPER")
    view.settings.priority_allocations["MSN"]["use_pct"] = 100
    intent = OrderIntent.create("MSN", "BUY", 100, "MARKET", execution_mode="REAL")
    intent.details["reservation_price"] = 74.2
    view.queue.add(intent)
    status = {"ticks": {"MSN": {"ceiling_price": 79.3}}}
    checks = view._preview_entry_checks("MSN", status)
    assert checks["symbol_pending_buy_count"] == 0
    assert checks["priority_capital"]["pending_cost_vnd"] == 0
    assert view._suggested_order_quantity(74.2, status, "MSN")[0] == 100


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_tiny_cash_reports_missing_money_before_reserved_priority(tmp_path, mode):
    view = ticket(tmp_path, mode=mode, cash=2192)
    view.settings.priority_allocations["MSN"]["use_pct"] = 100
    quantity, budget, forced = view._suggested_order_quantity(
        74.2, {"ticks": {"MSN": {"price": 74.2, "ceiling_price": 80.4}}}, "MSN",
    )
    assert (quantity, budget, forced) == (0, 0, False)
    feedback = view._preview_auto_feedback
    assert feedback["reason"] == "THIẾU TIỀN CHO 100 CP"
    assert not feedback["waiting"]
    assert "2,192 đ" in feedback["hint"] and "80,400" in feedback["hint"]
    assert "VỐN ĐÃ GIỮ" not in feedback["hint"]
    assert "không phải tiền sẵn có" in feedback["hint"]
    assert len(feedback["hint"].splitlines()) <= 5
    assert not view.queue.list_all()


def test_missing_bound_does_not_fabricate_a_minimum_lot_cash_failure():
    feedback = _auto_quantity_feedback(
        {"order_budget": 2192, "available_cash": 2192}, 74.2, 2192, 0, missing_bound=True,
    )
    assert feedback["waiting"] and feedback["reason"] == "CHỜ GIÁ TRẦN TÍNH KL"


def test_status_hover_reports_actual_price_error_not_previous_auto_failure():
    view = DashboardPanelsMixin()
    view.preview_status_reason = SimpleNamespace(cget=lambda _key: "Giá LO không hợp lệ")
    view._preview_auto_feedback = {"reason": "THIẾU TIỀN CHO 100 CP", "hint": "old cash failure"}
    assert view._order_status_hint() == "Giá LO không hợp lệ"


def test_paper_100m_without_own_cap_can_buy_msn(tmp_path):
    view = ticket(tmp_path, mode="PAPER", cash=100_000_000)
    view.settings.priority_capital_enabled = False
    qty, budget, forced = view._suggested_order_quantity(
        74.2, {"ticks": {"MSN": {"ceiling_price": 80.4}}}, "MSN")
    # Three other envelopes reserve their purchase fee as well.
    assert budget == pytest.approx((100_000_000 - 3 * 25_000_000 * 1.00045) / 1.00045)
    assert (qty, forced) == (300, False)
    assert view._preview_auto_feedback["reason"] == ""
    # Turning the explicit envelope back on caps the same 100m account at 7.5m.
    view.settings.priority_capital_enabled = True
    assert view._suggested_order_quantity(74.2, {"ticks": {"MSN": {"ceiling_price": 80.4}}}, "MSN")[0] == 0
    assert view._preview_auto_feedback["reason"] == "HẠN MỨC CHƯA ĐỦ 100 CP"


def test_paper_switch_and_reference_recovery_never_misreport_zero_cash(tmp_path, monkeypatch):
    view = ticket(tmp_path, mode="PAPER", cash=99_973_842.9)
    value = DNSEClient(api_key="fake", api_secret="fake", account_no="offline")
    clock = [datetime(2026, 10, 8, 14, tzinfo=VN_TZ).timestamp()]
    value._now = lambda: clock[0]
    responses = iter([(False, None, 429, "rate limited"),
                      (True, {"ceilingPrice": 80.4}, 200, ""),
                      (False, None, 503, "unavailable")])
    monkeypatch.setattr(value, "_request", lambda *_a, **_kw: next(responses))
    tick = {"symbol": "MSN", "price": 74.2, "ceiling_price": 0}
    tick = tick_with_price_bound(tick, value.get_secdef("MSN"))
    status = {"ticks": {"MSN": tick}}
    assert view._suggested_order_quantity(74.2, status, "MSN")[0] == 0
    assert view._preview_auto_feedback["reason"] == "CHỜ GIÁ TRẦN TÍNH KL"
    assert view._preview_auto_feedback["waiting"]
    assert view.snapshots["PAPER"][0]["availableCash"] == 99_973_842.9

    # A successful reference distinguishes a real envelope limit from API failure.
    clock[0] += 61
    status["ticks"]["MSN"] = tick_with_price_bound(tick, value.get_secdef("MSN"))
    assert view._suggested_order_quantity(74.2, status, "MSN")[0] == 0
    assert view._preview_auto_feedback["reason"] == "HẠN MỨC CHƯA ĐỦ 100 CP"
    view.settings.priority_allocations["MSN"]["use_pct"] = 100
    assert view._suggested_order_quantity(74.2, status, "MSN")[0] == 100

    # A short outage cannot turn the recovered bound back into zero.
    clock[0] += 61
    status["ticks"]["MSN"] = tick_with_price_bound(tick, value.get_secdef("MSN"))
    assert view._suggested_order_quantity(74.2, status, "MSN")[0] == 100
    view.snapshots["REAL"] = ({"equity": 0, "availableCash": 0}, [], [])
    view.mode = value_control = SimpleNamespace(get=lambda: "REAL")
    assert view._suggested_order_quantity(74.2, status, "MSN")[0] == 0
    value_control.get = lambda: "PAPER"
    assert view._suggested_order_quantity(74.2, status, "MSN")[0] == 100
    assert view.queue.list_all() == []
    assert view.trade_state.list_cycles() == []


@pytest.mark.parametrize("definition", [None, {}, {"ceilingPrice": 0},
                                        {"ceilingPrice": "bad"}, {"ceilingPrice": float("nan")}])
def test_expired_or_invalid_reference_cannot_reuse_old_tick_bound(definition):
    old = {"symbol": "MSN", "price": 74.2, "ceiling_price": 80.4}
    updated = tick_with_price_bound(old, definition)
    assert "ceiling_price" not in updated
    assert updated["price"] == 74.2
    assert old["ceiling_price"] == 80.4


@pytest.mark.parametrize("failed_book", ["REAL", "PAPER", "RECONCILE"])
def test_failed_account_refresh_does_not_discard_other_book(tmp_path, failed_book):
    from concurrent.futures import Future
    view = ticket(tmp_path, mode="PAPER", cash=100_000_000)
    failed_side = "REAL" if failed_book == "RECONCILE" else failed_book
    previous = ({"stock": {"availableCash": 123_000}}, [], [])
    view.snapshots = {failed_side: previous}
    view.histories = {}
    view.running, view._snapshot_busy, view.telegram = True, False, None
    view.real = SimpleNamespace(configured=lambda: True)
    view.logger = SimpleNamespace(warning=lambda *_args: None)
    view._refresh_local = lambda: None
    view._post_ui = lambda callback: callback()
    view.after = lambda *_args: None
    def snapshot(mode):
        if mode == failed_book:
            raise RuntimeError(f"OFFLINE {mode} FAILED")
        return ({"equity": 100_000_000, "stock": {"availableCash": 100_000_000}}, [], [{"id": mode}])
    def reconcile(*_args):
        if failed_book == "RECONCILE":
            raise RuntimeError("OFFLINE RECONCILE FAILED")
        return []
    def submit(work):
        result = Future()
        try:
            result.set_result(work())
        except Exception as error:
            result.set_exception(error)
        return result
    view.execution = SimpleNamespace(account_snapshot=snapshot, reconcile_external_sells=reconcile)
    view._io_executor = SimpleNamespace(submit=submit)
    view._refresh_snapshots()
    good_book = "REAL" if failed_book == "PAPER" else "PAPER"
    assert view.snapshots[good_book][0]["stock"]["availableCash"] == 100_000_000
    assert not view._snapshot_busy
    assert view.snapshots[failed_side] == previous
    if good_book == "PAPER":
        assert view.histories["PAPER"] == [{"id": "PAPER"}]
        view.settings.priority_capital_enabled = False
        assert view._suggested_order_quantity(74.2, {"ticks": {"MSN": {"ceiling_price": 80.4}}}, "MSN")[0] == 300


def test_missing_bound_updates_old_quantity_placeholder_and_waits(tmp_path):
    view = ticket(tmp_path)
    view._suggested_order_quantity(74.2, {"ticks": {"MSN": {"ceiling_price": 80.4}}}, "MSN")
    view.order_type = value("LO")
    assert view._suggested_order_quantity(74.2, {}, "MSN")[0] == 100
    assert view.quantity.options["placeholder_text"] == "100 CP"
    view.order_type = value("MARKET")
    assert view._suggested_order_quantity(74.2, {}, "MSN")[0] == 0
    assert view.quantity.options["placeholder_text"] == "AUTO"
    assert view._preview_auto_feedback["waiting"]
    assert view._preview_auto_feedback["reason"] == "CHỜ GIÁ TRẦN TÍNH KL"


@pytest.mark.parametrize("missing", [False, True])
@pytest.mark.parametrize("manual", [False, True])
def test_full_preview_zero_cash_is_blocked_but_missing_snapshot_is_waiting(tmp_path, missing, manual):
    view = ticket(tmp_path, cash=0)
    if missing:
        view.snapshots["REAL"] = ({}, [], [])
    view.tp, view.sl = value("7%"), value("-3.5%")
    view._current_tick_price = 74.2
    view._current_tick = {"symbol": "MSN", "price": 74.2, "timestamp": time.time()}
    view._symbol_exchange = lambda *_args: "HOSE"
    view._preview_buy_fee = lambda *_args: 0.0
    view._preview_indicator_details = lambda *_args: {}
    view._refresh_rule_preview = lambda *_args: None
    view._em_states = {}
    if manual:
        view.quantity.get = lambda: "100"
        view._preview_auto_feedback = {"hint": "WRONG BOOK OLD MONEY"}
    view.real = SimpleNamespace(has_trading_token=lambda: True)
    for name in ("order_title", "status_badge", "status_reason", "live_value", "entry_value",
                 "qty_title", "qty_value", "cash_value", "fee_value", "tp_value", "tp_detail",
                 "sl_value", "sl_detail", "route_value", "normal_value", "normal_detail",
                 "em_normal", "em_exit", "exit_value", "exit_detail", "atr", "atr_detail"):
        setattr(view, f"preview_{name}", Label())
    view.execute_button = Label()
    view._refresh_full_order_preview({"market_status": "CLOSED", "ticks": {"MSN": {
        "symbol": "MSN", "price": 74.2, "timestamp": time.time(), "ceiling_price": 80.4}}})
    assert "WRONG BOOK" not in view._auto_quantity_hint()
    if manual:
        assert view.preview_qty_value.options["text"] == "100"
        assert view.preview_status_badge.options["text"] == ("CHỜ" if missing else "CHẶN")
        assert view.preview_status_reason.options["text"] == (
            "CHỜ DỮ LIỆU VỐN" if missing else "VƯỢT VỐN")
        assert view.preview_route_value.options["text"] == ("CHỜ" if missing else "CHẶN")
        assert view.execute_button.options["text"] == ("CHỜ DỮ LIỆU" if missing else "KIỂM TRA")
        assert view._order_status_hint() == view._preview_manual_feedback["hint"]
        assert view.queue.list_all() == []
        return
    assert view.preview_status_badge.options["text"] == ("CHỜ" if missing else "CHẶN")
    assert view.preview_status_reason.options["text"] == ("CHỜ TÀI KHOẢN" if missing else "TIỀN = 0")
    assert view.preview_route_value.options["text"] == ("CHỜ" if missing else "CHẶN")
    assert view.execute_button.options["text"] == ("CHỜ DỮ LIỆU" if missing else "TIỀN = 0")
    assert view.preview_qty_value.options["text"] == ("—" if missing else "< 100")
    assert view.queue.list_all() == []


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_full_preview_pending_buy_is_a_compact_warning_not_a_system_error(tmp_path, mode):
    view = ticket(tmp_path, mode)
    view.settings.priority_allocations["MSN"]["use_pct"] = 100
    intent = OrderIntent.create("MSN", "BUY", 100, "MARKET", execution_mode=mode)
    intent.details["reservation_price"] = 74.2
    view.queue.add(intent)
    view.tp, view.sl = value("7%"), value("-3.5%")
    view._current_tick_price = 74.2
    view._symbol_exchange = lambda *_args: "HOSE"
    view._preview_buy_fee = lambda *_args: 0.0
    view._preview_indicator_details = lambda *_args: {}
    view._refresh_rule_preview = lambda *_args: None
    view._em_states = {}
    view.real = SimpleNamespace(has_trading_token=lambda: True)
    for name in ("order_title", "status_badge", "status_reason", "live_value", "entry_value",
                 "qty_title", "qty_value", "cash_value", "fee_value", "tp_value", "tp_detail",
                 "sl_value", "sl_detail", "route_value", "normal_value", "normal_detail",
                 "em_normal", "em_exit", "exit_value", "exit_detail", "atr", "atr_detail"):
        setattr(view, f"preview_{name}", Label())
    view.preview_status_reason.cget = lambda key: view.preview_status_reason.options[key]
    view.execute_button = Label()
    view._refresh_full_order_preview({"market_status": "CLOSED", "ticks": {"MSN": {
        "symbol": "MSN", "price": 74.2, "timestamp": time.time(), "ceiling_price": 79.3}}})
    assert view.preview_status_badge.options["text"] == "BUY CHỜ"
    assert view.preview_status_reason.options["text"] == "BUY ĐANG CHỜ"
    assert view.preview_route_value.options["text"] == "CHỜ"
    assert view.execute_button.options["text"] == "BUY ĐANG CHỜ"
    assert view.execute_button.options["fg_color"] == "#4A3B16"
    assert "100 CP chưa khớp" in view._order_status_hint()
    assert "100 CP chưa khớp" in view._auto_quantity_hint()
    assert len(view.queue.list_all()) == 1


@pytest.mark.parametrize("balance,expected", [({}, "—"), ({"availableCash": 0}, "0")])
def test_account_cash_display_does_not_claim_zero_when_snapshot_is_missing(balance, expected):
    view = DashboardActionsMixin()
    view.mode, view.account_id = value("REAL"), "OFFLINE"
    view.settings = config.AppSettings()
    view.snapshots = {"REAL": (balance, [], [])}
    view.daily_fees = SimpleNamespace(summary=lambda *_args, **_kwargs: {})
    view.trade_state = SimpleNamespace(list_cycles=lambda: [])
    for name in ("equity", "account", "pnl", "cash"):
        setattr(view, f"lbl_{name}", Label())
    view._paint_account()
    assert view.lbl_account.options["text"].endswith(f"TIỀN KHẢ DỤNG {expected}")
    assert view.lbl_equity.options["text"] == ("0 ₫" if balance else "CHỜ TÀI KHOẢN")


def money_ticket(tmp_path, mode="REAL", quantity="200", kind="MARKET"):
    view = ticket(tmp_path, mode)
    view.settings.priority_allocations = {
        symbol: {"limit_vnd": (5 if symbol == "IDC" else 15) * 1_000_000, "use_pct": 100}
        for symbol in ("MSN", "CTS", "HDB", "IDC")
    }
    view._fee_rates = {("MSN", "BUY"): 0.0012}
    view._cached_fee_rate = lambda symbol, side: view._fee_rates.get((symbol, side))
    view.quantity.get = lambda: quantity
    view.order_type, view.price = value(kind), value("74,200")
    view.tp, view.sl = value("7%"), value("-3.5%")
    view._current_tick_price = 74.2
    view._symbol_exchange = lambda *_args: "HOSE"
    view._preview_indicator_details = lambda *_args: {}
    view._refresh_rule_preview = view._refresh_main_quote_display = lambda *_args: None
    view._em_states = {}
    view.real = SimpleNamespace(has_trading_token=lambda: True)
    view.execute_button = Label()
    for name in ("order_title", "status_badge", "status_reason", "live_value", "entry_value",
                 "qty_title", "qty_value", "cash_value", "fee_value", "tp_value", "tp_detail",
                 "sl_value", "sl_detail", "route_value", "normal_value", "normal_detail",
                 "em_normal", "em_exit", "exit_value", "exit_detail", "atr", "atr_detail"):
        setattr(view, f"preview_{name}", Label())
    for name in ("order_value", "quote_symbol", "fee_preview", "tp_title", "sl_title", "tp_preview", "sl_preview"):
        setattr(view, f"lbl_{name}", Label())
    status = {"market_status": "CLOSED", "ticks": {"MSN": {
        "symbol": "MSN", "price": 74.2, "ceiling_price": 79.3, "timestamp": time.time(),
    }}}
    view.bridge = SimpleNamespace(read_status=lambda: status)
    return view, status


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("kind", ["MARKET", "LO", "ATO", "ATC"])
@pytest.mark.parametrize("quantity", ["", "100", "200"])
@pytest.mark.parametrize("phase", ["OPEN", "CLOSED"])
def test_money_and_fee_use_same_basis_as_priority_guard_in_both_ticket_views(tmp_path, monkeypatch, mode, kind, quantity, phase):
    from viking_v2.dashboard.view import _compact_vnd

    view, _status = money_ticket(tmp_path, mode, quantity, kind)
    monkeypatch.setattr("viking_v2.dashboard.panels.market_phase", lambda **kwargs: (phase, phase))
    _status["market_status"] = phase
    settings_before = view.settings.to_dict()
    view._update_order_preview()
    actual_quantity = int(quantity) if quantity else (200 if kind == "LO" else 100)
    price = 74.2 if kind == "LO" else 79.3
    rate = .0012 if mode == "REAL" else .00045
    gross = actual_quantity * price * 1000
    fee, total = gross * rate, gross * (1 + rate)
    assert view._preview_ticket_money["total"] == pytest.approx(total)
    assert view.lbl_order_value.options["text"] == f"{total:,.0f} ₫"
    assert view.preview_cash_value.options["text"] == _compact_vnd(total)
    assert view.lbl_fee_preview.options["text"] == view.preview_fee_value.options["text"] == _compact_vnd(fee)
    fee_text = f"{fee:,.2f}".rstrip("0").rstrip(".")
    total_text = f"{total:,.2f}".rstrip("0").rstrip(".")
    assert f"{gross:,.0f} đ + phí {fee_text} đ = {total_text} đ" in view._ticket_money_hint()
    assert f"Lệnh cần {total:,.0f} đ gồm phí" in view._preview_manual_feedback["hint"]
    assert ("giá LO" if kind == "LO" else "giá trần") in view._ticket_money_hint()
    assert len(view._ticket_money_hint().splitlines()) <= 3
    assert "không cộng lần nữa" in view._ticket_fee_hint()
    if kind != "LO":
        assert f"{actual_quantity * 74200 * (1 + rate):,.0f} đ gồm phí" in view._ticket_money_hint()
    assert view.preview_tp_detail.options["text"] == "+" + _compact_vnd(actual_quantity * 74200 * .07)
    expected_badge = (
        "CHẶN" if actual_quantity == 200 and kind != "LO"
        else "THEO VỐN" if not quantity
        else "READY" if phase == "OPEN" and kind in {"MARKET", "LO"}
        else "CACHE"
    )
    assert view.preview_status_badge.options["text"] == expected_badge
    assert view.settings.to_dict() == settings_before
    assert not view.queue.list_all() and not view.trade_state.list_cycles()


@pytest.mark.parametrize("bound", [None, 0, "bad", float("nan"), float("inf")])
def test_missing_price_bound_clears_money_and_fee_not_fallback_to_market_price(tmp_path, bound):
    view, status = money_ticket(tmp_path)
    view._update_order_preview()
    status["ticks"]["MSN"]["ceiling_price"] = bound
    view._update_order_preview()
    assert view.lbl_order_value.options["text"] == view.preview_cash_value.options["text"] == "CHỜ GIÁ"
    assert view.lbl_fee_preview.options["text"] == view.preview_fee_value.options["text"] == "—"
    assert view._preview_ticket_money["total"] is None
    assert "Chờ giá trần" in view._ticket_money_hint()


def test_unknown_real_fee_does_not_look_like_zero_or_reuse_paper_fee(tmp_path):
    view, _status = money_ticket(tmp_path, "PAPER")
    view._update_order_preview()
    view.mode = value("REAL")
    view.snapshots["REAL"] = view.snapshots["PAPER"]
    view._fee_rates.clear()
    view._update_order_preview()
    assert view.lbl_order_value.options["text"] == view.preview_cash_value.options["text"] == "CHỜ PHÍ"
    assert view.lbl_fee_preview.options["text"] == view.preview_fee_value.options["text"] == "CHỜ"
    assert "đang chờ phí DNSE" in view._ticket_money_hint()
    assert view._preview_ticket_money["fee"] is None


def test_switch_book_ticker_and_order_kind_recomputes_current_money_hint(tmp_path):
    view, status = money_ticket(tmp_path)
    view._update_order_preview()
    assert view.lbl_order_value.options["text"] == "15,879,032 ₫"
    view.mode = value("PAPER")
    view.snapshots["PAPER"] = view.snapshots["REAL"]
    view._update_order_preview()
    assert view.lbl_order_value.options["text"] == "15,867,137 ₫"
    view.order_type = value("LO")
    view._update_order_preview()
    assert view.lbl_order_value.options["text"] == "14,846,678 ₫"
    assert "giá trần" not in view._ticket_money_hint()
    view.symbol, view.order_type = value("CTS"), value("MARKET")
    view._current_tick_price = 19.65
    status["ticks"]["CTS"] = {"symbol": "CTS", "price": 19.65, "ceiling_price": 21.25, "timestamp": time.time()}
    view._update_order_preview()
    assert view.lbl_order_value.options["text"] == "4,251,912 ₫"
    assert "79,300" not in view._ticket_money_hint()
    # A quote indexed under the new symbol must not borrow another symbol's bound.
    status["ticks"]["CTS"]["symbol"] = "MSN"
    view._update_order_preview()
    assert view.lbl_order_value.options["text"] == "CHỜ GIÁ"


def test_fee_zero_is_known_but_invalid_fee_is_missing(tmp_path):
    view, status = money_ticket(tmp_path)
    for rate in [0, float("nan"), float("inf"), -1]:
        view._preview_buy_fee = lambda gross, *_args: gross * rate
        money = view._ticket_money_preview("MSN", "REAL", "MARKET", 200, 74.2, status["ticks"]["MSN"])
        assert money["fee"] == 0 if rate == 0 else money["fee"] is None
        assert money["total"] == 15_860_000 if rate == 0 else money["total"] is None
