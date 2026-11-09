"""Per-sell history PNL uses filled cost basis; no execution/storage changes."""
from copy import deepcopy
from datetime import datetime

import pytest

from support.tests.history.test_trade_history_display import epoch
from viking_v2.dashboard.trade_history import history_groups, history_totals
from viking_v2.models import OrderIntent, TradeCycle
from viking_v2.trading.market import VN_TZ
from viking_v2.dashboard.sell_pnl import sell_pnl_projection, sell_pnl_text, realized_account_pnl


def scenario(spec):
    cycle = TradeCycle("TRADE", "HDB", execution_mode="REAL", opened_at=epoch(12))
    rows = []
    for index, (day, clock, side, quantity, price, fee, tax, broker_id) in enumerate(spec):
        stamp = epoch(day, clock)
        if side == "BUY":
            cycle.record_buy_fill(quantity, price / 1000, fee + tax)
        else:
            cycle.record_sell_fill(quantity, price / 1000, fee + tax, closed_at=stamp)
        rows.append(dict(timestamp=stamp, event_id=f"event:{index}", execution_mode="REAL", trade_id=cycle.id,
                         symbol=cycle.symbol, side=side, order_type="LO", limit_price=price / 1000,
                         quantity=quantity, broker_quantity=quantity, broker_order_id=broker_id,
                         cache_id="cache:" + broker_id, filled_quantity=quantity, fill_delta_quantity=quantity,
                         fill_price_vnd=price, broker_status="FILLED", fee=fee, tax=tax,
                         fee_known=True, tax_known=True))
    return rows, cycle


def flatten(groups):
    return {order["values"][1]: order for day in groups for trade in day["trades"] for order in trade["events"]}


def test_history_totals_only_count_each_order_once_across_partial_sales_and_closed_cycle():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 20000, 3000, 0, "B"),
        (14, "13:00:00", "SELL", 100, 21000, 2100, 2100, "S1"),
        (15, "13:00:00", "SELL", 100, 22000, 2200, 2200, "S2"),
        (16, "13:00:00", "SELL", 100, 19000, 1900, 1900, "S3")])
    groups = history_groups(rows, [], [cycle], "REAL")
    before = deepcopy(groups)
    total = history_totals(groups)
    assert total["pnl"] == pytest.approx(cycle.net_pnl)
    assert total["costs"] == 15400
    assert total["bought"] == total["sold"] == 300
    assert total["day_count"] == total["order_count"] == 4
    assert not total["pnl_pending"] and not total["pnl_missing"]
    assert (total["start"], total["end"]) == ("2026-10-12", "2026-10-16")
    visible = history_totals(groups[:1])
    assert visible["pnl"] == pytest.approx(-104800)
    assert visible["sold"] == 100 and visible["bought"] == 0
    assert groups == before


def test_history_totals_keep_missing_costs_and_cost_basis_distinct_from_confirmed_zero():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 100, 20000, 0, 0, "B"),
                           (14, "13:00:00", "SELL", 100, 20000, 0, 0, "S")])
    total = history_totals(history_groups(rows, [], [cycle], "REAL"))
    assert total["pnl"] == 0 and not total["pnl_pending"] and not total["pending_fee"]
    for row in rows:
        row.update(fee_known=False, tax_known=False)
    unknown = history_totals(history_groups(rows, [], [cycle], "REAL"))
    assert unknown["pnl_pending"] and unknown["pending_fee"]
    missing = history_totals([dict(id="day:2026-10-14", trades=[dict(
        pnl=None, pnl_missing=True, costs=0, pending_fee=True, events=[])])])
    assert missing["pnl"] is None and missing["pnl_missing"]
    assert history_totals([])["pnl"] is None


