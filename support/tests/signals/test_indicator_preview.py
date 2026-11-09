"""Related regression cases; fixtures and assertions are preserved."""
from copy import deepcopy
from types import SimpleNamespace
import pytest
from viking_v2.dashboard.panels import DashboardPanelsMixin
from viking_v2.dashboard.protect_preview import dynamic_start_preview, start_caption
from concurrent.futures import Future
from datetime import datetime, timedelta
import json
import time
from viking_v2.config import AppSettings
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.dashboard.panels import _rsi_comparison_preview
from viking_v2.dashboard.view import COL_GREEN, COL_PREVIEW_TEXT, COL_RED, COL_TEXT
from viking_v2.rules.business import average_true_range_pct, indicator_snapshot
from viking_v2.trading.market import VN_TZ, market_now, merge_tick_into_daily_bars
from viking_v2.services.daemon import indicator_snapshot_at_close
from viking_v2.rules.business import StaticRuleParameters


# dynamic start preview
@pytest.mark.parametrize("policy", ["AUTO", "ALERT"])
def test_unfilled_order_shows_only_a_preview(policy):
    params = {"dynamic_policy": policy, "normal_atr_activation_multiplier": .55}
    details = {"atr14_daily_pct": 2.6, "peak_profit_pct": 99}
    before = deepcopy((params, details))
    value = dynamic_start_preview(71.6, params, details)
    assert value["start"] == pytest.approx(72.62388)
    assert value["state"] == "PREVIEW" and not value["position"]
    assert "72,624" in start_caption(value)
    assert (params, details) == before


@pytest.mark.parametrize("mfe,expected", [(1.42, "CHƯA TỚI"), (1.43, "ĐÃ BẬT"), (3, "ĐÃ BẬT"), (7, "SAU ARM")])
def test_position_activation_matches_protect_threshold(mfe, expected):
    value = dynamic_start_preview(71.4, {}, {"atr14_daily_pct": 2.6}, position=True, enabled=True, mfe=mfe)
    assert value["start"] == pytest.approx(72.42102)
    assert value["state"] == expected


def test_cost_basis_is_held_position_not_draft_price_and_books_are_separate():
    cycle = SimpleNamespace(open_quantity=100, avg_entry_price=71.4, em_modes=["NORMAL"], id="PAPER-MSN")
    seen = []
    def active(symbol, mode):
        seen.append((symbol, mode))
        return cycle if mode == "PAPER" else None
    app = DashboardPanelsMixin()
    app.settings = SimpleNamespace(rule_parameters={})
    app.mode = SimpleNamespace(get=lambda: "PAPER")
    app.trade_state = SimpleNamespace(active_for=active)
    app.rule_state = SimpleNamespace(position_metrics=lambda *_: {"peak_profit_pct": 3, "price_history_verified": True})
    details = {"atr14_daily_pct": 2.6}
    paper = app._dynamic_start_context("MSN", 71.6, details)
    assert paper["entry"] == 71.4 and paper["state"] == "ĐÃ BẬT"
    app.mode = SimpleNamespace(get=lambda: "REAL")
    real = app._dynamic_start_context("MSN", 71.6, details)
    assert real["entry"] == 71.6 and real["state"] == "PREVIEW"
    assert seen == [("MSN", "PAPER"), ("MSN", "REAL")]


@pytest.mark.parametrize("details,params,state", [
    ({}, {}, "CHỜ ATR"),
    ({"atr14_daily_pct": 2.6}, {"normal_dynamic_enabled": False}, "OFF"),
    ({"atr14_daily_pct": 2.6}, {"normal_atr_trail_enabled": False, "normal_retention_enabled": False}, "CHƯA CHỌN BẢO VỆ"),
])
def test_missing_data_and_disabled_layers_do_not_claim_activation(details, params, state):
    assert dynamic_start_preview(71.4, params, details, position=True, enabled=True, mfe=3)["state"] == state


