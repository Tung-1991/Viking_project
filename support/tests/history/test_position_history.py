"""Related regression cases; fixtures and assertions are preserved."""
from copy import deepcopy
from datetime import datetime
import pytest
from viking_v2.trading.market import VN_TZ
from viking_v2.trading.position_history import load_position_history, session_count
from viking_v2.trading.position_repair import restart_price_observations
from support.tests.positions.test_position_repair_and_tplus_alerts import account, g1
from concurrent.futures import Future
from types import MethodType
import customtkinter as ctk
from viking_v2.config import AppSettings
from viking_v2.dashboard.actions import DashboardActionsMixin
from support.tests.ui.test_demo_order_display import _widgets
from support.tests.positions.test_position_popup_responsiveness import open_popup


# position history
def stamp(day, clock="00:00:00"):
    return int(datetime.fromisoformat(f"2026-10-{day:02d}T{clock}").replace(tzinfo=VN_TZ).timestamp())


NOW = datetime.fromtimestamp(stamp(14, "15:00:00"), VN_TZ)


def payload(rows):
    keys = ("t", "o", "h", "l", "c", "v")
    return {"s": "ok", **{key: [row[index] for row in rows] for index, key in enumerate(keys)}}


class HistoryClient:
    def __init__(self):
        self.calls = []
        self.calendar = ["2026-10-09", "2026-10-12", "2026-10-13", "2026-10-14"]
        self.index_days = (9, 12, 13, 14)
        self.days = {day: payload([(stamp(day), 23, 24, 21, 23, 100)]) for day in (9, 12, 13, 14)}
        self.minutes = {day: payload([(stamp(day, "09:30:00"), 23, 24, 21, 23, 100)])
                        for day in (9, 12, 13, 14)}

    def get_working_dates(self, *, force=False):
        return self.calendar

    def get_ohlc(self, symbol, resolution, left, right):
        self.calls.append((symbol, resolution, left, right))
        if resolution == "1D":
            rows = []
            for day in self.index_days if symbol == "VNINDEX" else (9, 12, 13, 14):
                if left <= stamp(day) <= right:
                    data = self.days[day]
                    rows.extend(zip(*(data[key] for key in ("t", "o", "h", "l", "c", "v"))))
            return payload(rows)
        day = datetime.fromtimestamp(left, VN_TZ).day
        # Intentionally return out-of-range bars too; the reader must clip them.
        return deepcopy(self.minutes[day])


def historical_account(tmp_path, *, entered=stamp(9, "10:00:35"), mode="REAL"):
    trades, rules, queue, cycle = account(tmp_path, mode)
    cycle.opened_at = entered
    trades.save(cycle)
    return trades, rules, queue, cycle


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_three_sessions_use_historical_extrema_not_current_price(tmp_path, mode):
    trades, rules, queue, cycle = historical_account(tmp_path, mode=mode)
    client = HistoryClient()
    before = cycle.to_dict()
    history = load_position_history(client, cycle, now=NOW)
    assert history["session_dates"] == ["2026-10-12", "2026-10-13", "2026-10-14"]
    assert history["requested_sessions"] == history["loaded_sessions"] == 3
    assert history["high"] == 24 and history["low"] == 21
    repaired = restart_price_observations(trades, rules, queue, cycle.id, g1(23.1), history=history)
    assert repaired["mfe_pct"] == pytest.approx((24 / 22.65 - 1) * 100)
    assert repaired["mae_pct"] == pytest.approx((21 / 22.65 - 1) * 100)
    assert repaired["current_profit_pct"] == pytest.approx((23.1 / 22.65 - 1) * 100)
    assert repaired["normal_protection_count"] == 2
    assert trades.get(cycle.id).to_dict() == {**before, "auto_sell_enabled": False}
    assert repaired["price_history_evidence"]["coverage"] == "HISTORICAL_SESSIONS"
    # Continued observation after rebuilding keeps older high/low.
    later = rules.update_position_metrics("HDB", cycle.id, profit_pct=0, market_price=22.65)
    assert later["mfe_pct"] == repaired["mfe_pct"] and later["mae_pct"] == repaired["mae_pct"]


def test_sessions_skip_weekends_holidays_and_count_current_session(tmp_path):
    _, _, _, cycle = historical_account(tmp_path, entered=stamp(8, "10:00:00"))
    client = HistoryClient()
    result = load_position_history(client, cycle, 3, now=NOW, holidays=["2026-10-13"])
    assert result["session_dates"] == ["2026-10-09", "2026-10-12", "2026-10-14"]


