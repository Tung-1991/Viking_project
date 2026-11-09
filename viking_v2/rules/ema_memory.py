"""EMA evidence and bounded historical lookback, independent of execution."""
from __future__ import annotations

from datetime import datetime, timedelta
from math import isfinite

from ..trading.market import VN_TZ, exchange_close_minute, is_working_day


def lookback_start(now, count, working_dates=None, holidays=None):
    """Midnight of the Xth prior trading session; never count today or holidays."""
    day = now.astimezone(VN_TZ).date()
    selected = 0
    for _ in range(1500):
        day -= timedelta(days=1)
        if is_working_day(day, working_dates, holidays):
            selected += 1
            if selected == count:
                return datetime.combine(day, datetime.min.time(), VN_TZ)
    return None


def recent_session_start(now, count, exchange, *, working_dates=None, holidays=None, closed=False):
    """Start of exactly X recent sessions, including the current one once open."""
    from ..trading.market import exchange_sessions
    boundary = exchange_close_minute(exchange) if closed else exchange_sessions(exchange)[0][0]
    current = is_working_day(now.date(), working_dates, holidays) and now.hour * 60 + now.minute >= boundary
    prior = count - int(current)
    return (lookback_start(now, prior, working_dates, holidays) if prior else
            now.replace(hour=0, minute=0, second=0, microsecond=0))


