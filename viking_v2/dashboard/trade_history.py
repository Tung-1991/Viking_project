"""Read-only history projections; broker observations never change the ledger."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import re
from typing import Any

from ..trading.market import VN_TZ
from ..connections.dnse.costs import order_costs, order_day
from .view import _display_price, _number, _price_unit


def history_datetime(value: Any, *, broker: bool = False) -> datetime:
    try:
        if float(value) > 0:
            return datetime.fromtimestamp(float(value), VN_TZ).replace(tzinfo=None)
    except (TypeError, ValueError, OSError, OverflowError):
        pass
    text = str(value or "").strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%d/%m/%Y %H:%M:%S")
        except ValueError:
            return datetime.min
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc if broker else VN_TZ)
    return parsed.astimezone(VN_TZ).replace(tzinfo=None)


def order_identity(order_id: Any, timestamp: datetime, symbol: Any, side: Any) -> tuple[str, ...]:
    """DNSE reuses plain IDs daily; the date prefix is authoritative."""
    identity = str(order_id or "").strip()
    day = timestamp.strftime("%Y%m%d") if timestamp != datetime.min else ""
    match = re.fullmatch(r"(\d{8})_(.+)", identity)
    if match:
        day, identity = match.groups()
    direction = {"NB": "BUY", "NS": "SELL"}.get(str(side).upper(), str(side).upper())
    return day, identity, str(symbol or "").upper(), direction


def fee_known(row: dict[str, Any], field: str = "fee") -> bool:
    flag = row.get(f"{field}_known")
    if flag not in (None, ""):
        return str(flag).lower() in {"true", "1"}
    return (_number(row.get(field)) != 0
            or row.get("_source") != "CSV" and row.get(field) not in (None, ""))


def fill_delta(row: dict[str, Any]) -> int:
    if _status(row) == "COST_ADJUSTMENT":
        return 0
    value = row.get("fill_delta_quantity")
    return max(0, int(_number(value if value not in (None, "") else row.get("filled_quantity"))))


def _status(row: dict[str, Any]) -> str:
    value = re.sub(r"[ _-]", "", str(row.get("broker_status") or row.get("queue_status") or "").upper())
    return {"MATCHED": "FILLED", "PARTIALLYFILLED": "PARTIAL", "PARTIALFILLED": "PARTIAL",
            "CANCELED": "CANCELLED", "PENDINGCANCEL": "CANCEL_PENDING", "CANCELPENDING": "CANCEL_PENDING",
            "PENDINGREPLACE": "REPLACE_PENDING", "REPLACEPENDING": "REPLACE_PENDING",
            "COSTADJUSTMENT": "COST_ADJUSTMENT"}.get(value, value)


def _caption(status: str) -> str:
    return {"FILLED": "KHỚP HẾT", "PARTIAL": "KHỚP MỘT PHẦN", "PENDING": "CHỜ KHỚP",
            "NEW": "CHỜ KHỚP", "WORKING": "CHỜ KHỚP", "CANCELLED": "ĐÃ HỦY",
            "EXPIRED": "HẾT HIỆU LỰC", "REJECTED": "TỪ CHỐI", "FAILED": "LỖI",
            "CANCEL_PENDING": "CHỜ XÁC NHẬN HỦY", "REPLACE_PENDING": "CHỜ XÁC NHẬN SỬA",
            "UNKNOWN": "CHỜ ĐỐI SOÁT", "SENDING": "ĐANG GỬI", "QUEUED": "CHƯA GỬI",
            "COST_ADJUSTMENT": "ĐỐI SOÁT PHÍ"}.get(status, status or "CHƯA RÕ")


def _money(value: Any) -> str:
    return f"{round(_number(value)):,}"


def _stamp(value: datetime) -> str:
    return value.strftime("%d/%m/%Y %H:%M:%S") if value != datetime.min else "Chưa có thời gian"


def _day(value: datetime) -> str:
    return value.strftime("%Y-%m-%d") if value != datetime.min else "0000-00-00"


def _cost_text(costs: float, pending: bool, api_error: bool = False, http_status: str = "") -> str:
    wait = (f"LỖI API {http_status}" if http_status else "LỖI API PHÍ") if api_error else "CHỜ DNSE"
    return (_money(costs) + (" + LỖI API" if api_error else " + CHỜ")) if costs and pending else wait if pending else _money(costs)


def history_totals(groups: list[dict]) -> dict:
    """Sum displayed day/trade projections once, never their audit children."""
    trades = [trade for day in groups for trade in day.get("trades", [])]
    orders = [order for trade in trades for order in trade.get("events", [])]
    realized = [trade for trade in trades if trade.get("pnl") is not None]
    missing = any(trade.get("pnl_missing", False) for trade in trades)
    known = sum(trade["pnl"] for trade in realized)
    days = sorted(day["id"][4:] for day in groups
                  if str(day.get("id", "")).startswith("day:") and day["id"][4:] != "0000-00-00")
    return dict(pnl=None if missing or not realized else known, known_pnl=known,
        pnl_missing=missing, pnl_pending=any(trade.get("pnl_pending", False) for trade in realized),
        costs=sum(trade.get("costs", 0) for trade in trades),
        pending_fee=any(trade.get("pending_fee", False) for trade in trades),
        cost_api_errors=sum(bool(order.get("cost_api_error")) for order in orders),
        bought=sum(order.get("filled", 0) for order in orders if order.get("side") == "BUY"),
        sold=sum(order.get("filled", 0) for order in orders if order.get("side") == "SELL"),
        unknown_fills=sum(order.get("fill_known") is False for order in orders),
        order_count=len(orders), day_count=len(groups), start=days[0] if days else "", end=days[-1] if days else "")


def _cost_breakdown(orders: list[dict]) -> str:
    parts = [order["cost_components"] for order in orders if order.get("cost_components") and order["filled"]]
    if not parts:
        return ""
    text = (f"Phí DNSE: {_money(sum(part['dnse'] for part in parts))} đ · "
            f"Phí Sở: {_money(sum(part['exchange'] for part in parts))} đ · "
            f"Thuế: {_money(sum(part['tax'] for part in parts))} đ.")
    if len(parts) != sum(bool(order["filled"]) for order in orders):
        text += " Chỉ cộng các lệnh đã đủ thông tin tách phí; còn lệnh chưa tách đủ."
    return text


def _pnl_text(value: float | None, pending: bool = False, *, empty: str = "CHƯA CHỐT") -> str:
    return _money(value) + (" *" if pending else "") if value is not None else empty


REASON_LABELS = {
    "STOP_LOSS": "SL · Cắt lỗ",
    "TAKE_PROFIT": "TP · Chốt lời",
    "INDICATOR_EXIT": "E · Thoát theo chỉ báo",
    "SELL_SIGNAL": "E · Tín hiệu bán",
    "NORMAL_PROTECTION": "ARM · Bảo vệ lãi",
    "DYNAMIC_PROTECTION": "DYNAMIC · Bảo vệ lãi",
    "PRICE_PROTECTION": "PROTECT · Bảo vệ theo giá",
    "MANUAL_CLOSE_SELECTED": "Bán tay · Bán đã chọn",
    "MANUAL_SELL": "Bán tay",
    "MANUAL_BUY": "Mua tay",
    "MANUAL_ORDER": "Đặt lệnh tay",
    "OPERATOR_ARMED_BUY": "Mua tay · Bật mua từ lệnh tham khảo",
    "ENTRY_EMA_RSI": "Mua · Tín hiệu EMA/RSI",
    "BUY_SIGNAL": "Mua · Tín hiệu BUY",
    "ENTRY": "Mua · Tín hiệu vào lệnh",
}


def _reason_text(reason: str) -> str:
    # Only translate stored evidence. Never infer an exit from today's rule or
    # price, or treat FILLED/CANCELLED as the reason the order was created.
    return " + ".join(REASON_LABELS.get(part.strip(), part.strip())
                      for part in reason.split("+") if part.strip())


def _reason_summary(reasons: tuple[str, ...]) -> str:
    if not reasons:
        return "Chưa lưu lý do"
    text = _reason_text(reasons[0]) if len(reasons) == 1 else f"Nhiều lý do ({len(reasons)})"
    text = " ".join(text.split())
    return text if len(text) <= 60 else text[:59] + "…"


def _set_order_reasons(order: dict[str, Any], requests: list[Any]) -> None:
    reasons = tuple(dict.fromkeys([*order["reasons"],
                                  *(str(request.reason).strip() for request in requests if request.reason.strip())]))
    order["reasons"] = reasons
    caption = _reason_summary(reasons)
    detail = ("Lý do đặt lệnh: " + "; ".join(_reason_text(reason) for reason in reasons)
              + "\nMã lý do đã lưu: " + "; ".join(reasons) if reasons else
              "Lý do đặt lệnh: Chưa lưu lý do; không suy đoán từ trạng thái khớp/hủy hoặc cấu hình hiện tại.")
    order["values"] = (*order["values"], caption)
    order["detail"] += "\n" + detail
    for event in order["details"]:
        event["values"] = (*event["values"], caption)
        event["detail"] += "\n" + detail


def _average_order_fills(orders: list[dict[str, Any]]) -> dict[str, list[tuple]]:
    """Use confirmed order averages only when all entries ended before exits.

    Old CSV schemas omit per-fill prices. DNSE's average is sufficient for a
    completed entry block, but cannot reconstruct interleaved scale-in/sells.
    These are accounting inputs, never fabricated journal events/timestamps.
    """
    buys = [order for order in orders if order["side"] == "BUY" and order["filled"]]
    sells = [order for order in orders if order["side"] == "SELL" and order["filled"]]
    if (not buys or not sells or any(order["fill_end"] == datetime.min for order in buys)
            or any(order["first"] == datetime.min for order in sells)
            or max(order["fill_end"] for order in buys) > min(order["first"] for order in sells)
            or any(order["fill_price_vnd"] <= 0 for order in [*buys, *sells])):
        return {}
    return {order["id"]: [(order["fill_end"] if order["fill_end"] != datetime.min else order["first"],
                           0, order["filled"], order["fill_price_vnd"], order["costs"])]
            for order in [*buys, *sells]}


def _realized_order_pnl(orders: list[dict[str, Any]], cycle: Any) -> None:
    """Allocate the actual acquisition cost/fees to sold shares, display only.

    Replay dated local fill deltas, not order creation times or cumulative DNSE
    mirrors. Missing/interleaved evidence must never invent a per-sell basis.
    """
    sales = [order for order in orders if order["side"] == "SELL" and order["filled"] > 0]
    filled = [order for order in orders if order["filled"] > 0]
    pending = any(order["pending_fee"] for order in filled)
    for order in orders:
        order.update(pnl=None, pnl_pending=pending, pnl_missing=False, pnl_basis=None, gross_pnl=None,
                     pnl_fills=[], pnl_averaged=False)
        values = list(order["values"])
        values[7] = ("LỆNH MUA" if order["side"] == "BUY" else "CHƯA KHỚP"
                     if not order["filled"] and order["fill_known"] else "THIẾU DỮ LIỆU")
        order["values"] = tuple(values)
        if order["side"] == "SELL" and order["filled"] > 0:
            order["pnl_missing"] = True
    if not sales:
        return

    bought = sum(order["filled"] for order in filled if order["side"] == "BUY")
    sold = sum(order["filled"] for order in sales)
    covered = bool(cycle and bought == cycle.entry_quantity and sold == cycle.sold_quantity)
    complete = all(sum(fill[2] for fill in order["fills"]) == order["filled"] for order in filled)
    reconciled = not any(order["reconcile"] for order in filled)
    average_fills = _average_order_fills(filled) if not complete and reconciled else {}
    accounting_fills = average_fills or {order["id"]: order["fills"] for order in filled}
    computed, explanations = {}, {}
    if (complete or average_fills) and reconciled and (cycle is None or covered):
        events = sorted(((*fill[:2], order["id"], fill[2], fill[3], fill[4])
                         for order in filled for fill in accounting_fills[order["id"]]))
        by_id = {order["id"]: order for order in filled}
        fill_costs = {order["id"]: sum(fill[4] for fill in accounting_fills[order["id"]]) for order in filled}
        fill_notionals = {order["id"]: sum(fill[2] * fill[3] for fill in accounting_fills[order["id"]]) for order in filled}
        quantity, basis, fees, buy_notional, sell_notional = 0, 0., 0., 0., 0.
        allocated, slices = {}, {}
        valid = True
        for _clock, _sequence, key, qty, price_vnd, fill_cost in events:
            order = by_id[key]
            # Preserve the cost of each recorded fill. Any later order-wide
            # correction is apportioned by its executed value, never added twice.
            costs = fill_cost + (order["costs"] - fill_costs[key]) * qty * price_vnd / fill_notionals[key]
            if order["side"] == "BUY":
                quantity += qty
                basis += qty * price_vnd
                buy_notional += qty * price_vnd
                fees += costs
            elif qty <= quantity:
                proportion = qty / quantity
                sold_basis, buy_fees = basis * proportion, fees * proportion
                proceeds = qty * price_vnd
                realized = proceeds - sold_basis - buy_fees - costs
                computed[key] = computed.get(key, 0.) + realized
                slices.setdefault(key, []).append(dict(at=_clock, quantity=qty, pnl=realized,
                                                       gross=proceeds - sold_basis))
                detail = allocated.setdefault(key, [0., 0., 0.])
                detail[0] += proceeds
                detail[1] += sold_basis
                detail[2] += buy_fees
                quantity -= qty
                basis -= sold_basis
                fees -= buy_fees
                sell_notional += proceeds
            else:
                valid = False
                break
        if cycle:
            valid = valid and quantity == cycle.open_quantity
            if cycle.buy_notional > 0:
                valid = valid and abs(buy_notional - cycle.buy_notional) <= 1
            if cycle.sell_notional > 0:
                valid = valid and abs(sell_notional - cycle.sell_notional) <= 1
            if cycle.status == "CLOSED":
                target = cycle.net_pnl + cycle.fees_paid - sum(order["costs"] for order in filled)
                valid = valid and abs(sum(computed.values()) - target) <= 1
        if valid:
            for order in sales:
                proceeds, sold_basis, buy_fees = allocated[order["id"]]
                order.update(pnl_basis=sold_basis, gross_pnl=proceeds - sold_basis,
                             pnl_fills=slices[order["id"]], pnl_averaged=bool(average_fills))
                explanations[order["id"]] = (f"PNL lệnh bán = tiền bán {_money(proceeds)} − giá vốn {_money(sold_basis)} "
                    f"− phí mua phân bổ {_money(buy_fees)} − phí/thuế bán {_money(order['costs'])} đ.\n"
                    "Phí mua phân bổ theo số cổ bán; chỉ dùng các lần khớp đã ghi, không dùng giá thị trường.")
                if average_fills:
                    explanations[order["id"]] += ("\nCSV cũ thiếu giá từng lần khớp: dùng giá khớp bình quân đã xác nhận "
                                                  "của từng lệnh; toàn bộ BUY đã ghi nhận trước các SELL. "
                                                  "Không bổ sung sự kiện khớp vào nhật ký.")
        else:
            computed = {}
    # With one exit for the entire closed cycle, its ledger PNL belongs to that
    # single sell even when the older BUY journal has already rotated out.
    if not computed and reconciled and cycle and cycle.status == "CLOSED" and len(sales) == 1:
        order = sales[0]
        if order["filled"] == cycle.sold_quantity == cycle.entry_quantity and cycle.open_quantity == 0:
            computed[order["id"]] = cycle.net_pnl + (cycle.fees_paid - sum(row["costs"] for row in filled) if covered else 0)
            if cycle.buy_notional > 0 and cycle.sell_notional > 0:
                order.update(pnl_basis=cycle.buy_notional, gross_pnl=cycle.sell_notional - cycle.buy_notional)
            explanations[order["id"]] = "PNL toàn lượt lấy từ sổ vị thế: lượt này chỉ có một lệnh bán toàn bộ."
    for order in sales:
        value = computed.get(order["id"])
        order["pnl"] = value
        order["pnl_missing"] = value is None
        values = list(order["values"])
        values[7] = _pnl_text(value, pending, empty="CHỜ ĐỐI SOÁT" if order["reconcile"] else "THIẾU DỮ LIỆU")
        order["values"] = tuple(values)
        order["detail"] += "\n" + (explanations[order["id"]] if value is not None
            else (f"Chưa đủ bằng chứng phân bổ giá vốn: tổng khớp BUY {bought:,} / SELL {sold:,} CP; "
                  f"sổ vị thế mua {cycle.entry_quantity:,} / bán {cycle.sold_quantity:,} CP. "
                  if cycle else "Chưa có sổ vị thế liên kết. ")
                 + "Cần giá từng lần khớp, hoặc giá bình quân xác nhận và bằng chứng BUY hoàn tất trước SELL; không dùng giá đặt.")
        if value is not None and pending:
            order["detail"] += "\n*: PNL tạm tính, còn phí/thuế mua hoặc bán chưa xác nhận."


def _order_projection(identity: tuple[str, ...], snapshots: list[dict[str, Any]], mode: str,
                      trade_id: str) -> dict[str, Any]:
    snapshots.sort(key=lambda row: row["_dt"])
    local = [row for row in snapshots if row["_source"] == "CSV"]
    remote = [row for row in snapshots if row["_source"] != "CSV"]
    statuses = [row for row in snapshots if _status(row) != "COST_ADJUSTMENT"]
    terminal = {"FILLED", "CANCELLED", "EXPIRED", "REJECTED", "FAILED"}
    # A stale Pending mirror cannot erase an observed fill/cancellation.
    latest = max(statuses or snapshots, key=lambda row: (
        _status(row) in terminal, row["_dt"], row["_source"] != "CSV"))
    status, side = _status(latest), str(latest.get("side") or "")
    sizes = [int(_number(row.get("quantity"))) for row in remote if _number(row.get("quantity")) > 0]
    submitted = [int(_number(row.get("broker_quantity"))) for row in local if _number(row.get("broker_quantity")) > 0]
    quantity = (sizes or submitted or [max((int(_number(row.get("quantity"))) for row in snapshots), default=0)])[-1]
    recorded = sum(fill_delta(row) for row in local)
    observed = max((int(_number(row.get("filled_quantity"))) for row in remote), default=0)
    filled = max(recorded, observed)
    fill_known = any(row.get("filled_quantity") not in (None, "")
                     or row.get("fill_delta_quantity") not in (None, "") for row in snapshots)
    if filled and status in {"PENDING", "NEW", "WORKING"}:
        status = "FILLED" if quantity and filled == quantity else "PARTIAL"
    if not filled and status == "FILLED" and all(row.get("filled_quantity") in (None, "") for row in statuses):
        filled = quantity
        fill_known = quantity > 0
    reconcile = (bool(local and observed > recorded) or filled > quantity
                 or status == "FILLED" and (filled != quantity or not quantity)
                 or status in {"CANCELLED", "EXPIRED", "REJECTED", "FAILED"} and filled > 0 and filled == quantity)
    left = max(0, quantity - filled)
    prices = [(fill_delta(row), _number(row.get("fill_price_vnd"))) for row in local
              if fill_delta(row) > 0 and _number(row.get("fill_price_vnd")) > 0]
    priced = sum(qty for qty, _ in prices)
    broker_prices = [row for row in remote if int(_number(row.get("filled_quantity"))) == filled
                     and _number(row.get("average_price")) > 0]
    price = (sum(qty * value for qty, value in prices) / priced / 1000 if priced == filled and filled
             else _number(broker_prices[-1]["average_price"]) if broker_prices else 0)
    limit = next((_price_unit(row.get("limit_price")) if row["_source"] == "CSV" else _number(row.get("limit_price"))
                  for row in reversed(snapshots)
                  if _number(row.get("limit_price")) > 0), 0)
    amounts, unknown = {}, []
    for field in ("fee", "tax"):
        # Broker amounts are cumulative; CSV amounts are deltas/corrections.
        confirmations = [row for row in remote if int(_number(row.get("filled_quantity"))) >= filled
                         and fee_known(row, field)]
        statement = [row for row in confirmations if row['_source'] == 'SAO KÊ DNSE'
                     and int(_number(row.get('filled_quantity'))) == filled]
        known_local = [row for row in local if fee_known(row, field)
                       and (fill_delta(row) > 0 or _status(row) == "COST_ADJUSTMENT")]
        corrections = [row for row in known_local if _status(row) == "COST_ADJUSTMENT"]
        corrected_at = max((row["_dt"] for row in corrections), default=datetime.min)
        missing_local = any(fill_delta(row) > 0 and not fee_known(row, field) and row["_dt"] > corrected_at for row in local)
        local_complete = bool(known_local) and not missing_local and observed <= recorded
        amounts[field] = (_number(statement[-1].get(field)) if statement else
                          sum(_number(row.get(field)) for row in local) if corrections and local_complete
                          else _number(confirmations[-1].get(field)) if confirmations
                          else sum(_number(row.get(field)) for row in local))
        if mode == "REAL" and filled and (field == "fee" or side == "SELL"):
            if not confirmations and not local_complete:
                unknown.append("phí" if field == "fee" else "thuế")
    costs, pending = sum(amounts.values()), bool(unknown)
    valid_times = [row["_dt"] for row in snapshots if row["_dt"] != datetime.min]
    first, last = (min(valid_times), max(valid_times)) if valid_times else (datetime.min, datetime.min)
    day = _day(first)
    if len(identity) >= 4 and identity[0]:
        try:
            day = datetime.strptime(identity[0], "%Y%m%d").strftime("%Y-%m-%d")
        except ValueError:
            pass
    clock = first.strftime("%H:%M:%S") if first != datetime.min else "—"
    caption = _caption(status)
    if reconcile:
        caption = (_caption(status) + " · CHỜ ĐỐI SOÁT" if status in {"CANCELLED", "EXPIRED", "REJECTED", "FAILED"}
                   else "KHỚP · CHỜ ĐỐI SOÁT" if filled else "CHỜ ĐỐI SOÁT")
    elif filled and status in {"CANCELLED", "EXPIRED"}:
        caption += " PHẦN DƯ"
    notes = [f"{_stamp(first)} → {_stamp(last)}", f"Nguồn: {', '.join(dict.fromkeys(row['_source'] for row in snapshots))}"]
    if reconcile:
        notes.append(f"KL khớp nhật ký: {recorded:,} CP; DNSE: {observed:,} CP. Chưa sửa sổ vị thế.")
    if pending:
        notes.append("Chờ DNSE cung cấp " + ", ".join(unknown) + ". PNL chưa đủ chi phí.")
        notes.extend(dict.fromkeys(str(row["cost_issue"]) for row in remote if row.get("cost_issue")))
    api_error = pending and any(str(row.get("cost_issue") or "").startswith("API phí DNSE:") for row in remote)
    http_status = next((match.group(1) for row in remote
                       if (match := re.search(r"API phí DNSE: HTTP (\d{3})", str(row.get("cost_issue") or "")))), "")
    components = next((row for row in reversed(remote) if int(_number(row.get("filled_quantity"))) == filled
                       and row.get("dnse_fee") is not None and row.get("exchange_fee") is not None
                       and abs(row['dnse_fee'] + row['exchange_fee'] - amounts['fee']) < .01), None)
    if components:
        notes.append(f"Phí DNSE: {_money(components['dnse_fee'])} đ · Phí Sở: {_money(components['exchange_fee'])} đ · "
                     f"Thuế: {_money(amounts['tax']) if 'thuế' not in unknown else 'Chưa có'} đ. "
                     "Tổng phí lệnh đã gồm phí Sở, không cộng lần nữa.")
        if components.get("cost_source") == "DNSE_ORDER_RATES":
            notes.append("Nguồn: tỷ lệ phí/thuế DNSE của chính lệnh đã khớp, làm tròn từng khoản đến đồng; "
                         "có thể lệch làm tròn với tổng sao kê. Không dùng biểu phí hiện tại.")
        if components.get('cost_source') == 'DNSE_STATEMENT':
            notes.append('Nguồn phí: sao kê DNSE · ' + str(components.get('statement_source') or '')
                         + '. Đã lưu theo tài khoản; không cộng thêm phí API/nhật ký.')
    elif mode == "REAL" and filled and 'phí' not in unknown:
        notes.append("Đã có tổng phí lệnh; DNSE chưa cung cấp đủ phần tách phí DNSE/Sở.")
    if filled and not price:
        notes.append("Chưa có giá khớp xác nhận; không dùng giá đặt thay giá khớp.")
    if status in {"CANCELLED", "EXPIRED", "REJECTED", "FAILED"}:
        notes.append(f"Chưa khớp {left:,} CP; phần này đã kết thúc, không còn chờ khớp.")
    if limit:
        notes.append(f"Giá đặt: {_display_price(limit)} đ.")
    if cache := latest.get("cache_id"):
        notes.append(f"Mã yêu cầu: {cache}.")
    fill_times = [row["_dt"] for row in local if fill_delta(row) > 0 and row["_dt"] != datetime.min]
    if fill_times:
        notes.append(f"Ghi nhận khớp đầu: {_stamp(min(fill_times))} · Khớp cuối: {_stamp(max(fill_times))}.")
    ended = [row["_dt"] for row in local if _status(row) in {"CANCELLED", "EXPIRED", "REJECTED"} and row["_dt"] != datetime.min]
    if ended:
        notes.append(f"Ghi nhận kết thúc/hủy: {_stamp(max(ended))}.")
    notes.extend(dict.fromkeys(str(row.get("error") or row.get("message")) for row in snapshots
                               if row.get("error") or row.get("message")))
    details, detail_ids = [], set()
    order_id = identity[1] if len(identity) >= 4 and identity[1] else "—"
    for row in snapshots:
        delta = fill_delta(row) if row["_source"] == "CSV" else int(_number(row.get("filled_quantity")))
        detail_price = _number(row.get("fill_price_vnd")) / 1000 if row["_source"] == "CSV" else _number(row.get("average_price"))
        row_status = _status(row)
        detail = (f"{row['_source']} · {_stamp(row['_dt'])}\n"
                  f"Order ID: {row.get('broker_order_id') or 'Chưa có'} · Cache ID: {row.get('cache_id') or '—'}\n"
                  f"{'Khớp tăng thêm' if row['_source'] == 'CSV' else 'Khớp lũy kế'}: {delta:,} CP · "
                  f"Phí: {_money(row.get('fee')) if fee_known(row) else 'Chưa có'} · "
                  f"Thuế: {_money(row.get('tax')) if fee_known(row, 'tax') else 'Chưa có'}\n"
                  + (f"Phí DNSE: {_money(row['dnse_fee'])} · Phí Sở: {_money(row['exchange_fee'])}\n"
                     if row.get('dnse_fee') is not None and row.get('exchange_fee') is not None else "") +
                  f"{row.get('message') or ''} {row.get('error') or ''}").strip()
        event_key = row.get("event_id") or sha256(repr(sorted((key, value) for key, value in row.items()
                                                            if key != "_sequence")).encode("utf-8")).hexdigest()[:24]
        if event_key in detail_ids:
            continue  # Distinct raw API mirrors can normalize to the same audit snapshot.
        detail_ids.add(event_key)
        details.append(dict(id=f"detail:{trade_id}:{'|'.join(identity)}:{event_key}",
                            label=f"{row['_source']} · {_caption(row_status)}",
                            values=(row["_dt"].strftime("%H:%M:%S") if row["_dt"] != datetime.min else "—",
                                    str(row.get("broker_order_id") or "—"), _display_price(detail_price) if detail_price else "—",
                                    "", f"+{delta:,}" if row["_source"] == "CSV" else f"Σ {delta:,}", "", "", "", _caption(row_status)),
                            detail=detail, tag="audit"))
    return dict(id="order:" + trade_id + ":" + "|".join(identity), day=day, first=first, last=last,
                label=f"{'MUA' if side == 'BUY' else 'BÁN' if side == 'SELL' else 'LỆNH'} · {latest.get('order_type') or '—'}",
                values=(clock, order_id, _display_price(price if filled else limit) if (price if filled else limit) else "—",
                        f"{quantity:,}" if quantity else "—", f"{filled:,}" if fill_known else "—",
                        f"{left:,}" if quantity and fill_known else "—",
                        _cost_text(costs, pending, api_error, http_status), "—", caption),
                detail="\n".join(notes), tag="pending" if reconcile or status not in terminal and not filled
                else "cancelled" if status in terminal - {"FILLED"}
                else "buy" if side == "BUY" else "sell", details=details, costs=costs, pending_fee=pending,
                side=side, quantity=quantity, filled=filled, fill_known=fill_known, recorded=recorded, status=status, reconcile=reconcile,
                cost_parts=amounts, missing_costs=tuple(unknown), symbol=str(latest.get("symbol") or ""),
                cost_api_error=api_error,
                identity=identity, trade_id=trade_id,
                cost_components=dict(dnse=components['dnse_fee'], exchange=components['exchange_fee'], tax=amounts['tax'])
                if components and not pending else None,
                fill_price_vnd=price * 1000,
                fill_end=max((row["_dt"] for row in local if fill_delta(row) > 0), default=datetime.min),
                fill_times=[row["_dt"] for row in local if fill_delta(row) > 0],
                cache_ids=tuple(dict.fromkeys(str(row["cache_id"]) for row in local if row.get("cache_id"))),
                reasons=tuple(dict.fromkeys(str(row["reason"]).strip() for row in local if str(row.get("reason") or "").strip())),
                fills=[(row["_dt"], row.get("_sequence", 0), fill_delta(row), _number(row.get("fill_price_vnd")),
                        _number(row.get("fee")) + _number(row.get("tax")))
                       for row in local if fill_delta(row) > 0 and _number(row.get("fill_price_vnd")) > 0 and row["_dt"] != datetime.min])


def history_groups(journal: list[dict[str, Any]], broker_rows: list[dict[str, Any]],
                   cycles: list[Any], mode: str, *, day_limit: int = 7,
                   intents: list[Any] | None = None) -> list[dict[str, Any]]:
    mode = str(mode).upper()
    cycles_by_id = {cycle.id: cycle for cycle in cycles if cycle.execution_mode == mode}
    events, seen = [], set()
    requests = {intent.id: intent for intent in (intents or []) if intent.execution_mode == mode}
    for sequence, raw in enumerate(journal):
        if str(raw.get("execution_mode", "PAPER")).upper() != mode:
            continue
        fingerprint = ("id", str(raw["event_id"])) if raw.get("event_id") else ("row", repr(sorted(raw.items())))
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        item = {**raw, "_source": "CSV", "_dt": history_datetime(raw.get("timestamp")), "_sequence": sequence}
        item["side"] = {"NB": "BUY", "NS": "SELL"}.get(str(raw.get("side", "")).upper(), str(raw.get("side", "")).upper())
        item["_trade"] = str(raw.get("trade_id") or raw.get("cache_id") or "")
        cycle = cycles_by_id.get(item["_trade"])
        item["_package"] = str(raw.get("loan_package_id") or (cycle.loan_package_id if cycle else ""))
        events.append(item)
    events.sort(key=lambda row: row["_dt"])
    submissions, local_links = {}, {}
    for item in events:
        identity = order_identity(item.get("broker_order_id"), item["_dt"], item.get("symbol"), item["side"])
        key = (item["_trade"], str(item.get("cache_id") or ""), identity[1], identity[2], identity[3], item["_package"])
        if item.get("broker_order_id"):
            # Cost reconciliation tomorrow belongs to the original daily order.
            if not re.fullmatch(r"\d{8}_.+", str(item["broker_order_id"])):
                identity = submissions.setdefault(key, identity)
            local_links.setdefault(identity, set()).add((item["_trade"], item["_package"]))
        item["_identity"] = identity
    seen_remote = set()
    for raw in broker_rows:
        fingerprint = repr(sorted(raw.items()))
        if fingerprint in seen_remote:
            continue
        seen_remote.add(fingerprint)
        dt = history_datetime(raw.get("createdAt") or raw.get("createdDate"), broker=mode == "REAL")
        identity = order_identity(raw.get("orderId") or raw.get("id"), dt,
                                  raw.get("symbol") or raw.get("instrumentId", "?"), raw.get("side", ""))
        if mode == "REAL" and (day := order_day(raw)):
            identity = (day.replace("-", ""), *identity[1:])
        package = str(raw.get("loanPackageId") or "")
        linked = {(trade, pkg) for trade, pkg in local_links.get(identity, set()) if not package or not pkg or package == pkg}
        trade, package = next(iter(linked)) if len(linked) == 1 else ("broker:" + "|".join((*identity, package)), package)
        price_divisor = 1000 if str(raw.get("price_unit") or ("VND" if mode == "REAL" else "BOARD")).upper() == "VND" else 1
        costs = order_costs({**raw, "price_unit": "VND" if price_divisor == 1000 else "BOARD"})
        events.append(dict(broker_order_id=identity[1], symbol=identity[2], side=identity[3],
                           order_type=raw.get("orderType", ""), limit_price=_number(raw.get("price")) / price_divisor,
                           average_price=_number(raw.get("averagePrice")) / price_divisor,
                           quantity=raw.get("quantity", raw.get("orderQuantity", 0)),
                           filled_quantity=raw.get("fillQuantity", raw.get("filledQuantity")),
                           fee=costs['fee'], tax=costs['tax'],
                           dnse_fee=costs['dnse_fee'], exchange_fee=costs['exchange_fee'],
                           cost_source=raw.get('cost_source') or costs['cost_source'], cost_issue=raw.get('cost_issue'),
                           statement_source=raw.get('statement_source'),
                           fee_known=raw.get("fee_known"), tax_known=raw.get("tax_known"),
                           broker_status=raw.get("orderStatus", raw.get("status", "")),
                           message=raw.get("message", raw.get("result", "")),
                           _source=raw.get("_projection_source") or ("DNSE" if mode == "REAL" else "PAPER"), _dt=dt,
                           _identity=identity, _trade=trade, _package=package))
    trades = {}
    for index, item in enumerate(events):
        trades.setdefault(item["_trade"] or f"event:{index}", []).append(item)
    for trade in cycles_by_id:
        trades.setdefault(trade, [])
    days = {}
    for trade_id, items in trades.items():
        cycle = cycles_by_id.get(trade_id)
        cache_links = {}
        for row in items:
            if row.get("cache_id") and row.get("broker_order_id"):
                cache_links.setdefault(str(row["cache_id"]), set()).add((*row["_identity"], row["_package"]))
        grouped = {}
        for index, row in enumerate(items):
            identity = (*row["_identity"], row["_package"])
            if not row.get("broker_order_id"):
                linked = cache_links.get(str(row.get("cache_id") or ""), set())
                identity = next(iter(linked)) if len(linked) == 1 else (str(row.get("cache_id") or f"event:{index}"),)
            grouped.setdefault(identity, []).append(row)
        symbol = cycle.symbol if cycle else str(items[-1].get("symbol", "?"))
        orders = [_order_projection(identity, snapshots, mode, trade_id) for identity, snapshots in grouped.items()]
        _realized_order_pnl(orders, cycle)
        for order in orders:
            linked_requests = [requests[key] for key in order["cache_ids"] if key in requests
                               and requests[key].symbol == symbol and requests[key].side == order["side"]
                               and (not requests[key].trade_id or requests[key].trade_id == trade_id)]
            _set_order_reasons(order, linked_requests)
            for intent in {request.id: request for request in linked_requests}.values():
                order["detail"] += (f"\nYêu cầu: {intent.source} · Tạo {_stamp(history_datetime(intent.created_at))}"
                                    f" · Loại lệnh: {intent.order_type}\n"
                                    f"Tín hiệu: {intent.signal or 'Không có'} · Lý do: {intent.reason or 'Chưa ghi'}")
                if intent.candle_key:
                    order["detail"] += f"\nMốc nến/tín hiệu đã lưu: {intent.candle_key}"
                if _number(intent.details.get("signal_price")) > 0:
                    order["detail"] += f"\nGiá lúc tạo tín hiệu: {_display_price(intent.details['signal_price'])} đ."
        per_day = {}
        for order in orders:
            per_day.setdefault(order["day"], []).append(order)
        if not per_day:
            per_day[_day(history_datetime(cycle.closed_at or cycle.opened_at))] = []
        close_day = _day(history_datetime(cycle.closed_at)) if cycle and cycle.status == "CLOSED" else None
        if close_day:
            per_day.setdefault(close_day, [])
        last_day = max(per_day)
        all_sales = [order for order in orders if order["side"] == "SELL" and order["filled"] > 0]
        for day, daily_orders in per_day.items():
            daily_orders.sort(key=lambda row: (row["first"], row["id"]), reverse=True)
            costs = sum(row["costs"] for row in daily_orders)
            pending = any(row["pending_fee"] for row in daily_orders)
            closed = bool(cycle and cycle.status == "CLOSED" and day == close_day)
            sales = [order for order in daily_orders if order["side"] == "SELL" and order["filled"] > 0]
            pnl_missing = any(order["pnl_missing"] for order in sales)
            pnl = sum(order["pnl"] for order in sales) if sales and not pnl_missing else None
            all_pending = any(row["pending_fee"] for row in orders)
            pnl_pending = any(order["pnl_pending"] for order in sales)
            covered = bool(cycle and orders
                           and sum(row["recorded"] for row in orders if row["side"] == "BUY") == cycle.entry_quantity
                           and sum(row["recorded"] for row in orders if row["side"] == "SELL") == cycle.sold_quantity
                           and not any(row["reconcile"] for row in orders))
            # A closed ledger can still supply the daily aggregate if all exits
            # belong here, even when their individual fill basis is unavailable.
            if (closed and len(sales) == len(all_sales) and (not orders or sum(order["filled"] for order in sales) == cycle.sold_quantity)
                    and (pnl is None or not sales)):
                pnl = cycle.net_pnl + (cycle.fees_paid - sum(row["costs"] for row in orders) if covered else 0)
                pnl_pending, pnl_missing = all_pending, False
            state = ("ĐÃ ĐÓNG" if closed else f"ĐANG GIỮ {cycle.open_quantity:,} CP"
                     if cycle and day == last_day and cycle.status == "OPEN" else "PHÁT SINH LỆNH")
            detail = [f"{symbol} · {mode} · Trade ID: {trade_id}"]
            if cycle:
                detail.extend([f"Vị thế hiện tại: mua {cycle.entry_quantity:,} · bán {cycle.sold_quantity:,} · còn {cycle.open_quantity:,} CP.",
                               f"Mở: {_stamp(history_datetime(cycle.opened_at))}" + (f" · Đóng: {_stamp(history_datetime(cycle.closed_at))}" if cycle.closed_at else ""),
                               f"Phí/thuế toàn giao dịch đã ghi: {_money(cycle.fees_paid)} đ. Phí trong bảng chỉ cộng các lệnh của ngày này."])
                detail.append(f"Giá vốn đang lưu: {_display_price(cycle.avg_entry_price)} đ · Giá bán bình quân: {_display_price(cycle.avg_exit_price)} đ.")
                if cycle.status == "CLOSED":
                    detail.append(f"PNL toàn lượt theo sổ vị thế: {_money(cycle.net_pnl)} đ; cột PNL cộng phần đã bán thuộc ngày này.")
            else:
                detail.append("Chưa liên kết được sổ vị thế; không suy đoán giá vốn, cổ còn giữ hoặc PNL từ lệnh DNSE.")
            if not daily_orders:
                detail.append("Thiếu nhật ký lệnh trong dữ liệu đang lưu; chỉ có sổ vị thế.")
            if pnl is not None and pnl_pending:
                detail.append("PNL tạm tính: còn phí/thuế chưa được DNSE cung cấp.")
            if closed and covered:
                detail.append("PNL đã đối chiếu phí/thuế lệnh DNSE với phí đã ghi trong sổ vị thế.")
            if any(row["reconcile"] for row in daily_orders):
                detail.append("Có lệnh chờ đối soát; số vị thế là số app đã ghi, có thể chưa nhận đủ khớp DNSE.")
            summary = (f"Mua {sum(row['filled'] for row in daily_orders if row['side'] == 'BUY'):,} · "
                       f"Bán {sum(row['filled'] for row in daily_orders if row['side'] == 'SELL'):,} CP")
            detail.append(f"Khớp đã biết trong ngày: {summary}.")
            if breakdown := _cost_breakdown(daily_orders):
                detail.append(breakdown)
            if any(not row["fill_known"] for row in daily_orders):
                detail.append("Có lệnh chưa có số lượng khớp xác nhận.")
            reasons = tuple(dict.fromkeys(reason for order in daily_orders for reason in order["reasons"]))
            detail.extend(f"{order['label']} · {order['values'][0]} · Lý do: "
                          + ("; ".join(_reason_text(reason) for reason in order["reasons"]) or "Chưa lưu lý do")
                          for order in daily_orders)
            days.setdefault(day, []).append(dict(id=f"trade:{day}:{trade_id}", trade_id=trade_id, label=f"{symbol} · {len(daily_orders)} lệnh",
                values=("", "", "", "", "", "", _cost_text(costs, pending, any(row['cost_api_error'] for row in daily_orders)) if daily_orders else "—",
                        _pnl_text(pnl, pnl_pending, empty="THIẾU DỮ LIỆU" if pnl_missing else "CHƯA CHỐT"), state,
                        _reason_summary(reasons)),
                tag="trade_win" if pnl is not None and pnl >= 0 else "trade_loss" if pnl is not None else "trade_open",
                detail="\n".join(detail), events=daily_orders, pnl=pnl, pnl_pending=pnl_pending,
                pnl_missing=pnl_missing, costs=costs, closed=closed, pending_fee=pending, reasons=reasons))
    output = []
    for day in sorted(days, reverse=True)[:max(0, day_limit)]:
        daily_trades = sorted(days[day], key=lambda row: (max((o["first"] for o in row["events"]), default=datetime.min), row["label"]), reverse=True)
        orders = [order for trade in daily_trades for order in trade["events"]]
        costs = sum(row["costs"] for row in daily_trades)
        pending = any(row["pending_fee"] for row in daily_trades)
        closed = [row for row in daily_trades if row["closed"]]
        realized = [row for row in daily_trades if row["pnl"] is not None]
        pnl_missing = any(row["pnl_missing"] for row in daily_trades)
        pnl = sum(row["pnl"] for row in realized) if realized and not pnl_missing else None
        date = datetime.strptime(day, "%Y-%m-%d").strftime("%d/%m/%Y") if day != "0000-00-00" else "Chưa có ngày"
        reasons = tuple(dict.fromkeys(reason for trade in daily_trades for reason in trade["reasons"]))
        output.append(dict(id="day:" + day, label=f"{date} · {len(orders)} lệnh",
            values=("", "", "", "", "", "", _cost_text(costs, pending, any(row['cost_api_error'] for row in orders)) if orders else "—",
                    _pnl_text(pnl, any(row["pnl_pending"] for row in realized), empty="THIẾU DỮ LIỆU" if pnl_missing else "CHƯA CHỐT"),
                    f"{len(closed)} lượt đóng" if closed else "—", _reason_summary(reasons)),
            detail=f"{date} · {len(daily_trades)} nhóm giao dịch · {len(orders)} lệnh.\n"
                   "Ngày theo lệnh gốc; xổ lệnh để xem gửi/khớp/đối soát và ngày giờ đầy đủ.\n"
                   "PNL cộng các lệnh bán đã khớp trong nhóm ngày, gồm bán một phần; *: còn thiếu chi phí.\n"
                   "LỆNH MUA / CHƯA KHỚP: chưa có lãi lỗ bán. THIẾU DỮ LIỆU: chưa đủ giá vốn/nhật ký khớp.\n"
                   + _cost_breakdown(orders) + "\n"
                   + "\n".join(f"{trade['label']} · Lý do: "
                               + ("; ".join(_reason_text(reason) for reason in trade["reasons"]) or "Chưa lưu lý do")
                               for trade in daily_trades), trades=daily_trades))
    return output
