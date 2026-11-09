"""Reproduce the VM's duplicate CTS audit IDs and HDB closed-Deal warnings."""
from copy import deepcopy
from types import SimpleNamespace
import time

import pytest

from support.tests.integration.test_business_flow_safety_regressions import OfflineBroker, engine
from support.tests.history.test_trade_history_display import broker, epoch, local
from viking_v2.dashboard.trade_history import history_groups
from viking_v2.dashboard.windows import HistoryPopup
from viking_v2.models import TradeCycle


def test_cts_current_and_history_mirrors_have_unique_audit_ids_and_refresh_without_tcl_error(ui_root, tmp_path):
    rows = [local(day=16, symbol="CTS", trade_id="CTS-TRADE", cache_id="CTS-REQUEST",
                  broker_order_id="231842", quantity=300),
            local("FILLED", day=16, symbol="CTS", trade_id="CTS-TRADE", cache_id="CTS-REQUEST",
                  broker_order_id="231842", quantity=300, fill=300, fill_delta_quantity=300,
                  fill_price_vnd=21150, fee=7614, fee_known=True)]
    current = broker(day=16, id="231842", symbol="CTS", quantity=300, fillQuantity=300,
                     averagePrice=21150, fee=7614)
    history = {**current, "id": "20261016_231842", "modifiedDate": "2026-10-16T07:05:08Z",
               "broker_metadata_not_used_by_history": True}
    position = TradeCycle("CTS-TRADE", "CTS", execution_mode="REAL", entry_quantity=300,
                          open_quantity=300, avg_entry_price=21.15, opened_at=epoch(16))
    before = deepcopy((rows, current, history, position.to_dict()))
    groups = history_groups(rows, [current, history], [position], "REAL")
    order = groups[0]["trades"][0]["events"][0]
    assert order["filled"] == order["recorded"] == 300 and order["costs"] == 7614
    assert len(order["details"]) == 3
    assert len({detail["id"] for detail in order["details"]}) == 3
    popup = HistoryPopup(ui_root, lambda mode: groups if mode == "REAL" else [], initial_mode="REAL",
                         trace_store=SimpleNamespace(path=tmp_path / "trace.sqlite3", read=lambda **kw: []))
    try:
        tree = popup.trees["REAL"]
        detail_id = order["details"][-1]["id"]
        tree.selection_set(detail_id)
        for _ in range(3):
            popup.refresh()
            assert len(tree.get_children(order["id"])) == 3
            assert tree.selection() == (detail_id,)
    finally:
        popup.close()
    assert (rows, current, history, position.to_dict()) == before


def positions(*items):
    return [dict(symbol="HDB", id=deal_id, loanPackageId="CASH", openQuantity=quantity,
                 tradeQuantity=quantity, costPrice=22750, price_unit="VND") for deal_id, quantity in items]


def managed(tmp_path, deal_id=""):
    service, queue, trades, _rules = engine(tmp_path, OfflineBroker())
    cycle = trades.create("HDB", "REAL", source="BOT", trade_id="HDB-NEW", loan_package_id="CASH")
    cycle.opened_at = time.time() - 60
    cycle.deal_id = deal_id
    trades.save(cycle)
    trades.record_buy_fill(cycle.id, 200, 22.75)
    return service, queue, trades


def test_hdb_new_buy_ignores_old_zero_quantity_deal_and_binds_only_active_deal(tmp_path):
    service, queue, trades = managed(tmp_path)
    rows = positions(("OLD-CLOSED", 0), ("CURRENT", 200))
    for _ in range(3):
        assert service.reconcile_external_sells(rows, []) == []
    current = trades.get("HDB-NEW")
    assert current.deal_id == "CURRENT" and current.open_quantity == 200
    assert not current.external_progress and not queue.list_all()


def test_known_hdb_deal_does_not_absorb_another_active_deal_or_its_external_order(tmp_path):
    service, queue, trades = managed(tmp_path, "CURRENT")
    rows = positions(("OTHER", 100), ("CURRENT", 200))
    other_sell = dict(orderId="FOREIGN-SELL", symbol="HDB", loanPackageId="CASH", dealId="OTHER",
                      side="NS", fillQuantity=100, averagePrice=23000, price_unit="VND", modifiedDate=time.time())
    before = trades.get("HDB-NEW").to_dict()
    assert service.reconcile_external_sells(rows, [other_sell]) == []
    assert trades.get("HDB-NEW").to_dict() == before
    assert not queue.list_all()


@pytest.mark.parametrize("scoped", [False, True])
def test_external_fill_requires_deal_evidence_when_same_package_has_other_active_deals(tmp_path, scoped):
    service, queue, trades = managed(tmp_path, "CURRENT")
    before = trades.get("HDB-NEW").to_dict()
    sell = dict(orderId="EXTERNAL-SELL", symbol="HDB", loanPackageId="CASH", side="NS",
                fillQuantity=100, averagePrice=23000, fee=0, tax=0, price_unit="VND", modifiedDate=time.time())
    if scoped:
        sell["dealId"] = "CURRENT"
    result = service.reconcile_external_sells(positions(("CURRENT", 100), ("OTHER", 100)), [sell])
    assert result[0]["status"] == ("RECONCILED" if scoped else "RECONCILE_REQUIRED")
    if scoped:
        assert trades.get("HDB-NEW").open_quantity == 100
    else:
        assert trades.get("HDB-NEW").to_dict() == before
    assert not queue.list_all()


@pytest.mark.parametrize("known", ["", "MISSING-BOUND"])
def test_ambiguous_or_missing_bound_hdb_deal_stays_blocked_without_guessing(tmp_path, known):
    service, queue, trades = managed(tmp_path, known)
    before = trades.get("HDB-NEW").to_dict()
    result = service.reconcile_external_sells(positions(("OTHER-A", 100), ("OTHER-B", 200)), [])
    assert result and result[0]["status"] == "RECONCILE_REQUIRED"
    assert result[0]["trade_id"] == "HDB-NEW"
    assert trades.get("HDB-NEW").to_dict() == before and not queue.list_all()
