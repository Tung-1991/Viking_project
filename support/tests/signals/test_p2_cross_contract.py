"""The user's P2 contract, checked against real rule/service code offline."""
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace

import customtkinter as ctk
import pytest

from viking_v2.config import AppSettings
from viking_v2.dashboard.ema_history import load_history, entry_evidence, view_counts
from viking_v2.dashboard.panels import DashboardPanelsMixin
from viking_v2.rules.business import StaticRule, StaticRuleParameters, indicator_snapshot
from viking_v2.rules.state import RuleStateStore
from viking_v2.services.session_cross import SessionCrossService, SessionPriceCache
from viking_v2.trading.market import VN_TZ
from support.tests.signals.test_session_ema_cross import rule_context, portfolio

NOW = datetime(2026, 10, 19, 14, 10, tzinfo=VN_TZ)


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
@pytest.mark.parametrize("exchange", ["HOSE", "HNX"])
def test_after_close_admission_does_not_require_nonexistent_minutes_during_pair_rebuild(
        ui_root, tmp_path, monkeypatch, book, exchange):
    admission = datetime(2026, 10, 20, 15, 6, tzinfo=VN_TZ)
    first_live = admission.replace(day=21, hour=9, minute=15)
    now = datetime(2026, 11, 4, 17, 32, tzinfo=VN_TZ)
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: now)
    class Prices:
        def __init__(self):
            self.calls = []
        def get_ohlc(self, symbol, resolution, left, right):
            self.calls.append((left, right))
            stamps = list(range(left, right + 1, 60))
            return {"s": "ok", "t": stamps, "v": [100] * len(stamps),
                    **{key: [95] * len(stamps) for key in ("o", "h", "l", "c")}}
    def bars(at):
        result = []
        for offset in range(140, -1, -1):
            day = at.replace(hour=0, minute=0) - timedelta(days=offset)
            if day.weekday() < 5:
                result.append(dict(time=day.timestamp(), close=100 if offset else 95, closed=bool(offset)))
        return result
    client = Prices()
    state = RuleStateStore(tmp_path / "rules.json")
    state.sync_ema_watchlist(["VPB"], book, now=admission)
    service = SessionCrossService(SessionPriceCache(tmp_path / "prices.json", client), state)
    old = parameters("VA")
    initial = bars(first_live)
    source = service.observe("VPB", book, initial, indicator_snapshot(initial), old, first_live, exchange)
    params = StaticRuleParameters.from_dict({**old.to_dict(), "buy_ema_fast": 2})
    rows = bars(now)
    marks = indicator_snapshot(rows, 2, 6, 14)
    assert marks["buy_ema_fast"] < marks["buy_ema_slow"]
    rebuilt = service.observe("VPB", book, rows, marks, params, now, exchange)
    assert rebuilt["state"] == "WAIT_UP" and rebuilt["ready"] and not rebuilt["valid"]
    assert not rebuilt["profile_rebuild_pending"] and rebuilt["started_at"] == admission.isoformat()
    assert client.calls and min(datetime.fromtimestamp(left, VN_TZ).date() for left, _ in client.calls) == first_live.date()
    scan = load_history(client, tmp_path / "preview.json", "VPB", rows, params, "REALTIME", now, exchange, [], source=source)
    assert scan["ready"] and scan["up"] == scan["down"] == 0
    assert scan["profile_replay"]["state"] == "WAIT_UP"
    top = ctk.CTkToplevel(ui_root)
    view = DashboardPanelsMixin()
    view.settings = AppSettings()
    view.settings.rule_parameters.update(params.to_dict())
    view._build_order_preview_tab(top)
    view._alternate_ema_history = lambda _: scan
    try:
        view._render_ema_cross_preview({"ema_cross": source, "indicators": marks})
        assert "CHỜ LÊN" in view.preview_ema_entry_gate.cget("text")
        assert view.preview_rule_cross_counts.cget("text") == "0 CP · 0 LẦN CẮT"
        assert view.preview_ema_entry_gate._viking_status_icon[0] == "×"
    finally:
        top.destroy()


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
@pytest.mark.parametrize("closed", [False, True])
@pytest.mark.parametrize("sell_after_cross", [False, True])
def test_pair_change_replays_admitted_va_after_actual_sell_without_new_admission(
        ui_root, tmp_path, monkeypatch, book, closed, sell_after_cross):
    from support.tests.signals.test_session_ema_cross import MinuteBroker, daily_bars, NOW as at, CROSS
    now = at.replace(hour=16, minute=26) if closed else at
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: now)
    admission = at - timedelta(days=3)
    broker = MinuteBroker()
    state = RuleStateStore(tmp_path / "rules.json")
    state.sync_ema_watchlist(["TEST"], book, now=admission)
    service = SessionCrossService(SessionPriceCache(tmp_path / "prices.json", broker), state)
    old = StaticRuleParameters(buy_ema_fast=3, buy_ema_slow=6, buy_signal_use_rsi=False,
                               buy_ema_cross_mode="VA", buy_ema_va_lookback_enabled=False, whipsaw_enabled=False)
    initial = daily_bars(admission, 95)
    if closed:
        initial = [row for row in initial if row["closed"]]
        first = service.observe_closed("TEST", book, initial, old, admission, "HOSE")
    else:
        first = service.observe("TEST", book, initial, indicator_snapshot(initial, 3, 6, 14), old, admission, "HOSE")
    identity, started = first["watch_id"], first["started_at"]
    sell_at = (now.replace(hour=15, minute=0) if closed else CROSS + timedelta(minutes=1)) if sell_after_cross else admission + timedelta(minutes=1)
    assert state.record_session_cross_fill("TEST", book, order_id="SELL-LAST", side="SELL", now=sell_at.timestamp())
    params = StaticRuleParameters.from_dict({**old.to_dict(), "buy_ema_fast": 2})
    rows = daily_bars(now, 104)
    if closed:
        rows[-1]["closed"] = True
        current = service.observe_closed("TEST", book, rows, params, now, "HOSE")
    else:
        current = service.observe("TEST", book, rows, indicator_snapshot(rows, 2, 6, 14), params, now, "HOSE")
    assert current["watch_id"] == identity and current["started_at"] == started
    assert current["profile"] == "2/6" and not current["profile_rebuild_pending"]
    assert current["last_fill"]["side"] == "SELL" and current["last_fill"]["at"] == sell_at.isoformat()
    assert current["used"] is sell_after_cross
    assert (current["state"] == "SESSION_ACTIVE") is not sell_after_cross
    marks = indicator_snapshot(rows, 2, 6, 14)
    context = rule_context(rows, marks, current)
    context["signal_mode"] = "CLOSED" if closed else "REALTIME"
    assert (StaticRule(params).evaluate(context, portfolio()).action == "BUY") is not sell_after_cross
    source = state.session_cross("TEST", book)
    calls = len(broker.calls)
    service_again = SessionCrossService(SessionPriceCache(tmp_path / "prices.json", broker), RuleStateStore(tmp_path / "rules.json"))
    if closed:
        repeated = service_again.observe_closed("TEST", book, rows, params, now, "HOSE")
    else:
        repeated = service_again.observe("TEST", book, rows, marks, params, now, "HOSE")
    assert repeated.get("cross_id") == current.get("cross_id") and repeated["started_at"] == started
    assert len(broker.calls) == calls  # Reloading unchanged preset/parameters does not rebuild again.
    top = ctk.CTkToplevel(ui_root)
    view = DashboardPanelsMixin()
    view.settings = AppSettings()
    view.settings.rule_parameters.update(params.to_dict())
    view._build_order_preview_tab(top)
    view._alternate_ema_history = lambda _: {}
    try:
        view._render_ema_cross_preview({"ema_cross": source, "indicators": marks})
        assert (view.preview_ema_entry_gate._viking_status_icon[0] == "✓") is not sell_after_cross
    finally:
        top.destroy()


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
@pytest.mark.parametrize("failure", ["api", "empty", "missing_session"])
def test_pair_rebuild_waits_for_complete_prices_and_retries_without_moving_anchor(tmp_path, book, failure):
    from support.tests.signals.test_session_ema_cross import MinuteBroker, daily_bars, NOW as now
    class Prices(MinuteBroker):
        fault = ""
        def get_ohlc(self, symbol, resolution, left, right):
            result = super().get_ohlc(symbol, resolution, left, right)
            if self.fault == "api":
                return None
            if self.fault == "empty" or (self.fault == "missing_session" and datetime.fromtimestamp(left, VN_TZ).day == 8):
                return {"s": "no_data", **{name: [] for name in ("t", "o", "h", "l", "c", "v")}}
            return result
    prices = Prices()
    state = RuleStateStore(tmp_path / "rules.json")
    service = SessionCrossService(SessionPriceCache(tmp_path / "prices.json", prices), state)
    admission = now - timedelta(days=3)
    old = parameters("VA")
    first_rows = daily_bars(admission, 95)
    first = service.observe("TEST", book, first_rows, indicator_snapshot(first_rows, 3, 6, 14), old, admission, "HOSE")
    new = StaticRuleParameters.from_dict({**old.to_dict(), "buy_ema_fast": 2})
    rows = daily_bars(now, 104)
    prices.fault = failure
    pending = service.observe("TEST", book, rows, indicator_snapshot(rows, 2, 6, 14), new, now, "HOSE")
    assert pending["state"] == "UNKNOWN" and not pending["valid"] and pending["profile_rebuild_pending"]
    assert pending["watch_id"] == first["watch_id"] and pending["started_at"] == first["started_at"]
    calls = len(prices.calls)
    again = service.observe("TEST", book, rows, indicator_snapshot(rows, 2, 6, 14), new, now + timedelta(seconds=1), "HOSE")
    assert again["profile_rebuild_pending"] and len(prices.calls) == calls
    prices.fault = ""
    ready = service.observe("TEST", book, rows, indicator_snapshot(rows, 2, 6, 14), new, now + timedelta(seconds=61), "HOSE")
    assert ready["state"] == "SESSION_ACTIVE" and not ready["profile_rebuild_pending"]
    assert ready["watch_id"] == first["watch_id"] and ready["started_at"] == first["started_at"]


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
def test_read_only_preview_rebuilds_new_pair_before_daemon_restarts(ui_root, tmp_path, book):
    client = MarketPrices()
    state = RuleStateStore(tmp_path / "rules.json")
    old = parameters("VA")
    admission = NOW.replace(day=15, hour=9, minute=15)
    state.sync_ema_watchlist(["HDB"], book, now=admission)
    service = SessionCrossService(SessionPriceCache(tmp_path / "service_prices.json", client), state)
    prior = [row for row in client.bars if row["time"] < admission.replace(hour=0, minute=0).timestamp()]
    prior.append(dict(time=admission.replace(hour=0, minute=0).timestamp(), close=95, closed=False))
    source = service.observe("HDB", book, prior, indicator_snapshot(prior), old, admission, "HOSE")
    saved = deepcopy(state.store.read())
    params = StaticRuleParameters.from_dict({**old.to_dict(), "buy_ema_fast": 2})
    history = load_history(client, tmp_path / "preview_prices.json", "HDB", client.bars, params,
                           "REALTIME", NOW, "HOSE", [], source=source)
    assert history["ready"] and history["profile_replay"]["state"] == "SESSION_ACTIVE"
    gate = entry_evidence(source, history, params, now=NOW, exchange="HOSE", holidays=[], indicators=history["indicators"])
    assert gate["profile"] == "2/6" and gate["watch_id"] == source["watch_id"]
    assert gate["started_at"] == admission.isoformat() and gate["state"] == "SESSION_ACTIVE"
    assert state.store.read() == saved  # Preview must not repair financial/rule state.


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
def test_legacy_lost_watch_can_recover_only_a_confirmed_fill_anchor(tmp_path, book):
    from support.tests.signals.test_session_ema_cross import MinuteBroker, daily_bars, NOW as now
    state = RuleStateStore(tmp_path / "rules.json")
    service = SessionCrossService(SessionPriceCache(tmp_path / "prices.json", MinuteBroker()), state)
    old = parameters("VA")
    admission = now - timedelta(days=3)
    rows = daily_bars(admission, 95)
    service.observe("TEST", book, rows, indicator_snapshot(rows), old, admission, "HOSE")
    sell = admission + timedelta(minutes=1)
    state.record_session_cross_fill("TEST", book, order_id="SELL-LAST", side="SELL", now=sell.timestamp())
    # Exact structure produced by the old profile-reset branch, not the new helper.
    lost = dict(tracking_version=2, profile="2/6", watch_id="NEW-WATCH-FROM-OLD-BUG", started_at=now.isoformat(),
                started_at_epoch=now.timestamp(), initialized=True, current_ready=True, current_fast=104, current_slow=100,
                observed_at_epoch=now.timestamp(), up_count=0, down_count=0, state="WAIT_DOWN", valid=False)
    state.save_session_cross("TEST", book, lost)
    healed = state.session_cross("TEST", book)
    assert healed["profile_rebuild_pending"] and healed["started_at"] == sell.isoformat()
    params = StaticRuleParameters.from_dict({**old.to_dict(), "buy_ema_fast": 2})
    rows = daily_bars(now, 104)
    current = service.observe("TEST", book, rows, indicator_snapshot(rows, 2, 6, 14), params, now, "HOSE")
    assert current["state"] == "SESSION_ACTIVE" and current["recovered_anchor"] == "CONFIRMED_FILL"
    assert current["started_at"] == sell.isoformat()
    raw = state.store.read()
    raw["session_cross_used"].clear()
    raw["session_crosses"][f"{book}|TEST"] = lost
    state.store.write(raw)
    assert not state.session_cross("TEST", book).get("profile_rebuild_pending")  # No invented old admission.


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
@pytest.mark.parametrize("legacy_marker", [False, True])
def test_pair_toggle_cannot_retry_a_failed_buy_after_its_queue_row_was_pruned(tmp_path, book, legacy_marker):
    from support.tests.signals.test_session_ema_cross import observed, parameters as options, NOW as now
    service, state, client, rows, marks, original = observed(tmp_path, stream=book)
    assert state.claim_session_buy_attempt("TEST", book, original["cross_id"], "ZERO-FILL-OLD")
    if legacy_marker:
        raw = state.store.read()
        raw["session_buy_attempts"][f"{book}|TEST"] = {original["cross_id"]: "ZERO-FILL-OLD"}
        state.store.write(raw)
    for fast, seconds in [(2, 1), (3, 2)]:
        params = options(buy_ema_fast=fast)
        result = service.observe("TEST", book, rows, indicator_snapshot(rows, fast, 6, 14), params,
                                 now + timedelta(seconds=seconds), "HOSE")
        assert result["state"] == "SESSION_ACTIVE" and result["watch_id"] == original["watch_id"]
    assert result["cross_replayed"] and result["cross_id"] != original["cross_id"]
    assert not state.claim_session_buy_attempt("TEST", book, result["cross_id"], "MUST-NOT-RETRY")
    low = [dict(row) for row in rows]
    low[-1]["close"] = 95
    service.observe("TEST", book, low, indicator_snapshot(low, 3, 6, 14), options(), now + timedelta(seconds=3), "HOSE")
    fresh = service.observe("TEST", book, rows, marks, options(), now + timedelta(seconds=4), "HOSE")
    assert fresh["valid"] and fresh["cross_id"] != result["cross_id"] and not fresh.get("cross_replayed")
    assert state.claim_session_buy_attempt("TEST", book, fresh["cross_id"], "NEW-REAL-CROSS")


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
def test_fill_committed_during_profile_replay_cannot_be_erased_by_stale_replay(tmp_path, book):
    from support.tests.signals.test_session_ema_cross import observed, parameters as options, NOW as now
    service, state, client, rows, _, _ = observed(tmp_path, stream=book)
    params = options(buy_ema_fast=2)
    marks = indicator_snapshot(rows, 2, 6, 14)
    stale = service.observe("TEST", book, rows, marks, params, now + timedelta(seconds=1), "HOSE")
    assert stale["valid"] and stale["profile_rebuilt_at"]
    assert state.record_session_cross_fill("TEST", book, order_id="BUY-FILL", now=(now + timedelta(seconds=2)).timestamp())
    pending = state.save_session_cross("TEST", book, deepcopy(stale))
    assert pending["profile_rebuild_pending"] and not pending["valid"]
    final = service.observe("TEST", book, rows, marks, params, now + timedelta(seconds=3), "HOSE")
    assert final["state"] != "SESSION_ACTIVE" and final["used"] and final["used_order_id"] == "BUY-FILL"
    assert not state.session_cross_available("TEST", book, final.get("cross_id", ""))


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
@pytest.mark.parametrize("sell_after_cross", [False, True])
def test_month_old_va_uses_actual_e_exit_and_keeps_cross_older_than_three_sessions(tmp_path, monkeypatch, book, sell_after_cross):
    from support.tests.signals.test_ema_fill_consumption import submission
    from viking_v2.models import OrderIntent
    from viking_v2.storage import JSONLineJournal
    from viking_v2.trading.execution import ExecutionService
    from viking_v2.trading.orders import OrderQueue
    from viking_v2.trading.state import TradeStateStore

    admission = NOW.replace(month=9, day=18, hour=14, minute=0)
    sell_at = NOW.replace(hour=14, minute=0) if sell_after_cross else NOW.replace(day=1, hour=14, minute=0)
    cross_at = NOW.replace(day=8, hour=13, minute=56)
    class Prices:
        def __init__(self):
            self.calls = []
        def get_ohlc(self, symbol, resolution, left, right):
            assert left >= sell_at.timestamp() - 60, "Prices before the E reset are not needed for VA entry"
            self.calls.append((left, right))
            stamps = list(range(left, right + 1, 60))
            prices = [104 if stamp + 60 >= cross_at.timestamp() else 95 for stamp in stamps]
            return {"s": "ok", "t": stamps, "v": [100] * len(stamps),
                    **{name: prices for name in ("o", "h", "l", "c")}}
    def bars(at, price):
        result = []
        for offset in range(140, -1, -1):
            day = at.replace(hour=0, minute=0) - timedelta(days=offset)
            if day.weekday() < 5:
                close = (104 if day.date() >= cross_at.date() else 100) if offset else price
                result.append(dict(time=day.timestamp(), close=close, closed=bool(offset)))
        return result
    client = Prices()
    state = RuleStateStore(tmp_path / "rules.json")
    service = SessionCrossService(SessionPriceCache(tmp_path / "prices.json", client), state)
    params = parameters("VA")
    initial = bars(admission, 95)
    source = service.observe("TEST", book, initial, indicator_snapshot(initial), params, admission, "HOSE")
    queue = OrderQueue(tmp_path / "orders.json")
    trades = TradeStateStore(tmp_path / "trades.json")
    cycle = trades.create("TEST", book, source="BOT")
    cycle.record_buy_fill(100, 100)
    trades.save(cycle)
    exit_order = queue.add(OrderIntent.create("TEST", "SELL", 100, "LO", limit_price=104,
        execution_mode=book, source="EM", reason="INDICATOR_EXIT", trade_id=cycle.id))
    execution = ExecutionService(None, None, queue, JSONLineJournal(tmp_path / "journal.jsonl"),
                                 trade_state=trades, rule_state=state)
    monkeypatch.setattr("time.time", lambda: sell_at.timestamp())
    submission(execution, exit_order, "FILLED", filled=100)
    assert trades.get(cycle.id).open_quantity == 0
    assert state.session_cross("TEST", book)["last_fill"] == {
        "at": sell_at.isoformat(), "order_id": exit_order.id, "side": "SELL"}
    params.buy_ema_fast = 2
    rows = bars(NOW, 104)
    result = service.observe("TEST", book, rows, indicator_snapshot(rows, 2, 6, 14), params, NOW, "HOSE")
    assert result["started_at"] == source["started_at"] == admission.isoformat()
    assert result["counted_from"] == sell_at.isoformat()
    assert not params.buy_ema_va_lookback_enabled and result["expires_at"] == 0
    assert (result["state"] == "SESSION_ACTIVE") is not sell_after_cross
    if not sell_after_cross:
        assert result["cross_at"] == cross_at.isoformat() and (NOW - cross_at).days > 3
    assert client.calls and min(left for left, _ in client.calls) >= sell_at.timestamp() - 60


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
def test_rebuilt_minute_overlapping_e_fill_cannot_be_used_as_a_new_cross(tmp_path, book):
    from support.tests.signals.test_session_ema_cross import observed, parameters as options, NOW as now, CROSS
    service, state, _, rows, _, _ = observed(tmp_path, stream=book)
    assert state.record_session_cross_fill("TEST", book, order_id="E-SELL", side="SELL",
        now=(CROSS - timedelta(seconds=30)).timestamp())
    params = options(buy_ema_fast=2)
    result = service.observe("TEST", book, rows, indicator_snapshot(rows, 2, 6, 14), params, now, "HOSE")
    assert result.get("used") and result["state"] != "SESSION_ACTIVE"


