from __future__ import annotations

import time
import uuid
import hashlib
import json
import math
from copy import deepcopy
from dataclasses import asdict
from dataclasses import replace
from datetime import datetime
from typing import Callable
from typing import Any

from ..connections.dnse.client import DNSEClient, BrokerSnapshotError
from .. import config
from ..connections.dnse.paper import PaperBroker
from .market import VN_TZ, market_phase
from ..models import BrokerOrderResult, OrderIntent, TradeCycle
from .orders import OrderQueue
from .portfolio import (
    available_to_sell,
    board_price,
    account_price,
    position_quantity,
    round_lot_down,
    validate_quantity,
)
from ..storage import CSVOrderJournal, JSONLineJournal
from .state import TradeStateStore
from .orders import FINAL_STATUSES
from ..rules.protection import PROTECTION_EVENTS, sale_quantity, protection_stages, exit_priority
from .validation import quote_is_fresh
from .portfolio import cash_from_balance
from ..rules.state import RuleStateStore
from .buy_watch import managed_buy, submitted_day, zero_fill_candidate, watch_armable


class ExecutionService:
    def __init__(
        self,
        real: DNSEClient,
        paper: PaperBroker,
        queue: OrderQueue,
        journal: JSONLineJournal,
        quote_provider: Callable[[str], dict[str, Any] | None] | None = None,
        trade_state: TradeStateStore | None = None,
        rule_state: RuleStateStore | None = None,
        sell_decision_provider: Callable[[str, str], Any | None] | None = None,
        trade_event_callback: Callable[[str, TradeCycle, OrderIntent], None] | None = None,
        manual_sell_pause_seconds_provider: Callable[[], float] | None = None,
        bot_buy_allowed_provider: Callable[[str], bool] | None = None,
        bot_entry_guard: Callable[[OrderIntent, dict[str, Any]], str] | None = None,
        manual_buy_guard: Callable[[OrderIntent, dict[str, Any]], str] | None = None,
        protection_policy_provider: Callable[[str], str] | None = None,
        bot_trade_allowed_provider: Callable[[str], bool] | None = None,
        protection_history_allowed_provider: Callable[[OrderIntent], bool] | None = None,
        working_dates_provider: Callable[[], list[str]] | None = None,
        bot_orders_allowed_provider: Callable[[str], bool] | None = None,
        ema_cross_override_provider: Callable[[str, str], bool | str] | None = None,
        ema_cross_override_reset: Callable[[OrderIntent], None] | None = None,
    ):
        self.real = real
        self.paper = paper
        self.queue = queue
        self.journal = journal
        self.csv_journal = CSVOrderJournal(journal.path.with_name("order_history.csv"))
        self.quote_provider = quote_provider
        self.trade_state = trade_state
        # Queue housekeeping needs the same durable parent to retain completed
        # SELL child rows across days; final orders still cannot be claimed.
        self.queue.trade_state = trade_state
        self.rule_state = rule_state
        self.sell_decision_provider = sell_decision_provider
        self.trade_event_callback = trade_event_callback
        self.manual_sell_pause_seconds_provider = manual_sell_pause_seconds_provider
        self.bot_buy_allowed_provider = bot_buy_allowed_provider
        self.bot_entry_guard = bot_entry_guard
        self.manual_buy_guard = manual_buy_guard
        self.protection_policy_provider = protection_policy_provider
        self.bot_trade_allowed_provider = bot_trade_allowed_provider
        self.protection_history_allowed_provider = protection_history_allowed_provider
        self.working_dates_provider = working_dates_provider
        self.bot_orders_allowed_provider = bot_orders_allowed_provider
        self.ema_cross_override_provider = ema_cross_override_provider
        self.ema_cross_override_reset = ema_cross_override_reset
        self.database = queue.store.database
        self._blocked_rechecks: set[str] = set()
        self._deferred_events: list[tuple[str, TradeCycle, OrderIntent]] | None = None
        self.stopping = False
        self.recover_results()

    def recover_results(self) -> None:
        for key, payload in self.database.pending_results():
            self._apply_submission(key, payload)
        if self.rule_state:
            orders = self.queue.list_all()
            self.rule_state.remember_session_buy_attempts(orders)
            self.rule_state.release_unfilled_session_claims(orders)
        self.flush_events()

    @staticmethod
    def validate_order_binding(intent: OrderIntent, row: dict[str, Any]) -> str:
        """Validate an operator-selected ID; never guess an ID automatically."""
        from .validation import timestamp_value
        broker_id = str(row.get("orderId", row.get("id", "")) or "")
        if intent.execution_mode != "REAL" or intent.status not in {"UNKNOWN", "SENDING", "REPLACE_PENDING"}:
            raise ValueError("Lệnh local không thuộc trạng thái cần liên kết DNSE")
        if not broker_id or str(row.get("symbol", "")).upper() != intent.symbol:
            raise ValueError("Broker ID/mã không khớp")
        if str(row.get("side", "")).upper() not in ({"NB", "BUY"} if intent.side == "BUY" else {"NS", "SELL"}):
            raise ValueError("Chiều BUY/SELL không khớp")
        if intent.loan_package_id and str(row.get("loanPackageId", "")) != intent.loan_package_id:
            raise ValueError("Gói giao dịch không khớp")
        expected = int((intent.details.get("requested_replace") or {}).get("broker_quantity", intent.working_quantity or intent.remaining_quantity or intent.quantity))
        if int(row.get("quantity", 0) or 0) != expected:
            raise ValueError("Khối lượng lệnh DNSE không khớp yêu cầu")
        if row.get("remark") and intent.request_tag and row["remark"] != intent.request_tag:
            raise ValueError("Định danh yêu cầu không khớp")
        created = timestamp_value(row.get("createdDate", row.get("createdAt")))
        if not created or created < (intent.handed_off_at or intent.created_at)-5:
            raise ValueError("Lệnh DNSE không có thời điểm tạo phù hợp")
        return broker_id

    def bind_confirmed_order(self, intent_id: str, row: dict[str, Any]) -> OrderIntent | None:
        with self.database:
            intent = self.queue.get(intent_id)
            if not intent:
                raise ValueError("Không tìm thấy lệnh local")
            broker_id = self.validate_order_binding(intent, row)
            self.database.bind_order(broker_id, intent.id)
            requested = intent.details.get("requested_replace") or {}
            if intent.status == "REPLACE_PENDING":
                self.queue.mark_broker_replaced(intent.id, quantity=int(requested["quantity"]), broker_quantity=int(requested["broker_quantity"]), limit_price=float(requested["price"]), broker_order_id=broker_id)
            else:
                self.queue._update(intent.id, broker_order_id=broker_id, status="UNKNOWN")
            key = "bound:" + intent.id + ":" + hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()
            payload = {"kind": "reconcile", "intent": intent.to_dict(), "broker": row}
            self.database.put_result(key, payload)
        return self._apply_broker_row(key, payload)

    def flush_events(self) -> None:
        for event in self.database.pending_events():
            try:
                self.journal.append(event)
                self.csv_journal.append_event(event)
                self.database.mark_exported(event["event_id"])
            except OSError:
                # The durable event remains pending; archive I/O must not stop
                # management or cause a broker order to be submitted again.
                break

    def _append_local_event(self, event: dict[str, Any]) -> None:
        event.setdefault("event_id", "local:" + hashlib.sha256(json.dumps(event, sort_keys=True).encode()).hexdigest())
        with self.database:
            self.database.add_event(event)
        if self._deferred_events is None:
            self.flush_events()

    def _apply_submission(self, key: str, payload: dict[str, Any]) -> OrderIntent | None:
        if payload.get("kind") == "reconcile":
            return self._apply_broker_row(key, payload)
        intent = OrderIntent.from_dict(payload["intent"])
        result = BrokerOrderResult(**payload["result"])
        submitted = int(payload["submitted"])
        notifications: list[tuple[str, TradeCycle, OrderIntent]] = []
        try:
            with self.database:
                if self.database.result_applied(key):
                    return self.queue.get(intent.id)
                if (payload.get("post_attempted") and intent.side == "BUY" and intent.source == "BOT"
                        and intent.details.get("ema_cross_override")):
                    cross = intent.details.get("ema_cross_override_cross")
                    if cross and self.rule_state:
                        self.rule_state.remember_session_buy_attempts([
                            replace(intent, details={**intent.details, "session_ema_cross": cross})])
                    if self.ema_cross_override_reset:
                        self.ema_cross_override_reset(intent)
                self._deferred_events = notifications
                self.database.bind_order(result.order_id, intent.id)
                raw = result.raw if isinstance(result.raw, dict) else {}
                body = raw.get("data") if isinstance(raw.get("data"), dict) else raw
                filled, _leaves = self.queue._fill_quantities(result, submitted)
                price = account_price(body, body.get("averagePrice", body.get("price", 0)))
                event_result = asdict(result)
                audit_body = {**body, "submitted_quantity": submitted, "fill_delta_quantity": 0}
                event_result["raw"] = ({**raw, "data": audit_body}
                                       if isinstance(raw.get("data"), dict) else audit_body)
                if filled and (not math.isfinite(price) or price <= 0):
                    # Broker acceptance is durable, but quantity accounting
                    # cannot advance before its executed price is known.
                    # UNKNOWN keeps the reservation and forbids another POST.
                    persisted = self.queue._update(
                        intent.id, status="UNKNOWN", broker_order_id=result.order_id,
                        working_quantity=submitted,
                        result="FILL_PRICE_UNAVAILABLE: chờ đối soát giá khớp",
                    )
                    # Preserve the observed response as evidence without
                    # exporting its costs before that fill is accounted for.
                    event_result.update(status="UNKNOWN", message="FILL_PRICE_UNAVAILABLE",
                                        raw={"broker_response": raw})
                else:
                    persisted = self.queue.finish(intent, result, submitted_quantity=submitted, keep_sell_remainder=intent.side == "SELL")
                    self._record_trade_fill(intent, result, submitted, mark_events=bool(persisted and persisted.filled_quantity > intent.filled_quantity))
                    if result.ok and filled:
                        fee, tax = self.queue._broker_costs({**body, "fillQuantity": filled})
                        accounted_body = {**body, "fee": fee, "tax": tax,
                            "submitted_quantity": submitted, "fill_delta_quantity": filled,
                            "fee_known": any(body.get(name) is not None for name in ("fee", "totalFee", "feeRate")),
                            "tax_known": any(body.get(name) is not None for name in ("tax", "taxRate"))}
                        event_result["raw"] = ({**raw, "data": accounted_body}
                                               if isinstance(raw.get("data"), dict) else accounted_body)
                persisted = self.queue.get(intent.id) or persisted
                self.database.add_event({"event_id": key, "ts": time.time(), "intent": (persisted or intent).to_dict(), "queue_status": persisted.status if persisted else "", "result": event_result})
                self.database.mark_applied(key)
        finally:
            self._deferred_events = None
        for args in notifications:
            self._emit_trade_event(*args)
        return persisted

    def submit(
        self,
        intent: OrderIntent,
        phase: str | None = None,
        *,
        process_immediately: bool = True,
    ) -> OrderIntent:
        if config.VIKING_MODE and str(intent.execution_mode).upper() != "PAPER":
            intent.status, intent.result = "REJECTED", config.REAL_DISABLED
            self.queue.add(intent)
            return intent
        valid, reason, _quantity = validate_quantity(intent.quantity)
        if not valid:
            intent.status = "REJECTED"
            intent.result = reason
        elif intent.source in {"BOT", "EM"} and not self._bot_orders_allowed(intent.execution_mode):
            intent.status = "CANCELLED"
            intent.result = "BOT OFF: dừng mua/bán tự động"
        phase = phase or market_phase()[0]
        if not self.queue._phase_is_due(intent, phase):
            intent.defer_expiry_until_eligible = True
        self.queue.add(intent)
        if not valid or intent.status == "CANCELLED":
            return intent
        # UI callers enqueue only.  The serialized execution worker sends the
        # order so a slow broker request can never block Tk's event loop.
        if process_immediately:
            self.process_due(phase=phase, execution_mode=intent.execution_mode)
        return self.queue.get(intent.id) or intent

    def cancel_unsubmitted_protect_sells(self, execution_mode: str, *,
                                        stages: set[str] | None = None) -> tuple[list[OrderIntent], list[OrderIntent]]:
        """Cancel local PROTECT requests when global mode changes to ALERT.

        Orders DNSE may already have accepted are returned separately and are
        never cancelled or replaced without an explicit broker operation.
        """
        mode = "REAL" if str(execution_mode or "").upper() == "REAL" else "PAPER"
        cancelled: list[OrderIntent] = []
        broker_managed: list[OrderIntent] = []
        selected_stages = {"ARM", "DYN"} if stages is None else stages
        for intent in self.queue.list_all():
            cycle = self.trade_state.get(intent.trade_id) if self.trade_state and intent.trade_id else None
            applicable_stages = selected_stages - {
                stage for stage in selected_stages if cycle and
                cycle.exit_rule_overrides.get("normal_policy" if stage == "ARM" else "dynamic_policy") == "AUTO"}
            if (
                intent.execution_mode != mode
                or intent.side != "SELL"
                or not applicable_stages.intersection(protection_stages(intent.reason, intent.details))
                or intent.status.upper() in {"FILLED", "REJECTED", "FAILED", "CANCELLED", "EXPIRED"}
            ):
                continue
            if (
                intent.filled_quantity > 0
                or intent.broker_order_id or intent.handed_off_at
                or intent.status.upper() not in {"PENDING", "WAITING_TOKEN", "WAITING_SETTLEMENT"}
            ):
                broker_managed.append(intent)
                continue
            updated = self.queue.cancel_local(intent.id)
            if not updated:
                continue
            cancelled.append(updated)
            event = {
                "ts": time.time(),
                "intent": updated.to_dict(),
                "queue_status": "CANCELLED",
                "result": {
                    "ok": True,
                    "status": "CANCELLED",
                    "order_id": "",
                    "message": "PROTECT chuyển sang ALERT",
                    "error": "",
                    "status_code": 0,
                    "raw": {},
                },
            }
            self._append_local_event(event)
        return cancelled, broker_managed

    def cancel_unsubmitted_bot_buys(
        self,
        execution_mode: str,
        *,
        reason: str = "MUA TỰ ĐỘNG chuyển sang OFF",
    ) -> tuple[list[OrderIntent], list[OrderIntent]]:
        """Cancel safe local BOT BUYs when automatic entry is switched off.

        A request that may already be at the broker is never guessed away;
        those rows are returned for an explicit operator check/cancel instead.
        MANUAL BUYs are deliberately untouched because they carry separate
        operator authority.
        """
        mode = "REAL" if str(execution_mode or "").upper() == "REAL" else "PAPER"
        cancelled: list[OrderIntent] = []
        broker_managed: list[OrderIntent] = []
        for intent in self.queue.list_all():
            if (
                intent.execution_mode != mode
                or intent.side != "BUY"
                or intent.source != "BOT"
                or intent.status.upper() in {
                    "FILLED", "REJECTED", "FAILED", "CANCELLED", "EXPIRED",
                }
            ):
                continue
            local_remainder = (intent.status == "WAITING_REMAINDER" or (
                intent.details.get("buy_remainder") and not intent.broker_order_id and not intent.handed_off_at))
            if not local_remainder and (
                intent.filled_quantity > 0
                or intent.broker_order_id
                or intent.handed_off_at
                or intent.status.upper() in {"WORKING", "PARTIAL", "UNKNOWN", "CANCEL_PENDING", "REPLACE_PENDING"}
            ):
                broker_managed.append(intent)
                continue
            updated = (self.queue.cancel_claimed_local(intent.id, reason) if intent.status == "SENDING" else self.queue.cancel_local(intent.id))
            if not updated:
                continue
            cancelled.append(updated)
            event = {
                "ts": time.time(),
                "intent": updated.to_dict(),
                "queue_status": "CANCELLED",
                "result": {
                    "ok": True,
                    "status": "CANCELLED",
                    "order_id": "",
                    "message": str(reason or "MUA TỰ ĐỘNG chuyển sang OFF"),
                    "error": "",
                    "status_code": 0,
                    "raw": {},
                },
            }
            self._append_local_event(event)
        return cancelled, broker_managed

    def _bot_orders_allowed(self, mode: str, enabled: bool = True) -> bool:
        if not enabled:
            return False
        try:
            return self.bot_orders_allowed_provider is None or bool(self.bot_orders_allowed_provider(mode))
        except Exception:
            return False  # An unreadable switch never authorizes an automatic order.

    def cancel_unsubmitted_bot_orders(
        self, execution_mode: str,
    ) -> tuple[list[OrderIntent], list[OrderIntent]]:
        """Stop local automation; preserve orders already handed to the broker."""
        cancelled: list[OrderIntent] = []
        broker_managed: list[OrderIntent] = []
        for intent in self.queue.list_all():
            if (intent.execution_mode != str(execution_mode).upper()
                    or intent.source not in {"BOT", "EM"} or intent.status in FINAL_STATUSES):
                continue
            updated = self._cancel_unsent_order(intent, "BOT OFF: dừng mua/bán tự động")
            if updated:
                cancelled.append(updated)
            else:
                current = self.queue.get(intent.id)
                if current and current.status not in FINAL_STATUSES:
                    broker_managed.append(current)
        return cancelled, broker_managed

    def _cancel_bot_off_order(self, intent: OrderIntent, enabled: bool) -> bool:
        if intent.source not in {"BOT", "EM"} or self._bot_orders_allowed(intent.execution_mode, enabled):
            return False
        self._cancel_unsent_order(intent, "BOT OFF: dừng mua/bán tự động")
        return True

    def _cancel_alert_order(self, intent: OrderIntent) -> OrderIntent | None:
        if (intent.source not in {"BOT", "EM"}
                or intent.status.upper() in FINAL_STATUSES
                or not self.bot_trade_allowed_provider
                or self.bot_trade_allowed_provider(intent.symbol)):
            return None
        message = "PRIORITY_ALERT: chỉ tín hiệu, huỷ lệnh tự động chưa gửi"
        return self._cancel_unsent_order(intent, message)

    def _cancel_unverified_protection(self, intent: OrderIntent) -> bool:
        if (not self.protection_history_allowed_provider or intent.side != "SELL"
                or intent.source not in {"BOT", "EM"}
                or not protection_stages(intent.reason, intent.details)):
            return False
        try:
            allowed = self.protection_history_allowed_provider(intent)
        except Exception:
            allowed = False
        if allowed:
            return False
        message = "PROTECT_HISTORY_UNVERIFIED: chưa xác minh đỉnh từ khớp lệnh G1"
        cancelled = self._cancel_unsent_order(intent, message)
        if not cancelled and intent.status == "SENDING":
            self.queue.release(intent.id, "UNKNOWN", message)
        return True

    def _cancel_unsent_order(self, intent: OrderIntent, message: str) -> OrderIntent | None:
        with self.database:
            current = self.queue.get(intent.id)
            if not current or ((current.broker_order_id or current.handed_off_at) and current.status != "WAITING_REMAINDER"):
                return None
            if current.status == "SENDING":
                # A completed partial SELL may have a local T+2 remainder;
                # cancel only that unsent remainder, preserving recorded fills.
                cancelled = self.queue.cancel_claimed_local(current.id, message)
            else:
                cancelled = self.queue.cancel_local(current.id)
                if cancelled:
                    cancelled = self.queue._update(current.id, result=message)
        if cancelled:
            result = BrokerOrderResult(True, "CANCELLED", message=message)
            self._append_local_event({"ts": time.time(), "intent": cancelled.to_dict(),
                                      "queue_status": "CANCELLED", "result": asdict(result)})
        return cancelled

    def _cancel_disabled_position_order(self, intent: OrderIntent) -> bool:
        # Recheck both sides: a local BOT hold also blocks cached scale-in BUYs.
        if not self.trade_state or intent.source not in {"BOT", "EM"}:
            return False
        cycle = (self.trade_state.get(intent.trade_id) if intent.trade_id else
                 self.trade_state.active_for(intent.symbol, intent.execution_mode, intent.loan_package_id))
        if (not cycle or cycle.status != "OPEN") and not intent.details.get("independent_entry"):
            cycle = self.trade_state.active_for(intent.symbol, intent.execution_mode, intent.loan_package_id)
        from .position_controls import automatic_trade_allowed
        if automatic_trade_allowed(cycle, intent):
            return False
        reason = ("POSITION_BOT_ALERT: vị thế chỉ nhận tín hiệu" if cycle and not cycle.bot_trade_enabled else
                  "POSITION_AUTO_SELL_PAUSED: operator tạm dừng tự bán" if cycle and not cycle.auto_sell_enabled
                  else "POSITION_EXIT_MODE_CHANGED: nhánh bán OFF/ALERT")
        cancelled = self._cancel_unsent_order(intent, reason)
        if not cancelled and intent.status == "SENDING":
            self.queue.release(intent.id, "UNKNOWN", "Chế độ vị thế đã đổi; đối soát lệnh đã gửi")
        return True

    def process_due(
        self, *, phase: str, execution_mode: str,
        phase_provider: Callable[[str], str] | None = None,
        allow_bot_buys: bool = True,
        allow_bot_orders: bool = True,
    ) -> list[tuple[OrderIntent, BrokerOrderResult]]:
        if config.VIKING_MODE and str(execution_mode).upper() != "PAPER":
            return []
        self.recover_results()
        mode = str(execution_mode).upper()
        token_ready = True if mode == "PAPER" else self.real.has_trading_token()
        broker: Any = self.paper if mode == "PAPER" else self.real
        self._prepare_zero_fill_watches(mode)
        self._prepare_buy_remainders(mode)
        if not self._bot_orders_allowed(mode, allow_bot_orders):
            self.cancel_unsubmitted_bot_orders(mode)
        if self.bot_trade_allowed_provider or self.protection_history_allowed_provider or self.trade_state:
            for pending in self.queue.list_all():
                if pending.execution_mode == mode and pending.status.upper() in {
                    "PENDING", "WAITING_TOKEN", "WAITING_SETTLEMENT", "PAUSED",
                }:
                    self._cancel_alert_order(pending)
                    self._cancel_unverified_protection(pending)
                    self._cancel_disabled_position_order(pending)
        if self.protection_policy_provider:
            alert_stages = {stage for stage in ("ARM", "DYN")
                            if self.protection_policy_provider(stage) == "ALERT"}
            if alert_stages:
                self.cancel_unsubmitted_protect_sells(mode, stages=alert_stages)
        self._deduplicate_local_sells(mode)
        self._revalidate_waiting_sells(phase, mode, broker, phase_provider)
        self._manage_parent_buys(mode, include_local_exits=True)
        due = self.queue.claim_due(
            phase=phase,
            execution_mode=mode,
            token_ready=token_ready,
            allow_bot_buys=allow_bot_buys,
            allow_bot_orders=self._bot_orders_allowed(mode, allow_bot_orders),
            quote_provider=self.quote_provider,
            phase_provider=phase_provider,
        )
        completed: list[tuple[OrderIntent, BrokerOrderResult]] = []
        # Exit risk first.  Besides being the safer order, this lets a filled
        # MANUAL SELL activate its BUY cooldown before another cached BOT BUY
        # from the same worker batch can reach the broker.
        due.sort(key=lambda item: 0 if item.side == "SELL" else 1)
        due_ids = {item.id for item in due}
        for intent in due:
            if self.stopping:
                if intent.source == "BOT" and intent.side == "BUY":
                    self.queue.cancel_claimed_local(intent.id, "BUY bỏ qua: ứng dụng đang đóng")
                else:
                    self.queue.release(intent.id, "PENDING", "Ứng dụng đang đóng; giữ yêu cầu chưa gửi")
                continue
            current = self.queue.get(intent.id)
            if not current or current.status != "SENDING":
                if current and current.status == "CANCELLED":
                    completed.append((current, BrokerOrderResult(True, "CANCELLED", message=current.result)))
                continue
            intent = current
            if self._cancel_bot_off_order(intent, allow_bot_orders):
                continue
            origin_problem = self._armed_origin_error(intent)
            if origin_problem:
                cancelled = self.queue.cancel_claimed_local(intent.id, origin_problem)
                if cancelled:
                    completed.append((cancelled, BrokerOrderResult(True, "CANCELLED", message=origin_problem)))
                continue
            if self._cancel_disabled_position_order(intent):
                continue
            if self._cancel_unverified_protection(intent):
                continue
            cancelled = self._cancel_alert_order(intent)
            if cancelled:
                completed.append((cancelled, BrokerOrderResult(True, "CANCELLED", message=cancelled.result)))
                continue
            if intent.id in self._blocked_rechecks:
                if intent.settlement_waited:
                    self.queue.wait_for_settlement(intent.id, "RECHECK: chờ quyết định mới hợp lệ")
                else:
                    self.queue.release(intent.id, "PENDING", "RECHECK: chờ quyết định mới hợp lệ")
                continue
            pause_active = bool(
                self.rule_state
                and self.rule_state.entry_pause(mode).get("active", False)
            )
            if (
                intent.side == "BUY"
                and intent.source == "BOT"
                and (not allow_bot_buys or pause_active or (
                    self.bot_buy_allowed_provider is not None
                    and not self.bot_buy_allowed_provider(mode)
                ))
            ):
                message = (
                    "Khóa BUY sau SELL MANUAL"
                    if pause_active else "MUA TỰ ĐỘNG đang OFF"
                )
                cancelled = self.queue.cancel_claimed_local(intent.id, message)
                if cancelled:
                    result = BrokerOrderResult(
                        True, "CANCELLED", message=message,
                    )
                    event = {
                        "ts": time.time(),
                        "intent": cancelled.to_dict(),
                        "queue_status": "CANCELLED",
                        "result": {
                            "ok": True,
                            "status": "CANCELLED",
                            "order_id": "",
                            "message": message,
                            "error": "",
                            "status_code": 0,
                            "raw": {},
                        },
                    }
                    self._append_local_event(event)
                    completed.append((intent, result))
                continue
            intent_phase = phase_provider(intent.symbol) if phase_provider else phase
            send_quantity = intent.remaining_quantity or intent.quantity
            if intent.side == "SELL":
                try:
                    positions = broker.get_positions() if mode == "PAPER" else broker.get_positions(force=True)
                except TypeError:
                    positions = broker.get_positions()
                except Exception:
                    self.queue.release(intent.id, "PENDING", "Chờ snapshot tài khoản hợp lệ; chưa gửi broker")
                    continue
                if intent.loan_package_id:
                    positions = [row for row in positions if str(row.get("loanPackageId", "")) == intent.loan_package_id]
                sellable = available_to_sell(positions, intent.symbol)
                cycle = self.trade_state.get(intent.trade_id) if self.trade_state and intent.trade_id else None
                broker_holding = sum(position_quantity(row) for row in positions if str(row.get("symbol", "")).upper() == intent.symbol)
                if cycle and cycle.open_quantity == 0 and not any(item.trade_id == cycle.id and item.side == "BUY" and item.status not in FINAL_STATUSES for item in self.queue.list_all()):
                    self.queue.cancel_claimed_local(intent.id, "Vị thế đã đóng; bỏ SELL chưa gửi")
                    continue
                if broker_holding == 0 and not cycle:
                    result = BrokerOrderResult(False, "REJECTED", error="NO_POSITION", message="Không có cổ phiếu để bán; không tạo cache T+2")
                    self.queue.finish(intent, result, submitted_quantity=send_quantity)
                    completed.append((intent, result))
                    continue
                raw_sellable = sellable
                if cycle and (cycle.independent_entry or len(self.trade_state.active_positions(intent.symbol, mode)) > 1):
                    from .position_book import position_rows
                    projected = position_rows(positions, self.trade_state.list_cycles(), mode, orders=self.queue.list_all(),
                                              working_dates=(self.working_dates_provider() if self.working_dates_provider else None))
                    sellable = available_to_sell([row for row in projected if row.get("tradeId") == cycle.id], intent.symbol)
                pool_reserved = sum(max(item.remaining_quantity,
                    int((item.details.get("requested_replace") or {}).get("quantity", 0)) - item.filled_quantity)
                    for item in self.queue.list_all() if item.id != intent.id and item.symbol == intent.symbol
                    and item.execution_mode == mode and item.side == "SELL"
                    and item.status in {"WORKING", "PARTIAL", "UNKNOWN", "CANCEL_PENDING", "REPLACE_PENDING"}
                    and (not intent.loan_package_id or not item.loan_package_id or item.loan_package_id == intent.loan_package_id))
                sellable = min(sellable, max(0, broker_holding - pool_reserved))
                if cycle:
                    reserved = sum(max(item.remaining_quantity, int((item.details.get("requested_replace") or {}).get("quantity", 0)) - item.filled_quantity) for item in self.queue.list_all()
                                   if item.id != intent.id and item.trade_id == intent.trade_id
                                   and item.side == "SELL" and item.status in {"WORKING", "PARTIAL", "UNKNOWN", "CANCEL_PENDING", "REPLACE_PENDING"})
                    sellable = min(sellable, max(0, cycle.open_quantity - reserved))
                send_quantity = round_lot_down(min(send_quantity, sellable))
                if send_quantity <= 0:
                    if broker_holding <= 0 or raw_sellable > 0:
                        self.queue.release(intent.id, "PENDING", "Chờ đối soát vị thế/lệnh SELL trước; chưa gửi broker")
                    else:
                        self.queue.wait_for_settlement(intent.id, "Chờ cổ phiếu về")
                    continue
            send_intent = replace(
                intent,
                quantity=send_quantity,
                filled_quantity=0,
                remaining_quantity=send_quantity,
                order_type=intent_phase if intent.order_type == "MARKET" and intent_phase in {"ATO", "ATC"} else intent.order_type,
            )
            needs_quote = intent.order_type == "MARKET" or intent.source in {"BOT", "EM"} or managed_buy(intent)
            if self.quote_provider and needs_quote:
                quote = self.quote_provider(intent.symbol)
                if not quote_is_fresh(quote, intent.symbol):
                    if intent.side == "BUY" and intent.source == "BOT":
                        self.queue.cancel_claimed_local(intent.id, "BUY bỏ qua: giá không còn mới/đúng mã")
                    else:
                        self.queue.release(intent.id, "PENDING", "Chờ giá mới hợp lệ")
                    continue
            else:
                quote = None
            if mode == "REAL" and isinstance(broker, DNSEClient):
                try:
                    package = broker.cash_package(intent.symbol)
                    if intent.loan_package_id and intent.loan_package_id != str(package["id"]):
                        raise ValueError("Deal không thuộc gói tiền mặt đã xác minh; không đổi sang Deal khác")
                    intent.loan_package_id = str(package["id"])
                    send_intent.loan_package_id = intent.loan_package_id
                    if intent.side == "BUY":
                        execution_price = intent.limit_price if intent.order_type == "LO" else board_price((quote or {}).get("ask", (quote or {}).get("price", 0)))
                        if execution_price <= 0:
                            raise ValueError("Không có giá để kiểm tra tiền")
                        fee_rate = float(package.get("brokerFirmBuyingFeeRate", 0) or 0)
                        quote = {**(quote or {}), "buy_fee_rate": fee_rate}
                        cash = cash_from_balance(broker.get_balance(force=True) or {})
                        for other in self.queue.list_all():
                            if other.id == intent.id or other.execution_mode != mode or other.side != "BUY" or other.status in FINAL_STATUSES:
                                continue
                            if other.status == "UNKNOWN":
                                raise ValueError("Chờ đối soát BUY chưa rõ trạng thái trước khi phân bổ tiền tiếp")
                            if (other.broker_order_id or other.handed_off_at) and other.status != "WAITING_REMAINDER":
                                continue  # Broker availableCash already reserves accepted orders.
                            if other.id in due_ids:
                                continue  # Serialized batch validates fresh cash before each hand-off.
                            reservation_price = other.limit_price or float(other.details.get("reservation_price", 0) or 0)
                            if not reservation_price:
                                raise ValueError(f"Thiếu giá giữ chỗ của {other.symbol}")
                            cash -= other.remaining_quantity * reservation_price * 1000 * (1 + fee_rate)
                        power = broker.get_buying_power(intent.symbol, intent.loan_package_id, execution_price)
                        if send_quantity > int(power["qmaxBuy"]) or send_quantity * execution_price * 1000 * (1 + fee_rate) > cash:
                            raise ValueError("Không đủ tiền/sức mua tiền mặt gồm phí")
                        if (self.trade_state and intent.trade_id and not intent.details.get("independent_entry")
                                and not self.trade_state.active_for(intent.symbol, mode, intent.loan_package_id)):
                            from .portfolio import position_cost
                            existing = [row for row in broker.get_positions(force=True) if str(row.get("symbol", "")).upper() == intent.symbol and str(row.get("loanPackageId", "")) == intent.loan_package_id and position_quantity(row) > 0]
                            if len(existing) > 1:
                                raise ValueError("Không xác định duy nhất Deal tiền mặt")
                            if existing:
                                row = existing[0]
                                if position_cost(row) <= 0:
                                    raise ValueError("Deal hiện có thiếu giá vốn hợp lệ")
                                intent.details["existing_deal"] = {"quantity": position_quantity(row), "cost": position_cost(row), "id": str(row.get("id", row.get("positionId", ""))), "observed_at": time.time()}
                                baseline_progress = {}
                                for previous_order in broker.get_orders(force=True):
                                    if str(previous_order.get("symbol", "")).upper() != intent.symbol or str(previous_order.get("loanPackageId", "")) != intent.loan_package_id:
                                        continue
                                    previous_id = str(previous_order.get("orderId", previous_order.get("id", "")) or "")
                                    if previous_id:
                                        fee, tax = self.queue._broker_costs(previous_order)
                                        baseline_progress[previous_id] = {"filled": int(previous_order.get("fillQuantity", 0) or 0), "notional": self.queue._broker_notional(previous_order), "cost": fee+tax, "fee": fee, "tax": tax}
                                intent.details["existing_deal"]["progress"] = baseline_progress
                except BrokerSnapshotError as exc:
                    if intent.source == "BOT" and intent.side == "BUY":
                        self.queue.cancel_claimed_local(intent.id, "BUY bỏ qua: snapshot DNSE không hợp lệ")
                    else:
                        self.queue.release(intent.id, "PENDING", "Chờ dữ liệu tài khoản DNSE hợp lệ")
                    continue
                except Exception as exc:
                    result = BrokerOrderResult(False, "REJECTED", error="SEND_VALIDATION_FAILED", message=str(exc))
                    self.queue.finish(intent, result, submitted_quantity=send_quantity)
                    self._append_local_event({"ts": time.time(), "intent": (self.queue.get(intent.id) or intent).to_dict(), "queue_status": "REJECTED", "result": asdict(result)})
                    completed.append((intent, result))
                    continue
            if intent.side == "BUY" and intent.source == "MANUAL" and self.manual_buy_guard:
                try:
                    blocked = self.manual_buy_guard(intent, quote or {})
                except Exception:
                    blocked = "Chờ dữ liệu vốn Priority hợp lệ; chưa gửi lệnh."
                if blocked:
                    result = BrokerOrderResult(False, "REJECTED", message=blocked, error="MANUAL_CAPITAL_LIMIT")
                    self.queue.finish(intent, result, submitted_quantity=send_quantity)
                    rejected = self.queue.get(intent.id) or intent
                    self._append_local_event({"ts": time.time(), "intent": rejected.to_dict(),
                                              "queue_status": rejected.status, "result": asdict(result)})
                    completed.append((intent, result))
                    continue
            if managed_buy(intent) and self.bot_entry_guard:
                try:
                    blocked = self.bot_entry_guard(intent, quote or {})
                except Exception:
                    blocked = "ENTRY_LIMIT_SNAPSHOT_UNAVAILABLE"
                if blocked:
                    cancelled = self.queue.cancel_claimed_local(intent.id, blocked)
                    result = BrokerOrderResult(True, "CANCELLED", message=blocked)
                    self._append_local_event({"ts": time.time(), "intent": (cancelled or intent).to_dict(),
                                              "queue_status": "CANCELLED", "result": asdict(result)})
                    completed.append((intent, result))
                    continue
            if intent.side == "BUY" and intent.source == "BOT" and self.bot_buy_allowed_provider is not None and not self.bot_buy_allowed_provider(mode):
                self.queue.cancel_claimed_local(intent.id, "BUY bỏ qua: OFF trước hand-off")
                continue
            handoff_quote = self.quote_provider(intent.symbol) if self.quote_provider and needs_quote else quote
            if self.quote_provider and needs_quote and not quote_is_fresh(handoff_quote, intent.symbol):
                if intent.side == "BUY" and intent.source == "BOT":
                    self.queue.cancel_claimed_local(intent.id, "BUY bỏ qua: quote hết hạn trước hand-off")
                else:
                    self.queue.release(intent.id, "PENDING", "Chờ quote mới")
                continue
            session_cross = intent.details.get("session_ema_cross") or {}
            if intent.side == "BUY" and intent.source == "BOT" and session_cross.get("session"):
                cross_price = board_price((handoff_quote or {}).get("price", 0))
                latest_cross = self.rule_state.session_cross(intent.symbol, mode) if self.rule_state else {}
                crossed_below = (latest_cross.get("observation_mode") != "CLOSED" and
                    cross_price <= float(latest_cross.get("threshold_price", session_cross.get("threshold_price", float("inf")))))
                if (crossed_below
                        or not self.rule_state or not self.rule_state.session_cross_available(
                    intent.symbol, mode, session_cross.get("cross_id", ""),
                )):
                    self.queue.cancel_claimed_local(intent.id, "BUY bỏ qua: lần cắt EMA không còn hiệu lực")
                    continue
            # Re-read independent policies after slow snapshot/quote calls.
            if intent.side == "SELL" and intent.reason == "TAKE_PROFIT" and self.trade_state:
                cycle = self.trade_state.get(intent.trade_id)
                if cycle and "TAKE_PROFIT" in cycle.exit_events and not intent.filled_quantity:
                    self._cancel_unsent_order(intent, "TP đã khớp một lượt của trade; bỏ yêu cầu trùng chưa gửi")
                    continue
                tp_value = float(intent.details.get("tp_value", 0) or 0)
                target = (tp_value if intent.details.get("tp_mode") == "PRICE" else
                          cycle.avg_entry_price * (1 + abs(tp_value) / 100) if cycle else 0)
                price_now = board_price((handoff_quote or {}).get("price", 0))
                if (self._sell_recheck_required(intent) and tp_value > 0 and target > 0
                        and price_now + 1e-9 < target):
                    self._cancel_rechecked_sell(intent)
                    continue
            if intent.side == "SELL" and protection_stages(intent.reason, intent.details) and self.trade_state:
                cycle = self.trade_state.get(intent.trade_id)
                price_now = board_price((handoff_quote or {}).get("price", 0))
                if cycle and price_now <= 0:
                    self.queue.release(intent.id, "PENDING", "Chờ giá để kiểm tra lãi PROTECT")
                    continue
                if cycle and price_now <= cycle.avg_entry_price:
                    self._cancel_unsent_order(intent, "PROTECT chỉ chốt khi giá còn trên vốn; giữ SL/TP/E")
                    continue
                if (cycle and intent.details.get("normal_repeat_round")
                        and not intent.details.get("normal_repeat_below_arm_enabled", False)
                        and price_now + 1e-9 < cycle.avg_entry_price * (1 + float(intent.details.get("normal_repeat_arm_pct", 0) or 0) / 100)):
                    self._cancel_unsent_order(intent, "ARM LẶP: lãi hiện tại dưới ngưỡng ARM; giữ E/SL")
                    continue
            # A legacy KEEP/T+2 request cannot bypass an operator's ALERT edit.
            if intent.side == "SELL" and self.protection_policy_provider:
                stages = protection_stages(intent.reason, intent.details)
                cycle = self.trade_state.get(intent.trade_id) if self.trade_state and intent.trade_id else None
                overrides = cycle.exit_rule_overrides if cycle else {}
                if any(overrides.get("normal_policy" if stage == "ARM" else "dynamic_policy",
                                     self.protection_policy_provider(stage)) == "ALERT" for stage in stages):
                    message = "PROTECT chuyển sang ALERT; huỷ SELL chưa gửi"
                    cancelled = self.queue.cancel_claimed_local(intent.id, message)
                    result = BrokerOrderResult(True, "CANCELLED", message=message)
                    self._append_local_event({"ts": time.time(), "intent": (cancelled or intent).to_dict(),
                                              "queue_status": "CANCELLED", "result": asdict(result)})
                    completed.append((intent, result))
                    continue
            # Durable hand-off identity BEFORE the network call. A timeout never
            # authorizes another POST. Persist the package on the original, too.
            # Serialize the operator's edit with the durable handoff marker.
            # The edit either cancels this unsent order or reports it as broker pending.
            with self.database:
                current = self.queue.get(intent.id)
                if not current or current.status != "SENDING":
                    continue
                if self._cancel_bot_off_order(current, allow_bot_orders):
                    continue
                if self._cancel_disabled_position_order(intent):
                    continue
                if self._cancel_unverified_protection(intent):
                    continue
                # Account/quote I/O above can outlive the decision checked at
                # the start of this batch. Re-read immediately before hand-off.
                if self._sell_recheck_required(intent):
                    raw_decision = self._current_sell_decision(intent)
                    matches = self._decision_matches_sell(intent, raw_decision)
                    if matches is False:
                        self._cancel_rechecked_sell(intent)
                        continue
                    decision_row = raw_decision.to_dict() if hasattr(raw_decision, "to_dict") else raw_decision
                    partial_e = bool(intent.reason == "INDICATOR_EXIT" and intent.filled_quantity > 0
                                     and ((decision_row or {}).get("details") or {}).get("indicator_exit_active"))
                    partial_tp = bool(intent.reason == "TAKE_PROFIT" and intent.filled_quantity > 0
                                      and ((decision_row or {}).get("details") or {}).get("take_profit_active"))
                    if matches is not True or (str((decision_row or {}).get("action", "WAIT")).upper() != "SELL" and not (partial_e or partial_tp)):
                        self.queue.release(intent.id, "WAITING_SETTLEMENT" if intent.settlement_waited else "PENDING",
                                           "RECHECK: chờ quyết định mới hợp lệ; chưa gửi broker")
                        continue
                cancelled = self._cancel_alert_order(intent)
                if cancelled:
                    completed.append((cancelled, BrokerOrderResult(True, "CANCELLED", message=cancelled.result)))
                    continue
                # Decision/policy providers above may block or outlive a toggle.
                if self._cancel_bot_off_order(current, allow_bot_orders):
                    continue
                if intent.side == "BUY" and intent.source == "BOT" and intent.details.get("ema_cross_override"):
                    activation = self.ema_cross_override_provider(intent.symbol, mode) if self.ema_cross_override_provider else ""
                    if not activation:
                        self.queue.cancel_claimed_local(intent.id, "BUY bỏ qua: đã tắt bỏ cắt EMA")
                        continue
                    intent.details["ema_cross_override_activation"] = str(activation)
                    cross = self.rule_state.session_cross(intent.symbol, mode) if self.rule_state else {}
                    if self.rule_state and self.rule_state.session_cross_available(intent.symbol, mode, cross.get("cross_id", "")):
                        intent.details["ema_cross_override_cross"] = cross
                if intent.side == "BUY" and self.trade_state:
                    active_cycle = (self.trade_state.get(intent.trade_id) if intent.details.get("independent_entry") else
                                    self.trade_state.active_for(intent.symbol, mode, intent.loan_package_id))
                    if active_cycle:
                        if intent.filled_quantity > 0 and intent.trade_id != active_cycle.id:
                            self.queue.cancel_claimed_local(intent.id, "Lượt mẹ đã đổi; bỏ BUY dư")
                            continue
                        intent.trade_id = send_intent.trade_id = active_cycle.id
                    if self._parent_buy_exit(intent, include_local_exits=True):
                        self.queue.cancel_claimed_local(intent.id, "ĐANG THOÁT HẾT LƯỢT MẸ · bỏ BUY dư")
                        continue
                if intent.side == "SELL" and self.trade_state:
                    parent = self.trade_state.get(intent.trade_id)
                    allocation = intent.details.get("exit_allocation") or {}
                    if parent and parent.open_quantity > 0 and (
                        intent.remaining_quantity >= parent.open_quantity or allocation.get("requested_pct", 0) >= 100
                    ):
                        intent.details["parent_full_exit"] = True
                intent.request_tag = intent.request_tag or f"V2:{intent.id.upper()}:{intent.attempt}"
                if intent.side == "SELL" and intent.details.get("protection_stage"):
                    intent.details["protection_handoff_price"] = board_price((handoff_quote or {}).get("price", 0))
                intent.handed_off_at = time.time()
                send_intent.request_tag = intent.request_tag
                send_intent.handed_off_at = intent.handed_off_at
                self.queue._update(intent.id, request_tag=intent.request_tag, handed_off_at=intent.handed_off_at, loan_package_id=intent.loan_package_id, trade_id=intent.trade_id, details=intent.details)
            post_attempted = False
            try:
                # Earlier broker calls in this batch may have crossed the
                # deadline. Check again immediately before sending each BUY.
                if not self.queue.buy_window_is_due(send_intent):
                    result = BrokerOrderResult(
                        False, "EXPIRED", message="Hết khung giờ mua", error="BUY_WINDOW_EXPIRED",
                    )
                else:
                    post_attempted = True
                    result = broker.place_order(send_intent)
            except Exception as exc:
                result = BrokerOrderResult(False, "UNKNOWN", message=str(exc), error="ORDER_STATUS_UNKNOWN")
            post_attempted = post_attempted and bool(send_intent.details.get("broker_post_attempted", True))
            key = f"submit:{intent.id}:{intent.attempt}"
            payload = {"intent": intent.to_dict(), "result": asdict(result), "submitted": send_quantity,
                       "post_attempted": post_attempted}
            self.database.put_result(key, payload)
            self._apply_submission(key, payload)
            self.flush_events()
            completed.append((intent, result))
        self._manage_parent_buys(mode)
        return completed

    def _deduplicate_local_sells(self, mode: str) -> None:
        """Retire proven duplicate, never-sent automatic exits from old queues."""
        with self.database:
            groups = {}
            for item in self.queue.list_all():
                if (item.execution_mode != mode or item.side != "SELL" or item.source not in {"EM", "BOT"}
                        or not item.trade_id or item.status not in {"PENDING", "WAITING_TOKEN", "WAITING_SETTLEMENT"}
                        or item.filled_quantity or item.handed_off_at or item.broker_order_id or item.broker_order_ids):
                    continue
                key = (item.symbol, item.trade_id, item.loan_package_id, item.deal_id)
                groups.setdefault(key, []).append(item)
            for items in groups.values():
                kept = min(items, key=lambda item: (
                    -exit_priority(item.reason, float((item.details.get("exit_allocation") or {}).get(
                        "requested_pct", item.details.get("sell_share_pct", 100))) / 100),
                    item.created_at, item.id))
                for item in items:
                    if item.id != kept.id:
                        self._cancel_unsent_order(item, f"SELL trùng cùng lượt mua; giữ yêu cầu #{kept.id[:8]}")
                cycle = self.trade_state.get(kept.trade_id) if self.trade_state else None
                if not cycle or cycle.symbol != kept.symbol or cycle.execution_mode != kept.execution_mode:
                    continue
                reserved = self.queue.reserved_sell_quantity(kept)
                capacity = round_lot_down(max(0, cycle.open_quantity - reserved))
                if capacity <= 0:
                    self._cancel_unsent_order(kept, "Toàn bộ cổ còn giữ đã dành cho SELL khác cùng lượt mua")
                elif kept.remaining_quantity > capacity:
                    evidence = dict(kept.details.get("exit_allocation") or {})
                    evidence.update(held_quantity=cycle.open_quantity, entry_quantity=cycle.entry_quantity,
                                    sold_quantity=cycle.sold_quantity, reserved_quantity=reserved)
                    self.queue.replace_local(kept.id, quantity=capacity,
                        details={**kept.details, "exit_allocation": evidence})

    @staticmethod
    def _decision_matches_sell(intent: OrderIntent, raw: Any) -> bool | None:
        if raw is None:
            return None
        if hasattr(raw, "to_dict"):
            raw = raw.to_dict()
        if not isinstance(raw, dict):
            return None
        details = raw.get("details") if isinstance(raw.get("details"), dict) else {}
        if details.get("trade_id") and intent.trade_id and details["trade_id"] != intent.trade_id:
            return None
        requested = {value for value in str(intent.reason or "").upper().split("+") if value}
        if "INDICATOR_EXIT" in requested and details.get("indicator_exit_condition_known") is False:
            return None  # Missing data cannot expire E or authorize its cached SELL.
        if str(raw.get("action", "WAIT") or "WAIT").upper() != "SELL":
            if "INDICATOR_EXIT" in requested and "indicator_exit_active" not in details:
                return None  # A generic WAIT is not evidence that this E ended.
            if (intent.reason == "TAKE_PROFIT" and intent.filled_quantity > 0
                    and details.get("take_profit_active")):
                return True  # Finish the original TP allocation as shares settle.
            if (intent.reason == "INDICATOR_EXIT" and intent.filled_quantity > 0
                    and details.get("indicator_exit_active")
                    and details.get("indicator_exit_episode") == intent.details.get("indicator_exit_episode")):
                return True  # Continue this order's remainder, never start another E.
            # The price condition is still true, but PROTECT cannot act before settlement.
            waiting_event = str(details.get("protection_waiting_event", "")).upper()
            return bool(waiting_event and waiting_event in requested)
        current = {str(raw.get("event", "") or "").upper()}
        current.update(str(value or "").upper() for value in details.get("triggered_events", []) or [])
        if "INDICATOR_EXIT" in requested and "INDICATOR_EXIT" in current:
            episode = intent.details.get("indicator_exit_episode")
            if episode:
                current_episode = details.get("indicator_exit_episode")
                if current_episode is None:
                    return None  # A versioned E needs evidence for its own episode.
                if current_episode != episode:
                    return False  # A later E cannot revive an expired request.
        return bool(requested & current) if requested else True

    def _sell_recheck_required(self, intent: OrderIntent) -> bool:
        return intent.side == "SELL" and intent.source == "EM" and intent.sell_wait_policy == "RECHECK"

    def _current_sell_decision(self, intent: OrderIntent) -> Any:
        try:
            from .position_book import position_decision
            raw = self.sell_decision_provider(intent.symbol, intent.execution_mode) if self.sell_decision_provider else None
            return position_decision(raw.to_dict() if hasattr(raw, "to_dict") else raw, intent.trade_id)
        except Exception:
            return None  # A failed read never grants permission to send an old exit.

    def _revalidate_waiting_sells(
        self, phase: str, mode: str, broker: Any,
        phase_provider: Callable[[str], str] | None = None,
    ) -> None:
        candidates = [
            item for item in self.queue.list_all()
            if item.execution_mode == mode
            and item.status in {"PENDING", "WAITING_TOKEN", "WAITING_SETTLEMENT"}
            and self._sell_recheck_required(item)
            and (not (item.broker_order_id or item.handed_off_at)
                 or (item.settlement_waited and item.filled_quantity > 0 and item.working_quantity == 0))
        ]
        self._blocked_rechecks = {item.id for item in candidates}
        if not candidates:
            return
        positions = None
        for intent in candidates:
            cycle = self.trade_state.get(intent.trade_id) if self.trade_state and intent.trade_id else None
            if cycle and cycle.open_quantity == 0 and not any(
                    item.trade_id == cycle.id and item.side == "BUY" and item.status not in FINAL_STATUSES
                    for item in self.queue.list_all()):
                self._cancel_unsent_order(intent, "Vị thế đã đóng; bỏ SELL chưa gửi")
                continue
            raw_decision = self._current_sell_decision(intent)
            matches = self._decision_matches_sell(
                intent,
                raw_decision,
            )
            if matches is True:
                if not self.queue._phase_is_due(intent, phase_provider(intent.symbol) if phase_provider else phase):
                    continue
                if positions is None:
                    try:
                        try:
                            positions = broker.get_positions() if mode == "PAPER" else broker.get_positions(force=True)
                        except TypeError:
                            positions = broker.get_positions()
                    except Exception:
                        continue
                matching_positions = [row for row in positions if not intent.loan_package_id
                                      or str(row.get("loanPackageId", "")) == intent.loan_package_id]
                if round_lot_down(min(intent.remaining_quantity, available_to_sell(matching_positions, intent.symbol))) <= 0:
                    if any(str(row.get("symbol", "")).upper() == intent.symbol and position_quantity(row) > 0
                           for row in matching_positions):
                        self.queue.wait_for_settlement(intent.id, "Chờ cổ phiếu về; RECHECK trước khi gửi")
                    continue
                current_decision = raw_decision.to_dict() if hasattr(raw_decision, "to_dict") else raw_decision
                partial_e = bool(intent.reason == "INDICATOR_EXIT" and intent.filled_quantity > 0
                                 and (current_decision.get("details") or {}).get("indicator_exit_active"))
                partial_tp = bool(intent.reason == "TAKE_PROFIT" and intent.filled_quantity > 0
                                  and (current_decision.get("details") or {}).get("take_profit_active"))
                if str(current_decision.get("action", "WAIT")).upper() != "SELL" and not (partial_e or partial_tp):
                    continue  # Settlement snapshot may arrive before the daemon's updated SELL.
                self._blocked_rechecks.discard(intent.id)
                if intent.filled_quantity <= 0:
                    if hasattr(raw_decision, "to_dict"):
                        raw_decision = raw_decision.to_dict()
                    decision_details = (
                        raw_decision.get("details")
                        if isinstance(raw_decision, dict)
                        and isinstance(raw_decision.get("details"), dict)
                        else {}
                    )
                    fraction = float(
                        (raw_decision.get("quantity_fraction", 1.0) or 1.0)
                        if isinstance(raw_decision, dict) else 1.0
                    )
                    holding = sum(
                        position_quantity(
                            row if isinstance(row, dict) else getattr(row, "raw", {}) or {}
                        )
                        for row in matching_positions
                        if str(
                            (row if isinstance(row, dict) else getattr(row, "raw", {}) or {}).get(
                                "symbol", getattr(row, "symbol", ""),
                            ) or ""
                        ).upper() == intent.symbol
                    )
                    cycle = self.trade_state.get(intent.trade_id) if self.trade_state and intent.trade_id else None
                    if cycle:
                        holding = min(holding, cycle.open_quantity)
                    desired = sale_quantity(holding, cycle.entry_quantity if cycle else holding,
                                            fraction, decision_details.get("sell_basis", "REMAINING"))
                    reserved = self.queue.reserved_sell_quantity(intent)
                    desired = min(desired, round_lot_down(max(0, holding - reserved)))
                    refreshed_details = dict(intent.details)
                    refreshed_details.update({
                        key: decision_details.get(key)
                        for key in (
                            "normal_policy", "arm_policy", "dynamic_policy", "normal_atr_value", "normal_dynamic_enabled", "normal_repeat_enabled",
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
                            "indicator_exit_sell_pct", "indicator_exit_sell_basis", "indicator_exit_repeat_enabled",
                        )
                        if key in decision_details
                    })
                    if intent.details.get("exit_allocation"):
                        refreshed_details["exit_allocation"] = {**intent.details["exit_allocation"],
                            "requested_pct": fraction * 100, "basis": decision_details.get("sell_basis", "REMAINING"),
                            "held_quantity": holding, "entry_quantity": cycle.entry_quantity if cycle else holding,
                            "sold_quantity": cycle.sold_quantity if cycle else None, "reserved_quantity": reserved}
                    is_protect = bool(PROTECTION_EVENTS.intersection({
                        value
                        for value in str(intent.reason or "").upper().split("+")
                        if value
                    }))
                    if desired > 0 and (
                        desired != intent.quantity
                        or (is_protect and refreshed_details != intent.details)
                    ):
                        self.queue.replace_local(
                            intent.id,
                            quantity=desired,
                            details=refreshed_details if is_protect or intent.details.get("exit_allocation") else None,
                        )
                continue
            if matches is None:
                continue
            self._cancel_rechecked_sell(intent)

    def _cancel_rechecked_sell(self, intent: OrderIntent) -> None:
        with self.database:
            current = self.queue.get(intent.id)
            if not current:
                return
            if current.status == "SENDING":
                if ((current.broker_order_id or current.handed_off_at)
                        and not (current.settlement_waited and current.filled_quantity > 0 and current.working_quantity == 0)):
                    return
                self.queue.release(current.id, "PENDING")
            cancelled = self.queue.cancel_waiting_sell(
                intent.id,
                "RECHECK: điều kiện SELL không còn đúng; huỷ yêu cầu chưa gửi",
            )
            if not cancelled:
                return
            if intent.filled_quantity > 0:
                self._mark_exit_events(intent)
            elif self.rule_state and intent.signal in {"BUY", "SELL"} and intent.candle_key:
                self.rule_state.release_signal(
                    intent.symbol,
                    intent.signal,
                    intent.candle_key,
                    stream=intent.execution_mode,
                )
            event = {
                "ts": time.time(),
                "intent": cancelled.to_dict(),
                "queue_status": "CANCELLED",
                "result": {
                    "ok": True,
                    "status": "CANCELLED",
                    "order_id": "",
                    "message": cancelled.result,
                    "error": "",
                    "status_code": 0,
                    "raw": {},
                },
            }
            self._append_local_event(event)

    def _record_trade_fill(
        self,
        intent: OrderIntent,
        result: BrokerOrderResult,
        submitted: int,
        *,
        mark_events: bool = False,
    ) -> None:
        if not result.ok:
            return
        filled, _leaves = self.queue._fill_quantities(result, submitted)
        if filled <= 0:
            return
        # A manual exit is an explicit operator judgement. On its first fill,
        # pause only automatic entry for this PAPER/REAL book and discard safe
        # unsent BOT BUYs so a stale signal cannot immediately refill the slot.
        if (
            intent.side == "SELL"
            and intent.source == "MANUAL"
            and intent.filled_quantity <= 0
            and self.rule_state
        ):
            try:
                pause_seconds = max(
                    0.0,
                    float(
                        self.manual_sell_pause_seconds_provider()
                        if self.manual_sell_pause_seconds_provider else 0.0
                    ),
                )
            except (TypeError, ValueError):
                pause_seconds = 0.0
            if pause_seconds > 0:
                self.rule_state.start_entry_pause(
                    intent.execution_mode,
                    pause_seconds,
                    reason="MANUAL_SELL",
                    symbol=intent.symbol,
                )
                self.cancel_unsubmitted_bot_buys(
                    intent.execution_mode,
                    reason=f"Khóa BUY sau SELL MANUAL {intent.symbol}",
                )
        if not self.trade_state or not intent.trade_id:
            return
        raw = result.raw if isinstance(result.raw, dict) else {}
        body = raw.get("data") if isinstance(raw.get("data"), dict) else raw
        price = account_price(body, body.get("averagePrice", body.get("price", 0.0)))
        if self.rule_state and intent.side == "BUY" and intent.filled_quantity <= 0:
            # BUY consumes on its first accounted fill. SELL is handled below,
            # after accounting proves that the position has no shares left.
            self.rule_state.record_session_cross_fill(
                intent.symbol, intent.execution_mode, order_id=intent.id, side=intent.side,
                evidence=intent.details.get("session_ema_cross") if intent.side == "BUY" else None,
            )
        broker_fee, broker_tax = self.queue._broker_costs({**body, "fillQuantity": filled})
        fee = broker_fee + broker_tax
        if intent.side == "BUY":
            previous = self.trade_state.get(intent.trade_id)
            if managed_buy(intent) and previous and previous.entry_quantity > 0 and not previous.entry_order_ids:
                previous.entry_order_ids = list(dict.fromkeys(
                    item.id for item in self.queue.list_all() if item.id != intent.id
                    and managed_buy(item) and item.trade_id == previous.id and item.filled_quantity > 0
                )) or [f"legacy:{previous.id}"]
                self.trade_state.save(previous)
            if not previous:
                created_cycle = self.trade_state.create(
                    intent.symbol,
                    intent.execution_mode,
                    source="BOT" if managed_buy(intent) else intent.source,
                    trade_id=intent.trade_id,
                    em_modes=intent.em_modes,
                    sl_enabled=intent.sl_enabled,
                    sl_mode=intent.sl_mode,
                    sl_value=intent.sl_value,
                    tp_mode=intent.tp_mode,
                    tp_value=intent.tp_value,
                    entry_market_state=intent.entry_market_state,
                    entry_exposure=intent.entry_exposure,
                    entry_budget=intent.entry_budget,
                    loan_package_id=intent.loan_package_id,
                    deal_id=intent.deal_id,
                    independent_entry=bool(intent.details.get("independent_entry")),
                )
                if created_cycle.id != intent.trade_id:
                    intent.trade_id = created_cycle.id
                    self.queue._update(intent.id, trade_id=created_cycle.id)
                    previous = created_cycle
                else:
                    baseline = intent.details.get("existing_deal") or {}
                    if baseline:
                        created_cycle.opened_at = float(baseline["observed_at"])
                        created_cycle.deal_id = str(baseline["id"])
                        created_cycle.external_progress = dict(baseline.get("progress") or {})
                        created_cycle.record_buy_fill(int(baseline["quantity"]), float(baseline["cost"]))
                        self.trade_state.save(created_cycle)
            cycle = self.trade_state.record_buy_fill(intent.trade_id, filled, price, fee,
                                                     order_id=intent.id if managed_buy(intent) else "")
            if cycle and (not previous or previous.entry_quantity == 0):
                self._emit_trade_event("OPEN", cycle, intent)
        else:
            previous = self.trade_state.get(intent.trade_id)
            if previous and previous.open_quantity > 0 and intent.remaining_quantity >= previous.open_quantity:
                current = self.queue.get(intent.id)
                if current:
                    self.queue._update(intent.id, details={**current.details, "parent_full_exit": True})
            keep_open = any(item.trade_id == intent.trade_id and item.side == "BUY" and item.status not in FINAL_STATUSES for item in self.queue.list_all())
            cycle = self.trade_state.record_sell_fill(intent.trade_id, filled, price, fee, keep_open=keep_open)
            if (self.rule_state and previous and cycle
                    and previous.open_quantity > 0 and cycle.open_quantity == 0):
                self.rule_state.record_session_cross_fill(
                    intent.symbol, intent.execution_mode, order_id=intent.id, side="SELL",
                )
            if mark_events:
                self._mark_exit_events(intent)
                cycle = self.trade_state.get(intent.trade_id) or cycle
            if cycle and previous and previous.open_quantity > 0 and cycle.status == "CLOSED":
                self._emit_trade_event("CLOSED", cycle, intent)

    def _emit_trade_event(self, event: str, cycle: TradeCycle, intent: OrderIntent) -> None:
        if self._deferred_events is not None:
            self._deferred_events.append((event, cycle, intent))
            return
        if not self.trade_event_callback:
            return
        try:
            self.trade_event_callback(str(event or "").upper(), cycle, intent)
        except Exception:
            # Notification failures must never interrupt broker reconciliation.
            return

    def _mark_exit_events(self, intent: OrderIntent) -> None:
        events = [value for value in str(intent.reason or "").upper().split("+") if value]
        if self.trade_state:
            for event in events:
                self.trade_state.mark_exit_once(intent.trade_id, event)
        if self.rule_state and events:
            details = intent.details if isinstance(intent.details, dict) else {}
            if "INDICATOR_EXIT" in events and details.get("indicator_exit_episode"):
                self.rule_state.save_indicator_exit_state(intent.symbol, intent.trade_id, {},
                    filled_episode=int(details["indicator_exit_episode"]))
            anchors = [float(details.get(key, 0) or 0) for key in ("current_price", "protection_handoff_price")]
            trigger_price = min((price for price in anchors if math.isfinite(price) and price > 0), default=0.0)
            if self.quote_provider:
                try:
                    current_quote = self.quote_provider(intent.symbol)
                    if quote_is_fresh(current_quote, intent.symbol):
                        observed = board_price((current_quote or {}).get("price", trigger_price))
                        trigger_price = min(trigger_price, observed) if trigger_price > 0 else observed
                except Exception:
                    # A quote outage cannot roll back a confirmed broker fill.
                    pass
            current_intent = self.queue.get(intent.id)
            self.rule_state.mark_protection_done(
                intent.symbol,
                intent.trade_id,
                events,
                trigger_peak_pct=float(details.get("normal_trigger_peak_pct", 0.0) or 0.0),
                rearm_mfe_pct=float(details.get("normal_rearm_after_pct", 0.0) or 0.0),
                execution_id=intent.id,
                stage=str(details.get("protection_stage", "ARM")),
                trigger_price=trigger_price,
                trigger_level=float(details.get("normal_trigger_price", 0) or 0),
                completed=bool(current_intent and current_intent.status in FINAL_STATUSES),
            )

    def account_snapshot(self, mode: str, *, force: bool = False) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        if str(mode).upper() == "PAPER":
            return self.paper.get_balance(), self.paper.get_positions(), self.paper.get_orders()
        if config.VIKING_MODE:
            return {}, [], []
        if force:
            return (self.real.get_balance(force=True) or {}, self.real.get_positions(force=True),
                    self.real.get_orders(force=True))
        return self.real.get_balance() or {}, self.real.get_positions(), self.real.get_orders()

    def _parent_buy_exit(self, item: OrderIntent, *, include_local_exits: bool = False) -> str:
        """Return the closing SELL of this exact parent, never another book/trade."""
        if item.side != "BUY" or not item.trade_id or not self.trade_state:
            return ""
        cycle = self.trade_state.get(item.trade_id)
        if (not cycle or cycle.symbol != item.symbol or cycle.execution_mode != item.execution_mode
                or (item.loan_package_id and item.loan_package_id != cycle.loan_package_id)):
            return ""
        if item.details.get("parent_exit_order_id"):
            return str(item.details["parent_exit_order_id"])
        sales = [other for other in self.queue.list_all()
                 if other.side == "SELL" and other.trade_id == cycle.id
                 and other.symbol == item.symbol and other.execution_mode == item.execution_mode
                 and (not other.loan_package_id or other.loan_package_id == cycle.loan_package_id)]
        for sale in sales:
            if sale.status in {"CANCELLED", "EXPIRED", "REJECTED", "FAILED"}:
                continue
            if sale.id in self._blocked_rechecks and not (sale.handed_off_at or sale.filled_quantity):
                continue
            if not include_local_exits and not (sale.handed_off_at or sale.filled_quantity):
                continue
            allocation = sale.details.get("exit_allocation") or {}
            full = (sale.details.get("parent_full_exit") or
                    allocation.get("requested_pct", 0) >= 100 or
                    (allocation.get("held_quantity", 0) > 0 and
                     sale.quantity >= allocation["held_quantity"]) or
                    (cycle.open_quantity > 0 and sale.remaining_quantity >= cycle.open_quantity))
            if full and (sale.status not in FINAL_STATUSES or sale.filled_quantity):
                return sale.id
        if cycle.status == "CLOSED" or (cycle.sold_quantity > 0 and cycle.open_quantity == 0):
            return "PARENT_CLOSED"
        return ""

    def _manage_parent_buys(self, mode: str, *, include_local_exits: bool = False) -> None:
        """Stop children of a closing parent, retaining every fill until reconciliation.

        Cancellation is durable, scoped to broker IDs and retried at most once
        per 30 seconds. A cancel ACK/timeout is never a terminal fill snapshot.
        No network operation is performed inside the ledger transaction.
        """
        broker = self.paper if mode == "PAPER" else self.real
        for item in self.queue.list_all():
            if item.execution_mode != mode or item.side != "BUY":
                continue
            exit_id = self._parent_buy_exit(item, include_local_exits=include_local_exits)
            if not exit_id:
                continue
            message = "THOÁT HẾT LƯỢT MẸ · hủy BUY dư"
            with self.database:
                current = self.queue.get(item.id)
                if not current:
                    continue
                details = {**current.details, "buy_remainder_closed": True, "parent_exit_order_id": exit_id}
                if details != current.details:
                    current = self.queue._update(item.id, details=details)
                sale = self.queue.get(exit_id)
                if sale and not sale.details.get("parent_full_exit"):
                    self.queue._update(sale.id, details={**sale.details, "parent_full_exit": True})
            if current.status in FINAL_STATUSES:
                continue
            if self._cancel_unsent_order(current, message):
                continue
            # Old broker IDs can be reused today. Only history may terminate
            # yesterday's order; never send a cancellation against that ID.
            today = datetime.fromtimestamp(self.queue._now(), VN_TZ).date().isoformat()
            ids = set() if submitted_day(current) != today else {
                value for value in [current.broker_order_id, *current.broker_order_ids] if value
                and (current.details.get("broker_progress", {}).get(value) or {}).get("status") not in FINAL_STATUSES}
            if current.status != "CANCEL_PENDING" or not current.cancel_requested:
                self.queue.mark_broker_cancelled(current.id, message + " · CHỜ ĐỐI SOÁT HỦY")
            if not ids or (mode == "REAL" and not broker.has_trading_token()):
                note = message + (" · CHỜ TOKEN" if ids else " · CHỜ ĐỐI SOÁT ID/LỊCH SỬ")
                if current.result != note:
                    self.queue._update(current.id, result=note)
                continue
            for broker_id in sorted(ids):
                current = self.queue.get(item.id)
                attempts = dict(current.details.get("parent_cancel_attempts") or {})
                now = self.queue._now()
                if broker_id in attempts and now - float(attempts[broker_id]) < 30:
                    continue
                attempts[broker_id] = now
                self.queue._update(current.id, details={**current.details, "parent_cancel_attempts": attempts})
                try:
                    result = broker.cancel_order(broker_id)
                    note = result.message or result.error or result.status
                except Exception:
                    note = "Chưa rõ kết quả hủy; chờ đối soát"
                self.queue._update(current.id, result=message + " · " + note)
        self._drain_parent_exit_fills(mode)

    def _drain_parent_exit_fills(self, mode: str) -> None:
        """Late BUY fills stay in the same parent and its full-exit request.

        Only a completed full SELL can be extended, after every BUY child is
        terminal. Existing T+2, RECHECK, token and BOT policies still apply.
        Cancelled/rejected exits are never resurrected.
        """
        if not self.trade_state:
            return
        closed = []
        with self.database:
            orders = self.queue.list_all()
            for buy in orders:
                if buy.side != "BUY" or buy.execution_mode != mode:
                    continue
                exit_id = buy.details.get("parent_exit_order_id")
                sale = self.queue.get(exit_id) if exit_id else None
                cycle = self.trade_state.get(buy.trade_id) if exit_id else None
                if (cycle and cycle.execution_mode == mode and cycle.status == "OPEN"
                        and cycle.open_quantity == 0 and cycle.sold_quantity > 0 and not any(
                            other.trade_id == cycle.id and other.execution_mode == mode
                            and other.status not in FINAL_STATUSES for other in self.queue.list_all())):
                    cycle.status, cycle.closed_at = "CLOSED", self.queue._now()
                    self.trade_state.save(cycle)
                    closed.append((cycle, sale or buy))
                if not sale or sale.execution_mode != mode or sale.status != "FILLED" or not sale.details.get("parent_full_exit"):
                    continue
                if not cycle or cycle.open_quantity <= 0 or cycle.execution_mode != mode or sale.trade_id != cycle.id:
                    continue
                if any(other.trade_id == cycle.id and other.execution_mode == mode and other.status not in FINAL_STATUSES
                       for other in orders):
                    continue
                quantity = round_lot_down(cycle.open_quantity)
                if quantity <= 0:
                    continue
                progress = dict(sale.details.get("broker_progress") or {})
                if sale.broker_order_id and sale.broker_order_id not in progress:
                    progress[sale.broker_order_id] = {"filled": sale.broker_filled_quantity,
                        "notional": sale.broker_notional_logged, "fee": sale.broker_fee_logged,
                        "tax": sale.broker_tax_logged, "status": "FILLED"}
                self.queue._update(sale.id, status="WAITING_SETTLEMENT", quantity=sale.filled_quantity + quantity,
                    remaining_quantity=quantity, broker_order_id="",
                    broker_order_ids=list(dict.fromkeys(value for value in [*sale.broker_order_ids, sale.broker_order_id] if value)),
                    request_tag="", handed_off_at=0.0, claimed_at=0.0, working_quantity=0,
                    broker_filled_quantity=0, broker_fee_logged=0.0, broker_tax_logged=0.0,
                    broker_notional_logged=0.0, attempt=sale.attempt + 1, settlement_waited=True,
                    details={**sale.details, "parent_exit_drain": True, "broker_progress": progress},
                    result="THOÁT HẾT LƯỢT MẸ · chờ bán phần BUY vừa khớp khi hủy")
        for cycle, sale in closed:
            self._emit_trade_event("CLOSED", cycle, sale)

    def _prepare_buy_remainders(self, mode: str) -> list[OrderIntent]:
        """Continue an expired, partially executed BUY using the same logical ID.

        A terminal broker snapshot is mandatory. The next trading date comes
        from the broker calendar, never from an assumed weekday. Old broker IDs
        are archived before reuse because exchange IDs can repeat across days.
        """
        now = datetime.fromtimestamp(self.queue._now(), VN_TZ)
        changed = []
        for item in self.queue.list_all():
            if (item.execution_mode != mode or not managed_buy(item)
                    or item.cancel_requested or not 0 < item.filled_quantity < item.quantity
                    or item.status not in {"EXPIRED", "WAITING_REMAINDER"}
                    or item.details.get("buy_remainder_closed")
                    or (item.details.get("buy_watch") or {}).get("armed_order_id")):
                continue
            details = dict(item.details)
            price = item.limit_price if item.order_type == "LO" else float(details.get("remainder_limit_price", 0) or 0)
            progress = details.get("broker_progress") or {}
            ids = {value for value in [item.broker_order_id, *item.broker_order_ids] if value}
            if (not ids or not math.isfinite(price) or price <= 0
                    or any((progress.get(value) or {}).get("status") not in FINAL_STATUSES for value in ids)
                    or details.get("requested_replace") or details.get("fill_accounting_reconcile_required")):
                continue
            submitted_day = datetime.fromtimestamp(item.handed_off_at or item.claimed_at or item.created_at, VN_TZ).date().isoformat()
            origin = str(details.get("buy_remainder_origin_date") or submitted_day)
            details["buy_remainder_origin_date"] = origin
            # A terminal partial remains active and reserves its cash while the
            # calendar is unavailable, or while waiting for the next session.
            with self.database:
                current = self.queue.get(item.id)
                if not current or current.status != item.status or current.cancel_requested:
                    continue
                staged = self.queue._update(item.id, status="WAITING_REMAINDER", details=details,
                    result="MUA NỐT PHẦN DƯ · chờ ngày giao dịch và đối soát cuối cùng")
            if staged and item.status != "WAITING_REMAINDER":
                changed.append(staged)
            try:
                dates = sorted({str(value)[:10] for value in self.working_dates_provider()}) if self.working_dates_provider else []
            except Exception:
                continue
            if origin not in dates:
                continue
            future = [value for value in dates if value > origin]
            if not future:
                continue
            deadline = future[0]
            if now.date().isoformat() > deadline:
                details["buy_remainder_closed"] = True
                expired = self.queue._update(item.id, status="EXPIRED", details=details,
                    result="HẾT HIỆU LỰC · hết hạn mua nốt phần dư")
                if expired:
                    changed.append(expired)
                continue
            if now.date().isoformat() not in dates or now.date().isoformat() <= submitted_day:
                continue
            # Reconciliation must have read a terminal HISTORY snapshot after
            # the old session ended. An old POST ack is never sufficient.
            if any(not (progress.get(value) or {}).get("history_order_id") for value in ids):
                continue
            with self.database:
                current = self.queue.get(item.id)
                if not current or current.status != "WAITING_REMAINDER" or current.filled_quantity != item.filled_quantity:
                    continue
                cycle = self.trade_state.get(item.trade_id) if self.trade_state and item.trade_id else None
                if self.trade_state and (not cycle or cycle.status != "OPEN" or cycle.open_quantity <= 0
                                         or self._parent_buy_exit(item)):
                    details["buy_remainder_closed"] = True
                    self.queue._update(item.id, status="EXPIRED", details=details,
                        result="HẾT HIỆU LỰC · vị thế đã thoát hoặc đang thoát hết")
                    continue
                archive = list(details.get("buy_remainder_history") or [])
                archive.append({"date": submitted_day, "broker_order_id": item.broker_order_id,
                                "broker_progress": progress, "filled_quantity": item.filled_quantity})
                details.update(buy_remainder=True, buy_remainder_history=archive, broker_progress={},
                               reservation_price=price)
                details.pop("session_ema_cross", None)
                details.pop("ema_cross_override", None)
                details.pop("ema_cross_override_activation", None)
                details.pop("ema_cross_override_cross", None)
                details.pop("broker_order_type", None)
                expiry = datetime.fromisoformat(deadline).replace(hour=15, tzinfo=VN_TZ).timestamp()
                ready = self.queue._update(item.id, status="PENDING", order_type="LO", limit_price=price,
                    wait_for_trigger=False, allow_ato=False, allow_atc=False, details=details,
                    broker_order_id="", broker_order_ids=[], request_tag="", handed_off_at=0.0,
                    claimed_at=0.0, working_quantity=0, broker_filled_quantity=0,
                    broker_fee_logged=0.0, broker_tax_logged=0.0, broker_notional_logged=0.0,
                    attempt=item.attempt + 1, expires_at=expiry, buy_window_start="",
                    buy_window_end="", buy_window_date="", defer_expiry_until_eligible=False,
                    result=f"MUA NỐT PHẦN DƯ · KHỚP {item.filled_quantity}/{item.quantity} · CÒN {item.remaining_quantity}")
                if ready:
                    changed.append(ready)
        return changed

    def _prepare_zero_fill_watches(self, mode: str) -> None:
        candidates = [item for item in self.queue.list_all() if item.execution_mode == mode and zero_fill_candidate(item)
                      and not (item.details.get("buy_watch") or {}).get("session_date")]
        if not candidates:
            return
        try:
            dates = sorted({str(value)[:10] for value in self.working_dates_provider()}) if self.working_dates_provider else []
        except Exception:
            dates = []
        with self.database:
            for item in candidates:
                current = self.queue.get(item.id)
                if not current or not zero_fill_candidate(current):
                    continue
                watch = dict(current.details.get("buy_watch") or {})
                if watch.get("session_date"):
                    continue
                origin = submitted_day(current)
                future = [value for value in dates if value > origin]
                watch["origin_date"] = origin
                if origin in dates and future:
                    watch["session_date"] = future[0]
                    watch["visible_until"] = datetime.fromisoformat(future[0]).replace(hour=15, tzinfo=VN_TZ).timestamp()
                self.queue._update(current.id, details={**current.details, "buy_watch": watch})

    def _armed_origin_error(self, intent: OrderIntent) -> str:
        authorization = intent.details.get("operator_armed_buy") or {}
        if not authorization or intent.details.get("buy_remainder"):
            return ""
        origin = self.queue.get(str(authorization.get("origin_id", "")))
        if not origin or not zero_fill_candidate(origin):
            return "Lệnh gốc đã thay đổi hoặc có khớp; cần đối soát trước khi bật mua."
        progress = origin.details.get("broker_progress") or {}
        ids = {value for value in [origin.broker_order_id, *origin.broker_order_ids] if value}
        if not ids or any((progress.get(value) or {}).get("status") not in {"CANCELLED", "EXPIRED"}
                          or int((progress.get(value) or {}).get("filled", -1)) != 0 for value in ids):
            return "Chưa xác nhận lệnh gốc đã kết thúc và khớp 0; chờ đối soát."
        day = datetime.fromtimestamp(self.queue._now(), VN_TZ).date().isoformat()
        if day > submitted_day(origin) and any(not (progress.get(value) or {}).get("history_order_id") for value in ids):
            return "Chưa đối soát lịch sử cuối cùng của lệnh gốc; chưa bật mua."
        return ""

    def arm_zero_fill_buy(self, order_id: str, *, quantity: int, limit_price: float,
                          em_modes: list[str] | None = None, sl_enabled: bool | None = None) -> OrderIntent:
        """Turn an explicitly reviewed passive record into one new manual BUY."""
        original = self.queue.get(order_id)
        if not original:
            raise ValueError("Bản ghi đã hết hạn hoặc không còn tồn tại.")
        self.reconcile_working(original.execution_mode)
        self._prepare_zero_fill_watches(original.execution_mode)
        valid, reason, normalized = validate_quantity(quantity)
        if not valid:
            raise ValueError(reason)
        if not math.isfinite(limit_price) or limit_price <= 0:
            raise ValueError("Cần giá LO hợp lệ, lớn hơn 0.")
        with self.database:
            original = self.queue.get(order_id)
            if not original or not watch_armable(original, self.queue._now()):
                raise ValueError("Bản ghi đã được bật mua, đã thay đổi hoặc hết phiên lưu.")
            if self.queue.find_active(original.symbol, execution_mode=original.execution_mode):
                raise ValueError("Mã đang có lệnh chờ; không tạo thêm BUY trùng.")
            if self.trade_state and self.trade_state.active_for(original.symbol, original.execution_mode):
                raise ValueError("Mã đã có vị thế được quản lý; không bật lại từ bản ghi cũ.")
            watch = dict(original.details["buy_watch"])
            intent = OrderIntent.create(original.symbol, "BUY", normalized, "LO", limit_price=limit_price,
                execution_mode=original.execution_mode, source="MANUAL", trade_id=uuid.uuid4().hex,
                reason="OPERATOR_ARMED_BUY", em_modes=original.em_modes if em_modes is None else em_modes,
                sl_enabled=original.sl_enabled if sl_enabled is None else sl_enabled,
                sl_mode=original.sl_mode, sl_value=original.sl_value, tp_mode=original.tp_mode, tp_value=original.tp_value,
                entry_market_state=self.rule_state.confirmed_market_state() if self.rule_state else original.entry_market_state,
                entry_budget=normalized * limit_price * 1000.0,
                details={"reservation_price": limit_price, "operator_armed_buy": {
                    "origin_id": original.id, "session_date": watch["session_date"]}})
            problem = self._armed_origin_error(intent)
            if problem:
                raise ValueError(problem)
            intent.loan_package_id = original.loan_package_id
            intent.created_at = self.queue._now()
            intent.expires_at = float(watch["visible_until"])
            intent.buy_window_start, intent.buy_window_end = "09:00", "15:00"
            intent.buy_window_date = watch["session_date"]
            self.queue.add(intent)
            watch["armed_order_id"] = intent.id
            self.queue._update(original.id, details={**original.details, "buy_watch": watch})
            if self.rule_state:
                self.rule_state.discard_telegram_signal(original.symbol, original.execution_mode, signal_id=original.trade_id)
                self.rule_state.open_telegram_signal(intent.symbol, f"MANUAL_ARM:{intent.id}", price=limit_price,
                    market_state=intent.entry_market_state, signal_id=intent.trade_id, stream=intent.execution_mode)
            self._append_local_event({"ts": self.queue._now(), "intent": intent.to_dict(), "queue_status": "PENDING",
                "result": {"ok": True, "status": "PENDING", "message": "OPERATOR_ARMED_BUY", "raw": {}}})
        return intent

    def _finished_order_history(self, broker: Any, intent: OrderIntent, ids: set[str], *, force: bool = False) -> list[dict[str, Any]]:
        """Read late costs from history without polling a finished live ID."""
        history_reader = getattr(broker, "get_order_history", None)
        if not ids or not callable(history_reader):
            return []
        day = datetime.fromtimestamp(intent.handed_off_at or intent.claimed_at or intent.created_at, VN_TZ).strftime("%Y-%m-%d")
        now = time.time()
        cache = getattr(self, "_finished_histories", {})
        self._finished_histories = cache
        previous = cache.get(day)
        today_start = datetime.fromtimestamp(self.queue._now(), VN_TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        if previous is None or now - previous[0] >= (30 if force else 300) or (force and previous[0] < today_start):
            try:
                rows = list(history_reader(day, day) or [])
            except Exception:
                # A missing historical row/fee cannot undo a confirmed fill.
                # The adapter still records HTTP failures in API diagnostics.
                rows = []
            cache[day] = (now, rows)
        rows = cache[day][1]
        prefix = day.replace("-", "") + "_"
        matches = []
        for row in rows:
            raw_id = str(row.get("orderId", row.get("id", "")) or "")
            broker_id = raw_id[len(prefix):] if raw_id.startswith(prefix) else raw_id
            if broker_id not in ids or str(row.get("symbol", "")).upper() != intent.symbol:
                continue
            if str(row.get("side", "")).upper() not in ({"NB", "BUY"} if intent.side == "BUY" else {"NS", "SELL"}):
                continue
            if intent.loan_package_id and str(row.get("loanPackageId", "")) != intent.loan_package_id:
                continue
            # Date-prefixed IDs are normalized only within this queried day.
            matches.append({**row, "orderId": broker_id, "history_order_id": raw_id})
        return matches

    def reconcile_working(self, execution_mode: str) -> list[OrderIntent]:
        if config.VIKING_MODE and str(execution_mode or "PAPER").upper() != "PAPER":
            return []
        self.recover_results()
        mode = str(execution_mode or "PAPER").upper()
        broker = self.paper if mode == "PAPER" else self.real
        self._reconcile_remainder_costs(mode, broker)
        active = [
            intent
            for intent in self.queue.list_all()
            if intent.execution_mode == mode
            and (intent.status in {"WORKING", "PARTIAL", "UNKNOWN", "CANCEL_PENDING", "REPLACE_PENDING", "SENDING"} or bool(intent.broker_order_id) or bool(intent.broker_order_ids))
        ]
        # Do not poll DNSE /orders when Viking has nothing to reconcile.
        if not active:
            self._manage_parent_buys(mode)
            return []
        try:
            # Reuse the DNSE client's short order cache. Reconciliation runs
            # frequently, but the REST endpoint must not be hit every second.
            broker_orders = list(broker.get_orders() if mode == "PAPER" else broker.get_orders(force=False) or [])
        except Exception:
            broker_orders = []
        updated: list[OrderIntent] = []
        for intent in active:
            ids = {value for value in [intent.broker_order_id, *intent.broker_order_ids] if value}
            previous_day = (managed_buy(intent)
                            and datetime.fromtimestamp(intent.handed_off_at or intent.claimed_at or intent.created_at, VN_TZ).date()
                            < datetime.fromtimestamp(self.queue._now(), VN_TZ).date())
            matches = [row for row in ([] if previous_day else broker_orders) if (
                str(row.get("orderId", row.get("id", ""))) in ids
                or (intent.request_tag and intent.request_tag == str(row.get("remark", "") or ""))
            )]
            missing_ids = ids - {str(row.get("orderId", row.get("id", ""))) for row in matches}
            if intent.status in FINAL_STATUSES or previous_day or intent.status == "WAITING_REMAINDER":
                matches.extend(self._finished_order_history(broker, intent, missing_ids,
                    force=previous_day and intent.status not in FINAL_STATUSES))
                missing_ids = set()
            if hasattr(broker, "get_order_detail"):
                for broker_id in missing_ids:
                    row = broker.get_order_detail(broker_id)
                    if isinstance(row, dict) and row:
                        matches.append(row)
            for match in matches:
                if str(match.get("symbol", intent.symbol)).upper() != intent.symbol:
                    continue
                if match.get("side") and str(match["side"]).upper() not in ({"NB", "BUY"} if intent.side == "BUY" else {"NS", "SELL"}):
                    continue
                if intent.loan_package_id and str(match.get("loanPackageId", "")) != intent.loan_package_id:
                    continue
                digest = hashlib.sha256(json.dumps(match, sort_keys=True).encode()).hexdigest()
                broker_id = str(match.get("orderId", match.get("id", "")))
                # Deduplicate the current snapshot, not every snapshot ever
                # seen. A later fee correction may legitimately return to A
                # after A -> B, and must still have its own durable event.
                with self.database:
                    current = self.queue.get(intent.id)
                    if not current:
                        continue
                    progress = (current.details.get("broker_progress") or {}).get(broker_id) or {}
                    if progress.get("snapshot_digest") == digest:
                        continue
                    revision = int(progress.get("snapshot_revision", 0)) + 1
                    key = f"reconcile:{intent.id}:{intent.attempt}:{broker_id}:{revision}:{digest}"
                    payload = {"kind": "reconcile", "intent": current.to_dict(), "broker": match,
                               "snapshot_digest": digest, "snapshot_revision": revision}
                    self.database.put_result(key, payload)
                reconciled = self._apply_broker_row(key, payload)
                if reconciled:
                    updated.append(reconciled)
        updated.extend(self._prepare_buy_remainders(mode))
        self._prepare_zero_fill_watches(mode)
        self._manage_parent_buys(mode)
        return updated

    def _reconcile_remainder_costs(self, mode: str, broker: Any) -> None:
        """Keep late fees from archived attempts without confusing reused IDs."""
        if not self.trade_state:
            return
        for item in self.queue.list_all():
            if item.execution_mode != mode or not item.details.get("buy_remainder_history"):
                continue
            for index, archive in enumerate(item.details["buy_remainder_history"]):
                previous_progress = archive["broker_progress"]
                old = replace(item, handed_off_at=datetime.fromisoformat(archive["date"]).replace(tzinfo=VN_TZ).timestamp())
                for row in self._finished_order_history(broker, old, set(previous_progress)):
                    broker_id = str(row["orderId"])
                    absolute = int(row.get("fillQuantity", row.get("filledQuantity", 0)) or 0)
                    with self.database:
                        current = self.queue.get(item.id)
                        if not current:
                            break
                        details = dict(current.details)
                        histories = deepcopy(details["buy_remainder_history"])
                        previous = histories[index]["broker_progress"][broker_id]
                        if absolute != int(previous["filled"]):
                            if absolute > int(previous["filled"]):
                                details["fill_accounting_reconcile_required"] = broker_id
                                self.queue._update(item.id, status="UNKNOWN", details=details,
                                    result="BUY_REMAINDER_HISTORY_CHANGED: cần đối soát lượng khớp lệnh cũ")
                            continue
                        cost_row = row
                        if absolute > 0 and self.queue._broker_notional(row) <= 0:
                            cost_row = {**row, "price_unit": "VND", "averagePrice": float(previous["notional"]) / absolute}
                        fee, tax = self.queue._broker_costs(cost_row)
                        if not any(row.get(key) is not None for key in ("fee", "totalFee", "feeRate")):
                            fee = float(previous.get("fee", 0))
                        if not any(row.get(key) is not None for key in ("tax", "taxRate")):
                            tax = float(previous.get("tax", 0))
                        delta = fee + tax - float(previous.get("fee", 0)) - float(previous.get("tax", 0))
                        if fee == float(previous.get("fee", 0)) and tax == float(previous.get("tax", 0)):
                            continue
                        fee_delta, tax_delta = fee - float(previous.get("fee", 0)), tax - float(previous.get("tax", 0))
                        previous.update(fee=fee, tax=tax, cost_revision=int(previous.get("cost_revision", 0)) + 1)
                        details["buy_remainder_history"] = histories
                        self.queue._update(item.id, details=details)
                        self.trade_state.adjust_costs(item.trade_id, delta)
                        revision = previous["cost_revision"]
                        self.database.add_event({"event_id": f"remainder-cost:{item.id}:{archive['date']}:{broker_id}:{revision}",
                            "ts": time.time(), "intent": current.to_dict(), "queue_status": current.status,
                            "result": {"ok": True, "status": "COST_ADJUSTMENT", "order_id": broker_id,
                                       "message": "BROKER_COST_RECONCILED", "raw": {
                                           "fee": fee_delta, "tax": tax_delta,
                                           "fee_known": True, "tax_known": True}}})
        self.flush_events()

    def _apply_broker_row(self, key: str, payload: dict[str, Any]) -> OrderIntent | None:
        notifications: list[tuple[str, TradeCycle, OrderIntent]] = []
        event = None
        try:
            with self.database:
                if self.database.result_applied(key):
                    return None
                intent = self.queue.get(payload["intent"]["id"])
                if not intent:
                    raise RuntimeError("Broker result has no durable order")
                match = dict(payload["broker"])
                broker_id = str(match.get("orderId", match.get("id", intent.broker_order_id)) or intent.broker_order_id)
                self.database.bind_order(broker_id, intent.id)
                progress = (intent.details.get("broker_progress") or {}).get(broker_id)
                if progress is None:
                    progress = {"filled": intent.broker_filled_quantity, "notional": intent.broker_notional_logged, "fee": intent.broker_fee_logged, "tax": intent.broker_tax_logged} if broker_id == intent.broker_order_id else {}
                accounted_cycle = self.trade_state.get(intent.trade_id) if self.trade_state and intent.trade_id else None
                ledger_filled = (accounted_cycle.entry_quantity if intent.side == "BUY" else accounted_cycle.sold_quantity) if accounted_cycle else 0
                queued_filled = sum(
                    item.filled_quantity for item in self.queue.list_all()
                    if intent.trade_id and item.trade_id == intent.trade_id
                    and item.side == intent.side and item.execution_mode == intent.execution_mode
                )
                ledger_mismatch = bool(self.trade_state and intent.trade_id and queued_filled > ledger_filled)
                if ledger_mismatch or (int(progress.get("filled", 0)) > 0 and float(progress.get("notional", 0)) <= 0):
                    # A pre-fix account may already have advanced quantity
                    # without recording its fill. Its true ledger cannot be
                    # inferred from the next cumulative broker row alone.
                    # Quarantine it, keep the suspect capital reserved, and
                    # never silently finalize or replay a possibly applied fill.
                    details = dict(intent.details)
                    details["fill_accounting_reconcile_required"] = broker_id
                    details["unaccounted_fill_quantity"] = max(
                        int(details.get("unaccounted_fill_quantity", 0) or 0),
                        intent.filled_quantity if ledger_mismatch else int(progress.get("filled", 0)),
                    )
                    quarantined = self.queue._update(intent.id, status="UNKNOWN", details=details,
                        result="LEGACY_FILL_ACCOUNTING_UNVERIFIED: cần đối soát sổ vị thế")
                    self.database.mark_applied(key)
                    return quarantined
                absolute = int(match.get("fillQuantity", match.get("filledQuantity", 0)) or 0)
                if absolute < int(progress.get("filled", 0)):
                    self.database.mark_applied(key)
                    return None
                delta = max(0, absolute - int(progress.get("filled", 0)))
                notional = self.queue._broker_notional(match)
                if (absolute > 0 and notional <= 0) or (delta and notional <= float(progress.get("notional", 0))):
                    # Do not poison replay with an incomplete broker snapshot.
                    # Keep tracking the order; a later complete detail is a new
                    # inbox item and supplies the authoritative fill price.
                    self.database.mark_applied(key)
                    return None
                fee_known = any(match.get(name) is not None for name in ("fee", "totalFee", "feeRate"))
                tax_known = any(match.get(name) is not None for name in ("tax", "taxRate"))
                if not fee_known:
                    match["fee"] = progress.get("fee", 0)
                if not tax_known:
                    match["tax"] = progress.get("tax", 0)
                fee, tax = self.queue._broker_costs(match)
                fee_delta, tax_delta = fee - float(progress.get("fee", 0)), tax - float(progress.get("tax", 0))
                self._deferred_events = notifications
                reconciled, delta = self.queue.reconcile_broker(intent, match)
                if reconciled:
                    details = dict(reconciled.details)
                    recorded = dict(details.get("broker_progress") or {})
                    recorded[broker_id] = {**recorded.get(broker_id, {}),
                        "fee_known": (fee_known and absolute > 0) or bool(progress.get("fee_known")),
                        "tax_known": (tax_known and absolute > 0) or bool(progress.get("tax_known"))}
                    if payload.get("snapshot_digest"):
                        recorded[broker_id].update(snapshot_digest=payload["snapshot_digest"],
                                                   snapshot_revision=payload["snapshot_revision"])
                    details["broker_progress"] = recorded
                    reconciled = self.queue._update(intent.id, details=details)
                if delta:
                    delta_raw = {**match, "price_unit": "VND", "fillQuantity": delta, "averagePrice": (notional - float(progress.get("notional", 0))) / delta, "fee": max(0, fee_delta + tax_delta), "tax": 0,
                                 "fee_known": fee_known, "tax_known": tax_known, "fill_delta_quantity": delta}
                    result = BrokerOrderResult(True, str(match.get("orderStatus", "")), order_id=broker_id, raw=delta_raw)
                    self._record_trade_fill(intent, result, delta, mark_events=True)
                    result.raw.update(fee=fee_delta, tax=tax_delta)
                    if fee_delta + tax_delta < 0 and self.trade_state:
                        self.trade_state.adjust_costs(intent.trade_id, fee_delta + tax_delta)
                    event_intent = intent.to_dict()
                    event_intent.update(filled_quantity=delta, remaining_quantity=reconciled.remaining_quantity if reconciled else 0)
                    event = {"ts": time.time(), "event_id": key, "intent": event_intent, "queue_status": reconciled.status if reconciled else "", "result": {**asdict(result), "message": "BROKER_FILL_RECONCILED", "status_code": 200}}
                elif fee_delta + tax_delta and self.trade_state:
                    self.trade_state.adjust_costs(intent.trade_id, fee_delta + tax_delta)
                    event_intent = intent.to_dict()
                    event_intent["filled_quantity"] = 0
                    event = {"ts": time.time(), "event_id": key, "intent": event_intent, "queue_status": reconciled.status if reconciled else "",
                             "result": {"ok": True, "status": "COST_ADJUSTMENT", "order_id": broker_id, "message": "BROKER_COST_RECONCILED", "error": "", "status_code": 200,
                                        "raw": {"fee": fee_delta, "tax": tax_delta, "fee_known": fee_known, "tax_known": tax_known}}}
                elif int(progress.get("filled", 0)) > 0 and ((fee_known and not progress.get("fee_known"))
                                            or (tax_known and not progress.get("tax_known"))):
                    # Zero can be an authoritative broker fee, distinct from
                    # an omitted field. Record that confirmation once; no fill
                    # or monetary adjustment is made by this audit event.
                    event_intent = intent.to_dict()
                    event_intent["filled_quantity"] = 0
                    event = {"ts": time.time(), "event_id": key, "intent": event_intent,
                             "queue_status": reconciled.status if reconciled else "",
                             "result": {"ok": True, "status": "COST_ADJUSTMENT", "order_id": broker_id,
                                        "message": "BROKER_COST_CONFIRMED", "error": "", "status_code": 200,
                                        "raw": {"fee": 0, "tax": 0, "fee_known": fee_known, "tax_known": tax_known}}}
                if intent.side == "BUY" and reconciled and reconciled.status in FINAL_STATUSES and self.trade_state:
                    cycle = self.trade_state.get(intent.trade_id)
                    if cycle and cycle.status == "OPEN" and cycle.open_quantity == 0 and not any(item.trade_id == cycle.id and item.side == "BUY" and item.status not in FINAL_STATUSES for item in self.queue.list_all()):
                        cycle.status, cycle.closed_at = "CLOSED", time.time()
                        self.trade_state.save(cycle)
                        closing = self.queue.get(reconciled.details.get("parent_exit_order_id", ""))
                        self._emit_trade_event("CLOSED", cycle, closing or reconciled)
                if (not delta and intent.side == "SELL" and reconciled
                        and reconciled.status in FINAL_STATUSES and reconciled.filled_quantity > 0):
                    # A cancellation can finish a partial SELL with no new fill.
                    # Its completion anchor is durable and counted only once.
                    self._mark_exit_events(reconciled)
                if event:
                    self.database.add_event(event)
                self.database.mark_applied(key)
        finally:
            self._deferred_events = None
        if event:
            self.flush_events()
        for args in notifications:
            self._emit_trade_event(*args)
        return reconciled

    def _external_costs(self, row: dict[str, Any], previous: dict[str, Any]) -> dict[str, float]:
        has_fee = any(key in row for key in ("fee", "totalFee", "feeRate"))
        has_tax = any(key in row for key in ("tax", "taxRate"))
        if "cost" in previous and not {"fee", "tax"}.issubset(previous) and not (has_fee and has_tax):
            # Older versions retained only the sum. A partial cost snapshot
            # cannot tell us its fee/tax split; retain the accounted total
            # until both components arrive rather than inventing that split.
            return {"cost": float(previous["cost"])}
        fee, tax = self.queue._broker_costs(row)
        if not has_fee:
            fee = float(previous.get("fee", 0))
        if not has_tax:
            tax = float(previous.get("tax", 0))
        return {"cost": fee + tax, "fee": fee, "tax": tax}

    def _reconcile_external_costs(self, broker_orders: list[dict[str, Any]]) -> None:
        if not self.trade_state:
            return
        by_id = {str(row.get("orderId", row.get("id", ""))): row for row in broker_orders}
        for stored in self.trade_state.list_cycles():
            if stored.execution_mode != "REAL" or not stored.external_progress:
                continue
            with self.database:
                cycle = self.trade_state.get(stored.id)
                for broker_id, previous in list(cycle.external_progress.items()):
                    row = by_id.get(broker_id)
                    if not row or str(row.get("symbol", "")).upper() != cycle.symbol or (cycle.loan_package_id and str(row.get("loanPackageId", "")) != cycle.loan_package_id):
                        continue
                    if int(row.get("fillQuantity", 0) or 0) != int(previous.get("filled", 0)) or not any(key in row for key in ("fee", "totalFee", "feeRate", "tax", "taxRate")):
                        continue
                    cost_fields = self._external_costs(row, previous)
                    cost = cost_fields["cost"]
                    delta = cost-float(previous.get("cost", 0))
                    if any(previous.get(name) != value for name, value in cost_fields.items()):
                        previous.update(cost_fields)
                        self.trade_state.save(cycle)
                    if not delta:
                        continue
                    self.trade_state.adjust_costs(cycle.id, delta)
                    cycle = self.trade_state.get(cycle.id)
                    synthetic = OrderIntent.create(cycle.symbol, "BUY" if str(row.get("side", "")).upper() in {"BUY", "NB"} else "SELL", int(previous.get("filled", 0)) or 100, "MARKET", execution_mode="REAL", source="EXTERNAL_DNSE", trade_id=cycle.id)
                    synthetic.status = "FILLED"
                    self.database.add_event({"event_id": f"external-cost:{cycle.id}:{broker_id}:{uuid.uuid4().hex}", "ts": time.time(), "intent": synthetic.to_dict(), "queue_status": "FILLED",
                        "result": {"ok": True, "status": "COST_ADJUSTMENT", "order_id": broker_id, "message": "BROKER_COST_RECONCILED", "raw": {"fee": delta, "tax": 0}}})
        self.flush_events()

    def reconcile_external_sells(
        self,
        positions: list[dict[str, Any]],
        broker_orders: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Sync opted-in Deals, including BUY/SELL outside Viking.

        A successful quantity snapshot alone never invents a fill or its price.
        Cumulative order progress is consumed once per ID, not once per poll.
        """
        if config.VIKING_MODE:
            return []
        if not self.trade_state or not isinstance(positions, list):
            return []
        self._reconcile_external_costs(broker_orders)
        results = []
        own_ids = self.database.owned_order_ids() | {value for item in self.queue.list_all() for value in
                   [item.broker_order_id, *item.broker_order_ids] if value}
        for cycle in self.trade_state.list_cycles():
            if cycle.execution_mode != "REAL" or cycle.status != "OPEN":
                continue
            latest_cycle_snapshot = cycle.to_dict()
            if time.time() - cycle.opened_at < 15:
                continue
            peers = [value for value in self.trade_state.active_positions(cycle.symbol, "REAL")
                     if not cycle.loan_package_id or not value.loan_package_id or value.loan_package_id == cycle.loan_package_id]
            if len(peers) > 1 and (not cycle.deal_id or any(
                    value.id != cycle.id and (not value.deal_id or value.deal_id == cycle.deal_id) for value in peers)):
                held = sum(position_quantity(row) for row in positions if str(row.get("symbol", "")).upper() == cycle.symbol
                           and (not cycle.loan_package_id or str(row.get("loanPackageId", "")) == cycle.loan_package_id))
                if held < sum(value.open_quantity for value in peers):
                    results.append({"status": "RECONCILE_REQUIRED", "symbol": cycle.symbol, "trade_id": cycle.id,
                                    "reason": "Snapshot gộp thiếu cổ; chưa xác định vị thế của SELL ngoài app"})
                continue  # An unscoped external SELL must never be applied to every owned BUY.
            matching = [row for row in positions if str(row.get("symbol", "")).upper() == cycle.symbol]
            if not cycle.loan_package_id and isinstance(self.real, DNSEClient):
                try:
                    cycle.loan_package_id = str(self.real.cash_package(cycle.symbol)["id"])
                except Exception as exc:
                    results.append({"status": "RECONCILE_REQUIRED", "symbol": cycle.symbol, "reason": str(exc)})
                    continue
            if cycle.loan_package_id:
                matching = [row for row in matching if str(row.get("loanPackageId", "")) == cycle.loan_package_id]
            same_package = matching
            if cycle.deal_id and matching:
                bound = [row for row in matching
                         if str(row.get("id", row.get("positionId", "")) or "") == cycle.deal_id]
                if not bound:
                    results.append({"status": "RECONCILE_REQUIRED", "symbol": cycle.symbol,
                                    "trade_id": cycle.id, "reason": "Chưa thấy Deal đã gắn trong snapshot; không chọn Deal khác"})
                    continue
                matching = bound
            elif not cycle.deal_id:
                active = [row for row in matching if position_quantity(row) > 0]
                if active:
                    matching = active  # A closed old Deal is not another active holding.
            if len(matching) > 1:
                results.append({"status": "RECONCILE_REQUIRED", "symbol": cycle.symbol,
                                "trade_id": cycle.id, "reason": "Không xác định duy nhất Deal được quản lý"})
                continue
            if matching:
                cycle.deal_id = str(matching[0].get("id", matching[0].get("positionId", cycle.deal_id)) or cycle.deal_id)
            has_peer_deal = any(position_quantity(row) > 0
                                and str(row.get("id", row.get("positionId", "")) or "") != cycle.deal_id
                                for row in same_package)
            actual = sum(position_quantity(row) for row in matching)
            # Unknown local hand-offs must first be bound/reconciled. They are
            # not reclassified as somebody else's external trade.
            if any(item.execution_mode == "REAL" and item.symbol == cycle.symbol
                   and item.status in {"SENDING", "UNKNOWN"}
                   for item in self.queue.list_all()):
                continue
            orders = list(broker_orders)
            if actual != cycle.open_quantity and hasattr(self.real, "get_order_history"):
                start_date = time.strftime("%Y-%m-%d", time.localtime(cycle.opened_at))
                end_date = time.strftime("%Y-%m-%d")
                cache_key = (start_date, end_date)
                cache = getattr(self, "_external_histories", {})
                cached_at, cached_rows = cache.get(cache_key, (0, []))
                if time.time() - cached_at >= 15:
                    try:
                        cached_rows = list(self.real.get_order_history(start_date, end_date) or [])
                    except Exception:
                        cached_rows = []
                    cache[cache_key] = (time.time(), cached_rows)
                    self._external_histories = cache
                orders.extend(cached_rows)
            unique = {}
            for row in orders:
                broker_id = str(row.get("orderId", row.get("id", "")) or "")
                if not broker_id or broker_id in own_ids or str(row.get("remark", "")).startswith("V2:"):
                    continue
                if str(row.get("symbol", "")).upper() != cycle.symbol:
                    continue
                if cycle.loan_package_id and str(row.get("loanPackageId", "")) != cycle.loan_package_id:
                    continue
                order_deal = str(row.get("dealId", row.get("positionId", "")) or "")
                if cycle.deal_id and order_deal and order_deal != cycle.deal_id:
                    continue
                if has_peer_deal and not order_deal:
                    continue  # An unscoped external fill cannot be assigned between active Deals.
                from .validation import timestamp_value
                observed = timestamp_value(row.get("modifiedDate", row.get("updatedAt", row.get("createdDate", row.get("createdAt")))))
                if not observed or observed < cycle.opened_at:
                    continue
                previous_row = unique.get(broker_id)
                if not previous_row or int(row.get("fillQuantity", 0) or 0) > int(previous_row.get("fillQuantity", 0) or 0):
                    unique[broker_id] = row
            changes = []
            projected = cycle.open_quantity
            progress = dict(cycle.external_progress)
            for broker_id, row in sorted(unique.items(), key=lambda item: timestamp_value(item[1].get("modifiedDate", item[1].get("createdDate")))):
                previous = progress.get(broker_id, {})
                filled = int(row.get("fillQuantity", row.get("filledQuantity", 0)) or 0)
                delta = filled - int(previous.get("filled", 0))
                if delta <= 0:
                    continue
                side = str(row.get("side", "")).upper()
                if side not in {"NB", "BUY", "NS", "SELL"}:
                    continue
                if cycle.independent_entry and side in {"NB", "BUY"}:
                    continue  # Outside BUYs never increase an independent position's cost or quantity.
                notional = self.queue._broker_notional(row)
                delta_notional = notional - float(previous.get("notional", 0))
                if delta_notional <= 0:
                    continue
                cost_fields = self._external_costs(row, previous)
                delta_cost = cost_fields["cost"] - float(previous.get("cost", 0))
                is_buy = side in {"NB", "BUY"}
                projected += delta if is_buy else -delta
                changes.append((broker_id, row, delta, delta_notional / delta / 1000, delta_cost, is_buy))
                progress[broker_id] = {"filled": filled, "notional": notional, **cost_fields}
            if projected != actual or projected < 0:
                results.append({"status": "RECONCILE_REQUIRED", "symbol": cycle.symbol,
                                "quantity": actual, "trade_id": cycle.id,
                                "reason": "Số cổ và lịch sử fill chưa đối soát được; không đoán giao dịch"})
                continue
            if not changes:
                if matching:
                    from .portfolio import position_cost
                    broker_cost = position_cost(matching[0])
                    if broker_cost > 0:
                        cycle.sync_remaining_cost(broker_cost)
                    with self.database:
                        current = self.trade_state.get(cycle.id)
                        if current and current.to_dict() == latest_cycle_snapshot:
                            self.trade_state.save(cycle)
                continue
            events = []
            with self.database:
                latest = self.trade_state.get(cycle.id)
                if not latest or latest.to_dict() != latest_cycle_snapshot:
                    continue
                cycle.external_progress = progress
                for broker_id, row, delta, price, cost, is_buy in changes:
                    if is_buy:
                        cycle.record_buy_fill(delta, price, cost)
                    else:
                        if delta > cycle.open_quantity:
                            raise RuntimeError("External SELL exceeds managed Deal")
                        cycle.record_sell_fill(delta, price, cost)
                        cycle.mark_exit_once("EXTERNAL_SELL")
                    if cost < 0:
                        # TradeCycle fill methods accept nonnegative charges;
                        # cumulative broker refunds are a separate adjustment.
                        cycle.fees_paid = max(0.0, cycle.fees_paid + cost)
                        cycle.refresh_pnl()
                    synthetic = OrderIntent.create(cycle.symbol, "BUY" if is_buy else "SELL", delta,
                                                   "MARKET", execution_mode="REAL", source="EXTERNAL_DNSE",
                                                   trade_id=cycle.id, action="OPEN" if is_buy else "CLOSE")
                    synthetic.loan_package_id, synthetic.deal_id = cycle.loan_package_id, cycle.deal_id
                    synthetic.broker_order_id = broker_id
                    synthetic.details["fill_price"] = price
                    synthetic.status, synthetic.filled_quantity, synthetic.remaining_quantity = "FILLED", delta, 0
                    event_id = f"external:{cycle.id}:{broker_id}:{progress[broker_id]['filled']}"
                    events.append({"event_id": event_id, "ts": time.time(), "intent": synthetic.to_dict(),
                                   "queue_status": "FILLED", "result": {"ok": True, "status": "FILLED", "order_id": broker_id,
                                   "message": "EXTERNAL_FILL_RECONCILED", "error": "", "status_code": 200,
                                   "raw": {**row, "fillQuantity": delta, "averagePrice": price * 1000, "fee": cost, "tax": 0}}})
                # A later external BUY must not inherit an intermediate CLOSED
                # marker from an earlier SELL in the same reconciliation batch.
                cycle.status = "OPEN" if cycle.open_quantity else "CLOSED"
                if cycle.status == "OPEN":
                    cycle.closed_at = 0
                if matching:
                    from .portfolio import position_cost
                    broker_cost = position_cost(matching[0])
                    if broker_cost > 0:
                        cycle.sync_remaining_cost(broker_cost)
                self.trade_state.save(cycle)
                for event in events:
                    self.database.add_event(event)
                if any(not change[-1] for change in changes):
                    for intent in self.queue.list_all():
                        if intent.trade_id == cycle.id and intent.side == "SELL" and intent.status in {"PENDING", "WAITING_TOKEN", "WAITING_SETTLEMENT", "PAUSED"}:
                            self.queue.cancel_local(intent.id)
                    seconds = float(self.manual_sell_pause_seconds_provider() or 0) if self.manual_sell_pause_seconds_provider else 0
                    if self.rule_state and seconds > 0:
                        self.rule_state.start_entry_pause("REAL", seconds, reason="EXTERNAL_SELL", symbol=cycle.symbol)
                        self.cancel_unsubmitted_bot_buys("REAL", reason="Khóa BUY sau SELL ngoài DNSE")
            self.flush_events()
            for event in events:
                synthetic = OrderIntent.from_dict(event["intent"])
                self._emit_trade_event("EXTERNAL_BUY" if synthetic.side == "BUY" else "EXTERNAL_SELL", cycle, synthetic)
            results.append({"status": "RECONCILED", "symbol": cycle.symbol, "quantity": sum(change[2] for change in changes), "remaining_quantity": cycle.open_quantity, "trade_id": cycle.id})
        return results