def test_dnse_execution_costs_clear_wait_and_net_cts_partial_sale_without_charging_unsold_shares():
    rows, cycle = scenario([(16, "14:05:00", "BUY", 300, 21150, 0, 0, "B"),
                            (22, "13:30:00", "SELL", 100, 21550, 0, 0, "S")])
    cycle.symbol = "CTS"
    remote = []
    for row in rows:
        row.update(symbol="CTS", fee_known=False, tax_known=False)
        day = datetime.fromtimestamp(row["timestamp"], VN_TZ).date().isoformat()
        remote.append(dict(id=day.replace("-", "") + "_" + row["broker_order_id"], symbol="CTS",
                           side=row["side"], transDate=day, createdDate=row["timestamp"],
                           quantity=row["quantity"], fillQuantity=row["quantity"], averagePrice=row["fill_price_vnd"],
                           feeRate=.00147, exchangeFeeRate=.00027, taxRate=.001 if row["side"] == "SELL" else 0,
                           orderStatus="Filled", price_unit="VND"))
    before = deepcopy((rows, cycle.to_dict(), remote))
    orders = flatten(history_groups(rows, remote, [cycle], "REAL"))
    assert orders["B"]["costs"] == 9327
    assert orders["S"]["costs"] == 5323 and orders["S"]["pnl"] == 31568
    assert not orders["S"]["pending_fee"] and orders["S"]["values"][7] == "31,568"
    assert "Phí DNSE: 2,586 đ · Phí Sở: 582 đ · Thuế: 2,155 đ" in orders["S"]["detail"]
    total = realized_account_pnl(rows, remote, [cycle], [], "REAL", 0, epoch(29))
    assert total["amount"] == 31568 and not total["pending"]
    assert (rows, cycle.to_dict(), remote) == before


def test_missing_dnse_costs_show_specific_api_error_and_never_zero_or_net():
    rows, cycle = scenario([(16, "14:05:00", "BUY", 300, 21150, 0, 0, "B")])
    rows[0].update(fee_known=False, tax_known=False)
    remote = [dict(id="20261016_B", symbol="HDB", side="NB", transDate="2026-10-16",
                   createdDate="2026-10-16T07:05:00Z", quantity=300, fillQuantity=300,
                   averagePrice=21150, orderStatus="Filled", cost_issue="API phí DNSE: HTTP 403")]
    order = flatten(history_groups(rows, remote, [cycle], "REAL"))["B"]
    assert order["pending_fee"] and order["values"][6] == "LỖI API 403"
    assert "API phí DNSE: HTTP 403" in order["detail"]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_account_realized_total_includes_partial_sale_and_matches_child_and_history(mode):
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 21150, 7605, 0, "B"),
                            (15, "13:30:00", "SELL", 100, 21550, 2586, 2155, "S")])
    cycle.execution_mode = mode
    for row in rows:
        row["execution_mode"] = mode
    before = deepcopy((rows, cycle.to_dict()))
    value = realized_account_pnl(rows, [], [cycle], [], mode, epoch(15, "00:00:00"), epoch(15, "14:00:00"))
    assert value["amount"] == 32724 and value["gross"] == 40000 and value["orders"] == 1
    assert cycle.status == "OPEN" and cycle.open_quantity == 200
    assert value["amount"] == flatten(history_groups(rows, [], [cycle], mode))["S"]["pnl"]
    assert (rows, cycle.to_dict()) == before


def test_account_total_of_many_partial_sales_does_not_add_cycle_pnl_again_when_closed():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 20000, 3000, 0, "B"),
        (14, "13:00:00", "SELL", 100, 21000, 2100, 2100, "S1"),
        (15, "13:00:00", "SELL", 100, 22000, 2200, 2200, "S2"),
        (16, "13:00:00", "SELL", 100, 19000, 1900, 1900, "S3")])
    all_days = realized_account_pnl(rows, [], [cycle], [], "REAL", 0, epoch(16, "14:00:00"))
    last_day = realized_account_pnl(rows, [], [cycle], [], "REAL", epoch(16, "00:00:00"), epoch(16, "14:00:00"))
    assert all_days["amount"] == cycle.net_pnl == 184600
    assert last_day["amount"] == -104800
    assert all_days["orders"] == 3 and last_day["orders"] == 1


