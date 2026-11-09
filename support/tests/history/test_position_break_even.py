"""Related regression cases; fixtures and assertions are preserved."""
from copy import deepcopy
import pytest
from support.tests.ui.test_demo_order_display import table_subject
from support.tests.ui.test_running_position_display import quote
from viking_v2 import config
from viking_v2.models import TradeCycle
from types import SimpleNamespace
from support.tests.telegram.test_telegram_buy_lost import subject
from support.tests.protection.test_protect_notifications import event
from viking_v2.dashboard.position_status import preview_position_status
from viking_v2.models import OrderIntent
from viking_v2.services.position_break_even import position_break_even, break_even_caption
from viking_v2.services.position_notifications import position_notice_context, position_notice_lines


# hdb entry pnl costs
@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("unit", ["VND", "BOARD"])
def test_hdb_at_entry_is_zero_gross_but_negative_until_reported_break_even(ui_root, mode, unit):
    # Chosen only to reproduce -28,023 mathematically, not asserted as the
    # breakEvenPrice that DNSE returned for the original screenshot.
    factor = 1000 if unit == "VND" else 1
    cycle = TradeCycle("P1C-8", "HDB", execution_mode=mode)
    cycle.record_buy_fill(200, 22.75, fee=5460)
    row = dict(symbol="HDB", tradeId=cycle.id, openQuantity=200, tradeQuantity=200,
               costPrice=22.75 * factor, marketPrice=22.35 * factor,
               breakEvenPrice=22.890115 * factor, price_unit=unit)
    app, tree = table_subject(ui_root, mode, positions=[row], cycles=[cycle])
    app._cached_fee_rate = lambda *_: .0012
    before = deepcopy((row, cycle.to_dict()))
    try:
        app._render_tables({"ticks": {"HDB": quote(22.75)}})
        iid, = tree.get_children()
        assert tree.set(iid, "PnL_MAE_MFE").splitlines()[0] == "PnL GIỮ ▼-28,023đ (-0.62%) · SAU PHÍ"
        hint = tree._viking_row_hints[iid]["PnL_MAE_MFE"]
        assert "(22,750 − 22,750) × 200 CP = +0đ" in hint
        assert "22,890.115đ/CP" in hint and "+28,023đ" in hint
        assert "(WS)" in hint and "Không trừ phí lần nữa" in hint
        # Different provisional rates must change only the cost estimate;
        # the broker's all-in cost basis must not be charged again.
        app._cached_fee_rate = lambda *_: .009
        app._render_tables({"ticks": {"HDB": quote(22.75)}})
        assert "-28,023đ" in tree.set(iid, "PnL_MAE_MFE")
        app._render_tables({"ticks": {"HDB": quote(22.890115)}})
        assert "+0đ (+0.00%) · SAU PHÍ" in tree.set(iid, "PnL_MAE_MFE")
        assert tree.item(iid, "tags") == ("position_flat",)
        assert (row, cycle.to_dict()) == before
    finally:
        tree.destroy()


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_hdb_without_break_even_reports_zero_before_fees_at_entry(ui_root, mode):
    cycle = TradeCycle("P1C-8-GROSS", "HDB", execution_mode=mode)
    cycle.record_buy_fill(200, 22.75, fee=5460)
    row = dict(symbol="HDB", tradeId=cycle.id, openQuantity=200, tradeQuantity=200,
               costPrice=22750, marketPrice=22350, price_unit="VND")
    app, tree = table_subject(ui_root, mode, positions=[row], cycles=[cycle])
    before = deepcopy((row, cycle.to_dict()))
    try:
        app._render_tables({"ticks": {"HDB": quote(22.75)}})
        iid, = tree.get_children()
        assert "+0đ (+0.00%) · TRƯỚC PHÍ" in tree.set(iid, "PnL_MAE_MFE")
        assert "chưa phải PnL sau phí DNSE" in tree._viking_row_hints[iid]["PnL_MAE_MFE"]
        assert (row, cycle.to_dict()) == before
    finally:
        tree.destroy()


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("commission", [.0012, 0.0, None])
def test_sale_estimate_includes_commission_and_tax_once_without_changing_pnl(ui_root, monkeypatch, mode, commission):
    monkeypatch.setattr(config, "DEFAULT_SELL_TAX_PCT", .1)
    monkeypatch.setattr(config, "PAPER_SELL_TAX_RATE", .001)
    monkeypatch.setattr(config, "PAPER_SELL_FEE_RATE", commission or 0)
    # A partial exit must not contribute its old PnL or cost again to the
    # current 200 shares. Actual ledger fees are independent of the estimate.
    cycle = TradeCycle("P1C-8-PARTIAL", "HDB", execution_mode=mode)
    cycle.record_buy_fill(400, 22.75, fee=10920)
    cycle.record_sell_fill(200, 23.0, fee=5520)
    row = dict(symbol="HDB", tradeId=cycle.id, openQuantity=200, tradeQuantity=200,
               costPrice=22750, marketPrice=22750, breakEvenPrice=22800, price_unit="VND")
    app, tree = table_subject(ui_root, mode, positions=[row], cycles=[cycle])
    app._cached_fee_rate = lambda *_: commission
    before = deepcopy((row, cycle.to_dict()))
    try:
        app._render_tables({"ticks": {"HDB": quote(22.75)}})
        iid, = tree.get_children()
        costs = tree.set(iid, "CostInfo")
        hint = tree._viking_row_hints[iid]["CostInfo"]
        assert "200 CP × 22,750 = 4,550,000đ" in hint
        assert "Thuế bán dự kiến 0.1%: 4,550đ" in hint
        assert "mặc định nội bộ, chưa phải thực thu" in hint
        if mode == "REAL" and commission is None:
            assert "BÁN DỰ KIẾN THIẾU PHÍ SUẤT" in costs
            assert "chưa xác định tổng chi phí bán" in hint
            assert "Tổng bán dự kiến:" not in hint
        elif commission:
            assert "BÁN DỰ KIẾN ~10.0K" in costs
            assert "Phí môi giới bán dự kiến 0.12%: 5,460đ" in hint
            assert "Tổng bán dự kiến: 10,010đ" in hint
        else:
            assert "BÁN DỰ KIẾN ~4.5K" in costs
            assert "Phí môi giới bán dự kiến 0%: 0đ" in hint
            assert "Tổng bán dự kiến: 4,550đ" in hint
        assert "-10,000đ (-0.22%) · SAU PHÍ" in tree.set(iid, "PnL_MAE_MFE")
        assert "ĐÃ GHI 16.4K" in costs  # Entire historical cycle, clearly separate.
        assert (row, cycle.to_dict()) == before
    finally:
        tree.destroy()


