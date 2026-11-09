from __future__ import annotations

from pathlib import Path
from datetime import datetime
import hashlib
import math
import threading
import time
import uuid
from typing import Any, Callable

from ..trading.durable import DurableJSONStore
from ..trading.market import VN_TZ, exchange_close_minute, normalize_exchange
from ..trading.validation import MAX_DECISION_AGE


_LEGACY_SIGNAL_NAMES = {"M": "BUY", "B": "SELL"}
ORDER_PROGRESS_KINDS = {"BUY_PROGRESS", "SELL_PROGRESS"}
ORDER_PROGRESS_FINAL = {"FILLED", "CANCELLED", "REJECTED", "EXPIRED", "FAILED"}
ORDER_PROGRESS_URGENT = ORDER_PROGRESS_FINAL | {"UNKNOWN", "WAITING_TOKEN", "PAUSED"}
ORDER_PROGRESS_DELAY = 10.0
_ORDER_PROGRESS_FORWARD = {"PENDING": 0, "SENDING": 1, "WORKING": 2, "PARTIAL": 3}


def _renamed_signal_keys(raw: Any) -> dict[str, Any]:
    """Read `SYMBOL|M` / `SYMBOL|B` state written before the BUY/SELL rename.

    Without this, an upgraded runtime would treat every already-processed
    signal as new and could re-enter a symbol on the same candle.
    """
    if not isinstance(raw, dict):
        return {}
    renamed: dict[str, Any] = {}
    for key, value in raw.items():
        symbol, _, signal = str(key).rpartition("|")
        renamed[f"{symbol}|{_LEGACY_SIGNAL_NAMES[signal]}" if symbol and signal in _LEGACY_SIGNAL_NAMES else key] = value
    return renamed