def test_account_period_splits_one_sell_order_by_real_fill_dates_and_honors_manual_reset():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 20000, 3000, 0, "B"),
        (14, "13:00:00", "SELL", 100, 21000, 2100, 2100, "20261014_S"),
        (15, "13:00:00", "SELL", 100, 22000, 2200, 2200, "20261014_S")])
    rows[1]["quantity"] = rows[2]["quantity"] = 200
    rows[1]["broker_quantity"] = rows[2]["broker_quantity"] = 200
    rows[1]["broker_status"] = "PARTIAL"
    rows[2]["filled_quantity"] = 200
    day_one = realized_account_pnl(rows, [], [cycle], [], "REAL", epoch(14, "00:00:00"), epoch(14, "14:00:00"))
    day_two = realized_account_pnl(rows, [], [cycle], [], "REAL", epoch(15, "00:00:00"), epoch(15, "14:00:00"))
    reset = realized_account_pnl(rows, [], [cycle], [], "REAL", epoch(15, "13:00:00"), epoch(15, "14:00:00"))
    assert day_one["amount"] == 94800 and day_two["amount"] == 194600
    assert reset["amount"] == 0 and reset["orders"] == 0


def test_account_unknown_fees_show_gross_and_late_confirmations_update_without_double_counting():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 21150, 0, 0, "B"),
                            (15, "13:30:00", "SELL", 100, 21550, 0, 0, "S")])
    for row in rows:
        row["fee_known"] = row["tax_known"] = False
    value = realized_account_pnl(rows, [], [cycle], [], "REAL", epoch(15, "00:00:00"), epoch(15, "14:00:00"))
    assert value["amount"] == 40000 and value["pending"] and not value["missing"]
    broker = [dict(orderId="B", symbol="HDB", side="BUY", quantity=300, fillQuantity=300,
        averagePrice=21150, fee=7605, orderStatus="FILLED", createdAt=epoch(12, "14:05:00")),
        dict(orderId="S", symbol="HDB", side="SELL", quantity=100, fillQuantity=100,
        averagePrice=21550, fee=2586, tax=2155, orderStatus="FILLED", createdAt=epoch(15, "13:30:00"))]
    value = realized_account_pnl(rows, broker * 2, [cycle], [], "REAL", epoch(15, "00:00:00"), epoch(15, "14:00:00"))
    assert value["amount"] == 32724 and not value["pending"] and value["orders"] == 1


def test_account_missing_cost_basis_is_not_zero_and_zero_realized_result_is_explicit():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 20000, 0, 0, "B"),
                            (15, "13:00:00", "SELL", 100, 20000, 0, 0, "S")])
    args = ([], [cycle], [], "REAL", epoch(15, "00:00:00"), epoch(15, "14:00:00"))
    value = realized_account_pnl(rows, *args)
    assert value["amount"] == 0 and not value["missing"] and not value["pending"]
    rows[0].pop("fill_price_vnd")
    value = realized_account_pnl(rows, *args)
    assert value["amount"] is None and value["missing"] == 1
    assert realized_account_pnl([], *args)["amount"] is None
    assert realized_account_pnl(rows, [], [cycle], [], "PAPER", 0, epoch(15, "14:00:00"))["amount"] == 0


def test_old_average_price_cannot_place_all_of_a_cross_day_sell_pnl_on_its_last_day():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 20000, 0, 0, "B"),
        (14, "13:00:00", "SELL", 100, 21000, 0, 0, "20261014_S"),
        (15, "13:00:00", "SELL", 100, 22000, 0, 0, "20261014_S")])
    for row in rows[1:]:
        row.pop("fill_price_vnd")
        row["broker_quantity"] = row["quantity"] = 200
    rows[1]["broker_status"] = "PARTIAL"
    broker = [dict(orderId="20261014_S", symbol="HDB", side="SELL", quantity=200, fillQuantity=200,
        averagePrice=21500, fee=0, tax=0, orderStatus="FILLED", createdAt=epoch(14, "13:00:00"))]
    for day in (14, 15):
        value = realized_account_pnl(rows, broker, [cycle], [], "REAL", epoch(day, "00:00:00"), epoch(day, "14:00:00"))
        assert value["amount"] is None and value["missing"] == 1
    value = realized_account_pnl(rows, broker, [cycle], [], "REAL", 0, epoch(15, "14:00:00"))
    assert value["amount"] == 300000


@pytest.mark.parametrize("change", [{"symbol": "MSN"}, {"loan_package_id": "OTHER"}])
def test_account_total_rejects_wrong_symbol_or_package_link_instead_of_using_other_cost_basis(change):
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 21150, 0, 0, "B"),
                            (15, "13:30:00", "SELL", 100, 21550, 0, 0, "S")])
    rows[1].update(change)
    value = realized_account_pnl(rows, [], [cycle], [], "REAL", 0, epoch(15, "14:00:00"))
    assert value["amount"] is None and value["missing"] == 1


