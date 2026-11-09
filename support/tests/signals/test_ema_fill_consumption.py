"""Offline accounting tests: pending orders reserve; fills consume retained EMA."""
from copy import deepcopy
from dataclasses import asdict
from datetime import timedelta

import pytest

from support.tests.signals.test_strategy_planner import _planner
from support.tests.signals.test_va_scan_cycle import START, CROSS, BUY, observe, total
from viking_v2.models import BrokerOrderResult, OrderIntent, StrategyDecision
from viking_v2.rules.state import RuleStateStore
from viking_v2.storage import JSONLineJournal
from viking_v2.trading.execution import ExecutionService


def setup(tmp_path, monkeypatch, book, style="LO_LOCAL"):
    monkeypatch.setattr("time.time", lambda: BUY.timestamp())
    planner, queue = _planner(tmp_path)
    row = observe(observe({}, False, START), True, CROSS)
    planner.rule_state.save_session_cross("TEST", book, row)
    decision = StrategyDecision("BUY", "TEST", "BUY_SIGNAL", event="ENTRY_BUY", signal="BUY",
                                details={"ema_cross": row})

    def plan():
        return planner.plan(decision, execution_mode=book, execution_style=style, tick={"ask": 104},
                            portfolio={"order_budget": 25_000_000}, candle_key=row["cross_id"])

    execution = ExecutionService(None, None, queue, JSONLineJournal(tmp_path / "events.jsonl"),
                                 trade_state=planner.trades, rule_state=planner.rule_state)
    return planner, queue, row, plan, execution


def submission(execution, intent, status, *, filled=0, price=104_000, ok=True):
    key = f"submit:{intent.id}"
    payload = {"intent": intent.to_dict(), "submitted": intent.quantity,
               "result": asdict(BrokerOrderResult(ok, status, order_id=intent.id,
                   raw={"price_unit": "VND", "fillQuantity": filled, "averagePrice": price,
                        "leaveQuantity": intent.quantity - filled}))}
    execution.database.put_result(key, payload)
    execution.recover_results()