@pytest.mark.parametrize("mfe,state", [(0, "CHƯA TỚI"), (.01, "ĐÃ BẬT")])
def test_start_off_requires_first_observed_gain(mfe, state):
    value = dynamic_start_preview(71.4, {"normal_atr_activation_enabled": False}, {}, position=True, enabled=True, mfe=mfe)
    assert value["state"] == state and "START CÓ LÃI" in start_caption(value)


def test_waiting_stock_preserves_start_activation_without_claiming_sell():
    value = dynamic_start_preview(22.65, {"dynamic_policy": "ALERT"}, {
        "atr14_daily_pct": 2.38, "protection_stage": "DYN", "normal_trigger_price": 23.082,
        "normal_state": "WAITING_SETTLEMENT",
    }, position=True, enabled=True, mfe=3)
    assert value["state"] == "ĐÃ BẬT"
    assert "SELL" not in start_caption(value)


@pytest.mark.parametrize("reset,expected", [(False, "ĐÃ BẬT"), (True, "CHƯA TỚI")])
def test_cached_peak_uses_the_same_optional_settlement_reset_as_live_rule(reset, expected):
    app = DashboardPanelsMixin()
    app.settings = SimpleNamespace(rule_parameters={"normal_t2_reset_enabled": reset})
    app.mode = SimpleNamespace(get=lambda: "PAPER")
    cycle = SimpleNamespace(open_quantity=100, avg_entry_price=71.4, em_modes=["NORMAL"], id="PAPER-MSN")
    app.trade_state = SimpleNamespace(active_for=lambda *_: cycle)
    app.rule_state = SimpleNamespace(position_metrics=lambda *_: {
        "peak_profit_pct": 3, "normal_sellable_peak_profit_pct": .4, "normal_t2_reset_applied": True,
        "price_history_verified": True,
    })
    value = app._dynamic_start_context("MSN", 71.6, {"atr14_daily_pct": 2.6})
    assert value["state"] == expected


@pytest.mark.parametrize("saved_retention,expected", [(72, "ĐÃ BẬT"), (90, "CHƯA TỚI")])
def test_cached_dynamic_floor_preserves_activation_unless_retention_was_edited(saved_retention, expected):
    app = DashboardPanelsMixin()
    app.settings = SimpleNamespace(rule_parameters={"normal_retention_pct": 72})
    app.mode = SimpleNamespace(get=lambda: "PAPER")
    cycle = SimpleNamespace(open_quantity=100, avg_entry_price=71.4, em_modes=["NORMAL"], id="PAPER-MSN")
    app.trade_state = SimpleNamespace(active_for=lambda *_: cycle)
    metrics = {"peak_profit_pct": 1.1, "dynamic_trigger_price": 72.114, "dynamic_retention_pct": saved_retention, "price_history_verified": True}
    app.rule_state = SimpleNamespace(position_metrics=lambda *_: metrics)
    details = {"atr14_daily_pct": 2.6}
    before = deepcopy((metrics, details))
    value = app._dynamic_start_context("MSN", 71.6, details)
    assert value["state"] == expected
    assert (metrics, details) == before


# indicator preview
def history():
    today = market_now().date()
    return [{"time": int(datetime.combine(today - timedelta(days=80-i), datetime.min.time(), VN_TZ).timestamp()),
             "open": 10+i*.02, "high": 11+i*.02, "low": 9+i*.02,
             "close": 10+i*.02+(i % 3)*.03, "closed": True}
            for i in range(80)]


def subject(mode="PAPER"):
    view = DashboardPanelsMixin()
    view.settings = AppSettings()
    view.mode = SimpleNamespace(get=lambda: mode)
    view._preview_bars_symbol = "AAA"
    view._preview_bars = history()
    return view


