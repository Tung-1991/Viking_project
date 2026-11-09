"""Read-only position context for technical alerts; never infer a fill from a signal."""
from math import isfinite

from ..trading.orders import FINAL_STATUSES
from ..trading.portfolio import available_to_sell, position_quantity
from .position_break_even import position_break_even, break_even_caption


def order_fill_price(intent):
    """Average only the request's accounted fills, including an overnight remainder."""
    if intent.filled_quantity <= 0:
        return None
    try:
        parts = []
        for archive in intent.details.get("buy_remainder_history") or []:
            parts.extend((archive.get("broker_progress") or {}).values())
        current = dict(intent.details.get("broker_progress") or {})
        # A POST can already contain a fill before the first GET reconciliation.
        if intent.broker_filled_quantity > 0 and intent.broker_order_id not in current:
            current[intent.broker_order_id] = {
                "filled": intent.broker_filled_quantity, "notional": intent.broker_notional_logged}
        parts.extend(current.values())
        positive = [row for row in parts if float(row.get("filled", 0) or 0) > 0]
        if (positive and sum(float(row["filled"]) for row in positive) == intent.filled_quantity
                and all(isfinite(float(row.get("notional", 0))) and float(row.get("notional", 0)) > 0
                        for row in positive)):
            total = sum(float(row["notional"]) for row in positive)
            return total / intent.filled_quantity / 1000 if isfinite(total) else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        pass
    return None  # A signal, reservation price or LO limit is never a fill price.


def sale_financial_context(intent, cycle=None, accounting=None):
    """Freeze request-level acquisition cost; never use today's quote as a fill."""
    context = {}
    allocation = intent.details.get("exit_allocation") or {}
    if (cycle is None or cycle.id != intent.trade_id or cycle.symbol != intent.symbol
            or cycle.execution_mode != intent.execution_mode
            or intent.loan_package_id and cycle.loan_package_id != intent.loan_package_id):
        return context
    entry = allocation.get("entry_price")
    if not intent.filled_quantity:
        entry = entry or cycle.avg_entry_price
        if isinstance(entry, (int, float)) and isfinite(entry) and entry > 0:
            context["entry_price"] = entry
        return context
    if intent.status == "UNKNOWN" or intent.details.get("fill_accounting_reconcile_required") or intent.details.get("unaccounted_fill_quantity"):
        return context
    fill = order_fill_price(intent)
    if (accounting and accounting.get("basis") and accounting.get("gross") is not None
            and isfinite(accounting["basis"]) and accounting["basis"] > 0
            and isfinite(accounting["gross"])):
        context.update(entry_price=accounting["basis"] / intent.filled_quantity / 1000,
                       basis=accounting["basis"], gross=accounting["gross"],
                       net=None if accounting["pending"] else accounting["pnl"],
                       fill_price=accounting.get("fill_price"))
        return context
    if fill is None:
        return context
    # A sole SELL's acquired cost can be recovered exactly from the ledger,
    # even if BUY fills interleaved. Do not apportion previous sales' PnL here.
    if (cycle.sold_quantity == intent.filled_quantity
            and abs(cycle.sell_notional - fill * intent.filled_quantity * 1000) <= 1):
        basis = cycle.buy_notional - cycle.avg_entry_price * cycle.open_quantity * 1000
    elif (isinstance(entry, (int, float)) and isfinite(entry) and entry > 0
          and cycle.entry_quantity == allocation.get("entry_quantity")):
        basis = entry * intent.filled_quantity * 1000
    else:
        return context
    if isfinite(basis) and basis > 0:
        context.update(entry_price=basis / intent.filled_quantity / 1000, basis=basis,
                       gross=fill * intent.filled_quantity * 1000 - basis, net=None)
    return context


def closed_sale_context(cycle, intent):
    """Keep the last SELL request separate from the complete cycle's totals."""
    if (cycle.status != "CLOSED" or cycle.open_quantity != 0 or intent is None
            or intent.side != "SELL" or intent.symbol != cycle.symbol
            or intent.execution_mode != cycle.execution_mode or intent.trade_id != cycle.id):
        return {}
    quantity = intent.filled_quantity
    if quantity <= 0 or quantity > cycle.sold_quantity:
        return {}
    context = {"quantity": quantity, "previous_quantity": cycle.sold_quantity - quantity}
    try:
        progress = intent.details.get("broker_progress") or {}
        progress = dict(progress) if isinstance(progress, dict) else {}
        if intent.broker_order_id and intent.broker_order_id not in progress and intent.broker_filled_quantity > 0:
            progress[intent.broker_order_id] = {"filled": intent.broker_filled_quantity,
                                              "notional": intent.broker_notional_logged}
        parts = [row for row in progress.values()
                 if isinstance(row, dict) and float(row.get("filled", 0) or 0) > 0]
        # Reissued orders belong to the same request. Its notional must cover
        # exactly its filled shares before we show a price for this last sale.
        filled = sum(float(row.get("filled", 0)) for row in parts)
        notional = sum(float(row.get("notional", 0)) for row in parts)
        valid = (parts and filled == quantity and all(
            isfinite(float(row.get("notional", 0))) and float(row.get("notional", 0)) > 0 for row in parts))
        if not valid and intent.broker_filled_quantity == quantity and intent.broker_notional_logged > 0:
            notional, valid = intent.broker_notional_logged, True
        if not valid and intent.source == "EXTERNAL_DNSE":
            price = float(intent.details.get("fill_price", 0))
            notional, valid = price * quantity * 1000, isfinite(price) and price > 0
        if valid and isfinite(notional) and 0 < notional <= cycle.sell_notional + 1:
            context["price"] = notional / quantity / 1000
            previous = context["previous_quantity"]
            if previous and cycle.sell_notional > notional:
                context["previous_price"] = (cycle.sell_notional - notional) / previous / 1000
    except (TypeError, ValueError, OverflowError):
        pass  # Quantity remains known even when an old price audit is missing.
    return context