def test_before_market_open_does_not_count_today(tmp_path):
    _, _, _, cycle = historical_account(tmp_path, entered=stamp(8, "10:00:00"))
    result = load_position_history(HistoryClient(), cycle, now=NOW.replace(hour=8))
    assert result["session_dates"] == ["2026-10-09", "2026-10-12", "2026-10-13"]


@pytest.mark.parametrize("exchange,clock", [("HOSE", "14:45:00"), ("HNX", "14:45:00"),
                                           ("UPCOM", "15:00:00"), ("", "15:00:00")])
@pytest.mark.parametrize("missing", ["high", "low", "daily"])
def test_completed_today_requires_matching_daily_extrema(tmp_path, exchange, clock, missing):
    trades, rules, _, cycle = historical_account(tmp_path)
    client = HistoryClient()
    if missing == "daily":
        client.days[14] = payload([])
    else:
        client.days[14] = payload([(stamp(14), 23, 26 if missing == "high" else 24,
                                   20 if missing == "low" else 21, 23, 100)])
    before = trades.get(cycle.id).to_dict(), rules.position_metrics("HDB", cycle.id)
    with pytest.raises(ValueError, match="chưa khớp đỉnh/đáy"):
        load_position_history(client, cycle, now=datetime.fromtimestamp(stamp(14, clock), VN_TZ),
                              exchange=exchange)
    assert (trades.get(cycle.id).to_dict(), rules.position_metrics("HDB", cycle.id)) == before


@pytest.mark.parametrize("exchange,clock", [("HOSE", "14:44:59"), ("HNX", "14:44:59"),
                                           ("UPCOM", "14:45:00"), ("", "14:45:00"),
                                           ("HOSE", "12:00:00")])
def test_unfinished_today_does_not_require_a_closed_daily_candle(tmp_path, exchange, clock):
    _, _, _, cycle = historical_account(tmp_path)
    client = HistoryClient()
    client.days[14] = payload([])
    history = load_position_history(client, cycle, now=datetime.fromtimestamp(stamp(14, clock), VN_TZ),
                                    exchange=exchange)
    assert history["high"] == 24 and history["low"] == 21
    assert history["loaded_sessions"] == 3


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("use_history", [True, False])
def test_repair_after_scale_in_keeps_extrema_on_the_next_update(tmp_path, mode, use_history):
    trades, rules, queue, cycle = historical_account(tmp_path, mode=mode)
    rules.update_position_metrics(cycle.symbol, cycle.id, profit_pct=0,
        market_price=cycle.avg_entry_price, entry_avg_price=cycle.avg_entry_price)
    trades.record_buy_fill(cycle.id, 100, 25)
    cycle = trades.get(cycle.id)
    before = cycle.to_dict()
    history = load_position_history(HistoryClient(), cycle, now=NOW) if use_history else None
    repaired = restart_price_observations(trades, rules, queue, cycle.id, g1(), history=history)
    later = rules.update_position_metrics(cycle.symbol, cycle.id,
        profit_pct=(23.1 / cycle.avg_entry_price - 1) * 100,
        market_price=23.1, entry_avg_price=cycle.avg_entry_price)
    for key in ("mfe_pct", "mae_pct", "peak_profit_pct"):
        assert later[key] == pytest.approx(repaired[key])
    assert repaired["entry_avg_price"] == cycle.avg_entry_price
    assert trades.get(cycle.id).to_dict() == {**before, "auto_sell_enabled": False}


def test_recent_entry_clips_pre_buy_bars_and_straddling_minute(tmp_path):
    _, _, _, cycle = historical_account(tmp_path, entered=stamp(14, "09:30:35"))
    client = HistoryClient()
    client.minutes[14] = payload([
        (stamp(14, "09:29:00"), 23, 99, 1, 23, 100),
        (stamp(14, "09:30:00"), 23, 90, 2, 23, 100),
        (stamp(14, "09:31:00"), 23, 23.5, 22.5, 23, 100),
        (stamp(15, "09:31:00"), 23, 88, 3, 23, 100),
    ])
    result = load_position_history(client, cycle, now=NOW)
    assert result["high"] == 23.5 and result["low"] == 22.5
    assert result["requested_sessions"] == 3 and result["loaded_sessions"] == 1
    assert result["started_at"] == stamp(14, "09:31:00")
    assert result["entry_minute_omitted"] is True


