"""Legacy E is opt-in; its T+2/RECHECK behavior is shared by both books."""
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace
import time

import pytest

from support.tests.execution.test_live_safety import service
from viking_v2 import config
from viking_v2.backtest.data import HistoricalDataStore
from viking_v2.backtest.engine import BacktestEngine, _auto_e_active
from viking_v2.backtest.models import BacktestConfig
from viking_v2.backtest.replay import ReplayDataStore
from viking_v2.backtest.report import info_rows
from viking_v2.rules.business import StaticRule, StaticRuleParameters, crossover_signal_from_snapshots
from viking_v2.rules.planner import StrategyOrderPlanner
from viking_v2.trading.market import VN_TZ


def marks(fast=9.9, *, rsi=45):
    return dict(sample_count=40, signal_ready=True, buy_ema_fast=12, buy_ema_slow=11,
                sell_ema_fast=fast, sell_ema_slow=10, sell_ema_fast_period=2,
                sell_ema_slow_period=4, rsi=rsi, rsi_previous=50, rsi_period=14)


def test_missing_option_keeps_new_e_for_existing_settings():
    assert config.DEFAULT_RULE_PARAMETERS["sell_signal_require_ema_cross"] is False
    assert StaticRuleParameters.from_dict({}).sell_signal_require_ema_cross is False
    assert config.AppSettings.from_dict({"rule_parameters": {}}).rule_parameters["sell_signal_require_ema_cross"] is False


@pytest.mark.parametrize("legacy", [False, True])
def test_option_roundtrips_settings_and_backtest(legacy):
    params = StaticRuleParameters(sell_signal_require_ema_cross=legacy).to_dict()
    assert StaticRuleParameters.from_dict(params).sell_signal_require_ema_cross is legacy
    app = config.AppSettings(rule_parameters=params)
    assert config.AppSettings.from_dict(app.to_dict()).rule_parameters["sell_signal_require_ema_cross"] is legacy
    replay = BacktestConfig(["FPT"], "2026-10-01", "2026-10-20", rule_parameters=params)
    assert BacktestConfig.from_dict(replay.to_dict()).rule_parameters["sell_signal_require_ema_cross"] is legacy


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("previous", [None, {}, marks(9.8), marks(10), marks(10.1)])
def test_sell_profile_controls_new_or_legacy_signal_and_backtest_recheck(legacy, previous):
    expected = not legacy or bool(previous and previous.get("sell_ema_fast", 0) >= 10)
    result = crossover_signal_from_snapshots(
        marks(), previous, prefer="SELL", buy_use_ema=False, buy_use_rsi=False,
        sell_signal_require_ema_cross=legacy,
    )
    assert (result == "SELL") is expected
    params = StaticRuleParameters(sell_signal_require_ema_cross=legacy)
    assert _auto_e_active(SimpleNamespace(em_modes=["IND_EXIT"]), params, marks(), previous) is False
    params.indicator_exit_policy = "AUTO"
    assert _auto_e_active(SimpleNamespace(em_modes=["IND_EXIT"]), params, marks(), previous) is expected


