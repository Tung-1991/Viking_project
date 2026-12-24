from __future__ import annotations

from datetime import datetime, timedelta
from dataclasses import replace
from copy import deepcopy
from collections import deque
import csv
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import uuid
from tkinter import messagebox, ttk, filedialog
from typing import Any, Callable

import customtkinter as ctk

from ..backtest.window import BacktestPopup
from ..backtest.data import HistoricalDataStore

from .. import config
from ..branding import APP_NAME
from ..config import AppSettings, save_settings
from ..connections.dnse.client import BrokerSnapshotError, DNSEClient
from ..connections.telegram import SignalTelegramService, TelegramClient
from ..connections.window import ConnectionPopup
from ..connections.dnse.snapshot_health import (
    FAST_POLL_SECONDS, IDLE_ALERT_SECONDS, IDLE_POLL_SECONDS,
    account_poll_interval, error_summary, snapshot_failure_summary,
    end_of_day_order_pause, safe_detail, OHLC_ALERT_SECONDS,
    secdef_failures, secdef_failure_summary,
)
from ..exit_modes import EXIT_MODE_LABELS
from ..models import BrokerOrderResult, OrderIntent, StrategyDecision, TradeCycle
from ..rules.window import RuleSettingsPopup
from ..services.signal_coordinator import (
    BuyAttempt,
    BuySlotAllocator,
    coordinate_buy_decisions,
    decision_signal_time,
    is_terminal_buy_block,
)
from ..services.indicator_comparison import DNSEIndicatorNormalizer
from ..services.signal_trace import SignalTraceStore, compare_entry
from ..rules.observations import exit_conditions
from ..rules.ema_memory import memory_fields
from ..rules.protection import sale_quantity, PROTECTION_EVENTS, policy_for_stage, protection_stages
from ..rules.state import ORDER_PROGRESS_KINDS, ORDER_PROGRESS_URGENT
from ..trading.quote_boards import MATCHED_DATA_POLICY
from ..trading.market import VN_TZ, market_phase, market_session_clock, normalize_exchange
from ..trading.portfolio import (
    PortfolioContextBuilder, account_price, available_to_sell, cash_from_balance,
    position_quantity, sell_quantity_for_fraction, validate_quantity,
)
from ..trading.validation import decision_is_fresh, decisions_for_mode, quote_is_fresh
from ..trading.buy_watch import managed_buy
from .view import (
    COL_GRAY, COL_GREEN, COL_MUTED, COL_PREVIEW_TEXT, COL_RED, COL_SURFACE_2,
    COL_TEXT, COL_TITLE, COL_WARN, _cash, _compact_vnd, _display_price, _number,
    _price_unit, _order_form_key, _render_order_notice,
)
from .info import InfoPopup
from .loss_preview import loss_lock_key, loss_lock_kwargs
from .whipsaw_preview import whipsaw_preview_key
from .quote_direction import quote_background
from .trade_history import history_datetime
from .account_money import account_money, account_money_hint, account_valuation_quotes, close_quote_from_ohlc, displayed_account_snapshot, guarded_nav_display, market_display_quote
from ..services.technical_notifications import notification_session, technical_delivery, TECHNICAL_CATEGORIES
from ..services.runtime import capture_process_output
from .windows import (
    FONT_KEY,
    FONT_MONO_VALUE,
    FONT_VALUE,
    DataTablePopup,
    HistoryPopup,
    _HoverHint,
    _window,
    fit_label_text,
    minimize_popup,
)

# One list so a new tactic never has to be remembered in four separate places.
EM_TACTICS: tuple[tuple[str, str], ...] = (
    ("TP", EXIT_MODE_LABELS["TP"]),
    ("NORMAL", EXIT_MODE_LABELS["NORMAL"]),
    ("IND_EXIT", EXIT_MODE_LABELS["IND_EXIT"]),
)
EM_LABELS: dict[str, str] = dict(EM_TACTICS)
SIGNAL_HISTORY_ROW_LIMIT = 250
HISTORY_DAY_LIMIT = 7


