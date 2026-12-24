"""Background screening on completed HOSE sessions for the signal desk."""
from datetime import datetime
from queue import Empty, SimpleQueue
from threading import Event, Thread

from ..storage import AtomicJSONStore
from ..trading.market import VN_TZ, exchange_close_minute
from .volume_scanner import VN100_AS_OF, VN100_SYMBOLS_BY_MARKET_CAP, evaluate_volume_change


RETRY_SECONDS = 300
REPORT_ITEMS_PER_DIRECTION = 4


def ranked_candidates(candidates, order="absolute"):
    sort_keys = {"absolute": lambda pct: -abs(pct), "descending": lambda pct: -pct,
                 "ascending": lambda pct: pct}
    key = sort_keys[order]
    return sorted(candidates.items(), key=lambda item: (key(item[1]), item[0]))


def watchlist_message(volume):
    rows = ranked_candidates(volume["candidates"])
    up = [(symbol, pct) for symbol, pct in rows if pct > 0]
    down = [(symbol, pct) for symbol, pct in rows if pct < 0]
    sessions = volume["sessions_per_group"]
    lines = [f"VIKING · VN100 · {volume['session']}",
             f"KL TB {sessions} phiên mới / {sessions} phiên trước · ngưỡng ±{volume['threshold_pct']:g}%",
             f"{len(rows)} mã đạt · {len(up)} tăng / {len(down)} giảm · Quét {volume['checked']}/{volume['total']}"]
    for label, group in (("Tăng mạnh", up), ("Giảm mạnh", down)):
        if group:
            sample = " · ".join(f"{symbol} {pct:+.1f}%" for symbol, pct in group[:REPORT_ITEMS_PER_DIRECTION])
            lines.append(f"{label}  {sample}")
    if max(len(up), len(down)) > REPORT_ITEMS_PER_DIRECTION:
        lines.append("Danh sách đầy đủ trong Watchlist Viking.")
    return "\n".join(lines)


def bar_session(bar):
    value = bar["time"]
    if isinstance(value, (float, int)):
        return datetime.fromtimestamp(value, VN_TZ).date().isoformat()
    return str(value)[:10]


def closed_sessions(bars, now, working_dates, holidays, count):
    if not working_dates:
        return ()
    today = now.date().isoformat()
    before_close = now.hour * 60 + now.minute < exchange_close_minute("HOSE")
    observed = {bar_session(bar) for bar in bars if bar.get("closed")}
    dates = sorted(day for day in observed.difference(holidays)
                   if day < today or (day == today and not before_close))
    expected = [day for day in working_dates if day < today or (day == today and not before_close)]
    if len(dates) < count or (expected and dates[-1] < max(expected)):
        return ()
    return tuple(dates[-count:])


class SignalVolumeFilter:
    def __init__(self, path, scanner_market, *, symbols=VN100_SYMBOLS_BY_MARKET_CAP):
        self.store = AtomicJSONStore(path, default={})
        self.snapshot = self.store.read()
        self.market = scanner_market
        self.symbols = tuple(symbols)
        self.results = SimpleQueue()
        self.stop = Event()
        self.thread = None
        self.retry_at = self.snapshot.get("retry_at", 0.0)
        self.requested_key = self.snapshot.get("key")
        self.completed_request = self.snapshot.get("completed_request", 0)
        self.scanned = 0
        self.scan_total = 0

    def poll(self, dates, threshold, now, request=0, *, can_scan=True):
        key = [VN100_AS_OF, *dates]
        if dates and key != self.requested_key:
            self.requested_key = key
            self.retry_at = 0.0
        histories = {}
        try:
            finished, checked, details, loaded, accepted_request = self.results.get_nowait()
        except Empty:
            pass
        else:
            self.thread = None
            if finished == key and dates:
                backfill = self.snapshot.get("key") == key and accepted_request <= self.completed_request
                prior = self.snapshot.get("checked", {}) if backfill else {}
                prior_details = self.snapshot.get("details", {}) if backfill else {}
                self.completed_request = max(self.completed_request, accepted_request)
                self.retry_at = now + RETRY_SECONDS
                self.snapshot = {"key": key, "checked": {**prior, **checked},
                                 "details": {**prior_details, **details}, "completed_at": now,
                                 "retry_at": self.retry_at, "completed_request": self.completed_request}
                self.store.write(self.snapshot)
                histories = loaded

        current = self.snapshot if dates and self.snapshot.get("key") == key else {}
        checked = current.get("checked", {})
        details = current.get("details", {})
        candidates = {symbol: pct for symbol, pct in checked.items()
                      if pct is not None and abs(pct) >= threshold}
        refresh = request > self.completed_request
        pending = [symbol for symbol in self.symbols if refresh or symbol not in checked or symbol not in details]
        if can_scan and dates and pending and self.thread is None and now >= self.retry_at:
            self.scanned, self.scan_total = 0, len(pending)
            self.thread = Thread(target=self._scan, args=(key, dates, pending, threshold, request),
                                 name="viking-vn100-volume", daemon=True)
            self.thread.start()
        status = {"session": dates[-1] if dates else "", "checking": bool(self.thread),
                  "sessions_per_group": len(dates) // 2, "threshold_pct": threshold, "dates": list(dates),
                  "checked": len(checked), "total": len(self.symbols), "candidates": candidates,
                  "symbols": list(self.symbols), "results": {symbol: {**details.get(symbol, {}), "change_pct": pct}
                    for symbol, pct in checked.items()},
                  "completed_at": current.get("completed_at", 0),
                  "scanned": self.scanned, "scan_total": self.scan_total,
                  "refresh_pending": refresh, "completed_request": self.completed_request,
                  "retry_at": self.retry_at if pending else 0}
        return status, {symbol: bars for symbol, bars in histories.items() if symbol in candidates}

    def _scan(self, key, dates, pending, threshold, request):
        checked, details, histories = {}, {}, {}
        for index, symbol in enumerate(pending, start=1):
            if self.stop.is_set():
                return
            try:
                bars = self.market.get_daily_bars(symbol, exchange="HOSE", force=True)
                by_session = {bar_session(bar): bar for bar in bars if bar.get("closed")}
                if not all(day in by_session for day in dates):
                    continue
                row, reason = evaluate_volume_change(symbol, [by_session[day] for day in dates], len(dates) // 2)
            except (KeyError, OSError, RuntimeError, ValueError, TypeError):
                continue
            finally:
                self.scanned = index
            if row:
                checked[symbol] = row.change_pct
                details[symbol] = {"previous_average": row.previous_average, "recent_average": row.recent_average}
                if abs(row.change_pct) >= threshold:
                    histories[symbol] = bars
            elif reason == "ZERO_BASE":
                checked[symbol] = None
                details[symbol] = {"reason": reason}
        self.results.put((key, checked, details, histories, request))
