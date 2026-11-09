"""Related regression cases; fixtures and assertions are preserved."""
from datetime import datetime
import pytest
from viking_v2.rules.business import StaticRule, StaticRuleParameters
from viking_v2.rules.state import RuleStateStore
from viking_v2.rules.planner import StrategyOrderPlanner
from viking_v2.trading.orders import OrderQueue
from viking_v2.trading.state import TradeStateStore
from viking_v2.trading.execution import ExecutionService
from viking_v2.trading.market import VN_TZ
from viking_v2.storage import JSONLineJournal
from support.tests.protection.test_protection_repeat_v2 import Broker
import time
from support.tests.execution.test_live_safety import service


# e restart recovery
def marks(fast, *, rsi=55):
    return dict(buy_ema_fast=fast, buy_ema_slow=10., sell_ema_fast=fast, sell_ema_slow=10.,
                buy_ema_fast_period=3, buy_ema_slow_period=6, sell_ema_fast_period=3,
                sell_ema_slow_period=6, rsi_period=14, rsi=rsi, rsi_previous=50., sample_count=30)


def evaluate(observation, *, policy="AUTO", rsi=False, position=None):
    rule = StaticRule(StaticRuleParameters(sell_signal_use_ema=True, sell_signal_use_rsi=rsi,
                                          indicator_exit_policy=policy, buy_window_enabled=False))
    return rule.evaluate(dict(symbol="FAKE", signal_mode="REALTIME", confirmed_market_state="UPTREND",
        indicator_snapshot=observation["current"], previous_indicators=observation["previous"],
        indicator_exit_observation=observation.get("exit_observation", {})),
        {"position": position if position is not None else dict(quantity=1000, trade_quantity=1000,
            avg_price=10, current_price=9.99, em_modes=["IND_EXIT"], managed_by_app=True, sl_enabled=False)})


def resume(tmp_path, monkeypatch, *, mode="REAL", interval="1M", gap="elapsed", before=10.1,
           after=9.9, builder=marks):
    clock = [datetime(2026, 10, 16, 10, tzinfo=VN_TZ).timestamp()]
    monkeypatch.setattr("time.time", lambda: clock[0])
    path = tmp_path / "rules.json"
    state = RuleStateStore(path)
    baseline = marks(9.8)
    state.observe_indicator_bucket("FAKE", mode, "2026-10-16", interval, 100, before, baseline, marks)
    state.observe_indicator_bucket("FAKE", mode, "2026-10-16", interval, 101, before, baseline, marks)
    bucket, session = 101, "2026-10-16"
    if gap == "elapsed":
        clock[0] += 600
    elif gap == "skipped_bucket":
        bucket = 105
    elif gap == "rejected_quote":
        state.reset_indicator_bucket("FAKE", mode)
    elif gap == "new_session":
        session = "2026-10-19"
        clock[0] += 3 * 86400
    elif gap == "changed_period":
        baseline = {**baseline, "sell_ema_slow_period": 9}
    elif gap == "changed_interval":
        interval = "2M" if interval != "2M" else "5M"
    restarted = RuleStateStore(path)
    observation = restarted.observe_indicator_bucket("FAKE", mode, session, interval,
        bucket, after, baseline, builder)
    return restarted, observation, (session, interval, bucket, baseline), clock


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("interval", ["1M", "2M", "5M"])
@pytest.mark.parametrize("gap", ["elapsed", "short_restart", "skipped_bucket", "rejected_quote", "new_session"])
def test_first_fresh_quote_after_gap_recovers_e_but_keeps_buy_unready(tmp_path, monkeypatch, mode, interval, gap):
    _, observation, _, _ = resume(tmp_path, monkeypatch, mode=mode, interval=interval, gap=gap)
    assert observation["current"]["signal_ready"] is (gap == "short_restart")
    decision = evaluate(observation)
    assert decision.action == "SELL" and decision.event == "INDICATOR_EXIT"
    assert decision.quantity_fraction == 1
    assert decision.details["indicator_exit_recovered"] is True
    assert decision.details["indicators"]["sell_ema_fast"] == 9.9
    assert evaluate(observation, position={}).action != "BUY"


