"""Background screening on completed HOSE sessions for the signal desk."""
from datetime import datetime
from queue import Empty, SimpleQueue
from threading import Event, Thread

from ..storage import AtomicJSONStore
from ..trading.market import VN_TZ, exchange_close_minute
from .volume_scanner import VN100_AS_OF, VN100_SYMBOLS_BY_MARKET_CAP, evaluate_volume_change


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
        self.retry_at = 0.0
        self.requested_key = None

    def poll(self, dates, threshold, now):
        key = [VN100_AS_OF, *dates]
        if key != self.requested_key:
            self.requested_key = key
            self.retry_at = 0.0
        histories = {}
        try:
            finished, checked, loaded = self.results.get_nowait()
        except Empty:
            pass
        else:
            self.thread = None
            if finished == key and dates:
                prior = self.snapshot.get("checked", {}) if self.snapshot.get("key") == key else {}
                self.snapshot = {"key": key, "checked": {**prior, **checked}}
                self.store.write(self.snapshot)
                histories = loaded
                self.retry_at = now + 300

        checked = self.snapshot.get("checked", {}) if dates and self.snapshot.get("key") == key else {}
        candidates = {symbol: pct for symbol, pct in checked.items()
                      if pct is not None and abs(pct) >= threshold}
        pending = [symbol for symbol in self.symbols if symbol not in checked]
        if dates and pending and self.thread is None and now >= self.retry_at:
            self.thread = Thread(target=self._scan, args=(key, dates, pending, threshold),
                                 name="viking-vn100-volume", daemon=True)
            self.thread.start()
        status = {"session": dates[-1] if dates else "", "checking": bool(self.thread),
                  "checked": len(checked), "total": len(self.symbols), "candidates": candidates}
        return status, {symbol: bars for symbol, bars in histories.items() if symbol in candidates}

    def _scan(self, key, dates, pending, threshold):
        checked, histories = {}, {}
        for symbol in pending:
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
            if row:
                checked[symbol] = row.change_pct
                if abs(row.change_pct) >= threshold:
                    histories[symbol] = bars
            elif reason == "ZERO_BASE":
                checked[symbol] = None
        self.results.put((key, checked, histories))