@pytest.mark.parametrize("legacy", [False, True])
def test_sell_option_does_not_change_buy_or_rsi_only_exit(legacy):
    assert crossover_signal_from_snapshots(
        marks(), {}, buy_signal_require_ema_cross=False,
        sell_signal_require_ema_cross=legacy,
    ) != "BUY"  # The SELL option must not bypass the BUY RSI condition.
    assert crossover_signal_from_snapshots(
        marks(rsi=55), {}, buy_signal_require_ema_cross=False,
        sell_signal_require_ema_cross=legacy,
    ) == "BUY"
    assert crossover_signal_from_snapshots(
        {"rsi": 45, "rsi_previous": 50}, None, buy_use_ema=False, buy_use_rsi=False,
        sell_use_ema=False, sell_signal_require_ema_cross=legacy,
    ) == "SELL"


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("current", [marks(10), marks(10.1), marks(rsi=50), {**marks(), "signal_ready": False}])
def test_option_does_not_bypass_equality_rsi_or_data_readiness(legacy, current):
    assert crossover_signal_from_snapshots(
        current, marks(10.1), buy_use_ema=False, buy_use_rsi=False,
        sell_signal_require_ema_cross=legacy,
    ) != "SELL"


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("previous_fast", [9.8, 10.1])
def test_restart_exit_observation_uses_the_selected_sell_mode(legacy, previous_fast):
    rule = StaticRule(StaticRuleParameters(sell_signal_require_ema_cross=legacy,
                                         sell_signal_use_rsi=False, indicator_exit_policy="AUTO"))
    decision = rule.evaluate({
        "symbol": "FPT", "signal_mode": "REALTIME", "indicator_snapshot": marks(10.1),
        "previous_indicators": marks(10.1),
        "indicator_exit_observation": {"current": marks(), "previous": marks(previous_fast), "recovered": True},
    }, {"position": {"quantity": 200, "avg_price": 10, "current_price": 9.99,
                     "em_modes": ["IND_EXIT"], "sl_enabled": False}})
    assert (decision.event == "INDICATOR_EXIT") is (not legacy or previous_fast >= 10)


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
@pytest.mark.parametrize("wait_policy", ["RECHECK", "KEEP"])
@pytest.mark.parametrize("legacy", [False, True])
def test_settlement_wait_cancels_only_legacy_recheck_and_recross_sends_once(tmp_path, book, wait_policy, legacy):
    current = {}
    execution, broker, queue, trades, state = service(
        tmp_path, sell_decision_provider=lambda *_: current["decision"],
        quote_provider=lambda _: {"symbol": "FPT", "bid": 9.99, "price": 9.99, "timestamp": time.time()},
    )
    trades.create("FPT", book, trade_id="T1", em_modes=["IND_EXIT"], sl_enabled=False)
    trades.record_buy_fill("T1", 200, 10)
    broker.positions = [{"symbol": "FPT", "openQuantity": 200, "tradeQuantity": 0}]
    params = StaticRuleParameters(
        buy_ema_fast=5, buy_ema_slow=10, sell_ema_fast=2, sell_ema_slow=4,
        sell_signal_use_rsi=False, sell_signal_require_ema_cross=legacy, indicator_exit_policy="AUTO",
    )
    rule = StaticRule(params)
    planner = StrategyOrderPlanner(queue, trades, state)
    portfolio = {"trade_id": "T1", "position_quantity": 200,
                 "position": {"quantity": 200, "avg_price": 10, "current_price": 9.99,
                              "em_modes": ["IND_EXIT"], "sl_enabled": False}}

    def evaluate(previous, latest):
        current["decision"] = rule.evaluate(
            {"symbol": "FPT", "signal_mode": "REALTIME", "indicator_snapshot": latest,
             "previous_indicators": previous}, portfolio,
        )
        return current["decision"]

    def plan(decision, key):
        return planner.plan(decision, execution_mode=book, execution_style="MARKET", tick={"bid": 9.99},
                            portfolio=portfolio, candle_key=key, sell_wait_policy=wait_policy)

    first = evaluate(marks(10.1), marks())
    assert first.event == "INDICATOR_EXIT"
    assert first.details["indicator_exit_require_ema_cross"] is legacy
    original = plan(first, "first-cross").intent
    execution.process_due(phase="OPEN", execution_mode=book)
    assert queue.get(original.id).status == "WAITING_SETTLEMENT" and not broker.sent

    below = evaluate(marks(), marks(9.8))
    cancelled = legacy and wait_policy == "RECHECK"
    assert (below.action == "WAIT") is legacy
    execution.process_due(phase="OPEN", execution_mode=book)
    assert queue.get(original.id).status == ("CANCELLED" if cancelled else "WAITING_SETTLEMENT")
    broker.positions[0]["tradeQuantity"] = 200
    execution.process_due(phase="OPEN", execution_mode=book)
    if cancelled:
        assert not broker.sent
        assert evaluate(marks(9.8), marks(10.1)).action == "WAIT"
        recross = evaluate(marks(10.1), marks())
        assert recross.event == "INDICATOR_EXIT"
        assert plan(recross, "second-cross").intent is not None
        execution.process_due(phase="OPEN", execution_mode=book)
    assert len(broker.sent) == 1 and broker.sent[0].quantity == 200
    execution.process_due(phase="OPEN", execution_mode=book)
    assert len(broker.sent) == 1