def sell_request(cycle, broker_id, quantity, *, mode="REAL"):
    return OrderIntent("cache:" + broker_id, cycle.symbol, "SELL", quantity, "MARKET", execution_mode=mode,
        trade_id=cycle.id, action="CLOSE", status="FILLED", filled_quantity=quantity, broker_order_id=broker_id)


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_running_sell_pnl_matches_history_and_allocates_entry_fee_to_only_sold_shares(mode):
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 21150, 7605, 0, "B"),
                            (15, "13:30:00", "SELL", 100, 21550, 2586, 2155, "S")])
    cycle.execution_mode = mode
    for row in rows:
        row["execution_mode"] = mode
    intent = sell_request(cycle, "S", 100, mode=mode)
    before = deepcopy((rows, cycle.to_dict(), intent.to_dict()))
    value = sell_pnl_projection(rows, {}, [cycle], [intent])[mode, intent.id]
    expected = flatten(history_groups(rows, [], [cycle], mode))["S"]["pnl"]
    assert value["pnl"] == expected == 32724
    assert value["gross"] == 40000 and value["basis"] == 2115000
    assert "PnL CHỐT +32,724đ (+1.55%) · SAU PHÍ" == sell_pnl_text(value)
    assert value["fee"] == 2586 and value["tax"] == 2155
    assert (rows, cycle.to_dict(), intent.to_dict()) == before


def test_running_sell_shows_gross_profit_and_percent_while_actual_costs_are_missing():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 21150, 0, 0, "B"),
                            (15, "13:30:00", "SELL", 100, 21550, 0, 0, "S")])
    for row in rows:
        row.update(fee_known=False, tax_known=False)
    intent = sell_request(cycle, "S", 100)
    value = sell_pnl_projection(rows, {}, [cycle], [intent])["REAL", intent.id]
    assert value["pending"] and value["fee"] is None and value["tax"] is None
    assert sell_pnl_text(value) == "PnL CHỐT +40,000đ (+1.89%) · TRƯỚC PHÍ"


def test_running_old_sell_keeps_its_original_basis_after_later_scale_in_and_second_sale():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 200, 10000, 200, 0, "B1"),
        (14, "13:00:00", "SELL", 100, 12000, 0, 0, "S1"),
        (15, "14:05:00", "BUY", 200, 14000, 280, 0, "B2"),
        (16, "13:00:00", "SELL", 100, 11000, 0, 0, "S2")])
    intents = [sell_request(cycle, "S1", 100), sell_request(cycle, "S2", 100)]
    values = sell_pnl_projection(rows, {}, [cycle], intents)
    assert values["REAL", "cache:S1"]["pnl"] == 199900
    assert values["REAL", "cache:S1"]["basis"] == 1000000
    assert values["REAL", "cache:S2"]["pnl"] == pytest.approx(-166793.3333333333)
    assert "-13.17%" in sell_pnl_text(values["REAL", "cache:S2"])


def test_one_request_with_two_broker_slices_aggregates_exact_pnl_without_double_counting():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 20000, 3000, 0, "B"),
        (14, "13:00:00", "SELL", 100, 21000, 0, 0, "S1"),
        (15, "13:00:00", "SELL", 100, 22000, 0, 0, "S2")])
    for row in rows[1:]:
        row["cache_id"] = "REQUEST"
    intent = sell_request(cycle, "S1", 200)
    intent.id, intent.broker_order_ids = "REQUEST", ["S1", "S2"]
    value = sell_pnl_projection(rows, {}, [cycle], [intent])["REAL", "REQUEST"]
    assert value["pnl"] == 298000 and value["gross"] == 300000 and value["basis"] == 4000000


@pytest.mark.parametrize("change", [dict(execution_mode="PAPER"), dict(symbol="CTS"), dict(trade_id="OTHER"),
                                  dict(filled_quantity=50), dict(id="OTHER"), dict(loan_package_id="OTHER")])
def test_running_pnl_cannot_bind_to_another_request_or_incomplete_quantity(change):
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 20000, 0, 0, "B"),
                            (15, "13:00:00", "SELL", 100, 21000, 0, 0, "S")])
    intent = sell_request(cycle, "S", 100)
    for name, value in change.items():
        setattr(intent, name, value)
    assert sell_pnl_projection(rows, {}, [cycle], [intent]) == {}


