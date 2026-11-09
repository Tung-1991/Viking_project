"""Money spent on today's filled orders, projected without changing accounting."""
from datetime import datetime
from math import isfinite

from .. import config
from ..trading.market import VN_TZ
from .trade_history import history_datetime, history_groups


def accounted_order_rows(orders, mode):
    """Reuse durable filled notional when an old CSV omitted its fill price."""
    rows = []
    for order in orders:
        if order.execution_mode != mode or order.filled_quantity <= 0:
            continue
        if order.details.get("fill_accounting_reconcile_required") or order.details.get("unaccounted_fill_quantity"):
            continue
        progress = order.details.get("broker_progress") or {}
        if (not progress and order.broker_order_id and order.broker_notional_logged > 0
                and len(order.broker_order_ids) <= 1 and not order.details.get("buy_remainder_history")):
            progress = {order.broker_order_id: dict(filled=order.filled_quantity, notional=order.broker_notional_logged,
                                                  fee=order.broker_fee_logged, tax=order.broker_tax_logged)}
        if not isinstance(progress, dict):
            continue
        for oid, value in progress.items():
            try:
                qty, notional = int(value.get("filled", 0)), float(value.get("notional", 0))
            except (AttributeError, TypeError, ValueError, OverflowError):
                continue
            if qty <= 0 or qty > order.filled_quantity or not isfinite(notional) or notional <= 0:
                continue
            row = dict(orderId=oid, symbol=order.symbol, side=order.side, quantity=order.quantity,
                       fillQuantity=qty, averagePrice=notional/qty, price_unit="VND",
                       orderStatus=order.status, loanPackageId=order.loan_package_id,
                       createdAt=order.handed_off_at or order.created_at, _projection_source="SỔ KHỚP APP")
            for field in ("fee", "tax"):
                flag = value.get(field + "_known")
                if str(flag).lower() in {"true", "1"} or flag is None and value.get(field, 0):
                    row[field] = value.get(field, 0)
            rows.append(row)
    return rows


def day_costs(journal, broker_rows, mode, *, now=None, fee_rates=None):
    now = now or datetime.now(VN_TZ)
    today = now.astimezone(VN_TZ).date().isoformat()
    cutoff = now.astimezone(VN_TZ).replace(tzinfo=None)
    journal = [row for row in journal if history_datetime(row.get("timestamp")) <= cutoff]
    broker_rows = [row for row in broker_rows if history_datetime(
        row.get("createdAt") or row.get("createdDate"), broker=mode == "REAL") <= cutoff]
    rates = fee_rates or {}
    total, confirmed, provisional, missing = 0., 0., False, 0
    lines = []
    for group in history_groups(journal, broker_rows, [], mode, day_limit=len(journal) + len(broker_rows) + 1):
        for trade in group["trades"]:
            for order in trade["events"]:
                if not order["filled"]:
                    continue
                # Fee corrections retain the original order day. Cross-day
                # partial fills use observed fill dates, never the trade close.
                fills = order["fills"]
                days = {fill[0].date().isoformat() for fill in fills}
                if fills and sum(fill[2] for fill in fills) == order["filled"]:
                    selected = [fill for fill in fills if fill[0].date().isoformat() == today]
                    quantity = sum(fill[2] for fill in selected)
                    notional = sum(fill[2] * fill[3] for fill in selected)
                    fraction = quantity / order["filled"]
                else:
                    quantity = order["filled"] if order["day"] == today else 0
                    notional = quantity * order["fill_price_vnd"]
                    fraction = 1.
                if not quantity:
                    continue
                parts = order["cost_parts"]
                unknown = order["missing_costs"]
                amount = sum(parts.values()) * fraction
                known = amount
                estimated = bool(unknown or len(days) > 1)
                if len(days) > 1 and not unknown:
                    if abs(sum(fill[4] for fill in fills) - sum(parts.values())) < .01:
                        amount = known = sum(fill[4] for fill in selected)
                        estimated = False
                    else:
                        known = 0.
                if unknown:
                    missing += 1
                    symbol = order["symbol"]
                    rate = rates.get((symbol, order["side"]))
                    if rate is None:
                        rate = (config.PAPER_BUY_FEE_RATE if order["side"] == "BUY"
                                else config.PAPER_SELL_FEE_RATE)
                    if not notional or not isfinite(float(rate)):
                        return dict(day=today, amount=None, confirmed=confirmed, estimated=True,
                                    hint="Chưa có giá/khối lượng khớp để tính tiền phí ngày; không dùng giá đặt thay thế.")
                    if "phí" in unknown:
                        amount += notional * float(rate) - parts["fee"] * fraction
                        known -= parts["fee"] * fraction
                    if "thuế" in unknown:
                        amount += notional * config.PAPER_SELL_TAX_RATE - parts["tax"] * fraction
                        known -= parts["tax"] * fraction
                total += amount
                confirmed += known
                provisional |= estimated
                lines.append(f"{order['symbol']} {order['side']} · {quantity:,} CP · "
                             f"{'~' if estimated else ''}{amount:,.0f}đ")
    return dict(day=today, amount=total, confirmed=confirmed, estimated=provisional,
                missing_orders=missing, hint="\n".join(lines))
