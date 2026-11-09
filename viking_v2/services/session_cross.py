"""Recover admitted EMA observations and optional prior-session crossings."""
from __future__ import annotations

from datetime import datetime, timedelta
from math import isfinite
from pathlib import Path

from ..rules.business import ema
from ..storage import AtomicJSONStore
from ..trading.market import VN_TZ, exchange_sessions
from ..trading.validation import MAX_DECISION_AGE


def merge_ranges(ranges):
    merged = []
    for left, right in sorted(ranges):
        if right <= left:
            continue
        if merged and left <= merged[-1][1]:
            merged[-1][1] = max(right, merged[-1][1])
        else:
            merged.append([left, right])
    return merged


def missing_ranges(targets, covered):
    missing = []
    for start, end in targets:
        cursor = start
        for left, right in merge_ranges(covered):
            if right <= cursor or left >= end:
                continue
            if left > cursor:
                missing.append([cursor, min(left, end)])
            cursor = max(cursor, right)
        if cursor < end:
            missing.append([cursor, end])
    return missing


class SessionPriceCache:
    """Prices are shared by both books; mode switches never refetch history."""

    def __init__(self, path: str | Path, client):
        self.store = AtomicJSONStore(path, default={"symbols": {}})
        raw = self.store.read()
        self.rows = raw.get("symbols", {}) if isinstance(raw, dict) else {}
        self.client = client
        self._saved_at = {}

    def observe(self, symbol, price, now, exchange, *, recover=False):
        symbol = str(symbol).upper()
        now = now.astimezone(VN_TZ)
        stamp, day = now.timestamp(), now.date().isoformat()
        bucket = int(stamp) // 60 * 60
        midnight = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        targets = [[midnight + start * 60, min(bucket, midnight + end * 60)]
                   for start, end, _ in exchange_sessions(exchange)
                   if midnight + start * 60 < bucket]
        targets = merge_ranges(targets)
        row = self.rows.get(symbol) or {}
        if row.get("day") != day:
            row = {"day": day, "prices": {}, "ranges": [], "retry_at": 0.0, "revision": 0}
        prices = row["prices"]
        if not isfinite(float(price)) or float(price) <= 0:
            return {**row, "ready": False, "cutoff": bucket, "midnight": midnight}
        prior = row.get("pending") or {}
        if prior and bucket < prior["bucket"]:
            return {**row, "ready": False, "cutoff": bucket, "midnight": midnight}
        revision_before = row["revision"]
        if prior and bucket > prior["bucket"]:
            if bucket == prior["bucket"] + 60 and 0 <= stamp - prior["seen_at"] <= MAX_DECISION_AGE:
                prices[str(prior["bucket"])] = prior["price"]
                row["ranges"] = merge_ranges([*row["ranges"], [prior["bucket"], bucket]])
                row["revision"] += 1
        if not prior or bucket >= prior["bucket"]:
            row["pending"] = {"bucket": bucket, "price": float(price), "seen_at": stamp}
        gaps = missing_ranges(targets, row["ranges"])
        if recover and gaps and stamp >= row.get("retry_at", 0):
            for left, right in gaps:
                try:
                    data = self.client.get_ohlc(symbol, "1", left, right - 1)
                    keys = ("t", "o", "h", "l", "c", "v")
                    if isinstance(data, dict) and data.get("s") == "no_data":
                        data = {"s": "no_data", **{key: data.get(key, []) for key in keys}}
                    if (not isinstance(data, dict) or any(not isinstance(data.get(key), list) for key in keys)
                            or any(len(data[key]) != len(data["t"]) for key in keys)
                            or str(data.get("s", "ok")).lower() not in {"ok", "no_data"}):
                        raise ValueError("MINUTE_HISTORY_UNAVAILABLE")
                    fetched = {}
                    for raw_time, raw_price in zip(data["t"], data["c"]):
                        point, close = int(float(raw_time)), float(raw_price)
                        if not isfinite(close) or close <= 0 or point % 60:
                            raise ValueError("MINUTE_HISTORY_INVALID")
                        if left <= point < right:
                            fetched[str(point)] = close
                    prices.update(fetched)
                    row["ranges"] = merge_ranges([*row["ranges"], [left, right]])
                    row["revision"] += 1
                    row["retry_at"] = 0.0
                except Exception:
                    row["retry_at"] = stamp + 60.0
                    break
        self.rows[symbol] = row
        if (not prior or bucket != prior["bucket"] or revision_before != row["revision"]
                or stamp - self._saved_at.get(symbol, 0) >= 10):
            self.store.write({**self.store.read(), "symbols": self.rows})
            self._saved_at[symbol] = stamp
        return {**row, "ready": not missing_ranges(targets, row["ranges"]),
                "cutoff": bucket, "midnight": midnight}