def test_running_pnl_never_replaces_missing_buy_price_with_current_cost_or_signal():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 20000, 0, 0, "B"),
                            (15, "13:00:00", "SELL", 100, 21000, 0, 0, "S")])
    del rows[0]["fill_price_vnd"]
    intent = sell_request(cycle, "S", 100)
    intent.details.update(signal_price=25, current_price=30)
    assert sell_pnl_projection(rows, {}, [cycle], [intent]) == {}
    assert sell_pnl_text(None) == "PnL CHỐT: THIẾU DỮ LIỆU"


def test_running_exact_zero_pnl_is_a_confirmed_result_instead_of_missing_data():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 20000, 0, 0, "B"),
                            (15, "13:00:00", "SELL", 100, 20000, 0, 0, "S")])
    intent = sell_request(cycle, "S", 100)
    value = sell_pnl_projection(rows, {}, [cycle], [intent])["REAL", intent.id]
    assert sell_pnl_text(value) == "PnL CHỐT +0đ (+0.00%) · SAU PHÍ"


def test_screenshot_sell_rows_have_the_same_net_result_as_their_single_exit_trade():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 600, 22650, 16000, 0, "BUY"),
                            (15, "13:30:00", "SELL", 600, 23150, 17000, 13000, "SELL")])
    before = deepcopy((rows, cycle.to_dict()))
    groups = history_groups(rows, [], [cycle], "REAL")
    by_order = flatten(groups)
    assert by_order["SELL"]["values"][7] == groups[0]["trades"][0]["values"][7] == groups[0]["values"][7] == "254,000"
    assert by_order["BUY"]["values"][7] == "LỆNH MUA"
    assert groups[1]["values"][7] == "CHƯA CHỐT"
    assert "phí mua phân bổ 16,000" in by_order["SELL"]["detail"]
    assert (rows, cycle.to_dict()) == before


def test_partial_sells_on_different_days_allocate_entry_fees_and_do_not_duplicate_cycle_total():
    spec = [(12, "14:05:00", "BUY", 600, 20000, 6000, 0, "BUY"),
            (14, "13:00:00", "SELL", 100, 21000, 2100, 2100, "S1"),
            (15, "13:00:00", "SELL", 200, 19000, 3800, 3800, "S2")]
    rows, cycle = scenario(spec)
    groups = history_groups(rows, [], [cycle], "REAL")
    by_order = flatten(groups)
    assert by_order["S1"]["pnl"] == 94800 and by_order["S2"]["pnl"] == -209600
    assert [day["values"][7] for day in groups] == ["-209,600", "94,800", "CHƯA CHỐT"]
    assert groups[0]["trades"][0]["values"][8] == "ĐANG GIỮ 300 CP"

    rows, cycle = scenario([*spec, (16, "13:00:00", "SELL", 300, 22000, 6600, 6600, "S3")])
    groups = history_groups(rows, [], [cycle], "REAL")
    assert flatten(groups)["S3"]["pnl"] == 583800
    assert sum(order["pnl"] or 0 for order in flatten(groups).values()) == cycle.net_pnl == 469000
    assert [day["values"][7] for day in groups] == ["583,800", "-209,600", "94,800", "CHƯA CHỐT"]


def test_interleaved_buy_fills_use_fill_times_instead_of_average_order_price_or_creation_order():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 200, 10000, 0, 0, "BUY"),
                            (14, "13:00:00", "SELL", 100, 12000, 0, 0, "S1"),
                            (15, "14:05:00", "BUY", 200, 14000, 0, 0, "BUY"),
                            (16, "13:00:00", "SELL", 300, 15000, 0, 0, "S2")])
    for row in rows:
        if row["side"] == "BUY":
            row.update(quantity=400, broker_quantity=400, limit_price=14)
    rows[0]["broker_status"] = "PARTIAL"
    by_order = flatten(history_groups(rows, [], [cycle], "REAL"))
    assert by_order["S1"]["pnl"] == pytest.approx(200000)
    assert by_order["S2"]["pnl"] == pytest.approx(700000)
    assert by_order["BUY"]["values"][2] == "12,000"