def test_exact_purchase_minute_is_included(tmp_path):
    _, _, _, cycle = historical_account(tmp_path, entered=stamp(14, "09:30:00"))
    result = load_position_history(HistoryClient(), cycle, now=NOW)
    assert result["started_at"] == stamp(14, "09:30:00")
    assert not result["entry_minute_omitted"]


@pytest.mark.parametrize("bad", ["", "0", "31", "3.5", "-3", "nan", True])
def test_session_count_rejects_invalid_input(bad):
    with pytest.raises(ValueError, match="Số phiên"):
        session_count(bad)


@pytest.mark.parametrize("failure", ["calendar", "empty_day", "truncated_high", "malformed", "wrong_board", "nan"])
def test_missing_or_unreliable_history_changes_no_account_state(tmp_path, failure):
    trades, rules, _, cycle = historical_account(tmp_path)
    client = HistoryClient()
    if failure == "calendar":
        client.calendar = []
        client.index_days = ()
    elif failure == "empty_day":
        client.minutes[13] = payload([])
    elif failure == "truncated_high":
        client.minutes[13]["h"] = [23.5]
    elif failure == "malformed":
        client.minutes[13]["l"] = []
    elif failure == "wrong_board":
        client.minutes[13]["boardId"] = "T1"
    else:
        client.minutes[13]["h"] = [float("nan")]
    before = trades.get(cycle.id).to_dict(), rules.position_metrics("HDB", cycle.id)
    with pytest.raises(ValueError):
        load_position_history(client, cycle, now=NOW)
    assert (trades.get(cycle.id).to_dict(), rules.position_metrics("HDB", cycle.id)) == before


def test_changed_position_cannot_apply_a_stale_preview(tmp_path):
    trades, rules, queue, cycle = historical_account(tmp_path)
    history = load_position_history(HistoryClient(), cycle, now=NOW)
    trades.record_buy_fill(cycle.id, 100, 25)
    before = trades.get(cycle.id).to_dict(), rules.position_metrics("HDB", cycle.id)
    with pytest.raises(ValueError, match="thay đổi"):
        restart_price_observations(trades, rules, queue, cycle.id, g1(), history=history)
    assert (trades.get(cycle.id).to_dict(), rules.position_metrics("HDB", cycle.id)) == before


def test_historical_repair_is_blocked_by_an_existing_broker_sell(tmp_path):
    from viking_v2.models import OrderIntent
    trades, rules, queue, cycle = historical_account(tmp_path)
    order = queue.add(OrderIntent.create("HDB", "SELL", 100, "MARKET", source="MANUAL",
                                      execution_mode="REAL", trade_id=cycle.id))
    queue._update(order.id, status="WORKING", broker_order_id="accepted")
    before = rules.position_metrics("HDB", cycle.id)
    history = load_position_history(HistoryClient(), cycle, now=NOW)
    result = restart_price_observations(trades, rules, queue, cycle.id, g1(), history=history)
    assert result["blocked_by_broker_orders"] == [order.id]
    assert rules.position_metrics("HDB", cycle.id) == before
    assert queue.get(order.id).status == "WORKING"


def test_explicit_vnd_candles_are_normalized(tmp_path):
    _, _, _, cycle = historical_account(tmp_path)
    client = HistoryClient()
    client.minutes[14] = payload([(stamp(14, "09:30:00"), 23000, 24000, 21000, 23000, 100)])
    client.minutes[14]["price_unit"] = "VND"
    result = load_position_history(client, cycle, now=NOW)
    assert result["high"] == 24 and result["low"] == 21