def reconcile(execution, intent, status, filled):
    key = f"reconcile:{intent.id}:{status}:{filled}"
    payload = {"kind": "reconcile", "intent": intent.to_dict(), "broker": {
        "orderId": intent.id, "orderStatus": status, "symbol": intent.symbol,
        "price_unit": "VND", "quantity": intent.quantity, "fillQuantity": filled,
        "averagePrice": 104_000, "orderType": "LO", "price": 104_000}}
    execution.database.put_result(key, payload)
    execution.recover_results()


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
def test_second_independent_buy_needs_new_cross_and_partial_fills_keep_own_position(tmp_path, monkeypatch, book):
    planner, queue, old_cross, plan, execution = setup(tmp_path, monkeypatch, book)
    first = plan().intent
    submission(execution, first, "FILLED", filled=first.quantity)
    before = planner.trades.get(first.trade_id).to_dict()
    assert plan().reason == "BUY_SIGNAL_ALREADY_PROCESSED"
    row = planner.rule_state.session_cross("TEST", book)
    row = observe(row, False, BUY + timedelta(minutes=1))
    row = observe(row, True, BUY + timedelta(minutes=2))
    assert row["cross_id"] != old_cross["cross_id"]
    planner.rule_state.save_session_cross("TEST", book, row)
    decision = StrategyDecision("BUY", "TEST", "BUY_SIGNAL", signal="BUY", details={"ema_cross": row})
    second = planner.plan(decision, execution_mode=book, execution_style="LO_LOCAL", tick={"ask": 104},
                          portfolio={"order_budget": 25e6, "trade_id": first.trade_id}, candle_key=row["cross_id"]).intent
    assert second and second.trade_id != first.trade_id
    submission(execution, second, "PARTIAL", filled=100)
    reconcile(execution, second, "FILLED", second.quantity)
    assert planner.trades.get(first.trade_id).to_dict() == before
    assert planner.trades.get(second.trade_id).open_quantity == second.quantity
    assert planner.trades.get(second.trade_id).entry_order_ids == [second.id]
    assert len(planner.trades.active_positions("TEST", book)) == 2
    assert RuleStateStore(tmp_path / "rule.json").session_cross("TEST", book)["used"]


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
@pytest.mark.parametrize("terminal", ["CANCELLED", "EXPIRED", "REJECTED"])
@pytest.mark.parametrize("style", ["LO_LOCAL", "MARKET"])
def test_zero_fill_lo_keeps_cross_but_never_reposts_the_same_signal(tmp_path, monkeypatch, book, terminal, style):
    planner, queue, row, plan, execution = setup(tmp_path, monkeypatch, book, style)
    intent = plan().intent
    assert intent and not planner.rule_state.session_cross("TEST", book).get("used")
    assert total(planner.rule_state.session_cross("TEST", book)) == (1, 0)
    submission(execution, intent, "WORKING")
    assert plan().reason == "BUY_ALREADY_PENDING"
    queue._update(intent.id, status="UNKNOWN")
    assert plan().reason == "BUY_ALREADY_PENDING"
    reconcile(execution, intent, terminal, 0)
    assert queue.get(intent.id).status == terminal
    restarted = RuleStateStore(planner.rule_state.store.path)
    assert restarted.session_cross_available("TEST", book, row["cross_id"])
    assert total(restarted.session_cross("TEST", book)) == (1, 0)
    assert plan().reason == "BUY_SIGNAL_ALREADY_PROCESSED"
    assert len(queue.list_all()) == 1
    assert not planner.trades.list_cycles()


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
def test_failed_attempt_survives_restart_pruned_queue_and_history_refresh_but_allows_new_cross(tmp_path, monkeypatch, book):
    planner, queue, row, plan, execution = setup(tmp_path, monkeypatch, book)
    intent = plan().intent
    submission(execution, intent, "REJECTED", ok=False)
    queue.store.write([])  # Finished queue retention must not rearm the old signal.
    planner.rule_state = RuleStateStore(planner.rule_state.store.path)
    planner.rule_state.save_session_cross("TEST", book, deepcopy(row))
    for _ in range(20):
        assert plan().reason == "BUY_SIGNAL_ALREADY_PROCESSED"
    fresh = observe(observe(row, False, BUY + timedelta(seconds=1)), True, BUY + timedelta(seconds=2))
    planner.rule_state.save_session_cross("TEST", book, fresh)
    decision = StrategyDecision("BUY", "TEST", "BUY_SIGNAL", signal="BUY", details={"ema_cross": fresh})
    result = planner.plan(decision, execution_mode=book, execution_style="MARKET", tick={"ask": 104},
                          portfolio={"order_budget": 25e6}, candle_key=fresh["cross_id"])
    assert result.intent and result.intent.id != intent.id
    assert not planner.rule_state.session_cross("TEST", book).get("used")


def test_upgrade_remembers_old_zero_fill_attempt_before_queue_cleanup(tmp_path, monkeypatch):
    planner, queue, row, plan, execution = setup(tmp_path, monkeypatch, "REAL")
    intent = plan().intent
    queue._update(intent.id, status="CANCELLED")
    raw = planner.rule_state.store.read()
    raw.pop("session_buy_attempts", None)  # State written by the old version.
    planner.rule_state.store.write(raw)
    execution.recover_results()
    queue.store.write([])
    assert plan().reason == "BUY_SIGNAL_ALREADY_PROCESSED"
    assert planner.rule_state.session_cross_available("TEST", "REAL", row["cross_id"])


@pytest.mark.parametrize("terminal", ["CANCELLED", "EXPIRED", "FAILED"])
@pytest.mark.parametrize("book", ["REAL", "PAPER"])
def test_locally_dropped_buy_does_not_rearm_the_same_cross(tmp_path, monkeypatch, terminal, book):
    planner, queue, row, plan, _execution = setup(tmp_path, monkeypatch, book)
    intent = plan().intent
    queue._update(intent.id, status=terminal)
    assert plan().reason == "BUY_SIGNAL_ALREADY_PROCESSED"
    assert total(planner.rule_state.session_cross("TEST", book)) == (1, 0)