@pytest.mark.parametrize("current,previous,text,color", [
    (58.5756, 56.7921, "56.79 → 58.58 ↑", COL_GREEN),
    (56.79212294979958, 56.79212294979958, "56.79 → 56.79", COL_TEXT),
    (52.2897, 56.7921, "56.79 → 52.29 ↓", COL_RED),
    (56.794, 56.791, "56.791 → 56.794 ↑", COL_GREEN),
    (56.79209, 56.79212, "56.79212 → 56.79209 ↓", COL_RED),
    (None, None, "-- → --", COL_PREVIEW_TEXT),
    (-1, 50, "50.00 → --", COL_PREVIEW_TEXT),
    (100, 0, "0.00 → 100.00 ↑", COL_GREEN),
])
def test_rsi_comparison_preview_is_precise_and_validated(current, previous, text, color):
    assert _rsi_comparison_preview(current, previous) == (text, color)


@pytest.mark.parametrize("mode,expected", [
    ("REALTIME", "phiên trước → phiên nay"),
    ("CLOSED", "hai phiên đã đóng liên tiếp"),
])
def test_indicator_hint_explains_daily_rsi_baseline_and_strict_comparison(mode, expected):
    view = subject()
    view.settings.signal_mode = mode
    hint = view._indicator_preview_hint()
    assert expected in hint
    assert "không so với tick trước" in hint
    assert "bằng không đạt" in hint


@pytest.mark.parametrize('ready', [True, False])
def test_minute_preview_identifies_completed_sample_or_initialization(ready):
    view = subject()
    values = indicator_snapshot(view._preview_bars)
    sample_time = '2026-10-09T14:00:00+07:00'
    values.update(signal_ready=ready, indicator_observed_at=sample_time if ready else '')
    view._preview_indicator_details({'decisions_by_mode': {'PAPER': {'AAA': {
        'details': {'indicators': values, 'updated_at': ''}}}}}, 'AAA')
    assert view._preview_indicator_source['signal_ready'] is ready
    if ready:
        assert view._preview_indicator_source['asof'] == sample_time
    else:
        assert 'chỉ số nền 1D chưa dùng để BUY/E' in view._indicator_preview_hint()


def test_bars_show_ema_rsi_atr_without_any_decision_or_bot_entry():
    view = subject()
    status = {"decisions_by_mode": {"REAL": {}, "PAPER": {}}, "bot_enabled": False}
    before = deepcopy((status, view._preview_bars, view.settings))
    result = view._preview_indicator_details(status, "AAA")
    expected = indicator_snapshot(view._preview_bars)
    assert result["indicators"] == expected
    assert result["atr14_daily_pct"] == pytest.approx(average_true_range_pct(view._preview_bars))
    assert result["dynamic_start_pct"] == pytest.approx(result["atr14_daily_pct"] * .55)
    assert result["dynamic_trail_pct"] == pytest.approx(result["atr14_daily_pct"] * .8)
    assert (status, view._preview_bars, view.settings) == before
    assert "không tạo tín hiệu hoặc đặt lệnh" in view._indicator_preview_hint()
    assert "Phiên cuối" in view._atr_preview_hint()
    assert "action" not in result and "signal" not in result


def test_unavailable_symbol_never_borrows_other_tickers_history():
    view = subject()
    result = view._preview_indicator_details({}, "VIX")
    assert result["indicators"].get("buy_ema_fast") is None
    assert "atr14_daily_pct" not in result
    assert "chờ daemon tải lịch sử" in view._indicator_preview_hint()


def test_paper_preview_never_borrows_real_decision_but_can_read_shared_market_bars():
    view = subject()
    result = view._preview_indicator_details({"decisions_by_mode": {"REAL": {"AAA": {
        "signal": "BUY", "details": {"indicators": {"buy_ema_fast": 999}, "atr14_daily_pct": 99},
    }}, "PAPER": {}}}, "AAA")
    assert result["indicators"]["buy_ema_fast"] != 999
    assert result["atr14_daily_pct"] != 99
    assert "signal" not in result


def test_current_book_decision_has_priority_over_read_only_preview():
    view = subject()
    actual = indicator_snapshot(history())
    actual["buy_ema_fast"] = 20
    result = view._preview_indicator_details({"decisions_by_mode": {"PAPER": {"AAA": {
        "details": {"indicators": actual, "atr14_daily_pct": 4.5},
    }}}}, "AAA")
    assert result["indicators"] == actual
    assert result["atr14_daily_pct"] == 4.5
    assert view._preview_indicator_source["source"] == "DECISION"