@pytest.mark.parametrize("gap", ["changed_period", "changed_interval"])
def test_changed_profile_does_not_invent_a_recovered_cross(tmp_path, monkeypatch, gap):
    _, observation, _, _ = resume(tmp_path, monkeypatch, gap=gap)
    assert not observation.get("exit_observation")
    assert evaluate(observation).action == "WAIT"


@pytest.mark.parametrize("before,after,expected", [(9.9, 9.8, "SELL"), (10.1, 10.05, "WAIT"), (10.1, 10., "WAIT")])
def test_recovery_uses_current_exit_levels_not_a_new_cross(tmp_path, monkeypatch, before, after, expected):
    _, observation, _, _ = resume(tmp_path, monkeypatch, before=before, after=after)
    assert evaluate(observation).action == expected


def test_recovery_respects_rsi_policy_and_per_position_controls(tmp_path, monkeypatch):
    _, observation, _, _ = resume(tmp_path, monkeypatch)
    assert evaluate(observation, rsi=True).action == "WAIT"
    assert evaluate(observation, policy="ALERT").event == "INDICATOR_EXIT_ALERT"
    for controls in [{"auto_sell_enabled": False}, {"bot_trade_enabled": False}, {"em_modes": []},
                     {"managed_by_app": False, "managed_by_bot": False}]:
        position = dict(quantity=1000, avg_price=10, current_price=9.99,
                        em_modes=["IND_EXIT"], managed_by_bot=True, sl_enabled=False)
        position.update(controls)
        decision = evaluate(observation, position=position)
        assert decision.action == "WAIT", (controls, decision.reason)
    _, falling, _, _ = resume(tmp_path / "falling", monkeypatch, builder=lambda price: marks(price, rsi=45))
    assert evaluate(falling, rsi=True).action == "SELL"


