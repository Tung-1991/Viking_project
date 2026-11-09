"""Read-only SELL results from the same acquisition-cost allocation as history."""
from math import isfinite
from datetime import datetime

from .daily_costs import accounted_order_rows
from .trade_history import history_groups, history_datetime


def sell_pnl_projection(journal, broker_by_mode, cycles, intents):
    """Map exact request IDs to accounted sales, without using current quotes."""
    result = {}
    parents = {(cycle.execution_mode, cycle.id): cycle for cycle in cycles}
    for mode in {item.execution_mode for item in intents if item.side == "SELL" and item.filled_quantity > 0}:
        requests = [item for item in intents if item.execution_mode == mode and item.side == "SELL" and item.filled_quantity > 0]
        broker = [*accounted_order_rows(intents, mode), *broker_by_mode.get(mode, ())]
        groups = history_groups(journal, broker, cycles, mode, day_limit=len(journal) + len(broker) + 1, intents=intents)
        orders = [(trade["trade_id"], order) for day in groups for trade in day["trades"] for order in trade["events"]
                  if order["side"] == "SELL" and order["filled"] > 0]
        for intent in requests:
            parent = parents.get((mode, intent.trade_id))
            if (parent is None or parent.symbol != intent.symbol
                    or intent.loan_package_id and intent.loan_package_id != parent.loan_package_id):
                continue
            if intent.details.get("fill_accounting_reconcile_required") or intent.details.get("unaccounted_fill_quantity"):
                continue
            ids = {value for value in [intent.broker_order_id, *intent.broker_order_ids] if value}
            matches = [order for trade_id, order in orders if trade_id == intent.trade_id and order["symbol"] == intent.symbol
                       and (set(order["cache_ids"]) == {intent.id} or not order["cache_ids"] and order["values"][1] in ids)]
            if (not matches or sum(order["filled"] for order in matches) != intent.filled_quantity
                    or any(order["reconcile"] or order["pnl"] is None for order in matches)):
                continue
            basis = sum(order["pnl_basis"] for order in matches) if all(order["pnl_basis"] is not None for order in matches) else None
            gross = sum(order["gross_pnl"] for order in matches) if all(order["gross_pnl"] is not None for order in matches) else None
            fees = {field: sum(order["cost_parts"][field] for order in matches) if all(
                name not in order["missing_costs"] for order in matches) else None
                for field, name in (("fee", "phí"), ("tax", "thuế"))}
            result[mode, intent.id] = dict(pnl=sum(order["pnl"] for order in matches), basis=basis, gross=gross,
                pending=any(order["pnl_pending"] for order in matches), **fees,
                fill_price=sum(order["filled"] * order["fill_price_vnd"] for order in matches) / intent.filled_quantity / 1000
                    if all(order["fill_price_vnd"] > 0 for order in matches) else None,
                detail="\n\n".join(order["detail"] for order in matches))
    return result


def sell_pnl_text(value, *, waiting=False):
    if value is None:
        return "PnL CHỐT: ĐANG TÍNH" if waiting else "PnL CHỐT: THIẾU DỮ LIỆU"
    pending = value["pending"]
    amount = value["gross"] if pending else value["pnl"]
    if amount is None or not isfinite(amount):
        return "PnL CHỐT: THIẾU DỮ LIỆU"
    basis = value["basis"]
    pct = f" ({amount / basis * 100:+.2f}%)" if basis is not None and basis > 0 else ""
    return f"PnL CHỐT {amount:+,.0f}đ{pct} · {'TRƯỚC PHÍ' if pending else 'SAU PHÍ'}"


def realized_account_pnl(journal, broker, cycles, intents, mode, start, end):
    """Sum sold-share results in the display period, never the remaining position."""
    lower, upper = history_datetime(start), history_datetime(end)
    groups = history_groups(journal, broker, cycles, mode,
                           day_limit=len(journal) + len(broker) + 1, intents=intents)
    parents = {cycle.id: cycle for cycle in cycles if cycle.execution_mode == mode}
    invalid = {row.get("trade_id") for row in journal if str(row.get("execution_mode", "")).upper() == mode
               and (parent := parents.get(row.get("trade_id"))) is not None
               and (row.get("symbol") != parent.symbol or row.get("loan_package_id")
                    and str(row["loan_package_id"]) != parent.loan_package_id)}
    net, gross, pending, missing, count = 0., 0., False, 0, 0
    covered, lines = set(), []
    for day in groups:
        for trade in day["trades"]:
            for order in trade["events"]:
                if order["side"] != "SELL" or not order["filled"]:
                    continue
                covered.add(trade["trade_id"])
                slices = order["pnl_fills"]
                times = order["fill_times"]
                if order["pnl_averaged"] and times:
                    if not any(lower < at <= upper for at in times):
                        continue
                    if not all(lower < at <= upper for at in times):
                        missing += 1
                        lines.append(f"{order['symbol']}: thiếu giá từng khớp để tách PnL qua kỳ.")
                        continue
                if slices:
                    selected = [part for part in slices if lower < part["at"] <= upper]
                    if not selected:
                        continue
                    value = sum(part["pnl"] for part in selected)
                    before_fees = sum(part["gross"] for part in selected)
                else:
                    if not times:
                        times = [order["fill_end"] if order["fill_end"].year > 1 else order["first"]]
                    if datetime.min in times:
                        missing += 1
                        lines.append(f"{order['symbol']}: thiếu ngày giờ khớp SELL.")
                        continue
                    if not any(lower < at <= upper for at in times):
                        continue
                    value, before_fees = order["pnl"], order["gross_pnl"]
                    if not all(lower < at <= upper for at in times):
                        value = before_fees = None  # No evidence to split an old multi-day aggregate.
                count += 1
                pending |= order["pnl_pending"]
                if value is None or before_fees is None or order["reconcile"] or trade["trade_id"] in invalid:
                    missing += 1
                    lines.append(f"{order['symbol']} SELL #{order['values'][1]}: thiếu bằng chứng phân bổ.")
                    continue
                net += value
                gross += before_fees
                lines.append(f"{order['symbol']} SELL #{order['values'][1]}: "
                             f"{before_fees:+,.0f}đ trước phí; {value:+,.0f}đ theo phí đã ghi.")
    for cycle in cycles:
        if (cycle.execution_mode == mode and cycle.sold_quantity > 0 and cycle.id not in covered
                and (cycle.status != "CLOSED" or start < cycle.closed_at <= end)):
            missing += 1
            lines.append(f"{cycle.symbol}: thiếu lịch sử/ngày khớp SELL của vị thế {cycle.id[:8]}.")
    return dict(amount=None if missing else gross if pending else net, net=net, gross=gross,
                pending=pending, missing=missing, orders=count, hint="\n".join(lines))