@pytest.mark.parametrize("mode", ["PAPER", "REAL"])
def test_stale_daemon_decision_does_not_freeze_indicator_preview(mode):
    view = subject(mode)
    old = indicator_snapshot(history())
    old["buy_ema_fast"] = 999
    status = {"decisions_by_mode": {mode: {"AAA": {
        "symbol": "AAA", "details": {"execution_mode": mode, "updated_at": time.time() - 120,
                                    "indicators": old, "atr14_daily_pct": 99},
    }}}}
    result = view._preview_indicator_details(status, "AAA")
    assert result["indicators"]["buy_ema_fast"] == pytest.approx(indicator_snapshot(history())["buy_ema_fast"])
    assert result["atr14_daily_pct"] == pytest.approx(average_true_range_pct(history()))
    assert view._preview_indicator_source["source"] == "DAILY_PREVIEW"


def test_setting_change_recalculates_preview_instead_of_showing_old_ema_period():
    view = subject()
    view.settings.rule_parameters.update(buy_ema_fast=5, buy_ema_slow=10, rsi_period=20)
    result = view._preview_indicator_details({"decisions_by_mode": {"PAPER": {"AAA": {
        "details": {"indicators": indicator_snapshot(history())},
    }}}}, "AAA")
    assert result["indicators"] == indicator_snapshot(history(), 5, 10, 20, sell_fast=3, sell_slow=6)


@pytest.mark.parametrize("mode", ["CLOSED", "REALTIME"])
def test_atr_excludes_today_and_closes_saved_yesterday_candle(mode):
    view = subject()
    view.settings.signal_mode = mode
    view._preview_bars[-1]["closed"] = False
    view._preview_bars.append({"time": int(market_now().timestamp()), "open": 10,
                               "high": 200, "low": 1, "close": 150, "closed": False})
    result = view._preview_indicator_details({}, "AAA")
    assert result["atr14_daily_pct"] == pytest.approx(average_true_range_pct(history()))
    working = history() if mode == "CLOSED" else view._preview_bars
    assert result["indicators"]["buy_ema_fast"] == pytest.approx(indicator_snapshot(working)["buy_ema_fast"])


@pytest.mark.parametrize("stale,quote_symbol,phase", [(False, "AAA", "OPEN"), (True, "AAA", "OPEN"),
                                                     (False, "VIX", "OPEN"), (False, "AAA", "CLOSED")])
def test_realtime_merge_requires_fresh_quote_of_same_symbol_and_open_session(stale, quote_symbol, phase):
    view = subject()
    view.settings.signal_mode = "REALTIME"
    tick = {"symbol": quote_symbol, "price": 25, "timestamp": time.time(), "stale": stale}
    status = {"ticks": {"AAA": tick}, "symbol_phases": {"AAA": phase}}
    result = view._preview_indicator_details(status, "AAA")
    working = merge_tick_into_daily_bars(history(), tick) if not stale and quote_symbol == "AAA" and phase == "OPEN" else history()
    assert result["indicators"]["buy_ema_fast"] == pytest.approx(indicator_snapshot(working)["buy_ema_fast"])
    assert result["atr14_daily_pct"] == pytest.approx(average_true_range_pct(history()))


