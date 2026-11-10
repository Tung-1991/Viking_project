from __future__ import annotations

import math
import time
from typing import Any

COL_GREEN = "#15803D"
COL_RED = "#DC2626"
COL_GRAY = "#DBEAFE"
COL_WARN = "#B45309"
COL_SETTLEMENT_BG = "#F3E8FF"
COL_SETTLEMENT_TEXT = "#6B21A8"
COL_RUNNING_SELECTED = "#1D4ED8"
COL_BUY_REFERENCE_BG = "#FEF3C7"
COL_BUY_REFERENCE_TEXT = "#92400E"
COL_BUY_ARMED_BG = "#CCFBF1"
COL_BUY_ARMED_TEXT = "#115E59"
COL_BUY_HISTORY_BG = "#E2E8F0"
COL_BUY_HISTORY_TEXT = "#475569"
COL_TEXT = "#172B4D"
COL_MUTED = "#475569"
COL_SURFACE = "#FFFFFF"
COL_SURFACE_2 = "#F1F5F9"
COL_BORDER = "#CBD5E1"
COL_PREVIEW_TEXT = "#334155"
# Neutral titles/keys stay subordinate to actionable values and status colours.
# It remains below COL_TEXT while keeping keys easy to distinguish from the panel.
COL_TITLE = "#475569"
FONT_BOLD = ("Segoe UI", 14)
FONT_PREVIEW_TITLE = ("Segoe UI", 14, "bold", "italic")
FONT_PREVIEW_VALUE = ("Cascadia Mono", 14)


def action_text_color(background: str) -> str:
    """Choose readable ink for both pale waiting states and filled actions."""
    def luminance(color):
        values = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in values]
        return sum(v * w for v, w in zip(linear, (.2126, .7152, .0722)))

    base = luminance(background)
    return max((COL_TEXT, "#FFFFFF"), key=lambda color:
               (max(base, luminance(color)) + .05) / (min(base, luminance(color)) + .05))


def _order_form_key(subject: Any) -> tuple[str, ...]:
    """Scope a short-lived receipt/error to the form that produced it."""
    return tuple(
        str(getattr(subject, name).get()) if hasattr(subject, name) else ""
        for name in ("mode", "symbol", "order_type", "quantity", "price", "sl", "tp")
    )


def short_order_reason(reason: str) -> str:
    return {
        "VỐN ĐÃ GIỮ CHO PRIORITY": "GIỮ VỐN",
        "THIẾU VỐN SAU KHI GIỮ PRIORITY": "GIỮ VỐN",
        "HẾT HẠN MỨC MÃ": "HẾT HẠN MỨC",
        "HẠN MỨC CHƯA ĐỦ 100 CP": "CHƯA ĐỦ 100 CP",
        "VỐN AUTO CHƯA ĐỦ 100 CP": "CHƯA ĐỦ 100 CP",
        "CHỜ TIỀN TÀI KHOẢN": "CHỜ TÀI KHOẢN",
        "CHỜ GIÁ TRẦN TÍNH KL": "CHỜ GIÁ TRẦN",
        "TIỀN KHẢ DỤNG = 0": "TIỀN = 0",
        "P1 CHƯA CHO PHÉP MUA": "P1 CHẶN",
    }.get(reason, reason)


def _active_order_notice(subject: Any) -> dict[str, Any]:
    notice = getattr(subject, "_manual_order_notice", None)
    if not isinstance(notice, dict):
        return {}
    if notice.get("form") != _order_form_key(subject) or time.monotonic() >= notice.get("until", 0):
        subject._manual_order_notice = {}
        return {}
    return notice


def _render_order_notice(subject: Any) -> None:
    """Reuse the existing PREVIEW status row; never grow the panel or trade."""
    notice = _active_order_notice(subject)
    if not notice:
        return
    badge, background, foreground = (
        ("CHỜ", "#FEF3C7", "#92400E") if notice.get("level") == "WARNING"
        else ("CHẶN", "#FEE2E2", "#991B1B")
    )
    label = getattr(subject, "preview_status_reason", None)
    if label is not None:
        label.configure(text=notice["summary"], text_color=foreground)
    label = getattr(subject, "preview_status_badge", None)
    if label is not None:
        label.configure(text=badge, fg_color=background, text_color=foreground)



def _number(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value or default)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError, OverflowError):
        return default

def _cash(balance: dict[str, Any]) -> float:
    stock = balance.get("stock") if isinstance(balance.get("stock"), dict) else balance
    for key in ("availableCash", "cashAvailable", "available_cash", "cash"):
        if key in stock:
            return _number(stock[key])
    return 0.0

def _equity(balance: dict[str, Any]) -> float:
    stock = balance.get("stock") if isinstance(balance.get("stock"), dict) else {}
    for body in (balance, stock):
        for key in ("equity", "nav", "netAssetValue", "totalAsset"):
            if key in body:
                return _number(body[key])
    return _cash(balance)

def _display_price(value: Any) -> str:
    price = _number(value)
    if price <= 0:
        return "---"
    vnd = price * 1000.0 if price < 1000 else price
    return f"{vnd:,.0f}"

def _price_unit(value: Any) -> float:
    """Return the DNSE stock price unit used by OrderIntent (thousand VND)."""
    price = _number(value)
    return price / 1000.0 if price >= 1000 else price

def _compact_vnd(value: Any) -> str:
    amount = _number(value)
    absolute = abs(amount)
    sign = "-" if amount < 0 else ""
    if absolute >= 1_000_000_000:
        return f"{sign}{absolute / 1_000_000_000:.2f} tỷ"
    if absolute >= 1_000_000:
        return f"{sign}{absolute / 1_000_000:.2f} tr"
    if absolute >= 1_000:
        return f"{sign}{absolute / 1_000:.1f}K"
    return f"{amount:,.0f}"