# position break even
@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("unit,value", [("VND", 22720), ("BOARD", 22.72)])
def test_reported_break_even_obeys_units_and_never_replaces_cost(mode, unit, value):
    row = {"breakEvenPrice": value, "price_unit": unit, "costPrice": 22650}
    before = deepcopy(row)
    result = position_break_even(row, mode)
    assert result["price"] == pytest.approx(22.72)
    assert break_even_caption(result, mode) == "HÒA VỐN 22,720đ"
    assert row == before


@pytest.mark.parametrize("raw", [None, "", 0, -1, True, False, "bad", "nan", "inf", float("nan")])
def test_missing_break_even_is_not_cost_price_or_a_fee_guess(raw):
    row = {"breakEvenPrice": raw, "costPrice": 22650, "buyFee": 19977, "price_unit": "VND"}
    assert position_break_even(row)["price"] is None
    assert break_even_caption(position_break_even(row)) == "HÒA VỐN CHỜ DNSE"
    assert break_even_caption(position_break_even(row, "PAPER"), "PAPER") == "HÒA VỐN CHỜ DỮ LIỆU"


@pytest.mark.parametrize("pending", [False, True])
def test_ui_first_status_line_and_preview_share_broker_break_even_without_changing_ledger(ui_root, pending):
    cycle = TradeCycle("HDB-TRADE", "HDB", execution_mode="REAL", loan_package_id="OWN")
    cycle.record_buy_fill(600, 22.65)
    cycle.record_sell_fill(200, 23.15)
    row = dict(symbol="HDB", tradeId=cycle.id, openQuantity=400, tradeQuantity=400,
               costPrice=22650, marketPrice=22150, breakEvenPrice=22720,
               price_unit="VND", loanPackageId="OWN")
    orders = [OrderIntent("SELL", "HDB", "SELL", 400, "MARKET", execution_mode="REAL",
                          action="CLOSE", status="PARTIAL", filled_quantity=100, trade_id=cycle.id)] if pending else []
    app, tree = table_subject(ui_root, positions=[row], cycles=[cycle], items=orders)
    app.mode = SimpleNamespace(get=lambda: "REAL")
    app.trade_state.active_for = lambda *_: cycle
    app.trade_state.get = lambda trade_id: cycle if trade_id == cycle.id else None
    before = cycle.to_dict(), deepcopy(row)
    try:
        app._render_tables({})
        iid, = tree.get_children()
        tree.selection_set(iid)
        text = tree.set(iid, "Status")
        assert text.splitlines()[0].startswith("BÁN ĐƯỢC 400 CP · HÒA VỐN 22,720đ")
        assert len(text.splitlines()) == 3
        assert "-228,000đ (-2.52%) · SAU PHÍ" in tree.set(iid, "PnL_MAE_MFE")
        preview, _ = preview_position_status(app, "HDB", {})
        assert preview.splitlines()[0] == text.splitlines()[0]
        assert (cycle.to_dict(), row) == before
        row["breakEvenPrice"] = 22730
        app._render_tables({})
        assert "HÒA VỐN 22,730đ" in tree.set(iid, "Status").splitlines()[0]
        assert tree.selection() == (iid,) and cycle.to_dict() == before[0]
        assert "-232,000đ" in tree.set(iid, "PnL_MAE_MFE")
    finally:
        tree.destroy()