def test_attempt_claim_rolls_back_with_failed_queue_write_and_is_separate_per_book(tmp_path, monkeypatch):
    planner, queue, row, plan, _execution = setup(tmp_path, monkeypatch, "REAL")
    add = queue.add
    monkeypatch.setattr(queue, "add", lambda *_: (_ for _ in ()).throw(OSError("queue write failed")))
    with pytest.raises(OSError, match="queue write failed"):
        plan()
    monkeypatch.setattr(queue, "add", add)
    assert plan().intent
    planner.rule_state.save_session_cross("TEST", "PAPER", row)
    result = planner.plan(StrategyDecision("BUY", "TEST", "BUY_SIGNAL", signal="BUY", details={"ema_cross": row}),
                          execution_mode="PAPER", execution_style="MARKET", tick={"ask": 104},
                          portfolio={"order_budget": 25e6}, candle_key=row["cross_id"])
    assert result.intent and result.intent.execution_mode == "PAPER"


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
def test_partial_fill_consumes_once_then_further_fills_and_cancel_do_not_reset(tmp_path, monkeypatch, book):
    planner, queue, row, plan, execution = setup(tmp_path, monkeypatch, book)
    intent = plan().intent
    submission(execution, intent, "WORKING")
    reconcile(execution, intent, "PARTIAL", 100)
    used = planner.rule_state.session_cross("TEST", book)
    assert used["used_phase"] == "FILLED" and used["used_order_id"] == intent.id
    assert used["used_side"] == "BUY" and total(used) == (0, 0)
    assert queue.get(intent.id).filled_quantity == 100
    # New observations and restart preserve the reset without blocking the new cross.
    down = observe(used, False, BUY + timedelta(seconds=1))
    fresh = observe(down, True, BUY + timedelta(seconds=2))
    planner.rule_state.save_session_cross("TEST", book, fresh)
    reconcile(execution, intent, "FILLED", intent.quantity)
    reconcile(execution, intent, "FILLED", intent.quantity)
    assert total(planner.rule_state.session_cross("TEST", book)) == (1, 1)
    assert not planner.rule_state.session_cross("TEST", book).get("used")
    assert planner.trades.get(intent.trade_id).entry_quantity == intent.quantity
    assert RuleStateStore(planner.rule_state.store.path).session_cross("TEST", book)["cross_id"] == fresh["cross_id"]


def test_cancel_remainder_of_partial_fill_keeps_consumed_cross(tmp_path, monkeypatch):
    planner, queue, row, plan, execution = setup(tmp_path, monkeypatch, "REAL")
    intent = plan().intent
    submission(execution, intent, "PARTIAL", filled=100)
    reconcile(execution, intent, "CANCELLED", 100)
    assert queue.get(intent.id).filled_quantity == 100
    assert total(planner.rule_state.session_cross("TEST", "REAL")) == (0, 0)
    assert not planner.rule_state.session_cross_available("TEST", "REAL", row["cross_id"])
    assert plan().reason == "BUY_SIGNAL_ALREADY_PROCESSED"


def test_incomplete_fill_price_waits_for_accounting_before_consuming(tmp_path, monkeypatch):
    planner, queue, row, plan, execution = setup(tmp_path, monkeypatch, "REAL")
    intent = plan().intent
    submission(execution, intent, "FILLED", filled=intent.quantity, price=0)
    assert queue.get(intent.id).status == "UNKNOWN"
    assert not planner.rule_state.session_cross("TEST", "REAL").get("used")
    assert plan().reason == "BUY_ALREADY_PENDING"
    reconcile(execution, intent, "FILLED", intent.quantity)
    assert total(planner.rule_state.session_cross("TEST", "REAL")) == (0, 0)
    assert planner.rule_state.session_cross("TEST", "REAL")["used_phase"] == "FILLED"


def test_fill_ledger_failure_rolls_back_queue_and_ema_then_recovers_once(tmp_path, monkeypatch):
    planner, queue, row, plan, execution = setup(tmp_path, monkeypatch, "PAPER")
    intent = plan().intent
    record_fill = planner.trades.record_buy_fill

    def fail(*args, **kwargs):
        raise OSError("simulated ledger failure")

    monkeypatch.setattr(planner.trades, "record_buy_fill", fail)
    with pytest.raises(OSError, match="ledger failure"):
        submission(execution, intent, "FILLED", filled=intent.quantity)
    assert queue.get(intent.id).filled_quantity == 0
    assert total(planner.rule_state.session_cross("TEST", "PAPER")) == (1, 0)
    assert not planner.rule_state.session_cross("TEST", "PAPER").get("used")
    monkeypatch.setattr(planner.trades, "record_buy_fill", record_fill)
    execution.recover_results()
    execution.recover_results()
    assert planner.trades.get(intent.trade_id).entry_quantity == intent.quantity
    assert total(planner.rule_state.session_cross("TEST", "PAPER")) == (0, 0)


