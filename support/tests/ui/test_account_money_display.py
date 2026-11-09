"""NAV and available cash are distinct; account display does not trade."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from viking_v2 import config
from viking_v2.dashboard.account_money import account_money, account_money_hint, guarded_nav_display
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.dashboard.view import COL_GREEN, COL_RED, COL_WARN
from viking_v2.connections.dnse.client import DNSEClient
from support.tests.history.test_history_realized_pnl import scenario
from support.tests.history.test_trade_history_display import epoch
from concurrent.futures import Future, ThreadPoolExecutor
import threading
import time


def test_reported_nav_is_never_replaced_by_50m_available_cash():
    for balance in ({"netAssetValue": 49951941, "stock": {"availableCash": 50000000}},
                    {"stock": {"netAssetValue": 49951941, "availableCash": 50000000}}):
        result = account_money(balance, [])
        assert result["value"] == 49951941 and result["kind"] == "NAV"
        assert result["available"] == 50000000


def test_nav_estimate_uses_total_cash_and_debt_with_holdings_not_available_cash():
    # Synthetic components to verify arithmetic, not a retrieved live payload.
    balance = {"stock": {"totalCash": 50000000, "availableCash": 50000000, "totalDebt": 13608059}}
    positions = [{"symbol": "HDB", "openQuantity": 600, "marketPrice": 22600, "price_unit": "VND"}]
    before = deepcopy((balance, positions))
    result = account_money(balance, positions)
    assert result["value"] == 49951941 and result["kind"] == "ESTIMATED_NAV"
    assert result["stock_value"] == 13560000
    assert before == (balance, positions)
    hint = account_money_hint(result)
    assert "50,000,000" in hint and "13,608,059" in hint and "13,560,000" in hint
    assert "có thể khác NAV trên DNSE" in hint


@pytest.mark.parametrize("price,unit", [(22600, "VND"), (22.6, "BOARD")])
def test_position_units_and_waiting_tplus_shares_are_included(price, unit):
    balance = {"stock": {"totalCash": 36391941, "availableCash": 30000000, "totalDebt": 0}}
    positions = [{"symbol": "HDB", "openQuantity": 600, "tradeQuantity": 0, "marketPrice": price, "price_unit": unit}]
    assert account_money(balance, positions)["value"] == 49951941


@pytest.mark.parametrize("position", [
    {"openQuantity": 600, "costPrice": 22650},
    {"marketPrice": 22600},
    {"openQuantity": 600, "marketPrice": "nan"},
])
def test_missing_current_valuation_does_not_invent_nav_from_entry_price(position):
    result = account_money({"stock": {"totalCash": 50000000, "availableCash": 50000000, "totalDebt": 13000000}}, [position])
    assert result["kind"] == "CASH" and result["value"] == 50000000


@pytest.mark.parametrize("nav", [None, "", "nan", "inf", "bad"])
def test_invalid_or_absent_nav_does_not_claim_zero_assets(nav):
    result = account_money({"netAssetValue": nav, "stock": {"availableCash": 50000000}}, [])
    assert result["value"] == 50000000 and result["kind"] == "CASH"


def test_explicit_zero_nav_is_authoritative():
    assert account_money({"netAssetValue": 0, "stock": {"availableCash": 50000000}}, [])["value"] == 0


def test_missing_cash_is_distinct_from_actual_zero_cash():
    assert account_money({"stock": {}}, [])["value"] is None
    assert account_money({"stock": {"availableCash": 0}}, [])["value"] == 0


def test_updated_broker_nav_replaces_cached_prior_snapshot_without_orders():
    clock = [1000.0]
    responses = [{"netAssetValue": 50000000, "stock": {"availableCash": 50000000}},
                 {"netAssetValue": 49951941, "stock": {"availableCash": 36391941}}]
    client = DNSEClient(api_key="OFFLINE", api_secret="OFFLINE", account_no="OFFLINE", now=lambda: clock[0])
    calls = []
    def request(method, path, **kwargs):
        calls.append((method, path))
        assert method == "GET" and path.endswith("/balances")
        return True, deepcopy(responses[len(calls)-1]), 200, ""
    client._request = request
    first = client.get_balance()
    clock[0] += 6
    second = client.get_balance()
    assert account_money(first, [])["value"] == 50000000
    assert account_money(second, [])["value"] == 49951941
    assert len(calls) == 2 and first["netAssetValue"] == 50000000


@pytest.mark.parametrize("nav,expected,caption", [
    (49951941, "49,951,941 ₫", "TỔNG TÀI SẢN / NAV"),
    (None, "49,951,941 ₫", "NAV ƯỚC TÍNH · API"),
])
def test_actual_account_card_keeps_nav_separate_from_cash_without_changing_settings(nav, expected, caption):
    class Label:
        def configure(self, **values):
            self.values = values
    balance = {"stock": {"totalCash": 50000000, "availableCash": 50000000, "totalDebt": 13608059}}
    if nav is not None:
        balance["netAssetValue"] = nav
    positions = [{"symbol": "HDB", "openQuantity": 600, "marketPrice": 22600, "price_unit": "VND"}]
    app = DashboardActionsMixin()
    app.mode, app.account_id = SimpleNamespace(get=lambda: "REAL"), "OFFLINE"
    app.settings = config.AppSettings()
    before = app.settings.to_dict()
    app.snapshots = {"REAL": (balance, positions, [])}
    app.trade_state = SimpleNamespace(list_cycles=lambda: [])
    app.daily_fees = SimpleNamespace(summary=lambda *_args, **_kwargs: {})
    for name in ("equity", "equity_title", "account", "pnl", "cash"):
        setattr(app, f"lbl_{name}", Label())
    app._paint_account()
    assert app.lbl_equity.values["text"] == expected
    assert app.lbl_equity_title.values["text"] == caption
    assert app.lbl_account.values["text"].endswith("TIỀN KHẢ DỤNG 50,000,000")
    assert app.settings.to_dict() == before


def test_sudden_zero_cash_keeps_only_display_nav_and_recovers_without_touching_buy_cash(monkeypatch):
    from viking_v2.trading.portfolio import cash_from_balance
    from viking_v2.trading.market import VN_TZ
    from datetime import datetime
    clock = [datetime(2026, 10, 27, 8, 30, tzinfo=VN_TZ).timestamp()]
    monkeypatch.setattr("viking_v2.dashboard.account_money.time.time", lambda: clock[0])
    class Label:
        def configure(self, **values):
            self.values = values
    app = DashboardActionsMixin()
    app.mode, app.account_id = SimpleNamespace(get=lambda: "REAL"), "OFFLINE"
    app.settings = config.AppSettings()
    app.trade_state = SimpleNamespace(list_cycles=lambda: [])
    app.daily_fees = SimpleNamespace(summary=lambda *_a, **_kw: {})
    for name in ("equity", "equity_title", "account", "pnl", "cash"):
        setattr(app, f"lbl_{name}", Label())
    positions = [dict(symbol="CTS", openQuantity=200, marketPrice=22200, price_unit="VND"),
                 dict(symbol="MSN", openQuantity=200, marketPrice=73000, price_unit="VND")]
    balance = dict(stock=dict(availableCash=37_487_864, totalCash=41_053_381, totalDebt=0))
    app.snapshots = {"REAL": (balance, positions, [])}
    app._paint_account()
    assert app.lbl_equity.values["text"] == "60,093,381 ₫"
    baseline = deepcopy((app.settings.to_dict(), positions))
    zero = dict(stock=dict(availableCash=0, totalCash=0, totalDebt=0))
    app.snapshots["REAL"] = (zero, positions, [])
    for seconds in (10, 60, 299):
        clock[0] = datetime(2026, 10, 27, 8, 30, tzinfo=VN_TZ).timestamp() + seconds
        zero = deepcopy(zero)  # Fresh zero responses must not extend the cache.
        app.snapshots["REAL"] = (zero, positions, [])
        app._paint_account()
        assert app.lbl_equity.values == dict(text="60,093,381 ₫", text_color=COL_WARN)
        assert app.lbl_equity_title.values["text"] == "NAV CŨ · API TIỀN 0"
        assert app.lbl_account.values["text"].endswith("TIỀN API 0 · CHỜ XÁC NHẬN")
        hint = app._account_money_hint()
        assert "08:30:00" in hint and "60,093,381đ" in hint and "NAV cũ" in hint
        assert "Tổng tiền (totalCash): 0 đ" in hint
        assert "không được dùng cấp vốn BUY" in hint
    clock[0] += 2
    app._paint_account()
    assert app.lbl_equity.values == dict(text="CHỜ NAV", text_color=COL_WARN)
    assert "quá 5 phút" in app._account_money_hint()
    assert cash_from_balance(zero) == 0
    assert account_money(*app.snapshots["REAL"][:2])["value"] == 19_040_000
    assert app.snapshots["REAL"][0] is zero
    assert (app.settings.to_dict(), positions) == baseline
    recovered = dict(stock=dict(availableCash=37_487_864, totalCash=41_053_381, totalDebt=0))
    app.snapshots["REAL"] = (recovered, positions, [])
    app._paint_account()
    assert app.lbl_equity.values == dict(text="60,093,381 ₫", text_color=COL_GREEN)
    assert app.lbl_equity_title.values["text"] == "NAV ƯỚC TÍNH · API"
    assert "CẢNH BÁO" not in app._account_money_hint()


@pytest.mark.parametrize("case", ["startup", "PAPER", "other_account", "positions_changed", "broker_nav", "next_day", "old_baseline"])
def test_zero_cash_warning_does_not_override_supported_zero_or_another_book(case):
    from datetime import datetime
    from viking_v2.trading.market import VN_TZ
    now = datetime(2026, 10, 27, 8, 30, tzinfo=VN_TZ).timestamp()
    view = SimpleNamespace(account_id="A")
    positions = [dict(symbol="CTS", openQuantity=200, marketPrice=22200, price_unit="VND")]
    good = dict(stock=dict(availableCash=1000000, totalCash=1000000, totalDebt=0))
    if case != "startup":
        guarded_nav_display(view, "REAL", good, positions, account_money(good, positions), now=now)
    zero = dict(stock=dict(availableCash=0, totalCash=0, totalDebt=0))
    mode = "PAPER" if case == "PAPER" else "REAL"
    if case == "other_account":
        view.account_id = "B"
    if case == "positions_changed":
        positions = [{**positions[0], "openQuantity": 300}]
    if case == "broker_nav":
        zero["netAssetValue"] = 0
    offset = 86400 if case == "next_day" else 301 if case == "old_baseline" else 5
    money = account_money(zero, positions)
    assert guarded_nav_display(view, mode, zero, positions, money, now=now + offset) == dict(value=money["value"], warning=False)


def test_repainting_old_balance_does_not_refresh_the_last_success_time():
    from datetime import datetime
    from viking_v2.trading.market import VN_TZ
    now = datetime(2026, 10, 27, 8, 30, tzinfo=VN_TZ).timestamp()
    view = SimpleNamespace(account_id="A")
    positions = [dict(symbol="CTS", openQuantity=200, marketPrice=22200, price_unit="VND")]
    good = dict(stock=dict(availableCash=1000000, totalCash=1000000, totalDebt=0))
    for seconds in (0, 60, 300):
        guarded_nav_display(view, "REAL", good, positions, account_money(good, positions), now=now + seconds)
    assert view._nav_display_guards["A", "REAL"]["at"] == now


@pytest.mark.parametrize("dpi", ["1.0", "1.5", "2.0"])
def test_native_account_card_exposes_zero_cash_warning_without_clipping_or_order_side_effects(dpi):
    import os
    from pathlib import Path
    import subprocess
    import sys
    from support.tests.ui.test_app_startup import STARTUP_SMOKE
    prefix = STARTUP_SMOKE.split('        # Native Tk typing must survive periodic AUTO refreshes.')[0]
    cleanup = STARTUP_SMOKE[STARTUP_SMOKE.rindex('    finally:\n        for popup in popups:'):]
    probe = '''
        from types import SimpleNamespace
        from viking_v2.dashboard.view import COL_WARN
        from viking_v2.dashboard.ui_compat import NativeFontMetrics
        app.geometry("1080x700+0+0")
        app.account_id = "OFFLINE0001"
        app.daily_fees = SimpleNamespace(summary=lambda *_a, **_kw: {})
        positions = [dict(symbol="CTS", openQuantity=200, marketPrice=22200, price_unit="VND"),
                     dict(symbol="MSN", openQuantity=200, marketPrice=73000, price_unit="VND")]
        app.snapshots["REAL"] = (dict(stock=dict(availableCash=37487864, totalCash=41053381, totalDebt=0)), positions, [])
        app._paint_account()
        app.snapshots["REAL"] = (dict(stock=dict(availableCash=0, totalCash=0, totalDebt=0)), positions, [])
        app._paint_account()
        settled = tk.BooleanVar(master=app, value=False)
        app.after(500, lambda: settled.set(True))
        app.wait_variable(settled)
        assert app.lbl_equity.cget("text") == "60,093,381 ₫"
        assert app.lbl_equity.cget("text_color") == COL_WARN
        assert app.lbl_equity_title.cget("text") == "NAV CŨ · API TIỀN 0"
        assert "CHỜ XÁC NHẬN" in app.lbl_account.cget("text")
        for label in (app.lbl_equity, app.lbl_equity_title, app.lbl_account):
            font = NativeFontMetrics(label, label._label.cget("font"))
            assert font.measure(label.cget("text")) <= label.winfo_width(), label.cget("text")
            assert label.winfo_x() + label.winfo_width() <= label.master.winfo_width()
        assert not app.queue.list_all() and not app.trade_state.list_cycles()
        assert not callback_errors, callback_errors
'''
    script = prefix + probe + cleanup
    script = script.replace('    app = VikingApp(account_id="PAPER")', '''    from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker
    ScalingTracker.get_window_dpi_scaling = classmethod(lambda cls, window: float(os.environ["NAV_TEST_DPI"]))
    app = VikingApp(account_id="PAPER")''', 1)
    result = subprocess.run([sys.executable, "-B", "-c", script], cwd=Path(__file__).resolve().parents[3],
        env={**os.environ, "STARTUP_SMOKE_MODE": "REAL", "STARTUP_SMOKE_SCALING": "1.0", "NAV_TEST_DPI": dpi},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=35)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("case", ["read_error", "missing", "direct_nav_baseline"])
def test_unconfirmed_reads_do_not_erase_or_refresh_the_cash_warning_baseline(case):
    from datetime import datetime
    from viking_v2.trading.market import VN_TZ
    now = datetime(2026, 10, 27, 8, 30, tzinfo=VN_TZ).timestamp()
    view = SimpleNamespace(account_id="A")
    positions = [dict(symbol="CTS", openQuantity=200, marketPrice=22200, price_unit="VND")]
    good = dict(stock=dict(availableCash=1000000, totalCash=1000000, totalDebt=0))
    if case == "direct_nav_baseline":
        good = dict(netAssetValue=5440000, stock=dict(availableCash=1000000))
    guarded_nav_display(view, "REAL", good, positions, account_money(good, positions), now=now)
    if case == "read_error":
        view._account_snapshot_faults = {"REAL": dict(stage="ACCOUNT_SNAPSHOT")}
        guarded_nav_display(view, "REAL", good, positions, account_money(good, positions), now=now + 30)
        view._account_snapshot_faults = {}
    elif case == "missing":
        missing = dict(stock={})
        guarded_nav_display(view, "REAL", missing, positions, account_money(missing, positions), now=now + 30)
    zero = dict(stock=dict(availableCash=0, totalCash=0, totalDebt=0))
    display = guarded_nav_display(view, "REAL", zero, positions, account_money(zero, positions), now=now + 60)
    assert display == dict(value=5440000, warning=True, cached_at=now, cached_value=5440000)


def pnl_subject(mode="REAL", *, pending=False, negative=False):
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 21150, 7605, 0, "B"),
                            (15, "13:30:00", "SELL", 100, 20750 if negative else 21550, 2586, 2155, "S")])
    cycle.execution_mode = mode
    for row in rows:
        row["execution_mode"] = mode
        if pending:
            row["fee"], row["tax"], row["fee_known"], row["tax_known"] = 0, 0, False, False
    class Label:
        def configure(self, **values):
            self.values = values
            self.updates = getattr(self, "updates", 0) + 1
    class Executor:
        def submit(self, work):
            future = Future()
            try:
                future.set_result(work())
            except Exception as exc:
                future.set_exception(exc)
            return future
    app = DashboardActionsMixin()
    app.mode, app.account_id = SimpleNamespace(get=lambda: mode), "OFFLINE"
    app.settings, app.running = config.AppSettings(), True
    app.snapshots = {mode: ({"netAssetValue": 50000000, "availableCash": 25000000}, [], [])}
    app.trade_state = SimpleNamespace(list_cycles=lambda: [cycle])
    summary = dict(pnl=0, fees=0, display_day="2026-10-15", rolled_over=False,
                   display_start=epoch(15, "00:00:00"), display_end=epoch(15, "14:00:00"))
    app.daily_fees = SimpleNamespace(history=SimpleNamespace(read_all=lambda: deepcopy(rows)),
                                    summary=lambda *_a, **_kw: dict(summary))
    app._io_executor, callbacks = Executor(), []
    app._post_ui = callbacks.append
    for name in ("equity", "equity_title", "account", "pnl", "cash"):
        setattr(app, f"lbl_{name}", Label())
    return app, rows, cycle, summary, callbacks


@pytest.mark.parametrize("mode,pending", [("REAL", False), ("REAL", True), ("PAPER", False)])
@pytest.mark.parametrize("negative", [False, True])
def test_account_footer_displays_partial_realized_pnl_and_marks_before_fees(mode, pending, negative):
    app, rows, cycle, _, callbacks = pnl_subject(mode, pending=pending, negative=negative)
    original = deepcopy((rows, cycle.to_dict(), app.settings.to_dict()))
    app._paint_account()
    assert "ĐANG TÍNH" in app.lbl_pnl.values["text"]
    callbacks.pop(0)()
    amount = (-40000 if pending else -47276) if negative else (40000 if pending else 32724)
    assert app.lbl_pnl.values["text"] == f"PNL: {amount:+,.0f}đ{'*' if pending else ''}"
    assert app.lbl_pnl.values["text_color"] == (COL_RED if negative else COL_GREEN)
    assert "cộng phần SELL đã khớp" in app._account_stats_hint()
    assert "TRƯỚC PHÍ" in app._account_stats_hint() and "1.1" in app._account_stats_hint()
    assert app.lbl_equity.values["text"] == "50,000,000 ₫"
    assert (rows, cycle.to_dict(), app.settings.to_dict()) == original


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_account_footer_keeps_last_result_while_same_period_inputs_refresh(mode):
    from viking_v2.models import OrderIntent
    app, _, _, _, callbacks = pnl_subject(mode)
    item = OrderIntent.create("CTS", "BUY", 500, "MARKET", execution_mode=mode)
    item.status = "CANCELLED"
    app.queue = SimpleNamespace(list_all=lambda: [item])
    app._paint_account()
    callbacks.pop(0)()
    before = app.lbl_pnl.values["text"], app.lbl_cash.values["text"]
    item.details["buy_watch"] = {"simulation": {"last_price": 23.05}}
    app._paint_account()
    assert (app.lbl_pnl.values["text"], app.lbl_cash.values["text"]) == before
    assert not callbacks  # Display-only prices must not enqueue another financial projection.


def test_account_footer_read_failure_keeps_known_result_instead_of_flashing_missing(monkeypatch):
    app, _, _, _, callbacks = pnl_subject()
    clock = [100.]
    monkeypatch.setattr("viking_v2.dashboard.actions.time.monotonic", lambda: clock[0])
    app._paint_account()
    callbacks.pop(0)()
    before = app.lbl_pnl.values["text"], app.lbl_cash.values["text"]
    def unavailable():
        raise OSError("temporary history read failure")
    app.daily_fees.history.read_all = unavailable
    clock[0] += 6
    app._paint_account()
    callbacks.pop(0)()
    assert (app.lbl_pnl.values["text"], app.lbl_cash.values["text"]) == before
    assert "giữ kết quả cùng kỳ" in app._account_stats_hint()


def test_unchanged_account_statistics_do_not_reconfigure_labels_on_every_poll():
    app, _, _, _, callbacks = pnl_subject()
    app._paint_account()
    callbacks.pop(0)()
    before = app.lbl_pnl.updates, app.lbl_cash.updates
    for _ in range(20):
        app._paint_account()
    assert (app.lbl_pnl.updates, app.lbl_cash.updates) == before


def test_account_statistics_never_reuse_other_book_values_during_refresh():
    app, _, _, _, callbacks = pnl_subject()
    selected = ["REAL"]
    app.mode = SimpleNamespace(get=lambda: selected[0])
    app._paint_account()
    callbacks.pop(0)()
    selected[0] = "PAPER"
    app.snapshots["PAPER"] = ({}, [], [])
    app._paint_account()
    assert app.lbl_pnl.values["text"] == "PNL: ĐANG TÍNH"
    assert app.lbl_cash.values["text"] == "PHÍ NGÀY: CHƯA XÁC NHẬN"


@pytest.mark.parametrize("changed", ["reset", "day", "account"])
def test_account_pnl_never_reuses_last_result_outside_its_accounting_scope(changed):
    app, _, _, summary, callbacks = pnl_subject()
    app._paint_account()
    callbacks.pop(0)()
    if changed == "reset":
        summary["display_start"] += 3600
    elif changed == "day":
        summary["display_day"] = "2026-10-16"
    else:
        app.account_id = "OTHER-OFFLINE"
    app._paint_account()
    assert app.lbl_pnl.values["text"] == "PNL: ĐANG TÍNH"


def test_financial_correction_keeps_old_number_until_replacement_result_is_ready():
    app, rows, cycle, _, callbacks = pnl_subject()
    app._paint_account()
    callbacks.pop(0)()
    rows[-1]["fee"] += 100
    cycle.fees_paid += 100
    cycle.net_pnl -= 100
    app._paint_account()
    assert app.lbl_pnl.values["text"] == "PNL: +32,724đ"
    callbacks.pop(0)()
    assert app.lbl_pnl.values["text"] == "PNL: +32,624đ"


def test_account_pnl_worker_fetches_confirmed_history_without_opening_history_popup_and_throttles(monkeypatch):
    app, rows, cycle, summary, callbacks = pnl_subject(pending=True)
    clock = [100.]
    monkeypatch.setattr("viking_v2.dashboard.actions.time.monotonic", lambda: clock[0])
    calls = []
    broker = [dict(orderId="B", symbol="HDB", side="BUY", quantity=300, fillQuantity=300,
        averagePrice=21150, fee=7605, orderStatus="FILLED", createdAt=epoch(12, "14:05:00")),
        dict(orderId="S", symbol="HDB", side="SELL", quantity=100, fillQuantity=100,
        averagePrice=21550, fee=2586, tax=2155, orderStatus="FILLED", createdAt=epoch(15, "13:30:00"))]
    app.real = SimpleNamespace(get_order_history=lambda *dates: calls.append(dates) or broker)
    app._paint_account()
    callbacks.pop(0)()
    assert app.lbl_pnl.values["text"] == "PNL: +32,724đ"
    assert calls == [("2026-10-12", "2026-10-15")]
    assert app._running_pnl_broker == broker
    clock[0] += 6
    app._paint_account()
    callbacks.pop(0)()
    assert len(calls) == 1


def test_reset_cutoff_discards_inflight_account_pnl_and_new_period_is_zero():
    app, _, cycle, summary, callbacks = pnl_subject()
    jobs = []
    def submit(work):
        future = Future()
        jobs.append((work, future))
        return future
    app._io_executor = SimpleNamespace(submit=submit)
    app._paint_account()
    summary["display_start"] = epoch(15, "13:31:00")
    app._paint_account()
    jobs[0][1].set_result(jobs[0][0]())
    callbacks.pop(0)()
    assert "ĐANG TÍNH" in app.lbl_pnl.values["text"]
    app._paint_account()
    jobs[1][1].set_result(jobs[1][0]())
    callbacks.pop(0)()
    assert app.lbl_pnl.values["text"] == "PNL: +0đ" and cycle.open_quantity == 200


def test_slow_account_pnl_projection_runs_off_the_ui_thread():
    app, _, cycle, summary, callbacks = pnl_subject()
    entered, release = threading.Event(), threading.Event()
    def read():
        entered.set()
        assert release.wait(5)
        return []
    app.daily_fees.history.read_all = read
    with ThreadPoolExecutor(max_workers=1) as pool:
        app._io_executor = pool
        started = time.monotonic()
        value, loading = app._account_realized_result(summary, [cycle])
        assert time.monotonic() - started < 1 and value is None and loading
        assert entered.wait(1)
        release.set()
