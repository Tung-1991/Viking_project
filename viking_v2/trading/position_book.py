"""Project broker totals onto owned BUY positions without changing the ledger."""
from datetime import datetime, timedelta

from .. import config
from .market import VN_TZ, stock_is_sellable_after_settlement


def _quantity(row, key="openQuantity"):
    return max(0, int(float(row.get(key, row.get("quantity", 0) if key == "openQuantity" else 0) or 0)))


def _board(row, value):
    value = float(value or 0)
    return value / 1000 if row.get("price_unit") == "VND" or value >= 1000 else value


def settled_quantity(cycle, now, working_dates=None):
    """A broker's aggregate sellable stock cannot settle another BUY's new shares."""
    if not cycle.independent_entry:
        return cycle.open_quantity
    settled = 0
    for fill in cycle.buy_fills:
        bought = datetime.fromtimestamp(float(fill["at"]), VN_TZ)
        if working_dates is not None:
            dates = sorted({str(day)[:10] for day in working_dates if str(day)[:10] > bought.date().isoformat()})
            if len(dates) < 2:
                continue
            day = dates[1]
        else:
            day, count = bought.date(), 0
            while count < 2:
                day += timedelta(days=1)
                if day.weekday() < 5 and day.isoformat() not in config.DEFAULT_VN_TRADING_HOLIDAYS:
                    count += 1
        if stock_is_sellable_after_settlement(day, now):
            settled += int(fill["quantity"])
    return min(cycle.open_quantity, max(0, settled - cycle.sold_quantity))


def position_rows(positions, cycles, mode, *, now=None, working_dates=None, orders=()):
    """Split aggregate rows; preserve external shares and each broker quantity once.

    Explicit trade IDs (PAPER/identified lots) are authoritative. Unscoped stock
    is allocated oldest first, bounded by the local fill ledger and settlement.
    A short broker snapshot never grants permission to sell either position.
    """
    now = now or datetime.now(VN_TZ)
    active = sorted((c for c in cycles if c.execution_mode == mode and c.status == "OPEN" and c.open_quantity > 0),
                    key=lambda c: (c.opened_at, c.id))
    rows = [dict(row) for row in positions if isinstance(row, dict)]
    legacy_symbols = {cycle.symbol for cycle in active if not cycle.independent_entry
                      and sum(other.symbol == cycle.symbol for other in active) == 1}
    untouched = [row for row in rows if str(row.get("symbol", "")).upper() in legacy_symbols]
    rows = [row for row in rows if str(row.get("symbol", "")).upper() not in legacy_symbols]
    active = [cycle for cycle in active if cycle.symbol not in legacy_symbols]
    quantities = [_quantity(row) for row in rows]
    sellable = [min(q, _quantity(row, "tradeQuantity")) for q, row in zip(quantities, rows)]
    result = list(untouched)
    owned_ids = {cycle.id for cycle in active}
    reserved = {}
    for order in orders:
        if order.side == "SELL" and order.execution_mode == mode and order.status in {
                "WORKING", "PARTIAL", "UNKNOWN", "CANCEL_PENDING", "REPLACE_PENDING"}:
            reserved[order.trade_id] = reserved.get(order.trade_id, 0) + order.remaining_quantity
    for cycle in active:
        candidates = [i for i, row in enumerate(rows)
                      if str(row.get("symbol", "")).upper() == cycle.symbol
                      and (not cycle.loan_package_id or str(row.get("loanPackageId", "")) == cycle.loan_package_id)
                      and (row.get("tradeId") not in owned_ids or row["tradeId"] == cycle.id)
                      and (not cycle.deal_id or str(row.get("id", row.get("positionId", ""))) == cycle.deal_id)]
        if not candidates:
            continue
        total_held = sum(c.open_quantity for c in active if c.symbol == cycle.symbol
                         and (not cycle.loan_package_id or c.loan_package_id == cycle.loan_package_id))
        total_broker = sum(_quantity(row) for row in rows if str(row.get("symbol", "")).upper() == cycle.symbol
                           and (not cycle.loan_package_id or str(row.get("loanPackageId", "")) == cycle.loan_package_id))
        missing = total_broker < total_held
        sole_owner = total_broker == cycle.open_quantity and sum(
            other.symbol == cycle.symbol and (not cycle.loan_package_id or other.loan_package_id == cycle.loan_package_id)
            for other in active) == 1
        remaining, owned, can_sell = cycle.open_quantity, 0, 0
        eligible = max(0, settled_quantity(cycle, now, working_dates) - reserved.get(cycle.id, 0))
        for i in candidates:
            take = min(remaining, quantities[i])
            available = min(take, sellable[i], max(0, cycle.open_quantity - reserved.get(cycle.id, 0) - can_sell))
            if rows[i].get("tradeId") not in owned_ids and not sole_owner:
                available = min(available, max(0, eligible - can_sell))
            if missing:
                available = 0
            quantities[i] -= take
            # Consume each share of broker sellable once; committed SELLs of
            # another position and unsettled fills cannot use this free pool.
            sellable[i] -= available
            owned += take
            can_sell += available
            remaining -= take
        if missing:
            owned = cycle.open_quantity
        if owned:
            row = dict(rows[candidates[0]])
            market = _board(row, row.get("marketPrice", row.get("price", cycle.avg_entry_price)))
            if not (len(candidates) == 1 and row.get("tradeId") == cycle.id and _quantity(row) == owned):
                # A pooled broker break-even/fee is not evidence of this BUY's
                # own costs. The UI retains its cycle fees and gross PnL.
                for field in ("breakEvenPrice", "buyFee", "fee"):
                    row.pop(field, None)
            row.update(tradeId=cycle.id, positionId=cycle.id, openQuantity=owned,
                       quantity=owned, tradeQuantity=can_sell, costPrice=cycle.avg_entry_price,
                       averagePrice=cycle.avg_entry_price, marketPrice=market, price_unit="BOARD",
                       source=cycle.source, _broker_shortfall=missing,
                       _broker_id=rows[candidates[0]].get("id", rows[candidates[0]].get("positionId", "")))
            result.append(row)
    for i, row in enumerate(rows):
        if quantities[i] > 0:
            result.append({**row, "openQuantity": quantities[i], "quantity": quantities[i],
                           "tradeQuantity": min(quantities[i], sellable[i]), "_external_position": True})
    return result


def position_decision(raw, trade_id):
    if not isinstance(raw, dict):
        return raw
    details = raw.get("details") or {}
    children = details.get("position_decisions")
    if isinstance(children, dict) and trade_id:
        return children.get(trade_id)
    return raw
