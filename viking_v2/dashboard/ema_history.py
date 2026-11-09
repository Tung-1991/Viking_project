"""Price-only EMA preview history; never reads/writes order state."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ..backtest.data import normalize_ohlc
from ..rules.business import StaticRuleParameters, indicator_snapshot
from ..rules.ema_memory import advance_memory, lookback_start, refresh_memory, recent_session_start, adopt_history_cross, reprofile_memory
from ..services.session_cross import SessionCrossService, SessionPriceCache
from ..trading.market import VN_TZ, exchange_close_minute, exchange_sessions, exchange_open_minute, is_working_day


def preview_key(symbol, book, source, params, signal_mode, exchange, holidays, now):
    return (str(symbol).upper(), book, source.get("watch_id"), source.get("started_at"),
            source.get("profile"), (source.get("last_fill") or {}).get("at"),
            params.buy_ema_fast, params.buy_ema_slow, params.rsi_period,
            params.buy_ema_cross_sessions, signal_mode, exchange,
            tuple(sorted(holidays)), int(now.timestamp()) // 60)


def load_history(client, cache_path: Path, symbol: str, bars: list[dict], params: StaticRuleParameters,
                 signal_mode: str, now: datetime, exchange: str, holidays: list[str],
                 baseline: dict | None = None, *, source: dict | None = None) -> dict[str, Any]:
    """Load a complete, bounded X-session preview, including the current session.

    A new machine needs only API credentials: neither a saved watch nor live
    counters are required. This price-only result never changes trading state.
    """
    current_session = is_working_day(now.date(), holidays=holidays) and (
        now.hour * 60 + now.minute >= (exchange_close_minute(exchange) if signal_mode == "CLOSED"
                                      else exchange_sessions(exchange)[0][0]))
    start = recent_session_start(now, params.buy_ema_cross_sessions, exchange,
                                  holidays=holidays, closed=signal_mode == "CLOSED")
    if start is None:
        return {"ready": False, "issue": "CALENDAR"}
    cutoff = now
    bars = sorted((dict(row) for row in bars if isinstance(row, dict)), key=lambda row: float(row.get("time", 0)))
    prior = [row for row in bars if float(row.get("time", 0)) < start.timestamp()
             and bool(row.get("closed", True))]
    warmup = max(params.buy_ema_slow, params.rsi_period + 1)
    if len(prior) < warmup:
        data = client.get_ohlc(symbol, "1D", int((start - timedelta(days=max(400, warmup * 3))).timestamp()),
                               int(cutoff.timestamp()))
        bars = normalize_ohlc(data) if isinstance(data, dict) and data.get("s", "ok") == "ok" else []
        bars = bars[-max(260, warmup + params.buy_ema_cross_sessions + 1):]
        prior = [row for row in bars if row["time"] < start.timestamp()]
    if len(prior) < warmup:
        return {"ready": False, "issue": "DAILY_HISTORY"}
    # Daily source is also returned to populate EMA/RSI on an empty installation.
    for bar in bars:
        day = datetime.fromtimestamp(float(bar["time"]), VN_TZ).date()
        bar["closed"] = day < now.date() or (day == now.date()
                         and now.hour * 60 + now.minute >= exchange_close_minute(exchange))
    args = dict(pair=f"{params.buy_ema_fast}/{params.buy_ema_slow}", mode="SESSIONS",
                sessions=params.buy_ema_cross_sessions, exchange=exchange, holidays=holidays)
    initial = indicator_snapshot(prior, params.buy_ema_fast, params.buy_ema_slow, params.rsi_period)
    row = advance_memory({}, initial, now=start - timedelta(microseconds=1), **args)
    if not row.get("current_ready"):
        return {"ready": False, "issue": "DAILY_HISTORY"}
    if signal_mode == "CLOSED":
        observations = []
        for index, bar in enumerate(bars):
            at = datetime.fromtimestamp(float(bar["time"]), VN_TZ)
            closed = at.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(minutes=exchange_close_minute(exchange))
            if (start.timestamp() <= closed.timestamp() <= cutoff.timestamp()
                    and bool(bar.get("closed", True)) and is_working_day(at.date(), holidays=holidays)):
                marks = indicator_snapshot(bars[:index + 1], params.buy_ema_fast, params.buy_ema_slow, params.rsi_period)
                observations.append((closed, marks))
    else:
        service = SessionCrossService(SessionPriceCache(cache_path, client), None)
        points, ready = service._samples(symbol, start.timestamp(), cutoff, exchange, None, holidays, checked_at=now)
        if not ready:
            return {"ready": False, "issue": "MINUTE_HISTORY"}
        observations = []
        for stamp, price in points:
            at = datetime.fromtimestamp(stamp, VN_TZ)
            if stamp > cutoff.timestamp():
                continue
            marks, _ = service._marks(bars, price, at.date(), params)
            if marks is None:
                return {"ready": False, "issue": "DAILY_HISTORY"}
            observations.append((at, marks))
    if not observations:
        return {"ready": False, "issue": "DAILY_HISTORY" if signal_mode == "CLOSED" else "MINUTE_HISTORY"}
    observed_days = {at.date() for at, _ in observations}
    day = start.date()
    while day <= now.date():
        boundary = datetime.combine(day, datetime.min.time(), VN_TZ) + timedelta(
            minutes=exchange_close_minute(exchange) if signal_mode == "CLOSED" else exchange_open_minute(exchange) + 1)
        if is_working_day(day, holidays=holidays) and boundary <= now and day not in observed_days:
            if signal_mode != "CLOSED":
                # A previous no_data reply must not cache an empty session as
                # covered forever. Retain good sessions and retry this day.
                left = datetime.combine(day, datetime.min.time(), VN_TZ).timestamp()
                right = left + 86400
                recovered = service.recovered.get(symbol, {})
                recovered["ranges"] = [[lo, hi] for lo, hi in recovered.get("ranges", [])
                                       if hi <= left or lo >= right]
                raw = service.cache.store.read()
                service.cache.store.write({**raw, "cross_recovery": service.recovered})
            return {"ready": False, "issue": "DAILY_HISTORY" if signal_mode == "CLOSED" else "MINUTE_HISTORY"}
        day += timedelta(days=1)
    for at, marks in observations:
        row = advance_memory(row, marks, now=at, **args)
        if not row.get("current_ready"):
            return {"ready": False, "issue": "DAILY_HISTORY"}
    cross = {key: row[key] for key in ("cross_id", "cross_at", "cross_timestamp", "previous_fast", "previous_slow", "used") if key in row}
    if cross:
        cross["cross_id"] = f"EMA:PREVIEW:{args['pair']}:{cross['cross_timestamp']}"
    end = now if current_session else lookback_start(now, 1, holidays=holidays)
    indicator_bars = bars if signal_mode == "REALTIME" else [bar for bar in bars if bar["closed"]]
    indicators = indicator_snapshot(indicator_bars, params.buy_ema_fast, params.buy_ema_slow, params.rsi_period,
                                    sell_fast=params.sell_ema_fast, sell_slow=params.sell_ema_slow)
    result = {"ready": True, "start": start.date().isoformat(), "end": end.date().isoformat(),
            "complete_window": True, "through_at": now.isoformat(), "bars": bars,
            "counted_through": int(now.timestamp()) // 60 * 60 if signal_mode == "REALTIME" else now.timestamp(),
            "indicators": indicators,
            "samples": len(observations), "sample_mode": signal_mode,
            "up": row.get("up_count", 0), "down": row.get("down_count", 0), "cross": cross,
            "count_days": row.get("count_days", {}),
            "last_down_at": row.get("last_down_at", "")}
    if source:
        result["profile_replay"] = SessionCrossService(SessionPriceCache(cache_path, client), None).rebuild_profile(
            source, symbol, bars, params, now, exchange, observation_mode=signal_mode,
            holidays=holidays, current=indicators if signal_mode == "REALTIME" else None)
    return result


def entry_evidence(source, history, params, *, now, exchange, holidays, indicators=None):
    """Evaluate the selected trading mode with the rule's own memory evaluator.

    History is eligible only in a mode that uses it. Display counts never grant
    entry. Existing live IDs and consumed events take priority.
    """
    pair = f"{params.buy_ema_fast}/{params.buy_ema_slow}"
    row = reprofile_memory(source, pair, now)
    replay = history.get("profile_replay") or {}
    if (row.get("profile_rebuild_pending") and replay.get("profile") == pair
            and replay.get("watch_id") == row.get("watch_id")
            and replay.get("started_at") == row.get("started_at")
            and (replay.get("last_fill") or {}).get("at") == (row.get("last_fill") or {}).get("at")
            and not replay.get("profile_rebuild_pending")):
        row = dict(replay)
    marks = indicators or {}
    from ..rules.observations import finite
    fast, slow = finite(marks.get("buy_ema_fast")), finite(marks.get("buy_ema_slow"))
    if fast is not None and slow is not None:
        row.update(current_fast=fast, current_slow=slow, current_ready=True, initialized=True)
    if row.get("cross_id") and not row.get("cross_source"):
        row["cross_source"] = "LIVE"
    uses_history = params.buy_ema_cross_mode == "SESSIONS" or params.buy_ema_va_lookback_enabled
    if uses_history and history.get("ready"):
        row = with_history(row, history)
    result = refresh_memory(row, now=now, mode=params.buy_ema_cross_mode,
                            sessions=params.buy_ema_cross_sessions, exchange=exchange, holidays=holidays,
                            va_lookback_enabled=params.buy_ema_va_lookback_enabled)
    if (uses_history and not result.get("lookback_ready") and result.get("cross_source") != "LIVE"):
        result.update(ready=False, valid=False, state="UNKNOWN")
    return result


def with_history(source: dict, result: dict) -> dict:
    """Keep live identity and consumption; allow historical evidence only in the view."""
    row = dict(source)
    if not result.get("ready"):
        return row
    row.update(lookback_ready=True, ema_history_preview=result)
    candidate = result.get("cross") or {}
    return adopt_history_cross(row, candidate)


def view_counts(evidence, *, now, prior_sessions, holidays):
    from ..rules.ema_memory import memory_day_counts, memory_window_counts, va_scan_counts
    if not prior_sessions and evidence.get("mode", "VA") == "VA":
        counts = va_scan_counts(evidence)
        return {**counts, "start": counts["from"][:10], "end": now.date().isoformat(),
                "partial": False, "retained": True}
    history = evidence.get("ema_history_preview") or {}
    if prior_sessions and history.get("ready"):
        live = memory_day_counts(evidence, now=now)
        if history.get("complete_window"):
            boundary = history.get("counted_through", now.timestamp())
            events = [event for event in evidence.get("recent_cross_events", [])
                      if boundary < float(event.get("timestamp", 0)) <= now.timestamp()]
            return {**live, "start": history["start"], "end": history["end"],
                    "up": history["up"] + sum(event.get("direction") == "UP" for event in events),
                    "down": history["down"] + sum(event.get("direction") == "DOWN" for event in events),
                    "partial": False}
        return {**live, "start": history["start"], "end": now.date().isoformat(),
                "up": live["up"] + history["up"] if live["up"] is not None else None,
                "down": live["down"] + history["down"] if live["down"] is not None else None}
    if not prior_sessions:
        return memory_window_counts(evidence, now=now, prior_sessions=0, holidays=holidays)
    # The persisted counter helper takes X *prior* sessions. Preview takes
    # exactly X sessions, including today only after this signal mode opens.
    start = recent_session_start(now, prior_sessions, evidence.get("exchange") or "HOSE",
                                 holidays=holidays, closed=evidence.get("_preview_signal_mode") == "CLOSED")
    last_session = recent_session_start(now, 1, evidence.get("exchange") or "HOSE", holidays=holidays,
                                        closed=evidence.get("_preview_signal_mode") == "CLOSED")
    includes_today = last_session is not None and last_session.date() == now.date()
    counts = memory_window_counts(evidence, now=now, prior_sessions=prior_sessions - int(includes_today),
                                  holidays=holidays)
    end = now if includes_today else lookback_start(now, 1, holidays=holidays)
    return {**counts, "start": start.date().isoformat() if start else "",
            "end": end.date().isoformat() if end else ""}


def display_counts(evidence, *, now, prior_sessions, holidays):
    """Show observed totals since admission without resetting at a BUY fill."""
    result = view_counts(evidence, now=now, prior_sessions=prior_sessions, holidays=holidays)
    if prior_sessions or evidence.get("mode", "VA") != "VA":
        return result
    from ..rules.observations import finite
    up, down = finite(evidence.get("up_count")), finite(evidence.get("down_count"))
    if (not evidence.get("counts_unknown") and up is not None and down is not None
            and up >= 0 and down >= 0 and up.is_integer() and down.is_integer()):
        start = str(evidence.get("counted_from") or evidence.get("started_at") or (evidence.get("baseline") or {}).get("at") or "")
        return {**result, "up": int(up), "down": int(down), "from": start, "start": start[:10]}
    return {**result, "up": None, "down": None}


def preview_scope(evidence, counts, *, now, view_mode, sessions, history_status=None):
    """Describe the displayed count's range, independently of entry eligibility."""
    def local(value):
        try:
            at = datetime.fromisoformat(str(value))
            return at.replace(tzinfo=VN_TZ) if at.tzinfo is None else at.astimezone(VN_TZ)
        except (TypeError, ValueError, OverflowError):
            return None

    if view_mode == "VA":
        start = watch_started(evidence, now=now)
        span = f"TỪ {start:%d/%m}" if start else "CHƯA CÓ MỐC THEO DÕI"
        if counts.get("up") is None:
            return "CHƯA ĐỦ DỮ LIỆU VA", "Chưa đủ bộ đếm VA; không suy tổng từ một mốc cắt còn lưu."
        event = latest_cross(evidence, now=now)
        at = local(event.get("at"))
        if at:
            span += f" · CẮT GẦN NHẤT {at:%d/%m %H:%M}"
        return span, "VA đếm từ khi theo dõi, không reset số hiển thị khi BUY khớp."
    status = history_status or {}
    if status and not status.get("ready"):
        return (f"ĐANG TẢI {sessions}P" if status.get("pending") else f"CHƯA ĐỦ {sessions}P",
                "Chưa xác nhận đủ cửa sổ; số 0 hiển thị chỉ là dự phòng.")
    start, end = local(counts.get("start")), local(counts.get("end"))
    if not start or not end:
        return f"CHƯA ĐỦ {sessions}P", "Chưa xác định đủ phạm vi phiên để đếm."
    span = (f"{start:%d/%m}" if start.date() == end.date() else
            f"{start:%d}–{end:%d/%m}" if (start.year, start.month) == (end.year, end.month) else
            f"{start:%d/%m}–{end:%d/%m}")
    event = latest_cross(evidence, now=now)
    at = local(event.get("at"))
    outside = bool(at and not start.date() <= at.date() <= end.date())
    hint = (f"{sessions} phiên: {start:%d/%m/%Y} → {end:%d/%m/%Y}; số cắt EMA P2 chỉ thuộc phạm vi này."
            " Cửa sổ WHIPSAW được cấu hình riêng trong RULE.")
    if outside:
        hint += f" Mốc {at:%d/%m %H:%M} nằm ngoài cửa sổ, giữ để tham khảo và không cộng vào tổng."
    total = counts.get("up") + counts.get("down") if counts.get("up") is not None and counts.get("down") is not None else None
    if total is None:
        return span + " · CHƯA ĐỦ DỮ LIỆU", hint
    return span + (" · KHÔNG CÓ CẮT MỚI" if total == 0 else ""), hint


