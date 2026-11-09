"""Read-only account-card valuation. Never supplies capital to trading rules."""
from __future__ import annotations

from math import isfinite
from datetime import datetime
import time
from typing import Any

from ..trading.portfolio import account_price, board_price, position_quantity
from ..trading.market import VN_TZ, exchange_close_minute, is_working_day
from ..trading.validation import quote_is_fresh, timestamp_value


def displayed_account_snapshot(view: Any, mode: str) -> tuple[dict, list, list]:
    """Display-only partial reads must never replace a trading snapshot."""
    return getattr(view, "_account_display_snapshots", {}).get(
        mode, getattr(view, "snapshots", {}).get(mode, ({}, [], [])),
    )


def _value(body: dict, *keys: str) -> float | None:
    for key in keys:
        raw = body.get(key)
        if raw in (None, "") or isinstance(raw, bool):
            continue
        try:
            value = float(raw)
            if isfinite(value):
                return value
        except (TypeError, ValueError, OverflowError):
            pass
    return None


def _market_timestamp(value: Any) -> float:
    """DNSE event times may be ISO, Unix seconds, milliseconds or microseconds."""
    try:
        stamp = float(value)
    except (TypeError, ValueError, OverflowError):
        try:
            at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            stamp = (at.replace(tzinfo=VN_TZ) if at.tzinfo is None else at).timestamp()
        except (TypeError, ValueError, OverflowError, OSError):
            return 0.0
    if stamp >= 1e14:
        stamp /= 1e6
    elif stamp >= 1e11:
        stamp /= 1e3
    return stamp if isfinite(stamp) and stamp > 0 else 0.0


def _valuation_quote(quote: Any, symbol: str, now: float) -> float | None:
    if not isinstance(quote, dict) or str(quote.get("symbol", "")).upper() != symbol:
        return None
    if quote.get("stale") or str(quote.get("health", "OK")).upper() not in {"", "OK", "HEALTHY"}:
        return None
    if quote.get("boardId") not in {None, "G1"} or quote.get("price_source") == "EXPECTED":
        return None
    observed = timestamp_value(quote.get("received_at", quote.get("timestamp")))
    if not isfinite(observed) or observed <= 0 or observed > now + 2:
        return None
    event_time = _quote_event_time(quote)
    if event_time > now + 2 or event_time > observed + 2:
        return None
    today = datetime.fromtimestamp(now, VN_TZ).date()
    if quote.get("source") == "CLOSE":
        bar_time = _market_timestamp(quote.get("bar_time", quote.get("timestamp")))
        if not isfinite(bar_time) or bar_time <= 0 or bar_time > now + 2:
            return None
    # Historical marks are copied by the display selector only. Their
    # event/receipt times stay intact; frozen still forbids order execution.
    same_day = datetime.fromtimestamp(observed, VN_TZ).date() == today
    carried = (quote.get("valuation_date") == today.isoformat()
               and quote.get("source") in {"CLOSE", "WS_LAST", "REST_LAST", "WS_HELD", "REST_HELD"})
    if not (quote_is_fresh(quote, symbol, now=now) or (quote.get("frozen") and (same_day or carried))):
        return None
    price = board_price(quote.get("price"))
    return price if price > 0 else None


def close_quote_from_ohlc(symbol: str, data: Any, *, now: float | None = None,
                          exchange: str = "HOSE", holidays=()) -> dict[str, Any] | None:
    """Use the newest completed DNSE daily bar, including before the next open."""
    if not isinstance(data, dict) or data.get("s", "ok") != "ok":
        return None
    times, closes = data.get("t"), data.get("c")
    if not isinstance(times, list) or not isinstance(closes, list) or not times or len(times) != len(closes):
        return None
    checked = time.time() if now is None else now
    local_now = datetime.fromtimestamp(checked, VN_TZ)
    candidates = []
    for raw_time, raw_close in zip(times, closes):
        observed = _market_timestamp(raw_time)
        price = board_price(raw_close)
        if not isfinite(observed) or observed <= 0 or observed > checked + 2 or price <= 0:
            continue
        day = datetime.fromtimestamp(observed, VN_TZ).date()
        if not is_working_day(day, holidays=holidays) or (local_now.date() - day).days > 30:
            continue
        if day == local_now.date() and local_now.hour * 60 + local_now.minute < exchange_close_minute(exchange):
            continue  # Today's daily bar is still forming, even if its price is nonzero.
        candidates.append((observed, price))
    if not candidates:
        return None
    observed, price = max(candidates)
    return {"symbol": symbol.upper(), "price": price, "timestamp": observed,
            "bar_time": observed, "received_at": checked, "confirmed": True,
            "boardId": "G1", "price_source": "MATCH", "frozen": True, "source": "CLOSE"}


