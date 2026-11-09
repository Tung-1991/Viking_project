"""Read-only marks for running rows; never authorize or update a trade."""
from math import isfinite

from ..trading.portfolio import account_price, board_price
from ..trading.quote_boards import MATCHED_DATA_POLICY
from ..trading.validation import MAX_QUOTE_AGE, timestamp_value
from .account_money import _valuation_quote


def position_mark(symbol, row, tick, metrics, *, now):
    tick = tick if isinstance(tick, dict) else {}
    if tick.get("boardId", "G1") == "G1" and tick.get("price_source") != "EXPECTED":
        price = _valuation_quote(tick, symbol, now)
        if price is not None and isfinite(price) and price > 0:
            return price, str(tick.get("source") or "GIÁ KHỚP")
    saved = board_price(metrics.get("market_price", 0))
    if not isfinite(saved) or saved <= 0 or metrics.get("market_data_policy") != MATCHED_DATA_POLICY:
        saved = 0.0
    observed = timestamp_value(metrics.get("updated_at"))
    if saved and isfinite(observed) and 0 <= now - observed <= MAX_QUOTE_AGE:
        return saved, "GIÁ LƯU"
    for name in ("marketPrice", "currentPrice"):
        price = account_price(row, row.get(name, 0))
        if isfinite(price) and price > 0:
            return price, "DNSE"
    # Keep a known matched mark visible across reconnects. Its source stays
    # explicit; entry cost is never used as a synthetic market price.
    return (saved, "GIÁ LƯU") if saved else (0.0, "CHỜ GIÁ")
