"""The real HDB screenshot shape: old journal, broker averages, two partial exits."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from support.tests.history.test_history_realized_pnl import scenario, flatten
from support.tests.history.test_trade_history_display import epoch, journal_fill
from support.tests.ui.test_demo_order_display import table_subject, decision
from viking_v2.dashboard.trade_history import history_groups
from viking_v2.models import OrderIntent
from viking_v2.storage import DailyFeeTracker
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.config import AppSettings


def legacy_hdb():
    rows, cycle = scenario([(12, "14:09:49", "BUY", 600, 22650, 0, 0, "236032"),
                            (14, "13:00:08", "SELL", 100, 23150, 0, 0, "163842"),
                            (14, "13:00:33", "SELL", 100, 23150, 0, 0, "164322")])
    remote = []
    for day, row in zip((12, 14, 14), rows):
        price = row.pop("fill_price_vnd")
        row.pop("fill_delta_quantity")
        row.update(fee_known="", tax_known="", limit_price=0, order_type="MARKET")
        remote.append(dict(id=f"202610{day:02d}_{row['broker_order_id']}", symbol="HDB", side=row["side"],
                           quantity=row["quantity"], fillQuantity=row["filled_quantity"], averagePrice=price,
                           createdAt=row["timestamp"] - 2, orderStatus="Filled", price_unit="VND"))
    return rows, remote, cycle


def test_hdb_legacy_average_prices_support_two_50000_sells_without_fabricating_fills():
    rows, remote, cycle = legacy_hdb()
    before = deepcopy((rows, remote, cycle.to_dict()))
    groups = history_groups(rows, remote, [cycle], "REAL")
    by_order = flatten(groups)
    assert by_order["163842"]["values"][7] == by_order["164322"]["values"][7] == "50,000 *"
    assert groups[0]["values"][7] == "100,000 *"
    assert "CSV cũ thiếu giá từng lần khớp" in by_order["163842"]["detail"]
    assert by_order["236032"]["fills"] == []
    assert all(len(order["details"]) == 2 for order in by_order.values())
    assert (rows, remote, cycle.to_dict()) == before


def test_legacy_order_price_does_not_replace_missing_confirmed_average():
    rows, remote, cycle = legacy_hdb()
    remote[0]["price"] = remote[0].pop("averagePrice")
    result = flatten(history_groups(rows, remote, [cycle], "REAL"))
    assert result["163842"]["values"][7] == "THIẾU DỮ LIỆU"


def test_average_prices_do_not_fake_interleaved_entry_and_exit_cost_basis():
    rows, remote, cycle = legacy_hdb()
    rows[0]["timestamp"] = epoch(14, "13:30:00")
    remote[0]["createdAt"] = epoch(12, "14:09:48")
    result = flatten(history_groups(rows, remote, [cycle], "REAL"))
    assert result["163842"]["values"][7] == "THIẾU DỮ LIỆU"


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_hdb_open_pnl_and_price_excursions_share_remaining_basis_without_changing_alert(ui_root, mode):
    _, _, cycle = legacy_hdb()
    cycle.execution_mode = mode
    cycle.em_modes = ["NORMAL"]
    cycle.exit_rule_overrides = {"normal_policy": "AUTO", "dynamic_policy": "ALERT", "normal_dynamic_enabled": True}
    position = dict(symbol="HDB", tradeId=cycle.id, openQuantity=400, tradeQuantity=400,
                    costPrice=22650, marketPrice=22150, price_unit="VND")
    metrics = dict(price_history_verified=True, market_data_policy="G1_MATCH_V1", mae_pct=0.,
                   mfe_pct=(23.45 / 22.65 - 1) * 100,
                   price_history_evidence={"coverage": "HISTORICAL_SESSIONS", "requested_sessions": 3,
                                           "loaded_sessions": 3, "started_at": epoch(14), "ended_at": epoch(16)})
    app, tree = table_subject(ui_root, mode, positions=[position], cycles=[cycle])
    app.rule_state = SimpleNamespace(position_metrics=lambda *_: deepcopy(metrics))
    raw = decision(mode, state="DYN", trigger=23.0, trade_id=cycle.id, protection_stage="DYN")
    raw["symbol"] = "HDB"
    before = deepcopy((cycle.to_dict(), metrics, position))
    try:
        app._render_tables({"decisions_by_mode": {mode: {"HDB": raw}}})
        row, = tree.get_children()
        text = tree.set(row, "PnL_MAE_MFE")
        hint = tree._viking_row_hints[row]["PnL_MAE_MFE"]
        assert "-200,000đ (-2.21%) · TRƯỚC PHÍ" in text
        if mode == "REAL":
            assert "THIẾU PHÍ THỰC THU" in tree.set(row, "CostInfo")
        assert "MAE GIÁ -2.21% · 22,150 · QĐ -200,000đ" in text
        assert "MFE GIÁ +3.53% · 23,450 · QĐ +320,000đ" in text
        assert "QĐ theo 400 CP đang giữ" in hint and "trước phí" in hint
        assert "Đã chốt trước phí:" not in hint and "400 CP = -200,000đ" in hint
        assert "chưa đại diện toàn bộ thời gian giữ" in hint
        assert "DYN" in tree.set(row, "Targets") and "ALERT" in tree.set(row, "Targets")
        assert (cycle.to_dict(), metrics, position) == before
    finally:
        tree.destroy()


def test_an_unconfirmed_fee_leg_marks_pnl_even_when_another_leg_has_recorded_fees(ui_root):
    _, _, cycle = legacy_hdb()
    cycle.fees_paid = 16308
    cycle.refresh_pnl()
    order = OrderIntent("SELL", "HDB", "SELL", 100, "MARKET", execution_mode="REAL", trade_id=cycle.id,
                        status="FILLED", filled_quantity=100,
                        details={"broker_progress": {"164322": {"filled": 100, "fee_known": False, "tax_known": False}}})
    position = dict(symbol="HDB", tradeId=cycle.id, openQuantity=400, tradeQuantity=400,
                    costPrice=22650, marketPrice=22150, price_unit="VND")
    app, tree = table_subject(ui_root, positions=[position], cycles=[cycle], items=[order])
    try:
        app._render_tables({})
        row, = tree.get_children()
        assert "-200,000đ (-2.21%) · TRƯỚC PHÍ" in tree.set(row, "PnL_MAE_MFE")
        assert "THIẾU PHÍ THỰC THU" in tree.set(row, "CostInfo")
        assert "ĐÃ GHI 16.3K + THIẾU PHÍ" in tree.set(row, "CostInfo")
    finally:
        tree.destroy()


def test_hdb_screenshot_cost_estimates_are_for_remaining_shares_not_paid_costs_or_nav(ui_root):
    from viking_v2.dashboard.account_money import account_money

    rows, remote, cycle = legacy_hdb()
    position = dict(symbol="HDB", tradeId=cycle.id, openQuantity=400, tradeQuantity=400,
                    costPrice=22650, marketPrice=22150, price_unit="VND")
    # Synthetic cash components: regression of valuation isolation, not a live payload.
    balance = {"stock": {"totalCash": 41011242, "availableCash": 41008527, "totalDebt": 0}}
    app, tree = table_subject(ui_root, positions=[position], cycles=[cycle])
    app.snapshots["REAL"] = balance, [position], []
    app._cached_fee_rate = lambda *_: .0012
    before = deepcopy((cycle.to_dict(), balance, position))
    history_before = history_groups(rows, remote, [cycle], "REAL")
    nav_before = account_money(balance, [position])
    try:
        app._render_tables({})
        iid, = tree.get_children()
        assert "-200,000đ (-2.21%) · TRƯỚC PHÍ" in tree.set(iid, "PnL_MAE_MFE")
        costs = tree.set(iid, "CostInfo")
        assert "MUA CÒN GIỮ ~10.9K" in costs
        assert "BÁN DỰ KIẾN ~19.5K" in costs and "THIẾU PHÍ THỰC THU" in costs
        assert "không phải phí mua toàn bộ ban đầu" in tree._viking_row_hints[iid]["CostInfo"]
        assert cycle.fees_paid == 0 and cycle.net_pnl == 100000
        assert history_groups(rows, remote, [cycle], "REAL") == history_before
        assert nav_before == account_money(balance, [position]) and nav_before["value"] == 49871242
        assert (cycle.to_dict(), balance, position) == before
    finally:
        tree.destroy()


def test_no_fee_activity_today_still_discloses_prior_unconfirmed_filled_order(tmp_path):
    journal = journal_fill(tmp_path)
    tracker = DailyFeeTracker(journal.path, tmp_path / "stats.json")
    result = tracker.display_summary("REAL", now=epoch(16, "12:00:00"))
    assert result["fees"] == 0 and result["fees_pending"] == 0 and result["fees_pending_older"] == 1
    assert result["display_day"] == "2026-10-16"
    journal.append_event(dict(ts=epoch(16, "12:01:00"), intent=dict(execution_mode="REAL", id="C1", side="BUY"),
                             result=dict(order_id="236032", status="COST_ADJUSTMENT", message="BROKER_COST_CONFIRMED",
                                         raw=dict(fee=0, fee_known=True))))
    result = tracker.display_summary("REAL", now=epoch(16, "12:02:00"))
    assert result["fees_pending_older"] == 0 and result["fees"] == 0


def test_account_card_keeps_api_nav_and_distinguishes_period_fee_zero_from_older_missing_costs():
    class Label:
        def configure(self, **values):
            self.values = values
    app = DashboardActionsMixin()
    app.mode = SimpleNamespace(get=lambda: "REAL")
    app.settings = AppSettings()
    app.account_id = "OFFLINE"
    app.snapshots = {"REAL": ({"netAssetValue": 49871242, "stock": {"availableCash": 41008527}}, [], [])}
    app.trade_state = SimpleNamespace(list_cycles=lambda: [])
    app.daily_fees = SimpleNamespace(summary=lambda *_args, **_kw: dict(pnl=0, fees=0, fees_pending=0,
                                                                      fees_pending_older=3, display_day="2026-10-16"))
    for name in ("equity", "equity_title", "account", "pnl", "cash"):
        setattr(app, f"lbl_{name}", Label())
    app._paint_account()
    assert app.lbl_equity.values["text"] == "49,871,242 ₫"
    assert app.lbl_cash.values["text"] == "PHÍ NGÀY: 0đ"
    assert app.lbl_pnl.values["text"] == "PNL: CHƯA ĐỦ"
    assert "2026-10-16" in app._account_stats_hint() and "từ kỳ trước: 3" in app._account_stats_hint()


def test_stale_decision_does_not_make_the_table_claim_dynamic_alert_is_arm_auto(ui_root):
    _, _, cycle = legacy_hdb()
    cycle.em_modes = ["NORMAL"]
    cycle.exit_rule_overrides = {"normal_policy": "AUTO", "dynamic_policy": "ALERT", "normal_dynamic_enabled": True}
    row = dict(symbol="HDB", tradeId=cycle.id, openQuantity=400, tradeQuantity=400,
               costPrice=22650, marketPrice=22150, price_unit="VND")
    app, tree = table_subject(ui_root, positions=[row], cycles=[cycle])
    try:
        app._render_tables({})
        iid, = tree.get_children()
        assert "PROTECT CHỜ · ARM AUTO · DYN ALERT" in tree.set(iid, "Targets")
        assert "PROTECT ARM CHỜ DỮ LIỆU · AUTO" not in tree.set(iid, "Targets")
    finally:
        tree.destroy()


def test_pending_order_zero_does_not_confirm_future_fill_fee_and_sell_tax_is_required(tmp_path):
    journal = journal_fill(tmp_path, fee=0)
    original = journal.read_all()[0]
    import csv
    rows = [{**original, "timestamp": epoch(12, "14:00:00"), "filled_quantity": "0", "broker_status": "PENDING"},
            {**original, "timestamp": epoch(12, "14:01:00"), "filled_quantity": "100", "side": "SELL",
             "fee_known": "True", "tax_known": "False"}]
    with journal.path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=journal.FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    tracker = DailyFeeTracker(journal.path, tmp_path / "stats.json")
    result = tracker.display_summary("REAL", now=epoch(12, "14:30:00"))
    assert result["fees_pending"] == 1