def _quote_event_time(quote: dict) -> float:
    """Prefer the market event to a later REST/cache receipt."""
    value = (quote.get("bar_time", quote.get("timestamp")) if quote.get("source") == "CLOSE"
             else quote.get("exchange_time") or quote.get("timestamp"))
    return _market_timestamp(value) or _market_timestamp(quote.get("timestamp"))


def _quote_session_day(quote: dict) -> Any:
    stamp = _quote_event_time(quote)
    try:
        return datetime.fromtimestamp(stamp, VN_TZ).date() if stamp > 0 else None
    except (OverflowError, OSError, ValueError):
        return None


def account_valuation_quotes(status: dict[str, Any], close_quotes: dict[str, Any] | None = None,
                             *, now: float | None = None) -> dict[str, Any]:
    """Keep a known display mark until a newer matched session takes over."""
    checked = time.time() if now is None else now
    quotes = dict(status.get("ticks") or {})
    saved = status.get("last_valid_ticks") or {}
    phases = status.get("symbol_phases") or {}
    market_phase = str(status.get("market_status", "")).upper()
    today = datetime.fromtimestamp(checked, VN_TZ).date()
    for symbol in set(quotes) | set(saved) | set(close_quotes or {}):
        phase = str(phases.get(symbol, market_phase)).upper()
        off_session = phase in {"CLOSED", "WEEKEND", "HOLIDAY"}
        closed = off_session or phase in {"BREAK", "LUNCH"}
        live = phase in {"ATO", "OPEN", "CONTINUOUS", "ATC"}
        if not (closed or live):
            continue
        current = quotes.get(symbol) or {}
        current_day = _quote_session_day(current)
        current_valid = _valuation_quote(current, symbol, checked) is not None
        if live and current_valid and current_day == today and quote_is_fresh(current, symbol, now=checked):
            continue
        if current_valid and current_day and current_day < today and str(current.get("source")).upper() in {"WS", "REST"}:
            source = str(current["source"]).upper()
            current = {**current, "frozen": True, "valuation_date": today.isoformat(),
                       "source": f"{source}_{'LAST' if closed else 'HELD'}"}
            quotes[symbol] = current
        close = dict((close_quotes or {}).get(symbol) or {})
        close_day = _quote_session_day(close)
        if close.get("confirmed") and close_day and 0 <= (today - close_day).days <= 30:
            close["valuation_date"] = today.isoformat()
        close_valid = _valuation_quote(close, symbol, checked) is not None
        tick = saved.get(symbol)
        if isinstance(tick, dict):
            observed = timestamp_value(tick.get("received_at", tick.get("timestamp")))
            day = _quote_session_day(tick)
            eligible_day = bool(day and 0 <= (today - day).days <= 30)
            source = str(tick.get("source", "")).upper()
            frozen = {**tick, "frozen": True, "source": f"{source}_{'LAST' if closed else 'HELD'}"}
            if eligible_day:
                frozen["valuation_date"] = today.isoformat()
            if eligible_day and source in {"WS", "REST"} and _valuation_quote(frozen, symbol, checked) is not None:
                current_at = timestamp_value(current.get("received_at", current.get("timestamp")))
                saved_event, current_event = _quote_event_time(tick), _quote_event_time(current)
                if (not current_valid or saved_event > current_event
                        or (saved_event == current_event and observed > current_at)):
                    quotes[symbol] = frozen
        selected = quotes.get(symbol) or {}
        selected_day = _quote_session_day(selected)
        if close_valid and (not _valuation_quote(selected, symbol, checked)
                            or (close_day and selected_day and (close_day > selected_day
                                or (close_day == selected_day and (off_session or close_day < today))))):
            quotes[symbol] = close
    return quotes