def test_pending_entry_cost_marks_the_sell_and_daily_result_as_provisional():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 100, 20000, 0, 0, "BUY"),
                            (15, "13:00:00", "SELL", 100, 21000, 0, 0, "SELL")])
    rows[0]["fee_known"] = False
    groups = history_groups(rows, [], [cycle], "REAL")
    assert flatten(groups)["SELL"]["values"][7] == "100,000 *"
    assert groups[0]["values"][7] == "100,000 *"


def test_interleaved_fills_keep_their_actual_fees_instead_of_spreading_by_order_quantity():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 200, 10000, 200, 0, "BUY"),
                            (14, "13:00:00", "SELL", 100, 12000, 0, 0, "S1"),
                            (15, "14:05:00", "BUY", 200, 14000, 280, 0, "BUY"),
                            (16, "13:00:00", "SELL", 300, 15000, 0, 0, "S2")])
    for row in rows:
        if row["side"] == "BUY":
            row.update(quantity=400, broker_quantity=400, limit_price=14)
    rows[0]["broker_status"] = "PARTIAL"
    by_order = flatten(history_groups(rows, [], [cycle], "REAL"))
    assert by_order["S1"]["pnl"] == pytest.approx(199900)
    assert by_order["S2"]["pnl"] == pytest.approx(699620)
    assert by_order["S1"]["pnl"] + by_order["S2"]["pnl"] == pytest.approx(cycle.net_pnl)


def test_missing_basis_for_multiple_sells_is_named_and_never_fabricated():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 200, 20000, 0, 0, "BUY"),
                            (14, "13:00:00", "SELL", 100, 21000, 0, 0, "S1"),
                            (15, "13:00:00", "SELL", 100, 22000, 0, 0, "S2")])
    del rows[0]["fill_price_vnd"]
    groups = history_groups(rows, [], [cycle], "REAL")
    assert flatten(groups)["S1"]["values"][7] == "THIẾU DỮ LIỆU"
    assert flatten(groups)["S2"]["values"][7] == "THIẾU DỮ LIỆU"
    assert groups[0]["values"][7] == "THIẾU DỮ LIỆU"


def test_exact_zero_result_is_shown_as_zero_and_unfilled_sell_is_explicit():
    rows, cycle = scenario([(12, "14:05:00", "BUY", 100, 20000, 0, 0, "BUY"),
                            (15, "13:00:00", "SELL", 100, 20000, 0, 0, "SELL")])
    rows.append({**rows[1], "broker_order_id": "CANCEL", "cache_id": "cancel", "event_id": "cancel",
                 "filled_quantity": 0, "fill_delta_quantity": 0, "broker_status": "CANCELLED"})
    by_order = flatten(history_groups(rows, [], [cycle], "REAL"))
    assert by_order["SELL"]["values"][7] == "0"
    assert by_order["CANCEL"]["values"][7] == "CHƯA KHỚP"


@pytest.mark.parametrize("change,linked", [({}, True), ({"execution_mode": "PAPER"}, False),
                                        ({"symbol": "CTS"}, False), ({"side": "SELL"}, False),
                                        ({"trade_id": "OTHER"}, False)])
def test_lo_intent_context_is_read_only_and_scoped_to_original_request(change, linked):
    rows, cycle = scenario([(12, "14:05:00", "BUY", 100, 20000, 100, 0, "BUY")])
    data = dict(id="cache:BUY", symbol="HDB", side="BUY", quantity=100, order_type="LO", limit_price=20,
                execution_mode="REAL", trade_id=cycle.id, signal="BUY", source="BOT", reason="ENTRY_EMA_RSI",
                candle_key="2026-10-12T14:00:00+07:00", created_at=epoch(12, "14:00:01"), details={"signal_price": 19.95})
    intent = OrderIntent(**{**data, **change})
    before = deepcopy(intent.to_dict())
    order = flatten(history_groups(rows, [], [cycle], "REAL", intents=[intent]))["BUY"]
    assert ("ENTRY_EMA_RSI" in order["detail"]) is linked
    if linked:
        assert "LO" in order["label"] and "12/10/2026 14:00:01" in order["detail"]
        assert "Ghi nhận khớp đầu: 12/10/2026 14:05:00" in order["detail"]
        assert "Giá lúc tạo tín hiệu: 19,950" in order["detail"]
    assert intent.to_dict() == before
