"""Cross-check preview and order capital with isolated account state only."""
import pytest

from support.tests.portfolio.test_manual_priority_capital import app_at
from support.tests.signals.test_indicator_startup import _run_two_daemon_cycles
from viking_v2 import config
from viking_v2.models import OrderIntent
from viking_v2.trading.portfolio import PortfolioContextBuilder, size_buy_order


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("accepted", [False, True])
def test_local_pending_cash_is_reserved_without_priority_and_not_deducted_twice(tmp_path, mode, accepted):
    app = app_at(tmp_path, mode=mode)
    order = app.queue.add(OrderIntent.create("CTS", "BUY", 700, "LO", limit_price=10,
                                            execution_mode=mode, source="BOT"))
    cash = 10_000_000
    if accepted:
        app.queue._update(order.id, status="WORKING", broker_order_id="OFFLINE", handed_off_at=1)
        cash -= 7_007_000
    checks = PortfolioContextBuilder(app.queue, app.trade_state, app.rule_state, lambda: .001).build(
        "HDB", execution_mode=mode, balance={"equity": 50_000_000, "availableCash": cash},
        positions=[], tick={"ask": 10}, exposure=1, max_positions=4,
        priority_symbols=[], no_compound_enabled=False, budget_only=True,
    )
    assert checks["pending_buy_cash"] == pytest.approx(0 if accepted else 7_007_000)
    assert checks["order_budget"] * 1.001 == pytest.approx(2_993_000)
    assert checks["minimum_order_room"] == pytest.approx(checks["order_budget"])
    assert size_buy_order(budget_vnd=checks["order_budget"], price_board=10).quantity == 200


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_bot_recheck_and_ticket_use_the_same_book_fee_at_a_round_lot_boundary(tmp_path, mode):
    app = app_at(tmp_path, mode=mode)
    app._fee_rates = {("HDB", "BUY"): .0012}
    app.settings.rule_parameters["max_positions"] = 4
    app.snapshots[mode] = ({"equity": 60_000_000, "availableCash": 60_000_000}, [], [])
    tick = dict(symbol="HDB", ask=49.95, ceiling_price=49.95)
    preview = app._preview_entry_checks("HDB", {"ticks": {"HDB": tick}})
    recheck = app._build_entry_limits("HDB", mode, tick, *app.snapshots[mode][:2], 1)
    assert recheck["buy_fee_rate"] == preview["buy_fee_rate"]
    assert recheck["order_budget"] == pytest.approx(preview["order_budget"])
    quantity = size_buy_order(budget_vnd=recheck["order_budget"], price_board=49.95).quantity
    assert quantity == (200 if mode == "REAL" else 300)
    assert not app.queue.list_all() and not app.trade_state.list_cycles()


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_daemon_uses_each_symbols_broker_fee_and_keeps_paper_independent(tmp_path, monkeypatch, mode):
    rates = {"MSN": .00045, "CTS": 0, "HDB": .0012, "IDC": .0008}
    observed = []
    original = PortfolioContextBuilder.build

    def capture(builder, symbol, **kwargs):
        checks = original(builder, symbol, **kwargs)
        observed.append((symbol, checks["buy_fee_rate"]))
        return checks

    monkeypatch.setattr(PortfolioContextBuilder, "build", capture)
    statuses, _bridge = _run_two_daemon_cycles(monkeypatch, tmp_path, mode=mode, fee_rates=rates)
    assert len(observed) == 8
    for symbol, rate in observed:
        expected = rates[symbol] if mode == "REAL" else config.PAPER_BUY_FEE_RATE
        assert rate == expected
    assert all(not status["error"] for status in statuses)