def test_popup_validates_and_forwards_session_count_without_saving_controls(ui_root, monkeypatch, tmp_path):
    import customtkinter as ctk
    from support.tests.positions.test_position_popup_responsiveness import prepare, open_popup
    from support.tests.ui.test_demo_order_display import _widgets
    app, _, action = prepare(ui_root, monkeypatch, tmp_path)
    before = app.trade_state.get(action["trade_id"]).to_dict()
    calls = []
    monkeypatch.setattr(ui_root, "_restart_position_metrics", lambda action, **kwargs: calls.append((action, kwargs)), raising=False)
    top = open_popup(ui_root, action)
    try:
        widgets = list(_widgets(top))
        count, = [w for w in widgets if isinstance(w, ctk.CTkEntry) and w.cget("justify") == "center"]
        assert count.get() == "3"
        repair = next(w for w in widgets if isinstance(w, ctk.CTkButton) and w.cget("text") == "Đo lại MAE/MFE")
        count.delete(0, "end")
        count.insert(0, "0")
        repair.invoke()
        assert top.winfo_exists() and not calls
        assert any(isinstance(w, ctk.CTkLabel) and "Số phiên phải" in w.cget("text") for w in _widgets(top))
        count.delete(0, "end")
        count.insert(0, "5")
        repair.invoke()
        assert calls[0][1]["sessions"] == 5 and calls[0][1]["parent"] is top
        assert top.winfo_exists() and callable(calls[0][1]["on_progress"])
        calls[0][1]["on_progress"]("Đang tải lịch sử MAE/MFE 5 phiên…", "loading")
        assert repair.cget("state") == "disabled"
        calls[0][1]["on_progress"]("Lịch DNSE mới có 2/5 phiên · Tự thử lại sau 60 giây.", "waiting")
        assert repair.cget("state") == "normal"
        assert any(isinstance(w, ctk.CTkLabel) and "2/5 phiên" in w.cget("text") for w in _widgets(top))
        assert calls[0][0]["trade_id"] == action["trade_id"]
        assert app.trade_state.get(action["trade_id"]).to_dict() == before
    finally:
        if top.winfo_exists():
            top.destroy()


@pytest.mark.parametrize("default_modes", [["NORMAL", "IND_EXIT"], []])
def test_inherited_dropdown_tracks_rule_updates_without_creating_an_override(ui_root, monkeypatch, tmp_path, default_modes):
    import customtkinter as ctk
    import tkinter as tk
    from support.tests.positions.test_position_popup_responsiveness import prepare, open_popup
    from support.tests.ui.test_demo_order_display import _widgets
    app, _, action = prepare(ui_root, monkeypatch, tmp_path)
    app.settings.bot_em_modes = default_modes
    app.settings.rule_parameters.update(normal_policy="AUTO", dynamic_policy="ALERT", normal_dynamic_enabled=True)
    top = open_popup(ui_root, action)
    try:
        menus = [w for w in _widgets(top) if isinstance(w, ctk.CTkOptionMenu)]
        assert menus[0].get() == "AUTO · RULE"
        assert menus[1].get() == "ALERT · RULE"
        app.settings.rule_parameters["normal_policy"] = "ALERT"
        ready = tk.BooleanVar(master=ui_root, value=False)
        ui_root.after(600, lambda: ready.set(True))
        ui_root.wait_variable(ready)
        assert menus[0].get() == "ALERT · RULE"
        next(w for w in _widgets(top) if isinstance(w, ctk.CTkButton) and w.cget("text") == "LƯU").invoke()
        assert app.trade_state.get(action["trade_id"]).exit_rule_overrides == {}
        assert set(app.trade_state.get(action["trade_id"]).em_modes) == {"NORMAL", "IND_EXIT"}
    finally:
        if top.winfo_exists():
            top.destroy()


@pytest.mark.parametrize("accept", [True, False])
def test_action_history_fetch_yields_to_tk_and_confirmation_can_cancel(ui_root, monkeypatch, tmp_path, accept):
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    import threading
    from viking_v2.dashboard.actions import DashboardActionsMixin
    from support.tests.positions.test_position_popup_responsiveness import prepare, pump
    import viking_v2.trading.position_history as module
    import viking_v2.dashboard.actions as actions_module
    app, _, action = prepare(ui_root, monkeypatch, tmp_path)
    loaded, release = threading.Event(), threading.Event()
    main_thread = threading.get_ident()
    observed = []
    def read(client, cycle, sessions, **kwargs):
        observed.append((threading.get_ident(), sessions, kwargs["exchange"]))
        loaded.set()
        assert release.wait(5)
        return {"loaded_sessions": 3, "session_dates": ["2026-10-12", "2026-10-14"],
                "high": 110, "low": 90, "entry_minute_omitted": False, "basis": module.position_basis(cycle)}
    monkeypatch.setattr(module, "load_position_history", read)
    monkeypatch.setattr(ui_root, "real", SimpleNamespace(get_latest_trade=lambda *_: {"boardId": "G1", "matchPrice": 100},
                                                       get_latest_quote=lambda *_: {}), raising=False)
    posted = []
    monkeypatch.setattr(ui_root, "_post_ui", posted.append, raising=False)
    monkeypatch.setattr(ui_root, "_symbol_exchange", lambda symbol: "HOSE", raising=False)
    confirmations, applied = [], []
    def confirm(_title, message, **kwargs):
        assert threading.get_ident() == main_thread
        confirmations.append(message)
        return accept
    monkeypatch.setattr(actions_module.messagebox, "askyesno", confirm)
    monkeypatch.setattr("viking_v2.trading.position_repair.restart_price_observations",
                        lambda *_args, **kwargs: applied.append(kwargs["history"]) or {})
    worker = ThreadPoolExecutor(1)
    monkeypatch.setattr(ui_root, "_position_read_executor", worker, raising=False)
    monkeypatch.setattr(ui_root, "_io_executor", SimpleNamespace(submit=lambda *_: pytest.fail("Used broker worker")), raising=False)
    try:
        DashboardActionsMixin._restart_position_metrics(ui_root, action, sessions=3)
        pump(ui_root, loaded.is_set)
        assert len(observed) == 1 and observed[0][0] != main_thread and observed[0][1:] == (3, "HOSE")
        assert not posted and not confirmations and not applied
        release.set()
        pump(ui_root, lambda: bool(posted))
        posted.pop()()
        assert "Đỉnh 110,000" in confirmations[0] and "Đáy 90,000" in confirmations[0]
        assert bool(applied) is accept
    finally:
        release.set()
        worker.shutdown(wait=True, cancel_futures=True)


