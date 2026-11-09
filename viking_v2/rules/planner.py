from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from functools import wraps
import uuid
import time
from typing import Any

from ..models import OrderIntent, StrategyDecision
from ..trading.orders import OrderQueue
from ..trading.portfolio import size_buy_order, sell_quantity_for_fraction
from .protection import sale_quantity, exit_priority
from ..trading.state import TradeStateStore
from ..trading.market import VN_TZ, in_buy_window, parse_clock_minute
from .state import RuleStateStore
from ..trading.validation import quote_is_fresh


@dataclass(slots=True)
class PlanResult:
    intent: OrderIntent | None
    reason: str


def _atomic_plan(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        # Claims, replacement cancellations and the new intent either all
        # commit or all roll back. No broker I/O occurs in the planner.
        with self.queue.store.database:
            return method(self, *args, **kwargs)
    return wrapped


class StrategyOrderPlanner:
    """Translate an approved rule decision into one persistent order intent."""

    def __init__(self, queue: OrderQueue, trades: TradeStateStore, rule_state: RuleStateStore):
        self.queue = queue
        self.trades = trades
        self.rule_state = rule_state
        if not (queue.store.database is trades.store.database is rule_state.store.database):
            raise ValueError("Planner stores must share the same account database")

    @_atomic_plan
    def plan(
        self,
        decision: StrategyDecision,
        *,
        execution_mode: str,
        execution_style: str,
        tick: dict[str, Any],
        portfolio: dict[str, Any],
        candle_key: str,
        allow_ato: bool = False,
        allow_atc: bool = False,
        bot_sl_enabled: bool = True,
        bot_em_modes: list[str] | None = None,
        sell_wait_policy: str = "RECHECK",
    ) -> PlanResult:
        if decision.action == "WAIT":
            return PlanResult(None, decision.reason)
        symbol = decision.symbol
        style = str(execution_style or "MARKET").upper()
        side = "BUY" if decision.action == "BUY" else "SELL"
        replace_sell_ids: list[str] = []
        price_key = "ask" if side == "BUY" else "bid"
        price = float(tick.get(price_key, tick.get("price", 0.0)) or 0.0)
        if price <= 0 or not quote_is_fresh(tick, symbol, require_timestamp=False):
            return PlanResult(None, "NO_LIVE_EXECUTION_PRICE")
        signal_price = price

        if side == "BUY":
            window = decision.details.get("buy_window") or {}
            if window:
                now = datetime.now(VN_TZ)
                if window.get("date") != now.date().isoformat() or not in_buy_window(
                    now, window["start"], window["end"],
                ):
                    return PlanResult(None, "BUY_WINDOW_EXPIRED")
            if self.queue.find_active(symbol, side="BUY", execution_mode=execution_mode):
                return PlanResult(None, "BUY_ALREADY_PENDING")
            checks = (
                decision.details.get("entry_checks")
                if isinstance(decision.details, dict)
                and isinstance(decision.details.get("entry_checks"), dict)
                else {}
            )
            if not checks.get("entry_orders_available", True):
                return PlanResult(None, "MAX_SYMBOL_ORDERS")
            if style != "LO_LOCAL" and (
                checks.get("priority_capital_enabled") or float(checks.get("buy_budget_price", 0.0) or 0.0) > 0
            ):
                price = max(price, float(checks.get("buy_budget_price", 0.0) or 0.0))
                if float(checks.get("buy_budget_price", 0.0) or 0.0) <= 0:
                    return PlanResult(None, "NO_PRIORITY_PRICE_BOUND")
            available_cash = float(
                portfolio.get("available_cash", checks.get("available_cash", 0.0)) or 0.0
            )
            nav = float(portfolio.get("nav", checks.get("nav", 0.0)) or 0.0)
            minimum_room = portfolio.get(
                "minimum_order_room", checks.get("minimum_order_room")
            )
            if minimum_room is None:
                minimum_room = nav
            if checks.get("priority_capital_enabled"):
                minimum_room = min(float(minimum_room), float(portfolio.get("order_budget", 0.0) or 0.0))
            sizing = size_buy_order(
                budget_vnd=float(portfolio.get("order_budget", 0.0) or 0.0),
                price_board=price,
                available_cash=available_cash,
                nav=nav,
                force_min_lot_enabled=bool(checks.get("force_min_lot_enabled", False)),
                minimum_order_room_vnd=float(minimum_room or 0.0),
                buy_fee_rate=float(
                    portfolio.get("buy_fee_rate", checks.get("buy_fee_rate", 0.0)) or 0.0
                ),
            )
            quantity = sizing.quantity
            if quantity <= 0:
                return PlanResult(None, sizing.reason)
            session_cross = decision.details.get("ema_cross") or {}
            alerted_id = (
                decision.details.get("telegram_signal_id", "")
                if isinstance(decision.details, dict)
                else ""
            )
            trade_id = str(alerted_id if alerted_id and not self.trades.get(alerted_id) else uuid.uuid4().hex)
        else:
            trade_id = str(portfolio.get("trade_id", "") or "")
            remaining = max(0, int(portfolio.get("position_quantity", 0) or 0))
            position = portfolio.get("position") or {}
            cycle = self.trades.get(trade_id) if trade_id else None
            if cycle:
                if cycle.symbol != symbol or cycle.execution_mode != str(execution_mode).upper():
                    return PlanResult(None, "SELL_POSITION_MISMATCH")
                remaining = min(remaining, cycle.open_quantity)
                position = {**position, "entry_quantity": cycle.entry_quantity}
                if decision.event == "TAKE_PROFIT" and "TAKE_PROFIT" in cycle.exit_events:
                    return PlanResult(None, "TP_ALREADY_FILLED")
            if decision.event == "INDICATOR_EXIT" and trade_id:
                episode = int(decision.details.get("indicator_exit_episode", 0) or 0)
                e_state = self.rule_state.position_metrics(symbol, trade_id).get("indicator_exit_state") or {}
                if episode and (episode < int(e_state.get("episode", 0) or 0)
                                or (episode == e_state.get("episode") and not e_state.get("active"))):
                    return PlanResult(None, "E_CONDITION_EXPIRED")
                if episode and int(e_state.get("filled_episode", 0) or 0) >= episode:
                    return PlanResult(None, "E_SIGNAL_ALREADY_FILLED")
                if (decision.details.get("indicator_exit_repeat_enabled") is False
                        and int(e_state.get("filled_episode", 0) or 0) > 0):
                    return PlanResult(None, "E_REPEAT_DISABLED")
                if decision.details.get("indicator_exit_state"):
                    self.rule_state.save_indicator_exit_state(symbol, trade_id, decision.details["indicator_exit_state"])
            quantity = sale_quantity(
                remaining, int(position.get("entry_quantity", remaining) or remaining),
                float(decision.quantity_fraction or 1.0), decision.details.get("sell_basis", "REMAINING"),
            )
            if quantity <= 0:
                return PlanResult(None, "ODD_LOT_REMAINDER")
            active_sell = [
                item
                for item in self.queue.find_active(symbol, side="SELL", execution_mode=execution_mode)
                if not trade_id or not item.trade_id or item.trade_id == trade_id
            ]
            if active_sell:
                requested_reason = str(decision.event or decision.reason or "").upper()
                requested_priority = exit_priority(requested_reason, float(decision.quantity_fraction or 1.0))
                broker_reserved = 0
                for existing in active_sell:
                    if trade_id and not existing.trade_id:
                        return PlanResult(None, "SELL_ALREADY_PENDING")
                    allocation = existing.details.get("exit_allocation") or {}
                    existing_fraction = float(allocation.get("requested_pct", existing.details.get("sell_share_pct", 100))) / 100
                    existing_priority = exit_priority(existing.reason, existing_fraction)
                    if (
                        (requested_priority > existing_priority or (
                            existing.reason == "TAKE_PROFIT" and existing.sell_wait_policy == "RECHECK"
                            and decision.details.get("take_profit_active") is False))
                        and existing.status.upper() in {"PENDING", "WAITING_TOKEN", "WAITING_SETTLEMENT"}
                    ):
                        replace_sell_ids.append(existing.id)
                        continue
                    if (
                        requested_priority > existing_priority
                        and existing.status.upper() in {"WORKING", "PARTIAL"}
                    ):
                        # Keep the accepted order. A stronger exit only needs
                        # the shares it does not already cover.
                        broker_reserved += existing.remaining_quantity
                        continue
                    return PlanResult(None, "SELL_ALREADY_PENDING")
                if broker_reserved:
                    target = remaining if float(decision.quantity_fraction or 1.0) >= 1 else quantity
                    quantity = sell_quantity_for_fraction(max(0, target - broker_reserved), 1.0)
                if quantity <= 0:
                    return PlanResult(None, "SELL_ALREADY_PENDING")
            if (decision.event == "INDICATOR_EXIT" and decision.details.get("indicator_exit_episode")
                    and float(decision.quantity_fraction or 1.0) < 1):
                candle_key = f"{trade_id}|E|{decision.details['indicator_exit_episode']}"
            if (
                decision.event == "INDICATOR_EXIT"
                and not self.rule_state.claim_signal(
                    symbol, "SELL", candle_key, stream=execution_mode,
                )
            ):
                return PlanResult(None, "SELL_SIGNAL_ALREADY_PROCESSED")

        local_limit = style == "LO_LOCAL"
        reason = decision.event or decision.reason
        triggered = decision.details.get("triggered_events") if isinstance(decision.details, dict) else None
        if isinstance(triggered, list) and triggered:
            reason = "+".join(str(value) for value in triggered)
        intent = OrderIntent.create(
            symbol,
            side,
            quantity,
            "LO" if local_limit else "MARKET",
            limit_price=price if local_limit else 0.0,
            execution_mode="REAL" if str(execution_mode).upper() == "REAL" else "PAPER",
            source="EM" if decision.scope == "POSITION_MANAGEMENT" else "BOT",
            trade_id=trade_id,
            action="OPEN" if side == "BUY" else "CLOSE",
            reason=reason,
            wait_for_trigger=local_limit,
            allow_ato=bool(allow_ato and not local_limit),
            allow_atc=bool(allow_atc and not local_limit),
            em_modes=list(bot_em_modes or []) if side == "BUY" else [],
            sl_enabled=bool(bot_sl_enabled) if side == "BUY" else True,
            sell_wait_policy=sell_wait_policy if side == "SELL" else "KEEP",
            signal=decision.signal,
            candle_key=candle_key,
            entry_market_state=decision.market_state if side == "BUY" else "UNKNOWN",
            entry_exposure=(
                float(decision.details.get("exposure", 0.0) or 0.0)
                if side == "BUY" and isinstance(decision.details, dict) else 0.0
            ),
            entry_budget=(
                float(portfolio.get("order_budget", 0.0) or 0.0)
                if side == "BUY" else 0.0
            ),
            details=(
                {
                    key: decision.details.get(key)
                    for key in (
                        "normal_policy", "arm_policy", "dynamic_policy", "normal_atr_value", "normal_dynamic_enabled", "normal_repeat_enabled",
                        "market_data_policy", "price_history_repaired_at",
                        "normal_arm_pct", "normal_giveback_pct", "normal_atr_pct",
                        "normal_activation_mfe_pct", "normal_atr_activation_multiplier",
                        "normal_atr_multiplier", "normal_retention_pct",
                        "normal_retention_until_pct", "normal_atr_activation_enabled",
                        "normal_atr_trail_enabled", "normal_retention_enabled",
                        "normal_retention_until_enabled", "sell_share_pct",
                        "normal_mfe_pct", "normal_peak_price", "normal_effective_trail_pct",
                        "normal_trigger_price", "normal_protected_profit_pct",
                        "normal_repeat_step_pct", "normal_next_trigger_price",
                        "normal_repeat_round", "normal_repeat_below_arm_enabled", "normal_repeat_arm_pct", "normal_trail_basis",
                        "normal_trigger_peak_pct", "normal_rearm_after_pct",
                        "protection_stage", "sell_basis", "current_price",
                        "indicator_exit_policy",
                        "indicator_exit_sell_pct", "indicator_exit_episode", "indicator_exit_state",
                        "indicator_exit_sell_basis", "indicator_exit_repeat_enabled",
                        "indicator_exit_recovered", "indicator_exit_observation",
                        "take_profit_active", "take_profit_sell_pct", "tp_mode", "tp_value",
                    )
                    if key in decision.details
                }
                if side == "SELL" and isinstance(decision.details, dict) else {}
            ),
        )
        active = self.trades.get(trade_id) if trade_id else None
        if active:
            intent.loan_package_id, intent.deal_id = active.loan_package_id, active.deal_id
        if side == "SELL":
            intent.details["exit_allocation"] = {
                "requested_pct": float(decision.quantity_fraction or 1.0) * 100,
                "basis": decision.details.get("sell_basis", "REMAINING"),
                "held_quantity": remaining,
                "entry_quantity": int(position.get("entry_quantity", remaining) or remaining),
                "sold_quantity": active.sold_quantity if active else None,
                "reserved_quantity": broker_reserved if active_sell else 0,
                "entry_order_ids": list(active.entry_order_ids) if active else [],
                "entry_price": active.avg_entry_price if active else position.get("avg_price"),
            }
        # Reporting evidence belongs to this accepted order, not a later UI tick
        # or the operator's current indicator settings.
        intent.details["signal_price"] = signal_price
        marks = decision.details.get("indicators") or {}
        prefix = "buy" if side == "BUY" else "sell"
        checks = (decision.details.get("entry_checks") or {}) if side == "BUY" else decision.details
        flag_prefix = "buy_signal_use_" if side == "BUY" else "indicator_exit_use_"
        intent.details["order_signal"] = {
            "ema_enabled": checks.get(flag_prefix + "ema"),
            "rsi_enabled": checks.get(flag_prefix + "rsi"),
            "indicators": {key: marks[key] for key in (
                f"{prefix}_ema_fast_period", f"{prefix}_ema_slow_period",
                f"{prefix}_ema_fast", f"{prefix}_ema_slow", "rsi_period", "rsi", "rsi_previous",
            ) if key in marks},
        }
        if side == "BUY":
            # An unsent request is short lived; only an accounted fill consumes EMA.
            if decision.details.get("ema_cross_override"):
                intent.details["ema_cross_override"] = True
            intent.expires_at = min(intent.expires_at, time.time() + 30.0)
            intent.details["reservation_price"] = price
            for key in ("atr14_daily_value", "atr14_daily_pct", "atr14_daily_asof"):
                if key in decision.details:
                    intent.details[key] = decision.details[key]
            if session_cross.get("session"):
                intent.details["session_ema_cross"] = dict(session_cross)
        if side == "BUY" and window:
            intent.buy_window_start = window["start"]
            intent.buy_window_end = window["end"]
            intent.buy_window_date = window["date"]
            end_minute = parse_clock_minute(window["end"])
            deadline = datetime.fromisoformat(window["date"]).replace(
                hour=end_minute // 60, minute=end_minute % 60, tzinfo=VN_TZ,
            ).timestamp()
            intent.expires_at = min(intent.expires_at, deadline)
        # A rejected/duplicate decision above must leave the old exit intact.
        # Only cancel it once a replacement intent can commit with it.
        for existing_id in replace_sell_ids:
            if not self.queue.cancel_local(existing_id):
                raise RuntimeError("Exit changed before its replacement could be persisted")
        if side == "BUY":
            if session_cross.get("session"):
                self.rule_state.remember_session_buy_attempts(self.queue.list_all())
            claimed = (self.rule_state.claim_session_buy_attempt(symbol, execution_mode, session_cross.get("cross_id", ""), intent.id)
                       if session_cross.get("session") else self.rule_state.claim_signal(
                           symbol, "BUY", candle_key, stream=execution_mode))
            if not claimed:
                return PlanResult(None, "BUY_SIGNAL_ALREADY_PROCESSED")
        self.queue.add(intent)
        return PlanResult(intent, "PLANNED")
