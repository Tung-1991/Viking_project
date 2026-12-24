"""Read-only playback of the last observed state of each VN trading session."""
from datetime import date, datetime

from ..storage import AtomicJSONStore
from ..trading.market import VN_TZ, exchange_close_minute
from .signal_tracking import strategy_snapshot


def session_day(stamp):
    return datetime.fromtimestamp(stamp, VN_TZ).date().isoformat()


class SignalSessionArchive:
    def __init__(self, root):
        self.root = root / "history" / "signal_sessions"
        self._last_key = None
        self._last_at = 0

    def days(self):
        return sorted((p.stem for p in self.root.glob("????-??-??.json") if p.is_file()), reverse=True)

    def read(self, day):
        try:
            day = date.fromisoformat(day).isoformat()
        except (TypeError, ValueError):
            return {}
        snapshot = AtomicJSONStore(self.root / f"{day}.json", default={}).read()
        if (isinstance(snapshot, dict) and snapshot.get("day") == day
                and isinstance(snapshot.get("captured_at"), (int, float))
                and isinstance(snapshot.get("records"), list)
                and all(isinstance(snapshot.get(key), dict) for key in ("status", "cache", "strategy"))):
            return snapshot
        return {}

    def capture(self, status, bars, settings, store, *, now):
        local = datetime.fromtimestamp(now, VN_TZ)
        day = local.date().isoformat()
        volume = status.signal_volume
        phase = status.market_status
        if (day not in {str(value)[:10] for value in status.working_dates}
                or phase not in {"ATO", "OPEN", "ATC", "LUNCH", "CLOSED"}):
            return False
        if phase == "CLOSED" and local.hour * 60 + local.minute < exchange_close_minute("HOSE"):
            return False
        # A scan including today's completed candle is for the next session;
        # don't replace the volume universe used during today's trading.
        if volume.get("session", "") >= day:
            return False
        key = (day, phase, volume.get("session"), volume.get("completed_at"), volume.get("threshold_pct"))
        if key == self._last_key and (phase == "CLOSED" or now - self._last_at < 60):
            return False
        snapshot = store.read()
        records = [row for row in store.records(snapshot) if row["status"] != "CLOSED"
                   or session_day(row.get("closed_at", row["entry_at"])) == day]
        symbols = set(status.active_symbols) | {row["symbol"] for row in records}
        if not (volume.get("checked") or status.ticks or status.last_valid_ticks or status.decisions
                or symbols.intersection(bars)):
            return False
        view = {name: getattr(status, name) for name in ("heartbeat_at", "daemon_status", "market_status",
                "bot_enabled", "ticks", "last_valid_ticks", "decisions", "signal_volume", "symbol_phases")}
        if not volume.get("checked"):
            saved_volume = (self.read(day).get("status") or {}).get("signal_volume")
            if saved_volume and saved_volume.get("checked"):
                view["signal_volume"] = saved_volume
                symbols.update(saved_volume.get("candidates") or {})
        AtomicJSONStore(self.root / f"{day}.json").write({"day": day, "captured_at": now,
            "status": view, "records": records, "strategy": strategy_snapshot(settings),
            "cache": {"symbols": {symbol: bars[symbol] for symbol in sorted(symbols) if symbol in bars}}})
        self._last_key, self._last_at = key, now
        return True