# position history feedback
class DeferredReader:
    def __init__(self):
        self.jobs = []

    def submit(self, work):
        future = Future()
        self.jobs.append((work, future))
        return future

    def finish(self):
        work, future = self.jobs.pop(0)
        try:
            value = work()
        except Exception as exc:
            future.set_exception(exc)
        else:
            future.set_result(value)


@pytest.fixture
def history_popup(ui_root, monkeypatch, tmp_path):
    import viking_v2.trading.position_history as module
    trades, rules, queue, cycle = historical_account(tmp_path)
    client, reader = HistoryClient(), DeferredReader()
    client.get_latest_trade = lambda *_: {"boardId": "G1", "matchPrice": 23.1}
    client.get_latest_quote = lambda *_: {}
    scheduled, confirmations = [], []
    clock = {"now": NOW, "accept": True}
    original = module.load_position_history
    monkeypatch.setattr(module, "load_position_history",
                        lambda *args, **kw: original(*args, now=clock["now"], **kw))
    def confirm(*_args, **kwargs):
        confirmations.append(kwargs)
        return clock["accept"]
    monkeypatch.setattr("viking_v2.dashboard.actions.messagebox.askyesno", confirm)
    for key, value in {"trade_state": trades, "rule_state": rules, "queue": queue,
                       "settings": AppSettings(), "real": client, "running": True,
                       "_shared_tick": lambda *_: {"price": 23.1}, "_row_time": str,
                       "_log": lambda *_: None, "_refresh_local": lambda: None,
                       "_post_ui": lambda callback: callback(), "_symbol_exchange": lambda *_: "HOSE",
                       "_position_read_executor": None, "_position_history_requests": {},
                       "_restart_position_metrics": MethodType(DashboardActionsMixin._restart_position_metrics, ui_root)}.items():
        monkeypatch.setattr(ui_root, key, value, raising=False)
    action = {"symbol": "HDB", "mode": "REAL", "trade_id": cycle.id,
              "position": {"openQuantity": 400, "tradeQuantity": 400, "costPrice": 22.65, "marketPrice": 23.1}}
    top = open_popup(ui_root, action)
    monkeypatch.setattr(ui_root, "_position_read_executor", reader, raising=False)
    monkeypatch.setattr(ui_root, "_io_executor", reader, raising=False)
    native_after = ui_root.after
    def after(delay, callback=None, *args):
        if delay == 60_000:
            scheduled.append((delay, callback))
            return "history-retry"
        return native_after(delay, callback, *args)
    monkeypatch.setattr(ui_root, "after", after)
    widgets = list(_widgets(top))
    repair = next(w for w in widgets if isinstance(w, ctk.CTkButton) and w.cget("text") == "Đo lại MAE/MFE")
    def text():
        return "\n".join(w.cget("text") for w in _widgets(top) if isinstance(w, ctk.CTkLabel))
    yield ui_root, top, repair, text, reader, client, trades, rules, queue, cycle, scheduled, confirmations, clock
    if top.winfo_exists():
        top.destroy()