class SessionCrossService:
    """Durable memory from admission; closed minutes recover only unseen gaps."""

    def __init__(self, cache, rule_state):
        self.cache, self.rule_state = cache, rule_state
        raw = cache.store.read()
        self.recovered = raw.get("cross_recovery", {}) if isinstance(raw, dict) else {}

    def rebuild_profile(self, source, symbol, bars, params, now, exchange, *,
                        observation_mode="REALTIME", recover=True, working_dates=None, holidays=None,
                        current=None):
        """Recompute a changed pair within the admitted epoch, including fill boundaries."""
        from ..rules.business import indicator_snapshot
        from ..rules.ema_memory import advance_memory, consume_cross, reprofile_memory
        from ..trading.market import exchange_close_minute, history_working_dates, is_working_day
        pair = f"{params.buy_ema_fast}/{params.buy_ema_slow}"
        source = reprofile_memory(source, pair, now)
        if not source.get("profile_rebuild_pending"):
            return source
        pending = {**source, "ready": False, "valid": False, "state": "UNKNOWN"}
        try:
            start = datetime.fromisoformat(source["profile_rebuild_from"]).astimezone(VN_TZ)
            fill = source.get("last_fill") or {}
            cutoff = datetime.fromisoformat(fill["at"]).astimezone(VN_TZ) if fill.get("at") else None
        except (KeyError, ValueError, TypeError):
            return pending
        if start > now or cutoff and cutoff > now:
            return pending
        if cutoff:
            start = max(start, cutoff)
        pending["profile_rebuild_from"] = start.isoformat()
        # A minute closing during the fill's minute cannot prove a new cross
        # happened after that fill. Consume its evidence before considering later prices.
        fill_boundary = (cutoff.replace(second=0, microsecond=0) + timedelta(minutes=1)
                         if cutoff and (cutoff.second or cutoff.microsecond) else cutoff)
        working_dates = history_working_dates(working_dates, bars, now)
        args = dict(pair=pair, mode=params.buy_ema_cross_mode, sessions=params.buy_ema_cross_sessions,
                    exchange=exchange, working_dates=working_dates, holidays=holidays,
                    va_lookback_enabled=params.buy_ema_va_lookback_enabled)
        observations = []
        if observation_mode == "CLOSED":
            completed = [bar for bar in bars if bool(bar.get("closed", True))]
            for index, bar in enumerate(completed):
                day = datetime.fromtimestamp(float(bar["time"]), VN_TZ).date()
                at = datetime.combine(day, datetime.min.time(), VN_TZ) + timedelta(minutes=exchange_close_minute(exchange))
                if at <= now:
                    observations.append((at, indicator_snapshot(completed[:index + 1], params.buy_ema_fast,
                                                                params.buy_ema_slow, params.rsi_period)))
        else:
            points, ready = (self._samples(symbol, int(start.timestamp()) // 60 * 60 - 60,
                                           now, exchange, working_dates, holidays)
                             if recover else ([], False))
            if not ready:
                return pending
            for stamp, price in points:
                if stamp >= now.timestamp():
                    continue
                at = datetime.fromtimestamp(stamp, VN_TZ)
                marks, _ = self._marks(bars, price, at.date(), params)
                if marks is None:
                    return pending
                observations.append((at, marks))
            seen = {at.date() for at, _ in observations}
            missing = False
            day = start.date()
            while day <= now.date():
                midnight = datetime.combine(day, datetime.min.time(), VN_TZ).timestamp()
                needs_prices = any(
                    (int(max(start.timestamp(), midnight + left * 60)) // 60 + 1) * 60
                    <= min(now.timestamp(), midnight + right * 60)
                    for left, right, _ in exchange_sessions(exchange))
                if is_working_day(day, working_dates, holidays) and needs_prices and day not in seen:
                    left = datetime.combine(day, datetime.min.time(), VN_TZ).timestamp()
                    cached = self.recovered.get(symbol, {})
                    cached["ranges"] = [[lo, hi] for lo, hi in cached.get("ranges", [])
                                        if hi <= left or lo >= left + 86400]
                    cached["retry_at"] = now.timestamp() + 60
                    missing = True
                day += timedelta(days=1)
            if missing:
                raw = self.cache.store.read()
                self.cache.store.write({**raw, "cross_recovery": self.recovered})
                return {**pending, "profile_rebuild_issue": "MINUTE_HISTORY"}
        # One real observation at/before admission establishes the relation;
        # an already-above first sample must never invent a pre-admission cross.
        before = [point for point in observations if point[0] <= start]
        observations = ([before[-1]] if before else []) + [point for point in observations if point[0] > start]
        if not observations:
            return pending
        row = {name: source[name] for name in ("tracking_version", "profile", "watch_id", "watch_active",
               "started_at", "started_at_epoch", "last_fill", "previous_profile", "recovered_anchor") if name in source}
        row.update(initialized=False, up_count=0, down_count=0)
        filled = False
        for at, marks in observations:
            if cutoff and not filled and at > fill_boundary:
                row = consume_cross(row, now=cutoff, order_id=fill.get("order_id", ""), side=fill.get("side", "BUY"))
                filled = True
            row = advance_memory(row, marks, now=at, **args)
            if not row.get("current_ready"):
                return pending
        if cutoff and not filled and current is not None and now <= fill_boundary:
            row = advance_memory(row, current, now=now, **args)
            current = None
        if cutoff and not filled:
            row = consume_cross(row, now=cutoff, order_id=fill.get("order_id", ""), side=fill.get("side", "BUY"))
        if current is not None:
            row = advance_memory(row, current, now=now, **args)
        if row.get("cross_id"):
            row.update(cross_id=f"EMA:REPLAY:{row['watch_id']}:{pair}:{row['cross_timestamp']}",
                       cross_source="RECOVERED", cross_replayed=True)
        row.update(profile_rebuild_pending=False, profile_rebuilt_at=now.isoformat(), counted_from=start.isoformat(), exchange=exchange,
                   observation_mode=observation_mode)
        return row

    def _lookback(self, row, symbol, bars, params, now, args, observation_mode, recover=True, current=None):
        from ..rules.business import indicator_snapshot
        from ..rules.ema_memory import recent_session_start, seed_lookback
        from ..trading.market import exchange_close_minute, is_working_day
        if params.buy_ema_cross_mode != "SESSIONS" and not (
                params.buy_ema_cross_mode == "VA" and params.buy_ema_va_lookback_enabled):
            return row
        if row.get("tracking_version") != 2:
            row = {"tracking_version": 2, "watch_id": f"{args['pair']}:{now.timestamp()}",
                   "started_at": now.isoformat(), "started_at_epoch": now.timestamp(),
                   "initialized": False, "up_count": 0, "down_count": 0}
        # Rebuild a rolling window once per session, also repairing runtimes
        # whose old forward-only calendar silently skipped past observations.
        key = f"RECENT:{args['pair']}:{params.buy_ema_cross_sessions}:{observation_mode}:{params.buy_ema_cross_mode}:{now.date()}"
        activated = (params.buy_ema_cross_mode != "VA" or row.get("va_lookback_active") is True)
        if row.get("lookback_key") == key and row.get("lookback_ready") and activated:
            return row
        row = dict(row)
        if row.get("lookback_key") != key or not activated:
            row.update(lookback_key=key, lookback_requested_at=now.isoformat(),
                       lookback_ready=False,
                       lookback_up_count=0, lookback_down_count=0, lookback_last_down_at="")
        start = recent_session_start(now, params.buy_ema_cross_sessions, args["exchange"],
                                     working_dates=args.get("working_dates"), holidays=args.get("holidays"),
                                     closed=observation_mode == "CLOSED")
        if start is None:
            return {**row, "lookback_ready": False}
        row["lookback_anchor_at"] = now.isoformat()
        baseline = row.get("baseline") or {}
        baseline_at = datetime.fromisoformat(baseline['at']) if baseline.get('at') else None
        last = float(row.get("observed_at_epoch", 0) or 0)
        cutoff = min(now.timestamp(), last) if row.get("initialized") and last else now.timestamp()
        if cutoff <= start.timestamp():
            return {**row, "lookback_ready": True, "lookback_started_at": start.isoformat(),
                    "lookback_up_count": 0, "lookback_down_count": 0, "lookback_cross": {},
                    "lookback_last_down_at": ""}
        prior = [bar for bar in bars if bool(bar.get("closed", True))
                 and datetime.fromtimestamp(float(bar["time"]), VN_TZ).date() < start.date()]
        if len(prior) < params.buy_ema_slow:
            return {**row, 'lookback_ready': False}
        marks = indicator_snapshot(prior, params.buy_ema_fast, params.buy_ema_slow, params.rsi_period)
        observations = [(start - timedelta(microseconds=1), marks)]
        end = datetime.fromtimestamp(cutoff, VN_TZ)
        if observation_mode == "CLOSED":
            for index, bar in enumerate(bars):
                day = datetime.fromtimestamp(float(bar["time"]), VN_TZ).date()
                at = datetime.combine(day, datetime.min.time(), VN_TZ) + timedelta(minutes=exchange_close_minute(args['exchange']))
                if (bool(bar.get("closed", True)) and is_working_day(day,args.get('working_dates'),args.get('holidays'))
                        and start.timestamp() <= at.timestamp() < cutoff):
                    observations.append((at, indicator_snapshot(bars[:index+1], params.buy_ema_fast,
                                                                 params.buy_ema_slow, params.rsi_period)))
        else:
            points, ready = self._samples(symbol, start.timestamp(), end, args['exchange'],
                                          args.get('working_dates'), args.get('holidays'), checked_at=now) if recover else ([], False)
            if not ready:
                return {**row, "lookback_ready": False}
            for stamp, price in points:
                if stamp >= cutoff:
                    continue  # The fresh observation owns the current boundary.
                at = datetime.fromtimestamp(stamp, VN_TZ)
                marks, _ = self._marks(bars, price, at.date(), params)
                observations.append((at, marks or {}))
        if baseline_at and start.timestamp() <= baseline_at.timestamp() <= cutoff:
            observations.append((baseline_at, baseline))
        if row.get("initialized") and last and start.timestamp() <= last <= cutoff:
            observations.append((datetime.fromtimestamp(last, VN_TZ),
                                 {"buy_ema_fast": row["current_fast"], "buy_ema_slow": row["current_slow"]}))
        elif current is not None:
            observations.append((now,current))
        observations = sorted(dict(observations).items())  # Actual baseline/current owns equal-time boundaries.
        seeded = seed_lookback(row, observations, start=start, now=now, full_window=True, **args)
        if seeded.get("lookback_ready") and not row.get("initialized"):
            # Compare the first fresh quote with the last verified historical
            # sign, so an opening/current-minute cross is not missed.
            at, marks = observations[-1]
            fast, slow = marks['buy_ema_fast'], marks['buy_ema_slow']
            seeded.update(initialized=True, current_ready=True, current_fast=fast, current_slow=slow,
                          last_relation=1 if fast > slow else -1 if fast < slow else 0,
                          observed_at_epoch=at.timestamp(), observed_at=at.isoformat(), profile=args['pair'])
            if current is not None:
                seeded['baseline'] = {'at':now.isoformat(),'buy_ema_fast':fast,'buy_ema_slow':slow}
        return seeded

    def observe_closed(self, symbol, stream, bars, params, now, exchange, *, working_dates=None, holidays=None):
        """CLOSED counts completed daily observations, with bounded optional lookback."""
        from ..rules.business import indicator_snapshot
        from ..rules.ema_memory import advance_memory, refresh_memory
        from ..trading.market import exchange_close_minute, history_working_dates
        working_dates = history_working_dates(working_dates, bars, now)
        row = self.rule_state.session_cross(symbol, stream)
        if row.get("observation_mode") not in {None, "CLOSED"}:
            row["profile"] = "RESET:MODE"
        args = dict(pair=f"{params.buy_ema_fast}/{params.buy_ema_slow}", mode=params.buy_ema_cross_mode,
                    sessions=params.buy_ema_cross_sessions, exchange=exchange,
                     working_dates=working_dates, holidays=holidays,
                     va_lookback_enabled=params.buy_ema_va_lookback_enabled)
        completed = [bar for bar in bars if bool(bar.get("closed", True))]
        def marks(values):
            return indicator_snapshot(values, params.buy_ema_fast, params.buy_ema_slow, params.rsi_period)
        row = self.rebuild_profile(row, symbol, completed, params, now, exchange,
                                   observation_mode="CLOSED", working_dates=working_dates, holidays=holidays)
        if row.get("profile_rebuild_pending"):
            return self.rule_state.save_session_cross(symbol, stream, row)
        row = self._lookback(row, symbol, completed, params, now, args, "CLOSED")
        if not row.get("initialized"):
            row = advance_memory(row, marks(completed), now=now, **args)
        else:
            for index, bar in enumerate(completed):
                day = datetime.fromtimestamp(float(bar["time"]), VN_TZ).date()
                closed_at = datetime.combine(day, datetime.min.time(), VN_TZ) + timedelta(minutes=exchange_close_minute(exchange))
                if float(row.get("observed_at_epoch", 0)) < closed_at.timestamp() <= now.timestamp():
                    row = advance_memory(row, marks(completed[:index+1]), now=closed_at, **args)
        row = refresh_memory(row, now=now, **{key: value for key,value in args.items() if key != "pair"})
        row["exchange"] = exchange
        row["observation_mode"] = "CLOSED"
        return self.rule_state.save_session_cross(symbol, stream, row)

    def _samples(self, symbol, start, now, exchange, working_dates, holidays, *, checked_at=None):
        from ..trading.market import is_working_day
        row = self.recovered.setdefault(symbol, {"ranges": [], "prices": {}, "retry_at": 0})
        checked_at = checked_at or now
        targets = []
        day = datetime.fromtimestamp(start, VN_TZ).date()
        while day <= now.date():
            if is_working_day(day, working_dates, holidays):
                midnight = datetime.combine(day, datetime.min.time(), VN_TZ).timestamp()
                for left, right, _ in exchange_sessions(exchange):
                    lo = max(int(start) // 60 * 60, int(midnight + left * 60))
                    hi = min(int(now.timestamp()) // 60 * 60, int(midnight + right * 60))
                    if hi > lo:
                        targets.append([lo, hi])
            day += timedelta(days=1)
        gaps = missing_ranges(targets, row["ranges"])
        if gaps and checked_at.timestamp() < row.get("retry_at", 0):
            return [], False
        for left, right in gaps:
            try:
                data = self.cache.client.get_ohlc(symbol, "1", left, right - 1)
                if not isinstance(data, dict) or data.get("s", "ok") not in {"ok", "no_data"}:
                    raise ValueError("MINUTE_HISTORY_UNAVAILABLE")
                keys = ("t", "o", "h", "l", "c", "v")
                if data.get('s') == 'no_data':
                    data = {**data, **{key:data.get(key,[]) for key in keys}}
                if any(not isinstance(data.get(key), list) for key in keys):
                    raise ValueError("MINUTE_HISTORY_UNAVAILABLE")
                if any(len(data.get(key, [])) != len(data.get("t", [])) for key in keys):
                    raise ValueError("MINUTE_HISTORY_INCOMPLETE")
                for stamp, price in zip(data.get("t", []), data.get("c", [])):
                    stamp, price = int(float(stamp)), float(price)
                    if stamp % 60 or not isfinite(price) or price <= 0:
                        raise ValueError("MINUTE_HISTORY_INVALID")
                    if left <= stamp < right:
                        row["prices"][str(stamp)] = price
                row["ranges"] = merge_ranges([*row["ranges"], [left, right]])
                row["retry_at"] = 0
            except Exception:
                row["retry_at"] = checked_at.timestamp() + 60
                raw = self.cache.store.read()
                self.cache.store.write({**raw, "cross_recovery": self.recovered})
                return [], False
        if gaps:
            raw = self.cache.store.read()
            self.cache.store.write({**raw, "cross_recovery": self.recovered})
        return sorted((int(stamp) + 60, price) for stamp, price in row["prices"].items()
                      if start < int(stamp) + 60 <= now.timestamp()), True

    @staticmethod
    def _marks(bars, price, day, params):
        history = []
        for bar in bars:
            try:
                if datetime.fromtimestamp(float(bar["time"]), VN_TZ).date() < day:
                    value = float(bar["close"])
                    if isfinite(value) and value > 0:
                        history.append((float(bar["time"]), value))
            except (KeyError, ValueError, TypeError, OverflowError, OSError):
                continue
        values = [price for _, price in sorted(dict(history).items())]
        if len(values) < params.buy_ema_slow:
            return None, None
        fast = ema(values, params.buy_ema_fast)[-1]
        slow = ema(values, params.buy_ema_slow)[-1]
        a, b = 2 / (params.buy_ema_fast + 1), 2 / (params.buy_ema_slow + 1)
        threshold = (slow * (1 - b) - fast * (1 - a)) / (a - b)
        return {"buy_ema_fast": fast + a * (price - fast),
                "buy_ema_slow": slow + b * (price - slow)}, threshold

    def observe(self, symbol, stream, bars, indicators, params, now, exchange, *,
                recover=True, working_dates=None, holidays=None):
        from ..rules.ema_memory import advance_memory
        now = now.astimezone(VN_TZ)
        row = self.rule_state.session_cross(symbol, stream)
        from ..trading.market import history_working_dates
        working_dates = history_working_dates(working_dates, bars, now)
        if row.get("tracking_version") != 2:
            row = {}
        if row.get("watch_active") is False:
            return {**row, "valid": False, "ready": False, "state": "UNKNOWN"}
        if row.get("observation_mode") not in {None, "REALTIME"}:
            row["profile"] = "RESET:MODE"
        args = dict(pair=f"{params.buy_ema_fast}/{params.buy_ema_slow}",
                    mode=params.buy_ema_cross_mode, sessions=params.buy_ema_cross_sessions,
                     exchange=exchange, working_dates=working_dates, holidays=holidays,
                     va_lookback_enabled=params.buy_ema_va_lookback_enabled)
        row = self.rebuild_profile(row, symbol, bars, params, now, exchange, recover=recover,
                                   working_dates=working_dates, holidays=holidays, current=indicators)
        if row.get("profile_rebuild_pending"):
            return self.rule_state.save_session_cross(symbol, stream, row)
        row = self._lookback(row, symbol, bars, params, now, args, "REALTIME", recover, current=indicators)
        last = float(row.get("observed_at_epoch", 0))
        if row.get("initialized") and now.timestamp() - last > MAX_DECISION_AGE:
            points, ready = self._samples(symbol, last, now, exchange, working_dates, holidays) if recover else ([], False)
            if not ready:
                return self.rule_state.save_session_cross(symbol, stream,
                    {**row, "current_ready": False, "ready": False, "valid": False, "state": "UNKNOWN"})
            for stamp, price in points:
                if stamp >= now.timestamp():
                    # The current fresh observation owns this exact boundary.
                    continue
                when = datetime.fromtimestamp(stamp, VN_TZ)
                marks, _ = self._marks(bars, price, when.date(), params)
                if marks is None:
                    return self.rule_state.save_session_cross(symbol, stream,
                        {**row, "current_ready": False, "ready": False, "valid": False, "state": "UNKNOWN"})
                row = advance_memory(row, marks, now=when, **args)
        row = advance_memory(row, indicators, now=now, **args)
        _, threshold = self._marks(bars, float(bars[-1]["close"]), now.date(), params) if bars else (None, None)
        row.update(threshold_price=threshold if threshold is not None else 1e30, exchange=exchange, observation_mode="REALTIME")
        if threshold is None or float(bars[-1]["close"]) <= threshold:
            row.update(valid=False, state="WAIT_UP" if row.get("ready") else "UNKNOWN")
        return self.rule_state.save_session_cross(symbol, stream, row)
