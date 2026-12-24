"""Price-reference signals. No accounts, quantities, orders or synthetic fills."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, time as clock_time
import hashlib
from itertools import takewhile
import math
import os
import time
import uuid

from ..config import AppSettings, load_settings
from ..connections.telegram import TelegramClient, telegram_problem
from ..rules.business import StaticRule, StaticRuleParameters, _signal_side_ready
from ..rules.entry_filters import apply_buy_filters
from ..rules.protection import observe_arm_repeat, observe_protect_floor
from ..trading.durable import DurableJSONStore
from ..trading.market import VN_TZ
from ..trading.validation import MAX_DECISION_AGE, quote_is_fresh, timestamp_value
from .signal_volume import watchlist_message


STATUSES = {"NEW": "Mới", "FOLLOWING": "Đang theo dõi", "PAUSED": "Tạm ngừng", "CLOSED": "Đã EXIT"}
SIMULATION_CLOSE_KINDS = frozenset({"SL", "E"})
PROTECTION_KINDS = frozenset({"DYN", "ARM", "TP"})
WEEKLY_WATCHLIST_START = clock_time(8, 45)
DIGEST_SECONDS = 30 * 60
TELEGRAM_DIGEST_LIMIT = 3900  # Telegram text message limit is 4096 characters.


def digest_due_at(observed_at):
    return (int(observed_at // DIGEST_SECONDS) + 1) * DIGEST_SECONDS


def simulation_return_pct(record):
    try:
        entry = float(record["entry_price"])
        last = float(record["last_price"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if all(math.isfinite(price) and price > 0 for price in (entry, last)):
        result = (last / entry - 1) * 100
        return result if math.isfinite(result) else None
    return None


def identity(value):
    return hashlib.sha256(value.encode()).hexdigest()[:24]


def strategy_snapshot(settings):
    return {"rule_parameters": StaticRuleParameters.from_dict(settings.rule_parameters).to_dict(),
            "signal_mode": settings.signal_mode, "realtime_indicator_interval": settings.realtime_indicator_interval,
            "bot_sl_enabled": settings.bot_sl_enabled, "bot_em_modes": list(settings.bot_em_modes),
            "viking_signal": dict(settings.viking_signal)}


def viking_strategy(settings):
    """Apply the signal desk settings before creating a new signal snapshot."""
    params = settings.viking_signal
    return replace(settings, signal_mode="REALTIME", realtime_indicator_interval="TICK",
        bot_sl_enabled=True, bot_em_modes=["NORMAL", "IND_EXIT"], market_phase_override_enabled=True,
        market_phase_override="ACCUMULATION", market_phase_override_exposure_pct=100.0,
        rule_parameters={**settings.rule_parameters,
            "buy_ema_fast": params["ema_fast"], "buy_ema_slow": params["ema_slow"],
            "sell_ema_fast": params["e_ema_fast"], "sell_ema_slow": params["e_ema_slow"],
            "buy_signal_use_ema": True, "buy_signal_use_rsi": params["buy_rsi_enabled"],
            "buy_signal_require_ema_cross": True, "buy_signal_session_cross_enabled": True,
            "buy_ema_cross_mode": "VA", "buy_ema_va_lookback_enabled": True, "buy_ema_cross_sessions": 2,
            "buy_window_enabled": True, "buy_window_start": params["buy_start"],
            "buy_volume_enabled": False, "buy_confirmation_enabled": False, "whipsaw_enabled": False,
            "sell_signal_use_ema": True, "sell_signal_use_rsi": False, "sell_signal_require_ema_cross": False,
            "initial_sl_pct": -params["sl_pct"], "indicator_exit_policy": "AUTO",
            "indicator_exit_sell_pct": 100.0, "indicator_exit_sell_basis": "REMAINING",
            "indicator_exit_repeat_enabled": False,
            "normal_dynamic_enabled": True, "normal_retention_enabled": True,
            "normal_retention_pct": params["dynamic_retention_pct"],
            "normal_retention_until_pct": params["arm_pct"], "normal_arm_pct": params["arm_pct"],
            "normal_giveback_pct": params["protect_step_pct"], "dynamic_repeat_enabled": True})


class SignalTrackingStore:
    def __init__(self, root):
        self.store = DurableJSONStore(root / "signal_tracking.json", default={
            "version": 1, "scan_enabled": False, "signals": {}, "seen": {}, "levels": {}, "outbox": {}})
        self.database = self.store.database

    def read(self):
        return self.store.read_snapshot()

    def records(self, snapshot=None):
        raw = self.read() if snapshot is None else snapshot
        return sorted(raw["signals"].values(), key=lambda row: row["entry_at"], reverse=True)

    def open_for(self, symbol):
        return next((row for row in self.records() if row["symbol"] == symbol and row["status"] != "CLOSED"), None)

    def symbols(self):
        return [row["symbol"] for row in self.records() if row["status"] != "CLOSED"]

    def set_enabled(self, value):
        with self.database:
            raw = self.read()
            raw["scan_enabled"] = bool(value)
            self.store.write(raw)

    def queue_weekly_watchlist(self, volume, *, now):
        local = datetime.fromtimestamp(now, VN_TZ)
        if (local.weekday() != 0 or local.time() < WEEKLY_WATCHLIST_START or not volume.get("session")
                or volume.get("checking") or not volume.get("checked")):
            return
        day = local.date().isoformat()
        key = f"VN100|{day}"
        with self.database:
            raw = self.read()
            if not raw["scan_enabled"] or key in raw["outbox"]:
                return
            raw["outbox"][key] = {"id": key, "signal_id": "", "kind": "VN100", "occurrence": day,
                "observed_at": now, "message": watchlist_message(volume), "retry_at": 0, "lease": "", "sent_at": 0}
            self.store.write(raw)

    def transition(self, ids, action, *, now=None):
        """Atomic and idempotent across the UI and market worker."""
        now = time.time() if now is None else now
        with self.database:
            raw = self.read()
            changed = set()
            for key in set(ids):
                row = raw["signals"].get(key)
                if not row or row["status"] == "CLOSED":
                    continue
                before = row["status"]
                if action == "FOLLOW" and before in {"NEW", "PAUSED"}:
                    row["status"] = "FOLLOWING"
                elif action == "PAUSE" and before == "FOLLOWING":
                    row["status"] = "PAUSED"
                elif action == "EXIT":
                    row.update(status="CLOSED", closed_at=now, close_reason="MANUAL")
                if before != row["status"]:
                    row["revision"] += 1
                    changed.add(key)
            if changed:
                for event in raw["outbox"].values():
                    if event["signal_id"] in changed and event["kind"] != "BUY" and not event.get("sent_at"):
                        event["retired"] = True
                self.store.write(raw)

    @staticmethod
    def enqueue(raw, row, kind, occurrence, now, *, pct=0, basis="REMAINING", terminal=False):
        key = identity(f"{row['id']}|{kind}|{occurrence}")
        if key not in raw["outbox"]:
            raw["outbox"][key] = {"id": key, "signal_id": row["id"], "kind": kind,
                "occurrence": occurrence, "observed_at": now, "price": row["last_price"],
                "pct": pct, "basis": basis, "retry_at": 0, "lease": "", "sent_at": 0}
        elif kind != "BUY" and row["status"] == "FOLLOWING":
            event = raw["outbox"][key]
            if event.get("retired") and not event.get("sent_at"):
                event.update(retired=False, observed_at=now, price=row["last_price"])
            elif not event.get("sent_at") and not event.get("lease"):
                event.update(observed_at=now, price=row["last_price"])
        if terminal and not raw["outbox"][key].get("sent_at"):
            # The completed simulation is immutable, even if a legacy alert
            # for the same occurrence had already been claimed.
            raw["outbox"][key].update(terminal=True, retired=False, observed_at=now, price=row["last_price"])
        return key

    @staticmethod
    def eligible(event, row, now):
        if event.get("retired") or event.get("sent_at"):
            return False
        if event["kind"] == "VN100":
            return event["occurrence"] == datetime.fromtimestamp(now, VN_TZ).date().isoformat()
        if not row or event["kind"] not in {"BUY", *SIMULATION_CLOSE_KINDS}:
            return False
        if row["status"] == "CLOSED":
            return bool(event.get("terminal") and event["kind"] in SIMULATION_CLOSE_KINDS
                        and row.get("close_reason") == event["kind"] and row.get("live_event") == event["id"]
                        and event["observed_at"] == row["closed_at"]
                        and datetime.fromtimestamp(event["observed_at"], VN_TZ).date()
                        == datetime.fromtimestamp(now, VN_TZ).date())
        if now - row.get("observed_at", 0) > MAX_DECISION_AGE:
            return False
        if event["kind"] == "BUY":
            return bool(row.get("buy_valid") and datetime.fromtimestamp(event["observed_at"], VN_TZ).date()
                        == datetime.fromtimestamp(now, VN_TZ).date())
        return (row["status"] == "FOLLOWING" and row.get("live_event") == event["id"]
                and (event["kind"] != "E" or row.get("exit_evidence_known", False)))

    def claim(self, *, now=None, destination=""):
        claims = self.claim_batch(now=now, destination=destination, digest=False)
        return claims[0] if claims else None

    @staticmethod
    def digest_eligible(event, row, now):
        """Digest recorded occurrences, not live trading recommendations."""
        if event.get("retired") or event.get("sent_at"):
            return False
        if datetime.fromtimestamp(event["observed_at"], VN_TZ).date() != datetime.fromtimestamp(now, VN_TZ).date():
            return False
        if event["kind"] == "BUY":
            return bool(row and row.get("entry_at") == event["observed_at"])
        if event["kind"] in SIMULATION_CLOSE_KINDS and not event.get("terminal"):
            return False
        return SignalTrackingStore.eligible(event, row, now)

    def claim_batch(self, *, now=None, destination="", digest=True):
        now = time.time() if now is None else now
        with self.database:
            raw = self.read()
            if not raw["scan_enabled"]:
                return []
            # Serialize senders, including two desktop processes/retries.
            if any(item.get("lease") and item["retry_at"] > now for item in raw["outbox"].values()):
                return []
            predicate = self.digest_eligible if digest else self.eligible
            eligible = [event for event in raw["outbox"].values() if event["retry_at"] <= now
                        and (not digest or digest_due_at(event["observed_at"]) <= now)
                        and predicate(event, raw["signals"].get(event["signal_id"]), now)]
            if not eligible:
                return []
            if not digest:
                selected = eligible[:1]
            else:
                eligible.sort(key=lambda event: event["observed_at"])
                due = digest_due_at(eligible[0]["observed_at"])
                window = takewhile(lambda event: event["observed_at"] < due, eligible)
                selected = digest_prefix(window, raw["signals"])
            lease = uuid.uuid4().hex
            claims = []
            for event in selected:
                row = raw["signals"].get(event["signal_id"])
                event.update(lease=lease, retry_at=now + 60, destination=destination)
                claims.append({**deepcopy(event), "record": deepcopy(row), "revision": row["revision"] if row else None,
                               "digest": digest})
            self.store.write(raw)
            return claims

    def valid_claim(self, claim, *, now=None):
        return bool(self.valid_claims([claim], now=now))

    def valid_claims(self, claims, *, now=None):
        now = time.time() if now is None else now
        raw = self.read()
        if not raw["scan_enabled"]:
            return []
        live = []
        for claim in claims:
            event = raw["outbox"].get(claim["id"])
            row = raw["signals"].get(claim["signal_id"])
            if not event or event.get("lease") != claim["lease"]:
                continue
            if claim.get("digest"):
                if self.digest_eligible(event, row, now):
                    live.append({**claim, "record": deepcopy(row)})
            elif (row["revision"] if row else None) == claim["revision"] and self.eligible(event, row, now):
                live.append(claim)
        return live

    def finish(self, claim, *, success, message_id=None, problem=None, now=None):
        self.finish_batch([claim], success=success, message_id=message_id, problem=problem, now=now)

    def finish_batch(self, claims, *, success, message_id=None, problem=None, now=None):
        if not claims:
            return
        now = time.time() if now is None else now
        with self.database:
            raw = self.read()
            changed = False
            for claim in claims:
                event = raw["outbox"].get(claim["id"])
                if not event or event.get("lease") != claim["lease"]:
                    continue
                changed = True
                event["lease"] = ""
                if success:
                    event.update(sent_at=now, message_id=message_id, problem=None)
                else:
                    event.update(retry_at=now + 30, problem=problem)
            if changed:
                self.store.write(raw)


class SignalEngine:
    def __init__(self, store, rule_state):
        self.store, self.rule_state = store, rule_state

    def settings_for(self, symbol, settings, *, open_signals=None):
        row = self.store.open_for(symbol) if open_signals is None else open_signals.get(symbol)
        if not row:
            return settings
        return AppSettings.from_dict({**settings.to_dict(), **row["strategy"]})

    def process(self, context, settings, tick, *, now=None, working_dates=None):
        now = time.time() if now is None else now
        symbol = str(context.get("symbol", "")).upper()
        # Quotes, timestamps and session validation are independent of the UI heartbeat.
        if (context.get("market_phase") not in {"ATO", "OPEN", "ATC"}
                or not quote_is_fresh(tick, symbol, now=now) or tick.get("price_frozen")):
            return None
        try:
            price = float(tick.get("price", 0))
        except (ValueError, TypeError, OverflowError):
            return None
        if not math.isfinite(price) or price <= 0:
            return None
        observed = timestamp_value(context.get("observation_time"))
        if observed and not -2 <= now - observed <= MAX_DECISION_AGE:
            return None
        with self.store.database:
            raw = self.store.read()
            enabled = raw["scan_enabled"]
            row = next((r for r in raw["signals"].values() if r["symbol"] == symbol and r["status"] != "CLOSED"), None)
            if row and now < row["observed_at"]:
                return None
            effective = AppSettings.from_dict({**settings.to_dict(), **row["strategy"]}) if row else settings
            if context.get("_signal_strategy") and context["_signal_strategy"] != strategy_snapshot(effective):
                return None  # FOLLOW/EXIT or config changed while indicators were being calculated.
            rule = StaticRule(StaticRuleParameters.from_dict(effective.rule_parameters))
            entry = rule.evaluate(context, {}, signal_only=True)
            state, entry = apply_buy_filters(rule, entry, context, {},
                self.rule_state.buy_confirmation(symbol, "SIGNAL"), observed_at=datetime.fromtimestamp(now, VN_TZ),
                exchange=context.get("exchange", ""), working_dates=working_dates,
                holidays=effective.trading_holidays, signal_only=True)
            self.rule_state.save_buy_confirmation(symbol, "SIGNAL", state)
            buy = entry.action == "BUY"
            level = raw["levels"].get(symbol, {"valid": False, "number": 0})
            level_changed = False
            if buy and not level["valid"]:
                level["number"] += 1
            # Unknown indicators cannot manufacture a new edge after a data gap.
            known = _signal_side_ready(entry.details.get("indicators"), context.get("previous_indicators"),
                side="buy", use_ema=rule.params.buy_signal_use_ema, use_rsi=rule.params.buy_signal_use_rsi,
                require_cross=False)
            if (buy or known) and level["valid"] != buy:
                level["valid"] = buy
                raw["levels"][symbol] = level
                level_changed = True
            if enabled and buy and not row and context.get("entry_allowed", True):
                cross = entry.details.get("ema_cross") or {}
                occurrence = str(cross.get("cross_id") or f"LEVEL|{level['number']}")
                key = identity(f"{symbol}|{occurrence}")
                if key not in raw["seen"]:
                    price = float(tick["price"])
                    row = {"id": key, "symbol": symbol, "entry_at": now, "entry_price": price,
                        "last_price": price, "peak_price": price, "observed_at": now, "status": "NEW",
                        "revision": 1, "strategy": strategy_snapshot(effective), "metrics": {},
                        "reported": {}, "buy_valid": True, "last_exit": "", "live_event": ""}
                    raw["signals"][key] = row
                    raw["seen"][key] = now
                    self.store.enqueue(raw, row, "BUY", occurrence, now)
            if row:
                price = float(tick["price"])
                row.update(last_price=price, peak_price=max(row["peak_price"], price), observed_at=now, buy_valid=buy)
                marks = row["metrics"]
                marks.update(avg_price=row["entry_price"], current_price=price,
                    peak_profit_pct=(row["peak_price"] / row["entry_price"] - 1) * 100,
                    sl_enabled=effective.bot_sl_enabled, em_modes=list(effective.bot_em_modes),
                    reported_tp=bool(row["reported"].get("TP")),
                    reported_e_episode=row["reported"].get("E", 0), trade_id=row["id"])
                observe_arm_repeat(marks, price=price, entry=row["entry_price"], arm_pct=rule.params.normal_arm_pct)
                decision = rule.evaluate({**context, "signal_position": marks}, {}, signal_only=True)
                details = decision.details
                row["preview"] = {"entry": deepcopy(entry.details), "exit": deepcopy(details),
                                  "exit_reason": decision.reason, "exit_event": decision.event}
                if "indicator_exit_state" in details:
                    marks["indicator_exit_state"] = details["indicator_exit_state"]
                if details.get("normal_should_arm"):
                    marks["normal_armed"] = True
                observe_protect_floor(marks, details.get("normal_trigger_price", 0),
                    stage=details.get("protection_stage", "ARM"), retention_pct=details.get("normal_retention_pct"))
                for name in ("normal_retention_pct", "normal_trail_basis"):
                    if name in details:
                        marks[name] = details[name]
                kind = {"STOP_LOSS": "SL", "TAKE_PROFIT": "TP", "INDICATOR_EXIT": "E",
                        "INDICATOR_EXIT_ALERT": "E", "PROTECT_ALERT": details.get("protection_stage", "ARM")}.get(decision.event)
                if not kind and decision.event == "PRICE_PROTECTION":
                    kind = details.get("protection_stage", "ARM")
                if (kind != "SL" and details.get("indicator_exit_condition_known") is True
                        and details.get("indicator_exit_active")):
                    # An older open signal may have already reported this EMA
                    # episode before simulations began to close automatically.
                    kind = "E"
                known_exit = details.get("indicator_exit_condition_known") is not False
                row["exit_evidence_known"] = known_exit
                previous_live = row.get("live_event", "")
                row["live_event"] = ""
                if kind:
                    terminal = enabled and kind in SIMULATION_CLOSE_KINDS
                    occurrence = (str(details.get("indicator_exit_episode", 0)) if kind == "E" else
                                  str(details.get("normal_event_count", 0) + 1) if kind in {"ARM", "DYN"} else "1")
                    event_id = identity(f"{row['id']}|{kind}|{occurrence}")
                    if terminal and row["status"] == "FOLLOWING":
                        event_id = self.store.enqueue(raw, row, kind, occurrence, now,
                            pct=details.get("sell_share_pct", details.get("indicator_exit_sell_pct", 100)),
                            basis=details.get("sell_basis", details.get("indicator_exit_sell_basis", "REMAINING")),
                            terminal=terminal)
                        row["reported"][kind] = int(occurrence)
                    if enabled and (kind in {"DYN", "ARM"} or (kind == "TP" and row["status"] == "FOLLOWING")):
                        row["last_exit"] = kind
                        row["reported"][kind] = int(occurrence)
                        row.setdefault("protection_history", []).append({"id": event_id, "kind": kind,
                            "occurrence": occurrence, "observed_at": now, "price": price,
                            "pct": details.get("sell_share_pct", details.get("take_profit_sell_pct", 100))})
                        if kind in {"ARM", "DYN"}:
                            prefix = "normal" if kind == "ARM" else "dynamic"
                            marks.update({prefix + "_alert_count": int(occurrence),
                                prefix + "_last_alert_price": price,
                                prefix + "_last_alert_peak_pct": details.get("normal_trigger_peak_pct", 0),
                                prefix + "_last_trigger_level": details.get("normal_trigger_price", 0),
                                prefix + "_repeat_rearmed": False})
                            if kind == "ARM":
                                marks["normal_alert_repeat_peak_price"] = 0.0
                    row["live_event"] = event_id
                    if terminal:
                        row.update(status="CLOSED", closed_at=now, close_reason=kind, last_exit=kind,
                                   buy_valid=False, revision=row["revision"] + 1)
                elif previous_live:
                    old_event = raw["outbox"].get(previous_live)
                    if old_event and old_event["kind"] == "E" and details.get("indicator_exit_active"):
                        row["live_event"] = previous_live
                        if enabled and row["status"] == "FOLLOWING" and known_exit and old_event.get("retired") and not old_event.get("sent_at"):
                            old_event.update(retired=False, observed_at=now, price=price)
                        elif enabled and row["status"] == "FOLLOWING" and known_exit and not old_event.get("sent_at") and not old_event.get("lease"):
                            old_event.update(observed_at=now, price=price)
            if row or level_changed:
                self.store.store.write(raw)
            return entry


DIGEST_LABELS = {"BUY": "VÀO (BUY)", "EXIT": "THOÁT (EXIT)"}
BUY_DIGEST_STATES = ("Đã EXIT", "Hết điều kiện", "Đã ghi nhận")


def digest_header(observed_at):
    due = digest_due_at(observed_at)
    start = datetime.fromtimestamp(due - DIGEST_SECONDS, VN_TZ)
    end = datetime.fromtimestamp(due, VN_TZ)
    return f"VIKING · TÍN HIỆU THAM CHIẾU\n{start:%d/%m/%Y %H:%M}–{end:%H:%M}"


def digest_line(event, row, *, reserve=False):
    kind = event["kind"]
    if kind == "VN100":
        return kind, event["message"]
    stamp = datetime.fromtimestamp(event["observed_at"], VN_TZ).strftime("%H:%M")
    if kind == "BUY":
        closed, invalid, recorded = BUY_DIGEST_STATES
        if reserve:
            state = max(BUY_DIGEST_STATES, key=len)
        elif row["status"] == "CLOSED":
            state = closed
        else:
            state = recorded if row.get("buy_valid") else invalid
        return kind, f"{row['symbol']} · {row['entry_price'] * 1000:,.0f}đ · {stamp} · {state}"
    pnl = simulation_return_pct(row)
    result = f" · {pnl:+.2f}%" if pnl is not None else ""
    return "EXIT", f"{row['symbol']} · {kind} · {event['price'] * 1000:,.0f}đ{result} · {stamp}"


def digest_prefix(events, signals):
    length = 0
    counts = dict.fromkeys(DIGEST_LABELS, 0)
    selected = []
    for event in events:
        if not selected:
            length = len(digest_header(event["observed_at"]))
        group, line = digest_line(event, signals.get(event["signal_id"]), reserve=True)
        length += 1 + len(line)
        if group == "VN100":
            length += 1
        else:
            count = counts[group]
            if count == 0:
                length += len(f"\n\n{DIGEST_LABELS[group]} · 1 mã")
            else:
                length += len(str(count + 1)) - len(str(count))
            counts[group] += 1
        if selected and length > TELEGRAM_DIGEST_LIMIT:
            break
        selected.append(event)
    return selected


def digest_message(claims):
    sections = {"BUY": [], "EXIT": [], "VN100": []}
    for claim in claims:
        group, line = digest_line(claim, claim["record"])
        sections[group].append(line)
    parts = [digest_header(claims[0]["observed_at"])]
    for key, label in DIGEST_LABELS.items():
        if lines := sections[key]:
            parts.append("\n".join([f"{label} · {len(lines)} mã", *lines]))
    return "\n\n".join([*parts, *sections["VN100"]])


def deliver_signal(store, client, destination, *, now=None):
    claims = store.claim_batch(now=now, destination=destination)
    if not claims:
        return False
    live = store.valid_claims(claims, now=now)
    live_ids = {claim["id"] for claim in live}
    store.finish_batch([claim for claim in claims if claim["id"] not in live_ids], success=False, now=now)
    if not live:
        return False
    try:
        message = digest_message(live)
        result = client.send_message(destination, message)
    except Exception as exc:
        store.finish_batch(live, success=False, problem=telegram_problem(exc), now=now)
        raise
    message_id = result.get("message_id") if isinstance(result, dict) else None
    store.finish_batch(live, success=True, message_id=message_id, now=now)
    return True


def run_signal_delivery(store, account_id, stop, logger, connections_changed):
    """Drain the signal outbox independently of the desktop and market requests."""
    client = None
    try:
        while not stop.is_set() and not connections_changed():
            try:
                snapshot = store.read()
                now = time.time()
                if snapshot["scan_enabled"] and any(
                    event["retry_at"] <= now
                    and digest_due_at(event["observed_at"]) <= now
                    and store.digest_eligible(event, snapshot["signals"].get(event["signal_id"]), now)
                    for event in snapshot["outbox"].values()
                ):
                    settings = load_settings(account_id)
                    token = os.getenv(settings.telegram_token_env, "").strip()
                    if settings.telegram_enabled and token and settings.telegram_chat_id:
                        if client is None or client.token != token:
                            if client is not None:
                                client.session.close()
                            client = TelegramClient(token)
                        if (not stop.is_set() and not connections_changed()
                                and deliver_signal(store, client, settings.telegram_chat_id)):
                            continue
            except Exception as exc:
                # Transport exception messages can echo the bot token.
                logger.warning("Signal Telegram retry pending: %s", type(exc).__name__)
            stop.wait(0.75)
    finally:
        if client is not None:
            client.session.close()