def test_insufficient_history_does_not_invent_rsi_or_atr():
    view = subject()
    view._preview_bars = history()[:2]
    result = view._preview_indicator_details({}, "AAA")
    assert result["indicators"]["rsi"] is None
    assert "atr14_daily_pct" not in result


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("phase", ["CLOSED", "WEEKEND"])
def test_closed_preview_recovers_latest_book_observation_after_restart_without_writes(tmp_path, monkeypatch, mode, phase):
    from viking_v2.rules.state import RuleStateStore
    now = market_now().replace(hour=17, minute=29)
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: now)
    view = subject(mode)
    state_path = tmp_path / "rules.json"
    state = RuleStateStore(state_path)
    for book, fast, slow in (("REAL", 74.0, 73.0), ("PAPER", 72.0, 73.0)):
        state.save_session_cross("AAA", book, {"profile": "3/6", "current_ready": True,
            "current_fast": fast, "current_slow": slow, "valid": False, "state": "WAIT_DOWN",
            "observed_at_epoch": now.replace(hour=14, minute=44).timestamp(),
            "expires_at": now.replace(hour=14, minute=45).timestamp()})
    view.rule_state = RuleStateStore(state_path)
    before = deepcopy(view.rule_state.store.read())
    monkeypatch.setattr(view.rule_state.store, "write", lambda *_args: pytest.fail("Preview must not write rule state"))
    result = view._preview_indicator_details({"symbol_phases": {"AAA": phase}}, "AAA")
    saved = result["ema_cross_last_preview"]
    assert saved["fast"] == (74 if mode == "REAL" else 72)
    assert saved["slow"] == 73 and saved["label"] == "CUỐI 14:44"
    assert result["ema_cross_preview_expired"]
    assert "ema_cross" not in result and "action" not in result and "signal" not in result
    assert view.rule_state.store.read() == before


def test_closed_preview_prefers_newer_durable_ema_memory_over_stale_decision(monkeypatch):
    now = datetime(2026, 10, 13, 15, tzinfo=VN_TZ)
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: now)
    monkeypatch.setattr("viking_v2.dashboard.panels.decision_is_fresh", lambda *_args, **_kwargs: False)
    view = subject("REAL")
    view._symbol_exchange = lambda *_args: "HOSE"
    old = {"profile": "3/6", "tracking_version": 2, "initialized": True,
           "current_ready": True, "current_fast": 34.5, "current_slow": 34.6,
           "up_count": 19, "down_count": 18, "observed_at_epoch": now.timestamp() - 600}
    current = {**old, "current_fast": 34.86, "current_slow": 34.78,
               "up_count": 27, "down_count": 26,
               "observed_at_epoch": now.timestamp() - 30}
    view.rule_state = SimpleNamespace(session_cross=lambda *_args: deepcopy(current))
    status = {"symbol_phases": {"AAA": "CLOSED"}, "decisions_by_mode": {"REAL": {"AAA": {
        "details": {"updated_at": (now - timedelta(minutes=10)).isoformat(), "ema_cross": old},
    }}}}
    result = view._preview_indicator_details(status, "AAA")
    assert result["ema_memory_preview_source"]["up_count"] == 27
    assert result["ema_memory_preview_source"]["down_count"] == 26
    assert result["ema_cross"]["state"] == "MARKET_CLOSED"
    assert not result["ema_cross"]["valid"]
    assert status["decisions_by_mode"]["REAL"]["AAA"]["details"]["ema_cross"] == old


def test_preview_ignores_newer_memory_for_different_ema_pair():
    view = subject("REAL")
    view._symbol_exchange = lambda *_args: "HOSE"
    saved = {"profile": "3/6", "tracking_version": 2, "initialized": True,
             "current_ready": True, "current_fast": 12, "current_slow": 11,
             "up_count": 2, "down_count": 1, "observed_at_epoch": 100}
    view.rule_state = SimpleNamespace(session_cross=lambda *_args: {
        **saved, "profile": "5/10", "up_count": 99, "observed_at_epoch": 200})
    result = view._preview_indicator_details({"decisions_by_mode": {"REAL": {"AAA": {
        "details": {"ema_cross": saved},
    }}}}, "AAA")
    assert result["ema_memory_preview_source"]["up_count"] == 2