def adopt_history_cross(row, candidate):
    """Merge verified history without replaying a consumed or rounded live event."""
    row, candidate = dict(row), dict(candidate or {})
    if not candidate:
        return row
    def stamp(item, key="cross_at"):
        try:
            at = datetime.fromisoformat(str(item[key]))
            return (at.replace(tzinfo=VN_TZ) if at.tzinfo is None else at.astimezone(VN_TZ)).timestamp()
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
    at = stamp(candidate)
    if at is None:
        return row
    previous = row if row.get("cross_id") else row.get("lookback_cross") or {}
    prior_at = stamp(previous)
    if prior_at is not None and at <= (int(prior_at) // 60 + 1) * 60:
        # Keep the original ID/consumption when one tick event is reconstructed
        # at the close of its minute, or the scan only found an older event.
        return row
    used_at = stamp(row, "used_at")
    if used_at is not None and at <= (int(used_at) // 60 + 1) * 60:
        candidate["used"] = True
    elif row.get("used") and used_at is None:
        candidate["used"] = True  # Old consumption without a timestamp is ambiguous.
    for key in _CROSS_KEYS:
        row.pop(key, None)
    row.pop("cross_source", None)
    row["lookback_cross"] = candidate
    return row


_CROSS_KEYS = ("cross_id", "cross_at", "cross_timestamp", "previous_fast", "previous_slow", "used")


def consume_cross(row, *, now, order_id="", side="BUY"):
    """Commit an actual fill; keep lifetime audit/IDs, restart the VA scan count."""
    row = {**row, "used": True, "used_at": now.isoformat(),
           "used_order_id": str(order_id), "used_side": side, "used_phase": "FILLED"}
    row["last_fill"] = {"at": now.isoformat(), "order_id": str(order_id), "side": side}
    if row.get("valid"):
        row["state"] = "SESSION_USED"
    if row.get("mode", "VA") == "VA":
        row["va_count_reset"] = {"at": now.isoformat(), "up": int(row.get("up_count", 0)),
                                 "down": int(row.get("down_count", 0)), "cross_id": row.get("cross_id", "")}
    return row


def reprofile_memory(row, pair, now):
    """Change the calculation, retaining the admitted epoch and actual-fill cutoff."""
    row = dict(row or {})
    if row.get("tracking_version") == 2 and row.get("profile") in {None, "", pair}:
        return row
    if row.get("tracking_version") != 2 or row.get("profile") == "RESET:MODE":
        return {"tracking_version": 2, "profile": pair, "watch_id": f"{pair}:{now.timestamp()}",
                "started_at": now.isoformat(), "started_at_epoch": now.timestamp(),
                "up_count": 0, "down_count": 0, "initialized": False,
                **({"profile_reset_reason": "OBSERVATION_MODE"} if row.get("profile") == "RESET:MODE" else {})}
    started = row.get("started_at") or now.isoformat()
    last_fill = row.get("last_fill") or {}
    if not last_fill:
        at = row.get("used_at") or (row.get("va_count_reset") or {}).get("at")
        if at:
            last_fill = {"at": at, "order_id": row.get("used_order_id", ""), "side": row.get("used_side", "BUY")}
    rebuild_from = max(started, str(last_fill.get("at") or started))
    return {"tracking_version": 2, "profile": pair,
            "watch_id": row.get("watch_id") or f"{pair}:{now.timestamp()}",
            "watch_active": row.get("watch_active", True),
            "started_at": started, "started_at_epoch": row.get("started_at_epoch", now.timestamp()),
            "up_count": 0, "down_count": 0, "initialized": False,
            "last_fill": dict(last_fill), "profile_rebuild_pending": True, "counts_unknown": True,
            "profile_rebuild_from": rebuild_from, "previous_profile": row.get("profile", ""),
            "exchange": row.get("exchange", "")}


def va_scan_counts(row):
    """Crossings since admission or the latest actual fill, never a session window."""
    reset = row.get("va_count_reset") or {}
    if reset:
        return {"up": max(0, int(row.get("up_count", 0)) - int(reset["up"])),
                "down": max(0, int(row.get("down_count", 0)) - int(reset["down"])),
                "from": reset["at"]}
    if row.get("used") or row.get("counts_unknown"):
        # Old runtimes did not save counters at approval. A lifetime total is
        # not evidence of the number of crossings since that BUY.
        return {"up": None, "down": None, "from": ""}
    historical = bool(row.get("va_lookback_enabled"))
    up, down = crossing_totals(row)
    return {"up": up, "down": down,
            "from": (row.get("lookback_started_at") if historical else None) or row.get("started_at", "")}


def _local_day(value):
    try:
        at = datetime.fromisoformat(str(value))
        return (at.replace(tzinfo=VN_TZ) if at.tzinfo is None else at.astimezone(VN_TZ)).date().isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


def memory_day_counts(row, *, now):
    """Today's observed flips, independently of the retained BUY evidence."""
    today = now.astimezone(VN_TZ).date().isoformat()
    result = {"day": today, "up": None, "down": None, "from": "", "partial": False}
    day = _local_day(row.get("daily_count_day"))
    if day == today:
        try:
            return {**result, "up": max(0, int(row["daily_up_count"])),
                    "down": max(0, int(row["daily_down_count"])),
                    "from": row.get("daily_count_from", ""),
                    "partial": bool(row.get("daily_count_partial"))}
        except (KeyError, TypeError, ValueError, OverflowError):
            return result
    if day and day < today:
        return {**result, "up": 0, "down": 0}
    if day:
        return result
    started = _local_day(row.get("started_at") or (row.get("baseline") or {}).get("at"))
    observed = _local_day(row.get("observed_at"))
    if started == observed == today:
        # A legacy total is safe only when all admitted samples are from today.
        try:
            return {**result, "up": max(0, int(row.get("up_count", 0))),
                    "down": max(0, int(row.get("down_count", 0))),
                    "from": row.get("started_at") or (row.get("baseline") or {}).get("at", "")}
        except (TypeError, ValueError, OverflowError):
            return result
    if not row.get("initialized") or (observed and observed < today):
        return {**result, "up": 0, "down": 0}
    if row.get("up_count", 0) == row.get("down_count", 0) == 0:
        return {**result, "up": 0, "down": 0}
    return result  # A legacy multi-day total cannot invent today's count.


def memory_window_counts(row, *, now, prior_sessions=0, working_dates=None, holidays=None):
    """Count observed flips inside today plus the selected prior trading sessions."""
    today = now.astimezone(VN_TZ).date().isoformat()
    start = lookback_start(now, prior_sessions, working_dates, holidays) if prior_sessions else now
    result = {**memory_day_counts(row, now=now), "start": _local_day(start), "end": today}
    if not prior_sessions:
        return result
    if start is None:
        return {**result, "up": None, "down": None}
    start_day = result["start"]
    if (row.get("lookback_full_window") and row.get("lookback_ready")
            and (row.get("mode") == "SESSIONS" or row.get("va_lookback_enabled"))):
        scanned = row.get("lookback_count_days") or {}
        snapshots = row.get("lookback_live_days") or {}
        live = dict(row.get("count_days") or {})
        day = _local_day(row.get("daily_count_day"))
        if day:
            live[day] = {"up": row.get("daily_up_count", 0), "down": row.get("daily_down_count", 0)}
        totals = {key: sum(int(value.get(key, 0)) for day, value in scanned.items()
                           if start_day <= day <= today) for key in ("up", "down")}
        for day, value in live.items():
            if start_day <= day <= today:
                for key in totals:
                    totals[key] += max(0, int(value.get(key, 0)) - int(snapshots.get(day, {}).get(key, 0)))
        return {**result, **totals, "partial": False}

    def count(ledger, up, down, first, last):
        ledger = dict(ledger or {})
        if not first or not last:
            return (0, 0) if not up and not down else (None, None)
        if last < start_day or first > today:
            return 0, 0
        try:
            totals = tuple(sum(int(value[key]) for value in ledger.values()) for key in ("up", "down"))
            if totals != (int(up), int(down)):
                if start_day <= first <= last <= today:
                    return int(up), int(down)  # The complete legacy span is inside the window.
                earliest = min(ledger) if ledger else last
                unknown_end = (earliest if ledger.get(earliest, {}).get("partial") else
                               (datetime.fromisoformat(earliest) - timedelta(days=1)).date().isoformat())
                if start_day <= unknown_end and first <= today:
                    return None, None
            selected = [value for day, value in ledger.items() if start_day <= day <= today
                        and (day == today or is_working_day(datetime.fromisoformat(day).date(), working_dates, holidays))]
            return tuple(sum(int(value[key]) for value in selected) for key in ("up", "down"))
        except (TypeError, ValueError, KeyError, OverflowError):
            return None, None

    live = dict(row.get("count_days") or {})
    recorded_day = _local_day(row.get("daily_count_day"))
    if recorded_day:
        live[recorded_day] = {"up": row.get("daily_up_count"), "down": row.get("daily_down_count"),
                              "partial": bool(row.get("daily_count_partial"))}
    up, down = count(live, row.get("up_count", 0), row.get("down_count", 0),
                     _local_day(row.get("started_at") or (row.get("baseline") or {}).get("at")),
                     _local_day(row.get("observed_at")))
    if row.get("mode") == "SESSIONS" or row.get("va_lookback_enabled"):
        admitted_day = _local_day(row.get("started_at") or (row.get("baseline") or {}).get("at"))
        unscanned = (row.get("lookback_ready") is not True
                     and (not admitted_day or start_day < admitted_day))
        if row.get("lookback_ready") is False or unscanned:
            up = down = None
        else:
            historical = count(row.get("lookback_count_days"), row.get("lookback_up_count", 0),
                               row.get("lookback_down_count", 0), _local_day(row.get("lookback_started_at")),
                               _local_day(row.get("lookback_anchor_at") or row.get("started_at")))
            if up is None or historical[0] is None:
                up = down = None
            else:
                up, down = up + historical[0], down + historical[1]
    return {**result, "up": up, "down": down, "partial": False}


def seed_lookback(row, observations, *, start, now, full_window=False, **args):
    """Keep pre-admission evidence separate so VA and consumed live IDs survive toggles."""
    row = dict(row or {})
    history = {"tracking_version": 2, "watch_id": row.get("watch_id", str(now.timestamp())),
               "initialized": False, "up_count": 0, "down_count": 0}
    for at, marks in observations:
        history = advance_memory(history, marks, now=at, **args)
        if not history.get("current_ready"):
            return {**row, "lookback_ready": False}
    cross = {key: history[key] for key in _CROSS_KEYS if key in history}
    if cross:
        cross["cross_id"] = f"EMA:HISTORY:{history['watch_id']}:{args['pair']}:{cross['cross_timestamp']}"
    result = {**row, "lookback_ready": True, "lookback_started_at": start.isoformat(),
            "lookback_up_count": history.get("up_count", 0),
            "lookback_down_count": history.get("down_count", 0),
            "lookback_last_down_at": history.get("last_down_at", ""),
            "lookback_count_days": history.get("count_days", {}), "lookback_cross": cross}
    # Merge against the original event before replacing the historical slot.
    merged = adopt_history_cross(row, cross)
    for key in _CROSS_KEYS:
        if key in merged:
            result[key] = merged[key]
        else:
            result.pop(key, None)
    if "cross_source" in merged:
        result["cross_source"] = merged["cross_source"]
    else:
        result.pop("cross_source", None)
    result["lookback_cross"] = merged.get("lookback_cross", cross)
    if full_window:
        live_days = dict(row.get("count_days") or {})
        day = _local_day(row.get("daily_count_day"))
        if day:
            live_days[day] = {"up": row.get("daily_up_count", 0), "down": row.get("daily_down_count", 0)}
        result.update(lookback_full_window=True,
                      lookback_live_days=live_days,
                      lookback_live_counts={"up": int(row.get("up_count", 0)),
                                            "down": int(row.get("down_count", 0))})
    return result


def crossing_totals(row):
    """A recovered full window plus later live events, without counting both twice."""
    historical = row.get("mode") == "SESSIONS" or row.get("va_lookback_enabled")
    snapshot = row.get("lookback_live_counts") or {}
    return tuple(int(row.get("lookback_" + name + "_count", 0)) +
                 max(0, int(row.get(name + "_count", 0)) - int(snapshot.get(name, 0)))
                 if historical and row.get("lookback_full_window") else
                 int(row.get(name + "_count", 0)) + (int(row.get("lookback_" + name + "_count", 0)) if historical else 0)
                 for name in ("up", "down"))


def memory_deadline(cross_at, count, exchange, working_dates=None, holidays=None):
    start = datetime.fromisoformat(cross_at).astimezone(VN_TZ).date()
    selected = []
    day = start
    for _ in range(1500):
        if is_working_day(day, working_dates, holidays):
            selected.append(day.isoformat())
            if len(selected) == count:
                end = datetime.combine(day, datetime.min.time(), VN_TZ)
                return (end + timedelta(minutes=exchange_close_minute(exchange))).timestamp(), selected
        day += timedelta(days=1)
    return 0.0, []  # An incomplete explicit calendar cannot invent a deadline.


def refresh_memory(row, *, now, mode, sessions, exchange, working_dates=None, holidays=None,
                   va_lookback_enabled=False):
    row = dict(row or {})
    if row.get("cross_source") in {"HISTORY", "VA_HISTORY"}:
        # Preserve consumption even if the UI switches to VA and back.
        row["lookback_cross"] = {key: row[key] for key in _CROSS_KEYS if key in row}
        for key in _CROSS_KEYS:
            row.pop(key, None)
        row.pop("cross_source", None)
    historical = mode == "SESSIONS" or (mode == "VA" and va_lookback_enabled)
    if historical and not row.get("cross_id") and row.get("lookback_cross"):
        row.update(row["lookback_cross"],
                   cross_source="HISTORY" if mode == "SESSIONS" else "VA_HISTORY")
    expires, dates = (0.0, [])
    if mode == "SESSIONS" and row.get("cross_at"):
        expires, dates = memory_deadline(row["cross_at"], sessions, exchange, working_dates, holidays)
    expired = bool(expires and now.timestamp() >= expires)
    calendar_ready = mode == "VA" or not row.get("cross_id") or bool(expires)
    ready = bool(row.get("initialized") and row.get("current_ready") and calendar_ready
                 and not row.get("profile_rebuild_pending")
                 and row.get("watch_active", True)
                  and (not historical or row.get("lookback_ready") is not False
                      or row.get("cross_source") == "LIVE"))
    above = row.get("current_fast", 0) > row.get("current_slow", 0)
    valid = bool(ready and row.get("cross_id") and not expired and above)
    used = bool(row.get("used"))
    state = ("UNKNOWN" if not ready else "EXPIRED" if expired else
             "WAIT_UP" if not above else "SESSION_USED" if used and row.get("cross_id") else "SESSION_ACTIVE" if valid else
             "WAIT_UP" if not above else "WAIT_DOWN")
    return {**row, "required": True, "session": True, "tracking_version": 2,
             "mode": mode, "sessions": sessions,
             "va_lookback_enabled": bool(va_lookback_enabled), "expires_at": expires,
             "va_lookback_active": bool(mode == "VA" and va_lookback_enabled),
            "remaining_sessions": sum(day >= now.date().isoformat() for day in dates) if not expired else 0,
            "expiry_sessions": dates, "ready": ready, "valid": valid, "state": state,
            "day": now.date().isoformat()}


def advance_memory(row, current, *, now, pair, mode, sessions, exchange,
                   working_dates=None, holidays=None, va_lookback_enabled=False):
    row = dict(row or {})
    if row.get('tracking_version') == 2 and row.get('cross_id') and not row.get('cross_source'):
        row['cross_source'] = 'LIVE'  # Version 2 before lookback recorded only admitted live crossings.
    try:
        fast, slow = float(current.get("buy_ema_fast")), float(current.get("buy_ema_slow"))
        ready = current.get("signal_ready") is not False and isfinite(fast) and isfinite(slow)
    except (TypeError, ValueError, OverflowError):
        ready = False
    if not ready:
        return {**row, "current_ready": False, "ready": False, "valid": False, "state": "UNKNOWN"}
    if row.get("profile") not in {None, "", pair} or not row.get("tracking_version") == 2:
        row = reprofile_memory(row, pair, now)
    if row.get("initialized") and now.timestamp() <= float(row.get("observed_at_epoch", 0)):
        return refresh_memory(row, now=now, mode=mode, sessions=sessions, exchange=exchange,
                              working_dates=working_dates, holidays=holidays,
                              va_lookback_enabled=va_lookback_enabled)
    count_days = dict(row.get("count_days") or {})
    old_day = _local_day(row.get("daily_count_day"))
    if old_day:
        count_days[old_day] = {"up": row.get("daily_up_count", 0), "down": row.get("daily_down_count", 0),
                               "partial": bool(row.get("daily_count_partial"))}
    daily = memory_day_counts(row, now=now)
    row.update(daily_count_day=daily["day"], daily_up_count=daily["up"] or 0,
               daily_down_count=daily["down"] or 0,
               daily_count_from=daily["from"] or now.isoformat(),
               daily_count_partial=daily["partial"] or daily["up"] is None)
    row["profile"] = pair
    events = [event for event in row.get("recent_cross_events", [])
              if 0 <= now.timestamp() - float(event.get("timestamp", 0)) <= 180]
    previous_fast, previous_slow = row.get("current_fast"), row.get("current_slow")
    if row.get("initialized") and now.timestamp() > float(row.get("observed_at_epoch", 0)):
        # Count strict sign changes. Touching equality is neutral: it cannot
        # generate multiple crosses by bouncing on the same boundary.
        previous_relation = int(row.get("last_relation", 0))
        relation = 1 if fast > slow else -1 if fast < slow else 0
        if relation == 1 and previous_relation == -1:
            row["up_count"] = int(row.get("up_count", 0)) + 1
            row["daily_up_count"] += 1
            row.update(cross_at=now.isoformat(), cross_timestamp=now.timestamp(), used=False,
                       cross_id=f"EMA:{row['watch_id']}:{row['up_count']}:{now.timestamp()}",
                       previous_fast=previous_fast, previous_slow=previous_slow)
            row["cross_source"] = "LIVE"
            row.pop("cross_replayed", None)
            events.append({"timestamp": now.timestamp(), "direction": "UP"})
            row.pop("used_at", None)
            row.pop("used_order_id", None)
            row.pop("used_phase", None)
            row.pop("used_side", None)
        elif relation == -1 and previous_relation == 1:
            row["down_count"] = int(row.get("down_count", 0)) + 1
            row["daily_down_count"] += 1
            row["last_down_at"] = now.isoformat()
            events.append({"timestamp": now.timestamp(), "direction": "DOWN"})
        if relation:
            row["last_relation"] = relation
    else:
        row["last_relation"] = 1 if fast > slow else -1 if fast < slow else 0
        row["baseline"] = {"at": now.isoformat(), "buy_ema_fast": fast, "buy_ema_slow": slow}
    row.update(initialized=True, current_ready=True, current_fast=float(fast), current_slow=float(slow),
               observed_at_epoch=now.timestamp(), observed_at=now.isoformat(), recent_cross_events=events)
    count_days[daily["day"]] = {"up": row["daily_up_count"], "down": row["daily_down_count"],
                                "partial": row["daily_count_partial"]}
    # Only the display ledger is bounded; retained VA evidence and used IDs are unchanged.
    eligible_days = [day for day in sorted(count_days) if _local_day(day) == day and
                     (day == daily["day"] or is_working_day(datetime.fromisoformat(day).date(), working_dates, holidays))]
    row["count_days"] = {day: count_days[day] for day in eligible_days[-251:]}
    return refresh_memory(row, now=now, mode=mode, sessions=sessions, exchange=exchange,
                          working_dates=working_dates, holidays=holidays,
                          va_lookback_enabled=va_lookback_enabled)


def memory_caption(row):
    mode = (f"∞+{row.get('sessions', 3)}P" if row.get("va_lookback_enabled") else "∞") if row.get("mode", "VA") == "VA" else f"⏳{row.get('remaining_sessions', 0)}/{row.get('sessions', 3)}P"
    symbol = {"SESSION_ACTIVE": "ĐÃ CẮT LÊN", "SESSION_USED": "ĐÃ KHỚP" if row.get("used_phase") == "FILLED" else "CHỜ ĐỐI SOÁT", "EXPIRED": "HẾT HẠN",
              "WAIT_UP": "CHỜ CẮT LÊN", "WAIT_DOWN": "CHỜ XUỐNG RỒI LÊN",
              "UNKNOWN": "CHỜ DỮ LIỆU"}.get(row.get("state"), "CHỜ")
    historical = row.get("mode") == "SESSIONS" or row.get("va_lookback_enabled")
    if row.get("mode", "VA") == "VA":
        counts = va_scan_counts(row)
        up, down = counts["up"], counts["down"]
        up, down = ("—", "—") if up is None else (up, down)
    else:
        up, down = crossing_totals(row)
    return f"{mode} · ↑{up} ↓{down} · {symbol}"


def memory_count_scope(row, *, holidays=None, working_dates=None):
    """Show the trading-session span behind cumulative ↑/↓, including old saved rows."""
    if not isinstance(row, dict):
        return None
    historical = row.get("mode") == "SESSIONS" or bool(row.get("va_lookback_enabled"))
    start = (row.get("lookback_started_at") if historical and row.get("lookback_ready") is True else None)
    start = start or row.get("started_at") or (row.get("baseline") or {}).get("at")
    if row.get("mode", "VA") == "VA":
        start = va_scan_counts(row)["from"]
    end = row.get("observed_at")
    if not start or not end:
        return None
    try:
        first_at = datetime.fromisoformat(str(start))
        last_at = datetime.fromisoformat(str(end))
        first = (first_at.replace(tzinfo=VN_TZ) if first_at.tzinfo is None else first_at.astimezone(VN_TZ)).date()
        last = (last_at.replace(tzinfo=VN_TZ) if last_at.tzinfo is None else last_at.astimezone(VN_TZ)).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    span = (last - first).days
    if span < 0 or span > 1500:
        return None
    sessions = sum(is_working_day(first + timedelta(days=offset), working_dates, holidays)
                   for offset in range(span + 1))
    return {"start": first.isoformat(), "end": last.isoformat(), "sessions": sessions}


def memory_hint(row, *, holidays=None, working_dates=None):
    history = ("⏳: dùng cắt lên trong X phiên gần nhất, gồm phiên hiện tại khi đã mở; giữ X phiên từ lần cắt (tính cả phiên cắt).\n"
               if row.get("mode") == "SESSIONS" else
               "∞ VA + quét: lấy lần cắt trong X phiên gần nhất, rồi nhớ tới khi dùng.\n"
               if row.get("va_lookback_enabled") else "∞: chỉ ghi nhận từ khi thêm mã, nhớ tới khi dùng.\n")
    scan_start = row.get("lookback_started_at") if row.get("mode") == "SESSIONS" or row.get("va_lookback_enabled") else None
    scope = memory_count_scope(row, holidays=holidays, working_dates=working_dates)
    fields = memory_fields(row)
    up, down = fields["ema_memory_up_count"], fields["ema_memory_down_count"]
    period = ("Chưa lưu mốc reset của BUY cũ; không dùng tổng cắt cũ làm số cắt còn hiệu lực.\n"
              if up == "" or down == "" else
              f"{up + down} lần cắt = {up} lên + {down} xuống. "
              f"Phạm vi đếm: {scope['start']} → {scope['end']} · {scope['sessions']} phiên giao dịch theo lịch. "
              "Bộ đếm là tích lũy trong phạm vi này, không phải số lần cắt của từng phiên.\n"
              if scope else f"{up + down} lần cắt = {up} lên + {down} xuống. Phạm vi đếm: chưa có đủ mốc thời gian đã lưu.\n")
    if row.get("mode", "VA") == "VA":
        period += "VA đếm từ lúc theo dõi mã; BUY có khớp hoặc SELL hết cổ mới reset về 0. SELL một phần còn cổ, xếp lệnh, LO chưa khớp, hủy khớp 0, qua ngày và chờ RSI/giờ/vốn không reset.\n"
    if row.get("used_order_id"):
        label = "Đã khớp" if row.get("used_phase") == "FILLED" else "Chờ đối soát lệnh cũ"
        period += f"{label} {row.get('used_side', 'BUY')} #{row['used_order_id'][:8]} · {row.get('used_at', '—')}.\n"
    rebuilding = (f"Đang tính lại EMA {row.get('profile', '')} từ mốc đã theo dõi {row.get('profile_rebuild_from', '—')}; chờ đủ dữ liệu.\n"
                  if row.get("profile_rebuild_pending") else "")
    return (rebuilding + history + period + "↑↓: số lần EMA 1D tạm tính đổi phía theo mẫu giá app nhận trong phiên; có thể cắt nhiều lần cùng ngày. Quét trước tái dựng từ giá đóng mỗi phút, không phát lại từng tick; ⏳: phiên còn/tổng.\n"
            "EMA nhanh < EMA chậm: chỉ chờ cắt LÊN, không cần xuống thêm lần nữa. "
            "EMA bằng nhau là trung tính, chưa ghi nhận cắt lên. "
            "Nếu bắt đầu theo dõi khi EMA nhanh đã ở trên mà chưa có lần cắt hợp lệ: chờ xuống rồi lên.\n"
            f"Bắt đầu theo dõi: {row.get('started_at', '—')}. Quét trước từ: {scan_start or 'OFF'}. "
            f"Cắt lên gần nhất: {row.get('cross_at', '—')}.\n"
            "Sau khi ghi nhận cắt lên, VA giữ lần cắt tới khi dùng; RSI có thể đạt sau, không cần cắt lên lần nữa. "
            "BUY vẫn kiểm tra EMA/RSI hiện tại và các khóa vào lệnh.")


def memory_fields(row):
    """Flat metadata survives both CSV events and periodic TRACE exports."""
    values = {key: row.get(key, "") for key in
              ("tracking_version", "mode", "sessions", "remaining_sessions", "up_count", "down_count", "started_at",
               "used_phase", "used_side", "used_order_id", "used_at")}
    if row.get("mode") == "SESSIONS" or row.get("va_lookback_enabled"):
        values["up_count"], values["down_count"] = crossing_totals(row)
        values["started_at"] = row.get("lookback_started_at") or values["started_at"]
    if row.get("mode", "VA") == "VA":
        counts = va_scan_counts(row)
        values.update(up_count=counts["up"] if counts["up"] is not None else "",
                      down_count=counts["down"] if counts["down"] is not None else "", started_at=counts["from"])
    return {"ema_memory_" + key: value for key, value in values.items()}


def memory_from_fields(raw):
    row = {key: raw.get("ema_memory_" + key) for key in
           ("tracking_version", "mode", "sessions", "remaining_sessions", "up_count", "down_count", "started_at",
            "used_phase", "used_side", "used_order_id", "used_at")}
    for key in ("tracking_version", "sessions", "remaining_sessions", "up_count", "down_count"):
        try:
            row[key] = int(row[key] or 0)
        except (ValueError, TypeError):
            row[key] = 0
    row.update(state=raw.get("ema_cross_state", "UNKNOWN"), cross_at=raw.get("ema_cross_at", ""),
               required=str(raw.get("ema_cross_required", "")).lower() == "true",
               counts_unknown=raw.get("ema_memory_up_count") in {None, ""}
                              or raw.get("ema_memory_down_count") in {None, ""})
    return row