def test_actual_sell_resets_current_scan_but_cancelled_zero_fill_sell_does_not(tmp_path, monkeypatch):
    planner, queue, row, plan, execution = setup(tmp_path, monkeypatch, "PAPER")
    buy = plan().intent
    submission(execution, buy, "FILLED", filled=buy.quantity)
    used = planner.rule_state.session_cross("TEST", "PAPER")
    fresh = observe(observe(used, False, BUY + timedelta(seconds=1)), True, BUY + timedelta(seconds=2))
    planner.rule_state.save_session_cross("TEST", "PAPER", fresh)
    sell = queue.add(OrderIntent.create("TEST", "SELL", buy.quantity, "LO", limit_price=104,
                                       execution_mode="PAPER", trade_id=buy.trade_id))
    submission(execution, sell, "CANCELLED")
    assert total(planner.rule_state.session_cross("TEST", "PAPER")) == (1, 1)
    sell = queue.add(OrderIntent.create("TEST", "SELL", buy.quantity, "LO", limit_price=104,
                                       execution_mode="PAPER", trade_id=buy.trade_id))
    submission(execution, sell, "FILLED", filled=sell.quantity)
    closed = planner.rule_state.session_cross("TEST", "PAPER")
    assert closed["used_side"] == "SELL" and total(closed) == (0, 0)
    assert planner.trades.get(buy.trade_id).status == "CLOSED"
    assert not planner.rule_state.session_cross_available("TEST", "PAPER", fresh["cross_id"])


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
@pytest.mark.parametrize("reason", ["NORMAL_PROTECTION", "INDICATOR_EXIT", "MANUAL"])
@pytest.mark.parametrize("cancel_remainder", [False, True])
def test_only_last_shares_sold_consume_ema_not_partial_sales_or_first_sell_fill(
    tmp_path, monkeypatch, book, reason, cancel_remainder,
):
    planner, queue, _row, plan, execution = setup(tmp_path, monkeypatch, book)
    buy = plan().intent
    queue._update(buy.id, quantity=400, remaining_quantity=400)
    buy = queue.get(buy.id)
    submission(execution, buy, "FILLED", filled=buy.quantity)
    used = planner.rule_state.session_cross("TEST", book)
    fresh = observe(observe(used, False, BUY + timedelta(seconds=1)), True, BUY + timedelta(seconds=2))
    planner.rule_state.save_session_cross("TEST", book, fresh)
    source = "MANUAL" if reason == "MANUAL" else "EM"
    sale = queue.add(OrderIntent.create("TEST", "SELL", buy.quantity if cancel_remainder else 100,
        "LO", limit_price=104, execution_mode=book, source=source, reason=reason, trade_id=buy.trade_id))
    submission(execution, sale, "PARTIAL" if cancel_remainder else "FILLED", filled=100)
    if cancel_remainder:
        reconcile(execution, sale, "CANCELLED", 100)
    retained = planner.rule_state.session_cross("TEST", book)
    assert retained["cross_id"] == fresh["cross_id"] and not retained["used"]
    assert total(retained) == (1, 1)
    assert planner.trades.get(buy.trade_id).open_quantity == buy.quantity - 100
    assert not RuleStateStore(planner.rule_state.store.path).session_cross("TEST", book)["used"]

    rest = queue.add(OrderIntent.create("TEST", "SELL", buy.quantity - 100, "LO", limit_price=104,
        execution_mode=book, source=source, reason=reason, trade_id=buy.trade_id))
    submission(execution, rest, "PARTIAL", filled=100)
    assert not planner.rule_state.session_cross("TEST", book)["used"]
    reconcile(execution, rest, "FILLED", rest.quantity)
    closed = planner.rule_state.session_cross("TEST", book)
    assert closed["used"] and closed["used_side"] == "SELL" and closed["used_order_id"] == rest.id
    assert total(closed) == (0, 0) and planner.trades.get(buy.trade_id).open_quantity == 0
    reconcile(execution, rest, "FILLED", rest.quantity)
    assert planner.rule_state.session_cross("TEST", book) == closed