def test_closed_preview_uses_completed_daily_cache_when_saved_observation_is_wrong_profile(monkeypatch):
    now = market_now().replace(hour=17, minute=29)
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: now)
    view = subject()
    view._symbol_exchange = lambda *_: "HOSE"
    view.rule_state = SimpleNamespace(session_cross=lambda *_args: {
        "profile": "5/10", "current_ready": True, "current_fast": 999, "current_slow": 998,
        "observed_at_epoch": now.replace(hour=14, minute=44).timestamp(),
        "expires_at": now.replace(hour=14, minute=45).timestamp()})
    view._preview_bars.append({"time": now.timestamp(), "close": 10000, "closed": False})
    before = deepcopy(view._preview_bars)
    result = view._preview_indicator_details({"market_status": "CLOSED"}, "AAA")
    saved = result["ema_cross_last_preview"]
    expected = indicator_snapshot(history())
    assert saved["source"] == "DAILY_CLOSE"
    assert saved["fast"] == expected["buy_ema_fast"] and saved["slow"] == expected["buy_ema_slow"]
    assert saved["label"].startswith("ĐÓNG ")
    assert not result["ema_cross"]["valid"] and result["ema_cross"]["profile"] == "3/6"
    assert view._preview_bars == before


def test_live_preview_does_not_import_expired_observation_as_cross_evidence():
    view = subject()
    # Cached memory can be read for the OFF/alternate view; obsolete session-only
    # evidence still cannot become a live crossing just because it was read.
    expired = {"profile": "3/6", "current_ready": True, "current_fast": 12, "current_slow": 11,
               "expires_at": market_now().timestamp()-86400, "state": "EXPIRED", "valid": False}
    view.rule_state = SimpleNamespace(session_cross=lambda *_args: deepcopy(expired))
    result = view._preview_indicator_details({"symbol_phases": {"AAA": "OPEN"}}, "AAA")
    assert "ema_cross_last_preview" not in result and "ema_cross" not in result


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("profile,usable", [("3/6", True), ("5/10", False)])
def test_off_live_preview_reads_own_cached_memory_without_authorizing_a_buy(tmp_path, monkeypatch, mode, profile, usable):
    from viking_v2.rules.state import RuleStateStore
    view = subject(mode)
    view._symbol_exchange = lambda *_args: "HOSE"
    view.settings.rule_parameters["buy_signal_require_ema_cross"] = False
    state = RuleStateStore(tmp_path / "memory.json")
    for book, up_count in (("REAL", 2), ("PAPER", 1)):
        state.save_session_cross("AAA", book, {"profile": profile, "tracking_version": 2,
            "initialized": True, "current_ready": True, "current_fast": 12, "current_slow": 11,
            "up_count": up_count, "down_count": 0})
    view.rule_state = state
    before = deepcopy(state.store.read())
    monkeypatch.setattr(state.store, "write", lambda *_args: pytest.fail("Preview must be read-only"))
    result = view._preview_indicator_details({"symbol_phases": {"AAA": "OPEN"}}, "AAA")
    if usable:
        assert result["ema_memory_preview_source"]["up_count"] == (2 if mode == "REAL" else 1)
        assert result["ema_cross"]["state"] == "UNKNOWN" and not result["ema_cross"]["valid"]
    else:
        assert result["ema_memory_preview_source"]["profile"] == "3/6"
        assert result["ema_memory_preview_source"]["profile_rebuild_pending"]
        assert result["ema_cross"]["state"] == "UNKNOWN" and not result["ema_cross"]["valid"]
    assert "action" not in result and "signal" not in result
    assert state.store.read() == before


class DeferredExecutor:
    def __init__(self):
        self.calls = []

    def submit(self, fn):
        result = Future()
        self.calls.append((fn, result))
        return result

    def complete(self):
        fn, result = self.calls[-1]
        result.set_result(fn())


def reader(tmp_path):
    view = DashboardActionsMixin()
    path = tmp_path / "market_bars.json"
    path.write_text(json.dumps({"symbols": {"AAA": history()}}), encoding="utf-8")
    view.bridge = SimpleNamespace(market_cache_path=path)
    view.running = True
    view.selected = "AAA"
    view.symbol = SimpleNamespace(get=lambda: view.selected)
    view._io_executor = DeferredExecutor()
    view.callbacks = []
    view._post_ui = view.callbacks.append
    view._update_order_preview = lambda: None
    return view