class DashboardActionsMixin:
    @staticmethod
    def _order_progress_signature(intent: OrderIntent) -> tuple[Any, ...]:
        return (
            intent.status, intent.quantity, intent.filled_quantity,
            intent.remaining_quantity, intent.limit_price, intent.broker_order_id,
            intent.attempt,
        )

    def _log_order_progress(self, intent: OrderIntent) -> None:
        """Display persisted order progress, never treat a POST ack as a fill."""
        states = getattr(self, "_order_log_states", {})
        self._order_log_states = states
        key = (intent.execution_mode, intent.id)
        signature = DashboardActionsMixin._order_progress_signature(intent)
        if states.get(key) == signature:
            return
        states[key] = signature
        label = {
            "PENDING": "CHỜ GỬI", "WAITING_TOKEN": "CHỜ OTP",
            "WAITING_SETTLEMENT": "CHỜ CỔ VỀ", "PAUSED": "TẠM DỪNG",
            "WAITING_REMAINDER": "MUA NỐT PHẦN DƯ · CHỜ PHIÊN KẾ TIẾP",
            "SENDING": "ĐANG GỬI", "WORKING": "ĐÃ GỬI · CHỜ KHỚP",
            "PARTIAL": "KHỚP MỘT PHẦN", "FILLED": "KHỚP HẾT",
            "CANCEL_PENDING": "CHỜ XÁC NHẬN HỦY",
            "REPLACE_PENDING": "CHỜ XÁC NHẬN SỬA",
            "CANCELLED": "ĐÃ HỦY", "REJECTED": "BỊ TỪ CHỐI",
            "FAILED": "THẤT BẠI", "EXPIRED": "HẾT HIỆU LỰC",
            "UNKNOWN": "CHƯA RÕ KẾT QUẢ · KHÔNG GỬI LẠI",
        }.get(intent.status, intent.status)
        message = (
            f"{intent.execution_mode} {intent.side} {intent.symbol} #{intent.id[:8]} "
            f"{intent.order_type} · {label} · KL {intent.quantity}"
            f" · KHỚP {intent.filled_quantity} · CÒN {intent.remaining_quantity}"
        )
        if intent.limit_price > 0:
            message += f" · GIÁ {_display_price(intent.limit_price)}"
        if intent.source == "EM":
            tactic = {
                "STOP_LOSS": "SL", "TAKE_PROFIT": "TP", "INDICATOR_EXIT": "E AUTO",
                "NORMAL_PROTECTION": "PROTECT", "DYNAMIC_PROTECTION": "PROTECT DYNAMIC", "NORMAL_DYNAMIC": "PROTECT DYNAMIC",
            }.get(intent.reason, str(intent.reason or "THOÁT TỰ ĐỘNG").replace("_", " "))
            message += f" · {tactic}"
        if intent.broker_order_id:
            broker_name = "DNSE" if intent.execution_mode == "REAL" else "PAPER"
            message += f" · {broker_name} #{intent.broker_order_id}"
        if intent.result and intent.status in {"REJECTED", "FAILED", "EXPIRED", "CANCELLED", "WAITING_TOKEN", "WAITING_SETTLEMENT", "WAITING_REMAINDER"}:
            message += " · " + " ".join(str(intent.result).split())[:220]
        self._log(message, "bot" if intent.source in {"BOT", "EM"} else "manual")
        DashboardActionsMixin._notify_buy_order_progress(self, intent)

    def _notify_buy_order_progress(self, intent: OrderIntent) -> None:
        if intent.side == "SELL":
            service = getattr(self, "telegram", None)
            if (service and intent.status == "FILLED"
                    and self.rule_state.telegram_closed_summary_exists(
                        intent.symbol, intent.execution_mode, intent.trade_id)):
                return
            if (service and intent.source != "EXTERNAL_DNSE" and intent.status != "SENDING"
                    and (intent.status != "PENDING" or intent.source == "EM")
                    and DashboardActionsMixin._telegram_notification_enabled(self, "sell_queued")):
                cycle_reader = getattr(getattr(self, "trade_state", None), "get", None)
                cycle = cycle_reader(intent.trade_id) if callable(cycle_reader) else None
                queue_reader = getattr(getattr(self, "queue", None), "list_all", None)
                orders = queue_reader() if callable(queue_reader) else [intent]
                orders = [row for row in orders if row.trade_id == intent.trade_id
                          and row.execution_mode == intent.execution_mode and row.symbol == intent.symbol]
                if not any(row.id == intent.id for row in orders):
                    orders.append(intent)
                status = getattr(self, "_technical_signal_status", {}) or {}
                phase = (status.get("symbol_phases") or {}).get(intent.symbol, status.get("market_status", ""))
                if not phase and getattr(self, "bridge", None):
                    status = self.bridge.read_status()
                    phase = (status.get("symbol_phases") or {}).get(intent.symbol, status.get("market_status", ""))
                waiting = (f"CHỜ HẾT {phase}" if intent.status == "PENDING" and (
                    phase == "ATO" and not intent.allow_ato or phase == "ATC" and not intent.allow_atc)
                    else "CHỜ PHIÊN KHỚP LIÊN TỤC" if intent.status == "PENDING" and phase in {"CLOSED", "LUNCH", "WEEKEND", "HOLIDAY"} else "")
                DashboardActionsMixin._queue_telegram_notice(
                    self, service, "sell_queued", f"SELL_PROGRESS|{intent.execution_mode}|{intent.id}",
                    intent.symbol, f"{intent.attempt}|{intent.status}|{intent.filled_quantity}|{intent.quantity}",
                    {"notice_kind": "SELL_PROGRESS", "execution_mode": intent.execution_mode,
                     "intent": intent.to_dict(), "observed_at": time.time(), "waiting_reason": waiting,
                     "sale_cycle": cycle.to_dict() if cycle else None,
                     "sale_orders": [row.to_dict() for row in orders],
                     "sale_broker": deepcopy([*((getattr(self, "histories", {}) or {}).get(intent.execution_mode) or []),
                         *(getattr(self, "_running_pnl_broker", []) if intent.execution_mode == "REAL" else [])])})
            return
        if managed_buy(intent) and intent.status in {"EXPIRED", "CANCELLED"} and not intent.filled_quantity:
            trades = getattr(self, "trade_state", None)
            cycle = trades.get(intent.trade_id) if trades else None
            rules = getattr(self, "rule_state", None)
            if rules and (not cycle or cycle.open_quantity <= 0):
                rules.discard_telegram_signal(intent.symbol, intent.execution_mode, signal_id=intent.trade_id)
        service = getattr(self, "telegram", None)
        if (not service or not managed_buy(intent)
                or intent.status == "SENDING" or (intent.status == "PENDING" and not intent.details.get("operator_armed_buy"))
                or not DashboardActionsMixin._telegram_notification_enabled(self, "buy_queued")):
            return
        occurrence = f"{intent.attempt}|{intent.status}|{intent.filled_quantity}|{intent.quantity}"
        DashboardActionsMixin._queue_telegram_notice(self, service, "buy_queued",
            f"BUY_PROGRESS|{intent.execution_mode}|{intent.id}", intent.symbol, occurrence,
            {"notice_kind": "BUY_PROGRESS", "execution_mode": intent.execution_mode,
             "intent": intent.to_dict(), "observed_at": time.time()})

    def _sync_order_progress(self, items: list[OrderIntent]) -> None:
        """Observe a local render snapshot; no broker calls or replay on startup."""
        states = getattr(self, "_order_log_states", None)
        if states is None:
            self._order_log_states = {
                (item.execution_mode, item.id): DashboardActionsMixin._order_progress_signature(item)
                for item in items
            }
            return
        for item in items:
            key = (item.execution_mode, item.id)
            if key not in states and item.status == "PENDING":
                # The manual/planner submission already logs the new candidate.
                states[key] = DashboardActionsMixin._order_progress_signature(item)
                if item.details.get("operator_armed_buy"):
                    DashboardActionsMixin._notify_buy_order_progress(self, item)
            else:
                DashboardActionsMixin._log_order_progress(self, item)
        current_keys = {(item.execution_mode, item.id) for item in items}
        self._order_log_states = {key: value for key, value in states.items() if key in current_keys}

    def _post_ui(self, callback: Any) -> None:
        """Hand work back to Tk without calling Tcl from a worker thread."""
        if self.running:
            self._ui_callbacks.put(callback)

    def _drain_ui_callbacks(self) -> None:
        if not self.running:
            return
        from .ui_compat import drain_tk_finalizers
        drain_tk_finalizers()
        watchdog = getattr(self, "_ui_watchdog", None)
        if watchdog is not None:
            watchdog.pulse()
        deadline = time.monotonic() + 0.025
        for _ in range(32):
            try:
                callback = self._ui_callbacks.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except Exception:
                self.logger.exception("UI callback failed")
            if not self.running:
                return
            if time.monotonic() >= deadline:
                break
        self.after(50, self._drain_ui_callbacks)

    @staticmethod
    def _focus_widget(widget: Any) -> str:
        widget.focus_set()
        return "break"

    def _order_type_changed(self, value: str) -> None:
        if value == "LO":
            self._populate_default_lo()
        self._update_order_preview()

    def _populate_default_lo(self) -> None:
        if not hasattr(self, "price") or str(self.price.get() or "").strip():
            return
        current = float(getattr(self, "_current_tick_price", 0.0) or 0.0)
        if current <= 0:
            return
        self.price.insert(0, _display_price(current))

    def _activate_lo_input(self, _event: Any = None) -> None:
        if self.order_type.get() != "LO":
            self.order_type.set("LO")
        self._populate_default_lo()
        self._update_order_preview()

    def _default_tp_text(self) -> str:
        params = self.settings.rule_parameters if isinstance(self.settings.rule_parameters, dict) else {}
        key = "take_profit_pct" if config.VIKING_MODE else "normal_arm_pct"
        return f"{float(params.get(key, 7.0) or 7.0):g}%"

    @staticmethod
    def _auction_preview_price(
        order_type: str,
        live_price: float,
        tick: dict[str, Any] | None,
        market_status: str,
    ) -> tuple[float, str]:
        kind = str(order_type or "").upper()
        if kind not in {"ATO", "ATC"}:
            return float(live_price or 0.0), "LIVE"
        tick = tick if isinstance(tick, dict) else {}
        phase = str(market_status or "").upper()
        expected = _price_unit(tick.get("expected_price", tick.get("expectedPrice", 0)))
        if phase == kind and expected > 0:
            return expected, f"DỰ KHỚP {kind}"
        if kind == "ATO":
            recent = _price_unit(tick.get("open", tick.get("openPrice", 0)))
        elif phase in {"ATO", "OPEN", "CONTINUOUS", "LUNCH"}:
            recent = _price_unit(tick.get("reference", tick.get("referencePrice", 0)))
        else:
            recent = float(live_price or 0.0)
        return (recent or float(live_price or 0.0)), f"{kind} GẦN NHẤT"

    @staticmethod
    def _buy_button_presentation(
        invalid_reason: str,
        due: bool,
        token_ready: bool,
    ) -> tuple[str, str, str, str]:
        if invalid_reason == "KHÔNG ĐỦ VỐN MUA 1 LÔ":
            return "KHÔNG ĐỦ VỐN", "#7F1D1D", "#991B1B", "#DC2626"
        if invalid_reason:
            return "KIỂM TRA", "#7F1D1D", "#991B1B", "#DC2626"
        # The primary action describes the market session. Missing OTP is shown
        # separately and the existing execution queue keeps the intent local.
        if due:
            return "ĐẶT", "#16A34A", "#15803D", "#15803D"
        return "CACHE", "#B7791F", "#D97706", "#B45309"

    def _preview_buy_fee(self, gross: float, symbol: str, mode: str) -> float | None:
        gross = max(0.0, float(gross or 0.0))
        if gross <= 0:
            return 0.0
        if str(mode or "PAPER").upper() == "PAPER":
            return gross * config.PAPER_BUY_FEE_RATE
        rate = self._cached_fee_rate(symbol, "BUY")
        return gross * rate if rate is not None else None

    def _ticket_money_preview(
        self, symbol: str, mode: str, order_type: str, quantity: int,
        entry_price: float, tick: dict[str, Any],
    ) -> dict[str, Any]:
        """Both ticket views show the capital-check basis, not a promised fill."""
        reference_quantity = (100 if quantity <= 0 and entry_price > 0 and hasattr(self, "quantity")
                              and not str(self.quantity.get()).strip() else 0)
        quantity = reference_quantity or quantity
        kind = str(order_type).upper()
        quoted_symbol = str(tick.get("symbol") or symbol).strip().upper()
        bound = _price_unit(tick.get("ceiling_price", 0)) if quoted_symbol == symbol else 0.0
        settings = getattr(self, "settings", None)
        reserved = bool(getattr(settings, "priority_capital_enabled", False) or getattr(settings, "priority_symbols", []))
        use_bound = kind != "LO" and reserved
        price = bound if use_bound else entry_price
        valid_price = math.isfinite(price) and price > 0
        gross = price * quantity * 1000.0 if valid_price and quantity > 0 else 0.0
        fee = self._preview_buy_fee(gross, symbol, mode) if gross > 0 else None
        if fee is not None and (not math.isfinite(fee) or fee < 0):
            fee = None
        # Match the guard's multiplication order, including half-dong rounding.
        total = gross * (1.0 + fee / gross) if gross > 0 and fee is not None else None
        estimate_gross = entry_price * quantity * 1000.0 if math.isfinite(entry_price) and entry_price > 0 and quantity > 0 else 0.0
        estimate_total = estimate_gross * (1.0 + fee / gross) if estimate_gross > 0 and fee is not None else None
        if quantity <= 0:
            hint = "Chưa có khối lượng hợp lệ để tính vốn và phí."
        elif not valid_price:
            hint = ("Chờ giá trần của đúng mã để dự trù vốn; không dùng giá thị trường thay thế."
                    if use_bound else "Chờ giá LO hợp lệ." if kind == "LO" else "Chờ giá ước tính của lệnh.")
        else:
            basis = "giá trần" if use_bound else "giá LO" if kind == "LO" else "giá ước tính"
            hint = f"{kind}: {quantity:,} CP × {price * 1000:,.0f} đ ({basis}).\n"
            fee_text = f"{fee:,.2f}".rstrip("0").rstrip(".") if fee is not None else "—"
            total_text = f"{total:,.2f}".rstrip("0").rstrip(".") if total is not None else "—"
            hint += (f"{gross:,.0f} đ + phí {fee_text} đ = {total_text} đ."
                     if total is not None else f"Tiền cổ phiếu {gross:,.0f} đ; đang chờ phí DNSE, chưa có tổng.")
            if kind != "LO" and estimate_total is not None and abs(entry_price - price) > 0.000001:
                hint += f"\nGiá ước tính {entry_price * 1000:,.0f} đ → {estimate_total:,.0f} đ gồm phí; khớp thực tế sẽ tính lại."
        if reference_quantity:
            hint = "THAM KHẢO 100 CP · AUTO hiện 0; đây chưa phải khối lượng được đặt.\n" + hint
        result = {"price": price if valid_price else 0.0, "gross": gross, "fee": fee,
                  "total": total, "estimate_total": estimate_total, "hint": hint,
                  "reference_quantity": reference_quantity,
                  "waiting_price": quantity > 0 and not valid_price}
        self._preview_ticket_money = result
        return result

    def _cached_fee_rate(self, symbol: str, side: str) -> float | None:
        """Return cached broker fee and refresh it without blocking Tk."""
        key = (str(symbol or "").strip().upper(), str(side or "BUY").upper())
        if not key[0] or not self.real.configured():
            return None
        if key in self._fee_rates:
            return self._fee_rates[key]
        if time.monotonic() < self._fee_rate_retry_after.get(key, 0.0):
            return None
        if key in self._fee_rate_pending or not self.running:
            return None
        self._fee_rate_pending.add(key)
        future = self._io_executor.submit(
            self.real.get_stock_fee_rate,
            key[0],
            side=key[1],
        )

        def completed(result: Any, cache_key: tuple[str, str] = key) -> None:
            try:
                value = result.result()
            except Exception as exc:
                value = None
                self.logger.warning("Fee refresh %s/%s failed: %s", *cache_key, exc)

            def apply() -> None:
                self._fee_rate_pending.discard(cache_key)
                if value is None:
                    self._fee_rate_retry_after[cache_key] = time.monotonic() + 30.0
                else:
                    self._fee_rates[cache_key] = float(value)
                    self._fee_rate_retry_after.pop(cache_key, None)
                if self.running:
                    self._update_order_preview()

            self._post_ui(apply)

        future.add_done_callback(completed)
        return None

    def _default_sl_text(self) -> str:
        params = self.settings.rule_parameters if isinstance(self.settings.rule_parameters, dict) else {}
        streak = self.trade_state.loss_streak(self.symbol.get(), self.mode.get())
        value = (
            float(params.get("reentry_sl_pct", -2.5) or -2.5)
            if streak > 0
            else float(params.get("initial_sl_pct", -3.5) or -3.5)
        )
        return f"{value:g}%"

    def _sync_default_sl(self, *, force: bool = False, refresh: bool = True) -> None:
        if not hasattr(self, "sl") or (self._sl_manual_override and not force):
            return
        value = self._default_sl_text()
        self.sl.delete(0, "end")
        self.sl.insert(0, value)
        self.sl.configure(text_color=COL_MUTED)
        self._sl_manual_override = False
        if refresh:
            self._update_order_preview()

    def _symbol_changed(self, _value: str) -> None:
        self._current_tick_price = 0.0
        self._current_tick = {}
        self._preview_auto_feedback = {}
        self._preview_manual_feedback = {}
        bridge = getattr(self, "bridge", None)
        status = (bridge.read_status() or {}) if bridge is not None else {}
        symbol = str(_value or "").strip().upper()
        tick = (status.get("ticks") or {}).get(symbol) or {}
        if isinstance(tick, dict) and str(tick.get("symbol", symbol)).upper() == symbol:
            self._current_tick = dict(tick)
            self._current_tick_price = _price_unit(tick.get("price") or tick.get("lastPrice") or tick.get("matchPrice") or 0)
        self._current_market_status = str((status.get("symbol_phases") or {}).get(symbol) or status.get("market_status") or "")
        if hasattr(self, "price"):
            self.price.delete(0, "end")
        self._sync_default_sl(force=True)

    def _sl_edited(self, _event: Any = None) -> None:
        raw = str(self.sl.get() or "").strip()
        self._sl_manual_override = bool(raw and raw != self._default_sl_text())
        self._update_order_preview()

    def _toggle_em_frontend(self, name: str) -> None:
        if config.VIKING_MODE:
            return
        """Visual-only switches until Exit Manager execution is connected."""
        if name not in self._em_states:
            return
        enabled = not self._em_states[name]
        self._em_states[name] = enabled
        title = self._em_specs[name]
        self._em_buttons[name].configure(
            text=f"{title} · {'ON' if enabled else 'OFF'}",
            fg_color="#168A47" if enabled else "#E2E8F0",
            hover_color="#1EA45A" if enabled else "#CBD5E1",
            text_color=COL_TEXT if enabled else COL_MUTED,
        )
        self._update_order_preview()

    @staticmethod
    def _projected_pnl(
        raw: str,
        entry_price: float,
        quantity: int,
        preview_capital: float = 0.0,
    ) -> float | None:
        text = str(raw or "").strip().replace(",", "")
        if not text or entry_price <= 0:
            return None
        capital = (
            entry_price * quantity * 1000.0
            if quantity > 0 else max(0.0, preview_capital)
        )
        if capital <= 0:
            return None
        try:
            if text.endswith("%"):
                return capital * float(text[:-1]) / 100.0
            target = _price_unit(float(text))
            return capital * (target - entry_price) / entry_price
        except ValueError:
            return None

    @staticmethod
    def _preview_trigger(label: str, raw: str) -> str:
        text = str(raw or "").strip().replace(",", "")
        if not text:
            return label
        if text.endswith("%"):
            try:
                value = float(text[:-1])
                sign = "+" if value > 0 else ""
                return f"{label} · {sign}{value:g}%"
            except ValueError:
                return label
        try:
            return f"{label} · {_display_price(_price_unit(float(text)))}"
        except ValueError:
            return label

    def _refresh_main_quote_display(self) -> None:
        """Paint the main quote from the currently selected order type.

        The left quote panel is the source of truth for manual order entry.  The
        full PREVIEW panel mirrors this selection; it must not be the only place
        where an ATO/ATC/LO price is visible.
        """
        if not hasattr(self, "lbl_price"):
            return

        tick = getattr(self, "_current_tick", {})
        tick = tick if isinstance(tick, dict) else {}
        market_status = str(getattr(self, "_current_market_status", "") or "").upper()
        live_price = float(getattr(self, "_current_tick_price", 0.0) or 0.0)
        reference = _price_unit(tick.get("reference", tick.get("referencePrice", 0)))
        order_type = str(self.order_type.get() or "MARKET").upper()
        if order_type == "MARKET":
            quote = market_display_quote(self, self.symbol.get().strip().upper())
            live_price = _price_unit(quote.get("price", 0))
            tick = {**tick, **quote}
            self._display_market_quote = quote

        display_price = live_price
        display_state = "PHIÊN · CLOSED"
        price_is_frozen = False

        tick_ts = float(tick.get("timestamp", 0.0) or 0.0)
        tick_age = max(0.0, time.time() - tick_ts) if tick_ts else None
        active_market = market_status in {"ATO", "CONTINUOUS", "ATC", "OPEN"}
        live_is_frozen = bool(tick) and (
            bool(tick.get("frozen"))
            or bool(tick.get("price_frozen"))
            or not active_market
            or bool(tick_age is not None and tick_age > 10.0)
        )

        if order_type == "LO":
            try:
                display_price = _price_unit(float(self.price.get().replace(",", "")))
            except (TypeError, ValueError):
                display_price = 0.0
        elif order_type in {"ATO", "ATC"}:
            display_price, display_state = self._auction_preview_price(
                order_type, live_price, tick, market_status,
            )
            price_is_frozen = not display_state.startswith("DỰ KHỚP")
        elif live_is_frozen:
            price_is_frozen = True

        actual_phase = market_status
        known_phases = {
            "ATO", "ATC", "OPEN", "CONTINUOUS", "CLOSED", "LUNCH",
            "HOLIDAY", "WEEKEND",
        }
        if actual_phase not in known_phases:
            actual_phase = self._current_market_phase()
        if actual_phase == "ATO":
            display_state, session_color = "PHIÊN · ATO", COL_GREEN
        elif actual_phase == "ATC":
            display_state, session_color = "PHIÊN · ATC", COL_GREEN
        elif actual_phase in {"OPEN", "CONTINUOUS"}:
            display_state, session_color = "PHIÊN · LIVE", COL_GREEN
        else:
            display_state, session_color = "PHIÊN · CLOSED", COL_MUTED if config.VIKING_MODE else COL_RED

        change = display_price - reference if display_price > 0 and reference > 0 else 0.0
        change_pct = change / reference * 100.0 if reference > 0 else 0.0
        change_color = COL_GREEN if change > 0 else COL_RED if change < 0 else COL_PREVIEW_TEXT
        if order_type == "LO":
            price_color = COL_TEXT if display_price > 0 else COL_RED
        elif price_is_frozen:
            price_color = COL_WARN
        else:
            price_color = change_color if display_price > 0 else COL_PREVIEW_TEXT

        self.lbl_price.configure(
            text="Chờ giá DNSE" if config.VIKING_MODE and display_price <= 0 else _display_price(display_price),
            text_color=COL_MUTED if config.VIKING_MODE and display_price <= 0 else price_color,
            fg_color=quote_background(
                self, "main", self.symbol.get(), display_price, tick, market_status,
                frozen=price_is_frozen or order_type != "MARKET",
            ),
        )
        if config.VIKING_MODE:
            font = ("Segoe UI", 15) if display_price <= 0 else ("Cascadia Mono", 30, "bold")
            if getattr(self, "_main_quote_font", None) != font:
                self.lbl_price.configure(font=font)
                self._main_quote_font = font
        for name, title, key in (("lbl_floor", "SÀN", "floor_price"),
                                 ("lbl_ceiling", "TRẦN", "ceiling_price")):
            label = getattr(self, name, None)
            if label is not None:
                bound = _price_unit(tick.get(key, 0))
                label.configure(text=f"{title}\n{_display_price(bound) if bound > 0 else '—'}")
        self.lbl_change.configure(
            text=(
                f"REF {_display_price(reference)} · "
                f"{'↑' if change > 0 else '↓' if change < 0 else '·'} "
                f"{_display_price(abs(change)) if change else '0'} · {abs(change_pct):.2f}%"
                if display_price > 0 and reference > 0 else "--"
            ),
            text_color=change_color,
        )
        self.lbl_market.configure(text=display_state, text_color=session_color)

    def _update_order_preview(self) -> None:
        if not hasattr(self, "lbl_order_value"):
            return
        self._refresh_main_quote_display()
        symbol = self.symbol.get().strip().upper() or "---"
        self.lbl_quote_symbol.configure(text=symbol)
        status = (self.bridge.read_status() or {}) if hasattr(self, "bridge") else {}
        tick = (status.get("ticks") or {}).get(symbol) or {}
        order_type = self.order_type.get().upper()
        live_price = float(getattr(self, "_current_tick_price", 0.0) or 0.0)
        if order_type == "MARKET":
            quote = market_display_quote(self, symbol, status)
            live_price = _price_unit(quote.get("price", 0))
            tick = {**tick, **quote}
        entry_price = live_price
        if order_type == "LO":
            try:
                entry_price = _price_unit(float(self.price.get().replace(",", "")))
            except ValueError:
                entry_price = 0.0
        elif order_type in {"ATO", "ATC"}:
            entry_price, _detail = self._auction_preview_price(
                order_type,
                live_price,
                tick,
                str(status.get("market_status", getattr(self, "_current_market_status", "")) or ""),
            )
        raw_quantity = self.quantity.get().strip().replace(",", "")
        if raw_quantity:
            try:
                quantity = max(0, int(raw_quantity))
            except ValueError:
                quantity = 0
        else:
            quantity, budget, _forced_minimum = self._suggested_order_quantity(entry_price, status, symbol)
        # Reuse one quote snapshot for sizing and both money/fee views.
        money = self._ticket_money_preview(symbol, self.mode.get(), order_type, quantity, entry_price, tick)
        preview_capital = entry_price * quantity * 1000.0
        self.lbl_order_value.configure(
            text=(f"{money['total']:,.0f} ₫" if money["total"] is not None else
                  "CHỜ GIÁ" if money["waiting_price"] else "CHỜ PHÍ" if money["gross"] > 0 else "--")
        )
        fit_label_text(self.lbl_order_value, base_font=("Cascadia Mono", 13, "bold"), minimum_size=8)
        fee = money["fee"]
        reference = money.get("reference_quantity", 0)
        for name, text in (("lbl_order_value_title", "100 CP + PHÍ" if reference else "TỔNG DỰ KIẾN" if config.VIKING_MODE else "VỐN + PHÍ"),
                           ("lbl_fee_title", "PHÍ/100" if reference else "PHÍ")):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.configure(text=text)
        fee_text = _compact_vnd(fee) if fee is not None else "CHỜ" if money["gross"] > 0 else "—"
        self.lbl_fee_preview.configure(
            text=fee_text,
            text_color=COL_WARN,
        )
        tp_raw = self.tp.get()
        sl_raw = self.sl.get()
        self.lbl_tp_title.configure(text=self._preview_trigger("TP", tp_raw))
        self.lbl_sl_title.configure(text=self._preview_trigger("SL", sl_raw))
        display_quantity = reference or quantity
        from ..rules.protection import sale_quantity
        tp_quantity = sale_quantity(display_quantity, display_quantity,
            float(self.settings.rule_parameters.get("take_profit_sell_pct", 100)) / 100, "ORIGINAL")
        tp_pnl = self._projected_pnl(tp_raw, entry_price, tp_quantity, entry_price * tp_quantity * 1000)
        sl_pnl = self._projected_pnl(sl_raw, entry_price, display_quantity, preview_capital)
        tp_text = (f"{ '+' if tp_pnl >= 0 else '-' }{_compact_vnd(abs(tp_pnl))}" + ("*" if reference else "")) if tp_pnl is not None else "—"
        sl_text = (f"{ '+' if sl_pnl > 0 else '-' }{_compact_vnd(abs(sl_pnl))}" + ("*" if reference else "")) if sl_pnl is not None else "—"
        self.lbl_tp_preview.configure(
            text=tp_text,
            text_color=COL_GREEN if tp_pnl is not None and tp_pnl >= 0 else COL_PREVIEW_TEXT,
        )
        self.lbl_sl_preview.configure(
            text=sl_text,
            text_color=COL_RED if sl_pnl is not None and sl_pnl <= 0 else COL_PREVIEW_TEXT,
        )
        self._refresh_full_order_preview(status)

    def _show_data_popup(
        self,
        key: str,
        title: str,
        columns: tuple[tuple[str, str, int, str], ...],
        provider: Any,
        *,
        summary_provider: Any = None,
        button: Any = None,
    ) -> None:
        existing = self._data_popups.get(key)
        if existing and existing.top.winfo_exists():
            existing.refresh()
            existing.show()
            return
        popup = DataTablePopup(
            self,
            title=title,
            columns=columns,
            rows_provider=provider,
            initial_mode=self.mode.get(),
            summary_provider=summary_provider,
            on_visibility_changed=(
                lambda visible: button.configure(
                    fg_color=COL_GREEN if visible else COL_GRAY,
                    hover_color="#16A34A" if visible else "#BFDBFE",
                )
            ) if button is not None else None,
        )
        self._data_popups[key] = popup

    def _open_portfolio_popup(self) -> None:
        columns = (
            ("symbol", "MÃ", 90, "center"),
            ("quantity", "SỞ HỮU", 110, "center"),
            ("sellable", "BÁN ĐƯỢC", 120, "center"),
            ("pending", "CHỜ T+", 105, "center"),
            ("odd", "LÔ LẺ", 90, "center"),
            ("cost", "GIÁ VỐN", 120, "center"),
            ("market", "GIÁ TT", 120, "center"),
            ("value", "GIÁ TRỊ", 150, "center"),
            ("pnl", "PNL", 150, "center"),
            ("pnl_pct", "PNL %", 100, "center"),
            ("targets", "SL / TP", 165, "center"),
            ("em", "E/M", 230, "center"),
            ("settle", "NGÀY VỀ", 110, "center"),
            ("trade", "TRADE ID", 145, "center"),
            ("note", "TRẠNG THÁI", 230, "w"),
        )
        self._show_data_popup(
            "portfolio", "Danh mục CKCS", columns, self._portfolio_popup_rows,
            summary_provider=self._portfolio_popup_summary,
            button=self.portfolio_button,
        )

    def _open_history_popup(self) -> None:
        popup = self._history_popup
        if popup and popup.top.winfo_exists():
            popup.refresh(active_only=True)
            popup.show()
        else:
            self._history_popup = HistoryPopup(
                self, self._history_popup_groups, initial_mode=self.mode.get(),
                signals_provider=self._signal_log_rows,
                indicator_normalizer=DNSEIndicatorNormalizer(self.bridge.market_cache_path),
                trace_store=SignalTraceStore(self.bridge.root / "signal_trace.sqlite3"),
                trace_settings_provider=lambda: self.settings,
                on_trace_settings=self._save_signal_recording_settings,
                on_refresh=self._refresh_real_history_on_demand,
                on_import_fees=self._import_statement_fees,
                on_visibility_changed=lambda visible: self.history_button.configure(
                    fg_color=COL_GREEN if visible else COL_GRAY,
                    hover_color="#16A34A" if visible else "#BFDBFE",
                ),
            )
        if self._history_popup.tabs.get() == "CKCS REAL":
            self._refresh_real_history_on_demand()

    def _import_statement_fees(self) -> None:
        if getattr(self, '_statement_import_busy', False):
            return
        popup = self._history_popup
        path = filedialog.askopenfilename(parent=popup.top, title='Nạp phí sao kê DNSE · ' + self.account_id,
                                         filetypes=[('Sao kê DNSE', '*.csv *.tsv *.xlsx')])
        if not path:
            return
        from .statement_import import import_statement
        self._statement_import_busy = True
        popup.import_fee_button.configure(state='disabled', text='ĐANG NẠP PHÍ…')

        def completed(future):
            try:
                result, error = future.result(), None
            except Exception as exc:
                result, error = None, str(exc)
            def apply():
                self._statement_import_busy = False
                if not self.running:
                    return
                visible = popup.top.winfo_exists()
                parent = popup.top if visible else self
                if visible:
                    popup.import_fee_button.configure(state='normal', text='NẠP PHÍ SAO KÊ')
                if error:
                    messagebox.showerror('Nạp phí sao kê', error, parent=parent)
                    return
                self._history_projection_cache = {}
                self._statement_revision = getattr(self, '_statement_revision', 0) + 1
                self._account_pnl_job_key = self._running_pnl_job_key = None
                self._account_pnl_value_key = self._running_pnl_value_key = None
                popup.refresh(active_only=True)
                self._refresh_local()
                messagebox.showinfo('Nạp phí sao kê',
                    f"Đã lưu {result['changed']} dòng mới/cập nhật. Đã đối soát {result['matched']}/{result['total']} dòng.\n"
                    f"Chưa ghép {result['unmatched']} dòng; gồm {result['ambiguous']} dòng chưa đủ thông tin phân biệt.\n"
                    'Phí giữ qua lần mở app sau; không sửa lệnh hoặc vị thế.', parent=parent)
            self._post_ui(apply)
        self._io_executor.submit(import_statement, self, path).add_done_callback(completed)

    def _save_signal_recording_settings(self, options: dict[str, Any]) -> None:
        from ..services.signal_history import recording_options
        values = recording_options(options["signal_trace_enabled"], options["signal_trace_interval_minutes"],
                                   options["signal_trace_start"], options["signal_trace_end"])
        updated = config.load_settings(self.account_id)
        for key, value in values.items():
            setattr(updated, key, value)
        save_settings(updated, self.account_id)
        self.settings = updated

    def _open_info_popup(self) -> None:
        popup = self._info_popup
        if popup and popup.top.winfo_exists():
            popup.show()
            return
        self._info_popup = InfoPopup(
            self, lambda: self.settings, HistoricalDataStore(self.real),
            on_visibility_changed=lambda visible: self.info_button.configure(
                fg_color=COL_GREEN if visible else COL_GRAY,
                hover_color="#16A34A" if visible else "#BFDBFE",
            ),
        )

    def _minimize_popups_from_main_click(self, event: Any) -> None:
        """A main-window click minimizes viewers; it never destroys their state."""
        widget = event.widget
        openers = tuple(
            getattr(self, name, None) for name in (
                "rule_button", "connection_button", "backtest_button", "info_button",
                "history_button", "portfolio_button", "running_legend_button",
            )
        )
        cursor = widget
        while cursor is not None:
            if any(cursor is opener for opener in openers):
                return
            cursor = getattr(cursor, "master", None)
        for popup in (
            getattr(self, "_rule_settings_popup", None),
            getattr(self, "_advanced_popup", None),
            getattr(self, "_backtest_popup", None),
            getattr(self, "_info_popup", None),
            getattr(self, "_history_popup", None),
            *getattr(self, "_data_popups", {}).values(),
        ):
            minimize_popup(popup)

    def _open_backtest_popup(self) -> None:
        popup = self._backtest_popup
        if popup and popup.top.winfo_exists():
            popup.show()
            return
        self._backtest_popup = BacktestPopup(
            self,
            self.settings,
            self.real,
            defer_build=True,
            on_visibility_changed=lambda visible: self.backtest_button.configure(
                fg_color=COL_GREEN if visible else COL_GRAY,
                hover_color="#16A34A" if visible else "#BFDBFE",
            ),
        )

    def _refresh_real_history_on_demand(self) -> None:
        if config.VIKING_MODE:
            return
        """Load DNSE history only while the history viewer is in use."""
        if self._history_busy or not self.running or not self.real.configured():
            return
        self._history_busy = True
        today = datetime.now(VN_TZ).date()
        future = self._io_executor.submit(
            getattr(self.real, "get_order_history_with_costs", self.real.get_order_history),
            (today - timedelta(days=30)).isoformat(),
            today.isoformat(),
        )

        def completed(result: Any) -> None:
            try:
                rows = list(result.result() or [])
                error = ""
            except Exception as exc:
                rows = []
                error = str(exc)

            def apply() -> None:
                self._history_busy = False
                if not self.running:
                    return
                if error:
                    self.logger.warning("History refresh failed: %s", error)
                else:
                    self.histories["REAL"] = rows
                popup = self._history_popup
                if popup and popup.top.winfo_exists():
                    popup.refresh(active_only=True)

            self._post_ui(apply)

        future.add_done_callback(completed)

    @staticmethod
    def _row_time(value: Any) -> str:
        try:
            number = float(value)
            if number > 0:
                return datetime.fromtimestamp(number).strftime("%d/%m/%Y %H:%M:%S")
        except (TypeError, ValueError, OSError):
            pass
        return str(value or "--")[:19].replace("T", " ")

    def _portfolio_popup_rows(self, mode: str) -> list[tuple[str, tuple[Any, ...], tuple[str, ...]]]:
        rows: list[tuple[str, tuple[Any, ...], tuple[str, ...]]] = []
        params = self.settings.rule_parameters if isinstance(self.settings.rule_parameters, dict) else {}
        from ..trading.position_book import position_rows
        rows_for_book = position_rows(self.snapshots.get(mode, ({}, [], []))[1], self.trade_state.list_cycles(), mode,
                                      orders=self.queue.list_all())
        for index, row in enumerate(rows_for_book):
            quantity = int(_number(row.get("openQuantity", row.get("quantity", 0))))
            if quantity <= 0:
                continue
            sellable = int(_number(row.get("tradeQuantity", row.get("sellableQuantity", 0))))
            pending = max(0, quantity - sellable)
            cost = _price_unit(row.get("costPrice", row.get("averagePrice", 0)))
            market = _price_unit(row.get("marketPrice", row.get("price", cost)))
            value = market * quantity * 1000.0
            pnl = (market - cost) * quantity * 1000.0
            pnl_pct = ((market - cost) / cost * 100.0) if cost > 0 else 0.0
            symbol = str(row.get("symbol", row.get("instrumentId", "?")) or "?").upper()
            trade_id = str(row.get("tradeId", row.get("positionId", "")) or "")
            cycle = self.trade_state.get(trade_id) if trade_id else None
            if not cycle and not row.get("_external_position"):
                cycle = self.trade_state.active_for(symbol, mode)
            if cycle:
                trade_id = cycle.id
            source = str(row.get("source", "DNSE" if mode == "REAL" else "PAPER") or "")
            if cycle and not cycle.sl_enabled:
                sl_text = "OFF"
            elif cycle and cycle.sl_mode == "PRICE" and cycle.sl_value > 0:
                sl_text = _display_price(cycle.sl_value)
            elif cycle and cycle.sl_mode == "PERCENT" and cycle.sl_value:
                sl_text = f"{-abs(cycle.sl_value):g}%"
            elif cycle:
                sl_text = f"{float(params.get('reentry_sl_pct', -2.5) if cycle.is_reentry else params.get('initial_sl_pct', -3.5) or -3.5):g}%"
            else:
                sl_text = "--"
            if cycle and cycle.tp_mode == "PRICE" and cycle.tp_value > 0:
                tp_text = _display_price(cycle.tp_value)
            elif cycle and cycle.tp_mode == "PERCENT" and cycle.tp_value > 0:
                tp_text = f"+{cycle.tp_value:g}%"
            elif cycle and str(cycle.source).upper() == "MANUAL":
                tp_text = "+7%"
            else:
                tp_text = "--"
            if cycle:
                enabled = set(cycle.em_modes)
                em_text = " · ".join(
                    f"{short} {'ON' if key in enabled else 'OFF'}"
                    for key, short in (("NORMAL", "PROTECT"), ("IND_EXIT", "E"))
                )
            else:
                em_text = "CHƯA QUẢN LÝ"
            settle = str(row.get("settleDate", "") or "")[:10]
            settle_short = f"{settle[8:10]}/{settle[5:7]}" if len(settle) == 10 else settle
            note = (
                f"T+ {pending} CP · {settle_short or '--'}"
                if pending else f"SẴN SÀNG · {source}"
            )
            tags = ("pending",) if pending else ("profit",) if pnl > 0 else ("loss",) if pnl < 0 else ()
            rows.append(
                (
                    f"POS:{mode}:{trade_id or index}",
                    (
                        symbol, quantity, sellable,
                        pending, quantity % 100, _display_price(cost), _display_price(market),
                        f"{value:,.0f} ₫", f"{pnl:+,.0f} ₫", f"{pnl_pct:+.2f}%",
                        f"{sl_text} / {tp_text}", em_text, settle_short or "--",
                        trade_id[:14] or "--", note,
                    ),
                    tags,
                )
            )
        return rows

    def _portfolio_popup_summary(self, mode: str) -> list[tuple[str, str, str]]:
        positions = self.snapshots.get(mode, ({}, [], []))[1]
        count = total_quantity = sellable_total = pending_total = odd_total = 0
        total_value = total_cost = 0.0
        for row in positions:
            quantity = int(_number(row.get("openQuantity", row.get("quantity", 0))))
            if quantity <= 0:
                continue
            sellable = int(_number(row.get("tradeQuantity", row.get("sellableQuantity", 0))))
            cost = _price_unit(row.get("costPrice", row.get("averagePrice", 0)))
            market = _price_unit(row.get("marketPrice", row.get("price", cost)))
            count += 1
            total_quantity += quantity
            sellable_total += sellable
            pending_total += max(0, quantity - sellable)
            odd_total += quantity % 100
            total_cost += cost * quantity * 1000.0
            total_value += market * quantity * 1000.0
        pnl = total_value - total_cost
        pnl_pct = pnl / total_cost * 100.0 if total_cost > 0 else 0.0
        pnl_color = COL_GREEN if pnl > 0 else COL_RED if pnl < 0 else COL_TEXT
        return [
            ("MÃ ĐANG GIỮ", str(count), COL_TEXT),
            ("GIÁ TRỊ", _compact_vnd(total_value), COL_TEXT),
            ("PNL", f"{_compact_vnd(pnl)} · {pnl_pct:+.2f}%", pnl_color),
            ("BÁN ĐƯỢC", f"{sellable_total:,} CP", COL_GREEN if sellable_total else COL_TEXT),
            ("CHỜ T+", f"{pending_total:,} CP", COL_WARN if pending_total else COL_TEXT),
            ("LÔ LẺ", f"{odd_total:,} CP", COL_WARN if odd_total else COL_TEXT),
        ]

    @staticmethod
    def _history_datetime(value: Any) -> datetime:
        return history_datetime(value)

    def _signal_log_rows(self) -> list[dict[str, Any]]:
        """Only recent signal days are rendered; Excel keeps the full archive."""
        rows = self.signal_log.read_all(limit=SIGNAL_HISTORY_ROW_LIMIT)
        recent_days = sorted({str(row.get("timestamp", ""))[:10] for row in rows}, reverse=True)
        visible_days = set(recent_days[:HISTORY_DAY_LIMIT])
        return [row for row in rows if str(row.get("timestamp", ""))[:10] in visible_days]

    def _history_popup_groups(self, mode: str) -> list[dict[str, Any]]:
        mode = "REAL" if str(mode).upper() == "REAL" else "PAPER"
        from .statement_import import cached_history_groups
        return cached_history_groups(self, mode)

    def _sync_cancel_button(self) -> None:
        mode = "REAL" if self.tabs.get() == "CKCS REAL" else "PAPER"
        tree = self.trees.get(mode)
        selected = [
            row_id for row_id in (tree.selection() if tree else ())
            if self._running_row_actions.get(mode, {}).get(row_id, {}).get("cancellable")
        ]
        cancel_ids = {order_id for row_id in selected for order_id in (
            self._running_row_actions[mode][row_id].get("pending_local_ids")
            or [self._running_row_actions[mode][row_id].get("local_id") or row_id])}
        self.cancel_button.configure(
            state="normal" if selected else "disabled",
            fg_color=COL_WARN if selected else "#E2E8F0",
            text=f"HỦY LỆNH CHỜ ({len(cancel_ids)})" if cancel_ids else "HỦY LỆNH CHỜ",
        )
        close_button = getattr(self, "close_selected_button", None)
        if close_button:
            positions = [row_id for row_id in (tree.selection() if tree else ())
                         if self._running_row_actions.get(mode, {}).get(row_id, {}).get("kind") == "position"]
            close_button.configure(state="normal" if positions else "disabled",
                                   text=f"BÁN ĐÃ CHỌN ({len(positions)})" if positions else "BÁN ĐÃ CHỌN")

    def _mode_changed(self, value: str) -> None:
        if config.VIKING_MODE:
            value = "PAPER"
            self.mode.set(value)
        self._slot_summary = {}
        self.settings.paper_mode = value == "PAPER"
        save_settings(self.settings, self.account_id)
        with self.queue.store.database:
            current = self.bridge.read_config()
            self.bridge.write_config(replace(current, paper_mode=self.settings.paper_mode))
        self._paint_account()
        self._sync_default_sl(force=True)

    def _toggle_bot(self) -> None:
        if self._bot_toggle_busy:
            return
        enabled = not self._bot_enabled
        self._bot_toggle_busy = True
        self._paint_bot(enabled, force=True)

        def write_bridge() -> None:
            error = ""
            try:
                # Serialize OFF with the execution worker's durable hand-off.
                with self.queue.store.database:
                    current = self.bridge.read_config()
                    self.bridge.write_config(
                        replace(current, bot_enabled=enabled)
                    )
                    if not enabled:
                        for mode in ("PAPER", "REAL"):
                            self.execution.cancel_unsubmitted_bot_orders(mode)
            except Exception as exc:
                error = str(exc)
            self._post_ui(lambda: self._finish_bot_toggle(enabled, error))

        threading.Thread(target=write_bridge, name="viking-bot-toggle", daemon=True).start()

    def _toggle_ema_cross_override(self) -> None:
        if config.VIKING_MODE:
            return
        if getattr(self, "_ema_override_busy", False):
            return
        symbol, mode = self.symbol.get().strip().upper(), self.mode.get().strip().upper()
        if not symbol or mode not in {"REAL", "PAPER"}:
            return
        self._ema_override_busy = True
        self.preview_ema_override.configure(state="disabled")

        def write_override() -> None:
            error, enabled = "", False
            try:
                with self.queue.store.database:
                    current = self.bridge.read_config()
                    enabled = not current.ema_cross_bypassed(symbol, mode)
                    overrides = dict(current.ema_cross_overrides)
                    key = f"{mode}|{symbol}"
                    if enabled:
                        overrides[key] = uuid.uuid4().hex
                    else:
                        overrides.pop(key, None)
                    self.bridge.write_config(replace(current, ema_cross_overrides=overrides))
                    if not enabled:
                        for intent in self.queue.list_all():
                            if (intent.symbol == symbol and intent.execution_mode == mode
                                    and intent.source == "BOT" and intent.side == "BUY"
                                    and intent.details.get("ema_cross_override")
                                    and not intent.handed_off_at and not intent.broker_order_id):
                                self.queue.cancel_local(intent.id)
                                self.queue.cancel_claimed_local(intent.id, "Đã tắt bỏ cắt EMA")
            except Exception as exc:
                error = str(exc)
            self._post_ui(lambda: self._finish_ema_cross_override(symbol, mode, enabled, error))

        threading.Thread(target=write_override, name="viking-ema-override", daemon=True).start()

    def _finish_ema_cross_override(self, symbol: str, mode: str, enabled: bool, error: str) -> None:
        self._ema_override_busy = False
        if error:
            self._log(f"{symbol} · Không lưu được bỏ cắt EMA: {error}", "bot")
        else:
            self._log(f"{symbol} · {mode} · BỎ CẮT EMA {'ON' if enabled else 'OFF · theo RULE'}", "bot")
        self._update_order_preview()

    def _reset_ema_cross_override_after_send(self, intent: OrderIntent) -> None:
        """Consume only the activation used by this POST; keep the sent order intact."""
        with self.queue.store.database:
            current = self.bridge.read_config()
            activation = intent.details.get("ema_cross_override_activation")
            if not activation or current.ema_cross_override_id(intent.symbol, intent.execution_mode) != activation:
                return
            overrides = dict(current.ema_cross_overrides)
            overrides.pop(f"{intent.execution_mode}|{intent.symbol}", None)
            self.bridge.write_config(replace(current, ema_cross_overrides=overrides))

    def _finish_bot_toggle(self, enabled: bool, error: str = "") -> None:
        self._bot_toggle_busy = False
        if error:
            # A failed OFF write must never restore automatic selling. Keep
            # the local execution gate shut until another explicit toggle.
            self._bot_sync_until = float("inf")
            self._paint_bot(False, force=True)
            self._log(f"Không lưu được trạng thái BOT; giữ OFF tại app: {error}", "bot")
            return
        self._bot_sync_until = time.time() + 3.0
        self._paint_bot(enabled, force=True)
        if not enabled:
            cancelled: list[OrderIntent] = []
            broker_managed: list[OrderIntent] = []
            for mode in ("PAPER", "REAL"):
                local_cancelled, local_broker_managed = (
                    self.execution.cancel_unsubmitted_bot_orders(mode)
                )
                cancelled.extend(local_cancelled)
                broker_managed.extend(local_broker_managed)
            if cancelled:
                self._log(
                    f"BOT OFF · đã hủy {len(cancelled)} yêu cầu mua/bán tự động chưa gửi.",
                    "bot",
                )
            for intent in broker_managed:
                self._log(
                    f"BOT OFF · {intent.symbol} có {intent.side} {intent.status} "
                    "đã lên luồng broker; cần kiểm tra/hủy thủ công.",
                    "bot",
                )
        self._log(
            "BOT ON · cho phép mua/bán tự động theo RULE và quyền vị thế."
            if enabled
            else "BOT OFF · dừng mua/bán tự động ở REAL/PAPER; vẫn đối soát và cho phép lệnh tay.",
            "bot",
        )

    def _paint_bot(self, enabled: bool, *, force: bool = False) -> None:
        enabled = bool(enabled)
        if not force and enabled != self._bot_enabled:
            if self._bot_toggle_busy or time.time() < self._bot_sync_until:
                return
        self._bot_enabled = enabled
        pause_active = False
        if enabled:
            try:
                selected_mode = self.mode.get()
                pause_active = bool(self.rule_state.entry_pause(selected_mode).get("active", False))
            except (AttributeError, RuntimeError, tk.TclError):
                # Lightweight tests and the first paint during startup may not
                # have the rule state/mode widget wired yet.
                pause_active = False
        if pause_active:
            text, colour, hover = "BOT · CHỜ", COL_WARN, "#D97706"
        elif enabled:
            text, colour, hover = "BOT · ON", COL_GREEN, "#16A34A"
        else:
            text, colour, hover = "BOT · OFF", COL_GRAY, "#BFDBFE"
        self.bot_button.configure(
            text=text,
            fg_color=colour,
            hover_color=hover,
        )

    def _advanced(self) -> None:
        popup = self._advanced_popup
        if popup and popup.top.winfo_exists():
            popup.show()
            return
        self._advanced_popup = ConnectionPopup(
            self,
            self.settings,
            self.account_id,
            self.real,
            self._settings_saved,
            self._apply_dnse_account,
            lambda visible: self._set_tool_popup_state("CONNECTION", visible),
            self._reset_paper,
            defer_build=True,
        )

    def _rule_settings(self) -> None:
        if config.VIKING_MODE:
            return
        if getattr(self, "_rule_popup_opening", False):
            return
        self._rule_popup_opening = True
        try:
            self._cancel_rule_preload()
            popup = self._rule_settings_popup
            if popup and popup.top.winfo_exists():
                if not popup._has_been_shown and not popup.matches_settings(self.settings):
                    popup._close()
                else:
                    # History and Connection may replace the settings object.
                    # Retain an opened form's draft while saving into current settings.
                    popup.settings = self.settings
                    popup.show()
                    return
            self._rule_settings_popup = self._create_rule_popup()
        finally:
            self._rule_popup_opening = False

    def _create_rule_popup(self, *, show: bool = True) -> RuleSettingsPopup:
        if config.VIKING_MODE:
            raise RuntimeError("RULE được quản lý nội bộ trong VIKING MODE")
        return RuleSettingsPopup(
            self, self.settings, self.account_id, self._settings_saved,
            lambda visible: self._set_tool_popup_state("RULE", visible),
            trade_state=self.trade_state, defer_build=True,
            show_on_create=show, on_closed=self._schedule_rule_preload,
        )

    def _schedule_rule_preload(self) -> None:
        if config.VIKING_MODE:
            return
        if not self.running or getattr(self, "_rule_popup_opening", False):
            return
        popup = self._rule_settings_popup
        if popup and popup.top.winfo_exists():
            return
        if getattr(self, "_rule_preload_after", None) is None:
            # Let the main window and startup services settle first. All widget
            # work remains on Tk's thread, split into the existing small stages.
            self._rule_preload_after = self.after(2000, self._preload_rule_settings)

    def _cancel_rule_preload(self) -> None:
        handle = getattr(self, "_rule_preload_after", None)
        if handle is not None:
            self.after_cancel(handle)
            self._rule_preload_after = None

    def _preload_rule_settings(self) -> None:
        self._rule_preload_after = None
        if config.VIKING_MODE:
            return
        if not self.running or getattr(self, "_rule_popup_opening", False):
            return
        popup = self._rule_settings_popup
        if popup and popup.top.winfo_exists():
            return
        self._rule_popup_opening = True
        try:
            self._rule_settings_popup = self._create_rule_popup(show=False)
        except Exception:
            self.logger.exception("RULE preload failed; opening RULE can retry")
        finally:
            self._rule_popup_opening = False

    def _set_tool_popup_state(self, name: str, visible: bool) -> None:
        button = self.rule_button if name == "RULE" else self.connection_button
        button.configure(
            fg_color=COL_GREEN if visible else COL_GRAY,
            hover_color="#16A34A" if visible else "#BFDBFE",
        )

    def _reset_paper(self, balance: float) -> None:
        self.paper.initial_balance = float(balance)
        self.paper.reset(balance)
        self._log(f"PAPER reset · {balance:,.0f} VND")
        self._refresh_local()

    def _settings_saved(self) -> None:
        save_settings(self.settings, self.account_id)
        sync = getattr(getattr(self, "rule_state", None), "sync_ema_watchlist", None)
        if callable(sync):
            admitted = datetime.now(VN_TZ)
            symbols = set(self.settings.watchlist) | set(self.settings.priority_symbols)
            for stream in ("REAL", "PAPER"):
                sync(symbols, stream, now=admitted)
        with self.queue.store.database:
            current = self.bridge.read_config()
            self.bridge.write_config(
                replace(current,
                    watchlist=list(self.settings.watchlist),
                    paper_mode=self.settings.paper_mode,
                    bot_enabled=current.bot_enabled,
                )
            )
        self.symbol_entry.configure(values=self.settings.watchlist or ["FPT"])
        self._reload_telegram()
        self._refresh_local()

    def _apply_dnse_account(self, account_id: str) -> None:
        selected = config.normalize_account_id(account_id)
        if selected != config.normalize_account_id(self.account_id):
            self._log(f"Đổi workspace {self.account_id} → {selected}; đang khởi động lại {APP_NAME}.")
            self.close()
            subprocess.Popen(
                [sys.executable, "-m", "viking_v2.main", "--account", selected],
                cwd=config.PROJECT_ROOT,
            )
            return
        self.real.api_key = os.getenv("DNSE_API_KEY", "")
        self.real.api_secret = os.getenv("DNSE_API_SECRET", "")
        self.real.account_no = selected
        self.real.connect()
        self._restart_daemon()

    def _stop_daemon(self) -> None:
        process = self.daemon_process
        self.daemon_process = None
        if not process or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        output_worker = getattr(self, "_daemon_output_thread", None)
        if output_worker is not None:
            output_worker.join(timeout=2)

    def _start_daemon(self) -> None:
        if not self.running or (self.daemon_process and self.daemon_process.poll() is None):
            return
        self.bridge.log_dir.mkdir(parents=True, exist_ok=True)
        self.daemon_process = subprocess.Popen(
            [sys.executable, "-m", "viking_v2.services.daemon", "--account", self.account_id],
            cwd=config.PROJECT_ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env={**os.environ, "MONEY_HUNTER_DAEMON_CAPTURED": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._daemon_output_thread = capture_process_output(
            self.daemon_process, self.bridge.log_dir / "daemon-process.log",
        )
        self._daemon_started_at = time.time()
        self._daemon_dead_pid = 0
        self._daemon_restart_after = self._daemon_started_at + 2.0
        self._log("Daemon V2 đã khởi động.", "bot")

    def _restart_daemon(self) -> None:
        try:
            self._daemon_crash_times.clear()
            self._daemon_restart_blocked = False
            self._stop_daemon()
            self._start_daemon()
            self._log("Đã áp dụng kết nối DNSE và khởi động lại daemon.", "bot")
        except Exception as exc:
            self._log(f"Đã lưu DNSE nhưng không khởi động lại được daemon: {exc}", "bot")

    def _reload_telegram(self, *, force: bool = False) -> None:
        if not hasattr(self, "_telegram_session_token"):
            self._telegram_session_token = os.getenv(
                self.settings.telegram_token_env, "",
            )
        token = str(self._telegram_session_token or "")
        signature = (
            bool(self.settings.telegram_enabled),
            str(self.settings.telegram_chat_id or "").strip(),
            str(token or "").strip(),
            str(self.settings.telegram_buy_delivery_mode),
            int(self.settings.telegram_buy_batch_minutes),
            bool(self.settings.telegram_replay_missed),
        )
        delivery_epoch = self.rule_state.configure_telegram_delivery(
            bool(signature[0] and signature[1] and signature[2]), signature[1], replay_missed=signature[5])
        if not force and signature == self._telegram_signature:
            if self.telegram and not DashboardActionsMixin._telegram_notification_enabled(
                self, "buy_queued",
            ):
                self.telegram.cancel_pending_buys()
            return
        previous = self.telegram
        previous_signature = self._telegram_signature
        enabled, chat_id, token, delivery_mode, batch_minutes, replay_missed = signature
        effective_batch_minutes = batch_minutes if delivery_mode == "BATCH" else 0
        same_connection = (
            previous is not None and previous_signature is not None
            and previous_signature[:3] == signature[:3]
            and previous_signature[5:] == signature[5:]
        )
        if previous and not same_connection:
            previous.deactivate()
        self._telegram_signature = signature
        self.telegram = previous if same_connection else None
        if enabled and chat_id and token:
            if same_connection:
                if not DashboardActionsMixin._telegram_notification_enabled(self, "buy_queued"):
                    self.telegram.cancel_pending_buys()
                self.telegram.configure_buy_delivery(buy_batch_minutes=effective_batch_minutes)
            else:
                self.telegram = SignalTelegramService(
                    TelegramClient(token), chat_id=chat_id,
                    buy_batch_minutes=effective_batch_minutes,
                    delivery_allowed=lambda: bool(self.settings.telegram_enabled
                        and self.rule_state.telegram_delivery_current(delivery_epoch)),
                )
            delivery = f"gom {batch_minutes} phút" if delivery_mode == "BATCH" else "gửi ngay"
            self._log(f"Telegram BUY {delivery}; CLOSED gửi ngay đã áp dụng.")

    def _telegram_notification_enabled(self, key: str) -> bool:
        values = getattr(self.settings, "telegram_notifications", {})
        groups = getattr(self.settings, "telegram_groups", {})
        for group, (_, keys) in config.TELEGRAM_NOTIFICATION_GROUPS.items():
            if key in keys and isinstance(groups, dict) and not groups.get(group, True):
                return False
        inherited = "protect" if key in {"protect_armed", "dynamic_protect", "exit_wait", "sl_tp"} else key
        return bool(values.get(key, values.get(inherited, False))) if isinstance(values, dict) else False

    def _technical_telegram_batch_enabled(self) -> bool:
        return bool(getattr(self.settings, "telegram_batch_technical_signals", False)
                    and getattr(self.settings, "telegram_buy_delivery_mode", "IMMEDIATE") == "BATCH")

    def _telegram_cooldown_seconds(self, key: str) -> float:
        values = getattr(self.settings, "telegram_cooldown_minutes", {})
        if not isinstance(values, dict):
            return 0.0
        try:
            fallback = values.get("protect", 0.0) if key in {"dynamic_protect", "sl_tp"} else 0.0
            return max(0.0, float(values.get(str(key or ""), fallback) or 0.0) * 60.0)
        except (TypeError, ValueError):
            return 0.0

    def _technical_notification_session(self, symbol: str, mode: str, decision=None) -> dict:
        details = getattr(decision, "details", {}) or {}
        return notification_session(symbol, getattr(self, "settings", None),
                                    getattr(self, "_technical_signal_status", {}),
                                    exchange=details.get("exchange", ""), mode=mode)

    def _claim_telegram_event(self, key: str, symbol: str, occurrence: str, *, deliver: bool = True) -> bool:
        category = str(key or "").split("|", 1)[0]
        alert_key = f"TELEGRAM|{str(key or '').upper()}|{str(symbol or '').upper()}"
        if not self.rule_state.observe_telegram_event(alert_key, str(occurrence or "")):
            return False
        if not getattr(self.settings, "telegram_enabled", True) or not deliver:
            return False
        return self.rule_state.claim_alert_with_cooldown(
            alert_key,
            str(occurrence or ""),
            DashboardActionsMixin._telegram_cooldown_seconds(self, category),
        )

    def _notify_rule_signal(
        self,
        symbol: str,
        decision: StrategyDecision,
        tick: dict[str, Any],
        *,
        signal_id: str = "",
        entry_id: str = "",
        execution_mode: str = "",
        order_intent: OrderIntent | None = None,
    ) -> dict[str, Any] | None:
        if decision.reason == "BUY_SIGNAL_ALREADY_PROCESSED":
            return None  # A repeated poll is neither a new BUY nor a new failure notice.
        service = self.telegram
        details = decision.details if isinstance(decision.details, dict) else {}
        if order_intent and order_intent.side == "SELL" and order_intent.source == "EM":
            DashboardActionsMixin._notify_buy_order_progress(self, order_intent)
        # A quiet poll/missing data never resets Telegram's PROTECT latch.
        # Rearm only after a fresh matched quote actually recovers above its floor.
        stage = str(details.get("protection_stage", ""))
        trade_id = str(details.get("trade_id", ""))
        if stage in {"ARM", "DYN"} and trade_id and quote_is_fresh(tick, symbol):
            self.rule_state.observe_telegram_protect_price(
                f"TELEGRAM|EXIT|{stage}|{execution_mode}|{trade_id}|{symbol}".upper(),
                _price_unit(tick.get("price", 0)), _number(details.get("normal_trigger_price")))
        for notice in details.get("exit_wait_notices") or []:
            kind = notice.get("kind", "")
            if kind.startswith("PROTECT ") and quote_is_fresh(tick, symbol):
                level = _number(details.get("normal_trigger_price")) if kind == f"PROTECT {stage}" else _number(notice.get("protect_price"))
                if level > 0 and _price_unit(tick.get("price", 0)) > level:
                    self.rule_state.observe_telegram_protect_price(
                        f"TELEGRAM|EXIT|{kind.removeprefix('PROTECT ')}|{execution_mode}|{trade_id}|{symbol}".upper(),
                        _price_unit(tick.get("price", 0)), level)
                    continue  # Retained evidence of a cleared breach is not a new alert.
            category = ("indicator_exit" if kind == "E" else "dynamic_protect" if kind == "PROTECT DYN"
                        else "sl_tp" if kind in {"STOP_LOSS", "TAKE_PROFIT"} else "protect")
            family = kind.removeprefix("PROTECT ")
            if (service and self.settings.telegram_enabled
                    and DashboardActionsMixin._telegram_notification_enabled(self, category)
                    and DashboardActionsMixin._telegram_notification_enabled(self, "exit_wait")):
                DashboardActionsMixin._queue_telegram_notice(
                    self, service, category, f"EXIT|{family}|{execution_mode}|{details.get('trade_id', '')}", symbol,
                    notice["occurrence"], {**notice, "notice_kind": "EXIT_WAIT"})
        arm_notice = details.get("protect_arm_notice")
        start_notice = details.get("protect_dynamic_start_notice")
        if (isinstance(start_notice, dict) and trade_id and service and self.settings.telegram_enabled
                and DashboardActionsMixin._telegram_notification_enabled(self, "protect_armed")
                and DashboardActionsMixin._telegram_notification_enabled(self, "dynamic_protect")):
            DashboardActionsMixin._queue_telegram_notice(
                self, service, "protect_armed", f"DYNAMIC_START|{execution_mode}|{trade_id}", symbol,
                trade_id, {**start_notice, "notice_kind": "DYNAMIC_START"})
        if (isinstance(arm_notice, dict) and service and self.settings.telegram_enabled
                and DashboardActionsMixin._telegram_notification_enabled(self, "protect_armed")):
            occurrence = f"{details.get('trade_id', '')}|{arm_notice['armed_at']}"
            DashboardActionsMixin._queue_telegram_notice(
                self, service, "protect_armed", f"PROTECT_ARM|{execution_mode}", symbol,
                occurrence, {**arm_notice, "notice_kind": "PROTECT_ARM"},
            )
        candle_key = str(
            details.get("signal_cycle") or details.get("candle_key", "") or ""
        )
        raw_price = (
            tick.get("price")
            or tick.get("lastPrice")
            or tick.get("matchPrice")
            or tick.get("expected_price")
            or tick.get("expectedPrice")
            or tick.get("bid")
            or tick.get("ask")
            or 0
        )
        price = _price_unit(raw_price)
        signal = str(decision.signal or "").upper()

        session = DashboardActionsMixin._technical_notification_session(self, symbol, execution_mode, decision)
        if session["ended"]:
            self.rule_state.close_telegram_buy_watch(symbol, execution_mode)
        technical = (DashboardActionsMixin._technical_buy_snapshot(self, decision, price)
                     if session["active"] else None)
        if technical:
            technical["session"] = session
            technical["event_at"] = details.get("signal_time") or technical["observed_at"]
        settings = getattr(self, "settings", None)
        rules = getattr(settings, "rule_parameters", {}) or {}
        session_key = "|".join(str(value) for value in (
            session["day"],
            getattr(settings, "telegram_chat_id", ""),
            rules.get("buy_signal_use_ema", True), rules.get("buy_signal_use_rsi", True),
            rules.get("buy_ema_fast", 3), rules.get("buy_ema_slow", 6), rules.get("rsi_period", 14),
        ))
        watch, lost = self.rule_state.observe_telegram_buy(
            symbol, execution_mode, technical["valid"] if technical else None,
            session_key=session_key, snapshot=technical,
            queued=bool((order_intent and order_intent.side == "BUY") or (decision.action == "BUY" and signal_id)
                        or decision.reason == "BUY_ALREADY_PENDING"),
        )
        if lost and session["active"]:
            DashboardActionsMixin._notify_buy_lost(self, lost)
        elif (session["active"] and watch.get("lost_snapshot") and not watch.get("active") and not watch.get("queued")
              and DashboardActionsMixin._technical_telegram_batch_enabled(self)):
            # A BUY retained for a digest can lose its conditions before delivery.
            # Replace it with the latest loss rather than report a stale BUY.
            DashboardActionsMixin._notify_buy_lost(self, watch)

        event = str(decision.event or "").upper()
        triggered_events = {
            str(value or "").upper()
            for value in (details.get("triggered_events") or [])
        }
        if (details.get("exit_wait_notices") and (
                decision.reason == "PROTECT_WAITING_SETTLEMENT" or details.get("auto_sell_paused")
                or (event == "INDICATOR_EXIT_ALERT" and int(details.get("sellable_quantity", 100) or 0) < 100))):
            return None  # The durable position notice already covers this observation.
        protect_hit = event == "PROTECT_ALERT" or (
            decision.action == "SELL"
            and (
                bool(PROTECTION_EVENTS.intersection(triggered_events))
                or bool(PROTECTION_EVENTS.intersection(str(decision.reason or "").upper().split("+")))
            )
        )
        if order_intent and order_intent.side == "SELL":
            DashboardActionsMixin._notify_buy_order_progress(self, order_intent)
            return None
        if protect_hit:
            stage = str(details.get("protection_stage", "ARM") or "ARM")
            category = "dynamic_protect" if stage == "DYN" else "protect"
            if not service or not DashboardActionsMixin._telegram_notification_enabled(self, category):
                return None
            if order_intent and not DashboardActionsMixin._telegram_notification_enabled(self, "sell_queued"):
                return None
            if order_intent and order_intent.status in {"PENDING", "SENDING"}:
                return None  # Normal queue creation stays in the app; broker progress has its own notice.
            occurrence = str(
                details.get("protect_occurrence")
                or details.get("signal_cycle")
                or details.get("candle_key")
                or f"{decision.timestamp:.6f}"
            )
            payload = {
                    "symbol": symbol,
                    "price": price,
                    "mfe_pct": float(details.get("normal_mfe_pct", 0.0) or 0.0),
                    "peak_price": float(details.get("normal_peak_price", 0.0) or 0.0),
                    "protect_price": float(details.get("normal_trigger_price", 0.0) or 0.0),
                    "sell_pct": float(details.get("sell_share_pct", 0.0) or 0.0),
                    "dynamic": bool(details.get("normal_dynamic_enabled", False)),
                    "stage": str(details.get("protection_stage", "") or ""),
                    "arm_policy": str(details.get("arm_policy", "") or ""),
                    "dynamic_policy": str(details.get("dynamic_policy", "") or ""),
                    "arm_pct": float(details.get("normal_arm_pct", 0.0) or 0.0),
                    "giveback_pct": float(details.get("normal_giveback_pct", 0.0) or 0.0),
                    "trail_basis": str(details.get("normal_trail_basis", "") or ""),
                    "repeat_below_arm_enabled": bool(details.get("normal_repeat_below_arm_enabled", False)),
                    "atr_value": float(details.get("normal_atr_value", 0.0) or 0.0),
                    "order_id": order_intent.id if order_intent else "",
                    "order_quantity": order_intent.quantity if order_intent else 0,
                    "order_status": order_intent.status if order_intent else "",
                    "atr_pct": float(details.get("normal_atr_pct", 0.0) or 0.0),
                    "atr_activation_multiplier": float(
                        details.get("normal_atr_activation_multiplier", 0.0) or 0.0
                    ),
                    "atr_multiplier": float(
                        details.get("normal_atr_multiplier", 0.0) or 0.0
                    ),
                    "atr_activation_enabled": bool(details.get("normal_atr_activation_enabled", True)),
                    "atr_trail_enabled": bool(details.get("normal_atr_trail_enabled", True)),
                    "retention_pct": float(
                        details.get("normal_retention_pct", 0.0) or 0.0
                    ),
                    "retention_until_pct": float(
                        details.get("normal_retention_until_pct", 0.0) or 0.0
                    ),
                    "retention_enabled": bool(details.get("normal_retention_enabled", True)),
                    "retention_until_enabled": bool(details.get("normal_retention_until_enabled", True)),
                    "policy": "AUTO" if decision.action == "SELL" else "ALERT",
                    "execution_mode": execution_mode,
                    "initial_hit": int(details.get("normal_event_count", 0) or 0) == 0,
                    "observed_at": order_intent.created_at if order_intent else decision.timestamp,
                }
            if details.get("protect_step") is not None:
                payload["protect_step"] = dict(details["protect_step"])
                payload["price"] = payload["protect_step"]["price"]
                payload["observed_at"] = datetime.fromtimestamp(decision.timestamp, VN_TZ).isoformat()
            DashboardActionsMixin._queue_telegram_notice(
                self, service, category, f"EXIT|{stage}|{execution_mode}|{details.get('trade_id', '')}",
                symbol, occurrence, {**payload, "notice_kind": "PROTECT_HIT"})
            return None

        if event == "INDICATOR_EXIT_ALERT":
            if not service or not DashboardActionsMixin._telegram_notification_enabled(self, "indicator_exit"):
                return None
            occurrence = str(
                details.get("signal_cycle") or details.get("candle_key", "") or ""
            )
            indicators = (
                details.get("indicators")
                if isinstance(details.get("indicators"), dict) else {}
            )
            payload = {
                    "symbol": symbol,
                    "price": price,
                    "ema_fast_period": int(
                        indicators.get("sell_ema_fast_period", 0) or 0
                    ),
                    "ema_slow_period": int(
                        indicators.get("sell_ema_slow_period", 0) or 0
                    ),
                    "ema_fast": float(indicators.get("sell_ema_fast", 0.0) or 0.0),
                    "ema_slow": float(indicators.get("sell_ema_slow", 0.0) or 0.0),
                    "rsi_period": int(indicators.get("rsi_period", 0) or 0),
                    "rsi": float(indicators.get("rsi", 0.0) or 0.0),
                    "rsi_previous": float(
                        indicators.get("rsi_previous", 0.0) or 0.0
                    ),
                    "ema_enabled": bool(details.get("indicator_exit_use_ema", True)),
                    "rsi_enabled": bool(details.get("indicator_exit_use_rsi", True)),
                    "execution_mode": execution_mode,
                    "observed_at": details.get("indicator_exit_observed_at", details.get("signal_time", decision.timestamp)),
                }
            DashboardActionsMixin._queue_telegram_notice(
                self, service, "indicator_exit", f"EXIT|E|{execution_mode}|{details.get('trade_id', '')}",
                symbol, occurrence, {**payload, "notice_kind": "INDICATOR_ALERT"})
            return None

        # A raw SELL signal is never sent to Telegram.  If the earlier BUY did
        # not become a real position, forget it silently so the next BUY can
        # receive a new ID.  An actual position keeps the ID until fully closed.
        if signal == "SELL":
            record = self.rule_state.active_telegram_signal(symbol, execution_mode)
            if record and not self.trade_state.get(str(record.get("id", ""))):
                self.rule_state.discard_telegram_signal(symbol, execution_mode)
            return None

        if not service:
            return None
        # Technical information is independent of entry permission. It is
        # delivered for both blocked candidates and successfully planned BUYs;
        # the queue and every trading guard remain untouched by this alert.
        queued_buy = bool(order_intent and order_intent.side == "BUY" and
                          DashboardActionsMixin._telegram_notification_enabled(self, "buy_queued"))
        if not queued_buy:
            self._notify_signal_only(
                service, symbol, signal, decision, price, execution_mode,
                watch_id=str(watch.get("id", "")), snapshot=technical,
            )
        if decision.action != "BUY" or signal != "BUY" or not signal_id:
            return None
        if not (
            DashboardActionsMixin._telegram_notification_enabled(self, "buy_queued")
            or DashboardActionsMixin._telegram_notification_enabled(self, "closed")
        ):
            return None
        record = self.rule_state.open_telegram_signal(
            symbol,
            candle_key,
            price=price,
            market_state=decision.market_state,
            signal_id=signal_id,
            stream=execution_mode,
        )
        if not record:
            record = self.rule_state.active_telegram_signal(symbol, execution_mode)
            if (not entry_id or not record or record.get("id") != signal_id
                    or not (details.get("entry_checks") or {}).get("scale_in_allowed")
                    or not DashboardActionsMixin._telegram_notification_enabled(self, "buy_queued")
                    or not DashboardActionsMixin._claim_telegram_event(self, f"buy_entry|{execution_mode}", symbol, entry_id)):
                return record
        if order_intent is not None:
            return record  # Send only broker acceptance/fills, rather than a second normal queued message.
        if DashboardActionsMixin._telegram_notification_enabled(self, "buy_queued"):
            threading.Thread(
                target=service.notify_buy,
                kwargs={
                    "symbol": symbol,
                    "signal_id": str(record.get("id", "")) + (f"/{entry_id}" if entry_id else ""),
                    "price": price,
                    "market_state": decision.market_state,
                    "execution_mode": execution_mode,
                },
                daemon=True,
            ).start()
        return record

    def _technical_buy_snapshot(self, decision: Any, price: float) -> dict[str, Any] | None:
        """Evaluate selected EMA/RSI only; bad/missing data cannot cancel BUY."""
        details = decision.details if isinstance(decision.details, dict) else {}
        marks = details.get("indicators")
        if (not isinstance(marks, dict) or marks.get("signal_ready") is False
                or not math.isfinite(price) or price <= 0):
            return None
        rules = getattr(self.settings, "rule_parameters", {}) or {}
        ema_enabled = bool(rules.get("buy_signal_use_ema", True))
        rsi_enabled = bool(rules.get("buy_signal_use_rsi", True))
        if not (ema_enabled or rsi_enabled):
            return None
        keys = (["buy_ema_fast", "buy_ema_slow"] if ema_enabled else []) + (
            ["rsi", "rsi_previous"] if rsi_enabled else []
        )
        try:
            values = {key: float(marks[key]) for key in keys}
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
        if any(not math.isfinite(value) for value in values.values()):
            return None
        if (ema_enabled and min(values["buy_ema_fast"], values["buy_ema_slow"]) <= 0
                or rsi_enabled and not all(0 <= values[key] <= 100 for key in ("rsi", "rsi_previous"))):
            return None
        values.update({
            "buy_ema_fast_period": marks.get("buy_ema_fast_period") or rules.get("buy_ema_fast", 3),
            "buy_ema_slow_period": marks.get("buy_ema_slow_period") or rules.get("buy_ema_slow", 6),
            "rsi_period": marks.get("rsi_period") or rules.get("rsi_period", 14),
        })
        indicator_price = marks.get("indicator_price")
        try:
            sampled_price = _price_unit(float(indicator_price)) if indicator_price is not None else price
        except (TypeError, ValueError, OverflowError):
            sampled_price = price
        if not math.isfinite(sampled_price) or sampled_price <= 0:
            return None
        return {
            "valid": (not ema_enabled or values["buy_ema_fast"] > values["buy_ema_slow"])
                     and (not rsi_enabled or values["rsi"] > values["rsi_previous"]),
            "price": sampled_price, "indicators": values,
            "ema_enabled": ema_enabled, "rsi_enabled": rsi_enabled,
            "observed_at": str(marks.get("indicator_observed_at") or datetime.fromtimestamp(time.time(), VN_TZ).isoformat()),
        }

    def _notify_buy_lost(self, watch: dict[str, Any]) -> None:
        service = self.telegram
        snapshot = watch.get("lost_snapshot") or {}
        if not service or not snapshot or watch.get("queued"):
            return
        symbol, mode = str(watch.get("symbol", "")), str(watch.get("execution_mode", ""))
        pending = []
        if DashboardActionsMixin._technical_telegram_batch_enabled(self):
            pending = [notice for notice in self.rule_state.pending_telegram_notices()
                       if notice.get("batch_technical") and notice["category"] == "blocked_buy"
                       and notice.get("watch_id") == watch.get("id")
                       and notice["symbol"] == symbol and notice["execution_mode"] == mode]
        if not watch.get("announced") and not pending:
            return
        if not DashboardActionsMixin._telegram_notification_enabled(self, "buy_lost"):
            for notice in pending:
                self.rule_state.discard_telegram_notice(notice["id"])
            return
        DashboardActionsMixin._queue_telegram_notice(
            self, service, "buy_lost", f"buy_lost|{mode}", symbol, str(watch["id"]),
            {"symbol": symbol, "execution_mode": mode,
                    **{key: snapshot[key] for key in (
                        "price", "indicators", "ema_enabled", "rsi_enabled", "observed_at",
                     )}}, watch_id=str(watch["id"]), session=snapshot.get("session"),
        )

    def _queue_telegram_notice(self, service: Any, category: str, key: str, symbol: str,
                               occurrence: str, payload: dict, *, watch_id: str = "", session=None) -> None:
        if not self.settings.telegram_enabled or self.telegram is not service:
            return
        batch = (category in {"blocked_buy", "buy_lost"}
                 and DashboardActionsMixin._technical_telegram_batch_enabled(self))
        identity = self.rule_state.queue_telegram_notice(
            f"TELEGRAM|{key.upper()}|{symbol.upper()}", occurrence,
            {"category": category, "symbol": symbol, "execution_mode": payload["execution_mode"],
             "destination": str(getattr(service, "chat_id", getattr(self.settings, "telegram_chat_id", ""))),
             "payload": payload, "watch_id": watch_id, "batch_technical": batch,
             "session": dict(session or {})},
            0.0 if batch else DashboardActionsMixin._telegram_cooldown_seconds(self, category),
        )
        if identity and not batch:
            DashboardActionsMixin._dispatch_telegram_notice(self, identity, service)

    def _technical_position_context(self, symbol: str, mode: str) -> dict | None:
        from ..services.position_notifications import position_notice_context
        read_cycles = getattr(getattr(self, "trade_state", None), "list_cycles", None)
        read_intents = getattr(getattr(self, "queue", None), "list_all", None)
        snapshot = (displayed_account_snapshot(self, mode) if mode in getattr(self, "snapshots", {}) else None)
        context = position_notice_context(symbol, mode,
            cycles=read_cycles() if callable(read_cycles) else (),
            positions=snapshot[1] if snapshot is not None else None,
            intents=read_intents() if callable(read_intents) else ())
        if context is not None and callable(getattr(getattr(self, "trade_state", None), "active_for", None)) and callable(read_intents):
            from ..trading.portfolio import priority_entry_orders
            settings = self.settings
            context.update(priority_entry_orders(symbol, mode, self.trade_state, self.queue,
                getattr(settings, "priority_capital_enabled", False), getattr(settings, "priority_symbols", []),
                getattr(settings, "priority_allocations", {})))
        return context

    def _technical_telegram_notice_is_current(self, notice: dict) -> bool:
        watch = self.rule_state.telegram_buy_watch(notice["symbol"], notice["execution_mode"])
        return not (watch and notice.get("watch_id") and (
            watch.get("id") != notice["watch_id"]
            or (notice["category"] == "buy_lost" and (watch.get("active") or watch.get("queued")))
            or (notice["category"] == "blocked_buy" and not watch.get("active"))))

    def _dispatch_technical_telegram_digest(self, service: Any) -> None:
        notices = self.rule_state.claim_telegram_technical_batch(
            max(1, int(self.settings.telegram_buy_batch_minutes)) * 60.0, str(service.chat_id))
        if not notices:
            return

        def send_digest() -> None:
            delivered: set[str] = set()
            try:
                if (not self.settings.telegram_enabled or self.telegram is not service
                        or not DashboardActionsMixin._technical_telegram_batch_enabled(self)):
                    return
                selected = []
                for notice in notices:
                    if not self.rule_state.telegram_delivery_current(notice.get("delivery_epoch", "")):
                        continue  # A new connection owns any retained copy now.
                    delivery = technical_delivery(notice, self.settings, getattr(self, "_technical_signal_status", {}))
                    if (delivery is None or not DashboardActionsMixin._technical_telegram_notice_is_current(self, notice)
                            or not DashboardActionsMixin._telegram_notification_enabled(self, notice["category"])
                            or notice["destination"] != str(service.chat_id)):
                        self.rule_state.discard_telegram_notice(notice["id"])
                    else:
                        payload = {**notice["payload"], **delivery}
                        payload["position_context"] = DashboardActionsMixin._technical_position_context(self, notice["symbol"], notice["execution_mode"])
                        selected.append({**notice, "payload": payload})
                delivered = service.notify_technical_digest(selected)
            except Exception as exc:
                logger = getattr(self, "logger", None)
                if logger:
                    logger.warning("Telegram digest delivery failed: %s", type(exc).__name__)
            finally:
                for notice in notices:
                    lost = self.rule_state.finish_telegram_notice(
                        notice["id"], notice["attempt_id"], sent=notice["id"] in delivered)
                    if lost:
                        DashboardActionsMixin._notify_buy_lost(self, lost)

        threading.Thread(target=send_digest, kwargs={}, daemon=True).start()

    def _dispatch_telegram_notice(self, identity: str, service: Any) -> None:
        notice = self.rule_state.claim_telegram_notice(identity, cooldowns={
            key: DashboardActionsMixin._telegram_cooldown_seconds(self, key)
            for key in set(getattr(self.settings, "telegram_cooldown_minutes", {}) or {}) | {"protect", "dynamic_protect", "sl_tp"}
        })
        if notice is None:
            return

        def send_notice() -> None:
            sent = False
            receipt = {}
            try:
                current_service = getattr(self, "telegram", service)
                destination = str(getattr(current_service, "chat_id", getattr(self.settings, "telegram_chat_id", "")))
                kind = notice["payload"].get("notice_kind")
                if (not self.rule_state.telegram_delivery_current(notice.get("delivery_epoch", ""))
                        or (not self.settings.telegram_enabled and self.settings.telegram_replay_missed)):
                    return  # Do not remove a retained copy rebound to a newer epoch.
                if (not self.settings.telegram_enabled
                        or not DashboardActionsMixin._telegram_notification_enabled(self, notice["category"])
                        or (notice.get("batch_technical")
                            and not DashboardActionsMixin._technical_telegram_notice_is_current(self, notice))
                        or destination != notice["destination"]
                        or (kind == "EXIT_WAIT" and not DashboardActionsMixin._telegram_notification_enabled(self, "exit_wait"))
                        or (kind == "DYNAMIC_START" and not DashboardActionsMixin._telegram_notification_enabled(self, "dynamic_protect"))
                        or (kind == "PROTECT_HIT" and notice["payload"].get("order_id")
                            and not DashboardActionsMixin._telegram_notification_enabled(self, "sell_queued"))):
                    self.rule_state.discard_telegram_notice(identity)
                    return
                if current_service is not service:
                    return  # A reconfigured service may retry this retained notice.
                if kind == "OHLC_HEALTH" and not DashboardActionsMixin._ohlc_notice_is_current(self, notice):
                    self.rule_state.discard_telegram_notice(identity)
                    return
                if (kind in {"SELL_REQUEST", "PROTECT_HIT"} and notice["payload"].get("order_id")
                        and self.rule_state.telegram_order_progress_exists(
                            notice["symbol"], notice["execution_mode"], notice["payload"]["order_id"])):
                    self.rule_state.discard_telegram_notice(identity)
                    return
                delivery = None
                if notice["category"] in TECHNICAL_CATEGORIES:
                    delivery = technical_delivery(notice, self.settings, getattr(self, "_technical_signal_status", {}))
                    if delivery is None:
                        self.rule_state.discard_telegram_notice(identity)
                        return
                position_kinds = {"EXIT_WAIT", "PROTECT_HIT", "SELL_REQUEST", "INDICATOR_ALERT", "PROTECT_ARM", "DYNAMIC_START"}
                position_payload = {key: value for key, value in notice["payload"].items() if key != "notice_kind"}
                if notice["payload"].get("notice_kind") in position_kinds:
                    context = DashboardActionsMixin._technical_position_context(self, notice["symbol"], notice["execution_mode"])
                    position_payload["break_even"] = (context or {}).get("break_even")
                if kind == "OHLC_HEALTH":
                    sent = bool(service.notify_system_alert(
                        summary=notice["payload"]["summary"], execution_mode=notice["execution_mode"],
                        severity=notice["payload"]["severity"]))
                elif notice["category"] == "closed" and kind not in ORDER_PROGRESS_KINDS:
                    payload = notice["payload"]
                    sent = bool(service.notify_closed(
                        cycle=TradeCycle.from_dict(payload["cycle"]), reason=payload["reason"],
                        closing_sale=payload.get("closing_sale")))
                elif notice["payload"].get("notice_kind") == "EXIT_WAIT":
                    sent = bool(service.notify_exit_wait(**position_payload))
                elif notice["payload"].get("notice_kind") == "PROTECT_HIT":
                    sent = bool(service.notify_protect_alert(**position_payload))
                elif notice["payload"].get("notice_kind") == "SELL_REQUEST":
                    sent = bool(service.notify_sell_request(**position_payload))
                elif kind in ORDER_PROGRESS_KINDS:
                    source = notice["payload"]["intent"]
                    if (not notice["payload"].get("closed_cycle")
                            and (source["status"] not in ORDER_PROGRESS_URGENT
                                 or source["side"] == "SELL" and source["status"] == "FILLED")
                            and self.rule_state.telegram_closed_summary_exists(
                                source["symbol"], source["execution_mode"], source.get("trade_id", ""))):
                        self.rule_state.discard_telegram_notice(identity)
                        return
                    previous = self.rule_state.telegram_order_delivery(
                        identity, notice["attempt_id"], service.transport_key)
                    if previous is None:
                        return
                    intent = OrderIntent.from_dict(notice["payload"]["intent"])
                    if notice["payload"].get("closed_cycle"):
                        sent = bool(service.notify_closed(
                            cycle=TradeCycle.from_dict(notice["payload"]["closed_cycle"]), reason=intent.reason,
                            closing_sale=notice["payload"].get("closing_sale"),
                            message_id=previous.get("message_id", 0), receipt=receipt))
                    else:
                        financial = notice["payload"].get("sale_financial")
                        if intent.side == "SELL" and financial is None:
                            from ..services.position_notifications import sale_financial_context
                            cycle_data = notice["payload"].get("sale_cycle")
                            cycle = TradeCycle.from_dict(cycle_data) if cycle_data else None
                            accounting = None
                            reader = getattr(getattr(self, "daily_fees", None), "history", None)
                            if cycle and intent.filled_quantity and reader:
                                try:
                                    from .sell_pnl import sell_pnl_projection
                                    orders = [OrderIntent.from_dict(row) for row in notice["payload"].get("sale_orders", [])]
                                    journal = reader.read_all()
                                    broker_rows = notice["payload"].get("sale_broker", [])
                                    if intent.execution_mode == "REAL":
                                        from .statement_import import statement_broker_rows
                                        broker_rows = statement_broker_rows(self, journal, broker_rows, [cycle], orders)
                                    accounting = sell_pnl_projection(journal, {intent.execution_mode: broker_rows},
                                        [cycle], orders).get((intent.execution_mode, intent.id))
                                except Exception:
                                    pass  # Missing history is explicit; never turn it into zero PnL.
                            financial = sale_financial_context(intent, cycle, accounting)
                            financial = self.rule_state.freeze_telegram_sale_context(identity, notice["attempt_id"], financial)
                            if financial is None:
                                return
                        sent = bool(service.notify_buy_progress(intent,
                            observed_at=notice["payload"].get("observed_at", notice["created_at"]),
                            message_id=previous.get("message_id", 0),
                            new_message=intent.status in ORDER_PROGRESS_URGENT, receipt=receipt,
                            sale_financial=financial, waiting_reason=notice["payload"].get("waiting_reason", "")))
                elif notice["payload"].get("notice_kind") == "INDICATOR_ALERT":
                    sent = bool(service.notify_indicator_exit_alert(**position_payload))
                elif notice["payload"].get("notice_kind") == "PROTECT_ARM":
                    sent = bool(service.notify_protect_armed(**position_payload))
                elif notice["payload"].get("notice_kind") == "DYNAMIC_START":
                    sent = bool(service.notify_dynamic_started(**position_payload))
                else:
                    method = (service.notify_technical_buy if notice["category"] == "blocked_buy"
                              else service.notify_buy_lost)
                    payload = {**{key: value for key, value in notice["payload"].items() if key != "event_at"},
                               **(delivery or {})}
                    payload["position_context"] = DashboardActionsMixin._technical_position_context(self, notice["symbol"], notice["execution_mode"])
                    sent = bool(method(**payload))
            except Exception as exc:
                logger = getattr(self, "logger", None)
                if logger:
                    logger.warning("Telegram notice delivery failed: %s", type(exc).__name__)
            finally:
                lost = self.rule_state.finish_telegram_notice(
                    identity, notice["attempt_id"], sent=sent,
                    **({"message_id": receipt.get("message_id", 0), "transport_key": service.transport_key}
                       if notice["payload"].get("notice_kind") in ORDER_PROGRESS_KINDS else {}))
                if lost:
                    DashboardActionsMixin._notify_buy_lost(self, lost)
                if notice["payload"].get("notice_kind") in ORDER_PROGRESS_KINDS:
                    if sent:
                        service.update_previous_progress(receipt)
                    # A terminal event may have arrived while this request was
                    # in flight. Release its lease, then deliver the new result.
                    for pending in self.rule_state.pending_telegram_notices():
                        if pending["id"] != identity and pending.get("alert_key") == notice["alert_key"]:
                            DashboardActionsMixin._dispatch_telegram_notice(self, pending["id"], service)

        threading.Thread(target=send_notice, kwargs={}, daemon=True).start()

    def _retry_telegram_notices(self) -> None:
        try:
            if not self.settings.telegram_enabled and self.settings.telegram_replay_missed:
                return  # Retain the outbox while explicitly opted into replay.
            exchanges = {**getattr(self.settings, "symbol_exchanges", {}),
                         **(getattr(self, "_technical_signal_status", {}).get("symbol_exchanges") or {})}
            self.rule_state.expire_telegram_buy_watches(exchanges=exchanges)
            service = self.telegram
            for notice in self.rule_state.pending_telegram_notices():
                enabled = DashboardActionsMixin._telegram_notification_enabled(self, notice["category"])
                destination = str(getattr(service, "chat_id", self.settings.telegram_chat_id))
                if (not self.settings.telegram_enabled or not enabled
                        or (notice["category"] in TECHNICAL_CATEGORIES and technical_delivery(
                            notice, self.settings, getattr(self, "_technical_signal_status", {})) is None)
                        or destination != notice["destination"]):
                    self.rule_state.discard_telegram_notice(notice["id"])
                elif (service is not None and not (notice.get("batch_technical")
                        and DashboardActionsMixin._technical_telegram_batch_enabled(self))):
                    DashboardActionsMixin._dispatch_telegram_notice(self, notice["id"], service)
            if (service is not None and self.settings.telegram_enabled
                    and DashboardActionsMixin._technical_telegram_batch_enabled(self)):
                DashboardActionsMixin._dispatch_technical_telegram_digest(self, service)
        except Exception as exc:
            # Notification storage must not stop scheduling UI/trading polls.
            now = time.time()
            logger = getattr(self, "logger", None)
            if logger and now - getattr(self, "_last_telegram_retry_error", 0.0) >= 60:
                self._last_telegram_retry_error = now
                logger.warning("Telegram retry storage failed: %s", type(exc).__name__)

    def _notify_signal_only(
        self, service: Any, symbol: str, signal: str, decision: Any, price: float,
        execution_mode: str, *, watch_id: str = "", snapshot=None,
    ) -> None:
        """Notify EMA/RSI BUY candidates without bypassing trading guards."""
        if not DashboardActionsMixin._telegram_notification_enabled(self, "blocked_buy") or signal != "BUY":
            return
        session = DashboardActionsMixin._technical_notification_session(self, symbol, execution_mode, decision)
        if not session["active"]:
            return
        details = decision.details if isinstance(decision.details, dict) else {}
        snapshot = snapshot or DashboardActionsMixin._technical_buy_snapshot(self, decision, price)
        if not snapshot or not snapshot["valid"]:
            return
        event_at = snapshot.get("event_at", snapshot["observed_at"])
        if watch_id:
            watch = self.rule_state.telegram_buy_watch(symbol, execution_mode)
            if watch.get("id") == watch_id:
                event_at = watch.get("observed_at", event_at)
        occurrence = "|".join(
            (
                signal,
                str(details.get("signal_cycle") or details.get("candle_key") or decision.timestamp),
            )
        )
        if watch_id and DashboardActionsMixin._technical_telegram_batch_enabled(self):
            occurrence = f"BUY|{watch_id}"
        DashboardActionsMixin._queue_telegram_notice(
            self, service, "blocked_buy", f"blocked_buy|{str(execution_mode or '').upper()}|TECHNICAL",
            symbol, occurrence,
            {
                "symbol": symbol,
                "price": snapshot["price"],
                "market_state": decision.market_state,
                "indicators": snapshot["indicators"],
                "ema_enabled": snapshot["ema_enabled"],
                "rsi_enabled": snapshot["rsi_enabled"],
                "execution_mode": execution_mode,
                "observed_at": snapshot["observed_at"],
                "event_at": event_at,
            },
            watch_id=watch_id, session=session,
        )

    def _notify_bot_trade_event(
        self,
        event: str,
        cycle: TradeCycle,
        intent: OrderIntent,
    ) -> None:
        """Persist a position summary; it also serves as the last SELL's result."""
        event = str(event or "").upper()
        if event == "EXTERNAL_SELL":
            occurrence = str(intent.broker_order_id or intent.id)
            if (
                DashboardActionsMixin._claim_telegram_event(
                    self,
                    "external_sell|REAL", cycle.symbol, occurrence,
                    deliver=bool(self.telegram and DashboardActionsMixin._telegram_notification_enabled(self, "external_sell")),
                )
            ):
                threading.Thread(
                    target=self.telegram.notify_external_sell,
                    kwargs={
                        "symbol": cycle.symbol,
                        "quantity": intent.filled_quantity or intent.quantity,
                        "price": float(intent.details.get("fill_price", cycle.avg_exit_price) or 0.0),
                        "remaining_quantity": cycle.open_quantity,
                        "break_even": (DashboardActionsMixin._technical_position_context(self, cycle.symbol, cycle.execution_mode) or {}).get("break_even"),
                        "execution_mode": cycle.execution_mode,
                    },
                    daemon=True,
                ).start()
            if cycle.status != "CLOSED" or cycle.source != "BOT":
                return
        elif event != "CLOSED" or cycle.source != "BOT":
            return
        if (cycle.status != "CLOSED" or cycle.open_quantity != 0 or not self.telegram or not self.settings.telegram_enabled
                or not DashboardActionsMixin._telegram_notification_enabled(self, "closed")):
            if cycle.status == "CLOSED" and cycle.open_quantity == 0:
                self.rule_state.claim_closed_telegram_signal(cycle.symbol, cycle.id, cycle.execution_mode)
            return
        from ..services.position_notifications import closed_sale_context
        # Fill callbacks can carry the request from before the final delta.
        # Read its committed cumulative fills, then persist the display context
        # with the outbox so retries do not change the sale being summarized.
        read_intent = getattr(getattr(self, "queue", None), "get", None)
        closing_intent = (read_intent(intent.id) if callable(read_intent) else None) or intent
        closing_sale = closed_sale_context(cycle, closing_intent)
        progress = bool(closing_sale and closing_intent.status == "FILLED"
                        and closing_intent.source != "EXTERNAL_DNSE")
        # Clean up the optional BUY record and persist CLOSED together. A BUY
        # during OFF has no Telegram record; its new close still deserves a notice.
        # Delivery happens afterwards; a failed send retains the notice across
        # restarts in the same outbox already used for technical notifications.
        with self.rule_state.store.database:
            self.rule_state.claim_closed_telegram_signal(cycle.symbol, cycle.id, cycle.execution_mode)
            identity = self.rule_state.queue_telegram_notice(
                (f"TELEGRAM|SELL_PROGRESS|{cycle.execution_mode}|{closing_intent.id}|{cycle.symbol}".upper()
                 if progress else f"TELEGRAM|CLOSED|{cycle.execution_mode}|{cycle.id}|{cycle.symbol}"),
                f"CLOSED|{cycle.id}" if progress else cycle.id,
                {"category": "closed", "symbol": cycle.symbol,
                 "execution_mode": cycle.execution_mode,
                 "destination": str(getattr(self.telegram, "chat_id", self.settings.telegram_chat_id)),
                 "payload": ({"notice_kind": "SELL_PROGRESS", "intent": closing_intent.to_dict(),
                              "closed_cycle": cycle.to_dict(),
                              "closing_sale": {**closing_sale, "order_id": closing_intent.id},
                              "observed_at": time.time()}
                             if progress else {"cycle": cycle.to_dict(), "reason": intent.reason,
                                               "closing_sale": closing_sale})},
            )
        if identity:
            DashboardActionsMixin._dispatch_telegram_notice(self, identity, self.telegram)

    def _show_order_notice(self, title: str, explanation: str, *, warning: bool = False) -> None:
        """Report manual order failures inline; popup preference changes no guard."""
        explanation = str(explanation or title)
        from .view import short_order_reason
        self._manual_order_notice = {
            "form": _order_form_key(self), "until": time.monotonic() + 15.0,
            "summary": short_order_reason(explanation.splitlines()[0]), "hint": explanation,
            "level": "WARNING" if warning else "ERROR",
        }
        _render_order_notice(self)
        if not self.settings.skip_order_popups:
            show = messagebox.showwarning if warning else messagebox.showerror
            show(title, explanation, parent=self)

    def _submit(self, side: str) -> None:
        self._manual_order_notice = {}
        symbol = self.symbol.get().strip().upper()
        kind = self.order_type.get()
        mode = self.mode.get()

        def blocked(title: str, explanation: str) -> None:
            from .view import _order_form_key
            key = (_order_form_key(self), side, explanation.splitlines()[0])
            now = time.monotonic()
            previous = getattr(self, "_last_blocked_order_log", {})
            if previous.get("key") != key or now - previous.get("at", 0) >= 30:
                self._log(f"{mode} {side} {symbol} · {kind} · CHƯA GỬI: {explanation}", "manual")
                self._last_blocked_order_log = {"key": key, "at": now}
            feedback = getattr(self, "_preview_auto_feedback", {})
            DashboardActionsMixin._show_order_notice(
                self, title, explanation,
                warning=bool(feedback.get("pending") and explanation == feedback.get("hint")),
            )

        limit_price = 0.0
        if kind == "LO":
            try:
                entered = float(self.price.get().replace(",", ""))
                limit_price = entered / 1000.0 if entered >= 1000 else entered
            except ValueError:
                blocked("Đặt lệnh", "Giá LO không hợp lệ.")
                return
            if not math.isfinite(limit_price) or limit_price <= 0:
                blocked("Đặt lệnh", "Lệnh LO bắt buộc có giá lớn hơn 0.")
                return
        raw_quantity = self.quantity.get().strip().replace(",", "")
        if raw_quantity:
            try:
                quantity = int(raw_quantity)
            except ValueError:
                blocked("Đặt lệnh", "Khối lượng phải là số nguyên dương.")
                return
        else:
            entry_price = limit_price
            if kind != "LO":
                entry_price = float(getattr(self, "_current_tick_price", 0.0) or 0.0)
                if kind in {"ATO", "ATC"}:
                    entry_price, _detail = self._auction_preview_price(
                        kind,
                        entry_price,
                        getattr(self, "_current_tick", {}),
                        getattr(self, "_current_market_status", ""),
                    )
            quantity, _budget, _forced_minimum = self._suggested_order_quantity(entry_price)
            if quantity <= 0:
                feedback = getattr(self, "_preview_auto_feedback", {})
                blocked(
                    "Đặt lệnh",
                    feedback.get("hint") or feedback.get("reason") or "Chưa tính được khối lượng AUTO. Xem PREVIEW.",
                )
                return
        if side == "BUY":
            feedback = self._manual_buy_capital_feedback(
                symbol, mode, quantity, kind, limit_price,
                tick=self._shared_tick(symbol) or {},
            )
            if feedback.get("reason"):
                blocked("Đặt lệnh", feedback["hint"])
                return
        if mode == "REAL" and not self.settings.skip_order_popups:
            answer = messagebox.askyesno(
                "Xác nhận lệnh REAL",
                f"{side} {quantity} {symbol} • {kind}" + (f" @ {_display_price(limit_price)}" if kind == "LO" else ""),
                parent=self,
            )
            if not answer:
                self._log(f"{mode} {side} {symbol} · {kind} · CHƯA GỬI: hủy xác nhận.", "manual")
                return
        em_key_map = {
            "normal_protection": "NORMAL",
            "indicator_exit": "IND_EXIT",
        }
        em_modes = [
            em_key_map[key]
            for key, enabled in self._em_states.items()
            if enabled and key in em_key_map
        ]
        sl_mode, sl_value = "DEFAULT", 0.0
        sl_raw = str(self.sl.get() or "").strip().replace(",", "")
        try:
            if sl_raw == self._default_sl_text():
                sl_mode, sl_value = "DEFAULT", 0.0
            elif sl_raw.endswith("%"):
                sl_mode, sl_value = "PERCENT", float(sl_raw[:-1])
            elif sl_raw:
                sl_mode, sl_value = "PRICE", _price_unit(float(sl_raw))
        except ValueError:
            blocked("Đặt lệnh", "Stop Loss không hợp lệ.")
            return
        if (not math.isfinite(sl_value)
                or (sl_mode != "DEFAULT" and (sl_value == 0 or (sl_mode == "PRICE" and sl_value < 0)))):
            blocked("Đặt lệnh", "Stop Loss phải là số hữu hạn, khác 0; giá phải lớn hơn 0.")
            return
        tp_mode, tp_value = "NONE", 0.0
        tp_raw = str(self.tp.get() or "").strip().replace(",", "")
        try:
            if tp_raw.endswith("%"):
                tp_mode, tp_value = "PERCENT", abs(float(tp_raw[:-1]))
            elif tp_raw:
                tp_mode, tp_value = "PRICE", _price_unit(float(tp_raw))
        except ValueError:
            blocked("Đặt lệnh", "Take Profit không hợp lệ.")
            return
        if not math.isfinite(tp_value) or (tp_mode != "NONE" and tp_value <= 0):
            blocked("Đặt lệnh", "Take Profit phải là số hữu hạn, lớn hơn 0.")
            return
        # A manual SELL of a Viking-managed position must close the same trade
        # cycle.  Leaving trade_id blank made the broker position disappear
        # while the backend cycle stayed OPEN, which could corrupt re-entry,
        # loss-streak and position-management state.
        active_cycle = self.trade_state.active_for(symbol, mode)
        if side == "SELL" and len(self.trade_state.active_positions(symbol, mode)) > 1:
            blocked("Đặt lệnh", "Mã có nhiều vị thế. Chọn đúng vị thế trong bảng LỆNH ĐANG CHẠY để bán.")
            return
        trade_id = (
            uuid.uuid4().hex if side == "BUY" else active_cycle.id if active_cycle else ""
        )
        exchange = self._symbol_exchange(symbol)
        if not exchange:
            blocked("Đặt lệnh", f"Chưa xác định sàn của {symbol}.")
            return
        if kind == "ATO" and exchange != "HOSE":
            blocked("Đặt lệnh", f"{exchange} không dùng ATO.")
            return
        if kind == "ATC" and exchange == "UPCOM":
            blocked("Đặt lệnh", "UPCOM không có ATC.")
            return
        runtime_status = self.bridge.read_status()
        runtime_decisions = decisions_for_mode(runtime_status, mode, default_paper=self.settings.paper_mode)
        entry_decision = (
            runtime_decisions.get(symbol)
            if isinstance(runtime_decisions.get(symbol), dict) else {}
        )
        if not decision_is_fresh(entry_decision, symbol, mode):
            entry_decision = {}
        entry_details = (
            entry_decision.get("details")
            if isinstance(entry_decision.get("details"), dict) else {}
        )
        entry_checks = (
            entry_details.get("entry_checks")
            if isinstance(entry_details.get("entry_checks"), dict) else {}
        )
        intent = OrderIntent.create(
            symbol, side, quantity, kind,
            limit_price=limit_price, execution_mode=mode, source="MANUAL",
            trade_id=trade_id, action="OPEN" if side == "BUY" else "CLOSE",
            reason="MANUAL_BUY" if side == "BUY" else "MANUAL_SELL",
            em_modes=em_modes, sl_mode=sl_mode, sl_value=sl_value,
            tp_mode=tp_mode, tp_value=tp_value,
            allow_ato=self.settings.allow_ato and self._symbol_exchange(symbol) == "HOSE",
            allow_atc=self.settings.allow_atc and exchange != "UPCOM",
            entry_market_state=str(entry_decision.get("market_state", "UNKNOWN") or "UNKNOWN"),
            entry_exposure=float(entry_details.get("exposure", 0.0) or 0.0),
            entry_budget=float(entry_checks.get("order_budget", 0.0) or 0.0),
        )
        phase = self._current_market_phase()
        if active_cycle:
            intent.loan_package_id, intent.deal_id = active_cycle.loan_package_id, active_cycle.deal_id
        if side == "BUY":
            tick = self._shared_tick(symbol) or {}
            intent.details["reservation_price"] = limit_price or _price_unit(tick.get("ask", tick.get("price", 0)) or 0)
        result = self.execution.submit(intent, phase=phase, process_immediately=False)
        if symbol not in self.settings.watchlist:
            self.settings.watchlist.append(symbol)
            save_settings(self.settings, self.account_id)
            with self.queue.store.database:
                current = self.bridge.read_config()
                self.bridge.write_config(replace(current, watchlist=self.settings.watchlist))
        DashboardActionsMixin._log_order_progress(self, result)
        if result.status == "WAITING_TOKEN":
            DashboardActionsMixin._show_order_notice(
                self, "Trading token", "CHỜ OTP · Lệnh chưa gửi DNSE; chỉ xử lý trong phiên đủ điều kiện.", warning=True,
            )
        elif result.status in {"REJECTED", "FAILED"}:
            DashboardActionsMixin._show_order_notice(self, "Order", result.result or result.status)
        self._refresh_local()
        _render_order_notice(self)

    def _cancel_selected(self, actions: list[dict[str, Any]] | None = None) -> None:
        if actions is None:
            mode = "REAL" if self.tabs.get() == "CKCS REAL" else "PAPER"
            tree = self.trees[mode]
            actions = [self._running_row_actions.get(mode, {}).get(row_id, {}) for row_id in tree.selection()]
        actions = [dict(action) for action in actions]
        books = {mode: dict(rows) for mode, rows in self._running_row_actions.items()}
        read = lambda: DashboardActionsMixin._prepare_running_cancellation(self, actions, books)
        if getattr(self, "_position_read_executor", None) is not None:
            from .window_tasks import read_window

            def ready(top, context):
                top.destroy()
                DashboardActionsMixin._confirm_running_cancellation(self, *context)

            read_window(self, "Hủy lệnh đã chọn", "560x160", read, ready)
        else:
            DashboardActionsMixin._confirm_running_cancellation(self, *read())

    def _prepare_running_cancellation(self, actions, books):
        expanded = {}
        for action in actions:
            book_actions = books.get(action.get("mode"), {})
            if action.get("kind") == "position" and action.get("pending_local_ids"):
                targets = [row for row in book_actions.values() if row.get("kind") == "local"
                           and row.get("local_id") in action["pending_local_ids"]]
            else:
                targets = [action]
            for target in targets:
                if target.get("cancellable"):
                    expanded[(target.get("mode"), target.get("local_id") or target.get("broker_order_id"))] = target
        actions = list(expanded.values())
        # A partially filled SELL can retain the old broker ID while only
        # its local T+ remainder is waiting. Cancel that remainder locally.
        from ..trading.orders import LOCALLY_CONTROLLABLE_STATUSES, FINAL_STATUSES
        normalized = []
        from ..trading.buy_watch import dismissible_buy_result
        for action in actions:
            item = self.queue.get(str(action.get("local_id", ""))) if action.get("local_id") else None
            if item and dismissible_buy_result(item):
                normalized.append({**action, "broker_order_id": "", "dismiss_buy_watch": True})
                continue
            if item and item.status in FINAL_STATUSES | {"UNKNOWN", "CANCEL_PENDING", "REPLACE_PENDING"}:
                continue
            if item:
                action = {**action, "broker_order_id": item.broker_order_id}
                if item.status in LOCALLY_CONTROLLABLE_STATUSES and item.working_quantity == 0:
                    action["broker_order_id"] = ""
            normalized.append(action)
        actions = normalized
        auto_exits = {}
        trades = getattr(self, "trade_state", None)
        for action in actions:
            item = self.queue.get(str(action.get("local_id", "")))
            cycle = trades.get(item.trade_id) if item and item.trade_id and callable(getattr(trades, "get", None)) else None
            if (item and item.side == "SELL" and item.source == "EM" and cycle and cycle.status == "OPEN"
                    and cycle.symbol == item.symbol and cycle.execution_mode == item.execution_mode):
                auto_exits[cycle.id] = cycle
        return actions, auto_exits

    def _confirm_running_cancellation(self, actions, auto_exits):
        if not actions:
            return
        pause_text = ("\nTạm dừng TỰ BÁN của " + ", ".join(sorted({cycle.symbol for cycle in auto_exits.values()}))
                      + " để không tạo lại SELL ngay. Bật lại trong bảng vị thế." if auto_exits else "")
        if not messagebox.askyesno(
            "Hủy lệnh đã chọn",
            f"Hủy {len(actions)} lệnh đang chọn?" + pause_text,
            parent=self,
        ):
            return
        broker_actions = [item for item in actions if item.get("broker_order_id") and item.get("mode") == "REAL"]
        if broker_actions and not self.real.has_trading_token():
            messagebox.showwarning("Trading token", "Cần OTP hợp lệ để hủy các lệnh DNSE đã chọn.", parent=self)
            return

        def cancel_batch() -> None:
            messages: list[str] = []
            from ..trading.position_repair import pause_position_auto_sell
            for trade_id, cycle in auto_exits.items():
                pause_position_auto_sell(self.trade_state, self.queue, trade_id, enabled=False)
                messages.append(f"{cycle.execution_mode} {cycle.symbol} · TỰ BÁN TẠM DỪNG theo yêu cầu hủy SELL")
            for action in actions:
                local_id = str(action.get("local_id", "") or "")
                broker_order_id = str(action.get("broker_order_id", "") or "")
                if action.get("dismiss_buy_watch"):
                    dismissed = self.queue.dismiss_buy_watch(local_id)
                    messages.append(f"CACHE #{local_id[:8]} · "
                                    f"{'ĐÃ BỎ KHỎI BẢNG' if dismissed else 'BẢN GHI ĐÃ THAY ĐỔI'}")
                    continue
                if broker_order_id and action.get("mode") == "REAL":
                    current_item = self.queue.get(local_id) if local_id else None
                    if current_item and current_item.status in {"CANCEL_PENDING", "REPLACE_PENDING", "UNKNOWN"}:
                        continue
                    if local_id:
                        self.queue.mark_broker_cancelled(local_id, "Yêu cầu hủy đang gửi DNSE")
                    try:
                        result = self.real.cancel_order(broker_order_id)
                    except Exception:
                        messages.append(f"DNSE #{broker_order_id}: Chưa rõ kết quả hủy; chờ đối soát")
                        continue
                    uncertain = result.status == "UNKNOWN" or result.error == "ORDER_STATUS_UNKNOWN"
                    if (result.ok or uncertain) and local_id:
                        self.queue.mark_broker_cancelled(local_id, result.message or "USER_CANCELLED_DNSE")
                    messages.append(
                        f"DNSE #{broker_order_id}: {result.status} {result.message or result.error}".strip()
                    )
                    continue
                current_item = self.queue.get(local_id) if local_id else None
                cancelled = (current_item if current_item and current_item.status == "CANCELLED"
                             else self.queue.cancel_local(local_id) if local_id else None)
                messages.append(
                    f"CACHE #{local_id[:8]} · "
                    f"{'ĐÃ HỦY' if cancelled else 'KHÔNG THỂ HỦY'}"
                )

            def finish() -> None:
                for message in messages:
                    self._log(message)
                self._refresh_local()

            self._post_ui(finish)

        self._io_executor.submit(cancel_batch)

    def _prepare_running_menu(self) -> None:
        tree = next(iter(self.trees.values()), None)
        if tree is not None:
            self._running_menu(tree)

    def _running_menu(self, tree: ttk.Treeview):
        scale = ctk.ScalingTracker.get_widget_scaling(tree)
        icon_size = max(20, round(20 * scale))
        cached = getattr(self, "_running_context_menu", None)
        if cached is not None and cached._viking_icon_size == icon_size:
            return cached
        if cached is not None:
            cached.destroy()
        from PIL import Image, ImageDraw, ImageTk
        from .running_menu import RunningContextMenu
        menu = RunningContextMenu(self, scale=scale)
        icons = []
        for kind, color in (("open", "#1D4ED8"), ("close", "#DC2626"), ("buy", "#15803D"), ("copy", "#475569")):
            artwork = Image.new("RGBA", (20, 20))
            draw = ImageDraw.Draw(artwork)
            if kind == "open":
                draw.rounded_rectangle((2, 3, 17, 17), radius=2, outline=color, width=2)
                draw.line((2, 7, 17, 7), fill=color, width=2)
                draw.line((7, 8, 7, 17), fill=color, width=2)
            elif kind == "close":
                draw.rounded_rectangle((2, 2, 17, 17), radius=3, outline=color, width=2)
                draw.line((6, 6, 13, 13), fill=color, width=2)
                draw.line((13, 6, 6, 13), fill=color, width=2)
            elif kind == "buy":
                draw.ellipse((1, 1, 18, 18), outline=color, width=2)
                draw.polygon(((8, 5), (8, 14), (15, 10)), fill=color)
            else:
                draw.rounded_rectangle((3, 2, 13, 14), radius=2, outline=color, width=2)
                draw.rounded_rectangle((7, 6, 17, 18), radius=2, fill="#F1F5F9", outline=color, width=2)
                draw.line((10, 10, 14, 10), fill=color, width=1)
                draw.line((10, 13, 14, 13), fill=color, width=1)
            icons.append(ImageTk.PhotoImage(artwork.resize((icon_size, icon_size), Image.Resampling.LANCZOS), master=tree))
        menu._viking_icons = icons
        menu._viking_icon_size = icon_size
        self._running_context_menu = menu
        return menu

    def _running_right_click(self, event: Any) -> str:
        tree: ttk.Treeview = event.widget
        row_id = tree.identify_row(event.y)
        if not row_id:
            menu = getattr(self, "_running_context_menu", None)
            if menu is not None:
                menu.unpost()
            return "break"
        mode = "REAL" if tree is self.trees.get("REAL") else "PAPER"
        selected = tuple(tree.selection())
        if row_id not in selected:
            tree.selection_set(row_id)
            selected = (row_id,)
        action = self._running_row_actions.get(mode, {}).get(row_id, {})
        actions = [self._running_row_actions.get(mode, {}).get(iid, {}) for iid in selected]
        menu = DashboardActionsMixin._running_menu(self, tree)
        # Keep the menu/images, but bind actions to the current selection.
        menu.delete(0, "end")
        icons = menu._viking_icons
        manageable = any(item.get("kind") == "position" for item in actions) or (len(actions) == 1 and action.get("editable"))
        closable = any(item.get("kind") == "position" or item.get("cancellable") for item in actions)
        menu.add_command(label="Mở bảng", state="normal" if manageable else "disabled",
                         image=icons[0], compound="left",
                         command=lambda: self._open_running_selection(actions))
        hint = getattr(tree, "_viking_column_hint", None)
        if hint:
            hint.hide()
        has_position = any(item.get("kind") == "position" for item in actions)
        menu.add_command(label="Đóng" if has_position else "Hủy lệnh chờ", state="normal" if closable else "disabled",
                         image=icons[1], compound="left",
                         command=(lambda: self._close_running_selection(actions)) if has_position else
                         lambda: DashboardActionsMixin._cancel_selected(self, actions=actions))
        if any(item.get("kind") == "position" and item.get("cancellable") for item in actions):
            menu.add_command(label="Hủy lệnh chờ", image=icons[1], compound="left",
                             command=lambda: DashboardActionsMixin._cancel_selected(self, actions=actions))
        if len(actions) == 1 and action.get("buy_watch"):
            menu.add_command(label="Giá LO giả định…", image=icons[0], compound="left",
                             command=lambda: self._edit_reference_buy(action))
            menu.add_command(label="Bật mua…", state="normal" if action.get("armable") else "disabled",
                             image=icons[2], compound="left",
                             command=lambda: self._arm_running_buy(action))
        from .running_hints import copy_running_status
        menu.add_command(label="Sao chép trạng thái", image=icons[3], compound="left",
                         command=lambda: copy_running_status(tree, selected))
        menu.post(event.x_root, event.y_root)
        return "break"

    def _arm_running_buy(self, action: dict[str, Any]) -> None:
        from .buy_watch import show_arm_buy
        show_arm_buy(self, action)

    def _edit_reference_buy(self, action: dict[str, Any]) -> None:
        from .buy_watch import show_reference_price
        show_reference_price(self, action)

    def _selected_running_actions(self) -> list[dict]:
        mode = "REAL" if self.tabs.get() == "CKCS REAL" else "PAPER"
        return [self._running_row_actions.get(mode, {}).get(iid, {}) for iid in self.trees[mode].selection()]

    def _open_running_selection(self, actions: list[dict]) -> None:
        if len(actions) == 1:
            if actions[0].get("kind") == "position":
                self._show_position_management(actions[0])
            elif actions[0].get("editable"):
                self._edit_running_order(actions[0])
        else:
            self._close_running_selection(actions)

    def _close_running_selection(self, actions: list[dict] | None = None) -> None:
        from .position_close import show_close_positions
        actions = self._selected_running_actions() if actions is None else actions
        if any(item.get("kind") == "position" for item in actions):
            show_close_positions(self, actions)
        else:
            DashboardActionsMixin._cancel_selected(self, actions=actions)

    def _set_position_auto_sell(self, action: dict[str, Any], *, enabled: bool) -> None:
        from ..trading.position_repair import pause_position_auto_sell
        try:
            cycle, cancelled, broker_pending = pause_position_auto_sell(
                self.trade_state, self.queue, str(action.get("trade_id", "")), enabled=enabled)
        except ValueError as exc:
            messagebox.showwarning("Vị thế", str(exc), parent=self)
            return
        self._log(f"{cycle.symbol} · TỰ BÁN {'ON' if enabled else 'TẠM DỪNG'} · Hủy {len(cancelled)} SELL chưa gửi")
        if broker_pending:
            messagebox.showwarning("SELL tại DNSE",
                "Đã khóa tạo/gửi SELL tự động mới. Còn lệnh broker đã nhận; kiểm tra và hủy riêng trên DNSE.", parent=self)
        self._refresh_local()

    def _restart_position_metrics(self, action: dict[str, Any], *, sessions: int = 3, _retry: bool = False,
                                  on_progress: Callable[[str, str], None] | None = None, parent: Any = None) -> None:
        """Load session history off Tk, then review before local repair."""
        from ..trading.market import MarketDataService
        from ..trading.position_history import load_position_history, session_count, position_basis
        from ..trading.position_repair import restart_price_observations
        from ..trading.validation import quote_is_fresh
        symbol, trade_id = str(action.get("symbol", "")), str(action.get("trade_id", ""))
        try:
            sessions = session_count(sessions)
        except ValueError as exc:
            messagebox.showwarning("MAE/MFE", str(exc), parent=self)
            return
        requests = getattr(self, "_position_history_requests", None)
        if requests is None:
            self._position_history_requests = requests = {}
        if not _retry:
            requests[trade_id] = {"accepted": False, "on_progress": on_progress, "parent": parent}
        request = requests.get(trade_id)
        if request is None or not getattr(self, "running", True):
            return
        def progress(text, state):
            request.update(message=text, state=state)
            callback = request.get("on_progress")
            if callback is not None:
                callback(text, state)
        def dialog_parent():
            window = request.get("parent")
            return window if window is not None and window.winfo_exists() else self
        def retry_later():
            schedule = getattr(self, "after", None)
            if callable(schedule):
                def retry():
                    if requests.get(trade_id) is request and getattr(self, "running", False):
                        self._restart_position_metrics(action, sessions=sessions, _retry=True)
                schedule(60_000, retry)
        self._log(f"{symbol} · Đang tải lịch sử MAE/MFE {sessions} phiên...")
        progress(f"Đang tải lịch sử MAE/MFE {sessions} phiên…", "loading")
        def read():
            cycle = self.trade_state.get(trade_id)
            if not cycle:
                raise ValueError("Vị thế đã thay đổi hoặc đã đóng.")
            if request["accepted"] and (cycle.auto_sell_enabled or request.get("basis") != position_basis(cycle)):
                raise ValueError("Dừng tải tiếp: vị thế hoặc quyền tự bán đã thay đổi.")
            history = load_position_history(self.real, cycle, sessions,
                holidays=getattr(self.settings, "trading_holidays", ()), exchange=self._symbol_exchange(symbol))
            quote = MarketDataService._normalize(symbol, self.real.get_latest_trade(symbol),
                                                self.real.get_latest_quote(symbol))
            quote["price"] = _price_unit(quote["price"])
            return quote, history
        future = getattr(self, "_position_read_executor", self._io_executor).submit(read)
        def ready(result):
            try:
                quote, history = result.result()
            except Exception as exc:
                detail = str(exc) if isinstance(exc, ValueError) else "Không tải được lịch sử/giá G1; dữ liệu chưa đổi."
                def failed(detail=detail):
                    if requests.get(trade_id) is not request:
                        return
                    if "Dừng tải tiếp" in detail or "đã đóng" in detail:
                        requests.pop(trade_id, None)
                        self._log(f"{symbol} · {detail}")
                        progress(detail, "stopped")
                        return
                    self._log(f"{symbol} · {detail} · thử lại sau 60 giây")
                    progress(f"{detail} · Tự thử lại sau 60 giây; dữ liệu chưa đổi.", "waiting")
                    retry_later()
                self._post_ui(failed)
                return
            def review():
                if requests.get(trade_id) is not request:
                    return
                if not quote.get("price") or not quote_is_fresh(quote, symbol):
                    self._log(f"{symbol} · Chờ giá khớp G1 để đo MAE/MFE; thử lại sau 60 giây")
                    progress("Chờ giá khớp G1 mới · Tự thử lại sau 60 giây; dữ liệu chưa đổi.", "waiting")
                    retry_later()
                    return
                progress(f"Đã tải {history['loaded_sessions']}/{sessions} phiên · Đang kiểm tra dữ liệu.", "loading")
                if not request["accepted"] and not messagebox.askyesno("Đo lại MAE/MFE",
                    f"{symbol} · {history['loaded_sessions']}/{sessions} phiên · "
                    f"{history['session_dates'][0]} → {history['session_dates'][-1]}\n"
                    f"Đỉnh {_display_price(history['high'])} · Đáy {_display_price(history['low'])}\n"
                    "Dựng lại từ nến phút sau lúc mua, rồi tiếp tục theo dõi; số cũ được lưu đối chiếu.\n"
                    + ("Bỏ nến phút chứa thời điểm mua để loại giá trước khi mua.\n" if history['entry_minute_omitted'] else "") +
                    ("Phiên hiện tại chưa có nến; tự tải bổ sung sau 60 giây.\n" if history.get("pending_sessions") else "") +
                    "Giữ nguyên số cổ và mọi lệnh đã khớp. Tự bán sẽ TẠM DỪNG.\nĐo lại?", parent=dialog_parent()):
                    requests.pop(trade_id, None)
                    progress("Đã hủy đo lại MAE/MFE; dữ liệu chưa đổi.", "cancelled")
                    return
                try:
                    repaired = restart_price_observations(self.trade_state, self.rule_state, self.queue, trade_id, quote, history=history)
                except (ValueError, TypeError) as exc:
                    requests.pop(trade_id, None)
                    progress(str(exc), "error")
                    messagebox.showwarning("MAE/MFE", str(exc), parent=dialog_parent())
                    return
                if repaired.get("blocked_by_broker_orders"):
                    requests.pop(trade_id, None)
                    progress("Đã tạm dừng tự bán · Cần đối soát/hủy SELL broker trước khi đo lại MAE/MFE.", "blocked")
                    messagebox.showwarning("SELL tại DNSE", "Đã tạm dừng tự bán. Cần đối soát/hủy SELL broker trước khi đo lại.", parent=dialog_parent())
                else:
                    self._log(f"{symbol} · Đã tải lại MAE/MFE {history['loaded_sessions']} phiên · TỰ BÁN TẠM DỪNG")
                    request.update(accepted=True, basis=history["basis"])
                    if history.get("pending_sessions"):
                        self._log(f"{symbol} · Chờ nến phiên {', '.join(history['pending_sessions'])}; tự tải bổ sung")
                        progress(f"Đã đo {history['loaded_sessions']}/{sessions} phiên · Tự bán tạm dừng. "
                                 f"Chờ nến {', '.join(history['pending_sessions'])}; tự tải bổ sung sau 60 giây.", "partial")
                        retry_later()
                    else:
                        requests.pop(trade_id, None)
                        progress(f"Đã đo MAE/MFE {history['loaded_sessions']} phiên · "
                                 f"Đỉnh {_display_price(history['high'])} · Đáy {_display_price(history['low'])} · Tự bán tạm dừng.", "complete")
                self._refresh_local()
            self._post_ui(review)
        future.add_done_callback(ready)

    def _pause_running_order(self, action: dict[str, Any]) -> None:
        local_id = str(action.get("local_id", "") or "")
        updated = self.queue.pause_local(local_id) if local_id else None
        self._log(
            f"CACHE #{local_id[:8]} · "
            f"{'ĐÃ TẠM DỪNG' if updated else 'KHÔNG THỂ TẠM DỪNG'}"
        )
        self._refresh_local()

    def _resume_running_order(self, action: dict[str, Any]) -> None:
        local_id = str(action.get("local_id", "") or "")
        updated = self.queue.resume_local(local_id) if local_id else None
        self._log(
            f"CACHE #{local_id[:8]} · "
            f"{'ĐÃ TIẾP TỤC' if updated else 'KHÔNG THỂ TIẾP TỤC'}"
        )
        self._refresh_local()

    def _set_position_modes(self, action: dict[str, Any], modes: list[str]) -> None:
        trade_id = str(action.get("trade_id", "") or "")
        cycle = self.trade_state.update_management(trade_id, em_modes=modes) if trade_id else None
        if not cycle:
            return
        self._log(f"[E/M] {cycle.execution_mode} {cycle.symbol} #{cycle.id[:8]}: {'+'.join(cycle.em_modes) or 'OFF'}")
        self._refresh_local()

    def _quick_toggle_position_mode(self, action: dict[str, Any], mode_name: str) -> None:
        trade_id = str(action.get("trade_id", "") or "")
        cycle = self.trade_state.get(trade_id) if trade_id else None
        if not cycle:
            return
        selected = set(cycle.em_modes)
        selected.remove(mode_name) if mode_name in selected else selected.add(mode_name)
        self._set_position_modes(action, sorted(selected))

    def _reserve_running_order_replace(self, action: dict[str, Any], quantity: int, price: float) -> None:
        """Validate fresh broker data, then reserve the edit before its PUT."""
        local_id = str(action.get("local_id", "") or "")
        current = self.queue.get(local_id) if local_id else None
        if current and current.status not in {"WORKING", "PARTIAL"}:
            raise ValueError("Lệnh đang đối soát hoặc đã kết thúc; chưa gửi sửa.")
        broker_id = str(action.get("broker_order_id", "") or "")
        row = self.real.get_order_detail(broker_id, force=True) or {}
        symbol = str(action.get("symbol", "") or "").upper()
        side = str(action.get("side", "") or "").upper()
        broker_filled = int(row.get("fillQuantity", row.get("filledQuantity", 0)) or 0)
        if (str(row.get("symbol", "")).upper() != symbol
                or str(row.get("side", "")).upper() not in ({"NB", "BUY"} if side == "BUY" else {"NS", "SELL"})
                or self.queue._normalized_broker_status(row.get("orderStatus", row.get("status", ""))) not in {"WORKING", "PARTIAL"}):
            raise ValueError("Chưa xác minh được lệnh DNSE đang chạy; chưa gửi sửa.")
        if current and (current.broker_order_id != broker_id
                        or broker_filled != current.broker_filled_quantity):
            raise ValueError("Lệnh vừa thay đổi/khớp thêm; chờ đối soát rồi sửa lại.")
        if not math.isfinite(price) or price <= 0:
            raise ValueError("Cần giá LO hợp lệ để sửa lệnh DNSE.")
        positions = self.real.get_positions(force=True)
        candidate = (replace(current, quantity=current.filled_quantity + quantity, limit_price=price, order_type="LO")
                     if current else OrderIntent.create(symbol, side, quantity, "LO", limit_price=price,
                                                       execution_mode="REAL"))
        package_id = str(row.get("loanPackageId", "") or "")
        if not package_id or (current and current.loan_package_id and package_id != current.loan_package_id):
            raise ValueError("Gói giao dịch không khớp; chưa gửi sửa.")
        balance, quote = None, {}
        if side == "BUY":
            package = self.real.cash_package(symbol)
            if str(package["id"]) != package_id:
                raise ValueError("Lệnh không thuộc gói tiền mặt đã xác minh; chưa gửi sửa.")
            fee_rate = max(0.0, float(package.get("brokerFirmBuyingFeeRate", 0) or 0))
            old_price = account_price(row, row.get("price", 0))
            old_quantity = max(0, int(row.get("quantity", 0) or 0) - broker_filled)
            if old_price <= 0:
                raise ValueError("Chưa xác minh được tiền giữ chỗ của lệnh cũ; chưa gửi sửa.")
            old_cost = old_quantity * old_price * 1000 * (1 + fee_rate)
            original_balance = self.real.get_balance(force=True)
            if not original_balance:
                raise ValueError("Chưa có snapshot tiền khả dụng hợp lệ; chưa gửi sửa.")
            # availableCash already reserves the accepted order. Credit only
            # its verified outstanding amount when evaluating the replacement.
            balance = {**original_balance, "stock": {**(original_balance.get("stock") or {}),
                "availableCash": cash_from_balance(original_balance) + old_cost}}
            quote = {"buy_fee_rate": fee_rate}
            power = self.real.get_buying_power(symbol, str(package["id"]), price)
            additional = max(0.0, quantity * price * 1000 * (1 + fee_rate) - old_cost)
            if additional > int(power["qmaxBuy"]) * price * 1000 * (1 + fee_rate) + .01:
                raise ValueError("Không đủ sức mua tiền mặt cho phần tăng thêm; chưa gửi sửa.")
        with self.queue.store.database:
            latest = self.queue.get(local_id) if local_id else None
            if current and (not latest or latest.to_dict() != current.to_dict()):
                raise ValueError("Lệnh vừa thay đổi; chờ đối soát rồi sửa lại.")
            if side == "BUY":
                if any(item.id != local_id and item.execution_mode == "REAL" and item.side == "BUY"
                       and item.status in {"UNKNOWN", "REPLACE_PENDING", "SENDING"}
                       for item in self.queue.list_all()):
                    raise ValueError("Chờ đối soát BUY chưa rõ kết quả; chưa gửi sửa.")
                if candidate.source == "BOT":
                    blocked = self._check_bot_entry_limits(candidate, quote, balance=balance,
                                                          positions=positions, replacement=True)
                    blocked = {
                        "PRIORITY_CAPITAL_LIMIT": "Khối lượng/giá sửa vượt vốn Priority.",
                        "PORTFOLIO_EXPOSURE_LIMIT": "Khối lượng/giá sửa vượt vốn phân bổ.",
                        "LOCKED_AFTER_LOSSES": "Đang khóa mua sau thua lỗ; chưa gửi sửa.",
                        "DECISION_POLL_UNAVAILABLE": "Chờ dữ liệu quyết định mới; chưa gửi sửa.",
                        "FILL_ACCOUNTING_RECONCILE_REQUIRED": "Chờ đối soát số cổ đã khớp; chưa gửi sửa.",
                    }.get(blocked, blocked)
                else:
                    feedback = self._manual_buy_capital_feedback(symbol, "REAL", quantity, "LO", price,
                        tick=quote, balance=balance, positions=positions, exclude_intent_id=local_id,
                        fee_rate=quote["buy_fee_rate"])
                    blocked = str(feedback.get("reason", ""))
                pending_cash = 0.0
                for item in self.queue.list_all():
                    if (item.id == local_id or item.execution_mode != "REAL" or item.side != "BUY"
                            or item.status in {"FILLED", "CANCELLED", "EXPIRED", "FAILED", "REJECTED"}
                            or item.broker_order_id or item.handed_off_at):
                        continue
                    reserve_price = item.limit_price or float(item.details.get("reservation_price", 0))
                    if reserve_price <= 0:
                        raise ValueError(f"Chưa có giá giữ vốn của {item.symbol}; chưa gửi sửa.")
                    pending_cash += item.remaining_quantity * reserve_price * 1000 * (1 + quote["buy_fee_rate"])
                needed = quantity * price * 1000 * (1 + quote["buy_fee_rate"])
                if blocked:
                    raise ValueError(str(blocked))
                if needed > cash_from_balance(balance) - pending_cash + .01:
                    raise ValueError("Không đủ tiền khả dụng gồm phí và lệnh chờ; chưa gửi sửa.")
                allocation = self.settings.priority_allocations.get(symbol, {})
                if self.settings.priority_capital_enabled and symbol in self.settings.priority_symbols:
                    progress = (current.details.get("broker_progress") or {}) if current else {}
                    filled_cost = sum(float(part.get("notional", 0)) + float(part.get("fee", 0))
                                      + float(part.get("tax", 0)) for part in progress.values())
                    if current and current.broker_order_id not in progress:
                        filled_cost += current.broker_notional_logged + current.broker_fee_logged + current.broker_tax_logged
                    per_order_limit = float(allocation.get("limit_vnd", 0)) * float(allocation.get("use_pct", 100)) / 100
                    if filled_cost + needed > per_order_limit + .01:
                        raise ValueError("Phần đã khớp và phần sửa vượt hạn mức mỗi lệnh Priority.")
            else:
                rows = [pos for pos in positions if not package_id or str(pos.get("loanPackageId", "")) == package_id]
                cycle = self.trade_state.get(current.trade_id) if current and current.trade_id else None
                owned = cycle.open_quantity if cycle else sum(position_quantity(pos) for pos in rows
                    if str(pos.get("symbol", "")).upper() == symbol)
                reserved = sum(max(item.remaining_quantity, int((item.details.get("requested_replace") or {}).get("quantity", 0)) - item.filled_quantity)
                    for item in self.queue.list_all() if item.id != local_id and item.symbol == symbol
                    and item.execution_mode == "REAL" and item.side == "SELL"
                    and item.status not in {"FILLED", "CANCELLED", "EXPIRED", "FAILED", "REJECTED"}
                    and (not package_id or not item.loan_package_id or item.loan_package_id == package_id))
                if quantity > min(available_to_sell(rows, symbol), max(0, owned - reserved)):
                    raise ValueError("Khối lượng sửa vượt số cổ bán được sau khi giữ lệnh SELL khác.")
            if local_id:
                self.queue.mark_broker_replaced(local_id, quantity=candidate.quantity, broker_quantity=quantity,
                    limit_price=price, result="Yêu cầu sửa đang gửi DNSE")

    def _edit_running_order(self, action: dict[str, Any]) -> None:
        def read():
            item = self.queue.get(str(action.get("local_id", ""))) if action.get("local_id") else None
            try:
                streak = self.trade_state.loss_streak(
                    str(action.get("symbol", "")), str(action.get("mode", "PAPER")),
                )
            except (AttributeError, TypeError, ValueError):
                streak = 0
            return item, streak

        if getattr(self, "_position_read_executor", None) is not None:
            from .window_tasks import read_window
            read_window(self, "Sửa lệnh & quản lý", "560x275", read,
                        lambda top, context: DashboardActionsMixin._populate_running_order_editor(self, action, *context, top=top))
        else:
            DashboardActionsMixin._populate_running_order_editor(self, action, *read())

    def _populate_running_order_editor(self, action, item, current_streak, *, top=None):
        local_id = str(action.get("local_id", "") or "")
        if not item and not action.get("broker_order_id"):
            if top is not None:
                top.destroy()
            return
        order_type = item.order_type if item else str(action.get("order_type", "LO") or "LO")
        quantity_value = (item.remaining_quantity if item.broker_order_id else item.quantity) if item else max(0, int(action.get("quantity", 0) or 0) - int(action.get("filled_quantity", 0) or 0))
        price_value = item.limit_price if item else float(action.get("price", 0.0) or 0.0)
        local_editable = bool(item and item.status.upper() in {"PENDING", "WAITING_TOKEN", "WAITING_SETTLEMENT", "PAUSED"})
        selected = set(item.em_modes if item else [])
        sl_enabled = tk.BooleanVar(master=self, value=bool(item.sl_enabled) if item else True)
        params = self.settings.rule_parameters if isinstance(self.settings.rule_parameters, dict) else {}
        initial_sl = float(params.get("initial_sl_pct", -3.5) or -3.5)
        reentry_sl = float(params.get("reentry_sl_pct", -2.5) or -2.5)
        default_tp = float(params.get("take_profit_pct", 7.0) or 7.0)
        effective_default_sl = reentry_sl if current_streak > 0 else initial_sl

        if top is None:
            top = _window(self, "Sửa lệnh & quản lý", "560x275")
        top.geometry("560x275")
        from .display import fit_work_area
        fit_work_area(top, showing=True)
        top.resizable(False, False)
        top.transient(self)
        top.grab_set()
        top.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            top,
            text=f"{action.get('symbol', '')} · {action.get('side', '')} · {order_type} · {action.get('mode', '')}",
            font=("Segoe UI", 16, "bold"), text_color=COL_TITLE,
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(11, 2))
        ctk.CTkLabel(
            top,
            text=(
                f"{str(action.get('status', '') or 'DNSE')} · "
                f"{str(action.get('result', '') or action.get('reason', '') or 'Đang chờ')}"
            ),
            font=("Segoe UI", 11), text_color=COL_WARN,
            anchor="w", wraplength=610, justify="left",
        ).grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 5))

        order_frame = ctk.CTkFrame(top, fg_color=COL_SURFACE_2, corner_radius=9)
        order_frame.grid(row=2, column=0, sticky="ew", padx=14, pady=3)
        ctk.CTkLabel(
            order_frame, text="KL", font=("Segoe UI", 11, "bold", "italic"),
            text_color=COL_TITLE,
        ).grid(row=0, column=0, sticky="w", padx=(12, 5), pady=7)
        quantity_entry = ctk.CTkEntry(
            order_frame, width=130, font=("Cascadia Mono", 13), height=32,
        )
        quantity_entry.insert(0, str(quantity_value))
        quantity_entry.grid(row=0, column=1, padx=(0, 14), pady=6)
        ctk.CTkLabel(
            order_frame, text="GIÁ", font=("Segoe UI", 11, "bold", "italic"),
            text_color=COL_TITLE,
        ).grid(row=0, column=2, sticky="w", padx=(2, 5), pady=7)
        price_entry = ctk.CTkEntry(
            order_frame, width=180, font=("Cascadia Mono", 13), height=32,
        )
        price_entry.insert(0, _display_price(price_value) if price_value > 0 else "")
        price_entry.grid(row=0, column=3, padx=(0, 12), pady=6)
        if order_type != "LO":
            price_entry.configure(state="disabled")

        mode_frame = ctk.CTkFrame(order_frame, fg_color="transparent")
        mode_frame.grid(row=1, column=0, columnspan=4, pady=(0, 4))
        mode_buttons: dict[str, ctk.CTkButton] = {}

        def paint_mode(name: str) -> None:
            active = name in selected
            mode_buttons[name].configure(
                text=f"{EM_LABELS[name]} · {'ON' if active else 'OFF'}",
                fg_color="#168A47" if active else "#E2E8F0",
                hover_color="#1EA45A" if active else "#CBD5E1",
                text_color=COL_TEXT if active else COL_MUTED,
            )

        def toggle_mode(name: str) -> None:
            selected.remove(name) if name in selected else selected.add(name)
            paint_mode(name)

        for column, (key, label) in enumerate(EM_TACTICS):
            button = ctk.CTkButton(
                mode_frame, text="", width=132, height=32,
                font=("Segoe UI", 11, "bold"),
                corner_radius=7, command=lambda name=key: toggle_mode(name),
                text_color="#FFFFFF",
            )
            button.grid(row=0, column=column, padx=4, pady=2)
            mode_buttons[key] = button
            paint_mode(key)
            mode_hint = {
                "TP": f"TP ON: chốt tại mức riêng đã nhập; nếu để AUTO dùng mặc định +{default_tp:g}%.",
                "NORMAL": "PROTECT ON: bảo vệ lợi nhuận theo cấu hình Dynamic hiện tại trong RULE → E/M.",
                "IND_EXIT": "E ON: theo dõi tín hiệu EMA/RSI; hành động AUTO hay ALERT lấy từ RULE → E/M.",
            }[key]
            _HoverHint(button, mode_hint, placement="inside")

        target_frame = ctk.CTkFrame(order_frame, fg_color="transparent")
        target_frame.grid(row=2, column=0, columnspan=4, pady=(0, 7))
        sl_button = ctk.CTkButton(
            target_frame, text="", width=78, height=32,
            font=("Segoe UI", 11, "bold"), corner_radius=7,
            text_color="#FFFFFF",
        )

        def paint_sl() -> None:
            active = bool(sl_enabled.get())
            sl_button.configure(
                text=f"SL · {'ON' if active else 'OFF'}",
                fg_color=COL_RED if active else "#E2E8F0",
                hover_color="#DC2626" if active else "#CBD5E1",
                text_color=COL_TEXT if active else COL_MUTED,
            )

        def toggle_sl() -> None:
            sl_enabled.set(not bool(sl_enabled.get()))
            paint_sl()

        sl_button.configure(command=toggle_sl)
        sl_button.grid(row=0, column=0, padx=(4, 5), pady=2)
        paint_sl()
        sl_entry = ctk.CTkEntry(
            target_frame, width=132, font=("Cascadia Mono", 12), height=32,
        )
        if item and item.sl_mode == "PRICE":
            sl_entry.insert(0, _display_price(item.sl_value))
        elif item and item.sl_mode == "PERCENT":
            sl_entry.insert(0, f"{-abs(item.sl_value):g}%")
        else:
            sl_entry.insert(0, f"AUTO · {effective_default_sl:g}%")
        sl_entry.grid(row=0, column=1, padx=(0, 3), pady=2)
        sl_hint = ctk.CTkButton(
            target_frame, text="ⓘ", width=26, height=26, corner_radius=6,
            font=("Segoe UI Symbol", 11, "bold"),
            fg_color="#CBD5E1", hover_color="#BFDBFE", text_color=COL_TEXT,
        )
        sl_hint.grid(row=0, column=2, padx=(0, 8), pady=2)
        _HoverHint(
            sl_hint,
            f"SL AUTO không phải tắt SL. Sau khi BUY khớp, bot dùng cấu hình mặc định: "
            f"lệnh mua đầu {initial_sl:g}%, lệnh vào lại {reentry_sl:g}%. "
            "Muốn khóa riêng cho lệnh này thì nhập -3.5% hoặc một mức giá. SL OFF mới là không cắt lỗ.",
            placement="inside",
        )
        ctk.CTkLabel(
            target_frame, text="TP", font=("Segoe UI", 11, "bold", "italic"),
            text_color=COL_GREEN,
        ).grid(row=0, column=3, padx=(0, 5), pady=2)
        tp_entry = ctk.CTkEntry(
            target_frame, width=105, font=("Cascadia Mono", 12), height=32,
        )
        if item and item.tp_mode == "PRICE":
            tp_entry.insert(0, _display_price(item.tp_value))
        elif item and item.tp_mode == "PERCENT":
            tp_entry.insert(0, f"{abs(item.tp_value):g}%")
        else:
            tp_entry.insert(0, f"AUTO · +{default_tp:g}%")
        tp_entry.grid(row=0, column=4, padx=(0, 3), pady=2)
        tp_hint = ctk.CTkButton(
            target_frame, text="ⓘ", width=26, height=26, corner_radius=6,
            font=("Segoe UI Symbol", 11, "bold"),
            fg_color="#CBD5E1", hover_color="#BFDBFE", text_color=COL_TEXT,
        )
        tp_hint.grid(row=0, column=5, padx=(0, 4), pady=2)
        _HoverHint(
            tp_hint,
            f"TP AUTO không tạo mức TP riêng. Nếu nút TP đang ON, bot dùng mức mặc định +{default_tp:g}%; "
            "nếu TP OFF thì ô này không phát lệnh. Có thể nhập 7% hoặc một mức giá để ghi đè riêng.",
            placement="inside",
        )

        status = ctk.CTkLabel(top, text="", height=18, font=("Segoe UI", 11, "bold"), text_color=COL_WARN)
        status.grid(row=3, column=0, sticky="w", padx=16, pady=(1, 0))

        if not local_editable:
            sl_button.configure(state="disabled")
            sl_entry.configure(state="disabled")
            tp_entry.configure(state="disabled")
            for button in mode_buttons.values():
                button.configure(state="disabled")
            status.configure(
                text="Lệnh đã gửi DNSE: TP/SL/mode sửa tại dòng vị thế sau khi khớp.",
                text_color=COL_WARN,
            )

        def parse_target(raw: str, *, stop: bool) -> tuple[str, float]:
            value = str(raw or "").strip().replace(",", "")
            if not value or value.upper().startswith("AUTO"):
                return ("DEFAULT", 0.0) if stop else ("NONE", 0.0)
            if value.endswith("%"):
                number = float(value[:-1])
                if not math.isfinite(number) or number == 0:
                    raise ValueError
                return "PERCENT", abs(number)
            price = _price_unit(float(value))
            if price <= 0:
                raise ValueError
            return "PRICE", price

        saving = False
        def save() -> None:
            nonlocal saving
            if saving:
                return
            try:
                quantity = int(quantity_entry.get().replace(",", ""))
                valid, _reason, quantity = validate_quantity(quantity)
                if not valid:
                    raise ValueError
                raw_price = float(price_entry.get().replace(",", "")) if order_type == "LO" else 0.0
                price = _price_unit(raw_price)
                if quantity <= 0 or (order_type == "LO" and price <= 0):
                    raise ValueError
                sl_mode, sl_value = parse_target(sl_entry.get(), stop=True)
                tp_mode, tp_value = parse_target(tp_entry.get(), stop=False)
            except ValueError:
                status.configure(text="Khối lượng, giá, TP hoặc SL không hợp lệ.", text_color=COL_RED)
                return
            broker_order_id = str(action.get("broker_order_id", "") or "")
            if broker_order_id and action.get("mode") == "REAL":
                if not self.real.has_trading_token():
                    status.configure(text="Cần OTP hợp lệ để sửa lệnh DNSE.", text_color=COL_RED)
                    return
                status.configure(text="Đang gửi yêu cầu sửa DNSE…", text_color=COL_WARN)

                def replace_broker():
                    self._reserve_running_order_replace(action, quantity, price)
                    current_item = self.queue.get(local_id) if local_id else None
                    logical_quantity = (current_item.filled_quantity if current_item else 0) + quantity
                    try:
                        result = self.real.replace_order(broker_order_id, price=price, quantity=quantity)
                    except Exception:
                        result = BrokerOrderResult(False, "UNKNOWN", error="ORDER_STATUS_UNKNOWN",
                            message="Chưa rõ kết quả sửa DNSE; giữ lệnh để đối soát.")
                    uncertain = result.status == "UNKNOWN" or result.error == "ORDER_STATUS_UNKNOWN"
                    if (result.ok or uncertain) and local_id:
                        self.queue.mark_broker_replaced(
                            local_id, quantity=logical_quantity, broker_quantity=quantity, limit_price=price,
                            result=result.message or "USER_REPLACED_DNSE",
                            broker_order_id=result.order_id,
                        )
                    elif local_id:
                        self.queue.reject_broker_replace(local_id, result.message or result.error or result.status)

                    return result

                def finish(result):
                    nonlocal saving
                    saving = False
                    save_button.configure(state="normal")
                    status.configure(text=result.message or result.error or result.status,
                                     text_color=COL_GREEN if result.ok else COL_RED)
                    self._refresh_local()

                saving = True
                save_button.configure(state="disabled")
                from .window_tasks import window_task
                executor = self._io_executor if getattr(self, "_position_read_executor", None) is not None else None
                window_task(top, executor, replace_broker, finish, failed, cancel_on_close=False)
                return
            changes = dict(quantity=quantity, limit_price=price,
                em_modes=sorted(selected), sl_enabled=bool(sl_enabled.get()),
                sl_mode=sl_mode, sl_value=sl_value,
                tp_mode=tp_mode, tp_value=tp_value)

            def persist():
                updated = self.queue.replace_local(local_id, **changes)
                if not updated:
                    raise ValueError("Lệnh này không còn sửa được.")
                return updated

            def finished(updated):
                self._log(
                    f"Đã sửa cache #{local_id[:8]}: KL {quantity}"
                    + (f" · LO {_display_price(price)}" if price else "")
                    + f" · {'+'.join(updated.em_modes) or 'E/M OFF'}"
                    + f" · SL {'ON' if updated.sl_enabled else 'OFF'}")
                self._refresh_local()
                top.destroy()

            saving = True
            save_button.configure(state="disabled")
            status.configure(text="ĐANG LƯU…", text_color=COL_WARN)
            from .window_tasks import window_task
            executor = self._io_executor if getattr(self, "_position_read_executor", None) is not None else None
            window_task(top, executor, persist, finished, failed, cancel_on_close=False)

        def failed(exc):
            nonlocal saving
            saving = False
            save_button.configure(state="normal")
            status.configure(text=safe_detail(str(exc)) if isinstance(exc, ValueError) else "Không lưu được; kiểm tra trạng thái rồi thử lại.",
                             text_color=COL_RED)

        controls = ctk.CTkFrame(top, fg_color="transparent")
        controls.grid(row=4, column=0, sticky="e", padx=14, pady=(3, 9))
        action_column = 0
        if action.get("pausable"):
            ctk.CTkButton(
                controls, text="TẠM DỪNG", width=112, height=34,
                font=("Segoe UI", 11, "bold"),
                fg_color=COL_WARN, hover_color="#D97706",
                command=lambda: (self._pause_running_order(action), top.destroy()),
                text_color="#FFFFFF",
            ).grid(row=0, column=action_column, sticky="ew", padx=(0, 6))
            action_column += 1
        if action.get("resumable"):
            ctk.CTkButton(
                controls, text="TIẾP TỤC", width=112, height=34,
                font=("Segoe UI", 11, "bold"),
                fg_color=COL_GREEN, hover_color="#16A34A",
                command=lambda: (self._resume_running_order(action), top.destroy()),
                text_color="#FFFFFF",
            ).grid(row=0, column=action_column, sticky="ew", padx=(0, 6))
            action_column += 1
        if action.get("cancellable"):
            ctk.CTkButton(
                controls, text="HỦY LỆNH", width=112, height=34,
                font=("Segoe UI", 11, "bold"),
                fg_color=COL_RED, hover_color="#DC2626",
                command=lambda: (top.destroy(), self._cancel_selected()),
                text_color="#FFFFFF",
            ).grid(row=0, column=action_column, sticky="ew", padx=(0, 6))
            action_column += 1
        save_button = ctk.CTkButton(
            controls, text="LƯU", width=112, height=34,
            font=("Segoe UI", 11, "bold"),
            fg_color=COL_GREEN, hover_color="#16A34A", command=save,
            text_color="#FFFFFF",
        )
        save_button.grid(row=0, column=action_column, sticky="ew")

    def _show_position_management(self, action: dict[str, Any]) -> None:
        if config.VIKING_MODE:
            return
        from .position_management import show_position_management
        show_position_management(self, action)

    def _start_services(self) -> None:
        if not self.running:
            return
        try:
            self._start_daemon()
        except Exception as exc:
            self._log(f"Không khởi động được daemon: {exc}", "bot")
        self._reload_telegram(force=True)

    def _shared_tick(self, symbol: str) -> dict[str, Any] | None:
        ticks = self.bridge.read_status().get("ticks") or {}
        tick = ticks.get(str(symbol).upper())
        return tick if isinstance(tick, dict) else None

    def _whipsaw_reset_preview(self, symbol: str, mode: str) -> dict | None:
        """Read the book-local reset off Tk; never mutate trading state on a refresh."""
        key = (symbol.upper(), mode.upper())
        now = time.monotonic()
        cache = getattr(self, "_whipsaw_preview_cache", {})
        ready = cache.get("key") == key and now - cache.get("checked_at", 0.) < 6.
        if (not getattr(self, "_whipsaw_preview_busy", False)
                and not getattr(self, "_whipsaw_unlock_busy", False)
                and (getattr(self, "_whipsaw_preview_requested_key", None) != key
                     or now >= getattr(self, "_whipsaw_preview_retry_after", 0.))):
            self._whipsaw_preview_busy = True
            self._whipsaw_preview_requested_key = key
            self._whipsaw_preview_retry_after = now + 2.
            generation = getattr(self, "_whipsaw_preview_generation", 0)
            try:
                future = self._position_read_executor.submit(self.rule_state.whipsaw_reset, *key)
            except Exception:
                self._whipsaw_preview_busy = False
                self._whipsaw_preview_cache = {"key": key, "checked_at": now, "record": {"error": True}}
                return {"error": True}

            def completed(result):
                try:
                    record = result.result()
                except Exception:
                    record = {"error": True}

                def apply():
                    self._whipsaw_preview_busy = False
                    if not self.running:
                        return
                    if (generation == getattr(self, "_whipsaw_preview_generation", 0)
                            and (self.symbol.get().strip().upper(), self.mode.get().upper()) == key):
                        self._whipsaw_preview_cache = {"key": key, "checked_at": time.monotonic(), "record": record}
                        self._whipsaw_preview_retry_after = time.monotonic() + 2.
                    self._update_order_preview()
                self._post_ui(apply)

            future.add_done_callback(completed)
        return cache.get("record") if ready else None

    def _unlock_preview_whipsaw(self) -> None:
        if getattr(self, "_whipsaw_unlock_busy", False):
            return
        key = whipsaw_preview_key(self.symbol.get(), self.mode.get(), self.settings.rule_parameters)
        candidate = getattr(self, "_preview_whipsaw_candidate", {})
        if (key != candidate.get("key") or not all(key[6:])
                or not candidate.get("locked") or not candidate.get("reset_loaded")
                or not candidate.get("ready")
                or candidate.get("count", -1) < key[5]
                or time.monotonic() - candidate.get("checked_at", 0.) > 6.):
            self._update_order_preview()
            return
        rows = [dict(row) for row in candidate.get("rows", [])]
        expected = candidate.get("reset_id", "")
        if not rows or not messagebox.askyesno(
            "Mở WHIPSAW", f"Mở WHIPSAW {key[0]} · {key[1]}?\n"
            "Bỏ các lần cắt đến hết phiên hôm nay, đếm lại từ phiên sau.\n"
            "Giữ chuỗi lỗ và bộ nhớ EMA; BOT vẫn phải đủ điều kiện mua.", parent=self,
        ):
            return
        if key != whipsaw_preview_key(self.symbol.get(), self.mode.get(), self.settings.rule_parameters):
            self._update_order_preview()
            return
        self._whipsaw_unlock_busy = True
        self._whipsaw_preview_generation = getattr(self, "_whipsaw_preview_generation", 0) + 1
        self.preview_whipsaw_unlock.configure(state="disabled")
        checked_at = datetime.now(VN_TZ)

        def unlock():
            unlocked = self.rule_state.unlock_whipsaw(key[0], key[1], rows,
                fast=key[2], slow=key[3], window=key[4], limit=key[5],
                expected_reset_id=expected, now=checked_at)
            return unlocked, self.rule_state.whipsaw_reset(key[0], key[1])

        def completed(result):
            try:
                (unlocked, record), error = result.result(), False
            except Exception:
                unlocked, record, error = False, {}, True

            def apply():
                self._whipsaw_unlock_busy = False
                if not self.running:
                    return
                self._whipsaw_preview_cache = {}
                self._whipsaw_preview_requested_key = None
                if not error and (self.symbol.get().strip().upper(), self.mode.get().upper()) == key[:2]:
                    self._whipsaw_preview_cache = {"key": key[:2], "checked_at": time.monotonic(), "record": record}
                    self._whipsaw_preview_requested_key = key[:2]
                    self._whipsaw_preview_retry_after = time.monotonic() + 2.
                self._log(f"[{key[1]}] {key[0]} · " + (
                    "Không mở được WHIPSAW; trạng thái chưa xác nhận." if error else
                    "Đã mở WHIPSAW về 0; đếm giao cắt từ phiên sau, vẫn cần đủ điều kiện mua." if unlocked else
                    "WHIPSAW đã đổi/không còn khóa hoặc thiếu dữ liệu; không reset thêm."), "manual")
                self._update_order_preview()
            self._post_ui(apply)

        try:
            future = self._position_read_executor.submit(unlock)
        except Exception as exc:
            from concurrent.futures import Future
            future = Future()
            future.set_exception(exc)
        future.add_done_callback(completed)

    def _loss_lock_preview(self, symbol: str, mode: str) -> dict | None:
        """Read ledger on the position worker, never block Tk or mutate cooldowns."""
        key = loss_lock_key(symbol, mode, self.settings.rule_parameters)
        now = time.monotonic()
        cache = getattr(self, "_loss_preview_cache", {})
        ready = cache.get("key") == key and now - cache.get("checked_at", 0.0) < 6.0
        if (not getattr(self, "_loss_preview_busy", False)
                and not getattr(self, "_loss_unlock_busy", False)
                and (getattr(self, "_loss_preview_requested_key", None) != key
                     or now >= getattr(self, "_loss_preview_retry_after", 0.0))):
            self._loss_preview_busy = True
            self._loss_preview_requested_key = key
            self._loss_preview_retry_after = now + 2.0
            try:
                future = self._position_read_executor.submit(
                    self.trade_state.loss_lock_status, key[0], key[1], **loss_lock_kwargs(key))
            except Exception:
                self._loss_preview_busy = False
                self._loss_preview_cache = {"key": key, "checked_at": now, "status": {"error": True}}
                return {"error": True}

            def completed(result):
                try:
                    snapshot = result.result()
                except Exception:
                    snapshot = {"error": True}

                def apply():
                    self._loss_preview_busy = False
                    if not self.running:
                        return
                    current = loss_lock_key(self.symbol.get(), self.mode.get(), self.settings.rule_parameters)
                    if current == key:
                        self._loss_preview_cache = {"key": key, "checked_at": time.monotonic(), "status": snapshot}
                        self._loss_preview_retry_after = time.monotonic() + 2.0
                    self._update_order_preview()
                self._post_ui(apply)

            future.add_done_callback(completed)
        return cache.get("status") if ready else None

    def _unlock_preview_loss(self) -> None:
        if getattr(self, "_loss_unlock_busy", False):
            return
        key = loss_lock_key(self.symbol.get(), self.mode.get(), self.settings.rule_parameters)
        if key != getattr(self, "_loss_preview_display_key", None):
            self._update_order_preview()
            return
        cache = getattr(self, "_loss_preview_cache", {})
        status = cache.get("status") if cache.get("key") == key else None
        if not status or not status.get("locked") or status.get("error"):
            return
        if not messagebox.askyesno(
            "Mở khóa mua", f"Mở khóa {key[0]} · {key[1]}?\n"
            "Chỉ xóa chuỗi lỗ/khóa của mã này; giữ thống kê, vị thế và lịch sử.\n"
            "BOT vẫn cần đủ điều kiện mua, không gửi lại lệnh cũ.", parent=self,
        ):
            return
        self._loss_unlock_busy = True
        self.preview_loss_unlock.configure(state="disabled")

        def unlock():
            # Revalidate under the ledger transaction, after the operator's dialog.
            return self.trade_state.unlock_loss_lock(key[0], key[1], **loss_lock_kwargs(key))

        def completed(result):
            try:
                unlocked, error = result.result(), False
            except Exception:
                unlocked, error = False, True

            def apply():
                self._loss_unlock_busy = False
                if not self.running:
                    return
                self._loss_preview_cache = {}
                self._loss_preview_requested_key = None
                self._log(f"[{key[1]}] {key[0]} · " + (
                    "Không mở được khóa lỗ; trạng thái chưa xác nhận." if error else
                    "Đã mở khóa lỗ; chuỗi về 0, vẫn cần đủ điều kiện mua." if unlocked else
                    "Khóa lỗ đã hết hoặc đã thay đổi; không reset thêm."), "manual")
                self._update_order_preview()
            self._post_ui(apply)

        try:
            future = self._position_read_executor.submit(unlock)
        except Exception as exc:
            from concurrent.futures import Future
            future = Future()
            future.set_exception(exc)
        future.add_done_callback(completed)

    def _refresh_preview_bars(self, symbol: str) -> None:
        """Read the daemon's existing history off Tk; no API or trading writes."""
        now = time.monotonic()
        if (not self.running or getattr(self, "_preview_bars_busy", False)
                or (getattr(self, "_preview_bars_symbol", "") == symbol
                    and now < getattr(self, "_preview_bars_retry_after", 0.0))):
            return
        self._preview_bars_busy = True
        path = self.bridge.market_cache_path
        previous = getattr(self, "_preview_bars_signature", None)

        def read() -> tuple[Any, list[dict[str, Any]] | None]:
            try:
                signature = (symbol, path.stat().st_mtime_ns)
                if signature == previous:
                    return signature, None
                raw = json.loads(path.read_text(encoding="utf-8-sig"))
                rows = (raw.get("symbols") or {}).get(symbol) or []
                return signature, [dict(row) for row in rows[-260:] if isinstance(row, dict)]
            except (OSError, ValueError, TypeError, AttributeError):
                return None, []

        future = self._io_executor.submit(read)

        def completed(result: Any) -> None:
            try:
                signature, rows = result.result()
            except Exception:
                signature, rows = None, []

            def apply() -> None:
                self._preview_bars_busy = False
                # A completed worker must not put the previous ticker in the UI.
                if self.symbol.get().strip().upper() != symbol:
                    return
                same_symbol = getattr(self, "_preview_bars_symbol", "") == symbol
                self._preview_bars_symbol = symbol
                self._preview_bars_signature = signature
                self._preview_bars_retry_after = time.monotonic() + 5.0
                if rows is not None and (rows or not same_symbol or not getattr(self, "_preview_bars", [])):
                    self._preview_bars = rows
                    self._update_order_preview()

            self._post_ui(apply)

        future.add_done_callback(completed)

    def _alternate_ema_history(self, source: dict) -> dict:
        """Load prices on a dedicated worker; never queue behind broker/order I/O."""
        from concurrent.futures import ThreadPoolExecutor
        from ..rules.business import StaticRuleParameters
        from .ema_history import load_history, preview_key
        from ..trading.market import market_now

        now = market_now()
        params = StaticRuleParameters.from_dict(self.settings.rule_parameters)
        symbol, book = self.symbol.get().strip().upper(), self.mode.get()
        exchange = self._symbol_exchange(symbol)
        holidays = list(self.settings.trading_holidays)
        signal_mode = self.settings.signal_mode
        key = preview_key(symbol, book, source, params, signal_mode, exchange, holidays, now)
        cache = getattr(self, "_ema_history_views", None)
        if cache is None:
            self._ema_history_views = cache = {}
            self._ema_history_pending = set()
        previous = cache.get(key) or {}
        if previous.get("ready") or time.monotonic() < previous.get("retry_at", 0):
            return previous
        if key in self._ema_history_pending:
            return {"ready": False, "pending": True}
        if not self.running or not symbol or not exchange or not self.real.configured():
            cache[key] = {"ready": False, "issue": "CONNECTION", "retry_at": time.monotonic() + 60}
            return cache[key]
        if getattr(self, "_ema_history_executor", None) is None:
            self._ema_history_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ema-preview")
            self._ema_history_stop = threading.Event()
        stop = self._ema_history_stop
        credentials = {name: str(getattr(self.real, name, "") or "")
                       for name in ("api_key", "api_secret", "account_no", "base_url")}
        bars = ([dict(row) for row in getattr(self, "_preview_bars", [])]
                if getattr(self, "_preview_bars_symbol", "") == symbol else [])
        market_cache = self.bridge.market_cache_path
        from ..services.account_layout import account_file
        prices_cache = account_file(self.bridge.root, "ema_preview_prices.json")
        baseline = dict(source.get("baseline") or {"at": source.get("started_at")})
        profile_source = deepcopy(source)

        def read() -> dict:
            client = DNSEClient(**credentials)
            client.trading_token, client.trading_token_expires_at = "", 0
            class Prices:
                requests = 0
                def get_ohlc(self, *args):
                    if stop.is_set():
                        raise InterruptedError("EMA_PREVIEW_STOPPED")
                    self.requests += 1
                    return client.get_ohlc(*args)
            try:
                values = bars
                if not values:
                    try:
                        raw = json.loads(market_cache.read_text(encoding="utf-8-sig"))
                        values = (raw.get("symbols") or {}).get(symbol) or []
                    except (OSError, ValueError, TypeError, AttributeError):
                        values = []
                prices = Prices()
                result = load_history(prices, prices_cache, symbol, values, params, signal_mode, now, exchange, holidays,
                                      baseline, source=profile_source)
                return {**result, "api_requests": prices.requests, "loaded_at": now.isoformat()}
            finally:
                client.close()

        self._ema_history_pending.add(key)
        future = self._ema_history_executor.submit(read)

        def completed(future) -> None:
            try:
                result = future.result()
            except Exception:
                result = {"ready": False, "issue": "HISTORY"}
            def apply() -> None:
                self._ema_history_pending.discard(key)
                cache[key] = {**result, "retry_at": time.monotonic() + (0 if result.get("ready") else 60)}
                while len(cache) > 32:
                    cache.pop(next(iter(cache)))
                if self.running and self.symbol.get().strip().upper() == symbol and self.mode.get() == book:
                    # A cold installation has no daemon cache yet. Populate the
                    # whole EMA/RSI snapshot from the same fetched daily source.
                    if result.get("bars") and (getattr(self, "_preview_bars_symbol", "") != symbol
                                               or not getattr(self, "_preview_bars", [])):
                        self._preview_bars_symbol = symbol
                        self._preview_bars = result["bars"]
                    self._update_order_preview()
            self._post_ui(apply)
        future.add_done_callback(completed)
        return {"ready": False, "pending": True}

    def _stop_ema_history_preview(self) -> None:
        stop = getattr(self, "_ema_history_stop", None)
        if stop is not None:
            stop.set()
        executor = getattr(self, "_ema_history_executor", None)
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)

    def _symbol_exchange(self, symbol: str | None = None) -> str:
        selected = str(symbol or self.symbol.get() or "").strip().upper()
        status = self.bridge.read_status()
        detected = (status.get("symbol_exchanges") or {}).get(selected, "")
        return normalize_exchange(detected or self.settings.symbol_exchanges.get(selected, ""))

    def _current_market_phase(self) -> str:
        status = self.bridge.read_status()
        working_dates = status.get("working_dates") or []
        if self.mode.get() == "REAL" and self.real.configured() and not working_dates:
            return "CALENDAR_UNKNOWN"
        exchange = self._symbol_exchange()
        if not exchange:
            return "UNKNOWN_EXCHANGE"
        return market_phase(
            working_dates=working_dates or None,
            holidays=self.settings.trading_holidays,
            exchange=exchange,
        )[0]

    def _poll_runtime(self) -> None:
        if not self.running:
            return
        try:
            self._poll_runtime_once()
            self._decision_poll_fault = False
        except Exception as exc:
            # Keep exits/reconciliation alive, but do not authorize new BUYs
            # until one whole decision cycle has succeeded again.
            self._decision_poll_fault = True
            broker = getattr(self, "real", None)
            detail = error_summary(exc, secrets=tuple(getattr(broker, name, "") for name in (
                "api_key", "api_secret", "trading_token",
            )))
            logger = getattr(self, "logger", None)
            if logger is not None:
                logger.error("Decision polling failed: %s", detail)
            try:
                self.lbl_brain.configure(text="DECISION: LỖI · ĐANG THỬ LẠI", text_color=COL_RED)
                self._log(f"Lỗi xử lý quyết định; tạm chặn BUY, thử lại sau 1 giây: {detail}", "bot")
            except Exception:
                pass
        finally:
            if self.running:
                self.after(1000, self._poll_runtime)

    def _poll_runtime_once(self) -> None:
        now = time.time()
        process = self.daemon_process
        if process is not None and process.poll() is not None:
            exit_code = process.returncode
            if process.pid != self._daemon_dead_pid:
                self._daemon_dead_pid = process.pid
                self._daemon_crash_times = [
                    value for value in self._daemon_crash_times
                    if now - value <= 300.0
                ]
                self._daemon_crash_times.append(now)
                attempts = len(self._daemon_crash_times)
                self._daemon_restart_after = now + min(60.0, float(2 ** min(attempts, 5)))
                self._daemon_restart_blocked = attempts >= 5
                if self._daemon_restart_blocked:
                    self._log(
                        f"Daemon dừng ({exit_code}) 5 lần/5 phút; khóa tự khởi động. "
                        "Xem logs/daemon-process.log.",
                        "bot",
                    )
                else:
                    self._log(
                        f"Daemon dừng ({exit_code}); thử lại sau "
                        f"{max(1, int(self._daemon_restart_after - now))} giây.",
                        "bot",
                    )
            if not self._daemon_restart_blocked and now >= self._daemon_restart_after:
                self.daemon_process = None
                try:
                    self._start_daemon()
                except Exception as exc:
                    self._daemon_restart_after = now + 10.0
                    self._log(f"Không khởi động lại được daemon: {exc}", "bot")
        status = self.bridge.read_status()
        age = max(0.0, now - _number(status.get("heartbeat_at")))
        daemon = str(status.get("daemon_status", "STARTING"))
        daemon_alive = bool(self.daemon_process and self.daemon_process.poll() is None)
        if daemon_alive and (
            age > 8 or daemon in {"STARTING", "STOPPED", "STALE"}
            or _number(status.get("heartbeat_at")) < self._daemon_started_at
        ):
            daemon = "SYNC"
        elif age > 8:
            daemon = "STALE"
        market = str(status.get("market_status", "OFFLINE"))
        symbol = self.symbol.get().strip().upper()
        selected_exchange = self._symbol_exchange(symbol)
        selected_phase = str((status.get("symbol_phases") or {}).get(symbol, market) or market)
        healthy_daemon = daemon == "RUNNING"
        if healthy_daemon and now - self._daemon_started_at >= 60.0:
            self._daemon_crash_times.clear()
            self._daemon_restart_blocked = False
        if market in {"CALENDAR_LOADING", "CALENDAR_UNKNOWN"}:
            session_text = "ĐANG TẢI LỊCH" if market == "CALENDAR_LOADING" else "LỖI LỊCH"
            active_market = False
        else:
            session_text, active_market = market_session_clock(
                working_dates=status.get("working_dates") or None,
                holidays=self.settings.trading_holidays,
                exchange=selected_exchange,
            )
        if selected_exchange:
            session_text = f"{symbol} · {selected_exchange}\n{session_text}"
        elif symbol:
            session_text, active_market = f"{symbol} · CHƯA XÁC ĐỊNH SÀN", False
        self.lbl_session.configure(
            text=session_text,
            text_color=COL_GREEN if active_market else COL_RED,
        )
        self.lbl_brain.configure(
            text=f"DAEMON: {daemon}",
            text_color=COL_GREEN if healthy_daemon else COL_WARN if daemon == "SYNC" else COL_RED,
        )
        self._paint_bot(bool(status.get("bot_enabled", False)))
        # Account snapshots change on their own poll; prices arrive every daemon loop.
        # Repaint only when the selected holding's valuation quote changes.
        if hasattr(self, "lbl_equity"):
            _balance, held, _orders = displayed_account_snapshot(self, str(self.mode.get()))
            valuation = account_valuation_quotes(status, getattr(self, "_account_close_quotes", {}), now=now)
            signature = tuple(sorted((str(row.get("symbol", "")).upper(),
                                      str((valuation.get(str(row.get("symbol", "")).upper()) or {}).get("price", "")),
                                      str((valuation.get(str(row.get("symbol", "")).upper()) or {}).get("source", "")),
                                      str((valuation.get(str(row.get("symbol", "")).upper()) or {}).get("stale", "")))
                                     for row in held if isinstance(row, dict) and position_quantity(row) > 0))
            if signature != getattr(self, "_last_nav_quote_signature", None):
                self._last_nav_quote_signature = signature
                self._paint_account(status=status)
        tick = (status.get("ticks") or {}).get(symbol) or {}
        raw_price = (
            tick.get("price")
            or tick.get("lastPrice")
            or tick.get("matchPrice")
            or tick.get("expected_price")
            or tick.get("expectedPrice")
            or tick.get("bid")
            or tick.get("ask")
            or 0
        )
        price = _price_unit(raw_price)
        self._current_tick_price = price
        self._current_tick = dict(tick) if isinstance(tick, dict) else {}
        self._current_market_status = selected_phase.upper()
        self._refresh_preview_bars(symbol)
        if self.order_type.get() == "LO":
            self._populate_default_lo()
        self._update_order_preview()
        if time.time() - self._last_running_render >= 2.0:
            self._render_tables(status)
        popup = getattr(self, "_advanced_popup", None)
        if popup is not None:
            popup.refresh_runtime_preview()
        self._refresh_api_health_panel(status)
        mode = str(self.mode.get() or "").upper()
        if healthy_daemon:
            DashboardActionsMixin._notify_market_holiday(self, market, mode)
        DashboardActionsMixin._notify_system_health(
            self, status, daemon, market, mode,
        )
        self._consume_bot_decisions(status, daemon)
        DashboardActionsMixin._capture_signal_trace(self, status, daemon)
        DashboardActionsMixin._retry_telegram_notices(self)

    def _capture_signal_trace(self, status: dict, daemon: str) -> None:
        """Observe after planning; tracing never creates/claims a signal or order."""
        if not getattr(self.settings, "signal_trace_enabled", False):
            return
        now = datetime.now(VN_TZ)
        if SignalTraceStore.schedule(self.settings, now) is None:
            return
        try:
            store = getattr(self, "_signal_trace_store", None)
            if store is None:
                self._signal_trace_store = store = SignalTraceStore(self.bridge.root / "signal_trace.sqlite3")
            runtime = self.bridge.read_config()
            mode = "PAPER" if runtime.paper_mode else "REAL"
            books = status.get("decisions_by_mode") or {mode: status.get("decisions", {})}
            traced_books = {}
            final = getattr(self, "_trace_final_decisions", {})
            for book, rows in books.items():
                traced_books[book] = {}
                for symbol, raw in rows.items():
                    planned = final.get((book, symbol))
                    same_observation = (planned and (planned.get("details") or {}).get("updated_at")
                                        == (raw.get("details") or {}).get("updated_at"))
                    traced_books[book][symbol] = planned if same_observation and daemon == "RUNNING" else raw
            if daemon != "RUNNING":
                traced_books = {book: {} for book in books}
            count = store.capture({**status, "decisions_by_mode": traced_books}, self.settings,
                                  active_mode=mode, intents=self.queue.list_all(),
                                  otp_ok=self.real.has_trading_token(),
                                  pause_by_mode={book: self.rule_state.entry_pause(book) for book in books}, now=now)
            if count:
                self.logger.info("TRACE: recorded %d samples (%s)", count, now.strftime("%H:%M"))
        except Exception as exc:
            if time.time() - getattr(self, "_trace_error_logged_at", 0.0) >= 30:
                self.logger.warning("TRACE write failed; trading unchanged: %s", safe_detail(str(exc)))
                self._trace_error_logged_at = time.time()

    @staticmethod
    def _blocked_decision(decision: StrategyDecision, reason: str) -> StrategyDecision:
        return StrategyDecision(
            "WAIT", decision.symbol, str(reason or "WAIT"), signal=decision.signal,
            market_state=decision.market_state, details=dict(decision.details or {}),
            scope=decision.scope,
        )

    def _plan_rule_decision(
        self, decision: StrategyDecision, tick: dict[str, Any], mode: str,
        *, available_cash: float | None = None,
    ) -> Any:
        # Snapshot data is already local. Reserve capital and enqueue under
        # the same account transaction so fills cannot interleave these reads.
        with self.queue.store.database:
            return self._plan_rule_decision_locked(decision, tick, mode, available_cash=available_cash)

    def _plan_rule_decision_locked(
        self, decision: StrategyDecision, tick: dict[str, Any], mode: str,
        *, available_cash: float | None = None,
    ) -> Any:
        if decision.action in {"BUY", "SELL"} and not self.bridge.read_config().bot_enabled:
            from ..rules.planner import PlanResult
            return PlanResult(None, "BOT_OFF")
        if config.is_priority_alert(self.settings, decision.symbol):
            from ..rules.planner import PlanResult
            return PlanResult(None, "PRIORITY_ALERT")
        details = decision.details if isinstance(decision.details, dict) else {}
        if (decision.action == "BUY" and bool(details.get("ema_cross_override"))
                != self.bridge.read_config().ema_cross_bypassed(decision.symbol, mode)):
            from ..rules.planner import PlanResult
            return PlanResult(None, "EMA_OVERRIDE_CHANGED")
        checks = details.get("entry_checks") if isinstance(details.get("entry_checks"), dict) else {}
        trade_store = getattr(self, "trade_state", None)
        controlled_cycle = trade_store.get(str(details.get("trade_id", "") or "")) if trade_store else None
        if trade_store and not controlled_cycle and decision.action != "BUY":
            controlled_cycle = trade_store.active_for(decision.symbol, mode)
        if decision.action in {"BUY", "SELL"} and controlled_cycle and not controlled_cycle.bot_trade_enabled:
            from ..rules.planner import PlanResult
            return PlanResult(None, "POSITION_BOT_ALERT")
        if decision.action == "SELL":
            trade_store = getattr(self, "trade_state", None)
            cycle = trade_store.get(str(details.get("trade_id", "") or "")) if trade_store else None
            if cycle and not cycle.auto_sell_enabled:
                from ..rules.planner import PlanResult
                return PlanResult(None, "POSITION_AUTO_SELL_PAUSED")
            stages = protection_stages(f"{decision.reason}+{decision.event}", details)
            state = getattr(self, "rule_state", None)
            history = state.position_metrics(decision.symbol, str(details.get("trade_id", "") or "")) if stages and state else {}
            if stages and (history.get("price_history_verified") is False or (
                    history.get("market_data_policy") == MATCHED_DATA_POLICY and (
                        details.get("market_data_policy") != MATCHED_DATA_POLICY
                        or details.get("price_history_repaired_at", 0.0) != history.get("price_history_repaired_at", 0.0)))):
                from ..rules.planner import PlanResult
                return PlanResult(None, "PROTECT_HISTORY_UNVERIFIED")
            from ..trading.position_controls import position_exit_params, automatic_trade_allowed, exit_stage_policy
            effective = position_exit_params(self.settings.rule_parameters, cycle)
            if any(exit_stage_policy(effective, cycle, stage) != "AUTO" for stage in stages):
                from ..rules.planner import PlanResult
                return PlanResult(None, "PROTECT_POLICY_CHANGED")
            probe = OrderIntent.create(decision.symbol, "SELL", 100, "MARKET", source="EM",
                                       trade_id=str(details.get("trade_id", "")), reason=decision.reason,
                                       details=details)
            if not automatic_trade_allowed(cycle, probe):
                from ..rules.planner import PlanResult
                return PlanResult(None, "POSITION_EXIT_MODE_CHANGED")
        if decision.action == "BUY":
            details["entry_checks"] = checks
            balance, positions, _orders = self.snapshots[mode]
            fresh = self._build_entry_limits(decision.symbol, mode, tick, balance, positions,
                                             float(details.get("exposure", 0.0) or 0.0))
            if fresh["loss_blocked"] or fresh["loss_streak"] >= int(self.settings.rule_parameters.get("loss_lock_count", 3)):
                from ..rules.planner import PlanResult
                return PlanResult(None, "LOCKED_AFTER_LOSSES")
            if not fresh["entry_orders_available"]:
                from ..rules.planner import PlanResult
                return PlanResult(None, "MAX_SYMBOL_ORDERS")
            active_cycle = self.trade_state.active_for(decision.symbol, mode)
            if active_cycle and active_cycle.open_quantity > 0 and not fresh["scale_in_allowed"]:
                from ..rules.planner import PlanResult
                return PlanResult(None, "POSITION_NOT_READY_FOR_ADD")
            if not fresh["entry_slot_available"]:
                from ..rules.planner import PlanResult
                return PlanResult(None, "MAX_POSITIONS")
            details["order_budget"] = min(float(details.get("order_budget", 0.0) or 0.0), fresh["order_budget"])
            checks.update(minimum_order_room=fresh["minimum_order_room"], priority_capital=fresh["priority_capital"])
            checks.update(nav=fresh["nav"], available_cash=fresh["available_cash"], buy_fee_rate=fresh["buy_fee_rate"])
            checks["priority_capital_enabled"] = bool(fresh["priority_capital"])
            checks["buy_budget_price"] = fresh["buy_budget_price"] or checks.get("buy_budget_price", 0.0)
            checks.update({key: fresh[key] for key in ("entry_orders_used", "entry_orders_max", "entry_orders_available", "scale_in_allowed")})
            details["trade_id"] = ""
        portfolio = {
            "order_budget": details.get("order_budget", 0.0),
            "trade_id": details.get("trade_id", ""),
            "position_quantity": details.get("position_quantity", 0),
        }
        if available_cash is not None:
            portfolio.update(
                available_cash=max(0.0, available_cash),
                nav=checks.get("nav", 0.0),
                minimum_order_room=min(
                    max(0.0, available_cash),
                    float(checks.get("minimum_order_room", available_cash) or 0.0),
                ),
                buy_fee_rate=checks.get("buy_fee_rate", 0.0),
            )
        return self.strategy_planner.plan(
            decision, execution_mode=mode, execution_style=self.settings.bot_order_mode,
            tick=tick, portfolio=portfolio,
            candle_key=str(
                details.get("signal_cycle") or details.get("candle_key", "") or ""
            ),
            allow_ato=self.settings.allow_ato and self._symbol_exchange(decision.symbol) == "HOSE",
            allow_atc=self.settings.allow_atc and self._symbol_exchange(decision.symbol) != "UPCOM",
            bot_sl_enabled=self.settings.bot_sl_enabled,
            bot_em_modes=self.settings.bot_em_modes,
            sell_wait_policy=self.settings.sell_wait_policy,
        )

    def _build_entry_limits(self, symbol, mode, tick, balance, positions, exposure, exclude_intent_id="", fee_rate=None):
        params = self.settings.rule_parameters
        if self.settings.market_phase_override_enabled:
            exposure = self.settings.market_phase_override_exposure_pct / 100.0
        if fee_rate is None:
            fee_rate = (getattr(self, "_fee_rates", {}).get((symbol, "BUY"), config.DEFAULT_BUY_FEE_PCT / 100.0)
                        if mode == "REAL" else config.PAPER_BUY_FEE_RATE)
        return PortfolioContextBuilder(
            self.queue, self.trade_state, self.rule_state,
            buy_fee_rate=lambda: fee_rate,
        ).build(
            symbol, execution_mode=mode, balance=balance, positions=positions,
            tick=tick, exposure=exposure, max_positions=int(params.get("max_positions", 5)),
            priority_symbols=self.settings.priority_symbols,
            priority_alert_symbols=self.settings.priority_alert_symbols,
            priority_capital_enabled=self.settings.priority_capital_enabled,
            priority_total_capital=self.settings.priority_total_capital,
            priority_allocations=self.settings.priority_allocations,
            no_compound_enabled=bool(params.get("no_compound_enabled", True)),
            loss_lock_count=int(params.get("loss_lock_count", 3)),
            loss_lock_hours=float(params.get("loss_lock_hours", 24)),
            loss_lock_mode=str(params.get("loss_lock_mode", "TIMED")),
            exclude_intent_id=exclude_intent_id,
        )

    def _preview_entry_checks(
        self, symbol: str, status: dict[str, Any], *, settings: AppSettings | None = None,
    ) -> dict[str, Any] | None:
        """Size the selected ticket from its book, independently of bot signals."""
        settings = self.settings if settings is None else settings
        snapshots = getattr(self, "snapshots", None)
        if snapshots is None:
            return None
        mode = self.mode.get()
        balance, positions, _orders = snapshots.get(mode, ({}, [], []))
        if not balance:
            return {}
        from ..rules.business import StaticRuleParameters
        params = StaticRuleParameters.from_dict(settings.rule_parameters)
        exposure = (settings.market_phase_override_exposure_pct / 100.0
                    if settings.market_phase_override_enabled
                    else params.exposure.get(self.rule_state.confirmed_market_state(), 0.0))
        tick = dict((status.get("ticks") or {}).get(symbol) or {})
        decision = (status.get("decisions") or {}).get(symbol) or {}
        if decision_is_fresh(decision, symbol, mode):
            checks = (decision.get("details") or {}).get("entry_checks") or {}
            tick.setdefault("ceiling_price", checks.get("buy_budget_price", 0.0))
        fee_rate = config.PAPER_BUY_FEE_RATE
        if mode == "REAL":
            fee_rate = getattr(self, "_fee_rates", {}).get((symbol, "BUY"), config.DEFAULT_BUY_FEE_PCT / 100.0)
        checks = PortfolioContextBuilder(
            self.queue, self.trade_state, self.rule_state,
            buy_fee_rate=lambda: fee_rate,
        ).build(
            symbol, execution_mode=mode, balance=balance, positions=positions,
            tick=tick, exposure=exposure, max_positions=params.max_positions,
            priority_symbols=settings.priority_symbols,
            priority_alert_symbols=settings.priority_alert_symbols,
            priority_capital_enabled=settings.priority_capital_enabled,
            priority_total_capital=settings.priority_total_capital,
            priority_allocations=settings.priority_allocations,
            no_compound_enabled=params.no_compound_enabled, budget_only=True,
        )
        checks["force_min_lot_enabled"] = params.force_min_lot_enabled
        return checks

    def _manual_buy_capital_feedback(
        self, symbol: str, mode: str, quantity: int, order_type: str,
        limit_price: float, *, tick: dict[str, Any],
        balance: dict[str, Any] | None = None,
        positions: list[dict[str, Any]] | None = None,
        exclude_intent_id: str = "", fee_rate: float | None = None,
    ) -> dict[str, Any]:
        """Typed quantity respects the same per-code caps and remaining cash."""
        settings = self.settings
        if not settings.priority_capital_enabled and not settings.priority_symbols:
            return {}
        valid, _reason, _quantity = validate_quantity(quantity)
        if not valid:
            return {}  # The normal quantity validator reports this separately.
        if balance is None:
            balance, positions, _orders = getattr(self, "snapshots", {}).get(mode, ({}, [], []))
        waiting = {"reason": "CHỜ DỮ LIỆU VỐN", "hint": "Chưa có dữ liệu vốn của sổ " + mode + "; chưa gửi lệnh.", "waiting": True}
        if not balance:
            return waiting
        price = limit_price if str(order_type).upper() == "LO" else _price_unit(tick.get("ceiling_price", 0))
        if not math.isfinite(price) or price <= 0:
            return {"reason": "CHỜ GIÁ TÍNH VỐN", "hint": "Cần giá LO hợp lệ hoặc giá trần của đúng mã để kiểm tra hạn mức; chưa gửi lệnh.", "waiting": True}
        from ..rules.business import StaticRuleParameters
        params = StaticRuleParameters.from_dict(settings.rule_parameters)
        exposure = (settings.market_phase_override_exposure_pct / 100.0
                    if settings.market_phase_override_enabled
                    else params.exposure.get(self.rule_state.confirmed_market_state(), 0.0))
        if fee_rate is None:
            fee_rate = (getattr(self, "_fee_rates", {}).get((symbol, "BUY"), config.DEFAULT_BUY_FEE_PCT / 100.0)
                        if mode == "REAL" else config.PAPER_BUY_FEE_RATE)
        checks = PortfolioContextBuilder(
            self.queue, self.trade_state, self.rule_state, buy_fee_rate=lambda: fee_rate,
        ).build(
            symbol, execution_mode=mode, balance=balance, positions=positions or [],
            tick=tick, exposure=exposure, max_positions=params.max_positions,
            priority_symbols=settings.priority_symbols,
            priority_alert_symbols=settings.priority_alert_symbols,
            priority_capital_enabled=settings.priority_capital_enabled,
            priority_total_capital=settings.priority_total_capital,
            priority_allocations=settings.priority_allocations,
            exclude_intent_id=exclude_intent_id, budget_only=True, manual_buy=True,
        )
        capital = checks.get("priority_capital") or {}
        budget = float(checks.get("order_budget", 0) or 0)
        fee_factor = 1.0 + max(0.0, float(fee_rate))
        allowed = budget * fee_factor
        needed = quantity * price * 1000.0 * fee_factor
        if not all(math.isfinite(value) for value in (budget, needed, allowed)):
            return waiting
        reason = ""
        if capital.get("reason") == "INVALID_PRIORITY_CAPITAL":
            reason = "HẠN MỨC PRIORITY CHƯA HỢP LỆ"
        elif needed > allowed + 0.01:
            reason = "VƯỢT VỐN" if capital.get("first_come") else "THIẾU VỐN SAU KHI GIỮ PRIORITY"
        reservation_caption = "Phần để dành/chưa chia" if capital.get("first_come") else "Giữ cho Priority khác/phần để dành"
        hint = (
            f"{reason or 'Vốn đủ cho lệnh này.'}\n"
            f"Lệnh cần {needed:,.0f} đ gồm phí · Được dùng {allowed:,.0f} đ.\n"
            f"Giá tính vốn {price * 1000:,.0f} đ ({'LO' if order_type == 'LO' else 'dự trù giá trần'}).\n"
            f"Tiền khả dụng {checks['available_cash']:,.0f} đ · {reservation_caption} {capital.get('reserved_cash', 0):,.0f} đ."
        )
        if symbol in settings.priority_symbols:
            hint += f"\n{symbol}: hạn mức {capital.get('limit_vnd', 0):,.0f} đ · Đã dùng/giữ lệnh chờ {capital.get('committed_vnd', 0):,.0f} đ."
        if reason:
            hint += "\nChưa gửi lệnh; không tự chia lại hạn mức."
        return {"reason": reason, "hint": hint, "budget": budget}

    def _check_manual_buy_capital(self, intent: OrderIntent, quote: dict[str, Any]) -> str:
        """Recheck the current book/settings just before a MANUAL hand-off."""
        if not self.settings.priority_capital_enabled and not self.settings.priority_symbols:
            return ""
        mode = intent.execution_mode
        broker = self.paper if mode == "PAPER" else self.real
        balance = broker.get_balance() if mode == "PAPER" else broker.get_balance(force=True)
        positions = broker.get_positions() if mode == "PAPER" else broker.get_positions(force=True)
        tick = dict(quote or {})
        if intent.order_type != "LO":
            tick["ceiling_price"] = (self.real.get_secdef(intent.symbol) or {}).get("ceilingPrice", 0)
        feedback = self._manual_buy_capital_feedback(
            intent.symbol, mode, intent.remaining_quantity or intent.quantity,
            intent.order_type, intent.limit_price, tick=tick,
            balance=balance, positions=positions, exclude_intent_id=intent.id,
            fee_rate=quote.get("buy_fee_rate"),
        )
        return str(feedback.get("hint", "")) if feedback.get("reason") else ""

    def _check_bot_entry_limits(self, intent: OrderIntent, quote: dict[str, Any], *,
                              balance=None, positions=None, replacement: bool = False) -> str:
        """Final check of the new policies, without changing MANUAL or exits."""
        params = self.settings.rule_parameters
        if (intent.details.get("ema_cross_override")
                and not self.bridge.read_config().ema_cross_bypassed(intent.symbol, intent.execution_mode)):
            return "EMA_OVERRIDE_CHANGED"
        if getattr(self, "_decision_poll_fault", False):
            return "DECISION_POLL_UNAVAILABLE"
        if any(item.execution_mode == intent.execution_mode
               and item.details.get("fill_accounting_reconcile_required")
               for item in self.queue.list_all()):
            return "FILL_ACCOUNTING_RECONCILE_REQUIRED"
        if self.trade_state.is_loss_locked(
            intent.symbol, intent.execution_mode, int(params.get("loss_lock_count", 3)),
            lock_hours=float(params.get("loss_lock_hours", 24)),
            lock_mode=str(params.get("loss_lock_mode", "TIMED")),
        ):
            return "LOCKED_AFTER_LOSSES"
        broker = self.paper if intent.execution_mode == "PAPER" else self.real
        if balance is None or positions is None:
            if intent.execution_mode == "REAL":
                balance, positions = broker.get_balance(force=True), broker.get_positions(force=True)
            else:
                balance, positions = broker.get_balance(), broker.get_positions()
        from ..rules.business import StaticRuleParameters
        policy = StaticRuleParameters.from_dict(params)
        entry_state = intent.entry_market_state
        if intent.details.get("operator_armed_buy") and getattr(self, "rule_state", None):
            entry_state = self.rule_state.confirmed_market_state()
        exposure = (self.settings.market_phase_override_exposure_pct / 100.0
                    if self.settings.market_phase_override_enabled
                    else float(policy.exposure.get(entry_state, 0.0)))
        if intent.entry_exposure > 0:
            exposure = min(exposure, intent.entry_exposure)
        context = self._build_entry_limits(intent.symbol, intent.execution_mode, quote,
                                         balance, positions, exposure, intent.id,
                                         fee_rate=quote.get("buy_fee_rate"))
        active_cycle = (self.trade_state.get(intent.trade_id) if intent.details.get("buy_remainder") else
                        self.trade_state.active_for(intent.symbol, intent.execution_mode))
        if intent.details.get("buy_remainder"):
            if (not active_cycle or active_cycle.id != intent.trade_id
                    or active_cycle.open_quantity <= 0 or active_cycle.status != "OPEN"
                    or intent.details.get("buy_remainder_closed")
                    or not 0 < intent.filled_quantity < intent.quantity):
                return "BUY_REMAINDER_POSITION_CHANGED"
            replacement = True
        if not replacement and not context["entry_orders_available"]:
            return "MAX_SYMBOL_ORDERS"
        if not replacement and active_cycle and active_cycle.open_quantity > 0 and not context["scale_in_allowed"]:
            return "POSITION_NOT_READY_FOR_ADD"
        if not replacement and not context["entry_slot_available"]:
            return "MAX_POSITIONS"
        priority = bool(context.get("priority_capital"))
        price = intent.limit_price if intent.order_type == "LO" else _price_unit(
            (self.real.get_secdef(intent.symbol) or {}).get("ceilingPrice", 0.0)
            if priority or intent.execution_mode == "REAL"
            else quote.get("ceiling_price") or quote.get("ask", quote.get("price", 0.0))
        )
        needed = (intent.remaining_quantity or intent.quantity) * price * 1000.0
        allowed = context["order_budget"]
        if not priority and policy.force_min_lot_enabled and needed <= price * config.STOCK_ROUND_LOT * 1000.0:
            allowed = max(allowed, context["minimum_order_room"])
        if price <= 0 or needed > allowed + 0.01:
            return "PRIORITY_CAPITAL_LIMIT" if priority else "PORTFOLIO_EXPOSURE_LIMIT"
        return ""

    def _record_signal_decision(
        self, decision: StrategyDecision, tick: dict[str, Any], mode: str,
        allocator: BuySlotAllocator,
    ) -> None:
        if not hasattr(self, "_trace_final_decisions"):
            self._trace_final_decisions = {}
        self._trace_final_decisions[(mode, decision.symbol)] = decision.to_dict()
        details = decision.details if isinstance(decision.details, dict) else {}
        marks = details.get("indicators") if isinstance(details.get("indicators"), dict) else {}
        confirmation = details.get("buy_confirmation") if isinstance(details.get("buy_confirmation"), dict) else {}
        window = details.get("buy_window") if isinstance(details.get("buy_window"), dict) else {}
        symbol = str(decision.symbol or "").upper()
        event = str(decision.event or "").upper()
        protect_alert = event == "PROTECT_ALERT"
        indicator_alert = event == "INDICATOR_EXIT_ALERT"
        raw_price = (
            tick.get("price") or tick.get("lastPrice") or tick.get("matchPrice")
            or tick.get("expected_price") or tick.get("expectedPrice")
            or tick.get("bid") or tick.get("ask") or 0
        )
        try:
            priority = self.settings.watchlist.index(symbol) + 1
        except ValueError:
            priority = 0
        reference_date = str(marks.get("rsi_previous_date", "") or "")
        if not reference_date and marks.get("rsi_previous_time"):
            try:
                reference_date = datetime.fromtimestamp(float(marks["rsi_previous_time"]), VN_TZ).date().isoformat()
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        cross = details.get("ema_cross") if isinstance(details.get("ema_cross"), dict) else {}
        row = {
            "timestamp": datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S"),
            "execution_mode": mode, "symbol": symbol,
            "signal": (
                "PROTECT" if protect_alert else "E ALERT" if indicator_alert
                else decision.signal
            ),
            "price": _price_unit(raw_price),
            "ema_fast": marks.get(
                "sell_ema_fast" if indicator_alert else "buy_ema_fast", "",
            ),
            "ema_slow": marks.get(
                "sell_ema_slow" if indicator_alert else "buy_ema_slow", "",
            ),
            "rsi": marks.get("rsi", ""),
            "rsi_previous": marks.get("rsi_previous", ""),
            "rsi_previous_date": reference_date,
            "ema_fast_period": marks.get("sell_ema_fast_period" if indicator_alert else "buy_ema_fast_period", ""),
            "ema_slow_period": marks.get("sell_ema_slow_period" if indicator_alert else "buy_ema_slow_period", ""),
            "rsi_period": marks.get("rsi_period", ""),
            "price_source": tick.get("source", ""), "indicator_source": "DNSE",
            "signal_ready": marks.get("signal_ready", ""),
            "indicator_observed_at": marks.get("indicator_observed_at", ""),
            "indicator_price": marks.get("indicator_price", ""),
            "record_kind": "SIGNAL_EVENT",
            "ema_cross_required": cross.get("required", ""),
            "ema_cross_state": cross.get("state", ""),
            **memory_fields(cross),
            "ema_cross_at": ((window.get("ema_cross") or {}).get("cross_at") or window.get("signal_time", "")
                             if window.get("state") in {"WAITING", "ALLOWED"} and cross.get("required")
                             and (window.get("ema_cross") or {}).get("crossed_up") is True
                             else cross.get("cross_at", "")),
            "ema_previous_fast": cross.get("previous_fast", ""),
            "ema_previous_slow": cross.get("previous_slow", ""),
            "market_state": decision.market_state, "acted": decision.action,
            "blocked_by": "" if decision.action != "WAIT" else decision.reason,
            "candle_key": (
                details.get("protect_occurrence", "") if protect_alert
                else details.get("candle_key", "") if indicator_alert
                else details.get("candle_key", "")
            ),
            "signal_cycle": (
                details.get("protect_occurrence", "") if protect_alert
                else details.get("signal_cycle", details.get("candle_key", "")) if indicator_alert
                else details.get("signal_cycle", "")
            ),
            "exchange": self._symbol_exchange(symbol),
            "signal_time": decision_signal_time(decision),
            "decision_time": confirmation.get("observed_time") or datetime.now(VN_TZ).isoformat(),
            "confirmation_state": confirmation.get("state", "BYPASS"),
            "confirmation_minutes": int(confirmation.get("minutes_held", 0) or 0),
            "confirmation_required": confirmation.get("minutes_required", ""),
            "confirmation_ema": confirmation.get("ema_ok", ""),
            "confirmation_rsi": confirmation.get("rsi_ok", ""),
            "buy_window": f"{window.get('start', '')}–{window.get('end', '')}" if window else "",
            "buy_window_state": window.get("state", ""),
            "watchlist_priority": priority,
            "slot_usage": f"{allocator.used}/{allocator.max_positions}",
            "trade_id": details.get("trade_id", ""),
            "indicator_exit_policy": details.get("indicator_exit_policy", ""),
            "protect_mode": details.get("normal_policy", ""),
            "protect_state": details.get("normal_state", ""),
            "mfe_pct": details.get("normal_mfe_pct", ""),
            "peak_price": details.get("normal_peak_price", ""),
            "effective_trail_pct": details.get("normal_effective_trail_pct", ""),
            "atr_pct": details.get("normal_atr_pct", ""),
            "atr_activation_multiplier": details.get(
                "normal_atr_activation_multiplier", "",
            ),
            "activation_mfe_pct": details.get("normal_activation_mfe_pct", ""),
            "atr_multiplier": details.get("normal_atr_multiplier", ""),
            "retention_pct": details.get("normal_retention_pct", ""),
            "retention_until_pct": details.get("normal_retention_until_pct", ""),
            "protect_price": details.get("normal_trigger_price", ""),
            "sell_pct": details.get("sell_share_pct", ""),
            "hypothetical_quantity": (
                sale_quantity(
                    int(details.get("position_quantity", 0) or 0),
                    int(details.get("entry_quantity", details.get("position_quantity", 0)) or 0),
                    float(details.get("sell_share_pct", 0.0) or 0.0) / 100.0,
                    details.get("sell_basis", "REMAINING"),
                ) if protect_alert else ""
            ),
        }
        if protect_alert:
            DashboardActionsMixin._append_signal_log(self, row, direct=True)
        else:
            params = self.settings.rule_parameters
            if details.get("execution_failure") or decision.reason in {"BROKER_REJECTED", "BROKER_FAILED"}:
                DashboardActionsMixin._append_signal_log(self, {**row, "signal_event": "ORDER_RESULT"}, direct=True)
                return
            row.update(
                exit_ema_fast=marks.get("sell_ema_fast"), exit_ema_slow=marks.get("sell_ema_slow"),
                exit_ema_fast_period=marks.get("sell_ema_fast_period"),
                exit_ema_slow_period=marks.get("sell_ema_slow_period"),
            )
            row["observation_profile"] = json.dumps({
                key: params.get(key) for key in (
                    "buy_signal_use_ema", "buy_signal_use_rsi", "buy_signal_require_ema_cross",
                    "buy_signal_session_cross_enabled",
                    "sell_signal_use_ema", "sell_signal_use_rsi", "buy_ema_fast", "buy_ema_slow",
                    "sell_ema_fast", "sell_ema_slow", "rsi_period",
                )}, sort_keys=True)
            DashboardActionsMixin._append_signal_log(
                self, row, entry_condition=compare_entry(marks, params)[2],
                exit_condition=exit_conditions(marks, params),
            )

    def _append_signal_log(self, row: dict, *, direct: bool = False,
                           entry_condition: bool | None = None, exit_condition: bool | None = None) -> None:
        """Retry original observations in order; log I/O cannot stop runtime polling."""
        pending = getattr(self, "_pending_signal_logs", None)
        if pending is None:
            self._pending_signal_logs = pending = deque()
            self._pending_signal_log_latest = {}
        # Repeated polls during a disk outage are not new semantic events.
        signature = (direct, entry_condition, exit_condition,
                     str(row.get("timestamp", ""))[:10],
                     *(row.get(key, "") for key in (
                         "execution_mode", "symbol", "signal", "acted", "blocked_by",
                         "signal_cycle", "candle_key", "signal_event", "buy_window_state",
                         "observation_profile")))
        stream = (row.get("execution_mode", ""), row.get("symbol", ""))
        latest = self._pending_signal_log_latest
        if latest.get(stream) != signature:
            pending.append((signature, dict(row), direct, entry_condition, exit_condition))
            latest[stream] = signature
        while pending:
            _, original, use_record, entry, exited = pending[0]
            try:
                if use_record:
                    self.signal_log.record(original)
                else:
                    self.signal_log.observe(original, entry_condition=entry, exit_condition=exited)
            except (OSError, UnicodeError, csv.Error) as exc:
                now = time.time()
                if now - getattr(self, "_signal_log_error_logged_at", 0.0) >= 30:
                    self.logger.warning("Signal log write failed; %d observations waiting, runtime continues: %s",
                                        len(pending), safe_detail(str(exc)))
                    self._signal_log_error_logged_at = now
                return
            pending.popleft()
        latest.clear()

    def _claim_terminal_buy(self, decision: StrategyDecision, mode: str) -> None:
        if (decision.details.get("ema_cross") or {}).get("session"):
            return  # Only an accounted fill consumes retained EMA evidence.
        if (
            str(decision.signal or "").upper() != "BUY"
            or not is_terminal_buy_block(decision.reason)
        ):
            return
        params = getattr(getattr(self, "settings", None), "rule_parameters", {}) or {}
        requires_cross = bool(params.get("buy_signal_use_ema", True)
                              and params.get("buy_signal_require_ema_cross", True)
                              and not decision.details.get("ema_cross_override"))
        if (decision.reason in {"BOT_OFF", "MANUAL_SELL_PAUSE", "PRIORITY_ALERT", "POSITION_BOT_ALERT"}
                and not requires_cross):
            # Level mode must recheck current conditions after operator arming
            # or a pause. No order is planned while the operating gate is off.
            return
        details = decision.details if isinstance(decision.details, dict) else {}
        self.rule_state.claim_signal(
            decision.symbol,
            "BUY",
            str(details.get("signal_cycle") or details.get("candle_key", "") or ""),
            stream=mode,
        )

    def _slot_sources(self, mode: str, positions: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
        """Return BOT slot symbols and separately visible operator symbols."""
        normalized_mode = str(mode or "PAPER").upper()
        trade_state = getattr(self, "trade_state", None)
        open_cycles = [
            cycle for cycle in (trade_state.list_cycles() if trade_state else [])
            if cycle.status == "OPEN" and cycle.execution_mode == normalized_mode
            and cycle.open_quantity > 0
        ]
        bot_symbols = {
            cycle.symbol for cycle in open_cycles if cycle.source == "BOT"
        }
        operator_symbols = {
            cycle.symbol for cycle in open_cycles if cycle.source != "BOT"
        }
        cycles_by_symbol = {cycle.symbol: cycle for cycle in open_cycles}
        for row in positions:
            symbol = str(row.get("symbol", "") or "").strip().upper()
            try:
                broker_quantity = int(float(
                    row.get("openQuantity", row.get("quantity", 0)) or 0
                ))
            except (TypeError, ValueError):
                broker_quantity = 0
            if not symbol or broker_quantity <= 0:
                continue
            source = str(row.get("source", "") or "").strip().upper()
            cycle = cycles_by_symbol.get(symbol)
            if cycle is None:
                (bot_symbols if source == "BOT" else operator_symbols).add(symbol)
                continue
            if source and source != "BOT":
                operator_symbols.add(symbol)
            tracked = sum(value.open_quantity for value in open_cycles if value.symbol == symbol)
            if cycle.source == "BOT" and broker_quantity > tracked:
                operator_symbols.add(symbol)
        return bot_symbols, operator_symbols

    def _consume_bot_decisions(self, status: dict[str, Any], daemon_status: str) -> None:
        runtime = self.bridge.read_config()
        active_mode = "PAPER" if runtime.paper_mode else "REAL"
        books = status.get("decisions_by_mode") or {}
        DashboardActionsMixin._consume_book_decisions(self, status, daemon_status, active_mode, False)
        other_mode = "REAL" if active_mode == "PAPER" else "PAPER"
        if isinstance(books.get(other_mode), dict) and books[other_mode]:
            other_status = {**status, "decisions": books[other_mode]}
            DashboardActionsMixin._consume_book_decisions(self, other_status, daemon_status, other_mode, True)

    def _protection_policy(self, stage: str) -> str:
        return policy_for_stage(self.settings.rule_parameters or {}, stage)

    def _protection_history_allowed(self, intent: OrderIntent) -> bool:
        history = self.rule_state.position_metrics(intent.symbol, intent.trade_id)
        return (history.get("price_history_verified") is True
                and history.get("market_data_policy") == MATCHED_DATA_POLICY
                and intent.details.get("market_data_policy") == MATCHED_DATA_POLICY
                and intent.details.get("price_history_repaired_at", 0.0) == history.get("price_history_repaired_at", 0.0))

    def _consume_book_decisions(self, status: dict[str, Any], daemon_status: str, mode: str, management_only: bool) -> None:
        self._technical_signal_status = status
        if daemon_status != "RUNNING":
            return
        runtime = self.bridge.read_config()
        alert_stages = {stage for stage in ("ARM", "DYN")
                        if policy_for_stage(self.settings.rule_parameters or {}, stage) == "ALERT"}
        if alert_stages:
            cancelled: list[OrderIntent] = []
            broker_managed: list[OrderIntent] = []
            # PROTECT settings are global.  Clear safe local requests in both
            # execution books so changing PAPER/REAL later cannot revive an
            # AUTO request created before ALERT was selected.
            for protect_mode in ("PAPER", "REAL"):
                local_cancelled, local_broker_managed = (
                    self.execution.cancel_unsubmitted_protect_sells(protect_mode, stages=alert_stages)
                )
                cancelled.extend(local_cancelled)
                broker_managed.extend(local_broker_managed)
            if cancelled:
                self._log(
                    f"[PROTECT] ALERT · đã hủy {len(cancelled)} lệnh chưa gửi.", "bot",
                )
            seen = getattr(self, "_protect_alert_broker_orders", set())
            current_ids = {item.id for item in broker_managed}
            for item in broker_managed:
                if item.id not in seen:
                    self._log(
                        f"[PROTECT] ALERT · {item.symbol} còn lệnh {item.status} đã lên luồng broker; "
                        "operator kiểm tra/hủy thủ công.",
                        "bot",
                    )
            self._protect_alert_broker_orders = current_ids
        bot_enabled = bool(status.get("bot_enabled", False)) and bool(runtime.bot_enabled)
        entry_pause = self.rule_state.entry_pause(mode)
        buy_enabled = bot_enabled and not management_only and not bool(entry_pause.get("active", False))
        buy_block_reason = "MANUAL_SELL_PAUSE" if entry_pause.get("active") else "BOT_OFF"
        pause_until = float(entry_pause.get("until", 0.0) or 0.0)
        if pause_until > float(getattr(self, "_entry_pause_logged_until", 0.0) or 0.0):
            remaining = max(1, int(float(entry_pause.get("remaining_seconds", 0.0) or 0.0) / 60.0 + 0.999))
            self._log(
                f"[ENTRY] Khóa BUY BOT {mode} còn khoảng {remaining} phút sau SELL MANUAL "
                f"{entry_pause.get('symbol', '')}. SELL/SL/PROTECT và MANUAL vẫn chạy.",
                "bot",
            )
            self._entry_pause_logged_until = pause_until
        raw_decisions = status.get("decisions") if isinstance(status.get("decisions"), dict) else {}
        decisions: dict[str, StrategyDecision] = {}
        position_decisions = []
        for symbol, raw in raw_decisions.items():
            if not isinstance(raw, dict):
                continue
            if (raw.get("action") == "BUY" and bool((raw.get("details") or {}).get("ema_cross_override"))
                    != runtime.ema_cross_bypassed(symbol, mode)):
                continue
            if not decision_is_fresh(raw, symbol, mode):
                continue
            for child in ((raw.get("details") or {}).get("position_decisions") or {}).values():
                if decision_is_fresh(child, symbol, mode):
                    position_decisions.append((str(symbol).upper(), StrategyDecision.from_dict(child)))
            if management_only and str(raw.get("scope", "ENTRY")) != "POSITION_MANAGEMENT":
                continue
            try:
                decisions[str(symbol).upper()] = StrategyDecision.from_dict(raw)
            except Exception as exc:
                self._log(f"[RULE] Quyết định {symbol} không hợp lệ: {exc}", "bot")

        positions = self.snapshots.get(mode, ({}, [], []))[1]
        max_positions = int((self.settings.rule_parameters or {}).get("max_positions", 5) or 5)
        current_intents = self.queue.list_all()
        bot_symbols, operator_symbols = self._slot_sources(mode, positions)
        allocator = BuySlotAllocator.from_runtime(
            max_positions, positions, current_intents, mode,
            bot_symbols=bot_symbols,
            priority_symbols=config.trading_priority_symbols(self.settings),
            scale_in_symbols=[symbol for symbol, decision in decisions.items()
                              if (decision.details.get("entry_checks") or {}).get("scale_in_allowed")],
        )
        self._slot_summary = {
            "mode": mode,
            "used": allocator.used, "max": allocator.max_positions,
            "priority": len(allocator.priority_symbols),
            "reserved": len(allocator.priority_symbols - allocator.occupied_symbols),
            "bot_open": len(bot_symbols),
            "pending": sum(
                1 for item in current_intents
                if item.side == "BUY" and item.source == "BOT"
                and item.execution_mode == mode
                and str(item.status).upper() not in {"FILLED", "REJECTED", "FAILED", "CANCELLED", "EXPIRED"}
            ),
            "manual": len(operator_symbols),
            "total": len(bot_symbols | operator_symbols),
        }
        ticks = status.get("ticks") if isinstance(status.get("ticks"), dict) else {}

        # Position exits and non-actionable observations never compete for BUY slots.
        observations = [(symbol, decision) for symbol, decision in decisions.items()
                        if not decision.details.get("position_decisions")]
        for symbol, decision in [*observations, *position_decisions]:
            if decision.action == "BUY" and str(decision.signal or "").upper() == "BUY":
                continue
            tick = ticks.get(symbol) if isinstance(ticks.get(symbol), dict) else {}
            self._notify_corporate_action(symbol, decision, mode)
            final = (self._blocked_decision(decision, "PRIORITY_ALERT")
                     if config.is_priority_alert(self.settings, symbol) and decision.signal in {"BUY", "SELL"}
                     else decision)
            exit_intent = None
            if decision.action == "SELL":
                if not bot_enabled or not self.bridge.read_config().bot_enabled:
                    final = self._blocked_decision(decision, "BOT_OFF")
                else:
                    result = self._plan_rule_decision(decision, tick, mode)
                    if result.intent:
                        exit_intent = result.intent
                        self._log(
                            f"[RULE] {decision.event or decision.reason} → {mode} "
                            f"{result.intent.side} {result.intent.quantity} {symbol} {result.intent.order_type}",
                            "bot",
                        )
                    elif result.reason != decision.reason:
                        final = self._blocked_decision(decision, result.reason)
            if final.scope != "POSITION_MANAGEMENT":
                self._claim_terminal_buy(final, mode)
            self._record_signal_decision(final, tick, mode, allocator)
            self._notify_rule_signal(symbol, final, tick, execution_mode=mode, order_intent=exit_intent)

        ranked_buys = [
            item for item in decisions.values()
            if item.action == "BUY" and str(item.signal or "").upper() == "BUY"
        ]
        available_cash = max(
            (
                float((item.details.get("entry_checks") or {}).get("available_cash", 0.0) or 0.0)
                for item in ranked_buys
            ), default=0.0,
        )
        available_cash -= sum(
            max(0.0, float(item.entry_budget or 0.0))
            for item in current_intents
            if item.side == "BUY" and item.execution_mode == mode
            and str(item.status).upper() not in {"FILLED", "REJECTED", "FAILED", "CANCELLED", "EXPIRED"}
        )

        def plan_buy(candidate: Any) -> BuyAttempt:
            nonlocal available_cash
            decision = candidate.decision
            tick = ticks.get(candidate.symbol) if isinstance(ticks.get(candidate.symbol), dict) else {}
            result = self._plan_rule_decision(
                decision, tick, mode, available_cash=max(0.0, available_cash),
            )
            intent = result.intent
            if not intent:
                return BuyAttempt(reason=result.reason)
            price = _price_unit(tick.get("ask", tick.get("price", 0.0)) or 0.0)
            checks = decision.details.get("entry_checks") or {}
            fee_rate = float(checks.get("buy_fee_rate", 0.0) or 0.0)
            available_cash -= intent.quantity * price * 1000.0 * (1.0 + fee_rate)
            return BuyAttempt(payload=intent, reason="PLANNED")

        coordinated = coordinate_buy_decisions(
            decisions, self.settings.watchlist, allocator,
            bot_enabled=buy_enabled, plan=plan_buy,
            disabled_reason=buy_block_reason,
            priority_symbols=config.trading_priority_symbols(self.settings),
        )
        for outcome in coordinated:
            symbol, decision = outcome.candidate.symbol, outcome.candidate.decision
            tick = ticks.get(symbol) if isinstance(ticks.get(symbol), dict) else {}
            self._notify_corporate_action(symbol, decision, mode)
            intent = outcome.payload
            final = (
                decision if intent
                else self._blocked_decision(decision, "PRIORITY_ALERT" if config.is_priority_alert(self.settings, symbol)
                                            else outcome.blocked_by)
            )
            if intent:
                self._log(
                    f"[RULE] {decision.event or decision.reason} → {mode} "
                    f"BUY {intent.quantity} {symbol} {intent.order_type}", "bot",
                )
                self._notify_rule_signal(
                    symbol, decision, tick,
                    signal_id=intent.trade_id, entry_id=intent.id, execution_mode=mode,
                    order_intent=intent,
                )
            else:
                self._claim_terminal_buy(final, mode)
                self._notify_rule_signal(
                    symbol, final, tick, execution_mode=mode,
                )
            self._record_signal_decision(final, tick, mode, allocator)

        final_intents = self.queue.list_all()
        self._slot_summary.update(
            used=allocator.used,
            pending=sum(
                1 for item in final_intents
                if item.side == "BUY" and item.source == "BOT"
                and item.execution_mode == mode
                and str(item.status).upper()
                not in {"FILLED", "REJECTED", "FAILED", "CANCELLED", "EXPIRED"}
            ),
        )

    def _latest_sell_decision(self, symbol: str, execution_mode: str) -> dict[str, Any] | None:
        runtime = self.bridge.read_config()
        active_mode = "PAPER" if runtime.paper_mode else "REAL"
        status = self.bridge.read_status()
        heartbeat = float(status.get("heartbeat_at", 0.0) or 0.0)
        if heartbeat <= 0 or time.time() - heartbeat > max(6.0, config.HEARTBEAT_SECONDS * 3):
            return None
        books = status.get("decisions_by_mode") or {}
        decisions = books.get(str(execution_mode).upper(), {})
        if not decisions and active_mode == str(execution_mode).upper():
            decisions = status.get("decisions") if isinstance(status.get("decisions"), dict) else {}
        value = decisions.get(str(symbol or "").upper())
        return value if decision_is_fresh(value, symbol, execution_mode) else None

    def _notify_corporate_action(
        self,
        symbol: str,
        decision: StrategyDecision,
        execution_mode: str,
    ) -> None:
        details = decision.details if isinstance(decision.details, dict) else {}
        action = details.get("corporate_action") if isinstance(details.get("corporate_action"), dict) else {}
        if not action or not details.get("corporate_action_warning"):
            return
        occurrence = str(action.get("ex_date", "") or datetime.now().date().isoformat())
        key = f"CORPORATE_ACTION|{execution_mode}|{str(symbol or '').upper()}"
        if not self.rule_state.claim_alert(key, occurrence):
            return
        message = (
            f"[CHỐT QUYỀN] {str(symbol or '').upper()} đang có position. "
            f"Ngày GDKHQ {occurrence}; operator kiểm tra và xử lý thủ công."
        )
        self._log(message, "bot")
        if self.telegram and DashboardActionsMixin._telegram_notification_enabled(self, "corporate_action"):
            if not DashboardActionsMixin._claim_telegram_event(
                self,
                f"corporate_action|{execution_mode}", symbol, occurrence,
            ):
                return
            threading.Thread(
                target=self.telegram.notify_corporate_action,
                kwargs={
                    "symbol": str(symbol or "").upper(),
                    "ex_date": occurrence,
                    "execution_mode": execution_mode,
                },
                daemon=True,
            ).start()

    def _notify_market_holiday(
        self, market_status: str, execution_mode: str,
    ) -> None:
        if str(market_status or "").upper() != "HOLIDAY":
            return
        service = self.telegram
        occurrence = datetime.now(VN_TZ).date().isoformat()
        if not DashboardActionsMixin._claim_telegram_event(
            self,
            f"corporate_action|HOLIDAY|{str(execution_mode or '').upper()}",
            "MARKET",
            occurrence,
            deliver=bool(service and DashboardActionsMixin._telegram_notification_enabled(self, "corporate_action")),
        ):
            return
        threading.Thread(
            target=service.notify_market_holiday,
            kwargs={
                "holiday_date": occurrence,
                "execution_mode": execution_mode,
            },
            daemon=True,
        ).start()

    def _notify_system_event(
        self,
        code: str,
        summary: str,
        execution_mode: str,
        *,
        occurrence: str = "",
        severity: str = "ERROR",
    ) -> bool:
        service = getattr(self, "telegram", None)
        code = str(code or "SYSTEM").strip().upper()
        summary = str(summary or "").strip()
        if not summary:
            return False
        occurrence = str(occurrence or f"{code}|{int(time.time())}")
        if not DashboardActionsMixin._claim_telegram_event(
            self,
            f"system|{code}|{str(execution_mode or '').upper()}",
            "SYSTEM",
            occurrence,
            deliver=bool(service and DashboardActionsMixin._telegram_notification_enabled(self, "system")),
        ):
            return False
        kwargs = {"summary": summary, "execution_mode": execution_mode}
        kwargs["observed_at"] = time.time()
        log_dir = getattr(getattr(self, "bridge", None), "log_dir", None)
        if log_dir is not None:
            kwargs["log_dir"] = str(log_dir)
        logger = getattr(self, "logger", None)
        if logger is not None and code == "HEALTH":
            logger.warning("SYSTEM %s [%s] %s", code, execution_mode, summary.replace("\n", " · "))
        if severity != "ERROR":
            kwargs["severity"] = severity
        threading.Thread(
            target=service.notify_system_alert,
            kwargs=kwargs,
            daemon=True,
        ).start()
        return True

    @staticmethod
    def _cycle_error_summary(status: dict[str, Any], *, retrying: bool) -> str:
        """Explain the failed step without forwarding exception text/secrets."""
        raw = status.get("cycle_error_context")
        context = raw if isinstance(raw, dict) else {}
        steps = {
            "ACCOUNT_SNAPSHOT": "đọc tiền/vị thế tài khoản",
            "MARKET_DATA": "đọc giá cổ phiếu",
            "INDICATORS": "tính EMA/RSI",
            "PORTFOLIO": "tính vốn/vị thế",
            "RULE_EVALUATION": "tính tín hiệu mua/bán",
            "RULE_STATE": "cập nhật trạng thái rule",
        }
        step = steps.get(str(context.get("stage") or "").upper(), "xử lý dữ liệu")
        mode = str(context.get("execution_mode") or "").upper()
        mode = mode if mode in {"REAL", "PAPER"} else ""
        symbol = str(context.get("symbol") or "").upper()
        symbol = symbol if 1 <= len(symbol) <= 12 and symbol.isascii() and symbol.isalnum() else ""
        scope = " · ".join(value for value in (symbol, mode) if value)
        prefix = f"{scope}: " if scope else ""
        retry_note = " Vòng sau sẽ thử lại." if retrying else ""
        return f"{prefix}Lỗi {step}.{retry_note} Xem daemon.log để biết chi tiết."

    def _notify_system_health(
        self,
        status: dict[str, Any],
        daemon_status: str,
        market_status: str,
        execution_mode: str,
    ) -> None:
        issues: list[str] = []
        daemon_status = str(daemon_status or "").upper()
        market_status = str(market_status or "").upper()
        heartbeat_at = _number(status.get("heartbeat_at"))
        started_at = float(getattr(self, "_daemon_started_at", 0.0) or 0.0)
        if daemon_status == "STARTING" or (
            daemon_status == "SYNC" and (not heartbeat_at or heartbeat_at < started_at)
        ):
            # The bridge can still contain the previous process's error/calendar.
            return
        DashboardActionsMixin._notify_ohlc_health(self, status, market_status, execution_mode)
        if daemon_status in {"STOPPED", "STALE"}:
            issues.append(f"DAEMON {daemon_status}")
        if market_status == "CALENDAR_UNKNOWN":
            issues.append("KHÔNG ĐỌC ĐƯỢC LỊCH GIAO DỊCH")
        health = status.get("api_health") if isinstance(status.get("api_health"), dict) else {}
        rest = health.get("rest") if isinstance(health.get("rest"), dict) else {}
        context = status.get("cycle_error_context") if isinstance(status.get("cycle_error_context"), dict) else {}
        raw_errors = rest.get("snapshot_errors") or {}
        snapshot_errors = [row for row in raw_errors.values() if isinstance(row, dict)] if isinstance(raw_errors, dict) else []
        snapshot_context = context.get("snapshot_error")
        structured_cycle = bool(
            str(status.get("error") or "").strip()
            and context.get("stage") == "ACCOUNT_SNAPSHOT"
            and context.get("execution_mode") == "REAL"
            and isinstance(snapshot_context, dict) and snapshot_context.get("error")
        )
        if structured_cycle and not any(row.get("error") == snapshot_context["error"] for row in snapshot_errors):
            snapshot_errors.append(snapshot_context)
        if str(status.get("error") or "").strip() and not structured_cycle:
            issues.append(DashboardActionsMixin._cycle_error_summary(
                status, retrying=daemon_status not in {"STOPPED", "STALE"},
            ))

        orders = self.queue.list_all() if hasattr(self, "queue") else []
        idle_account = bool(
            rest.get("account_poll_seconds") == IDLE_POLL_SECONDS
            and account_poll_interval(market_status, orders, symbol_phases=status.get("symbol_phases")) == IDLE_POLL_SECONDS
        )
        account_issues = []
        secrets = tuple(getattr(getattr(self, "real", None), key, "") for key in ("api_key", "api_secret", "trading_token"))
        for failure in snapshot_errors:
            if idle_account and end_of_day_order_pause(failure, market_status):
                continue  # Expected broker housekeeping remains visible on HEALTH/logs.
            since = _number(failure.get("first_error_at"))
            if idle_account and since > 0 and time.time() - since < IDLE_ALERT_SECONDS:
                continue
            account_issues.append(snapshot_failure_summary(
                failure, IDLE_POLL_SECONDS if idle_account else FAST_POLL_SECONDS, secrets=secrets,
            ))
        total_requests = int(rest.get("total_requests", 0) or 0)
        reader = getattr(getattr(self, "real", None), "api_health", None)
        ui_rest = reader() if callable(reader) else {}
        for origin, source in (("DAEMON", rest), ("UI", ui_rest)):
            for failure in secdef_failures(source if isinstance(source, dict) else {}):
                issues.append(f"{origin} · {secdef_failure_summary(failure, secrets=secrets)}")
        last_status = rest.get("last_status")
        last_is_snapshot = any(
            row.get("endpoint") == rest.get("last_endpoint") and row.get("status") == last_status
            for row in snapshot_errors
        )
        tracked_ohlc = rest.get("last_endpoint") == "GET /price/ohlc" and isinstance(rest.get("ohlc"), dict)
        tracked_quote = any(row.get("endpoint") == rest.get("last_endpoint")
                            for row in (rest.get("quotes") or {}).values() if isinstance(row, dict))
        tracked_secdef = any(row.get("endpoint") == rest.get("last_endpoint")
                             for row in (rest.get("secdef") or {}).values() if isinstance(row, dict))
        if not last_is_snapshot and not tracked_ohlc and not tracked_quote and not tracked_secdef and total_requests > 0 and (
            not isinstance(last_status, (int, float))
            or not 200 <= int(last_status) < 300
        ):
            issues.append(
                f"DNSE API HTTP {int(last_status)}"
                if isinstance(last_status, (int, float)) else "DNSE API LỖI"
            )
            endpoint = safe_detail(rest.get("last_endpoint") or "chưa rõ API", secrets=secrets)
            detail = safe_detail(rest.get("last_error"), secrets=secrets)
            issues[-1] += f" · {endpoint}" + (f"\nChi tiết: {detail}" if detail else "")

        ws = health.get("websocket") if isinstance(health.get("websocket"), dict) else {}
        market_active = market_status in {"ATO", "OPEN", "CONTINUOUS", "ATC"}
        configured = bool(getattr(getattr(self, "real", None), "configured", lambda: False)())
        if market_active and configured and not bool(
            ws.get("connected") and ws.get("authenticated")
        ) and not bool(ws.get("running")):
            issues.append("DNSE WS MẤT KẾT NỐI")

        signature = "|".join(issues + account_issues)
        if signature == str(getattr(self, "_telegram_system_health_signature", "") or ""):
            return
        if not signature:
            self._telegram_system_health_signature = ""
            return
        scheduled = DashboardActionsMixin._notify_system_event(
            self,
            "HEALTH" if issues else "ACCOUNT_REFRESH",
            "\n".join(issues + account_issues),
            execution_mode if issues else "REAL",
            occurrence=f"{signature}|{int(time.time())}",
            **({"severity": "WARNING"} if account_issues and idle_account and not issues else {}),
        )
        if scheduled:
            self._telegram_system_health_signature = signature

    def _ohlc_notice_is_current(self, notice: dict) -> bool:
        payload = notice["payload"]
        row = getattr(self, "_ohlc_observations", {}).get((payload["origin"], payload["ohlc_key"])) or {}
        return (row.get("episode") == payload["episode"]
                and bool(row.get("pending")) == (payload["severity"] != "RECOVERED"))

    def _notify_ohlc_health(self, status: dict, phase: str, mode: str) -> None:
        """Observe both clients; dispatch durable failure/recovery notices per data stream."""
        health = status.get("api_health") if isinstance(status.get("api_health"), dict) else {}
        daemon_rest = health.get("rest") or {}
        health_reader = getattr(getattr(self, "real", None), "api_health", None)
        ui_rest = health_reader() if callable(health_reader) else {}
        observations = {}
        for origin, rest in (("DAEMON", daemon_rest), ("UI", ui_rest)):
            rows = dict(rest.get("ohlc") or {}) if isinstance(rest, dict) else {}
            rows.update({f"QUOTE|{key}": row for key, row in (rest.get("quotes") or {}).items()} if isinstance(rest, dict) else {})
            for key, row in rows.items():
                if isinstance(row, dict) and row.get("episode"):
                    observations[origin, key] = dict(row)
        self._ohlc_observations = observations
        if not observations:
            return
        for notice in self.rule_state.pending_telegram_notices():
            if (notice.get("payload", {}).get("notice_kind") == "OHLC_HEALTH"
                    and not notice.get("attempt_id")
                    and not DashboardActionsMixin._ohlc_notice_is_current(self, notice)):
                self.rule_state.discard_telegram_notice(notice["id"])
        suppressed = getattr(self, "_ohlc_suppressed_episodes", set())
        self._ohlc_suppressed_episodes = suppressed
        service = getattr(self, "telegram", None)
        enabled = bool(getattr(self.settings, "telegram_enabled", True)
                       and DashboardActionsMixin._telegram_notification_enabled(self, "system"))
        secrets = tuple(getattr(getattr(self, "real", None), name, "") for name in ("api_key", "api_secret", "trading_token"))
        now = time.time()
        for (origin, key), row in observations.items():
            episode = str(row["episode"])
            token = origin, key, episode
            if not enabled and not getattr(self.settings, "telegram_replay_missed", False):
                suppressed.add(token)
            if token in suppressed or not enabled or service is None:
                continue
            base = f"ohlc|{origin}|{key}|{episode}"
            pending = bool(row.get("pending"))
            missing = health.get("ohlc_data_missing") or []
            critical = phase in {"ATO", "OPEN", "CONTINUOUS", "ATC"} and row.get("symbol") in missing
            # A failed history request must not delay an already observed loss of live trading prices.
            relevant = status.get("active_symbols", []) if row.get("symbol") == "VNINDEX" else [row.get("symbol")]
            if phase in {"ATO", "OPEN", "CONTINUOUS", "ATC"}:
                for symbol in relevant:
                    tick = (status.get("ticks") or {}).get(symbol)
                    if (tick is not None and not quote_is_fresh(tick, symbol, now=now)
                            or row.get("resolution") == "QUOTE" and tick is None and symbol in status.get("active_symbols", [])):
                        critical = True
            if pending:
                transient = row.get("status") in {0, 429, 500, 502, 503, 504}
                if transient and not critical and now - _number(row.get("first_error_at")) < OHLC_ALERT_SECONDS:
                    continue
                label = "MẤT DỮ LIỆU GIAO DỊCH · " if critical else ""
                code = f"HTTP {row['status']}" if row.get("status") else "MẠNG/TIMEOUT"
                summary = (f"{label}DNSE API {code} · {row.get('endpoint', 'GET /price/ohlc')} · {row.get('symbol', '')} {row.get('resolution', '')}"
                           f" · {origin}\nChi tiết: {safe_detail(row.get('error'), secrets=secrets)}")
                severity, event = "ERROR", "failure"
            else:
                failure_key = f"TELEGRAM|{base}|failure|SYSTEM".upper()
                destination = str(getattr(service, "chat_id", getattr(self.settings, "telegram_chat_id", "")))
                if not self.rule_state.telegram_notice_delivered(failure_key, episode, destination=destination):
                    continue
                source = "giá" if row.get("resolution") == "QUOTE" else "nến"
                summary = (f"DNSE API {source} {row.get('symbol', '')} {row.get('resolution', '')} đã trả HTTP {row.get('status', 200)}"
                           f" · {origin} · {row.get('endpoint', 'GET /price/ohlc')}")
                severity, event = "RECOVERED", "recovered"
            DashboardActionsMixin._queue_telegram_notice(
                self, service, "system", f"{base}|{event}", "SYSTEM", episode,
                {"notice_kind": "OHLC_HEALTH", "summary": summary, "severity": severity,
                 "execution_mode": mode, "origin": origin, "ohlc_key": key, "episode": episode,
                 "observed_at": row.get("first_error_at", now) if pending else row.get("recovered_at", now)},
            )

    def _record_failed_buy_execution(
        self,
        execution_mode: str,
        intent: OrderIntent,
        broker_result: Any,
    ) -> None:
        if intent.side != "BUY" or intent.source != "BOT":
            return
        status = str(getattr(broker_result, "status", "") or "").upper()
        ok = bool(getattr(broker_result, "ok", False))
        if status in {"EXPIRED", "CANCELLED"}:
            return  # Normal order lifecycle is reported in LỆNH & KẾT QUẢ.
        if ok and status not in {"REJECTED", "FAILED", "EXPIRED"}:
            return
        reason = {
            "REJECTED": "BROKER_REJECTED",
            "FAILED": "BROKER_FAILED",
            "EXPIRED": "BUY_WINDOW_EXPIRED",
        }.get(status, "BROKER_FAILED")
        trades = getattr(self, "trade_state", None)
        cycle = trades.get(intent.trade_id) if trades else None
        if not cycle or cycle.open_quantity <= 0:
            self.rule_state.discard_telegram_signal(intent.symbol, intent.execution_mode, signal_id=intent.trade_id)
        decision = StrategyDecision(
            "WAIT", intent.symbol, reason, signal="BUY",
            details={
                "candle_key": intent.candle_key,
                "signal_cycle": intent.candle_key,
                "execution_failure": True,
            },
        )
        mode = str(execution_mode or intent.execution_mode).upper()
        positions = self.snapshots.get(mode, ({}, [], []))[1]
        allocator = BuySlotAllocator.from_runtime(
            int((self.settings.rule_parameters or {}).get("max_positions", 5) or 5),
            positions,
            self.queue.list_all(),
            mode,
            bot_symbols=self._slot_sources(mode, positions)[0],
            priority_symbols=config.trading_priority_symbols(self.settings),
        )
        tick = self._shared_tick(intent.symbol) or {}
        self._record_signal_decision(decision, tick, mode, allocator)
        # Technical BUY alerts deliberately ignore execution outcomes. Keep
        # rejected/failed BUYs visible through the dedicated system category.
        DashboardActionsMixin._notify_system_event(
            self,
            "ORDER_FAILURE",
            DashboardActionsMixin._broker_failure_summary(self, mode, intent, broker_result),
            mode,
            occurrence=f"{intent.id}|{status or 'FAILED'}",
        )

    def _broker_failure_summary(self, mode: str, intent: OrderIntent, result: Any) -> str:
        broker = getattr(self, "real", None)
        secrets = tuple(getattr(broker, name, "") for name in ("api_key", "api_secret", "trading_token"))
        status = str(getattr(result, "status", "") or "FAILED").upper()
        cause = safe_detail(
            getattr(result, "error", "") or getattr(result, "message", ""), secrets=secrets,
        )
        return f"{mode} {intent.side} {intent.symbol}: {status}" + (f" · {cause}" if cause else " · Broker không trả chi tiết lỗi")

    def _process_orders(self) -> None:
        if not self.running:
            return
        if self._order_worker_busy:
            self.after(500, self._process_orders)
            return
        self._order_worker_busy = True
        phase = self._current_market_phase()
        runtime_status = self.bridge.read_status()
        symbol_phases = dict(runtime_status.get("symbol_phases") or {})
        reference_params = dict(self.settings.rule_parameters)

        def phase_for(symbol: str) -> str:
            return str(symbol_phases.get(str(symbol).upper(), "UNKNOWN_EXCHANGE") or "UNKNOWN_EXCHANGE")

        def work() -> list[tuple[str, OrderIntent, Any]]:
            self.execution.reconcile_working("REAL")
            self.execution.reconcile_working("PAPER")
            from ..trading.buy_watch_preview import update_reference_previews
            update_reference_previews(self.queue, runtime_status, reference_params)
            completed: list[tuple[str, OrderIntent, Any]] = []
            runtime = self.bridge.read_config()
            for selected_mode in ("PAPER", "REAL"):
                entry_pause = self.rule_state.entry_pause(selected_mode)
                for intent, result in self.execution.process_due(
                    phase=phase,
                    execution_mode=selected_mode,
                    phase_provider=phase_for,
                    allow_bot_orders=bool(runtime.bot_enabled),
                    allow_bot_buys=(
                        bool(runtime.bot_enabled)
                        and not bool(entry_pause.get("active", False))
                    ),
                ):
                    completed.append((selected_mode, intent, result))
            return completed

        future = self._io_executor.submit(work)

        def completed(result: Any) -> None:
            try:
                rows = result.result()
                error = ""
            except Exception as exc:
                rows = []
                error = error_summary(exc, secrets=tuple(getattr(self.real, name, "") for name in (
                    "api_key", "api_secret", "trading_token",
                )))

            def apply() -> None:
                self._order_worker_busy = False
                if not self.running:
                    return
                if error:
                    self.logger.error("Execution worker failed: %s", error)
                    DashboardActionsMixin._notify_system_event(
                        self,
                        "EXECUTION_WORKER",
                        f"Luồng xử lý lệnh: {error}",
                        str(self.mode.get() or "").upper(),
                    )
                for selected_mode, intent, broker_result in rows:
                    self._record_failed_buy_execution(
                        selected_mode, intent, broker_result,
                    )
                    broker_status = str(getattr(broker_result, "status", "") or "").upper()
                    broker_ok = bool(getattr(broker_result, "ok", False))
                    if intent.side != "BUY" and (
                        (not broker_ok and broker_status not in {"EXPIRED", "CANCELLED"})
                        or broker_status in {"REJECTED", "FAILED"}
                    ):
                        DashboardActionsMixin._notify_system_event(
                            self,
                            "ORDER_FAILURE",
                            DashboardActionsMixin._broker_failure_summary(self, selected_mode, intent, broker_result),
                            selected_mode,
                            occurrence=f"{intent.id}|{broker_status or 'FAILED'}",
                        )
                self._refresh_local()
                self.after(1000, self._process_orders)

            self._post_ui(apply)

        future.add_done_callback(completed)

    def _refresh_account_now(self) -> None:
        """Read the broker now; this action never resets PNL or trading state."""
        self._last_real_snapshot_attempt = None
        self._refresh_snapshots(force=True)

    def _refresh_snapshots(self, *, force: bool = False) -> None:
        if not self.running:
            return
        if self._snapshot_busy:
            self.after(1000, (lambda: self._refresh_snapshots(force=True)) if force else self._refresh_snapshots)
            return
        self._snapshot_busy = True
        status = self.bridge.read_status() if hasattr(self, "bridge") else {}
        # Capture Tk state on the UI thread, never read a StringVar in the worker.
        self._close_price_selected_symbol = self.symbol.get().strip().upper() if hasattr(self, "symbol") else ""
        orders = self.queue.list_all() if hasattr(self, "queue") else None
        poll_seconds = account_poll_interval(
            str(status.get("market_status", "UNKNOWN")), orders,
            symbol_phases=status.get("symbol_phases"),
        )
        fault = (getattr(self, "_account_snapshot_faults", {}) or {}).get("REAL") or {}
        if fault.get("stage") in {"RECONCILE", "WORKER"}:
            poll_seconds = FAST_POLL_SECONDS
        configure_polling = getattr(self.real, "set_account_poll_interval", None)
        if callable(configure_polling):
            configure_polling(poll_seconds)

        def work() -> tuple[
            dict[str, tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]],
            list[dict[str, Any]],
            dict[str, tuple[Exception, str]],
            dict[str, tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]],
            dict[str, dict[str, Any]],
        ]:
            values = {}
            display_values = {}
            close_quotes: dict[str, dict[str, Any]] = {}
            errors: dict[str, tuple[Exception, str]] = {}
            try:
                values["PAPER"] = self.execution.account_snapshot("PAPER")
            except Exception as exc:
                errors["PAPER"] = (exc, "ACCOUNT_SNAPSHOT")
            external_sells: list[dict[str, Any]] = []
            if self.real.configured() and not config.VIKING_MODE:
                now = time.time()
                previous_attempt = getattr(self, "_last_real_snapshot_attempt", None)
                full_due = force or previous_attempt is None or now - previous_attempt >= poll_seconds
                if full_due:
                    self._last_real_snapshot_attempt = now
                    self._last_real_display_attempt = now
                    stage = "ACCOUNT_SNAPSHOT"
                    try:
                        snapshot = self.execution.account_snapshot("REAL", force=True) if force else self.execution.account_snapshot("REAL")
                        stage = "RECONCILE"
                        external_sells = self.execution.reconcile_external_sells(snapshot[1], snapshot[2])
                        values["REAL"] = snapshot
                    except Exception as exc:
                        errors["REAL"] = (exc, stage)
                        if (stage == "ACCOUNT_SNAPSHOT" and isinstance(exc, BrokerSnapshotError)
                                and exc.endpoint == "GET /accounts/*/orders"):
                            try:
                                # Balance/positions were already read successfully before
                                # orders failed. Reuse the client cache for display only;
                                # skip reconciliation and leave the trading snapshot alone.
                                display_values["REAL"] = (
                                    self.real.get_balance() or {}, self.real.get_positions(), [],
                                )
                                errors["REAL"] = (exc, "ORDERS_SNAPSHOT")
                            except Exception as read_error:
                                errors["REAL"] = (read_error, "ACCOUNT_SNAPSHOT")
                elif (str(status.get("market_status", "")).upper() == "CLOSED"
                      and now - getattr(self, "_last_real_display_attempt", 0.0) >= 60):
                    self._last_real_display_attempt = now
                    if callable(getattr(self.real, "get_balance", None)) and callable(getattr(self.real, "get_positions", None)):
                        try:
                            prior_orders = displayed_account_snapshot(self, "REAL")[2]
                            display_values["REAL"] = (
                                self.real.get_balance(force=True) or {},
                                self.real.get_positions(force=True), prior_orders,
                            )
                        except Exception as exc:
                            if not fault:
                                errors["REAL"] = (exc, "NAV_DISPLAY")
                # A saved pre-auction match is not proof of the final close.
                # Read daily closes for both books and the selected ticker,
                # independently of REAL positions/orders or their poll result.
                get_ohlc = getattr(self.real, "get_ohlc", None)
                if callable(get_ohlc):
                    shown = {**getattr(self, "snapshots", {}), **values, **display_values}
                    symbols = {str(row.get("symbol", "")).upper()
                               for snapshot in shown.values() for row in snapshot[1]
                               if isinstance(row, dict) and position_quantity(row) > 0}
                    selected_symbol = getattr(self, "_close_price_selected_symbol", "")
                    symbols.add(selected_symbol)
                    retry = getattr(self, "_close_price_retry_at", {})
                    self._close_price_retry_at = retry
                    for symbol in sorted(symbols - {""}):
                        phase = str((status.get("symbol_phases") or {}).get(symbol)
                                    or status.get("market_status", "")).upper()
                        if (phase not in {"CLOSED", "WEEKEND", "HOLIDAY", "ATO", "ATC", "OPEN", "CONTINUOUS", "LUNCH", "BREAK"}
                                or now < retry.get(symbol, 0)):
                            continue
                        if phase not in {"CLOSED", "WEEKEND", "HOLIDAY"} and market_display_quote(self, symbol, status, now=now):
                            continue
                        retry[symbol] = now + 60
                        try:
                            data = get_ohlc(symbol, "1D", int(now - 30 * 86400), int(now))
                            exchange = normalize_exchange((status.get("symbol_exchanges") or {}).get(symbol)
                                                         or getattr(self.settings, "symbol_exchanges", {}).get(symbol, "")) or "HOSE"
                            quote = close_quote_from_ohlc(symbol, data, now=now, exchange=exchange,
                                                          holidays=getattr(self.settings, "trading_holidays", ()))
                            if quote:
                                close_quotes[symbol] = quote
                        except Exception as exc:
                            self.logger.debug("DNSE close price unavailable for %s: %s", symbol, type(exc).__name__)
            # A failed REAL refresh/reconciliation must not throw away PAPER's
            # successful balance (and vice versa). Failed books keep their
            # previous snapshot; we never fabricate a zero balance.
            return values, external_sells, errors, display_values, close_quotes

        future = self._io_executor.submit(work)

        def completed(result: Any) -> None:
            try:
                values, external_sells, errors, display_values, close_quotes = result.result()
            except Exception as exc:
                values = {}
                external_sells = []
                errors = {"": (exc, "WORKER")}
                display_values = {}
                close_quotes = {}

            def apply() -> None:
                self._snapshot_busy = False
                if not self.running:
                    return
                faults = getattr(self, "_account_snapshot_faults", {})
                self._account_snapshot_faults = faults
                last_good = getattr(self, "_account_snapshot_last_good", {})
                self._account_snapshot_last_good = last_good
                now = time.time()
                for book in values:
                    last_good[book] = now
                    if faults.pop(book, None) is not None:
                        self.logger.info("[%s] Account refresh recovered", book)
                        log = getattr(self, "_log", None)
                        if callable(log):
                            log(f"[{book}] Đã đồng bộ lại tiền/vị thế/lệnh.", "bot")
                for book in display_values:
                    if (faults.get(book) or {}).get("stage") == "NAV_DISPLAY":
                        faults.pop(book, None)
                secrets = tuple(getattr(self.real, key, "") for key in ("api_key", "api_secret", "trading_token"))
                for failed_book, (error, stage) in errors.items():
                    failed_book = failed_book or str(self.mode.get() or "").upper()
                    detail = error_summary(error, secrets=secrets)
                    previous = faults.get(failed_book) or {}
                    idle = failed_book == "REAL" and stage in {"ACCOUNT_SNAPSHOT", "ORDERS_SNAPSHOT", "NAV_DISPLAY"} and poll_seconds == IDLE_POLL_SECONDS
                    order_pause = bool(
                        idle and stage == "ORDERS_SNAPSHOT" and isinstance(error, BrokerSnapshotError)
                        and end_of_day_order_pause(
                            {"endpoint": error.endpoint, "status": error.status, "detail": error.detail},
                            str(status.get("market_status", "")),
                        )
                    )
                    faults[failed_book] = {
                        "since": previous.get("since", now), "detail": detail, "stage": stage,
                        "last_success_at": last_good.get(failed_book, 0.0),
                    }
                    step = ("đọc danh sách lệnh (tiền/cổ đã đọc được)" if stage == "ORDERS_SNAPSHOT" else
                            "đối soát giao dịch ngoài app" if stage == "RECONCILE" else
                            "đọc tiền/vị thế/lệnh" if stage == "ACCOUNT_SNAPSHOT" else "luồng đồng bộ tài khoản")
                    summary = (
                        "DNSE đang xử lý cuối ngày; tạm chưa đọc được danh sách lệnh (HTTP 400). "
                        "Tiền/cổ đã đọc được; đối soát lệnh chờ API hoạt động lại."
                        if order_pause else f"Lỗi {step}: {detail}"
                    )
                    if detail != previous.get("detail"):
                        if order_pause:
                            self.logger.info("[%s] End-of-day order read paused: %s", failed_book, detail)
                        else:
                            self.logger.warning("[%s] Account refresh failed: %s", failed_book, summary)
                        log = getattr(self, "_log", None)
                        if callable(log):
                            log(f"[{failed_book}] {summary}", "bot")
                    if order_pause:
                        continue
                    if idle and now - faults[failed_book]["since"] < IDLE_ALERT_SECONDS:
                        continue  # Transient idle errors stay visible in logs, not Telegram.
                    if failed_book == "REAL" and stage == "ACCOUNT_SNAPSHOT":
                        summary = snapshot_failure_summary(
                            {"error": detail, "last_success_at": last_good.get(failed_book, 0.0)},
                            poll_seconds, secrets=secrets,
                        )
                    DashboardActionsMixin._notify_system_event(
                        self,
                        "ACCOUNT_REFRESH",
                        summary,
                        failed_book,
                        severity="WARNING" if idle else "ERROR",
                    )
                self.snapshots.update(values)
                account_display = getattr(self, "_account_display_snapshots", {})
                self._account_display_snapshots = account_display
                account_display.update(values)
                account_display.update(display_values)
                if close_quotes:
                    stored_close = getattr(self, "_account_close_quotes", {})
                    self._account_close_quotes = {**stored_close, **close_quotes}
                    self._update_order_preview()
                if "PAPER" in values:
                    self.histories["PAPER"] = list(values["PAPER"][2])
                warning_keys = getattr(self, "_external_reconcile_warning_keys", set())
                # A skipped/throttled REAL poll is not evidence of recovery.
                active_warning_keys: set[str] = set() if "REAL" in values else set(warning_keys)
                for item in external_sells:
                    key = f"{item.get('symbol', '')}|{item.get('trade_id', '')}|{item.get('quantity', 0)}|{item.get('reason', '')}"
                    if item.get("status") == "RECONCILE_REQUIRED":
                        active_warning_keys.add(key)
                        if key not in warning_keys:
                            self._log(
                                f"[DNSE] {item.get('symbol', '')} cần đối soát Deal ngoài app: "
                                f"{item.get('reason', '')}",
                                "bot",
                            )
                    elif item.get("status") == "RECONCILED":
                        self._log(
                            f"[DNSE] Đã đồng bộ giao dịch ngoài app {item.get('symbol', '')} "
                            f"{int(item.get('quantity', 0) or 0)} CP; còn "
                            f"{int(item.get('remaining_quantity', 0) or 0)} CP.",
                            "bot",
                        )
                self._external_reconcile_warning_keys = active_warning_keys
                self._refresh_local()

            self._post_ui(apply)

        future.add_done_callback(completed)
        if not force:
            self.after(5000, self._refresh_snapshots)

    def _refresh_local(self) -> None:
        if not self.running:
            return
        self._paint_account()
        self._render_tables()
        popup = getattr(self, "_advanced_popup", None)
        if popup and popup.top.winfo_exists() and popup.top.winfo_viewable() and popup.tabs.get() == "MÃ CK":
            popup._refresh_priority_summary()

    def _account_realized_result(self, summary: dict, cycles: list):
        """Project the account's sold-share PnL in the existing I/O worker."""
        mode = self.mode.get()
        reader = getattr(getattr(self, "daily_fees", None), "history", None)
        executor, post_ui = getattr(self, "_io_executor", None), getattr(self, "_post_ui", None)
        if reader is None or executor is None or not callable(post_ui) or "display_start" not in summary:
            return None, False
        queue = getattr(self, "queue", None)
        items = list(queue.list_all()) if queue else []
        scope = (getattr(self, "account_id", ""), mode, summary["display_start"], summary.get("display_day"))
        item_keys = []
        for item in items:
            row = item.to_dict()
            # Hypothetical reference quotes/dismissal do not alter accounted fills or fees.
            row["details"] = {name: value for name, value in row["details"].items() if name != "buy_watch"}
            item_keys.append(row)
        key = repr((scope,
                    [cycle.to_dict() for cycle in cycles], item_keys,
                    getattr(self, '_statement_revision', 0)))
        self._account_pnl_requested_key = key
        cached = getattr(self, "_account_pnl_value", None) if getattr(self, "_account_pnl_value_scope", None) == scope else None
        now = time.monotonic()
        if getattr(self, "_account_pnl_busy", False) or (
                getattr(self, "_account_pnl_job_key", None) == key and now - getattr(self, "_account_pnl_started", 0) < 5):
            return cached, getattr(self, "_account_pnl_busy", False)
        self._account_pnl_busy = True
        self._account_pnl_job_key, self._account_pnl_started = key, now
        parents, items = deepcopy(cycles), deepcopy(items)
        broker = deepcopy([*displayed_account_snapshot(self, mode)[2],
            *(getattr(self, "histories", {}).get(mode) or []),
            *(getattr(self, "_running_pnl_broker", []) if mode == "REAL" else [])])
        real = getattr(self, "real", None)
        loader = getattr(real, "get_order_history_with_costs", None) or getattr(real, "get_order_history", None)
        can_load = mode == "REAL" and callable(loader) and now - getattr(self, "_running_pnl_history_attempt", -60) >= 60
        start, end = summary["display_start"], summary["display_end"]

        def work():
            from .sell_pnl import realized_account_pnl
            from .daily_costs import accounted_order_rows
            journal = reader.read_all()
            rows = [*accounted_order_rows(items, mode), *broker]
            if mode == 'REAL':
                from .statement_import import statement_broker_rows
                rows = statement_broker_rows(self, journal, rows, parents, items)
            value = realized_account_pnl(journal, rows, parents, items, mode, start, end)
            extra = None
            if (can_load and (value["pending"] or value["missing"])
                    and time.monotonic() - getattr(self, "_running_pnl_history_attempt", -60) >= 60):
                self._running_pnl_history_attempt = time.monotonic()
                stamps = [cycle.opened_at for cycle in parents if cycle.execution_mode == mode and cycle.opened_at > 0]
                stamps += [history_datetime(row.get("timestamp")).replace(tzinfo=VN_TZ).timestamp()
                           for row in journal if str(row.get("execution_mode", "")).upper() == mode
                           and history_datetime(row.get("timestamp")) != datetime.min]
                first = min(stamps, default=start if start > 0 else end)
                try:
                    extra = list(loader(datetime.fromtimestamp(first, VN_TZ).date().isoformat(),
                                        datetime.fromtimestamp(end, VN_TZ).date().isoformat()) or [])
                    combined = statement_broker_rows(self, journal, [*rows, *extra], parents, items)
                    value = realized_account_pnl(journal, combined, parents, items, mode, start, end)
                    rows = combined
                except Exception:
                    pass
            from .daily_costs import day_costs
            costs = day_costs(journal, rows, mode, fee_rates=getattr(self, '_fee_rates', {}))
            return value, extra, costs

        def completed(future):
            try:
                value, extra, costs = future.result()
            except Exception:
                value, extra, costs = None, None, None
            def apply():
                self._account_pnl_busy = False
                self._account_pnl_started = time.monotonic()
                if not getattr(self, "running", True) or self._account_pnl_requested_key != key:
                    return
                self._account_pnl_refresh_failed = value is None or costs is None
                if value is not None:
                    self._account_pnl_value, self._account_pnl_value_key = value, key
                    self._account_pnl_value_scope = scope
                if costs is not None:
                    self._day_cost_value = costs
                    self._day_cost_value_key = key
                    self._day_cost_value_scope = (scope[0], mode, costs.get("day"))
                if extra:
                    self._running_pnl_broker = extra
                self._paint_account()
            post_ui(apply)
        try:
            executor.submit(work).add_done_callback(completed)
        except RuntimeError:
            self._account_pnl_busy = False
            return cached, False
        return cached, True

    def _paint_account(self, *, status: dict[str, Any] | None = None) -> None:
        mode = self.mode.get()
        balance, positions, _orders = displayed_account_snapshot(self, mode)
        bridge = getattr(self, "bridge", None)
        status = status if status is not None else bridge.read_status() if bridge else {}
        quotes = account_valuation_quotes(status, getattr(self, "_account_close_quotes", {}))
        money = account_money(balance, positions, quotes)
        display = guarded_nav_display(self, mode, balance, positions, money)
        fault = getattr(self, "_account_snapshot_faults", {}).get(mode) or {}
        old_money = bool(fault and fault.get("stage") != "ORDERS_SNAPSHOT")
        self.lbl_equity.configure(
            text=f"{display['value']:,.0f} ₫" if display["value"] is not None else
                 "CHỜ NAV" if display["warning"] else "CHỜ TÀI KHOẢN",
            text_color=COL_GREEN if display["value"] is not None and not old_money and not display["warning"] else COL_WARN,
        )
        fit_label_text(self.lbl_equity, base_font=("Segoe UI", 30, "bold"), minimum_size=14)
        title = getattr(self, "lbl_equity_title", None)
        if title is not None:
            title.configure(text=("NAV CŨ · API TIỀN 0" if display["value"] is not None else "CHỜ NAV · API TIỀN 0")
                            if display["warning"] else "TỔNG TÀI SẢN / NAV" if money["kind"] == "NAV" else
                            "NAV ƯỚC TÍNH · API" if money["kind"] == "ESTIMATED_NAV" else
                            "TIỀN KHẢ DỤNG · DNSE" if mode == "REAL" else "TIỀN KHẢ DỤNG")
        stats_mode = str(getattr(self.settings, "daily_stats_mode", "DAILY") or "DAILY").upper()
        summary_provider = getattr(self.daily_fees, "display_summary", self.daily_fees.summary)
        cycles = self.trade_state.list_cycles()
        self._account_trade_cycles = tuple(cycles)
        summary = summary_provider(
            mode,
            cycles,
            daily=stats_mode == "DAILY",
            reset_time=getattr(self.settings, "daily_stats_reset_time", "15:00"),
        )
        if bool(summary.get("rolled_over", False)):
            cleared = self._clear_rule_cooldowns(mode)
            self._log(
                f"[{mode}] Đã chốt thống kê ngày và mở kỳ mới; "
                f"đã clear {cleared} rule cooldown.",
            )
        realized, loading_pnl = DashboardActionsMixin._account_realized_result(self, summary, cycles)
        pnl = realized.get("amount") if realized is not None else None
        fees = float(summary.get("fees", 0.0) or 0.0)
        period = "NGÀY" if stats_mode == "DAILY" else "KỲ"
        self._last_daily_stats_summary = {**summary, "mode": mode, "period": period, "realized_pnl": realized,
            "accounting_refresh": loading_pnl or bool(getattr(self, "_account_pnl_refresh_failed", False))}
        pnl_text = (f"PNL: {pnl:+,.0f}đ{'*' if realized['pending'] else ''}" if pnl is not None
                    else "PNL: ĐANG TÍNH" if loading_pnl else "PNL: CHƯA ĐỦ")
        pnl_color = COL_WARN if pnl is None else COL_GREEN if pnl >= 0 else COL_RED
        pnl_display = (self.lbl_pnl, pnl_text, pnl_color)
        if pnl_display != getattr(self, "_account_pnl_label_display", None):
            self.lbl_pnl.configure(text=pnl_text, text_color=pnl_color)
            self._account_pnl_label_display = pnl_display
        pending = int(summary.get("fees_pending", 0) or 0)
        from .daily_costs import accounted_order_rows, day_costs
        history = getattr(self.daily_fees, "history", None)
        async_accounting = getattr(self, '_io_executor', None) is not None and callable(getattr(self, '_post_ui', None))
        if async_accounting:
            cost_scope = (getattr(self, "account_id", ""), mode, datetime.now(VN_TZ).date().isoformat())
            day_fees = (getattr(self, '_day_cost_value', None)
                        if getattr(self, '_day_cost_value_scope', None) == cost_scope else None)
            day_fees = day_fees or dict(amount=None, estimated=False,
                                       day=summary.get('display_day', ''), hint='Đang đối soát phí ở nền.')
        elif history is not None:
            queue = getattr(self, "queue", None)
            accounted = accounted_order_rows(queue.list_all() if queue else (), mode)
            day_fees = day_costs(history.read_all(), [*accounted, *_orders, *(getattr(self, "histories", {}).get(mode) or [])],
                                mode, fee_rates=getattr(self, "_fee_rates", {}))
        else:
            day_fees = dict(amount=fees if not pending else None, estimated=bool(pending),
                            day=summary.get("display_day", ""), hint="")
        self._last_daily_stats_summary["day_fees"] = day_fees
        amount = day_fees["amount"]
        fee_caption = ("PHÍ NGÀY: CHƯA XÁC NHẬN" if amount is None else
                       f"PHÍ NGÀY: {'~' if day_fees['estimated'] else ''}{amount:,.0f}đ")
        fee_display = (self.lbl_cash, fee_caption)
        if fee_display != getattr(self, "_account_fee_label_display", None):
            self.lbl_cash.configure(text=fee_caption, text_color=COL_WARN)
            self._account_fee_label_display = fee_display
        fit_stats = getattr(self, "_fit_account_stats", None)
        if callable(fit_stats):
            fit_stats()
        cash_text = f"{money['available']:,.0f}" if money["available"] is not None else "—"
        cash_caption = "TIỀN API 0 · CHỜ XÁC NHẬN" if display["warning"] else f"TIỀN KHẢ DỤNG {cash_text}"
        self.lbl_account.configure(text=f"ID: {self.account_id}  ·  {mode} · MÔ PHỎNG  ·  {cash_caption}")

    def _account_stats_hint(self) -> str:
        summary = getattr(self, "_last_daily_stats_summary", {})
        day_fees = summary.get("day_fees") or {}
        realized = summary.get("realized_pnl") or {}
        return (f"{summary.get('mode', '')} · Ngày thống kê: {summary.get('display_day', 'đang nạp')}.\n"
                + ("Đang cập nhật ở nền; giữ kết quả cùng kỳ gần nhất đã tính.\n"
                   if realized and summary.get("accounting_refresh") else "") +
                f"PHÍ NGÀY {day_fees.get('day', '')}: tổng phí mua/bán và thuế của phần khớp hôm nay.\n"
                f"Phí/thuế hôm nay đã xác nhận: {day_fees.get('confirmed', 0):,.0f}đ.\n"
                "~ = tạm tính, chưa xác nhận đủ phí thực thu: dùng giá/khối lượng đã khớp và phí suất cache; "
                "chưa có phí suất cache thì dùng phí suất mặc định mô phỏng. Không ghi ước tính vào sổ/NAV.\n"
                f"{day_fees.get('hint', '')}\n"
                f"Kỳ PNL: {summary.get('period', 'NGÀY')}.\n"
                "PNL cộng phần SELL đã khớp trong kỳ, kể cả vị thế vẫn còn cổ; "
                "cùng phân bổ giá vốn với dòng 1.1 và LỊCH SỬ, không cộng lại tổng vị thế khi đóng hết.\n"
                "* = TRƯỚC PHÍ, chờ xác nhận đủ chi phí; không có * = SAU PHÍ. "
                "CHƯA ĐỦ là thiếu bằng chứng, không phải lãi/lỗ bằng 0.\n"
                f"{realized.get('hint', '')}\n"
                f"Phí/thuế đã ghi trong kỳ: {_compact_vnd(summary.get('fees', 0))}; "
                f"Lệnh khớp thiếu phí/thuế trong kỳ: {summary.get('fees_pending', 0)}, từ kỳ trước: {summary.get('fees_pending_older', 0)}.\n"
                "Thiếu phí không có nghĩa chưa khớp. Số đã ghi ở trên chưa phải tổng phí khi còn lệnh thiếu.\n"
                "0 trong kỳ không có nghĩa phí toàn vị thế bằng 0. Phí ~ là ước tính, chưa cộng vào phí đã ghi.\n"
                "NAV lấy API hoặc tiền + định giá cổ đang giữ; không trừ lại phí đã nằm trong số dư API.\n"
                "Chốt ngày theo giờ đặt; giữ kết quả đến 09:00 sáng hôm sau.")

    def _account_money_hint(self) -> str:
        mode = self.mode.get()
        balance, positions, _orders = displayed_account_snapshot(self, mode)
        bridge = getattr(self, "bridge", None)
        status = bridge.read_status() if bridge else {}
        quotes = account_valuation_quotes(status, getattr(self, "_account_close_quotes", {}))
        money = account_money(balance, positions, quotes)
        display = guarded_nav_display(self, mode, balance, positions, money)
        text = account_money_hint(money)
        if display["warning"]:
            at = datetime.fromtimestamp(display["cached_at"], VN_TZ)
            text = ("CẢNH BÁO: tiền API đột ngột về 0; chưa xác nhận số dư thực tế.\n"
                    f"NAV đọc gần nhất: {display['cached_value']:,.0f}đ · {at:%d/%m %H:%M:%S}.\n"
                    + ("Số lớn đang giữ NAV cũ để tham khảo, không phải NAV vừa xác nhận.\n" if display["value"] is not None else
                       "NAV cũ quá 5 phút; tạm ẩn số lớn và chờ dữ liệu mới.\n")
                    + "Tiền/NAV cũ không được dùng cấp vốn BUY.\n\nDỮ LIỆU API HIỆN TẠI:\n" + text)
        fault = getattr(self, "_account_snapshot_faults", {}).get(mode) or {}
        if fault.get("stage") == "ORDERS_SNAPSHOT":
            text += "\nTiền/cổ đã đọc được; danh sách lệnh chưa đọc được, chưa hoàn tất đối soát."
        elif fault:
            text += "\nĐồng bộ đang lỗi; dữ liệu đang hiển thị là lần đọc trước đó."
        return text

    def _reset_daily_stats(self) -> None:
        mode = self.mode.get()
        if not messagebox.askyesno(
            "Reset thống kê",
            f"Reset thống kê kỳ và clear rule cooldown của {mode}?\n"
            "PHÍ NGÀY vẫn cộng chi phí của phần khớp hôm nay.\n"
            "Tiền, vị thế và lịch sử giao dịch vẫn được giữ nguyên.",
            # BLOCK is intentionally not part of clear_loss_cooldowns.
            parent=self,
        ):
            return
        stats_mode = str(getattr(self.settings, "daily_stats_mode", "DAILY") or "DAILY").upper()
        self.daily_fees.reset(
            mode,
            cycles=self.trade_state.list_cycles(),
            daily=stats_mode == "DAILY",
            reset_time=getattr(self.settings, "daily_stats_reset_time", "15:00"),
        )
        cleared = self._clear_rule_cooldowns(mode)
        self._paint_account()
        self._log(
            f"[{mode}] Đã reset PNL/phí và clear {cleared} rule cooldown; "
            "lịch sử giao dịch không bị xóa.",
        )

    def _clear_rule_cooldowns(self, mode: str) -> int:
        entry_pause = int(bool(self.rule_state.clear_operating_cooldowns(mode)))
        loss_locks = int(self.trade_state.clear_loss_cooldowns(mode))
        return entry_pause + loss_locks

    def _reset_daily_fee(self) -> None:
        """Backward-compatible route for the former fee-only action."""
        self._reset_daily_stats()