@pytest.mark.parametrize("status", ["WORKING", "UNKNOWN", "CANCELLED"])
def test_old_queue_time_claim_released_only_for_matching_zero_fill_order(tmp_path, monkeypatch, status):
    planner, queue, row, plan, execution = setup(tmp_path, monkeypatch, "REAL")
    intent = plan().intent
    state = planner.rule_state
    state.claim_session_cross("TEST", "REAL", row["cross_id"], order_id=intent.id)
    raw = state.store.read()
    raw["session_crosses"]["REAL|TEST"].pop("used_phase")
    raw["session_cross_used"]["REAL|TEST"]["last_claim"].pop("used_phase")
    raw["session_cross_used"]["REAL|TEST"].pop("filled_order_ids")
    state.store.write(raw)
    stale = deepcopy(state.session_cross("TEST", "REAL"))
    queue._update(intent.id, status=status)
    execution.recover_results()
    kept = state.save_session_cross("TEST", "REAL", stale)
    assert not kept["used"] and kept["state"] == "SESSION_ACTIVE"
    assert total(kept) == (1, 0)
    assert state.session_cross_available("TEST", "REAL", row["cross_id"])
    if status == "CANCELLED":
        assert plan().reason == "BUY_SIGNAL_ALREADY_PROCESSED"
    else:
        assert plan().reason == "BUY_ALREADY_PENDING"


@pytest.mark.parametrize("legacy", ["NO_ORDER_ID", "MISSING_ORDER", "WRONG_WATCH", "FILLED", "STALE_RESET"])
def test_legacy_repair_uses_exact_evidence_and_never_restores_the_invalid_reset(tmp_path, monkeypatch, legacy):
    planner, queue, row, plan, execution = setup(tmp_path, monkeypatch, "REAL")
    intent = plan().intent
    state = planner.rule_state
    state.claim_session_cross("TEST", "REAL", row["cross_id"], order_id=intent.id)
    raw = state.store.read()
    old = raw["session_crosses"]["REAL|TEST"]
    used = raw["session_cross_used"]["REAL|TEST"]
    old.pop("used_phase")
    used["last_claim"].pop("used_phase")
    used.pop("filled_order_ids")
    if legacy == "NO_ORDER_ID":
        used.pop("last_claim")  # The VM's 768984c format.
        old.pop("used_order_id")
    state.store.write(raw)
    if legacy == "MISSING_ORDER":
        queue.store.write([])
    elif legacy == "WRONG_WATCH":
        details = deepcopy(intent.details)
        details["session_ema_cross"]["watch_id"] = "OTHER"
        queue._update(intent.id, details=details)
    elif legacy == "FILLED":
        queue._update(intent.id, filled_quantity=100, remaining_quantity=intent.quantity - 100)
    elif legacy == "STALE_RESET":
        fresh = observe(observe(old, False, BUY + timedelta(seconds=1)), True, BUY + timedelta(seconds=2))
        state.save_session_cross("TEST", "REAL", fresh)
        stale = deepcopy(fresh)
    execution.recover_results()
    current = state.session_cross("TEST", "REAL")
    if legacy in {"MISSING_ORDER", "WRONG_WATCH", "FILLED"}:
        assert current["used"] and not state.session_cross_available("TEST", "REAL", row["cross_id"])
    else:
        assert not current.get("used") and not current.get("va_count_reset")
        if legacy == "STALE_RESET":
            current = state.save_session_cross("TEST", "REAL", stale)
            assert current["cross_id"] == fresh["cross_id"] and not current.get("va_count_reset")
            assert total(current) == (2, 1)
        else:
            assert current["cross_id"] == row["cross_id"] and total(current) == (1, 0)


def test_fill_from_removed_watch_cannot_consume_new_admission(tmp_path, monkeypatch):
    planner, queue, row, plan, execution = setup(tmp_path, monkeypatch, "REAL")
    intent = plan().intent
    state = planner.rule_state
    state.sync_ema_watchlist([], "REAL", now=BUY)
    state.sync_ema_watchlist(["TEST"], "REAL", now=BUY)
    new = observe(observe(state.session_cross("TEST", "REAL"), False, BUY), True, BUY + timedelta(seconds=1))
    state.save_session_cross("TEST", "REAL", new)
    submission(execution, intent, "FILLED", filled=intent.quantity)
    assert not state.session_cross("TEST", "REAL").get("used")
    assert state.session_cross("TEST", "REAL")["cross_id"] == new["cross_id"]