def latest_cross(evidence: dict, *, now: datetime) -> dict:
    """Latest known up/down timestamp for display, separate from the retained BUY ID."""
    events = []
    def add(value, direction):
        try:
            at = datetime.fromisoformat(str(value))
            at = at.replace(tzinfo=VN_TZ) if at.tzinfo is None else at.astimezone(VN_TZ)
            if at <= now:
                events.append({"at": at.isoformat(), "timestamp": at.timestamp(), "direction": direction})
        except (TypeError, ValueError, OverflowError):
            pass
    historical = evidence.get("mode") == "SESSIONS" or evidence.get("va_lookback_enabled")
    if historical or evidence.get("cross_source") not in {"HISTORY", "VA_HISTORY"}:
        add(evidence.get("cross_at"), "UP")
    add(evidence.get("last_down_at"), "DOWN")
    if historical and evidence.get("lookback_ready") is True:
        add((evidence.get("lookback_cross") or {}).get("cross_at"), "UP")
        add(evidence.get("lookback_last_down_at"), "DOWN")
    history = evidence.get("ema_history_preview") or {}
    if history.get("ready"):
        add((history.get("cross") or {}).get("cross_at"), "UP")
        add(history.get("last_down_at"), "DOWN")
    return max(events, key=lambda event: event["timestamp"], default={})