@pytest.mark.parametrize("accept", [True, False])
def test_short_calendar_is_visible_then_retry_reports_result_and_keeps_popup(history_popup, accept):
    app, top, repair, text, reader, client, trades, rules, queue, cycle, scheduled, confirmations, clock = history_popup
    before, metrics = cycle.to_dict(), rules.position_metrics("HDB", cycle.id)
    client.calendar = ["2026-10-13", "2026-10-14"]
    client.index_days = (13, 14)
    top.transient("")
    top.deiconify()
    repair.invoke()
    assert top.winfo_exists() and repair.cget("state") == "disabled" and "Đang tải" in text()
    reader.finish()
    assert "2/3 phiên" in text() and "60 giây" in text()
    top.update()
    feedback = next(w for w in _widgets(top) if isinstance(w, ctk.CTkLabel) and "2/3 phiên" in w.cget("text"))
    assert feedback.winfo_ismapped()
    for widget in _widgets(top):
        if isinstance(widget, ctk.CTkButton):
            assert widget.winfo_rooty() + widget.winfo_height() <= top.winfo_rooty() + top.winfo_height() + 2
    assert top.winfo_exists() and repair.cget("state") == "normal"
    assert not confirmations and trades.get(cycle.id).to_dict() == before
    assert rules.position_metrics("HDB", cycle.id) == metrics
    client.calendar = ["2026-10-09", "2026-10-12", "2026-10-13", "2026-10-14"]
    clock["accept"] = accept
    delay, retry = scheduled.pop()
    assert delay == 60_000
    retry()
    assert "Đang tải" in text()
    reader.finish()
    assert confirmations == [{"parent": top}] and top.winfo_exists()
    assert repair.cget("state") == "normal" and not scheduled
    assert not app._position_history_requests and not queue.list_all()
    if accept:
        assert "Đã đo MAE/MFE 3 phiên" in text() and "Tự bán tạm dừng" in text()
        assert trades.get(cycle.id).to_dict() == {**before, "auto_sell_enabled": False}
        assert next(w for w in _widgets(top) if isinstance(w, ctk.CTkButton) and w.cget("text").startswith("BOT · ")).cget("text") == "BOT · OFF"
    else:
        assert "Đã hủy đo lại" in text()
        assert trades.get(cycle.id).to_dict() == before and rules.position_metrics("HDB", cycle.id) == metrics


def test_closing_an_unconfirmed_read_discards_late_result_without_a_prompt(history_popup):
    app, top, repair, _, reader, _, trades, rules, _, cycle, _, confirmations, _ = history_popup
    before, metrics = cycle.to_dict(), rules.position_metrics("HDB", cycle.id)
    repair.invoke()
    top.destroy()
    reader.finish()
    assert not app._position_history_requests and not confirmations
    assert trades.get(cycle.id).to_dict() == before and rules.position_metrics("HDB", cycle.id) == metrics


def test_closing_after_partial_confirmation_keeps_background_completion_without_another_prompt(history_popup):
    app, top, repair, text, reader, client, trades, rules, _, cycle, scheduled, confirmations, clock = history_popup
    clock["now"] = NOW.replace(hour=9, minute=10)
    client.minutes[14] = payload([])
    before = cycle.to_dict()
    repair.invoke()
    reader.finish()
    assert "Chờ nến 2026-10-14" in text() and "60 giây" in text()
    top.destroy()
    request = app._position_history_requests[cycle.id]
    assert request["parent"] is None and request["on_progress"] is None
    clock["now"] = NOW.replace(hour=9, minute=31)
    client.minutes[14] = payload([(stamp(14, "09:30:00"), 23, 24, 21, 23, 100)])
    scheduled.pop()[1]()
    reader.finish()
    assert len(confirmations) == 1 and not scheduled and not app._position_history_requests
    assert not rules.position_metrics("HDB", cycle.id)["price_history_evidence"]["pending_sessions"]
    assert trades.get(cycle.id).to_dict() == {**before, "auto_sell_enabled": False}


def test_explicit_history_read_refreshes_calendar_instead_of_reusing_short_cache(tmp_path):
    _, _, _, cycle = historical_account(tmp_path)
    client = HistoryClient()
    reads = []
    fresh = list(client.calendar)
    def calendar(*, force=False):
        reads.append(force)
        return fresh if force else fresh[-2:]
    client.get_working_dates = calendar
    history = load_position_history(client, cycle, now=NOW)
    assert reads == [True] and history["loaded_sessions"] == 3
