"""Read full-precision broker break-even without changing the trading ledger."""
from math import isfinite

from ..trading.portfolio import account_price


def position_break_even(row, mode="REAL"):
    source = "PAPER" if str(mode).upper() == "PAPER" else "DNSE"
    raw = (row or {}).get("breakEvenPrice")
    if raw is None or isinstance(raw, bool):
        return {"price": None, "source": source}
    try:
        price = account_price(row, raw)
    except (TypeError, ValueError, OverflowError):
        price = 0.0
    return {"price": price if isfinite(price) and price > 0 else None, "source": source}


def break_even_caption(value=None, mode="REAL"):
    value = value or {}
    price = value.get("price")
    if isinstance(price, (int, float)) and not isinstance(price, bool) and isfinite(price) and price > 0:
        return f"HÒA VỐN {price * 1000:,.0f}đ"
    if value.get("source") == "MULTIPLE":
        return "HÒA VỐN THEO DEAL"
    return "HÒA VỐN CHỜ DỮ LIỆU" if str(mode).upper() == "PAPER" else "HÒA VỐN CHỜ DNSE"