def watch_started(evidence: dict, *, now: datetime) -> datetime | None:
    for value in (evidence.get("started_at"), (evidence.get("baseline") or {}).get("at")):
        try:
            at = datetime.fromisoformat(str(value))
            at = at.replace(tzinfo=VN_TZ) if at.tzinfo is None else at.astimezone(VN_TZ)
            if at <= now:
                return at
        except (TypeError, ValueError, OverflowError):
            pass
    return None


def preview_anchor(evidence: dict, *, now: datetime, symbol="", book="", cycles=()) -> tuple[str, str]:
    """Explain the known full-sale/admission date without changing trading state."""
    started = watch_started(evidence, now=now)
    candidates = []
    fill = evidence.get("last_fill") or {}
    if not fill and evidence.get("used_phase") == "FILLED":
        fill = {"at": evidence.get("used_at"), "side": evidence.get("used_side")}
    if fill.get("side") == "SELL":
        try:
            at = datetime.fromisoformat(str(fill.get("at")))
            candidates.append(at.replace(tzinfo=VN_TZ) if at.tzinfo is None else at.astimezone(VN_TZ))
        except (TypeError, ValueError, OverflowError):
            pass
    for cycle in cycles:
        if (cycle.symbol != symbol or cycle.execution_mode != book or cycle.status != "CLOSED"
                or cycle.open_quantity or cycle.sold_quantity <= 0):
            continue
        try:
            candidates.append(datetime.fromtimestamp(cycle.closed_at, VN_TZ))
        except (ValueError, TypeError, OverflowError, OSError):
            pass
    sold = max((at for at in candidates if 0 < at.timestamp() <= now.timestamp()
                and (started is None or at >= started)), default=None)
    if sold:
        return f"BÁN {sold:%d/%m}", f"Bán hết gần nhất {symbol} · {book}: {sold:%d/%m/%Y %H:%M:%S}."
    if started:
        return f"TỪ {started:%d/%m}", f"Bắt đầu theo dõi {symbol} · {book}: {started:%d/%m/%Y %H:%M:%S}."
    return "", "Chưa có bằng chứng về mốc theo dõi hoặc lần bán hết gần nhất."