def test_recovery_rechecks_fresh_price_and_does_not_repeat_from_daily_baseline(tmp_path, monkeypatch):
    state, first, (session, interval, bucket, baseline), clock = resume(tmp_path, monkeypatch)
    assert evaluate(first).action == "SELL"
    clock[0] += 1
    recovered = state.observe_indicator_bucket("FAKE", "REAL", session, interval, bucket, 10.1, baseline, marks)
    assert evaluate(recovered).action == "WAIT"  # Quote recovered before handoff / RECHECK.
    resumed = state.observe_indicator_bucket("FAKE", "REAL", session, interval, bucket, 9.9, baseline, marks)
    assert evaluate(resumed).action == "SELL"
    completed = state.observe_indicator_bucket("FAKE", "REAL", session, interval, bucket + 1, 9.8, baseline, marks)
    assert completed["current"]["signal_ready"] is True
    assert evaluate(completed).action == "SELL"  # Still below: E remains valid after the bucket advances.


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("unknown", [False, True])
def test_recovered_e_queues_one_full_exit_and_does_not_repost_after_restart(tmp_path, monkeypatch, mode, unknown):
    state, observation, args, clock = resume(tmp_path, monkeypatch, mode=mode)
    queue, trades = OrderQueue(tmp_path / "orders.json"), TradeStateStore(tmp_path / "trades.json")
    trades.create("FAKE", mode, trade_id="T", em_modes=["IND_EXIT"], sl_enabled=False)
    trades.record_buy_fill("T", 1000, 10)
    quote = dict(symbol="FAKE", price=9.99, bid=9.99, ask=9.99, timestamp=clock[0], source="WS")
    broker = Broker(quote)
    if unknown:
        def timeout(intent):
            broker.sent.append(intent)
            raise TimeoutError("offline unknown result")
        broker.place_order = timeout
    planner = StrategyOrderPlanner(queue, trades, state)
    portfolio = dict(trade_id="T", position_quantity=1000,
                     position=dict(quantity=1000, avg_price=10, current_price=9.99, em_modes=["IND_EXIT"], sl_enabled=False))
    decision = evaluate(observation)
    plan = planner.plan(decision, execution_mode=mode, execution_style="MARKET", tick=quote,
                        portfolio=portfolio, candle_key="RESTART")
    assert plan.intent and plan.intent.quantity == 1000
    assert not planner.plan(decision, execution_mode=mode, execution_style="MARKET", tick=quote,
                            portfolio=portfolio, candle_key="RESTART").intent
    journal = JSONLineJournal(tmp_path / "events.jsonl")
    execution = ExecutionService(broker, broker, queue, journal, trade_state=trades,
                                 rule_state=state, quote_provider=lambda _: quote,
                                 sell_decision_provider=lambda *_: decision)
    execution.process_due(phase="OPEN", execution_mode=mode)
    assert len(broker.sent) == 1
    if unknown:
        assert queue.list_all()[0].status == "UNKNOWN"
        restarted = ExecutionService(broker, broker, OrderQueue(tmp_path / "orders.json"), journal,
            trade_state=TradeStateStore(tmp_path / "trades.json"), rule_state=RuleStateStore(tmp_path / "rules.json"),
            quote_provider=lambda _: quote)
        restarted.process_due(phase="OPEN", execution_mode=mode)
        assert len(broker.sent) == 1
    else:
        assert trades.get("T").open_quantity == 0 and trades.get("T").sold_quantity == 1000


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("interval", ["1M", "2M", "5M"])
@pytest.mark.parametrize("fault", ["", "MARKED_STALE"])
def test_daemon_passes_recovered_e_observation_to_the_actual_rule(tmp_path, monkeypatch, mode, interval, fault):
    import time
    from dataclasses import replace
    from viking_v2.services import daemon
    from support.tests.signals.test_indicator_startup import _run_two_daemon_cycles

    initialize, actual_rule = RuleStateStore.__init__, StaticRule.evaluate
    seeded = set()

    def initialize_with_previous_above(self, path):
        initialize(self, path)
        if str(path) in seeded:
            return
        seeded.add(str(path))
        raw = self.store.read()
        raw["indicator_streams"] = {f"{mode}|HDB": {
            "session": "2026-10-16", "interval": interval,
            "snapshot": {**marks(10.1, rsi=45), "signal_ready": True},
            "previous_snapshot": marks(10.1, rsi=45), "pending_bucket": 1,
            "pending_close": 100, "updated_at": time.time() - 600,
        }}
        self.store.write(raw)

    def rule_with_existing_e_position(self, context, portfolio):
        if context["symbol"] == "HDB":
            self = StaticRule(replace(self.params, indicator_exit_policy="AUTO"))
            portfolio = {**portfolio, "position": dict(quantity=1000, avg_price=100, current_price=100,
                em_modes=["IND_EXIT"], managed_by_app=True, sl_enabled=False)}
        return actual_rule(self, context, portfolio)

    monkeypatch.setattr(RuleStateStore, "__init__", initialize_with_previous_above)
    monkeypatch.setattr(StaticRule, "evaluate", rule_with_existing_e_position)
    monkeypatch.setattr(daemon, "indicator_snapshot_at_close", lambda *_args: marks(9.9, rsi=45))
    statuses, _ = _run_two_daemon_cycles(monkeypatch, tmp_path, mode=mode, interval=interval, fault=fault)
    decisions = [status["decisions"]["HDB"] for status in statuses
                 if status["daemon_status"] == "RUNNING" and "HDB" in status["decisions"]]
    assert len(decisions) == (1 if fault else 2)
    assert decisions[0]["action"] == "SELL" and decisions[0]["event"] == "INDICATOR_EXIT", (
        decisions[0]["reason"], decisions[0]["details"].get("indicator_exit_observation"),
        decisions[0]["details"].get("indicator_exit_policy"))
    assert decisions[0]["details"]["indicator_exit_recovered"] is True


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_tick_restart_retains_the_exit_condition_while_still_below(tmp_path, mode):
    path = tmp_path / "tick.json"
    RuleStateStore(path).observe_indicators("FAKE", mode, "2026-10-16", marks(10.1))
    state = RuleStateStore(path)
    current = marks(9.9)
    previous = state.observe_indicators("FAKE", mode, "2026-10-16", current)
    decision = evaluate({"current": current, "previous": previous})
    assert decision.action == "SELL" and decision.quantity_fraction == 1
    previous = state.observe_indicators("FAKE", mode, "2026-10-16", current)
    assert evaluate({"current": current, "previous": previous}).action == "SELL"