def position_notice_context(symbol, mode, *, cycles=(), positions=None, intents=()):
    symbol, mode = str(symbol).upper(), str(mode).upper()
    trades = [row for row in cycles if row.symbol == symbol and row.execution_mode == mode
              and row.entry_quantity > 0]
    active = [row for row in trades if row.open_quantity > 0]
    latest = max(trades, key=lambda row: row.opened_at, default=None)
    rows = [row for row in positions or [] if str(row.get("symbol", "")).upper() == symbol]
    if active:
        packages = {row.loan_package_id for row in active if row.loan_package_id}
        if packages:
            rows = [row for row in rows if str(row.get("loanPackageId", "")) in packages]
        held = sum(row.open_quantity for row in active)
        bought, sold = sum(row.entry_quantity for row in active), sum(row.sold_quantity for row in active)
    elif latest:
        held, bought, sold = latest.open_quantity, latest.entry_quantity, latest.sold_quantity
    elif positions is not None:
        held, bought, sold = sum(position_quantity(row) for row in rows), 0, None
    else:
        return None
    pending = [row for row in intents if row.symbol == symbol and row.execution_mode == mode
               and row.side == "SELL" and row.status not in FINAL_STATUSES]
    sellable = None
    if positions is not None and rows:
        try:
            if all(isfinite(float(row["tradeQuantity"])) and float(row["tradeQuantity"]) >= 0 for row in rows):
                sellable = min(held, available_to_sell(rows, symbol))
        except (KeyError, TypeError, ValueError, OverflowError):
            pass  # Missing broker availability is not evidence of T+ stock.
    break_even = (position_break_even(rows[0], mode) if len(rows) == 1 else
                  {"price": None, "source": "MULTIPLE"} if len(rows) > 1 else position_break_even({}, mode))
    return {"held_quantity": held, "bought_quantity": bought, "sold_quantity": sold,
            "break_even": break_even, "execution_mode": mode,
            "sellable_quantity": sellable,
            "pending_sell_quantity": sum(row.remaining_quantity for row in pending),
            "pending_sell_status": sorted({row.status for row in pending}),
            "pending_sell_pct": sorted({float(row.details["sell_share_pct"]) for row in pending
                                        if row.details.get("sell_share_pct") is not None})}


def position_notice_lines(context):
    if not context:
        return []
    held, bought, sold = context["held_quantity"], context["bought_quantity"], context["sold_quantity"]
    lines = [f"Vị thế app: đang giữ {held:,} CP"]
    if held > 0:
        lines[0] += " · " + break_even_caption(context.get("break_even"), context.get("execution_mode", "REAL"))
    maximum = context.get("entry_orders_max")
    if maximum is not None:
        used = int(context.get("entry_orders_used", 0))
        lines.append(f"Lượt BUY khớp/chờ: {used}/{int(maximum)} · Còn {max(0, int(maximum) - used)} lượt")
    if sold is not None:
        lines[0] += f" · Đã bán khớp {sold:,} CP"
        if bought > 0 and sold > 0:
            lines[0] += f" ({sold / bought * 100:.2f}% của {bought:,} CP đã mua)"
    sellable = context.get("sellable_quantity")
    if sellable is not None and held > 0:
        lines.append(f"Bán được {sellable:,} CP · Chờ cổ về {max(0, held - sellable):,} CP")
    pending = context.get("pending_sell_quantity", 0)
    if pending:
        statuses = {"WAITING_SETTLEMENT": "CHỜ CỔ VỀ", "WAITING_TOKEN": "CHỜ OTP", "PENDING": "CHỜ GỬI",
                    "WORKING": "CHỜ KHỚP", "PARTIAL": "KHỚP MỘT PHẦN", "UNKNOWN": "CHỜ ĐỐI SOÁT",
                    "CANCEL_PENDING": "CHỜ HUỶ", "SENDING": "ĐANG GỬI"}
        status = "/".join(statuses.get(value, value) for value in context.get("pending_sell_status", []))
        pct = "/".join(f"{value:g}%" for value in context.get("pending_sell_pct", []))
        lines.append(f"SELL còn chờ {pending:,} CP · {status}" + (f" · Tỷ lệ yêu cầu {pct}" if pct else ""))
        lines.append("Phần SELL đang chờ chưa được tính là đã bán.")
    return lines