@pytest.mark.parametrize("legacy", [False, True])
def test_replay_uses_real_rule_and_waits_for_recross_only_in_legacy_mode(tmp_path, legacy):
    day0 = datetime(2026, 10, 5, tzinfo=VN_TZ)
    start = day0 - timedelta(days=220)
    values = [10.] * 220 + [9.9] * 4
    payload = {"t": [int((start + timedelta(days=i)).timestamp()) for i in range(len(values))],
               "o": values, "h": values, "l": values, "c": values, "v": [100_000] * len(values)}
    store = HistoricalDataStore(root=tmp_path / "data",
                                fetcher=lambda _symbol, resolution, *_args: payload if resolution == "1D" else None)
    replay = ReplayDataStore(store.root / "replay")
    source = tmp_path / "HOSE_DLY_FPT, 1.csv"
    observations = [
        [("02:15", 9.8), ("02:16", 10.2), ("02:17", 10.2), ("02:18", 9.9), ("02:19", 9.9), ("07:45", 9.9)],
        [("02:15", 9.9), ("06:00", 9.9), ("07:45", 9.9)],
        [("02:15", 9.9), ("04:29", 9.9), ("06:00", 9.9), ("06:01", 9.9), ("07:45", 9.9)],
        [("02:15", 10.4), ("02:16", 9.9), ("02:17", 9.9), ("07:45", 9.9)],
    ]
    rows = [f"{(day0 + timedelta(days=i)).date()}T{clock}:00Z,{price},{price},{price},{price},100"
            for i, day in enumerate(observations) for clock, price in day]
    source.write_text("time,open,high,low,close,Volume\n" + "\n".join(rows) + "\n", encoding="utf-8")
    replay.import_file(source, symbol="FPT", resolution="1", price_scale=1)
    result = BacktestEngine(store, replay).run(BacktestConfig(
        ["FPT"], "2026-10-05", "2026-10-08", initial_capital=50_000_000,
        fixed_market_phase="UPTREND", fixed_exposure_pct=100, fill_session="CONTINUOUS",
        simulation_mode="REPLAY", sell_wait_policy="RECHECK", em_modes=["IND_EXIT"],
        rule_parameters={"buy_window_enabled": False, "buy_signal_use_rsi": False,
                         "sell_signal_use_rsi": False, "indicator_exit_policy": "AUTO",
                         "sell_signal_require_ema_cross": legacy, "max_positions": 1,
                         "initial_sl_pct": -10, "no_compound_enabled": False},
    ), save=False)
    first_exit = next(e for e in result.events if e.side == "SELL")
    assert first_exit.event == "INDICATOR_EXIT"
    assert first_exit.fill_time == ("2026-10-08T09:17:00+07:00" if legacy else "2026-10-07T13:00:00+07:00")
    assert first_exit.price == 9.9
    explanation = next(row[1] for row in info_rows([result]) if row[0] == "Điều kiện E")
    assert ("cắt xuống" in explanation) is legacy


@pytest.mark.parametrize("legacy", [False, True])
def test_rule_ui_short_switch_preview_and_persistence(ui_root, monkeypatch, tmp_path, legacy):
    import customtkinter as ctk
    from viking_v2.rules.window import RuleSettingsPopup
    monkeypatch.setattr(config, "ACCOUNTS_ROOT", tmp_path / "accounts")
    settings = config.AppSettings(rule_parameters={"sell_signal_require_ema_cross": legacy})
    original = deepcopy(settings.to_dict())
    popup = RuleSettingsPopup(ui_root, settings, "EXIT_OPTION", lambda: None, show_on_create=False)
    try:
        popup.show()
        variable = popup.sell_signal_require_ema_cross
        assert variable.get() is legacy
        switches = [c for c in variable._viking_row.winfo_children() if isinstance(c, ctk.CTkSwitch)]
        assert switches[0].cget("text") == "E CŨ"
        variable.set(not legacy)
        assert ("CẮT" in popup._execution_preview_values()["IND_EXIT"]) is (not legacy)
        assert "CHƯA LƯU" in popup.execution_preview["IND_EXIT"].cget("text")
        popup.save()
        assert "ĐÃ LƯU" in popup.status.cget("text")
        saved = config.load_settings("EXIT_OPTION").to_dict()
        assert saved["rule_parameters"]["sell_signal_require_ema_cross"] is not legacy
        for key in ("buy_signal_require_ema_cross", "sell_signal_use_ema", "sell_signal_use_rsi",
                    "indicator_exit_policy", "normal_policy", "dynamic_policy"):
            assert saved["rule_parameters"][key] == original["rule_parameters"][key]
        assert saved["sell_wait_policy"] == original["sell_wait_policy"]
    finally:
        popup._close()


@pytest.mark.parametrize("legacy", [False, True])
def test_backtest_ui_sync_collect_and_hint_follow_the_same_option(ui_root, monkeypatch, tmp_path, legacy):
    from viking_v2.backtest.window import BacktestPopup
    from viking_v2.dashboard.panels import DashboardPanelsMixin
    monkeypatch.setattr(config, "ACCOUNTS_ROOT", tmp_path / "accounts")
    monkeypatch.setattr(config, "RUNTIME_ROOT", tmp_path / "runtime")
    settings = config.AppSettings(rule_parameters={"sell_signal_require_ema_cross": legacy})
    popup = BacktestPopup(ui_root, settings, None)
    try:
        monkeypatch.setattr(popup.data, "save_settings", lambda _values: None)
        popup._sync_from_bot()
        assert popup.sell_signal_require_ema_cross.get() is legacy
        assert popup._collect().rule_parameters["sell_signal_require_ema_cross"] is legacy
        popup.sell_signal_require_ema_cross.set(not legacy)
        assert popup._collect().rule_parameters["sell_signal_require_ema_cross"] is not legacy
        view = DashboardPanelsMixin()
        view.settings = settings
        assert ("E cũ:" if legacy else "E mới:") in view._indicator_preview_hint()
    finally:
        popup.close()