# e settlement condition
@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("pair", [(3, 6), (3, 5), (2, 4)])
@pytest.mark.parametrize("recovered", [False, True])
def test_e_survives_below_exit_ema_until_sellable_or_recovers(tmp_path, mode, pair, recovered):
    current = {}
    execution, broker, queue, trades, state = service(
        tmp_path, sell_decision_provider=lambda *_: current["decision"],
        quote_provider=lambda _: {"symbol": "FPT", "bid": 9.99, "price": 9.99,
                                  "timestamp": time.time()},
    )
    trades.create("FPT", mode, trade_id="T1", em_modes=["IND_EXIT"], sl_enabled=False)
    trades.record_buy_fill("T1", 200, 10)
    broker.positions = [{"symbol": "FPT", "openQuantity": 200, "tradeQuantity": 0}]
    rule = StaticRule(StaticRuleParameters(
        buy_ema_fast=5, buy_ema_slow=10, sell_ema_fast=pair[0], sell_ema_slow=pair[1],
        sell_signal_use_ema=True, sell_signal_use_rsi=False, indicator_exit_policy="AUTO",
    ))
    planner = StrategyOrderPlanner(queue, trades, state)
    portfolio = {"trade_id": "T1", "position_quantity": 200,
                 "position": {"quantity": 200, "avg_price": 10, "current_price": 9.99,
                              "em_modes": ["IND_EXIT"], "sl_enabled": False}}
    previous = {"sell_ema_fast": 10.1, "sell_ema_slow": 10}
    intent_id = None
    for tick in range(3):
        marks = {"sample_count": 40, "signal_ready": True,
                 "buy_ema_fast": 12, "buy_ema_slow": 11,
                 "buy_ema_slow_period": 10, "sell_ema_fast_period": pair[0],
                 "sell_ema_slow_period": pair[1], "sell_ema_fast": 9.9,
                 "sell_ema_slow": 10, "rsi": 55, "rsi_previous": 50}
        current["decision"] = rule.evaluate(
            {"symbol": "FPT", "signal_mode": "REALTIME", "indicator_snapshot": marks,
             "previous_indicators": previous}, portfolio,
        )
        assert current["decision"].event == "INDICATOR_EXIT"
        planned = planner.plan(current["decision"], execution_mode=mode,
                               execution_style="MARKET", tick={"bid": 9.99},
                               portfolio=portfolio, candle_key=f"tick:{tick}",
                               sell_wait_policy="RECHECK")
        if tick == 0:
            intent_id = planned.intent.id
        else:
            assert planned.intent is None
        execution.process_due(phase="OPEN", execution_mode=mode)
        assert queue.get(intent_id).status == "WAITING_SETTLEMENT"
        assert not broker.sent and len(queue.list_all()) == 1
        previous = marks

    if recovered:
        current["decision"] = rule.evaluate(
            {"symbol": "FPT", "signal_mode": "REALTIME",
             "indicator_snapshot": {**marks, "sell_ema_fast": 10.1},
             "previous_indicators": marks}, portfolio,
        )
        assert current["decision"].action == "WAIT"
    broker.positions[0]["tradeQuantity"] = 200
    execution.process_due(phase="OPEN", execution_mode=mode)
    if recovered:
        assert queue.get(intent_id).status == "CANCELLED" and not broker.sent
    else:
        assert len(broker.sent) == 1
        assert broker.sent[0].quantity == 200
        assert broker.sent[0].reason == "INDICATOR_EXIT"
        execution.process_due(phase="OPEN", execution_mode=mode)
        assert len(broker.sent) == 1


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("fault", ["position_price", "bucket", "ema", "rsi", "history"])
def test_e_data_gaps_keep_one_settlement_request_without_cancel_recreate(tmp_path, mode, fault):
    from viking_v2.backtest.engine import _Pending, _pending_matches_decision

    current = {}
    execution, broker, queue, trades, state = service(
        tmp_path, sell_decision_provider=lambda *_: current.get("decision"),
        quote_provider=lambda _: {"symbol": "FPT", "bid": 9.99, "price": 9.99,
                                  "timestamp": time.time()},
    )
    trades.create("FPT", mode, trade_id="T1", em_modes=["IND_EXIT"], sl_enabled=False)
    trades.record_buy_fill("T1", 200, 10)
    broker.positions = [{"symbol": "FPT", "openQuantity": 200, "tradeQuantity": 0}]
    rule = StaticRule(StaticRuleParameters(
        sell_signal_use_rsi=fault == "rsi", indicator_exit_policy="AUTO"))
    planner = StrategyOrderPlanner(queue, trades, state)

    def sample(unavailable, tick):
        indicators = marks(9.9, rsi=45)
        position = dict(quantity=200, avg_price=10, current_price=9.99,
                        em_modes=["IND_EXIT"], sl_enabled=False,
                        **state.position_metrics("FPT", "T1"))
        if unavailable:
            if fault == "position_price":
                position["analysis_price_available"] = False
            elif fault == "bucket":
                indicators["signal_ready"] = False
            elif fault == "ema":
                indicators["sell_ema_fast"] = None
            elif fault == "rsi":
                indicators["rsi_previous"] = None
            else:
                indicators["sample_count"] = 2
        portfolio = dict(trade_id="T1", position_quantity=200, position=position)
        decision = rule.evaluate(dict(symbol="FPT", signal_mode="REALTIME",
            indicator_snapshot=indicators, previous_indicators=marks(10.1)), portfolio)
        decision.details["trade_id"] = "T1"
        pending = _Pending("SELL", "FPT", "2026-11-09", "INDICATOR_EXIT", trade_id="T1")
        assert _pending_matches_decision(pending, decision) is (None if unavailable else True)
        current["decision"] = {"details": {"position_decisions": {"T1": decision.to_dict()}}}
        if "indicator_exit_state" in decision.details:
            state.save_indicator_exit_state("FPT", "T1", decision.details["indicator_exit_state"])
        plan = planner.plan(decision, execution_mode=mode, execution_style="MARKET",
                            tick={"bid": 9.99}, portfolio=portfolio, candle_key=f"tick:{tick}")
        execution.process_due(phase="OPEN", execution_mode=mode)
        return decision, plan

    _, first = sample(False, 0)
    assert first.intent and queue.get(first.intent.id).status == "WAITING_SETTLEMENT"
    for tick in range(1, 13):
        _, plan = sample(tick % 2 == 1, tick)
        assert plan.intent is None
        assert queue.get(first.intent.id).status == "WAITING_SETTLEMENT"
        assert len(queue.list_all()) == 1 and not broker.sent
        assert state.position_metrics("FPT", "T1")["indicator_exit_state"] == {
            "active": True, "episode": 1, "filled_episode": 0}

    # A restart must preserve both the request identity and the E episode.
    execution, broker, queue, trades, state = service(
        tmp_path, broker=broker, sell_decision_provider=lambda *_: current.get("decision"),
        quote_provider=lambda _: {"symbol": "FPT", "bid": 9.99, "price": 9.99,
                                  "timestamp": time.time()},
    )
    planner = StrategyOrderPlanner(queue, trades, state)
    # Settled stock still cannot be sent while the current evidence is missing.
    broker.positions[0]["tradeQuantity"] = 200
    sample(True, 13)
    assert not broker.sent and queue.get(first.intent.id).status == "WAITING_SETTLEMENT"
    sample(False, 14)
    assert len(queue.list_all()) == 1 and len(broker.sent) == 1
    assert broker.sent[0].id == first.intent.id and broker.sent[0].quantity == 200
    execution.process_due(phase="OPEN", execution_mode=mode)
    assert len(broker.sent) == 1


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("fault", ["position_price", "bucket"])
def test_e_data_gap_during_quote_io_blocks_handoff_without_cancelling(tmp_path, mode, fault):
    from types import SimpleNamespace
    from viking_v2.dashboard.actions import DashboardActionsMixin
    from viking_v2.models import RuntimeConfig

    rule = StaticRule(StaticRuleParameters(sell_signal_use_rsi=False, indicator_exit_policy="AUTO"))
    position = dict(quantity=200, avg_price=10, current_price=9.99,
                    em_modes=["IND_EXIT"], sl_enabled=False)
    context = dict(symbol="FPT", signal_mode="REALTIME", indicator_snapshot=marks(9.9),
                   previous_indicators=marks(10.1))
    current = {}
    app = SimpleNamespace(bridge=SimpleNamespace(
        read_config=lambda: RuntimeConfig([], mode == "PAPER", True),
        read_status=lambda: {"heartbeat_at": time.time(), "decisions_by_mode": {
            mode: {"FPT": current["decision"]}}}))
    execution, broker, queue, trades, state = service(tmp_path,
        sell_decision_provider=lambda symbol, book: DashboardActionsMixin._latest_sell_decision(app, symbol, book))
    trades.create("FPT", mode, trade_id="T1", em_modes=["IND_EXIT"], sl_enabled=False)
    trades.record_buy_fill("T1", 200, 10)
    broker.positions = [{"symbol": "FPT", "openQuantity": 200, "tradeQuantity": 200}]

    def publish(unavailable):
        decision = rule.evaluate(
            {**context, "indicator_snapshot": {**marks(9.9), "signal_ready": not unavailable}}
            if fault == "bucket" else context,
            {"position": {**position, **state.position_metrics("FPT", "T1"),
                          "analysis_price_available": not unavailable if fault == "position_price" else True}})
        decision.details.update(trade_id="T1", execution_mode=mode,
                                updated_at=datetime.now(VN_TZ).isoformat())
        if "indicator_exit_state" in decision.details:
            state.save_indicator_exit_state("FPT", "T1", decision.details["indicator_exit_state"])
        raw = decision.to_dict()
        current["decision"] = {**raw, "details": {**raw["details"], "position_decisions": {"T1": raw}}}
        return decision

    first = StrategyOrderPlanner(queue, trades, state).plan(publish(False), execution_mode=mode,
        execution_style="MARKET", tick={"bid": 9.99},
        portfolio={"trade_id": "T1", "position_quantity": 200}, candle_key="handoff")

    def quote(_):
        publish(True)
        return {"symbol": "FPT", "bid": 9.99, "price": 9.99, "timestamp": time.time()}

    execution.quote_provider = quote
    execution.process_due(phase="OPEN", execution_mode=mode)
    assert queue.get(first.intent.id).status == "PENDING" and not broker.sent
    assert not queue.get(first.intent.id).handed_off_at
    assert state.position_metrics("FPT", "T1")["indicator_exit_state"]["episode"] == 1
    publish(False)
    execution.quote_provider = lambda _: {"symbol": "FPT", "bid": 9.99, "price": 9.99,
                                         "timestamp": time.time()}
    execution.process_due(phase="OPEN", execution_mode=mode)
    assert len(broker.sent) == 1 and broker.sent[0].id == first.intent.id