def market_display_quote(view: Any, symbol: str, status: dict | None = None,
                         *, now: float | None = None) -> dict:
    """Shared read-only MARKET quote. Never overwrite the raw execution tick."""
    checked = time.time() if now is None else now
    if status is None:
        bridge = getattr(view, "bridge", None)
        status = (bridge.read_status() or {}) if bridge is not None else {}
    status = dict(status)
    ticks = dict(status.get("ticks") or {})
    if symbol not in ticks:
        current = getattr(view, "_current_tick", {}) or {}
        if str(current.get("symbol", symbol)).upper() == symbol:
            ticks[symbol] = {"symbol": symbol, **current}
    status["ticks"] = ticks
    if not status.get("market_status"):
        status["market_status"] = getattr(view, "_current_market_status", "")
    quote = account_valuation_quotes(status, getattr(view, "_account_close_quotes", {}), now=checked).get(symbol) or {}
    return dict(quote) if _valuation_quote(quote, symbol, checked) is not None else {}


def quote_time_hint(quote: dict | None) -> str:
    """Separate exchange event, receipt and daily bar date; don't invent a fill time."""
    row = quote or {}
    def clock(value):
        stamp = _market_timestamp(value)
        try:
            return datetime.fromtimestamp(stamp, VN_TZ).strftime("%d/%m/%Y %H:%M:%S") if stamp else "chưa có"
        except (ValueError, OverflowError, OSError):
            return "chưa có"
    if row.get("source") == "CLOSE":
        day = clock(row.get("bar_time", row.get("timestamp"))).split(" ")[0]
        return f"Nguồn CLOSE · nến ngày {day}; tải lúc {clock(row.get('received_at'))}."
    return (f"Nguồn {row.get('source') or 'chưa có'} · giờ khớp {clock(row.get('exchange_time'))}; "
            f"nhận lúc {clock(row.get('received_at', row.get('timestamp')))}.")


def account_money(balance: dict[str, Any], positions: list[dict[str, Any]],
                  quotes: dict[str, Any] | None = None, *, now: float | None = None) -> dict[str, Any]:
    stock = balance.get("stock") if isinstance(balance.get("stock"), dict) else balance
    available = _value(stock, "availableCash", "cashAvailable", "available_cash", "cash")
    total = _value(stock, "totalCash", "total_cash")
    debt = _value(stock, "totalDebt", "total_debt")
    result = dict(value=available, kind="CASH", available=available, total_cash=total,
                  debt=debt, stock_value=None)
    for body in (balance, stock):
        nav = _value(body, "equity", "nav", "netAssetValue", "totalAsset")
        if nav is not None:
            return {**result, "value": nav, "kind": "NAV"}
    if total is None or debt is None or total < 0 or debt < 0:
        return result
    market_value = 0.0
    quote_symbols: set[str] = set()
    valuation_rows: list[dict[str, Any]] = []
    checked = time.time() if now is None else now
    for row in positions:
        observed_quantity = _value(row, "openQuantity", "quantity", "volume")
        if observed_quantity is None or observed_quantity < 0 or not observed_quantity.is_integer():
            return result
        quantity = position_quantity(row)
        if not quantity:
            continue
        symbol = str(row.get("symbol", "")).upper()
        price = _valuation_quote((quotes or {}).get(symbol), symbol, checked)
        if price is not None:
            quote_symbols.add(symbol)
            source = str((quotes or {}).get(symbol, {}).get("source", "QUOTE")).upper()
        else:
            raw_price = _value(row, "marketPrice", "currentPrice")
            price = account_price(row, raw_price) if raw_price is not None else None
            source = "POSITION"
        if price is None or price <= 0:
            # Entry price is not a current market valuation.
            return result
        market_value += price * quantity * 1000
        valuation_rows.append({"symbol": symbol, "quantity": quantity,
                               "price": price * 1000, "source": source})
    return {**result, "value": total + market_value - debt, "kind": "ESTIMATED_NAV",
            "stock_value": market_value, "quote_symbols": sorted(quote_symbols),
            "valuation_rows": valuation_rows}