def test_history_read_is_async_rate_limited_and_read_only(tmp_path):
    view = reader(tmp_path)
    saved = view.bridge.market_cache_path.read_bytes()
    view._refresh_preview_bars("AAA")
    assert not hasattr(view, "_preview_bars")
    view._refresh_preview_bars("AAA")
    assert len(view._io_executor.calls) == 1
    view._io_executor.complete()
    assert not hasattr(view, "_preview_bars")  # Worker cannot render/mutate Tk.
    view.callbacks.pop()()
    assert view._preview_bars == history()
    view._refresh_preview_bars("AAA")
    assert len(view._io_executor.calls) == 1
    assert view.bridge.market_cache_path.read_bytes() == saved


def test_ticker_switch_during_history_load_discards_previous_result(tmp_path):
    view = reader(tmp_path)
    view._refresh_preview_bars("AAA")
    view.selected = "VIX"
    view._io_executor.complete()
    view.callbacks.pop()()
    assert not hasattr(view, "_preview_bars")
    assert not view._preview_bars_busy
    view._refresh_preview_bars("VIX")
    view._io_executor.complete()
    view.callbacks.pop()()
    assert view._preview_bars_symbol == "VIX" and view._preview_bars == []


def test_missing_or_invalid_history_cache_is_safe_and_retryable(tmp_path):
    view = reader(tmp_path)
    view.bridge.market_cache_path.write_text("incomplete", encoding="utf-8")
    view._refresh_preview_bars("AAA")
    view._io_executor.complete()
    view.callbacks.pop()()
    assert view._preview_bars == [] and not view._preview_bars_busy


# preview indicator samples
def snapshot(price, **changes):
    return dict(indicator_price=price, indicator_observed_at=market_now().isoformat(),
                buy_ema_fast=22.4871, buy_ema_slow=22.4867,
                sell_ema_fast=22.4871, sell_ema_slow=22.4867,
                rsi=54.8, rsi_previous=67.04, **changes)


def decision(mode, marks):
    return dict(symbol="AAA", action="WAIT", signal="", reason="NO_NEW_BUY_SIGNAL",
                details=dict(execution_mode=mode, updated_at=time.time(), indicator_interval="TICK", indicators=marks))


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_current_preview_keeps_exact_sample_price_time_and_book_when_quote_is_newer(mode):
    view = subject(mode)
    marks = snapshot(22.1)
    status = dict(decisions_by_mode={mode: {"AAA": decision(mode, marks)}},
                  ticks={"AAA": dict(symbol="AAA", price=22.2, timestamp=time.time())},
                  symbol_phases={"AAA": "OPEN"})
    before = deepcopy(status)
    result = view._preview_indicator_details(status, "AAA")
    assert result["indicators"]["buy_ema_fast"] == 22.4871
    assert view._preview_indicator_source["price"] == 22.1
    caption = view._indicator_sample_caption()
    assert "EMA/RSI của bot" in caption and "22,100đ" in caption and "22,200" not in caption
    assert "Lịch sử giữ giá/chỉ báo lúc phát tín hiệu" in view._indicator_preview_hint()
    assert status == before


@pytest.mark.parametrize("stale", [False, True])
def test_p2_hint_and_buy_wait_reason_use_the_same_snapshot(stale):
    from support.tests.ui.test_rule_capital_preview import subject as rule_subject, Label
    view = rule_subject()
    for name in ("market", "market_detail", "title", "ema", "sell_ema", "rsi",
                 "phase3", "phase3_detail", "phase3_guard", "reason"):
        setattr(view, f"preview_rule_{name}", Label())
    view._em_states = {}
    view._render_exit_sell_preview = lambda *_: None
    marks = snapshot(22.1)
    if stale:
        marks["indicator_observed_at"] = (market_now() - timedelta(minutes=2)).isoformat()
    row = decision("REAL", marks)
    if stale:
        row.update(action="BUY", reason="BUY_SIGNAL", signal="BUY")
    status = dict(execution_mode="REAL", decisions={"AAA": row},
                  ticks={"AAA": dict(symbol="AAA", price=22.15, timestamp=time.time())})
    before = deepcopy(status)
    view._refresh_rule_preview(status, "AAA")
    if stale:
        assert view._preview_rule_decision == {}
        assert "BUY · ĐỦ ĐIỀU KIỆN" not in view.preview_rule_reason.options["text"]
        assert "CHỜ MẪU EMA/RSI" in view._indicator_preview_hint()
    else:
        assert "22,100đ" in view._indicator_preview_hint()
        assert "22.4871 > 22.4867" in view.preview_rule_ema.options["text"]
        assert view.preview_rule_reason.options["text"] == "CHỜ BUY · RSI CHƯA ĐẠT"
    assert status == before


