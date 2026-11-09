"""VA observes from admission and resets its displayed cycle only with an actual fill."""
from copy import deepcopy
from datetime import datetime, timedelta

import pytest

from support.tests.signals.test_session_ema_cross import daily_bars, parameters, portfolio, rule_context
from support.tests.signals.test_strategy_planner import _planner
from viking_v2.dashboard.ema_history import view_counts
from viking_v2.rules.business import StaticRule
from viking_v2.rules.ema_memory import advance_memory, consume_cross, memory_caption, memory_fields, memory_hint
from viking_v2.rules.state import RuleStateStore
from viking_v2.trading.market import VN_TZ

START = datetime(2026, 10, 10, 9, tzinfo=VN_TZ)
CROSS = START.replace(day=13, hour=10)
BUY = START.replace(day=16, hour=14)


def marks(above=True, *, rsi=55):
    return {"buy_ema_fast": 101 if above else 99, "buy_ema_slow": 100,
            "buy_ema_fast_period": 3, "buy_ema_slow_period": 6,
            "rsi": rsi, "rsi_previous": 50, "rsi_period": 14, "signal_ready": True}


def observe(row, above, at, *, mode="VA"):
    return advance_memory(row, marks(above), now=at, pair="3/6", mode=mode, sessions=3, exchange="HOSE")


def total(row):
    counts = view_counts(row, now=BUY, prior_sessions=0, holidays=[])
    return counts["up"], counts["down"]


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
def test_day10_scan_day13_cross_waits_for_rsi_until_day16_without_a_second_cross(tmp_path, monkeypatch, book):
    monkeypatch.setattr("time.time", lambda: BUY.timestamp())
    planner, queue = _planner(tmp_path)
    state = planner.rule_state
    rule = StaticRule(parameters())
    row = observe({}, False, START)
    assert row["state"] == "WAIT_UP" and total(row) == (0, 0)
    row = observe(row, True, CROSS)
    identity = row["cross_id"]
    for day in (13, 14, 15, 16):
        at = BUY.replace(day=day)
        row = observe(row, True, at)
        state.save_session_cross("TEST", book, row)
        current = marks(rsi=49 if day < 16 else 55)
        decision = rule.evaluate(rule_context(daily_bars(at), current, row), portfolio())
        assert row["cross_id"] == identity and row["state"] == "SESSION_ACTIVE"
        assert row["expires_at"] == 0 and total(row) == (1, 0)
        if day < 16:
            assert decision.action == "WAIT" and not row.get("used")
        else:
            assert decision.action == "BUY"
    intent = planner.plan(decision, execution_mode=book, execution_style="MARKET", tick={"ask": 104},
                          portfolio=portfolio(), candle_key=identity).intent
    assert intent and queue.get(intent.id)
    queued = state.session_cross("TEST", book)
    assert not queued.get("used") and total(queued) == (1, 0)
    from viking_v2.models import BrokerOrderResult
    from viking_v2.storage import JSONLineJournal
    from viking_v2.trading.execution import ExecutionService
    execution = ExecutionService(None, None, queue, JSONLineJournal(tmp_path / "events.jsonl"),
                                 trade_state=planner.trades, rule_state=state)
    from dataclasses import asdict
    payload = {"intent": intent.to_dict(), "submitted": intent.quantity,
               "result": asdict(BrokerOrderResult(True, "FILLED", order_id="FAKE",
                   raw={"fillQuantity": intent.quantity, "averagePrice": 104_000, "price_unit": "VND"}))}
    execution.database.put_result("fill", payload)
    execution.recover_results()
    used = state.session_cross("TEST", book)
    assert used["state"] == "SESSION_USED" and used["used_order_id"] == intent.id
    assert used["used_at"] == BUY.isoformat() and total(used) == (0, 0)
    assert used["up_count"] == 1  # Lifetime audit is separate from the reset VA counter.
    assert "↑0 ↓0" in memory_caption(used) and intent.id[:8] in memory_hint(used)
    # A stale pre-approval observation must not erase the reset/order evidence.
    assert total(state.save_session_cross("TEST", book, row)) == (0, 0)
    restarted = RuleStateStore(state.store.path)
    assert total(restarted.session_cross("TEST", book)) == (0, 0)


def test_starting_above_needs_down_then_up_and_each_post_buy_cross_belongs_to_the_new_scan():
    row = observe({}, True, START)
    assert row["state"] == "WAIT_DOWN" and total(row) == (0, 0)
    row = observe(row, False, CROSS)
    assert row["state"] == "WAIT_UP" and total(row) == (0, 1)
    row = observe(row, True, CROSS + timedelta(seconds=1))
    assert row["state"] == "SESSION_ACTIVE" and total(row) == (1, 1)
    before = deepcopy(row)
    used = consume_cross(row, now=BUY, order_id="BUY1")
    assert row == before and total(used) == (0, 0)
    later = observe(used, True, BUY + timedelta(days=3))
    assert later["state"] == "SESSION_USED" and total(later) == (0, 0)
    down = observe(later, False, BUY + timedelta(days=3, seconds=1))
    assert total(down) == (0, 1) and down["state"] == "WAIT_UP"
    fresh = observe(down, True, BUY + timedelta(days=3, seconds=2))
    assert fresh["state"] == "SESSION_ACTIVE" and total(fresh) == (1, 1)
    assert fresh["cross_id"] != used["cross_id"] and not fresh.get("used_order_id")