def test_telegram_context_reads_correct_loan_package_and_does_not_merge_deals():
    cycle = TradeCycle("T", "HDB", execution_mode="REAL", loan_package_id="OWN",
                       entry_quantity=400, open_quantity=400, avg_entry_price=22.65)
    positions = [dict(symbol="HDB", openQuantity=400, tradeQuantity=400, loanPackageId=package,
                      breakEvenPrice=price, price_unit="VND")
                 for package, price in [("OTHER", 99800), ("OWN", 22720)]]
    context = position_notice_context("HDB", "REAL", cycles=[cycle], positions=positions)
    assert context["break_even"]["price"] == 22.72
    assert "HÒA VỐN 22,720đ" in position_notice_lines(context)[0]
    context = position_notice_context("HDB", "REAL", positions=positions)
    assert "HÒA VỐN THEO DEAL" in position_notice_lines(context)[0]


def test_real_telegram_delivery_carries_broker_break_even_in_existing_alert(subject):
    app, client = subject
    row = dict(symbol="HDB", openQuantity=400, tradeQuantity=400, breakEvenPrice=22720, price_unit="VND")
    app.snapshots = {"REAL": ({}, [row], [])}
    before = deepcopy(row)
    app._notify_rule_signal("HDB", event(), {"price": 22.5}, execution_mode="REAL")
    text, = client.sent
    assert "Giá 22,500đ ≤ 23,226đ" in text
    assert "DYNAMIC ALERT" in text and "SELL" not in text and row == before
    assert app._technical_position_context("HDB", "REAL")["break_even"]["price"] == 22.72


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("unit,raw", [("VND", 22739.9125), ("BOARD", 22.7399125)])
def test_remaining_pnl_uses_full_precision_break_even_and_fresh_mark_only(ui_root, mode, unit, raw):
    # Synthetic full-precision input, not a claim about the user's API payload.
    cycle = TradeCycle("T", "HDB", execution_mode=mode)
    cycle.record_buy_fill(600, 22.65, fee=19977)
    cycle.record_sell_fill(200, 23.15, fee=11496)
    factor = 1000 if unit == "VND" else 1
    row = dict(symbol="HDB", tradeId=cycle.id, openQuantity=400, tradeQuantity=400,
               costPrice=22.65 * factor, marketPrice=22.3 * factor,
               breakEvenPrice=raw, price_unit=unit)
    metrics = dict(current_net_pnl=999999, price_history_verified=True,
                   market_data_policy="G1_MATCH_V1", mae_pct=(22.1 / 22.65 - 1) * 100,
                   mfe_pct=(23.45 / 22.65 - 1) * 100)
    app, tree = table_subject(ui_root, mode, positions=[row], cycles=[cycle])
    app.rule_state = SimpleNamespace(position_metrics=lambda *_: metrics)
    before = cycle.to_dict(), deepcopy(row), deepcopy(metrics)
    try:
        app._render_tables({"ticks": {"HDB": quote(22.15)}})
        iid, = tree.get_children()
        cell = tree.set(iid, "PnL_MAE_MFE")
        assert cell.splitlines()[0] == "PnL GIỮ ▼-235,965đ (-2.60%) · SAU PHÍ"
        assert "HÒA VỐN 22,740đ" in tree.set(iid, "Status")
        assert "MAE GIÁ -2.43% · 22,100 · QĐ -220,000đ" in cell
        assert "MFE GIÁ +3.53% · 23,450 · QĐ +320,000đ" in cell
        hint = tree._viking_row_hints[iid]["PnL_MAE_MFE"]
        assert "22,739.9125đ/CP" in hint and "= -200,000đ" in hint
        assert "+35,965đ" in hint and "không phải tỷ lệ DNSE trả về" in hint
        assert "PNL CHỐT trong LỊCH SỬ" in hint
        assert tree.item(iid, "tags") == ("position_loss",)
        # Price can change without a fresh account snapshot; broker's old mark
        # and cached whole-cycle PnL must not mask the new quote.
        app._render_tables({"ticks": {"HDB": quote(22.2)}})
        assert "-215,965đ (-2.38%) · SAU PHÍ" in tree.set(iid, "PnL_MAE_MFE")
        app._render_tables({"ticks": {"HDB": quote(22.67)}})
        assert "-27,965đ (-0.31%) · SAU PHÍ" in tree.set(iid, "PnL_MAE_MFE")
        assert tree.item(iid, "tags") == ("position_loss",)  # Gross price gain is not net profit.
        app._render_tables({"ticks": {"HDB": quote(22.75)}})
        assert "+4,035đ (+0.04%) · SAU PHÍ" in tree.set(iid, "PnL_MAE_MFE")
        assert tree.item(iid, "tags") == ("position_profit",)
        assert (cycle.to_dict(), row, metrics) == before
        assert cycle.sold_quantity == 200 and cycle.fees_paid == 31473
    finally:
        tree.destroy()


@pytest.mark.parametrize("raw", [None, 0, "bad", float("nan")])
def test_no_break_even_is_explicit_gross_fallback_not_fake_net(ui_root, raw):
    row = dict(symbol="HDB", openQuantity=400, tradeQuantity=400, costPrice=22650,
               marketPrice=22150, breakEvenPrice=raw, price_unit="VND")
    app, tree = table_subject(ui_root, positions=[row])
    try:
        app._render_tables({})
        iid, = tree.get_children()
        assert "-200,000đ (-2.21%) · TRƯỚC PHÍ" in tree.set(iid, "PnL_MAE_MFE")
        assert "chưa phải PnL sau phí DNSE" in tree._viking_row_hints[iid]["PnL_MAE_MFE"]
        assert "HÒA VỐN CHỜ DNSE" in tree.set(iid, "Status")
    finally:
        tree.destroy()