def test_one_new_50_vnd_quote_can_reverse_ema_3_6_without_changing_historical_signal():
    params = StaticRuleParameters()
    bars = history()
    old = indicator_snapshot_at_close(bars, 22.05, params)
    new = indicator_snapshot_at_close(bars, 22.1, params)
    assert new["buy_ema_fast"] - old["buy_ema_fast"] == pytest.approx(.025)
    assert new["buy_ema_slow"] - old["buy_ema_slow"] == pytest.approx(.05 * 2 / 7)
    # Exact screenshot relation, within its four-decimal display precision.
    assert 22.4621 < 22.4724
    assert 22.4621 + .025 > 22.4724 + .05 * 2 / 7


def test_partial_live_snapshot_is_not_mixed_with_another_price_from_cached_daily_bars():
    view = subject()
    marks = snapshot(22.1)
    marks["rsi"] = None
    result = view._preview_indicator_details({"decisions_by_mode": {"PAPER": {"AAA": decision("PAPER", marks)}}}, "AAA")
    assert result["indicators"]["rsi"] is None
    assert result["indicators"]["buy_ema_fast"] == 22.4871
    assert view._preview_indicator_source["source"] == "DECISION"


def test_fresh_poll_cannot_relabel_stale_tick_indicators_as_a_current_bot_sample():
    view = subject()
    marks = snapshot(22.1)
    marks["indicator_observed_at"] = (market_now() - timedelta(minutes=2)).isoformat()
    row = decision("PAPER", marks)
    result = view._preview_indicator_details({"decisions_by_mode": {"PAPER": {"AAA": row}}}, "AAA")
    assert view._preview_indicator_source["source"] == "DAILY_PREVIEW"
    assert result["indicators"]["buy_ema_fast"] != 22.4871
    assert view._indicator_sample_caption().startswith("THAM KHẢO NẾN")


def test_read_only_fallback_tracks_each_fresh_quote_with_the_actual_price_and_quote_time():
    view = subject()
    view.settings.signal_mode = "REALTIME"
    previous = None
    for price in (22.05, 22.1):
        tick = dict(symbol="AAA", price=price, timestamp=time.time(), source="WS")
        status = dict(ticks={"AAA": tick}, symbol_phases={"AAA": "OPEN"})
        result = view._preview_indicator_details(status, "AAA")
        expected = indicator_snapshot(merge_tick_into_daily_bars(history(), tick))
        assert result["indicators"]["buy_ema_fast"] == expected["buy_ema_fast"]
        sample = view._preview_indicator_source
        assert sample["asof"] == tick["timestamp"] and sample["price"] == price
        assert view._indicator_sample_caption().startswith("THAM KHẢO GIÁ MỚI")
        if previous is not None:
            assert result["indicators"]["buy_ema_fast"] > previous
        previous = result["indicators"]["buy_ema_fast"]


@pytest.mark.parametrize("stamp", [None, "bad", float("inf"), 1e100])
def test_missing_or_invalid_sample_time_never_looks_current(stamp):
    view = subject()
    view._preview_indicator_source = dict(source="DECISION", interval="TICK", asof=stamp, price=22.1)
    assert "CHƯA CÓ GIỜ MẪU" in view._indicator_sample_caption()