def guarded_nav_display(view: Any, mode: str, balance: dict, positions: list,
                        summary: dict, *, now: float | None = None) -> dict:
    """Warn on a sudden all-zero cash response; never change trading inputs."""
    checked = time.time() if now is None else now
    result = dict(value=summary["value"], warning=False)
    if mode != "REAL":
        return result
    guards = getattr(view, "_nav_display_guards", None)
    if guards is None:
        view._nav_display_guards = guards = {}
    key = (str(getattr(view, "account_id", "")), mode)
    previous = guards.get(key) or {}
    holdings = tuple(sorted((str(row.get("symbol", "")), str(row.get("loanPackageId", "")),
                             str(_value(row, "openQuantity", "quantity", "volume"))) for row in positions))
    same_day = (previous.get("at") is not None and
                datetime.fromtimestamp(previous["at"], VN_TZ).date() == datetime.fromtimestamp(checked, VN_TZ).date())
    suspicious = (summary["kind"] == "ESTIMATED_NAV"
                  and summary.get("available") == summary.get("total_cash") == summary.get("debt") == 0
                  and (summary.get("stock_value") or 0) > 0
                  and previous.get("holdings") == holdings and same_day
                  and (previous.get("warning") or 0 <= checked - previous["at"] <= 300))
    if suspicious:
        previous["warning"] = True
        guards[key] = previous
        # A stale number is only a short-lived reference, never an indefinitely
        # frozen asset value. Repainting/polling zero must not renew its age.
        cached = 0 <= checked - previous["at"] <= 300
        return dict(value=previous["value"] if cached else None, warning=True,
                    cached_at=previous["at"], cached_value=previous["value"])
    valid = (summary["kind"] in {"NAV", "ESTIMATED_NAV"} and summary["value"] is not None
             and max(summary.get("total_cash") or 0, summary.get("available") or 0) > 0
             and summary.get("available") is not None
             and (summary["kind"] == "NAV" or summary.get("debt") is not None))
    fault = (getattr(view, "_account_snapshot_faults", {}).get(mode) or {}).get("stage")
    if fault not in {None, "ORDERS_SNAPSHOT"}:
        return result  # A transport failure is not a new confirmed balance.
    if valid:
        seen_at = previous.get("at", checked) if previous.get("balance") is balance else checked
        guards[key] = dict(balance=balance, value=summary["value"], at=seen_at, holdings=holdings, warning=False)
    elif summary.get("available") is not None and summary.get("total_cash") is not None:
        guards.pop(key, None)
    return result


def account_money_hint(summary: dict[str, Any]) -> str:
    def money(key: str) -> str:
        value = summary.get(key)
        return f"{value:,.0f} đ" if value is not None else "Chưa có dữ liệu"
    lines = [
        f"Tiền khả dụng: {money('available')}",
        f"Tổng tiền (totalCash): {money('total_cash')}",
        f"Tổng nợ (totalDebt): {money('debt')}",
        "Vốn BUY chỉ dùng tiền mặt khả dụng; không cộng thêm tiền bán chờ về.",
        "Sức mua PPSE kiểm tra riêng theo mã/giá, không thay thế tiền mặt hoặc NAV.",
    ]
    if summary.get("kind") == "NAV":
        lines.append(f"NAV broker báo: {money('value')}")
    elif summary.get("kind") == "ESTIMATED_NAV":
        lines.extend((f"Giá trị cổ đang giữ: {money('stock_value')}",
                      "NAV ước tính = tổng tiền + giá trị cổ − tổng nợ.",
                      "API chưa trả NAV trực tiếp; số tính từ snapshot có thể khác NAV trên DNSE."))
        if summary.get("quote_symbols"):
            lines.append("Giá thị trường từ DNSE: " + ", ".join(summary["quote_symbols"]) + ".")
        for row in summary.get("valuation_rows", []):
            origin = {
                "WS_LAST": "giá WebSocket cuối phiên", "REST_LAST": "giá REST cuối phiên",
                "WS_HELD": "giá WebSocket gần nhất", "REST_HELD": "giá REST gần nhất",
                "CLOSE": "giá đóng cửa DNSE", "POSITION": "giá vị thế DNSE",
            }.get(row["source"], "giá bảng")
            lines.append(f"{row['symbol']}: {row['price']:,.0f}đ × {row['quantity']} CP ({origin}).")
    else:
        lines.append("Chưa có đủ dữ liệu tính NAV; số lớn hiện tiền khả dụng.")
    lines.append("Không tự coi chênh lệch NAV là phí giao dịch.")
    return "\n".join(lines)