class RuleStateStore:
    def __init__(self, path: str | Path):
        self.store = DurableJSONStore(
            path,
            default={
                "market": {},
                "symbols": {},
                "processed_signals": {},
                "processed_alerts": {},
                "telegram_signals": {},
                "telegram_buy_watches": {},
                "telegram_notices": {},
                "telegram_protect_episodes": {},
                "telegram_protect_steps": {},
                "indicator_streams": {},
                "buy_confirmations": {},
                "signal_observations": {},
                "entry_pauses": {},
                "session_crosses": {},
                "session_cross_used": {},
                "session_buy_attempts": {},
                "whipsaw_resets": {},
            },
        )
        self._lock = self.store.transaction
        self._indicator_streams_seen: set[str] = set()

    @staticmethod
    def _position_key(symbol: str, trade_id: str) -> str:
        return f"{str(symbol or '').upper()}|{str(trade_id or '')}"

    def configure_telegram_delivery(self, enabled: bool, destination: str, *, replay_missed: bool = False) -> str:
        """Apply replay preference at durable delivery boundaries."""
        with self._lock:
            raw = self._read()
            previous = raw.get("telegram_delivery") or {}
            connection = (bool(enabled), str(destination or "").strip(), bool(replay_missed))
            if (previous.get("enabled"), previous.get("destination"), previous.get("replay_missed", False)) != connection:
                raw["telegram_delivery"] = {
                    "enabled": connection[0], "destination": connection[1],
                    "epoch": uuid.uuid4().hex, "since": time.time(),
                    "replay_missed": connection[2],
                }
                retained = {}
                if replay_missed:
                    for identity, notice in raw["telegram_notices"].items():
                        if notice.get("destination") == connection[1]:
                            notice["delivery_epoch"] = raw["telegram_delivery"]["epoch"]
                            # A transport already in flight may still acknowledge
                            # success. Preserve its lease so that ack consumes the
                            # retained copy instead of announcing it a second time.
                            if not notice.get("attempt_id") or notice.get("retry_at", 0) <= time.time():
                                notice["retry_at"] = 0.0
                                notice.pop("attempt_id", None)
                            retained[identity] = notice
                    for receipt in raw["telegram_order_messages"].values():
                        if receipt.get("destination") == connection[1]:
                            receipt["delivery_epoch"] = raw["telegram_delivery"]["epoch"]
                raw["telegram_notices"] = retained
                for row in raw["symbols"].values():
                    if isinstance(row, dict) and (row.get("indicator_exit_state") or {}).get("active"):
                        row.setdefault("indicator_exit_observed_at", 0.0)
                for watch in raw["telegram_buy_watches"].values():
                    watch.setdefault("observed_at", 0.0)
                self.store.write(raw)
            return raw["telegram_delivery"]["epoch"]

    def telegram_delivery_current(self, epoch: str = "") -> bool:
        with self._lock:
            state = self._read().get("telegram_delivery") or {}
            return not state or bool(state.get("enabled") and (not epoch or state.get("epoch") == epoch))

    @staticmethod
    def _telegram_event_time(value: Any) -> float:
        try:
            result = float(value)
        except (TypeError, ValueError):
            try:
                result = datetime.fromisoformat(str(value)).timestamp()
            except (TypeError, ValueError, OverflowError, OSError):
                return 0.0
        return result if math.isfinite(result) else 0.0

    @classmethod
    def _telegram_notice_allowed(cls, raw: dict, notice: dict) -> bool:
        state = raw.get("telegram_delivery") or {}
        if not state:  # Stores used without a configured delivery service.
            return True
        if not state.get("enabled") or notice.get("destination") != state.get("destination"):
            return False
        if notice.get("delivery_epoch") and notice["delivery_epoch"] != state.get("epoch"):
            return False
        if state.get("replay_missed"):
            return True
        payload = notice.get("payload") or {}
        event_time = next((payload[key] for key in ("event_at", "started_at", "armed_at", "observed_at")
                           if payload.get(key) is not None), notice.get("created_at", 0))
        if notice.get("category") == "closed":
            event_time = (payload.get("cycle") or {}).get("closed_at", 0)
        return cls._telegram_event_time(event_time) >= state.get("since", 0)

    def observe_telegram_event(self, key: str, occurrence: str) -> bool:
        """Remember suppressed direct events separately from successful delivery."""
        with self._lock:
            raw = self._read()
            seen = raw.setdefault("telegram_events", {})
            previous = seen.get(key) or {}
            if previous.get("occurrence") != occurrence:
                previous = {"occurrence": occurrence, "observed_at": time.time()}
                seen[key] = previous
                self.store.write(raw)
            state = raw.get("telegram_delivery") or {}
            return not state or bool(state.get("enabled") and (
                state.get("replay_missed") or previous["observed_at"] >= state["since"]))

    def _read(self) -> dict[str, Any]:
        raw = self.store.read()
        raw = raw if isinstance(raw, dict) else {}
        raw["market"] = raw.get("market") if isinstance(raw.get("market"), dict) else {}
        raw["symbols"] = raw.get("symbols") if isinstance(raw.get("symbols"), dict) else {}
        raw["processed_signals"] = _renamed_signal_keys(raw.get("processed_signals"))
        raw["processed_alerts"] = raw.get("processed_alerts") if isinstance(raw.get("processed_alerts"), dict) else {}
        raw["telegram_signals"] = raw.get("telegram_signals") if isinstance(raw.get("telegram_signals"), dict) else {}
        raw["telegram_buy_watches"] = raw.get("telegram_buy_watches") if isinstance(raw.get("telegram_buy_watches"), dict) else {}
        raw["telegram_notices"] = raw.get("telegram_notices") if isinstance(raw.get("telegram_notices"), dict) else {}
        raw["telegram_order_messages"] = raw.get("telegram_order_messages") if isinstance(raw.get("telegram_order_messages"), dict) else {}
        raw["telegram_protect_episodes"] = raw.get("telegram_protect_episodes") if isinstance(raw.get("telegram_protect_episodes"), dict) else {}
        raw["telegram_wait_receipts"] = raw.get("telegram_wait_receipts") if isinstance(raw.get("telegram_wait_receipts"), dict) else {}
        raw["telegram_protect_steps"] = raw.get("telegram_protect_steps") if isinstance(raw.get("telegram_protect_steps"), dict) else {}
        raw["indicator_streams"] = raw.get("indicator_streams") if isinstance(raw.get("indicator_streams"), dict) else {}
        raw["buy_confirmations"] = raw.get("buy_confirmations") if isinstance(raw.get("buy_confirmations"), dict) else {}
        raw["signal_observations"] = raw.get("signal_observations") if isinstance(raw.get("signal_observations"), dict) else {}
        raw["entry_pauses"] = raw.get("entry_pauses") if isinstance(raw.get("entry_pauses"), dict) else {}
        for name in ("session_crosses", "session_cross_used", "session_buy_attempts", "whipsaw_resets"):
            raw[name] = raw.get(name) if isinstance(raw.get(name), dict) else {}
        return raw

    def whipsaw_reset(self, symbol: str, mode: str) -> dict:
        with self._lock:
            return dict(self._read()["whipsaw_resets"].get(f"{mode.upper()}|{symbol.upper()}") or {})

    def unlock_whipsaw(self, symbol: str, mode: str, rows: list[dict], *, fast: int, slow: int,
                       window: int, limit: int, expected_reset_id: str, now: datetime) -> bool:
        """Acknowledge daily crossings through this session, without touching EMA/loss state."""
        from .business import closes, whipsaw_snapshot

        symbol, mode = symbol.strip().upper(), mode.upper()
        if not symbol or mode not in {"REAL", "PAPER"} or now.tzinfo is None:
            return False
        today = now.astimezone(VN_TZ).date()
        values = closes(rows)
        if min(fast, slow, window, limit) <= 0 or len(values) < window + max(fast, slow):
            return False
        if len(values) != len(rows) or not all(math.isfinite(value) for value in values):
            return False
        try:
            days = [datetime.fromtimestamp(float(row["time"]), VN_TZ).date() for row in rows]
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            return False
        if days != sorted(set(days)) or days[-1] > today:
            return False
        key = f"{mode}|{symbol}"
        with self._lock:
            raw = self._read()
            previous = raw["whipsaw_resets"].get(key) or {}
            if previous.get("id", "") != expected_reset_id:
                return False  # A concurrent/stale click must not start another reset epoch.
            evidence = whipsaw_snapshot(rows, fast, slow, window, reset=previous)
            if evidence["whipsaw_crossovers"] < limit:
                return False
            raw["whipsaw_resets"][key] = {
                "id": uuid.uuid4().hex, "pair": f"{fast}/{slow}",
                "after_session": today.isoformat(), "reset_at": now.isoformat(),
                "previous_count": evidence["whipsaw_crossovers"],
                "raw_count": evidence["whipsaw_raw_crossovers"], "window": window, "limit": limit,
            }
            self.store.write(raw)
            return True

    def session_cross(self, symbol: str, stream: str) -> dict:
        with self._lock:
            raw = self._read()
            key = f"{stream.upper()}|{symbol.upper()}"
            row = dict(raw["session_crosses"].get(key) or {})
            used = raw["session_cross_used"].get(key) or {}
            claim = used.get("last_claim") or {}
            if claim.get("used_phase") == "FILLED" and claim.get("used_at"):
                row["last_fill"] = {"at": claim["used_at"], "order_id": claim.get("used_order_id", ""),
                                    "side": claim.get("used_side", "BUY")}
                # Older profile changes discarded admission. A confirmed fill
                # from the prior watch is a durable lower bound we can recover;
                # do not guess an earlier admission from a chart's cross count.
                if (row.get("tracking_version") == 2 and used.get("watch_id") != row.get("watch_id")
                        and row.get("profile_reset_reason") != "OBSERVATION_MODE"
                        and claim["used_at"] < str(row.get("started_at", ""))):
                    row.update(started_at=claim["used_at"],
                               started_at_epoch=datetime.fromisoformat(claim["used_at"]).timestamp(),
                               profile_rebuild_pending=True, profile_rebuild_from=claim["used_at"],
                               recovered_anchor="CONFIRMED_FILL")
            return row

    def sync_ema_watchlist(self, symbols, stream, *, now):
        """Admission/removal is durable; re-adding starts a new observation epoch."""
        wanted = {str(symbol).upper() for symbol in symbols}
        prefix = stream.upper() + "|"
        with self._lock:
            raw = self._read()
            changed = False
            for key, row in raw["session_crosses"].items():
                if key.startswith(prefix) and key[len(prefix):] not in wanted and row.get("watch_active", True):
                    row["watch_active"] = False
                    row["valid"] = False
                    changed = True
            for symbol in wanted:
                key = prefix + symbol
                row = raw["session_crosses"].get(key) or {}
                if row.get("tracking_version") != 2 or not row.get("watch_active", True):
                    raw["session_crosses"][key] = {
                        "tracking_version": 2, "watch_active": True, "watch_id": uuid.uuid4().hex,
                        "started_at": now.isoformat(), "started_at_epoch": now.timestamp(),
                        "initialized": False, "up_count": 0, "down_count": 0,
                    }
                    raw["session_cross_used"].pop(key, None)
                    changed = True
            if changed:
                self.store.write(raw)

    def save_session_cross(self, symbol: str, stream: str, evidence: dict) -> dict:
        key = f"{stream.upper()}|{symbol.upper()}"
        with self._lock:
            raw = self._read()
            row = dict(evidence)
            used = raw["session_cross_used"].get(key) or {}
            stored = raw["session_crosses"].get(key) or {}
            fill = used.get("last_claim") or {}
            if (row.get("profile_rebuilt_at") and fill.get("used_phase") == "FILLED"
                    and str(fill.get("used_at", "")) > str((row.get("last_fill") or {}).get("at", ""))):
                row.update(last_fill={"at": fill["used_at"], "order_id": fill.get("used_order_id", ""),
                                      "side": fill.get("used_side", "BUY")},
                           profile_rebuild_pending=True, profile_rebuild_from=max(row["started_at"], fill["used_at"]),
                           ready=False, valid=False, state="UNKNOWN")
            if (stored.get("watch_id") == row.get("watch_id") and stored.get("profile") == row.get("profile")
                    and not row.get("profile_rebuilt_at") and stored.get("va_count_reset")):
                # A sample built before the fill must not erase the committed reset.
                row["va_count_reset"] = stored["va_count_reset"]
            if (row.get("va_count_reset") or {}).get("cross_id") in used.get("released_ids", []):
                row.pop("va_count_reset", None)
                row["counts_unknown"] = stored.get("counts_unknown", bool(used.get("ids")))
            if row.get("cross_id") in used.get("released_ids", []) and row.get("cross_id") not in used.get("ids", []):
                for name in ("used_at", "used_order_id", "used_phase", "used_side", "va_count_reset"):
                    row.pop(name, None)
                row["used"] = False
                if row.get("valid"):
                    row["state"] = "SESSION_ACTIVE"
            if row.get("cross_id") in used.get("ids", []):
                if row.get("valid"):
                    row["state"] = "SESSION_USED"
                row["used"] = True
                claim = used.get("last_claim") or {}
                if claim.get("cross_id") == row.get("cross_id") or claim.get("used_phase") == "FILLED":
                    row.update({name: claim[name] for name in ("used_at", "used_order_id", "used_phase", "used_side", "va_count_reset") if name in claim})
            raw["session_crosses"][key] = row
            self.store.write(raw)
            return dict(row)

    def session_cross_available(self, symbol: str, stream: str, cross_id: str, *,
                                now: float | None = None, allow_used: bool = False) -> bool:
        checked = time.time() if now is None else float(now)
        with self._lock:
            raw = self._read()
            key = f"{stream.upper()}|{symbol.upper()}"
            row = raw["session_crosses"].get(key) or {}
            used = raw["session_cross_used"].get(key) or {}
            return bool(cross_id and row.get("cross_id") == cross_id and row.get("valid")
                         and row.get("ready") and row.get("watch_active", True)
                         and (not row.get("expires_at") or checked < float(row["expires_at"]))
                         and (row.get("tracking_version") == 2 or row.get("day") == datetime.fromtimestamp(checked, VN_TZ).date().isoformat())
                        and (allow_used or cross_id not in used.get("ids", [])))

    def claim_session_cross(self, symbol: str, stream: str, cross_id: str, *, now: float | None = None,
                            order_id: str = "") -> bool:
        """Consume verified fill evidence; planning uses the pending queue instead."""
        with self._lock:
            if not self.session_cross_available(symbol, stream, cross_id, now=now):
                return False
            return self.record_session_cross_fill(symbol, stream, order_id=order_id, now=now)

    def remember_session_buy_attempts(self, orders) -> None:
        """Recover attempts from old queues without marking an unfilled EMA as used."""
        with self._lock:
            raw, changed = self._read(), False
            for order in orders:
                cross = order.details.get("session_ema_cross") or {}
                if order.side != "BUY" or order.source != "BOT" or not cross.get("cross_id"):
                    continue
                key = f"{order.execution_mode.upper()}|{order.symbol.upper()}"
                attempts = raw["session_buy_attempts"].setdefault(key, {})
                if cross["cross_id"] not in attempts:
                    attempts[cross["cross_id"]] = order.id
                    changed = True
                if cross.get("profile") and cross.get("cross_timestamp"):
                    event = f"EVENT:{cross['profile']}:{float(cross['cross_timestamp'])}"
                    if event not in attempts:
                        attempts[event] = order.id
                        changed = True
            if changed:
                self.store.write(raw)

    def claim_session_buy_attempt(self, symbol: str, stream: str, cross_id: str, order_id: str) -> bool:
        """One automatic request per cross, independently of actual fill consumption."""
        with self._lock:
            if not self.session_cross_available(symbol, stream, cross_id):
                return False
            raw = self._read()
            key = f"{stream.upper()}|{symbol.upper()}"
            attempts = raw["session_buy_attempts"].setdefault(key, {})
            row = raw["session_crosses"].get(key) or {}
            if cross_id in attempts:
                return False
            if row.get("cross_replayed") and row.get("cross_timestamp"):
                stamp = float(row["cross_timestamp"])
                indexed = {value for name, value in attempts.items() if name.startswith("EVENT:")}
                for name, attempted_id in attempts.items():
                    try:
                        if name.startswith("EVENT:"):
                            _, pair, at = name.split(":", 2)
                            if pair != row.get("profile"):
                                continue
                        elif attempted_id not in indexed and row.get("watch_id") in name:
                            at = name.rsplit(":", 1)[-1]  # Legacy marker after its queue row was pruned.
                        else:
                            continue
                        if stamp - 60 <= float(at) <= stamp:
                            return False  # Minute reconstruction cannot create another attempt for a tick event.
                    except (ValueError, TypeError):
                        continue
            attempts[cross_id] = order_id
            if row.get("profile") and row.get("cross_timestamp"):
                attempts[f"EVENT:{row['profile']}:{float(row['cross_timestamp'])}"] = order_id
            self.store.write(raw)
            return True

    def record_session_cross_fill(self, symbol: str, stream: str, *, order_id: str,
                                  side: str = "BUY", now: float | None = None,
                                  evidence: dict | None = None) -> bool:
        """Account BUY's first fill or SELL's last shares in the fill transaction."""
        with self._lock:
            key = f"{stream.upper()}|{symbol.upper()}"
            raw = self._read()
            row = raw["session_crosses"].get(key) or {}
            if not row.get("initialized") or row.get("watch_active") is False:
                return False
            if evidence and evidence.get("watch_id") != row.get("watch_id"):
                return False
            used = raw["session_cross_used"].get(key) or {}
            fills = list(used.get("filled_order_ids", [])) if used.get("watch_id") == row.get("watch_id") else []
            if order_id and order_id in fills:
                return False
            ids = list(used.get("ids", [])) if used.get("watch_id") == row.get("watch_id") else []
            from .ema_memory import consume_cross
            row = consume_cross(row, now=datetime.fromtimestamp(time.time() if now is None else now, VN_TZ),
                                order_id=order_id, side=side)
            raw["session_crosses"][key] = row
            claim = {"cross_id": row.get("cross_id", ""), **{name: row[name] for name in
                     ("used_at", "used_order_id", "used_phase", "used_side", "va_count_reset") if name in row}}
            ids.extend(value for value in (row.get("cross_id"), (evidence or {}).get("cross_id")) if value)
            raw["session_cross_used"][key] = {"day": row["day"], "watch_id": row.get("watch_id"),
                "ids": list(dict.fromkeys(ids)), "last_claim": claim,
                "filled_order_ids": [*fills, order_id] if order_id else fills}
            self.store.write(raw)
            return True

    def release_unfilled_session_claims(self, orders) -> None:
        """Repair old queue-time claims only with the exact durable zero-fill order."""
        orders = {item.id: item for item in orders}
        with self._lock:
            raw, changed = self._read(), False
            for key, used in raw["session_cross_used"].items():
                claim = used.get("last_claim") or {}
                if claim.get("used_phase") == "FILLED":
                    continue
                row = raw["session_crosses"].get(key) or {}
                cross_id = claim.get("cross_id") or row.get("cross_id")
                if cross_id not in used.get("ids", []):
                    continue
                order = orders.get(claim.get("used_order_id"))
                if not claim.get("used_order_id"):
                    # Pre-ID versions still stored the exact cross in the intent.
                    matches = [item for item in orders.values() if key == f"{item.execution_mode}|{item.symbol}"
                               and item.side == "BUY"
                               and (item.details.get("session_ema_cross") or {}).get("cross_id") == cross_id]
                    order = matches[0] if len(matches) == 1 else None
                if (not order or order.side != "BUY" or order.filled_quantity != 0
                        or key != f"{order.execution_mode}|{order.symbol}"
                        or order.details.get("fill_accounting_reconcile_required")):
                    continue
                evidence = order.details.get("session_ema_cross") or {}
                if not evidence.get("cross_id") or evidence.get("cross_id") != cross_id:
                    continue
                if used.get("watch_id") != row.get("watch_id") or evidence.get("watch_id") != row.get("watch_id"):
                    continue
                if any(item.filled_quantity > 0 for item in orders.values()
                       if key == f"{item.execution_mode}|{item.symbol}" and item.side == "BUY"
                       and (item.details.get("session_ema_cross") or {}).get("cross_id") == cross_id):
                    continue
                used["ids"] = [value for value in used.get("ids", []) if value != cross_id]
                used["released_ids"] = list(dict.fromkeys([*used.get("released_ids", []), cross_id]))
                used.pop("last_claim", None)
                if (row.get("va_count_reset") or {}).get("cross_id") == cross_id:
                    row.pop("va_count_reset", None)
                    row["counts_unknown"] = bool(used["ids"])
                if row.get("cross_id") == cross_id:
                    for name in ("used_at", "used_order_id", "used_phase", "used_side", "va_count_reset"):
                        row.pop(name, None)
                    row["used"] = False
                    # Older resets lack a before-snapshot. Do not invent that count.
                    row["counts_unknown"] = bool(used["ids"])
                    row["state"] = "SESSION_ACTIVE" if row.get("valid") else row.get("state", "UNKNOWN")
                changed = True
            if changed:
                self.store.write(raw)

    def start_entry_pause(
        self,
        execution_mode: str,
        seconds: float,
        *,
        reason: str = "MANUAL_SELL",
        symbol: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        """Persist a mode-specific BUY pause across UI/daemon restarts."""
        mode = "REAL" if str(execution_mode or "").upper() == "REAL" else "PAPER"
        started_at = time.time() if now is None else float(now)
        duration = max(0.0, float(seconds or 0.0))
        if duration <= 0:
            return self.entry_pause(mode, now=started_at)
        with self._lock:
            raw = self._read()
            current = raw["entry_pauses"].get(mode)
            current_until = (
                float(current.get("until", 0.0) or 0.0)
                if isinstance(current, dict) else 0.0
            )
            pause = {
                "active": True,
                "started_at": started_at,
                "until": max(current_until, started_at + duration),
                "reason": str(reason or "MANUAL_SELL").upper(),
                "symbol": str(symbol or "").upper(),
            }
            raw["entry_pauses"][mode] = pause
            self.store.write(raw)
            return dict(pause)

    def entry_pause(
        self,
        execution_mode: str,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Return the active BUY pause, removing it once its deadline passes."""
        mode = "REAL" if str(execution_mode or "").upper() == "REAL" else "PAPER"
        checked_at = time.time() if now is None else float(now)
        with self._lock:
            raw = self._read()
            current = raw["entry_pauses"].get(mode)
            if not isinstance(current, dict):
                return {"active": False, "until": 0.0, "remaining_seconds": 0.0}
            until = float(current.get("until", 0.0) or 0.0)
            if until <= checked_at:
                raw["entry_pauses"].pop(mode, None)
                self.store.write(raw)
                return {"active": False, "until": 0.0, "remaining_seconds": 0.0}
            return {
                **current,
                "active": True,
                "until": until,
                "remaining_seconds": max(0.0, until - checked_at),
            }

    def clear_operating_cooldowns(self, execution_mode: str) -> bool:
        """Clear mode-scoped rule pauses without touching signal/trade history."""
        mode = "REAL" if str(execution_mode or "").upper() == "REAL" else "PAPER"
        with self._lock:
            raw = self._read()
            removed = raw["entry_pauses"].pop(mode, None) is not None
            if removed:
                self.store.write(raw)
            return removed

    @staticmethod
    def _buy_confirmation_key(symbol: str, stream: str) -> str:
        return f"{str(stream or '').strip().upper()}|{str(symbol or '').strip().upper()}"

    def buy_confirmation(self, symbol: str, stream: str) -> dict[str, Any]:
        key = self._buy_confirmation_key(symbol, stream)
        with self._lock:
            value = self._read()["buy_confirmations"].get(key)
            return dict(value) if isinstance(value, dict) else {}

    def discard_buy_candidates(self, *, recheck_current_conditions: bool = False) -> None:
        """Restart drops action candidates, not cooldowns or indicator history."""
        with self._lock:
            raw = self._read()
            for key, observation in list(raw["signal_observations"].items()):
                if observation.get("signal") == "BUY" and observation.get("first_seen"):
                    stream, _, symbol = key.partition("|")
                    raw["processed_signals"][f"{stream}|{symbol}|BUY"] = f"{observation['candle_key']}|{observation['first_seen']}"
                    if recheck_current_conditions:
                        # Drop the old observation, not its consumed ID. A
                        # fresh valid level creates a new observation after
                        # startup; old queued requests are never resurrected.
                        raw["signal_observations"].pop(key, None)
            raw["buy_confirmations"] = {}
            self.store.write(raw)

    def save_buy_confirmation(self, symbol: str, stream: str, value: dict[str, Any]) -> None:
        key = self._buy_confirmation_key(symbol, stream)
        with self._lock:
            raw = self._read()
            if raw["buy_confirmations"].get(key, {}) == (value or {}):
                return
            if value:
                raw["buy_confirmations"][key] = dict(value)
            else:
                raw["buy_confirmations"].pop(key, None)
            self.store.write(raw)

    def observe_signal_time(
        self,
        symbol: str,
        stream: str,
        signal: str,
        candle_key: str,
        observed_at: str,
    ) -> str:
        """Persist the first BUY observation even when entry filters are off."""
        key = self._buy_confirmation_key(symbol, stream)
        signal = str(signal or "").strip().upper()
        candle_key = str(candle_key or "").strip()
        observed_at = str(observed_at or "").strip()
        with self._lock:
            raw = self._read()
            current = raw["signal_observations"].get(key)
            if signal != "BUY" or not candle_key or not observed_at:
                if key in raw["signal_observations"]:
                    raw["signal_observations"].pop(key, None)
                    self.store.write(raw)
                return ""
            if (
                isinstance(current, dict)
                and current.get("signal") == signal
                and current.get("candle_key") == candle_key
            ):
                return str(current.get("first_seen", "") or "")
            raw["signal_observations"][key] = {
                "signal": signal,
                "candle_key": candle_key,
                "first_seen": observed_at,
            }
            self.store.write(raw)
            return observed_at

    def observe_indicators(
        self,
        symbol: str,
        stream: str,
        session_key: str,
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """Persist consecutive live EMA observations and return the prior one.

        REAL and PAPER are separate streams.  Persisting this small snapshot
        also prevents a daemon restart during the session from silently falling
        back to comparing the live candle with yesterday again.
        """
        symbol = str(symbol or "").strip().upper()
        stream = str(stream or "").strip().upper()
        session_key = str(session_key or "").strip()
        snapshot = dict(snapshot or {})
        if not symbol or not stream or not snapshot:
            return {}
        key = f"{stream}|{symbol}"
        with self._lock:
            raw = self._read()
            existing = raw["indicator_streams"].get(key)
            previous = (
                dict(existing.get("snapshot") or {})
                if isinstance(existing, dict)
                and str(existing.get("interval", "TICK") or "TICK").upper() == "TICK"
                else {}
            )
            periods = (
                "buy_ema_fast_period", "buy_ema_slow_period",
                "sell_ema_fast_period", "sell_ema_slow_period", "rsi_period",
            )
            if previous and any(previous.get(name) != snapshot.get(name) for name in periods):
                previous = {}
            raw["indicator_streams"][key] = {
                "session": session_key,
                "interval": "TICK",
                "snapshot": snapshot,
                "previous_snapshot": previous,
                "updated_at": time.time(),
            }
            self.store.write(raw)
            return previous

    def reset_indicator_bucket(self, symbol: str, stream: str) -> None:
        """A rejected quote invalidates a minute close, including within a bucket."""
        key = self._buy_confirmation_key(symbol, stream)
        with self._lock:
            raw = self._read()
            existing = raw["indicator_streams"].get(key) or {}
            if existing.get("interval") in {"1M", "2M", "5M"}:
                # Reject the unfinished minute, but retain the last valid E
                # observation to detect a down-cross when fresh quotes return.
                existing["invalidated"] = True
                raw["indicator_streams"][key] = existing
                self.store.write(raw)

    def observe_indicator_bucket(
        self,
        symbol: str,
        stream: str,
        session_key: str,
        interval: str,
        bucket_key: int,
        close_price: float,
        baseline_snapshot: dict[str, Any],
        build_snapshot: Callable[[float], dict[str, Any]],
    ) -> dict[str, Any]:
        """Accept one indicator snapshot per completed minute bucket.

        The current bucket only accumulates its latest price.  When the next
        bucket starts, that saved close becomes the provisional close of the
        unfinished 1D candle.  All state needed to resume after a daemon restart
        is persisted here.
        """
        symbol = str(symbol or "").strip().upper()
        stream = str(stream or "").strip().upper()
        session_key = str(session_key or "").strip()
        interval = str(interval or "").strip().upper()
        bucket_key = int(bucket_key or 0)
        close_price = float(close_price or 0.0)
        baseline = dict(baseline_snapshot or {})
        baseline.update(signal_ready=False, indicator_observed_at="", indicator_price=None)
        if not symbol or not stream or interval not in {"1M", "2M", "5M"}:
            return {"current": baseline, "previous": baseline, "advanced": False, "bucket": 0}
        key = f"{stream}|{symbol}"
        periods = (
            "buy_ema_fast_period", "buy_ema_slow_period",
            "sell_ema_fast_period", "sell_ema_slow_period", "rsi_period",
        )
        with self._lock:
            now = time.time()
            raw = self._read()
            existing = raw["indicator_streams"].get(key)
            resumed = key not in self._indicator_streams_seen

            def recover_exit():
                if not isinstance(existing, dict) or str(existing.get("interval", "")).upper() != interval:
                    return {}
                old_exit = existing.get("exit_observation") or {}
                previous_exit = dict(old_exit.get("current") or existing.get("snapshot") or {})
                if previous_exit.get("signal_ready") is not True or any(
                    previous_exit.get(name) != baseline.get(name) for name in periods
                ):
                    return {}
                fresh = dict(build_snapshot(close_price) or {}) if math.isfinite(close_price) and close_price > 0 else {}
                if fresh:
                    fresh.update(signal_ready=True, indicator_price=close_price,
                                 indicator_observed_at=datetime.fromtimestamp(now, VN_TZ).isoformat())
                return {"current": fresh, "previous": previous_exit, "recovered": True}

            compatible = (
                isinstance(existing, dict)
                and str(existing.get("session", "")) == session_key
                and str(existing.get("interval", "")).upper() == interval
                and "signal_ready" in (existing.get("snapshot") or {})
                and not existing.get("invalidated")
            )
            if compatible:
                pending_bucket = int(existing.get("pending_bucket", 0) or 0)
                elapsed = now - float(existing.get("updated_at", 0) or 0)
                if bucket_key >= pending_bucket and (
                        bucket_key > pending_bucket + 1 or not 0 <= elapsed <= MAX_DECISION_AGE):
                    compatible = False
            accepted = dict(existing.get("snapshot") or {}) if compatible else baseline
            if accepted and baseline and any(
                accepted.get(name) != baseline.get(name) for name in periods
            ):
                compatible = False
                accepted = baseline
            if not compatible:
                exit_observation = recover_exit()
                raw["indicator_streams"][key] = {
                    "session": session_key,
                    "interval": interval,
                    "snapshot": accepted,
                    "previous_snapshot": accepted,
                    "pending_bucket": bucket_key,
                    "pending_close": close_price,
                    "accepted_bucket": 0,
                    "exit_observation": exit_observation,
                    "updated_at": now,
                }
                self.store.write(raw)
                self._indicator_streams_seen.add(key)
                return {
                    "current": accepted, "previous": accepted,
                    "advanced": False, "bucket": 0,
                    "exit_observation": exit_observation,
                }

            pending_bucket = int(existing.get("pending_bucket", 0) or 0)
            resumed_exit = recover_exit() if resumed and bucket_key >= pending_bucket else {}
            if bucket_key <= pending_bucket:
                # Out-of-order ticks must not roll the close backwards. The
                # latest observation in the active bucket wins.
                if bucket_key == pending_bucket and math.isfinite(close_price) and close_price > 0:
                    existing["pending_close"] = close_price
                    exit_observation = resumed_exit or existing.get("exit_observation") or {}
                    if exit_observation.get("recovered"):
                        if not resumed_exit:
                            fresh = dict(build_snapshot(close_price) or {})
                            if fresh:
                                fresh.update(signal_ready=True, indicator_price=close_price,
                                             indicator_observed_at=datetime.fromtimestamp(now, VN_TZ).isoformat())
                            exit_observation["current"] = fresh
                        existing["exit_observation"] = exit_observation
                    existing["updated_at"] = now
                    raw["indicator_streams"][key] = existing
                    self.store.write(raw)
                    self._indicator_streams_seen.add(key)
                return {
                    "current": accepted,
                    "previous": dict(existing.get("previous_snapshot") or accepted),
                    "advanced": False,
                    "bucket": int(existing.get("accepted_bucket", 0) or 0),
                    "exit_observation": dict(existing.get("exit_observation") or {}),
                }

            completed_close = float(existing.get("pending_close", 0.0) or 0.0)
            previous = accepted
            current = (dict(build_snapshot(completed_close) or {})
                       if math.isfinite(completed_close) and completed_close > 0 else {})
            if not current:
                current = dict(baseline)
            else:
                minutes = {"1M": 1, "2M": 2, "5M": 5}[interval]
                current.update(
                    signal_ready=True, indicator_price=completed_close,
                    indicator_observed_at=datetime.fromtimestamp(
                        (pending_bucket + 1) * minutes * 60, VN_TZ).isoformat(),
                )
            exit_observation = existing.get("exit_observation") or {}
            if exit_observation:
                exit_observation = {"current": current,
                                    "previous": dict(exit_observation.get("current") or {}),
                                    "recovered": False}
            if resumed_exit:
                exit_observation = resumed_exit
            existing.update(
                session=session_key,
                interval=interval,
                snapshot=current,
                previous_snapshot=previous,
                pending_bucket=bucket_key,
                pending_close=close_price,
                accepted_bucket=pending_bucket,
                exit_observation=exit_observation,
                updated_at=now,
            )
            raw["indicator_streams"][key] = existing
            self.store.write(raw)
            self._indicator_streams_seen.add(key)
            return {
                "current": current, "previous": previous,
                "advanced": True, "bucket": pending_bucket,
                "exit_observation": exit_observation,
            }

    def confirmed_market_state(self) -> str:
        return str(self._read()["market"].get("confirmed", "UNKNOWN") or "UNKNOWN").upper()

    def market_confirmation(self, required: int = 3) -> dict[str, Any]:
        """Return the Phase-1 confirmation state without hiding its candidate.

        A new runtime can legitimately have no confirmed state yet while the
        current VNINDEX classification is already known.  Consumers must show
        that candidate and its progress instead of calling the data UNKNOWN.
        """
        state = dict(self._read()["market"])
        confirmed = str(state.get("confirmed", "UNKNOWN") or "UNKNOWN").upper()
        candidate = str(state.get("candidate", "TRANSITION") or "TRANSITION").upper()
        count = max(0, int(state.get("candidate_count", 0) or 0))
        required = max(1, int(required or 3))
        return {
            "confirmed": confirmed,
            "candidate": candidate,
            "display": confirmed if confirmed != "UNKNOWN" else candidate,
            "count": required if candidate == confirmed else min(count, required),
            "required": required,
            "pending": confirmed == "UNKNOWN" or candidate != confirmed,
            "session": str(state.get("candidate_session", "") or ""),
        }

    def observe_market_candidate(self, candidate: str, session_key: str, required: int = 3) -> str:
        candidate = str(candidate or "TRANSITION").upper()
        session_key = str(session_key or "")
        required = max(1, int(required or 3))
        with self._lock:
            raw = self._read()
            state = raw["market"]
            confirmed = str(state.get("confirmed", "UNKNOWN") or "UNKNOWN").upper()
            previous_candidate = str(state.get("candidate", "") or "").upper()
            previous_session = str(state.get("candidate_session", "") or "")
            count = max(0, int(state.get("candidate_count", 0) or 0))
            if candidate == confirmed:
                state.update(candidate=candidate, candidate_count=0, candidate_session=session_key)
            elif candidate != previous_candidate:
                state.update(candidate=candidate, candidate_count=1, candidate_session=session_key)
            elif session_key and session_key != previous_session:
                count += 1
                state.update(candidate_count=count, candidate_session=session_key)
            if candidate != confirmed and int(state.get("candidate_count", 0) or 0) >= required:
                confirmed = candidate
                state.update(confirmed=confirmed, candidate_count=0)
            state.setdefault("confirmed", confirmed)
            raw["market"] = state
            self.store.write(raw)
            return str(state.get("confirmed", confirmed) or confirmed).upper()

    def rebuild_market_confirmation(
        self,
        observations: list[tuple[str, str]],
        required: int = 3,
    ) -> str:
        """Rebuild Phase-1 confirmation from historical daily classifications.

        Startup must not wait for future sessions when the required sessions
        already exist in the downloaded VNINDEX history.
        """
        required = max(1, int(required or 3))
        valid_states = {"UPTREND", "DOWNTREND", "ACCUMULATION", "DISTRIBUTION"}
        confirmed = "UNKNOWN"
        candidate = ""
        count = 0
        last_session = ""
        for raw_candidate, raw_session in observations:
            next_candidate = str(raw_candidate or "").upper()
            session = str(raw_session or "")
            if next_candidate not in valid_states or not session:
                continue
            if next_candidate == confirmed:
                candidate = next_candidate
                count = 0
            elif next_candidate != candidate:
                candidate = next_candidate
                count = 1
            elif session != last_session:
                count += 1
            if next_candidate != confirmed and count >= required:
                confirmed = next_candidate
                count = 0
            last_session = session

        with self._lock:
            raw = self._read()
            raw["market"] = {
                "candidate": candidate or confirmed,
                "candidate_count": count,
                "candidate_session": last_session,
                "confirmed": confirmed,
            }
            self.store.write(raw)
        return confirmed

    def update_position_metrics(
        self,
        symbol: str,
        trade_id: str,
        *,
        profit_pct: float,
        net_pnl: float | None = None,
        market_price: float = 0.0,
        t2_dynamic_enabled: bool = False,
        sellable: bool = False,
        normal_arm_pct: float = 7.0,
        entry_avg_price: float = 0.0,
        entry_notional_vnd: float = 0.0,
        market_data_policy: str = "",
    ) -> dict[str, Any]:
        symbol = str(symbol or "").upper()
        trade_id = str(trade_id or "")
        with self._lock:
            raw = self._read()
            key = self._position_key(symbol, trade_id)
            current = raw["symbols"].get(key)
            if not isinstance(current, dict):
                legacy = raw["symbols"].get(symbol)
                current = legacy if isinstance(legacy, dict) and str(legacy.get("trade_id", "")) == trade_id else None
            current = current if isinstance(current, dict) and str(current.get("trade_id", "")) == trade_id else {"trade_id": trade_id}
            if market_data_policy:
                if current.get("market_data_policy") != market_data_policy:
                    # A correct current quote cannot prove that an old peak
                    # came from the matched board. Preserve it for review.
                    current["price_history_verified"] = "peak_profit_pct" not in current
                current["market_data_policy"] = market_data_policy
            if current.get("protection_state_version") != 2:
                # Old versions shared ARM/DYNAMIC counters. A recorded
                # pre-ARM peak identifies a DYNAMIC occurrence unambiguously.
                for alert in (False, True):
                    peak_key = "normal_last_alert_peak_pct" if alert else "normal_last_trigger_peak_pct"
                    old_peak = float(current.get(peak_key, 0) or 0)
                    if 0 < old_peak < normal_arm_pct:
                        suffixes = (("alert_count", "alert_occurrence", "last_alert_peak_pct",
                                     "alert_rearm_mfe_pct", "last_alert_at") if alert else
                                    ("protection_count", "protection_done", "processed_order_ids",
                                     "last_trigger_peak_pct", "rearm_mfe_pct", "last_fill_at"))
                        for suffix in suffixes:
                            old_key = "normal_" + suffix
                            if old_key in current:
                                current["dynamic_" + suffix] = current.pop(old_key)
                if not current.get("normal_armed") and float(current.get("peak_profit_pct", 0) or 0) < normal_arm_pct:
                    current["dynamic_trigger_price"] = float(current.pop("normal_trigger_price", 0) or 0)
                current["protection_state_version"] = 2
            for protection_prefix in ("normal", "dynamic"):
                count = int(current.get(protection_prefix + "_protection_count", 0) or 0)
                last_key = protection_prefix + "_last_trigger_price"
                if protection_prefix == "dynamic" and count and not current.get(last_key):
                    current[last_key] = float(current.get("market_price", market_price) or market_price)
                floor = float(current.get(protection_prefix + "_trigger_price", 0) or 0)
                if floor > 0 and float(market_price or 0) > floor + 1e-9:
                    current[protection_prefix + "_repeat_rearmed"] = True
            if entry_avg_price > 0:
                old_basis = float(current.get("entry_avg_price", 0.0) or 0.0)
                if old_basis <= 0 and float(current.get("market_price", 0.0) or 0.0) > 0:
                    ratio = 1 + float(current.get("current_profit_pct", 0.0) or 0.0) / 100
                    old_basis = float(current["market_price"]) / ratio if ratio > 0 else 0.0
                if old_basis > 0 and abs(old_basis - entry_avg_price) > 1e-9:
                    # Scale-in changes the cost basis, not the historical market
                    # high. Never erase/lower the persisted absolute SELL floor.
                    for field in ("peak_profit_pct", "mfe_pct", "mae_pct", "normal_sellable_peak_profit_pct",
                                  "normal_last_trigger_peak_pct", "normal_last_alert_peak_pct"):
                        if field in current:
                            absolute = old_basis * (1 + float(current[field]) / 100)
                            current[field] = (absolute / entry_avg_price - 1) * 100
                current["entry_avg_price"] = entry_avg_price
            previous_peak = current.get("peak_profit_pct")
            current["peak_profit_pct"] = max(
                float(profit_pct if previous_peak is None else previous_peak), float(profit_pct))
            current["current_profit_pct"] = float(profit_pct)
            current["mae_pct"] = min(0.0, float(current.get("mae_pct", 0.0) or 0.0), float(profit_pct))
            current["mfe_pct"] = max(0.0, float(current.get("mfe_pct", 0.0) or 0.0), float(profit_pct))
            if t2_dynamic_enabled:
                if not sellable:
                    current["normal_t2_seen_unsellable"] = True
                elif not bool(current.get("normal_t2_started")):
                    current["normal_t2_started"] = True
                    if (
                        bool(current.get("normal_t2_seen_unsellable"))
                        and float(current["peak_profit_pct"]) + 1e-9 < normal_arm_pct
                        and not bool(current.get("normal_armed"))
                    ):
                        current["normal_t2_reset_applied"] = True
                        current["normal_trigger_price"] = 0.0
                        current["dynamic_trigger_price"] = 0.0
                        current["normal_sellable_peak_profit_pct"] = max(0.0, float(profit_pct))
                elif bool(current.get("normal_t2_reset_applied")):
                    current["normal_sellable_peak_profit_pct"] = max(
                        float(current.get("normal_sellable_peak_profit_pct", 0.0) or 0.0),
                        max(0.0, float(profit_pct)),
                    )
            if net_pnl is not None:
                current["current_net_pnl"] = float(net_pnl)
                current["mae_net_pnl"] = min(
                    0.0,
                    float(current.get("mae_net_pnl", 0.0) or 0.0),
                    float(net_pnl),
                )
                current["mfe_net_pnl"] = max(
                    0.0,
                    float(current.get("mfe_net_pnl", 0.0) or 0.0),
                    float(net_pnl),
                )
            if math.isfinite(entry_notional_vnd) and entry_notional_vnd > 0:
                current["entry_notional_vnd"] = max(
                    float(current.get("entry_notional_vnd", 0.0) or 0.0), entry_notional_vnd)
            basis = float(current.get("entry_notional_vnd", 0.0) or 0.0)
            if basis > 0:
                for name in ("current_net_pnl", "mae_net_pnl", "mfe_net_pnl"):
                    if name in current:
                        current[name + "_pct"] = float(current[name]) / basis * 100.0
            if float(market_price or 0.0) > 0:
                current["market_price"] = float(market_price)
            from .protection import observe_arm_repeat
            # Preserve counts/whole-trade MFE, but never invent the high of a
            # post-sale round from the old lifetime peak during migration.
            if current.get("normal_repeat_cycle_version") != 1:
                current["normal_repeat_cycle_version"] = 1
                current["normal_repeat_peak_price"] = 0.0
                current["normal_alert_repeat_peak_price"] = 0.0
            basis = float(entry_avg_price or current.get("entry_avg_price", 0) or 0)
            if basis <= 0 and market_price > 0 and 1 + profit_pct / 100 > 0:
                basis = market_price / (1 + profit_pct / 100)
            observe_arm_repeat(current, price=float(market_price or 0), entry=basis, arm_pct=normal_arm_pct)
            current["updated_at"] = time.time()
            raw["symbols"][key] = current
            raw["symbols"].pop(symbol, None)
            self.store.write(raw)
            return dict(current)

    def mark_protection_done(
        self,
        symbol: str,
        trade_id: str,
        events: list[str],
        *,
        trigger_peak_pct: float = 0.0,
        rearm_mfe_pct: float = 0.0,
        execution_id: str = "",
        stage: str = "ARM",
        trigger_price: float = 0.0,
        trigger_level: float = 0.0,
        completed: bool = False,
    ) -> None:
        symbol = str(symbol or "").upper()
        with self._lock:
            raw = self._read()
            key = self._position_key(symbol, trade_id)
            current = raw["symbols"].get(key)
            if not isinstance(current, dict):
                current = raw["symbols"].get(symbol)
            if not isinstance(current, dict) or str(current.get("trade_id", "")) != str(trade_id):
                return
            normalized = {str(event or "").upper() for event in events}
            if normalized & {"NORMAL_PROTECTION", "DYNAMIC_PROTECTION"}:
                current["protection_state_version"] = 2
                prefix = "dynamic" if stage == "DYN" or "DYNAMIC_PROTECTION" in normalized else "normal"
                execution_id = str(execution_id or "")
                processed = [
                    str(value) for value in current.get(prefix + "_processed_order_ids", [])
                    if str(value)
                ]
                completed_ids = list(current.get(prefix + "_completed_order_ids", []))
                if execution_id and execution_id in processed:
                    if completed and trigger_price > 0 and execution_id not in completed_ids:
                        previous_price = float(current.get(prefix + "_last_trigger_price", 0) or 0)
                        current[prefix + "_last_trigger_price"] = min(previous_price, trigger_price) if previous_price > 0 else trigger_price
                        current[prefix + "_repeat_rearmed"] = False
                        current[prefix + "_completed_order_ids"] = [*completed_ids, execution_id]
                        if prefix == "normal":
                            current["normal_repeat_peak_price"] = 0.0
                            current["normal_repeat_pending"] = False
                            current["normal_trigger_price"] = 0.0
                        self.store.write(raw)
                    return
                current[prefix + "_protection_done"] = True
                current[prefix + "_protection_count"] = max(
                    0, int(current.get(prefix + "_protection_count", 0) or 0),
                ) + 1
                # Preserve the event peak; the next ARM step uses profit points
                # and may be raised by a freshly observed post-sale peak.
                requested_peak = max(0.0, float(trigger_peak_pct or 0.0))
                peak = requested_peak if requested_peak > 0 else max(
                    0.0, float(current.get("peak_profit_pct", 0.0) or 0.0),
                )
                current[prefix + "_last_trigger_peak_pct"] = peak
                current[prefix + "_last_trigger_price"] = float(trigger_price or current.get("market_price", 0) or 0)
                current[prefix + "_last_trigger_level"] = float(trigger_level or current.get(prefix + "_trigger_price", 0) or 0)
                current[prefix + "_repeat_rearmed"] = False
                if prefix == "normal":
                    current["normal_repeat_peak_price"] = 0.0
                    current["normal_repeat_pending"] = not completed
                    current["normal_trigger_price"] = 0.0
                if float(rearm_mfe_pct or 0.0) > 0:
                    current[prefix + "_rearm_mfe_pct"] = float(rearm_mfe_pct)
                current[prefix + "_last_fill_at"] = time.time()
                current["updated_at"] = time.time()
                if execution_id:
                    current[prefix + "_processed_order_ids"] = (processed + [execution_id])[-20:]
                    if completed and execution_id not in completed_ids:
                        current[prefix + "_completed_order_ids"] = [*completed_ids, execution_id]
            self.store.write(raw)

    def mark_protection_alert(
        self,
        symbol: str,
        trade_id: str,
        *,
        occurrence: str,
        trigger_peak_pct: float,
        rearm_mfe_pct: float,
        stage: str = "ARM",
        trigger_price: float = 0.0,
        trigger_level: float = 0.0,
    ) -> dict[str, Any]:
        """Persist one dry-run PROTECT occurrence across UI/daemon restarts."""
        symbol = str(symbol or "").upper()
        trade_id = str(trade_id or "")
        occurrence = str(occurrence or "")
        if not symbol or not trade_id or not occurrence:
            return {}
        with self._lock:
            raw = self._read()
            key = self._position_key(symbol, trade_id)
            current = raw["symbols"].get(key)
            if not isinstance(current, dict):
                return {}
            prefix = "dynamic" if stage == "DYN" else "normal"
            current["protection_state_version"] = 2
            if str(current.get(prefix + "_alert_occurrence", "")) != occurrence:
                current[prefix + "_alert_occurrence"] = occurrence
                current[prefix + "_alert_count"] = max(
                    0, int(current.get(prefix + "_alert_count", 0) or 0),
                ) + 1
                current[prefix + "_last_alert_peak_pct"] = max(
                    0.0, float(trigger_peak_pct or 0.0),
                )
                current[prefix + "_alert_rearm_mfe_pct"] = max(
                    0.0, float(rearm_mfe_pct or 0.0),
                )
                current[prefix + "_last_alert_price"] = float(trigger_price or current.get("market_price", 0) or 0)
                if prefix == "normal":
                    current["normal_alert_repeat_peak_price"] = 0.0
                    current["normal_trigger_price"] = 0.0
                current[prefix + "_last_trigger_level"] = float(trigger_level or current.get(prefix + "_trigger_price", 0) or 0)
                current[prefix + "_repeat_rearmed"] = False
                current[prefix + "_last_alert_at"] = time.time()
                current["updated_at"] = time.time()
                raw["symbols"][key] = current
                self.store.write(raw)
            return dict(current)

    def arm_normal(self, symbol: str, trade_id: str, *, snapshot: dict | None = None) -> dict[str, Any]:
        """Persist a PROTECT AUTO arm once for the current trade."""
        symbol = str(symbol or "").upper()
        trade_id = str(trade_id or "")
        if not symbol or not trade_id:
            return {}
        with self._lock:
            raw = self._read()
            key = self._position_key(symbol, trade_id)
            current = raw["symbols"].get(key)
            if not isinstance(current, dict):
                return {}
            if current.get("price_history_verified") is False:
                return dict(current)
            current["normal_armed"] = True
            current.setdefault("normal_armed_at", time.time())
            if snapshot and current.get("price_history_verified") is not False:
                current.setdefault("protect_arm_notice", {**snapshot, "armed_at": current["normal_armed_at"]})
            current["updated_at"] = time.time()
            raw["symbols"][key] = current
            self.store.write(raw)
            return dict(current)

    def start_dynamic(self, symbol: str, trade_id: str, *, active: bool, snapshot: dict) -> dict[str, Any]:
        """Retain the first observed DYNAMIC activation, independently of delivery and ARM."""
        if not active or not symbol or not trade_id:
            return {}
        with self._lock:
            raw = self._read()
            current = raw["symbols"].get(self._position_key(symbol, trade_id))
            if not isinstance(current, dict) or current.get("price_history_verified") is False:
                return {}
            if not current.get("protect_dynamic_start_notice"):
                current["protect_dynamic_start_notice"] = {**snapshot, "started_at": time.time()}
                self.store.write(raw)
            return dict(current)

    def observe_exit_wait(self, symbol: str, trade_id: str, snapshot: dict | None, *, cleared: bool = True) -> list[dict]:
        """Retain one notice per condition episode, including a missed first GUI poll."""
        with self._lock:
            raw = self._read()
            key = self._position_key(symbol, trade_id)
            current = raw["symbols"].get(key)
            if not isinstance(current, dict):
                return []
            kind = str((snapshot or {}).get("kind", ""))
            prior = str(current.get("exit_wait_active_kind", ""))
            if not kind and prior and not cleared:
                return [dict(row) for row in current.get("exit_wait_notices", [])]
            old_notice = next((row for row in current.get("exit_wait_notices", []) if row["kind"] == kind), {})
            fresh_event = bool((snapshot or {}).get("event_occurrence") and
                               snapshot["event_occurrence"] != old_notice.get("event_occurrence"))
            if snapshot and kind.startswith("PROTECT ") and old_notice and snapshot.get("repeat_enabled") is True:
                step = float(snapshot.get("repeat_step_pct", 0) or 0)
                anchor, price = float(old_notice.get("price", 0) or 0), float(snapshot.get("price", 0) or 0)
                fresh_event |= (0 < step < 100 and math.isfinite(price) and anchor > 0
                                and 0 < price <= anchor * (1 - step / 100) + 1e-9)
            if kind and (kind != prior or fresh_event):
                sequence = int(current.get("exit_wait_sequence", 0)) + 1
                current["exit_wait_sequence"] = sequence
                notices = {row["kind"]: row for row in current.get("exit_wait_notices", [])}
                notices[kind] = {**snapshot, "observed_at": time.time(),
                                 "occurrence": snapshot.get("event_occurrence") or f"{trade_id}|{kind}|{sequence}|{time.time():.6f}"}
                current["exit_wait_notices"] = list(notices.values())
            if kind != prior or fresh_event:
                current["exit_wait_active_kind"] = kind
                raw["symbols"][key] = current
                self.store.write(raw)
            return [dict(row) for row in current.get("exit_wait_notices", [])]

    def replace_verified_price_metrics(self, symbol: str, trade_id: str, *,
                                       metrics: dict, evidence: dict) -> dict[str, Any]:
        """Explicit repair from reviewed G1 history; never alter fills or counters."""
        from ..trading.quote_boards import MATCHED_DATA_POLICY
        if evidence.get("boardId") != "G1" or not str(evidence.get("source", "")).strip():
            raise ValueError("Repair requires identified G1 matched history")
        required = {"peak_profit_pct", "mae_pct", "mfe_pct", "market_price", "current_profit_pct",
                    "current_net_pnl", "mae_net_pnl", "mfe_net_pnl", "entry_notional_vnd"}
        if not required.issubset(metrics):
            raise ValueError("Incomplete or invalid rebuilt price metrics")
        try:
            metrics = {key: float(metrics[key]) for key in required}
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Incomplete or invalid rebuilt price metrics") from exc
        if any(not math.isfinite(value) for value in metrics.values()):
            raise ValueError("Incomplete or invalid rebuilt price metrics")
        if metrics["entry_notional_vnd"] <= 0 or metrics["market_price"] <= 0:
            raise ValueError("Rebuilt price and original capital must be positive")
        if not (metrics["mae_pct"] <= min(0.0, metrics["current_profit_pct"])
                <= max(0.0, metrics["current_profit_pct"]) <= metrics["mfe_pct"]
                and abs(metrics["peak_profit_pct"] - metrics["mfe_pct"]) <= 1e-8
                and metrics["mae_net_pnl"] <= min(0.0, metrics["current_net_pnl"])
                <= max(0.0, metrics["current_net_pnl"]) <= metrics["mfe_net_pnl"]):
            raise ValueError("Rebuilt extrema do not contain the current value")
        with self._lock:
            raw = self._read()
            key = self._position_key(symbol, trade_id)
            current = raw["symbols"].get(key)
            if not isinstance(current, dict) or current.get("trade_id") != trade_id:
                raise ValueError("Position metrics no longer match this trade")
            repaired = {**current, **{key: float(metrics[key]) for key in required},
                        "market_data_policy": MATCHED_DATA_POLICY, "price_history_verified": not bool(evidence.get("pending_sessions")),
                        "price_history_evidence": dict(evidence), "price_history_repaired_at": time.time(),
                        "updated_at": time.time()}
            repaired["price_history_before_repair"] = {
                key: current[key] for key in required | {"normal_armed", "normal_trigger_price", "dynamic_trigger_price"}
                if key in current
            }
            # Untrusted price-derived ARM/floors cannot survive a price repair.
            # Actual executions, sold amounts and repeat counters remain intact.
            for name in ("normal_armed", "normal_armed_at", "normal_trigger_price", "dynamic_trigger_price",
                         "normal_sellable_peak_profit_pct", "protect_arm_notice", "protect_dynamic_start_notice",
                         "normal_repeat_rearmed", "dynamic_repeat_rearmed",
                         "normal_repeat_peak_price", "normal_alert_repeat_peak_price", "normal_repeat_cycle_version",
                         "normal_last_trigger_peak_pct", "normal_last_alert_peak_pct",
                         "normal_rearm_mfe_pct", "normal_alert_rearm_mfe_pct",
                         "normal_last_trigger_level", "dynamic_last_trigger_level",
                         "normal_t2_started", "normal_t2_reset_applied", "normal_t2_seen_unsellable",
                         "exit_wait_active_kind", "exit_wait_notices"):
                repaired.pop(name, None)
            for name in ("current_net_pnl", "mae_net_pnl", "mfe_net_pnl"):
                repaired[name + "_pct"] = repaired[name] / repaired["entry_notional_vnd"] * 100.0
            raw["symbols"][key] = repaired
            self.store.write(raw)
            return dict(repaired)

    def update_protect_metrics(
        self,
        symbol: str,
        trade_id: str,
        *,
        trigger_price: float,
        atr_pct: float,
        atr_multiplier: float,
        atr_activation_multiplier: float | None = None,
        retention_pct: float | None = None,
        retention_until_pct: float | None = None,
        stage: str = "ARM",
    ) -> dict[str, Any]:
        """Persist the active PROTECT floor so it cannot fall after restart."""
        symbol = str(symbol or "").upper()
        trade_id = str(trade_id or "")
        trigger = max(0.0, float(trigger_price or 0.0))
        if not symbol or not trade_id or trigger <= 0:
            return {}
        with self._lock:
            raw = self._read()
            key = self._position_key(symbol, trade_id)
            current = raw["symbols"].get(key)
            if not isinstance(current, dict):
                legacy = raw["symbols"].get(symbol)
                current = (
                    legacy
                    if isinstance(legacy, dict)
                    and str(legacy.get("trade_id", "")) == trade_id
                    else None
                )
            if not isinstance(current, dict) or str(current.get("trade_id", "")) != trade_id:
                return {}
            prefix = "dynamic" if stage == "DYN" else "normal"
            from .protection import dynamic_floor_previous
            previous_trigger = (dynamic_floor_previous(current, retention_pct) if stage == "DYN" and retention_pct is not None
                                else float(current.get(prefix + "_trigger_price", 0.0) or 0.0))
            if stage == "ARM" and (current.get("normal_protection_count") or current.get("normal_alert_count")):
                # The new round may peak below the previous round. Its own
                # observed high is monotonic; lifetime floors cannot leak in.
                previous_trigger = 0.0
            current[prefix + "_trigger_price"] = max(
                max(0.0, previous_trigger),
                trigger,
            )
            current["normal_atr_pct"] = max(0.0, float(atr_pct or 0.0))
            current["normal_atr_multiplier"] = max(
                0.0, float(atr_multiplier or 0.0),
            )
            current["normal_atr_activation_multiplier"] = max(
                0.0,
                float(
                    atr_multiplier
                    if atr_activation_multiplier is None
                    else atr_activation_multiplier
                ),
            )
            if retention_pct is not None:
                if stage == "DYN":
                    current["dynamic_retention_pct"] = min(100.0, max(0.0, float(retention_pct)))
                current["normal_retention_pct"] = min(
                    100.0, max(0.0, float(retention_pct or 0.0)),
                )
            if retention_until_pct is not None:
                current["normal_retention_until_pct"] = max(
                    0.0, float(retention_until_pct or 0.0),
                )
            current["updated_at"] = time.time()
            raw["symbols"][key] = current
            raw["symbols"].pop(symbol, None)
            self.store.write(raw)
            return dict(current)

    def save_indicator_exit_state(self, symbol: str, trade_id: str, state: dict, *, filled_episode: int = 0) -> float:
        if not trade_id:
            return 0.0
        from .indicator_exit import record_exit_fill
        with self._lock:
            raw = self._read()
            key = self._position_key(symbol, trade_id)
            row = dict(raw["symbols"].get(key) or {"trade_id": trade_id})
            previous = row.get("indicator_exit_state") or {}
            # A daemon observation captured before a fill must not erase it.
            next_state = dict(state or previous)
            if int(next_state.get("episode", 0) or 0) < int(previous.get("episode", 0) or 0):
                next_state = dict(previous)
            next_state["filled_episode"] = max(int(previous.get("filled_episode", 0) or 0),
                                                int(next_state.get("filled_episode", 0) or 0))
            if filled_episode:
                next_state = record_exit_fill(next_state, filled_episode)
            row["indicator_exit_state"] = next_state
            if next_state.get("active") and (next_state.get("episode") != previous.get("episode")
                                              or "indicator_exit_observed_at" not in row):
                row["indicator_exit_observed_at"] = time.time()
            raw["symbols"][key] = row
            self.store.write(raw)
            return float(row.get("indicator_exit_observed_at", 0))

    def position_metrics(self, symbol: str, trade_id: str) -> dict[str, Any]:
        raw = self._read()["symbols"]
        current = raw.get(self._position_key(symbol, trade_id))
        if not isinstance(current, dict):
            current = raw.get(str(symbol or "").upper())
        if not isinstance(current, dict) or str(current.get("trade_id", "")) != str(trade_id or ""):
            return {}
        return dict(current)

    def claim_signal(
        self,
        symbol: str,
        signal: str,
        candle_key: str,
        stream: str = "",
    ) -> bool:
        symbol = str(symbol or "").upper()
        signal = str(signal or "").upper()
        candle_key = str(candle_key or "")
        stream = str(stream or "").strip().upper()
        if not symbol or signal not in {"BUY", "SELL"} or not candle_key:
            return False
        key = f"{stream}|{symbol}|{signal}" if stream else f"{symbol}|{signal}"
        with self._lock:
            raw = self._read()
            if str(raw["processed_signals"].get(key, "")) == candle_key:
                return False
            raw["processed_signals"][key] = candle_key
            self.store.write(raw)
            return True

    def release_signal(
        self,
        symbol: str,
        signal: str,
        candle_key: str,
        stream: str = "",
    ) -> bool:
        stream = str(stream or "").strip().upper()
        base = f"{str(symbol or '').upper()}|{str(signal or '').upper()}"
        key = f"{stream}|{base}" if stream else base
        with self._lock:
            raw = self._read()
            if str(raw["processed_signals"].get(key, "")) != str(candle_key or ""):
                return False
            raw["processed_signals"].pop(key, None)
            self.store.write(raw)
            return True

    def claim_alert(self, key: str, occurrence: str) -> bool:
        key, occurrence = str(key or ""), str(occurrence or "")
        if not key or not occurrence:
            return False
        with self._lock:
            raw = self._read()
            if str(raw["processed_alerts"].get(key, "")) == occurrence:
                return False
            raw["processed_alerts"][key] = occurrence
            self.store.write(raw)
            return True

    def claim_alert_with_cooldown(
        self,
        key: str,
        occurrence: str,
        cooldown_seconds: float = 0.0,
        *,
        now: float | None = None,
    ) -> bool:
        """Claim one occurrence and suppress new ones during a delivery cooldown."""
        key, occurrence = str(key or ""), str(occurrence or "")
        if not key or not occurrence:
            return False
        claimed_at = time.time() if now is None else float(now)
        cooldown_seconds = max(0.0, float(cooldown_seconds or 0.0))
        with self._lock:
            raw = self._read()
            previous = raw["processed_alerts"].get(key)
            if isinstance(previous, dict):
                if str(previous.get("occurrence", "")) == occurrence:
                    return False
                previous_at = float(previous.get("claimed_at", 0.0) or 0.0)
                if cooldown_seconds > 0 and claimed_at < previous_at + cooldown_seconds:
                    return False
            elif str(previous or "") == occurrence:
                return False
            raw["processed_alerts"][key] = {
                "occurrence": occurrence,
                "claimed_at": claimed_at,
            }
            self.store.write(raw)
            return True

    @staticmethod
    def _telegram_protect_step(alert_key: str, notice: dict) -> int:
        """Accept only a numbered ALERT that carries the rule's full-step evidence."""
        payload = notice.get("payload") or {}
        step = payload.get("protect_step")
        if step is None:
            return 0  # Legacy messages retain the conservative breach latch.
        try:
            parts = alert_key.split("|")
            if (len(parts) != 6 or parts[:2] != ["TELEGRAM", "EXIT"]
                    or parts[2] not in {"ARM", "DYN"} or not parts[4]
                    or payload.get("notice_kind") != "PROTECT_HIT" or payload.get("policy") != "ALERT"):
                return -1
            number = int(step["number"])
            if number < 1 or number != step["number"]:
                return -1
            if str(notice.get("occurrence", "")).upper() != f"{parts[5]}|{parts[4]}|{parts[2]}|{number}":
                return -1
            from .protection import repeat_trigger_price, arm_repeat_peak_key
            prefix = "dynamic" if parts[2] == "DYN" else "normal"
            state = {prefix + "_alert_count": number - 1, prefix + "_last_alert_price": float(step["previous_price"])}
            if parts[2] == "ARM" and number > 1:
                peak = float(step["round_peak_price"])
                entry, arm_pct = float(step["entry_price"]), float(step["arm_pct"])
                if not (math.isfinite(peak) and entry > 0 and arm_pct >= 0):
                    return -1
                if peak > 0 and (peak <= float(step["previous_price"]) or peak + 1e-9 < entry * (1 + arm_pct / 100)):
                    return -1
                if not step.get("below_arm_enabled", False) and float(step["price"]) + 1e-9 < entry * (1 + arm_pct / 100):
                    return -1
                state[arm_repeat_peak_key("ALERT")] = peak
                state["entry_avg_price"] = entry
            threshold = repeat_trigger_price(
                state,
                stage=parts[2], policy="ALERT", repeat=step["repeat"] is True,
                level=float(payload["protect_price"]), step_pct=float(step["step_pct"]),
                entry_price=float(step.get("entry_price", 0) or 0),
            )
            price, level = float(step["price"]), float(step["level"])
            if (not all(math.isfinite(value) and value > 0 for value in (price, level, threshold))
                    or abs(level - threshold) > 1e-8 or price > threshold + 1e-9):
                return -1
            return number
        except (KeyError, TypeError, ValueError, OverflowError):
            return -1

    @staticmethod
    def _telegram_protect_state(alert_key: str, notice: dict) -> str:
        parts = alert_key.split("|")
        if (len(parts) != 6 or parts[:2] != ["TELEGRAM", "EXIT"]
                or parts[2] not in {"ARM", "DYN"} or not parts[4]):
            return ""
        payload = notice.get("payload") or {}
        if payload.get("protect_step") is not None:
            return ""  # Numbered rule steps are durable across price recoveries.
        if payload.get("notice_kind") == "PROTECT_HIT" and not payload.get("order_id"):
            return "ALERT" if payload.get("policy") != "AUTO" else "AUTO_NO_ORDER"
        if payload.get("notice_kind") == "EXIT_WAIT" and str(payload.get("kind", "")).startswith("PROTECT "):
            return ("WAITING_STOCK" if int(payload.get("sellable_quantity", 0) or 0) < 100 else "SELLABLE") + (
                "_PAUSED" if payload.get("auto_sell_paused") else "")
        return ""  # Actual SELL requests retain their order identity.

    def _attach_telegram_protect_episode(self, raw: dict, alert_key: str, notice: dict) -> dict | None:
        if (notice.get("payload") or {}).get("notice_kind") == "EXIT_WAIT":
            return None  # A retained observation never acquires a new identity on recovery.
        state = self._telegram_protect_state(alert_key, notice)
        if not state:
            return None
        episodes = raw["telegram_protect_episodes"]
        episode = episodes.get(alert_key)
        if not episode or not episode.get("active"):
            episode = episodes[alert_key] = {"id": uuid.uuid4().hex, "active": True, "delivered": []}
        notice.update(protect_episode=episode["id"], protect_state=state)
        return episode

    @staticmethod
    def _telegram_wait_delivered(raw: dict, alert_key: str, notice: dict) -> bool:
        """Notification-only REPEAT; never consume the strategy's alert/sell counters."""
        payload = notice.get("payload") or {}
        if payload.get("notice_kind") != "EXIT_WAIT":
            return False
        receipts = raw.get("telegram_wait_receipts", {}).get(alert_key, {})
        if notice.get("occurrence") in receipts.get("events", []):
            return True
        state = RuleStateStore._telegram_protect_state(alert_key, notice)
        anchor = receipts.get("states", {}).get(state)
        if not state or not anchor:
            return False
        try:
            step = float(payload.get("repeat_step_pct", 0))
            price = float(payload.get("price", 0))
            return not (payload.get("repeat_enabled") is True and 0 < step < 100
                        and math.isfinite(price) and 0 < price <= float(anchor) * (1 - step / 100) + 1e-9)
        except (TypeError, ValueError, OverflowError):
            return True

    def observe_telegram_protect_price(self, alert_key: str, price: float, level: float) -> None:
        """Only a valid price above the floor ends a notification episode; never alter trade REPEAT."""
        if not all(math.isfinite(value) and value > 0 for value in (price, level)) or price <= level + 1e-9:
            return
        with self._lock:
            raw = self._read()
            episode = raw["telegram_protect_episodes"].get(alert_key)
            changed = bool(episode and episode.get("active"))
            if changed:
                episode["active"] = False
            for identity, notice in list(raw["telegram_notices"].items()):
                if (notice.get("alert_key") == alert_key and self._telegram_protect_state(alert_key, notice)
                        and not notice.get("attempt_id")):
                    raw["telegram_notices"].pop(identity)
                    changed = True
            if changed:
                self.store.write(raw)

    def _queue_order_progress(self, raw: dict, alert_key: str, occurrence: str, notice: dict, now: float) -> str:
        """Keep one latest unsent status per request; never replace an active lease."""
        identity = hashlib.sha256(f"{alert_key}\0{occurrence}".encode()).hexdigest()
        if identity in raw["telegram_notices"]:
            return identity
        previous = raw["processed_alerts"].get(alert_key)
        if previous == occurrence or isinstance(previous, dict) and previous.get("occurrence") == occurrence:
            return ""
        pending = [item for item in raw["telegram_notices"].values()
                   if item.get("alert_key") == alert_key]
        intent = notice["payload"]["intent"]
        receipt = raw["telegram_order_messages"].get(alert_key, {})
        cycle = notice["payload"].get("closed_cycle")
        if cycle:
            closed_key = f"TELEGRAM|CLOSED|{cycle['execution_mode']}|{cycle['id']}|{cycle['symbol']}"
            old = raw["processed_alerts"].get(closed_key)
            if (isinstance(old, dict) and old.get("occurrence") == cycle["id"]
                    or old == cycle["id"]
                    or any(item.get("alert_key") == closed_key for item in raw["telegram_notices"].values())):
                for item in pending:
                    if not item.get("attempt_id"):
                        raw["telegram_notices"].pop(item["id"])
                self.store.write(raw)
                return ""
            notice["closed_alert_key"] = closed_key
        if (receipt.get("closed_trade_id") and receipt["closed_trade_id"] == intent.get("trade_id")
                or not notice["payload"].get("closed_cycle") and any(
                    item.get("payload", {}).get("closed_cycle") for item in pending)):
            return ""  # The position summary already includes its final SELL.
        for old in [receipt, *[item.get("payload", {}).get("intent", {}) for item in pending]]:
            if old.get("attempt", 0) > intent.get("attempt", 0):
                return ""
            if (old.get("attempt", 0) == intent.get("attempt", 0)
                    and old.get("status") in _ORDER_PROGRESS_FORWARD
                    and intent.get("status") in _ORDER_PROGRESS_FORWARD
                    and _ORDER_PROGRESS_FORWARD[old["status"]] > _ORDER_PROGRESS_FORWARD[intent["status"]]
                    and old.get("filled_quantity", 0) >= intent.get("filled_quantity", 0)):
                return ""
            if (old.get("filled_quantity", 0) > intent.get("filled_quantity", 0)
                    and intent.get("status") != "UNKNOWN"):
                return ""
            if (old.get("status") in ORDER_PROGRESS_FINAL
                    and intent.get("status") not in ORDER_PROGRESS_FINAL
                    and old.get("filled_quantity", 0) >= intent.get("filled_quantity", 0)
                    and old.get("attempt", 0) >= intent.get("attempt", 0)):
                return ""  # Do not resurrect a completed request from an older render.
        urgent = intent.get("status") in ORDER_PROGRESS_URGENT
        due_at, retry_at, created_at = now if urgent else now + ORDER_PROGRESS_DELAY, 0.0, now
        for old in pending:
            if not urgent:
                due_at = min(due_at, old.get("progress_due_at", old["created_at"]))
                created_at = min(created_at, old["created_at"])
                if not old.get("attempt_id"):
                    retry_at = max(retry_at, old.get("retry_at", 0))
            if not old.get("attempt_id") or now >= old.get("retry_at", 0):
                raw["telegram_notices"].pop(old["id"])
        revision = max([receipt.get("progress_revision", 0)] +
                       [item.get("progress_revision", 0) for item in pending]) + 1
        raw["telegram_notices"][identity] = {
            **notice, "id": identity, "alert_key": alert_key, "occurrence": occurrence,
            "created_at": created_at, "retry_at": retry_at, "cooldown_seconds": 0.0,
            "progress_due_at": due_at, "progress_revision": revision,
        }
        self.store.write(raw)
        return identity

    def telegram_order_delivery(self, identity: str, attempt_id: str, transport_key: str) -> dict | None:
        """Recheck a leased snapshot and retrieve only this bot/chat's editable message."""
        with self._lock:
            raw = self._read()
            notice = raw["telegram_notices"].get(identity)
            if (not notice or notice.get("attempt_id") != attempt_id
                    or any(other.get("alert_key") == notice["alert_key"]
                           and other.get("progress_revision", 0) > notice.get("progress_revision", 0)
                           for other in raw["telegram_notices"].values())):
                return None
            saved = raw["telegram_order_messages"].get(notice["alert_key"], {})
            if (saved.get("destination") == notice["destination"]
                    and saved.get("delivery_epoch") == notice.get("delivery_epoch", "")
                    and saved.get("transport_key") == transport_key):
                return dict(saved)
            return {}

    def telegram_order_progress_exists(self, symbol: str, mode: str, order_id: str) -> bool:
        """Legacy SELL alerts must not repeat a request already covered by progress."""
        key = f"TELEGRAM|SELL_PROGRESS|{mode}|{order_id}|{symbol}".upper()
        with self._lock:
            raw = self._read()
            return (key in raw["telegram_order_messages"] or key in raw["processed_alerts"]
                    or any(item.get("alert_key") == key for item in raw["telegram_notices"].values()))

    def telegram_closed_summary_exists(self, symbol: str, mode: str, trade_id: str) -> bool:
        """Only an actual CLOSED callback can identify and summarize the last SELL."""
        if not trade_id:
            return False
        key = f"TELEGRAM|CLOSED|{mode}|{trade_id}|{symbol}"
        with self._lock:
            raw = self._read()
            return (key in raw["processed_alerts"] or any(
                item.get("alert_key") == key or item.get("closed_alert_key") == key
                for item in raw["telegram_notices"].values()))

    def queue_telegram_notice(self, alert_key: str, occurrence: str, notice: dict[str, Any],
                              cooldown_seconds: float = 0.0) -> str:
        """Persist original evidence before delivery; failures never consume dedup."""
        now = time.time()
        with self._lock:
            raw = self._read()
            notice = dict(notice)
            if not self._telegram_notice_allowed(raw, notice):
                return ""
            notice["delivery_epoch"] = (raw.get("telegram_delivery") or {}).get("epoch", "")
            if notice.get("payload", {}).get("notice_kind") in ORDER_PROGRESS_KINDS:
                return self._queue_order_progress(raw, alert_key, occurrence, notice, now)
            if notice.get("payload", {}).get("notice_kind") == "EXIT_WAIT" and alert_key not in raw["telegram_wait_receipts"]:
                state = self._telegram_protect_state(alert_key, notice)
                prior_episode = raw["telegram_protect_episodes"].get(alert_key) or {}
                if state and state in prior_episode.get("delivered", []):
                    # Upgrade an already delivered legacy wait without re-announcing it.
                    raw["telegram_wait_receipts"][alert_key] = {
                        "events": [occurrence], "states": {state: notice["payload"].get("price", 0)}}
                    self.store.write(raw)
                    return ""
            source = {**notice, "occurrence": occurrence}
            if self._telegram_wait_delivered(raw, alert_key, source):
                return ""
            step = self._telegram_protect_step(alert_key, {**notice, "occurrence": occurrence})
            if step < 0 or (step and step <= raw["telegram_protect_steps"].get(alert_key, 0)):
                return ""
            if step:
                notice["protect_step_number"] = step
            episode = self._attach_telegram_protect_episode(raw, alert_key, notice)
            if episode is not None:
                if notice["protect_state"] in episode["delivered"]:
                    return ""
                occurrence = f"{episode['id']}|{notice['protect_state']}"
            identity = hashlib.sha256(f"{alert_key}\0{occurrence}".encode()).hexdigest()
            if identity in raw["telegram_notices"]:
                saved = raw["telegram_notices"][identity]
                if (notice.get("batch_technical") or episode is not None) and (
                        not saved.get("attempt_id") or now >= saved.get("retry_at", 0.0)):
                    saved.pop("attempt_id", None)
                    saved.update(payload=notice["payload"], watch_id=notice.get("watch_id", ""))
                    self.store.write(raw)
                return identity
            previous = raw["processed_alerts"].get(alert_key)
            if isinstance(previous, dict):
                if previous.get("occurrence") == occurrence:
                    return ""
                if (not step and episode is None and notice.get("payload", {}).get("notice_kind") != "EXIT_WAIT"
                        and now < float(previous.get("claimed_at", 0)) + cooldown_seconds):
                    return ""
            elif previous == occurrence:
                return ""
            if (not step and episode is None and notice.get("payload", {}).get("notice_kind") != "EXIT_WAIT"
                    and any(item.get("alert_key") == alert_key
                            and now < item["created_at"] + cooldown_seconds
                            for item in raw["telegram_notices"].values())):
                return ""
            created_at, retry_at = now, 0.0
            if notice.get("payload", {}).get("notice_kind") == "EXIT_WAIT":
                for pending_id, pending in list(raw["telegram_notices"].items()):
                    if (pending.get("alert_key") == alert_key
                            and pending.get("payload", {}).get("notice_kind") == "EXIT_WAIT"
                            and self._telegram_protect_state(alert_key, pending) == self._telegram_protect_state(alert_key, notice)
                            and not pending.get("attempt_id")):
                        if float(pending.get("payload", {}).get("observed_at", 0)) > float(notice["payload"].get("observed_at", 0)):
                            return ""
                        created_at = min(created_at, pending["created_at"])
                        retry_at = max(retry_at, pending.get("retry_at", 0))
                        raw["telegram_notices"].pop(pending_id)
            if step:
                for pending_id, pending in list(raw["telegram_notices"].items()):
                    if pending.get("alert_key") != alert_key:
                        continue
                    pending_step = int(pending.get("protect_step_number", 0))
                    if pending_step > step:
                        return ""  # An older GUI snapshot cannot replace a newer qualified step.
                    if (pending_step or self._telegram_protect_state(alert_key, pending) == "ALERT") and not pending.get("attempt_id"):
                        retry_at = max(retry_at, pending.get("retry_at", 0.0))
                        raw["telegram_notices"].pop(pending_id)
            if notice.get("batch_technical"):
                # Coalesce only unsent technical notices. Never replace evidence
                # already leased to a sender, or reset the original batch clock.
                for pending_id, pending in list(raw["telegram_notices"].items()):
                    if (pending.get("batch_technical")
                            and (not pending.get("attempt_id") or now >= pending.get("retry_at", 0.0))
                            and pending.get("destination") == notice.get("destination")
                            and pending.get("symbol") == notice.get("symbol")
                            and pending.get("execution_mode") == notice.get("execution_mode")):
                        created_at = min(created_at, pending["created_at"])
                        retry_at = max(retry_at, pending.get("retry_at", 0.0))
                        raw["telegram_notices"].pop(pending_id)
            raw["telegram_notices"][identity] = {
                **notice, "id": identity, "alert_key": alert_key,
                "occurrence": occurrence, "created_at": created_at, "retry_at": retry_at,
                "cooldown_seconds": max(0.0, float(cooldown_seconds or 0.0)),
            }
            self.store.write(raw)
            return identity

    def pending_telegram_notices(self) -> list[dict[str, Any]]:
        with self._lock:
            return sorted(self._read()["telegram_notices"].values(),
                          key=lambda item: item["created_at"])

    def telegram_notice_delivered(self, alert_key: str, occurrence: str, *, destination: str = "") -> bool:
        """Read a delivery receipt without consuming or claiming the event."""
        with self._lock:
            raw = self._read()
            previous = raw["processed_alerts"].get(alert_key)
            return (isinstance(previous, dict) and previous.get("occurrence") == occurrence
                    and (not destination or (previous.get("destination") == destination
                         and previous.get("delivery_epoch", "") == (raw.get("telegram_delivery") or {}).get("epoch", ""))))

    def claim_telegram_notice(self, identity: str, *, cooldowns: dict[str, float] | None = None) -> dict[str, Any] | None:
        """Lease one send per bucket, rechecking delivery dedup/cooldown including legacy pending notices."""
        with self._lock:
            raw = self._read()
            notice = raw["telegram_notices"].get(identity)
            now = time.time()
            if not notice or now < max(notice.get("retry_at", 0.0), notice.get("progress_due_at", 0.0)):
                return None
            alert_key = notice["alert_key"]
            if notice.get("payload", {}).get("notice_kind") in ORDER_PROGRESS_KINDS:
                if any(other.get("alert_key") == alert_key
                       and other.get("progress_revision", 0) > notice.get("progress_revision", 0)
                       for other in raw["telegram_notices"].values()):
                    raw["telegram_notices"].pop(identity)
                    self.store.write(raw)
                    return None
            if self._telegram_wait_delivered(raw, alert_key, notice):
                raw["telegram_notices"].pop(identity)
                self.store.write(raw)
                return None
            step = self._telegram_protect_step(alert_key, notice)
            if step < 0 or (step and step <= raw["telegram_protect_steps"].get(alert_key, 0)):
                raw["telegram_notices"].pop(identity)
                self.store.write(raw)
                return None
            if step and any(other_id != identity and other.get("alert_key") == alert_key
                            and int(other.get("protect_step_number", 0)) > step
                            for other_id, other in raw["telegram_notices"].items()):
                raw["telegram_notices"].pop(identity)
                self.store.write(raw)
                return None
            if not step and not notice.get("protect_episode"):
                self._attach_telegram_protect_episode(raw, alert_key, notice)
            if notice.get("protect_episode"):
                episode = raw["telegram_protect_episodes"].get(alert_key) or {}
                if (not episode.get("active") or episode.get("id") != notice["protect_episode"]
                        or notice["protect_state"] in episode.get("delivered", [])):
                    raw["telegram_notices"].pop(identity)
                    self.store.write(raw)
                    return None
            cooldown = max(0.0, float((cooldowns or {}).get(
                notice["category"], notice.get("cooldown_seconds", 0.0)) or 0.0))
            if notice.get("payload", {}).get("notice_kind") in ORDER_PROGRESS_KINDS:
                cooldown = 0.0  # A result must not wait for a status-alert cooldown.
            previous = raw["processed_alerts"].get(alert_key)
            if isinstance(previous, dict) and (previous.get("occurrence") == notice["occurrence"]
                    or now < float(previous.get("claimed_at", 0.0)) + cooldown):
                if (previous.get("occurrence") == notice["occurrence"] or
                        (not step and not self._telegram_protect_state(alert_key, notice)
                         and notice.get("payload", {}).get("notice_kind") != "EXIT_WAIT")):
                    raw["telegram_notices"].pop(identity)
                    self.store.write(raw)
                return None
            if any(other_id != identity and other.get("alert_key") == alert_key
                   and other.get("attempt_id") and now < other.get("retry_at", 0.0)
                   for other_id, other in raw["telegram_notices"].items()):
                self.store.write(raw)
                return None
            notice.update(attempt_id=uuid.uuid4().hex, retry_at=now + 60.0)
            self.store.write(raw)
            return dict(notice)

    def claim_telegram_technical_batch(self, seconds: float, destination: str) -> list[dict[str, Any]]:
        """Claim a due digest atomically; its window survives a process restart."""
        with self._lock:
            raw = self._read()
            now = time.time()
            notices = [notice for notice in raw["telegram_notices"].values()
                       if notice.get("batch_technical") and notice.get("destination") == destination
                       and now >= notice.get("retry_at", 0.0)]
            if not notices or now < min(notice["created_at"] for notice in notices) + seconds:
                return []
            for notice in notices:
                notice.update(attempt_id=uuid.uuid4().hex, retry_at=now + 300.0)
            self.store.write(raw)
            return [dict(notice) for notice in notices]

    def telegram_buy_watch(self, symbol: str, stream: str) -> dict[str, Any]:
        with self._lock:
            return dict(self._read()["telegram_buy_watches"].get(
                self._buy_confirmation_key(symbol, stream)) or {})

    def close_telegram_buy_watch(self, symbol: str, stream: str) -> None:
        """End observation silently; retain already recorded notices for delivery."""
        with self._lock:
            raw = self._read()
            if raw["telegram_buy_watches"].pop(self._buy_confirmation_key(symbol, stream), None) is not None:
                self.store.write(raw)

    def expire_telegram_buy_watches(self, *, now: float | None = None, exchanges=None) -> None:
        checked = time.time() if now is None else float(now)
        day = datetime.fromtimestamp(checked, VN_TZ).date().isoformat()
        with self._lock:
            raw = self._read()
            expired = []
            for key, watch in raw["telegram_buy_watches"].items():
                session = watch.get("session") or {}
                saved_day = session.get("day") or str(watch.get("session_key", "")).split("|", 1)[0]
                end = session.get("ends_at", 0)
                exchange = normalize_exchange((exchanges or {}).get(watch.get("symbol")))
                if not end and saved_day == day and exchange:
                    end = datetime.fromtimestamp(checked, VN_TZ).replace(
                        hour=0, minute=0, second=0, microsecond=0).timestamp() + exchange_close_minute(exchange) * 60
                if (saved_day and saved_day < day) or (end and checked >= end):
                    expired.append(key)
            for key in expired:
                raw["telegram_buy_watches"].pop(key)
            if expired:
                self.store.write(raw)

    def freeze_telegram_sale_context(self, identity: str, attempt_id: str, context: dict) -> dict | None:
        """Persist display evidence before transport so retries keep the same PnL."""
        with self._lock:
            raw = self._read()
            notice = raw["telegram_notices"].get(identity)
            if (not notice or notice.get("attempt_id") != attempt_id
                    or any(other.get("alert_key") == notice["alert_key"]
                           and other.get("progress_revision", 0) > notice.get("progress_revision", 0)
                           for other in raw["telegram_notices"].values())):
                return None
            if "sale_financial" not in notice["payload"]:
                notice["payload"]["sale_financial"] = dict(context)
                self.store.write(raw)
            return dict(notice["payload"]["sale_financial"])

    def finish_telegram_notice(self, identity: str, attempt_id: str, *, sent: bool,
                               message_id: int = 0, transport_key: str = "") -> dict[str, Any] | None:
        """Commit delivery and the BUY watch together; retain failures for retry."""
        with self._lock:
            raw = self._read()
            notice = raw["telegram_notices"].get(identity)
            if not notice or notice.get("attempt_id") != attempt_id:
                return None
            lost = None
            progress = notice.get("payload", {}).get("notice_kind") in ORDER_PROGRESS_KINDS
            if progress and sent:
                intent = notice["payload"]["intent"]
                raw["telegram_order_messages"][notice["alert_key"]] = {
                    **{key: intent.get(key) for key in ("status", "filled_quantity", "attempt")},
                    "destination": notice["destination"], "delivery_epoch": notice.get("delivery_epoch", ""),
                    "transport_key": transport_key, "message_id": message_id,
                    "progress_revision": notice.get("progress_revision", 0),
                    "closed_trade_id": (notice["payload"].get("closed_cycle") or {}).get("id", ""),
                }
                if notice.get("closed_alert_key"):
                    raw["processed_alerts"][notice["closed_alert_key"]] = {
                        "occurrence": notice["payload"]["closed_cycle"]["id"], "claimed_at": time.time()}
            if progress and not sent and any(other.get("alert_key") == notice["alert_key"]
                    and other.get("progress_revision", 0) > notice.get("progress_revision", 0)
                    for other in raw["telegram_notices"].values()):
                raw["telegram_notices"].pop(identity)
                self.store.write(raw)
                return None
            if sent:
                if notice.get("payload", {}).get("notice_kind") == "EXIT_WAIT":
                    receipts = raw.setdefault("telegram_wait_receipts", {}).setdefault(
                        notice["alert_key"], {"events": [], "states": {}})
                    if notice["occurrence"] not in receipts["events"]:
                        receipts["events"].append(notice["occurrence"])
                    state = self._telegram_protect_state(notice["alert_key"], notice)
                    if state:
                        receipts["states"][state] = notice["payload"].get("price", 0)
                step = int(notice.get("protect_step_number", 0))
                if step:
                    raw["telegram_protect_steps"][notice["alert_key"]] = max(
                        step, raw["telegram_protect_steps"].get(notice["alert_key"], 0))
                    for old_id, old in list(raw["telegram_notices"].items()):
                        if (old_id != identity and old.get("alert_key") == notice["alert_key"]
                                and 0 < int(old.get("protect_step_number", 0)) <= step):
                            raw["telegram_notices"].pop(old_id)
                episode = raw["telegram_protect_episodes"].get(notice["alert_key"]) or {}
                if episode.get("id") == notice.get("protect_episode") and notice.get("protect_state"):
                    episode["delivered"] = sorted(set(episode.get("delivered", [])) | {notice["protect_state"]})
                raw["processed_alerts"][notice["alert_key"]] = {
                    "occurrence": notice["occurrence"], "claimed_at": time.time(),
                    **({"destination": notice["destination"], "delivery_epoch": notice.get("delivery_epoch", "")}
                       if notice.get("payload", {}).get("notice_kind") == "OHLC_HEALTH" else {}),
                }
                raw["telegram_notices"].pop(identity)
                watch = raw["telegram_buy_watches"].get(
                    self._buy_confirmation_key(notice["symbol"], notice["execution_mode"]))
                if (notice["category"] == "blocked_buy" and watch
                        and watch.get("id") == notice.get("watch_id")):
                    watch["announced"] = True
                    if not watch.get("active") and not watch.get("queued"):
                        lost = dict(watch)
            else:
                notice.pop("attempt_id", None)
                notice["retry_at"] = time.time() + 60.0
            self.store.write(raw)
            return lost

    def discard_telegram_notice(self, identity: str) -> None:
        with self._lock:
            raw = self._read()
            if raw["telegram_notices"].pop(identity, None) is not None:
                self.store.write(raw)

    def observe_telegram_buy(
        self, symbol: str, stream: str, valid: bool | None, *,
        session_key: str, queued: bool = False, snapshot: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Track technical transitions separately from trade IDs and order state.

        Only transitions/order creation write state; price changes alone do not.
        Missing indicators never mean a lost BUY. One bounded record per book/mã
        survives restarts, with a new episode on recovery or a new session/rule.
        """
        key = self._buy_confirmation_key(symbol, stream)
        with self._lock:
            raw = self._read()
            saved = raw["telegram_buy_watches"].get(key)
            watch = dict(saved) if isinstance(saved, dict) else {}
            if watch and watch.get("session_key") != session_key:
                watch = {}
            if valid is True and not watch.get("active"):
                watch = {
                    "id": uuid.uuid4().hex, "symbol": str(symbol).upper(),
                    "execution_mode": str(stream).upper(), "session_key": session_key,
                    "active": True, "announced": False, "queued": False,
                    "observed_at": (snapshot or {}).get("event_at", (snapshot or {}).get("observed_at", time.time())),
                    "session": dict((snapshot or {}).get("session") or {}),
                }
            changed_to_lost = valid is False and bool(watch.get("active"))
            if changed_to_lost:
                watch["active"] = False
                watch["lost_snapshot"] = dict(snapshot or {})
            if queued and watch:
                watch["queued"] = True
            if watch != (saved or {}):
                if watch:
                    raw["telegram_buy_watches"][key] = watch
                else:
                    raw["telegram_buy_watches"].pop(key, None)
                self.store.write(raw)
            lost = (
                dict(watch) if watch.get("lost_snapshot") and not watch.get("active") and watch.get("announced")
                and not watch.get("queued") else None
            )
            return dict(watch), lost

    def mark_telegram_buy_announced(
        self, symbol: str, stream: str, watch_id: str,
    ) -> dict[str, Any] | None:
        """A successful send may finish after a loss; preserve that ordering."""
        key = self._buy_confirmation_key(symbol, stream)
        with self._lock:
            raw = self._read()
            watch = raw["telegram_buy_watches"].get(key)
            if not isinstance(watch, dict) or watch.get("id") != watch_id:
                return None
            if not watch.get("announced"):
                watch["announced"] = True
                self.store.write(raw)
            return dict(watch) if not watch.get("active") and not watch.get("queued") else None

    def open_telegram_signal(
        self,
        symbol: str,
        candle_key: str,
        *,
        price: float,
        market_state: str,
        signal_id: str = "",
        stream: str = "",
    ) -> dict[str, Any] | None:
        """Create one persistent Telegram position record per book/symbol."""
        symbol = str(symbol or "").strip().upper()
        candle_key = str(candle_key or "").strip()
        price = float(price or 0.0)
        if not symbol or not candle_key or price <= 0:
            return None
        with self._lock:
            raw = self._read()
            key = f"{str(stream).upper()}|{symbol}" if stream else symbol
            active = raw["telegram_signals"].get(key)
            if isinstance(active, dict):
                return None
            legacy = raw["telegram_signals"].get(symbol) if stream else None
            if isinstance(legacy, dict) and signal_id and legacy.get("id") == signal_id:
                raw["telegram_signals"][key] = {**legacy, "execution_mode": str(stream).upper()}
                raw["telegram_signals"].pop(symbol)
                self.store.write(raw)
                return None
            signal_id = str(signal_id or "").strip() or hashlib.sha256(
                (f"{str(stream).upper()}|{symbol}|{candle_key}" if stream else f"{symbol}|{candle_key}").encode("utf-8")
            ).hexdigest()[:10].upper()
            record = {
                "id": signal_id,
                "symbol": symbol,
                "candle_key": candle_key,
                "buy_price": price,
                "market_state": str(market_state or "UNKNOWN").upper(),
                "opened_at": time.time(),
                "execution_mode": str(stream).upper(),
            }
            raw["telegram_signals"][key] = record
            self.store.write(raw)
            return dict(record)

    def active_telegram_signal(self, symbol: str, stream: str = "") -> dict[str, Any] | None:
        symbol = str(symbol or "").strip().upper()
        if not symbol:
            return None
        with self._lock:
            raw = self._read()
            key = f"{str(stream).upper()}|{symbol}" if stream else symbol
            active = raw["telegram_signals"].get(key)
            return dict(active) if isinstance(active, dict) else None

    def discard_telegram_signal(self, symbol: str, stream: str = "", *, signal_id: str = "") -> dict[str, Any] | None:
        """Forget an alerted BUY that never became an actual position."""
        symbol = str(symbol or "").strip().upper()
        if not symbol:
            return None
        with self._lock:
            raw = self._read()
            key = f"{str(stream).upper()}|{symbol}" if stream else symbol
            active = raw["telegram_signals"].get(key)
            if active is None and stream and signal_id:
                legacy = raw["telegram_signals"].get(symbol)
                if isinstance(legacy, dict) and legacy.get("id") == signal_id:
                    key, active = symbol, legacy
            if signal_id and isinstance(active, dict) and active.get("id") != signal_id:
                return None
            if not isinstance(active, dict):
                return None
            raw["telegram_signals"].pop(key)
            self.store.write(raw)
            return dict(active)

    def claim_closed_telegram_signal(
        self,
        symbol: str,
        signal_id: str,
        stream: str = "",
    ) -> dict[str, Any] | None:
        """Take the matching BUY record only when its actual trade closes."""
        symbol = str(symbol or "").strip().upper()
        signal_id = str(signal_id or "").strip()
        if not symbol or not signal_id:
            return None
        with self._lock:
            raw = self._read()
            key = f"{str(stream).upper()}|{symbol}" if stream else symbol
            active = raw["telegram_signals"].get(key)
            if (not isinstance(active, dict) or active.get("id") != signal_id) and stream:
                legacy = raw["telegram_signals"].get(symbol)
                if isinstance(legacy, dict) and legacy.get("id") == signal_id:
                    key, active = symbol, legacy
            if not isinstance(active, dict) or str(active.get("id", "")) != signal_id:
                return None
            raw["telegram_signals"].pop(key, None)
            self.store.write(raw)
            return dict(active)