def test_no_capital_and_queue_write_failure_never_reset_or_consume_the_scan(tmp_path, monkeypatch):
    monkeypatch.setattr("time.time", lambda: BUY.timestamp())
    planner, queue = _planner(tmp_path)
    row = observe(observe({}, False, START), True, CROSS)
    planner.rule_state.save_session_cross("TEST", "REAL", row)
    context = rule_context(daily_bars(BUY), marks(), row)
    rule = StaticRule(parameters())
    waiting = rule.evaluate(context, portfolio(available_capital=0))
    assert waiting.action == "WAIT" and waiting.reason == "NO_AVAILABLE_CAPITAL"
    assert total(planner.rule_state.session_cross("TEST", "REAL")) == (1, 0)
    decision = rule.evaluate(context, portfolio())
    def fail(_):
        raise OSError("offline simulated storage failure")
    monkeypatch.setattr(queue, "add", fail)
    with pytest.raises(OSError):
        planner.plan(decision, execution_mode="REAL", execution_style="MARKET", tick={"ask": 104},
                     portfolio=portfolio(), candle_key=row["cross_id"])
    retained = planner.rule_state.session_cross("TEST", "REAL")
    assert not retained.get("used") and not retained.get("va_count_reset") and total(retained) == (1, 0)


def test_book_isolation_and_session_mode_do_not_reset_the_va_scan(tmp_path, monkeypatch):
    monkeypatch.setattr("time.time", lambda: BUY.timestamp())
    planner, _ = _planner(tmp_path)
    row = observe(observe({}, False, START), True, CROSS)
    for book in ("REAL", "PAPER"):
        planner.rule_state.save_session_cross("TEST", book, row)
    assert planner.rule_state.claim_session_cross("TEST", "REAL", row["cross_id"], order_id="R1")
    assert total(planner.rule_state.session_cross("TEST", "REAL")) == (0, 0)
    assert total(planner.rule_state.session_cross("TEST", "PAPER")) == (1, 0)
    session = observe(observe({}, False, START, mode="SESSIONS"), True, CROSS, mode="SESSIONS")
    used = consume_cross(session, now=BUY)
    assert "va_count_reset" not in used and used["expires_at"] == session["expires_at"]


def test_legacy_consumed_cycle_is_unknown_instead_of_showing_lifetime_crosses_as_unused():
    row = observe(observe({}, False, START), True, CROSS)
    row.update(used=True, state="SESSION_USED", up_count=19, down_count=18)
    before = deepcopy(row)
    assert total(row) == (None, None)
    assert "↑— ↓—" in memory_caption(row) and "Chưa lưu mốc reset" in memory_hint(row)
    assert memory_fields(row)["ema_memory_up_count"] == "" and row == before


def test_native_preview_has_the_same_active_used_and_reset_state(ui_root, monkeypatch):
    import customtkinter as ctk
    from viking_v2.config import AppSettings
    from viking_v2.dashboard.panels import DashboardPanelsMixin
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: BUY)
    top = ctk.CTkToplevel(ui_root)
    view = DashboardPanelsMixin()
    view.settings = AppSettings()
    view._build_order_preview_tab(top)
    row = observe(observe({}, False, START), True, CROSS)
    try:
        view._render_ema_cross_preview({"ema_cross": row})
        assert view.preview_rule_cross_counts.cget("text") == "0 CP · 0 LẦN CẮT"
        assert view.preview_rule_cross_scope.cget("text") == "14–16/10 · TỪ 10/10"
        view.preview_ema_view_swap.invoke()
        assert view.preview_rule_cross_counts.cget("text") == "0 CP · 1 LẦN CẮT"
        assert view.preview_ema_entry_gate._viking_full_gate_text == "EMA CẮT: ĐẠT"
        used = consume_cross(row, now=BUY, order_id="APPROVED-BUY")
        before = deepcopy(used)
        view._render_ema_cross_preview({"ema_cross": used})
        assert view.preview_rule_cross_counts.cget("text") == "0 CP · 1 LẦN CẮT"
        assert view.preview_ema_entry_gate._viking_full_gate_text == "EMA CẮT: ĐÃ MUA"
        assert "BUY #APPROVED" in view._ema_entry_gate_hint() and used == before
        legacy = {**row, "used": True}
        view._render_ema_cross_preview({"ema_cross": legacy})
        assert view.preview_rule_cross_counts.cget("text") == "0 CP · 1 LẦN CẮT"
        assert "Bản ghi cũ chưa lưu ID/giờ BUY" in view._ema_entry_gate_hint()
    finally:
        top.destroy()