def preview_window_title(params: dict, view_mode: str = "SESSIONS") -> str:
    if view_mode == "VA":
        return "TỔNG TỪ KHI THEO DÕI"
    sessions = int(params.get("buy_ema_cross_sessions", 3))
    if params.get("buy_ema_cross_mode", "VA") == "VA" and params.get("buy_ema_va_lookback_enabled"):
        return f"LÙI {max(0, sessions - 1)} PHIÊN"
    return f"{sessions} PHIÊN GẦN NHẤT"


def preview_info(evidence: dict, *, now: datetime, mode: str, sessions: int,
                 holidays: list[str], history_status: dict | None = None) -> tuple[str, str]:
    """One display line: latest cross, VA admission, or the selected history range."""
    history_status = history_status or {}
    event = latest_cross({**evidence, "mode": mode}, now=now)
    if event:
        at = datetime.fromisoformat(event["at"])
        up = event["direction"] == "UP"
        return f"{'LÊN' if up else 'XUỐNG'} {at:%d/%m %H:%M}", "ok" if up else "down"
    if history_status.get("pending"):
        return "ĐANG TẢI", "muted"
    if history_status and not history_status.get("ready"):
        return "CHƯA TẢI ĐƯỢC", "wait"
    if history_status.get("ready"):
        return f"ĐÃ QUÉT {sessions}P", "muted"
    if mode == "VA":
        admitted = watch_started(evidence, now=now)
        return ("CHƯA CÓ MỐC CẮT" if admitted else ""), "muted"
    start = lookback_start(now, sessions, holidays=holidays)
    end = lookback_start(now, 1, holidays=holidays)
    if start is None or end is None:
        return "", "muted"
    history = evidence.get("ema_history_preview") or {}
    if history.get("ready"):
        try:
            start = datetime.fromisoformat(history["start"])
            end = datetime.fromisoformat(history["end"])
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
    span = (f"{start:%d/%m}" if start.date() == end.date() else
            f"{start:%d}–{end:%d/%m}" if (start.year, start.month) == (end.year, end.month) else
            f"{start:%d/%m}–{end:%d/%m}")
    return f"QUÉT {span}", "muted"