class MarketPrices:
    def __init__(self, *, price=105, cross=True):
        self.calls = []
        self.bars = []
        for offset in range(65, -1, -1):
            at = NOW.replace(hour=0, minute=0) - timedelta(days=offset)
            if at.weekday() < 5:
                close = price if at.date() == NOW.date() else 105 if at.day == 16 and at.month == 10 else 100
                self.bars.append(dict(time=at.timestamp(), open=close, high=close, low=close,
                                      close=close, volume=100, closed=at.date() < NOW.date()))
        points = [(15, 9, 15, 95 if cross else 105),
                  (16, 9, 15, 105), (16, 10, 0, 95 if cross else 105), (16, 13, 56, 105),
                  (19, 9, 15, price), (19, 14, 9, price)]
        self.points = [(NOW.replace(day=d, hour=h, minute=m, second=0).timestamp(), value)
                       for d, h, m, value in points]

    def get_ohlc(self, symbol, resolution, left, right):
        self.calls.append((symbol, resolution, left, right))
        if resolution == "1D":
            rows = [r for r in self.bars if left <= r["time"] <= right]
            return {"s": "ok", "t": [r["time"] for r in rows],
                    **{key: [r[name] for r in rows] for key, name in
                       (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"), ("v", "volume"))}}
        values = [(t, p) for t, p in self.points if left <= t <= right]
        return {"s": "ok", "t": [t for t, _ in values], "v": [100] * len(values),
                **{key: [p for _, p in values] for key in ("o", "h", "l", "c")}}


def parameters(mode):
    return StaticRuleParameters(buy_ema_cross_mode=mode, buy_ema_cross_sessions=3,
                                buy_signal_use_rsi=False, whipsaw_enabled=False)


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
@pytest.mark.parametrize("mode", ["VA", "SESSIONS"])
@pytest.mark.parametrize("price,cross", [(105, True), (95, True), (105, False)])
@pytest.mark.parametrize("override", [False, True])
def test_cold_machine_matches_daemon_rule_and_panel(ui_root, tmp_path, monkeypatch, book, mode, price, cross, override):
    from viking_v2.models import RuntimeConfig
    from viking_v2.services.runtime import RuntimeBridge
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: NOW)
    client = MarketPrices(price=price, cross=cross)
    params = parameters(mode)
    # No saved bars, watch, cross counter, order, or position on the new machine.
    scan = load_history(client, tmp_path / "preview.json", "HDB", [], params,
                        "REALTIME", NOW, "HOSE", [])
    assert scan["ready"] and scan["complete_window"]
    assert (scan["start"], scan["end"]) == ("2026-10-15", "2026-10-19")
    minute_days = {datetime.fromtimestamp(call[2], VN_TZ).date().isoformat()
                   for call in client.calls if call[1] == "1"}
    assert minute_days == {"2026-10-15", "2026-10-16", "2026-10-19"}
    assert any(call[1] == "1D" for call in client.calls)
    expected = mode == "SESSIONS" and price == 105 and cross
    preview = entry_evidence({}, scan, params, now=NOW, exchange="HOSE", holidays=[],
                             indicators=scan["indicators"])
    assert (preview["state"] == "SESSION_ACTIVE") is expected
    # DNSE's calendar starts today; past sessions must come from actual daily bars.
    state = RuleStateStore(tmp_path / "rules.json")
    state.sync_ema_watchlist(["HDB"], book, now=NOW)
    service = SessionCrossService(SessionPriceCache(tmp_path / "rule_prices.json", client), state)
    current = service.observe("HDB", book, client.bars, scan["indicators"], params, NOW, "HOSE",
                              working_dates=["2026-10-19", "2026-10-20", "2026-10-21"])
    assert (current["state"] == "SESSION_ACTIVE") is expected
    context = {**rule_context(client.bars, scan["indicators"], current), "ema_cross_override": override}
    before = deepcopy(state.session_cross("HDB", book))
    decision = StaticRule(params).evaluate(context, portfolio())
    buy_allowed = expected or override and price == 105
    assert (decision.action == "BUY") is buy_allowed
    assert state.session_cross("HDB", book) == before
    top = ctk.CTkToplevel(ui_root)
    top.withdraw()
    view = DashboardPanelsMixin()
    view.settings = AppSettings(rule_parameters=params.to_dict())
    view.bridge = RuntimeBridge(root=tmp_path / "runtime", organize=False)
    view.bridge.write_config(RuntimeConfig(["HDB"], book == "PAPER",
                                          ema_cross_overrides={f"{book}|HDB": True} if override else {}))
    view.symbol, view.mode = SimpleNamespace(get=lambda: "HDB"), SimpleNamespace(get=lambda: book)
    view._build_order_preview_tab(top)
    view._alternate_ema_history = lambda _: scan
    try:
        view._preview_bars_symbol, view._preview_bars = "HDB", scan["bars"]
        details = view._preview_indicator_details({"symbol_phases": {"HDB": "CLOSED"}}, "HDB")
        assert details["indicators"]["buy_ema_fast"] is not None
        assert details["indicators"]["rsi"] is not None
        view._render_ema_cross_preview(details)
        assert view.preview_ema_entry_gate._viking_status_icon == (
            ("✓", "#22C55E") if buy_allowed else ("×", "#EF4444"))
        counts = view_counts({"ema_history_preview": scan}, now=NOW, prior_sessions=3, holidays=[])
        assert counts["up"] == scan["up"] and counts["down"] == scan["down"]
        assert view.preview_rule_cross_counts.cget("text") == f"0 CP · {scan['up'] + scan['down']} LẦN CẮT"
        active = deepcopy(view._preview_ema_gate_evidence)
        view.preview_ema_swap.invoke()  # Refresh must not change the selected mode.
        assert view._preview_ema_gate_evidence == active
        assert view.settings.rule_parameters["buy_ema_cross_mode"] == mode
    finally:
        top.destroy()


@pytest.mark.parametrize("mode", ["VA", "SESSIONS"])
@pytest.mark.parametrize("book", ["REAL", "PAPER"])
def test_actual_fresh_cross_then_fill_and_restart_cannot_reuse_it(tmp_path, mode, book):
    client = MarketPrices(price=95, cross=False)
    params = parameters(mode)
    state = RuleStateStore(tmp_path / "rules.json")
    state.sync_ema_watchlist(["HDB"], book, now=NOW)
    service = SessionCrossService(SessionPriceCache(tmp_path / "prices.json", client), state)
    below = service.observe("HDB", book, client.bars, indicator_snapshot(client.bars), params, NOW, "HOSE")
    assert not below["valid"]
    rows = [dict(r) for r in client.bars]
    rows[-1]["close"] = 105
    marks = indicator_snapshot(rows)
    above = service.observe("HDB", book, rows, marks, params, NOW + timedelta(seconds=1), "HOSE")
    assert above["valid"] and above["cross_at"] == (NOW + timedelta(seconds=1)).isoformat()
    assert StaticRule(params).evaluate(rule_context(rows, marks, above), portfolio()).action == "BUY"
    assert state.claim_session_cross("HDB", book, above["cross_id"], now=NOW.timestamp()+1)
    consumed = state.session_cross("HDB", book)
    scan = load_history(client, tmp_path / "display.json", "HDB", client.bars, params, "REALTIME", NOW, "HOSE", [])
    result = entry_evidence(consumed, scan, params, now=NOW+timedelta(seconds=2),
                            exchange="HOSE", holidays=[], indicators=marks)
    assert result["used"] and result["state"] == "SESSION_USED"
    restarted = SessionCrossService(SessionPriceCache(tmp_path / "prices.json", client), RuleStateStore(tmp_path / "rules.json"))
    result = restarted.observe("HDB", book, rows, marks, params, NOW+timedelta(seconds=2), "HOSE")
    assert result["used"] and result["cross_id"] == above["cross_id"]


@pytest.mark.parametrize("mode", ["VA", "SESSIONS"])
def test_consumed_tick_cross_is_not_rearmed_by_a_minute_close_history(mode):
    from viking_v2.rules.ema_memory import adopt_history_cross
    params = parameters(mode)
    old = dict(tracking_version=2, initialized=True, current_ready=True,
               current_fast=105, current_slow=100, cross_source="LIVE", cross_id="LIVE-EXACT",
               cross_at="2026-10-16T13:56:08+07:00", used=True, used_phase="FILLED",
               used_at="2026-10-16T14:03:00+07:00")
    rounded = dict(cross_id="MINUTE-ID", cross_at="2026-10-16T13:57:00+07:00", used=False)
    before = deepcopy(old)
    assert adopt_history_cross(old, rounded) == old
    result = entry_evidence(old, {"ready": True, "cross": rounded}, params,
                            now=NOW, exchange="HOSE", holidays=[])
    assert result["used"] and result["state"] == "SESSION_USED" and result["cross_id"] == "LIVE-EXACT"
    assert old == before


@pytest.mark.parametrize("mode", ["VA", "SESSIONS"])
def test_current_below_or_equal_blocks_even_with_a_recorded_up_cross(mode):
    params = parameters(mode)
    row = dict(tracking_version=2, initialized=True, current_ready=True,
               cross_source="LIVE", cross_id="VERIFIED", cross_at="2026-10-16T13:56:00+07:00",
               used=False, lookback_ready=True)
    for fast in (99, 100):
        result = entry_evidence(row, {}, params, now=NOW, exchange="HOSE", holidays=[],
                                indicators={"buy_ema_fast": fast, "buy_ema_slow": 100})
        assert result["state"] == "WAIT_UP" and not result["valid"]


def test_missing_whole_session_retries_api_instead_of_caching_verified_zero(tmp_path):
    client = MarketPrices()
    points = list(client.points)
    client.points = [(t, p) for t, p in points if datetime.fromtimestamp(t, VN_TZ).day != 16]
    cache = tmp_path / "partial.json"
    result = load_history(client, cache, "HDB", client.bars, parameters("SESSIONS"), "REALTIME", NOW, "HOSE", [])
    assert not result["ready"] and result["issue"] == "MINUTE_HISTORY"
    calls = len(client.calls)
    client.points = points
    result = load_history(client, cache, "HDB", client.bars, parameters("SESSIONS"), "REALTIME", NOW, "HOSE", [])
    assert result["ready"] and len(client.calls) > calls
    assert {datetime.fromtimestamp(call[2], VN_TZ).day for call in client.calls[calls:]} == {16}


def test_empty_machine_async_worker_populates_same_symbol_indicators_without_trading(tmp_path, monkeypatch):
    from queue import SimpleQueue
    from threading import Event
    from viking_v2.dashboard.actions import DashboardActionsMixin
    client = MarketPrices()
    client.closed = False
    client.close = lambda: setattr(client, "closed", True)
    monkeypatch.setattr("viking_v2.dashboard.actions.DNSEClient", lambda **_: client)
    monkeypatch.setattr("viking_v2.trading.market.market_now", lambda: NOW)
    view = DashboardActionsMixin()
    view.running, view.settings = True, AppSettings()
    symbol = ["HDB"]
    view.symbol, view.mode = SimpleNamespace(get=lambda: symbol[0]), SimpleNamespace(get=lambda: "PAPER")
    view._symbol_exchange = lambda _: "HOSE"
    view.real = SimpleNamespace(configured=lambda: True)
    view.bridge = SimpleNamespace(root=tmp_path, market_cache_path=tmp_path / "missing.json")
    callbacks, done, draws = SimpleQueue(), Event(), []
    view._post_ui = lambda callback: (callbacks.put(callback), done.set())
    view._update_order_preview = lambda: draws.append(view._preview_bars_symbol)
    try:
        assert view._alternate_ema_history({})["pending"]
        assert done.wait(5)
        callbacks.get()()
        assert client.closed and draws == ["HDB"]
        assert view._preview_bars_symbol == "HDB" and view._preview_bars
        result = view._alternate_ema_history({})
        assert result["ready"] and result["indicators"]["rsi"] is not None
        assert result["api_requests"] == len(client.calls)
        assert {path.name for path in tmp_path.iterdir()} == {"ema_preview_prices.json"}
    finally:
        view.running = False
        view._stop_ema_history_preview()


def test_new_tick_cross_appears_in_count_before_its_minute_is_available_from_api(ui_root, tmp_path, monkeypatch):
    from viking_v2.rules.ema_memory import advance_memory
    scan = load_history(MarketPrices(price=95, cross=False), tmp_path / "prices.json", "HDB", [],
                        parameters("VA"), "REALTIME", NOW, "HOSE", [])
    assert scan["ready"]
    options = dict(pair="3/6", mode="VA", sessions=3, exchange="HOSE")
    row = advance_memory({}, {"buy_ema_fast": 99, "buy_ema_slow": 100}, now=NOW, **options)
    row = advance_memory(row, {"buy_ema_fast": 101, "buy_ema_slow": 100}, now=NOW+timedelta(seconds=1), **options)
    totals = view_counts({**row, "ema_history_preview": scan}, now=NOW+timedelta(seconds=1), prior_sessions=3, holidays=[])
    assert totals["up"] == scan["up"] + 1 and totals["down"] == scan["down"]
    # Once that completed minute is present in API history, don't add the tick again.
    next_scan = {**scan, "up": scan["up"]+1, "counted_through": NOW.timestamp()+60}
    totals = view_counts({**row, "ema_history_preview": next_scan}, now=NOW+timedelta(seconds=61), prior_sessions=3, holidays=[])
    assert totals["up"] == scan["up"] + 1
