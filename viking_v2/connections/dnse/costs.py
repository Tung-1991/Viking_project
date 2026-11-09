"""Costs from one confirmed cumulative DNSE order, never a sum of reports.

DNSE executions: feeRate is the TOTAL fee; exchangeFeeRate is a component.
https://developers.dnse.com.vn/docs/dnse/get-executions
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
from typing import Any

from ...trading.market import VN_TZ


def _number(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result >= 0 else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def order_day(row: dict) -> str:
    """transDate is the trading date; timestamps may be later updates."""
    value = str(row.get("transDate") or "")[:10]
    try:
        return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
    except ValueError:
        pass
    match = re.fullmatch(r"(\d{4})(\d{2})(\d{2})_.+", str(row.get("orderId") or row.get("id") or ""))
    if match:
        try:
            return datetime(*map(int, match.groups())).date().isoformat()
        except ValueError:
            pass
    for key in ("createdDate", "createdAt"):
        try:
            stamp = datetime.fromisoformat(str(row.get(key) or "").replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return stamp.astimezone(VN_TZ).date().isoformat()
        except ValueError:
            pass
    return ""


def order_costs(row: dict) -> dict[str, Any]:
    """Keep absent costs unknown; explicit amounts take priority over rates.

    Rates come from this executed order, not today's loan-package schedule.
    VND amounts derived from rates use half-up rounding, separately per fee.
    """
    qty = _number(row.get("fillQuantity", row.get("filledQuantity")))
    price = _number(row.get("averagePrice"))
    notional = qty * price if qty is not None and price is not None else None
    if notional is not None and str(row.get("price_unit") or "VND").upper() != "VND":
        notional *= 1000

    def amount(field, *aliases):
        if str(row.get(field + "_known", "")).lower() in {"false", "0"}:
            return None
        for name in (field, *aliases):
            if row.get(name) not in (None, ""):
                return _number(row[name])
        return None

    def rated(rate):
        try:
            return (notional * rate).quantize(Decimal(1), rounding=ROUND_HALF_UP) if notional is not None and notional > 0 and rate is not None else None
        except InvalidOperation:
            return None

    fee, tax = amount("fee", "totalFee"), amount("tax")
    exchange = amount("exchange_fee", "exchangeFee")
    fee_rate, exchange_rate, tax_rate = (_number(row.get(name)) for name in ("feeRate", "exchangeFeeRate", "taxRate"))
    from_rates = False
    if exchange is None:
        exchange = rated(exchange_rate)
        from_rates |= exchange is not None
    if fee is None and str(row.get("fee_known", "")).lower() not in {"false", "0"}:
        # Round the two charges separately when DNSE supplies their split.
        if fee_rate is not None and exchange_rate is not None and fee_rate >= exchange_rate and exchange is not None:
            broker = rated(fee_rate - exchange_rate)
            fee = broker + exchange if broker is not None else None
        else:
            fee = rated(fee_rate)
        from_rates |= fee is not None
    if tax is None and str(row.get("tax_known", "")).lower() not in {"false", "0"}:
        tax = rated(tax_rate)
        from_rates |= tax is not None
    broker = fee - exchange if fee is not None and exchange is not None and fee >= exchange else None
    if broker is None:
        exchange = None  # An inconsistent split must not claim confirmed components.
    return dict(fee=float(fee) if fee is not None else None,
                tax=float(tax) if tax is not None else None,
                exchange_fee=float(exchange) if exchange is not None else None,
                dnse_fee=float(broker) if broker is not None else None,
                fee_known=fee is not None, tax_known=tax is not None,
                cost_source="DNSE_ORDER_RATES" if from_rates else "DNSE_ORDER_AMOUNTS")


def execution_costs(history: dict, payload: Any, account: str) -> dict | None:
    """Only use the same daily order and the same cumulative filled notional."""
    def identity(row):
        return str(row.get("orderId") or row.get("id") or "")

    def plain(value):
        return value.split("_", 1)[1] if re.fullmatch(r"\d{8}_.+", value) else value

    def side(row):
        text = str(row.get("side") or "").upper()
        return {"NB": "BUY", "NS": "SELL"}.get(text, text)

    day, requested = order_day(history), identity(history)
    if not day or not requested:
        return None
    body = payload.get("data", payload) if isinstance(payload, dict) else payload
    if isinstance(body, dict) and str(body.get("accountNo") or account) != account:
        return None
    reports = body.get("reports") if isinstance(body, dict) else None
    candidates = ([body] + (reports if isinstance(reports, list) else []) if isinstance(body, dict)
                  else body if isinstance(body, list) else [])
    matches = []
    for row in candidates:
        if not isinstance(row, dict):
            continue
        # A reused plain ID is accepted only with an explicit matching date.
        if (not identity(row) or plain(identity(row)) != plain(requested) or order_day(row) != day
                or str(row.get("accountNo") or account) != account
                or str(row.get("symbol") or "").upper() != str(history.get("symbol") or "").upper()
                or side(row) != side(history)
                or row.get("marketType", "STOCK") != "STOCK"
                or history.get("loanPackageId") not in (None, "") and str(row.get("loanPackageId")) != str(history["loanPackageId"])
                or _number(row.get("fillQuantity", row.get("filledQuantity"))) != _number(history.get("fillQuantity", history.get("filledQuantity")))
                or _number(row.get("averagePrice")) != _number(history.get("averagePrice"))):
            continue
        costs = order_costs({**row, "price_unit": "VND"})
        if costs["fee_known"] and (side(history) == "BUY" or costs["tax_known"]):
            if row is body:
                return costs  # The latest top-level cumulative state is authoritative.
            stamp = str(row.get("modifiedDate") or row.get("createdDate") or "")
            try:
                parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                stamp = (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp()
            except ValueError:
                stamp = 0.
            matches.append((stamp, costs))
    if not matches:
        return None
    latest = max(stamp for stamp, costs in matches)
    costs = [costs for stamp, costs in matches if stamp == latest]
    # Equal timestamps with conflicting costs cannot prove which update won.
    return costs[0] if all(part == costs[0] for part in costs) else None
