from __future__ import annotations

import hashlib
import logging
import math
from copy import deepcopy
from datetime import datetime
import threading
from typing import Any, Callable

import requests

from ..models import OrderIntent, TradeCycle


logger = logging.getLogger("VIKING_V2.telegram")


def telegram_problem(exc: Exception) -> str:
    """Give the operator an actionable error without displaying the token URL."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    problems = {400: "Telegram từ chối yêu cầu. Kiểm tra chat ID.",
                401: "Telegram từ chối token bot.",
                403: "Bot chưa có quyền gửi vào chat này.",
                404: "Telegram không tìm thấy bot. Kiểm tra token.",
                429: "Telegram giới hạn gửi. Thử lại sau."}
    if status in problems:
        return problems[status]
    if isinstance(exc, requests.Timeout):
        return "Telegram phản hồi quá chậm. Kiểm tra hộp chat trước khi gửi lại."
    if isinstance(exc, requests.ConnectionError):
        return "Không kết nối được Telegram. Kiểm tra mạng hoặc proxy."
    return "Chưa xác nhận được tin gửi. Kiểm tra Telegram và kết nối."


class TelegramMessageUnavailable(RuntimeError):
    """The old status message was deleted or can no longer be edited."""


class TelegramClient:
    def __init__(self, token: str, session: requests.Session | None = None, timeout: float = 20.0):
        self.token = str(token or "").strip()
        self.session = session or requests.Session()
        self.timeout = float(timeout)

    def _call(self, method: str, payload: dict[str, Any]) -> Any:
        if not self.token:
            raise RuntimeError("TELEGRAM_TOKEN_MISSING")
        response = self.session.post(
            f"https://api.telegram.org/bot{self.token}/{method}",
            json=payload,
            timeout=self.timeout,
        )
        response.raise_for_status()
        data = response.json()
        if not data.get("ok"):
            raise RuntimeError(str(data.get("description") or "TELEGRAM_ERROR"))
        return data.get("result")

    def send_message(self, chat_id: str, text: str) -> Any:
        return self._call("sendMessage", {"chat_id": str(chat_id), "text": str(text)[:4096]})

    def edit_message(self, chat_id: str, message_id: int, text: str) -> Any:
        try:
            return self._call("editMessageText", {
                "chat_id": str(chat_id), "message_id": int(message_id), "text": str(text)[:4096]})
        except (requests.HTTPError, RuntimeError) as exc:
            description = str(exc)
            response = getattr(exc, "response", None)
            if response is not None:
                try:
                    description = str(response.json().get("description", ""))
                except (ValueError, AttributeError):
                    pass
            description = description.lower()
            if "message is not modified" in description:
                return {"message_id": int(message_id)}
            if any(value in description for value in (
                    "message to edit not found", "message can't be edited", "message_id_invalid")):
                raise TelegramMessageUnavailable("TELEGRAM_STATUS_MESSAGE_UNAVAILABLE") from None
            raise

    def safe_error(self, error: object) -> str:
        """Never expose the bot token through requests' URL-rich errors."""
        message = str(error or "TELEGRAM_ERROR")
        return message.replace(self.token, "<REDACTED>") if self.token else message


class SignalTelegramService:
    """Outbound-only notifications for BUY and its matching fully closed trade."""

    def __init__(
        self,
        client: TelegramClient,
        *,
        chat_id: str,
        buy_batch_minutes: float = 0.0,
        delivery_allowed: Callable[[], bool] | None = None,
    ):
        self.client = client
        self.chat_id = str(chat_id or "").strip()
        self.transport_key = hashlib.sha256(str(getattr(client, "token", "")).encode()).hexdigest()
        self._delivery_allowed = delivery_allowed or (lambda: True)
        self._active = True
        self.buy_batch_seconds = max(0.0, float(buy_batch_minutes or 0.0) * 60.0)
        self._buy_lock = threading.RLock()
        self._pending_buys: dict[str, dict[str, Any]] = {}
        self._buy_timer: threading.Timer | None = None
        self._buy_window_started: datetime | None = None
        self._buy_generation = 0
        self._progressed_buys: dict[tuple[str, str], None] = {}

    def configure_buy_delivery(self, *, buy_batch_minutes: float) -> None:
        """Keep queued notices when switching delivery; never block the UI on I/O."""
        seconds = max(0.0, float(buy_batch_minutes or 0.0) * 60.0)
        with self._buy_lock:
            if seconds == self.buy_batch_seconds:
                return
            self.buy_batch_seconds = seconds
            if self._buy_timer is not None:
                self._buy_timer.cancel()
                self._buy_timer = None
            if self._pending_buys:
                elapsed = (
                    (datetime.now() - self._buy_window_started).total_seconds()
                    if self._buy_window_started else 0.0
                )
                # A zero-delay timer flushes already queued notices in its worker.
                self._buy_timer = threading.Timer(max(0.0, seconds - elapsed), self.flush_buys)
                self._buy_timer.daemon = True
                self._buy_timer.start()

    @staticmethod
    def _price(value: float) -> str:
        return f"{float(value or 0.0) * 1000:,.0f}đ"

    @staticmethod
    def _money(value: float) -> str:
        return f"{float(value or 0.0):+,.0f}đ"

    @staticmethod
    def _protection_entry(peak_price: float, mfe_pct: float, entry_price: float = 0.0) -> float:
        """Use the original notice's cost basis, including old durable payloads."""
        if math.isfinite(entry_price) and entry_price > 0:
            return entry_price
        if math.isfinite(peak_price) and peak_price > 0 and math.isfinite(mfe_pct) and mfe_pct > -100:
            return peak_price / (1 + mfe_pct / 100)
        return 0.0


    @staticmethod
    def _order_status(value: str) -> str:
        return {"PENDING": "CHỜ GỬI", "SENDING": "ĐANG GỬI", "WORKING": "CHỜ KHỚP",
                "PARTIAL": "KHỚP MỘT PHẦN", "FILLED": "KHỚP ĐỦ", "PAUSED": "TẠM DỪNG",
                "WAITING_TOKEN": "CHỜ OTP", "WAITING_SETTLEMENT": "CHỜ CỔ VỀ",
                "UNKNOWN": "CHỜ ĐỐI SOÁT", "CANCELLED": "ĐÃ HỦY", "REJECTED": "BỊ TỪ CHỐI",
                "CANCEL_PENDING": "CHỜ XÁC NHẬN HỦY", "REPLACE_PENDING": "CHỜ XÁC NHẬN SỬA",
                "EXPIRED": "HẾT HIỆU LỰC", "FAILED": "THẤT BẠI"}.get(str(value).upper(), str(value))

    @staticmethod
    def _exit_reason(value: str, *, compact: bool = False) -> str:
        names = {"SELL_SIGNAL": "E", "INDICATOR_EXIT": "E", "NORMAL_PROTECTION": "PROTECT sau ARM",
                 "DYNAMIC_PROTECTION": "DYNAMIC trước ARM", "PRICE_PROTECTION": "PROTECT",
                 "STOP_LOSS": "Cắt lỗ SL", "TAKE_PROFIT": "Chốt lời TP", "MANUAL_SELL": "Bán tay"}
        if compact:
            names.update(NORMAL_PROTECTION="ARM", DYNAMIC_PROTECTION="DYNAMIC",
                         STOP_LOSS="SL", TAKE_PROFIT="TP", MANUAL_SELL="TAY")
        return " + ".join(names.get(part, part.replace("_", " ")) for part in str(value).upper().split("+"))

    @classmethod
    def _price_comparison(cls, left: float, right: float) -> str:
        # EMA is an indicator value in the app's scale, without a currency suffix.
        return cls._comparison(left, right, digits=3)

    @classmethod
    def _technical_line(cls, indicators: dict, ema_enabled: bool, rsi_enabled: bool, *, side="buy") -> str:
        parts = []
        if ema_enabled:
            try:
                fast, slow = float(indicators[f"{side}_ema_fast"]), float(indicators[f"{side}_ema_slow"])
                periods = int(indicators[f"{side}_ema_fast_period"]), int(indicators[f"{side}_ema_slow_period"])
                if all(math.isfinite(value) and value > 0 for value in (fast, slow, *periods)):
                    parts.append(f"EMA{periods[0]}/{periods[1]} " + cls._price_comparison(fast, slow))
            except (KeyError, TypeError, ValueError, OverflowError):
                pass
        if rsi_enabled:
            try:
                current, previous = float(indicators["rsi"]), float(indicators["rsi_previous"])
                period = int(indicators["rsi_period"])
                if period > 0 and all(math.isfinite(value) and 0 <= value <= 100 for value in (current, previous)):
                    parts.append(f"RSI{period} " + cls._comparison(current, previous))
            except (KeyError, TypeError, ValueError, OverflowError):
                pass
        return " · ".join(parts)

    @classmethod
    def _protect_basis(cls, *, entry, peak, level, trail=0, retention=None, until=None,
                       retention_enabled=None, until_enabled=None) -> str:
        if (entry > 0 and peak > entry and retention_enabled is True and retention is not None
                and (until_enabled is False or (until is not None and (peak / entry - 1) * 100 < until))
                and abs(level - (entry + (peak - entry) * retention / 100)) <= .001):
            return f"GIỮ {retention:g}% LÃI {cls._price(level)}"
        if trail > 0 and peak > 0 and abs(level - peak * (1 - trail / 100)) <= .001:
            return f"TRAIL −{trail:.2f}% {cls._price(peak)}→{cls._price(level)}"
        return f"PROTECT {cls._price(level)}" if level > 0 else "PROTECT: THIẾU DỮ LIỆU"


    @staticmethod
    def _viking_text(text: str) -> str:
        header = "VIKING · MÔ PHỎNG | "
        return text if text.startswith(header) else header + text

    def _send(self, text: str) -> bool:
        text = self._viking_text(text)
        if not self.chat_id or not self._active or not self._delivery_allowed():
            return False
        try:
            self.client.send_message(self.chat_id, text)
            return True
        except Exception as exc:
            safe_error = getattr(self.client, "safe_error", None)
            message = safe_error(exc) if callable(safe_error) else "TELEGRAM_SEND_FAILED"
            logger.warning("Telegram trade notification failed: %s", message)
            return False


    def _send_progress(self, text: str, *, message_id: int, new_message: bool, receipt: dict) -> bool:
        text = self._viking_text(text)
        if not self.chat_id or not self._active or not self._delivery_allowed():
            return False
        try:
            edited = False
            if message_id and not new_message:
                try:
                    result = self.client.edit_message(self.chat_id, message_id, text)
                    edited = True
                except TelegramMessageUnavailable:
                    result = self.client.send_message(self.chat_id, text)
            else:
                result = self.client.send_message(self.chat_id, text)
            receipt["message_id"] = int(result.get("message_id", 0) if isinstance(result, dict)
                                        else message_id if edited else 0)
            if new_message and message_id:
                receipt.update(previous_message_id=message_id,
                    text=text.splitlines()[0] + "\nĐÃ CÓ TIN KẾT QUẢ MỚI · Xem tin bên dưới cùng mã lệnh.")
            return True
        except Exception as exc:
            safe_error = getattr(self.client, "safe_error", None)
            logger.warning("Telegram order notification failed: %s",
                           safe_error(exc) if callable(safe_error) else "TELEGRAM_SEND_FAILED")
            return False

    def update_previous_progress(self, receipt: dict) -> None:
        """Retire waiting text only after the new result is durably acknowledged."""
        if (not receipt.get("previous_message_id") or not self._active
                or not self._delivery_allowed()):
            return
        try:
            self.client.edit_message(self.chat_id, receipt["previous_message_id"], self._viking_text(receipt["text"]))
        except Exception:
            logger.warning("Telegram previous status message could not be updated")

    def notify_buy_progress(self, intent: OrderIntent, *, observed_at: float | None = None,
                            message_id: int = 0, new_message: bool = False, receipt: dict | None = None,
                            sale_financial: dict | None = None, waiting_reason: str = "") -> bool:
        from ..services.position_notifications import order_fill_price
        status = "ĐÃ GỬI · CHỜ KHỚP" if intent.status == "WORKING" else "CHỜ MUA NỐT PHẦN DƯ" if intent.status == "WAITING_REMAINDER" else self._order_status(intent.status)
        kind = " · MUA NỐT" if intent.details.get("buy_remainder") else ""
        authorization = intent.details.get("operator_armed_buy")
        if authorization:
            kind += " · BẬT TAY"
        icon = "🟢" if intent.side == "BUY" and intent.status not in {"FAILED", "REJECTED", "CANCELLED", "UNKNOWN"} else "🔴"
        fill = order_fill_price(intent)
        if fill is None and intent.filled_quantity and intent.status != "UNKNOWN":
            fill = (sale_financial or {}).get("fill_price")
        parts = []
        if intent.order_type == "LO" and intent.limit_price > 0:
            parts.append(f"LO {self._price(intent.limit_price)}")
        else:
            parts.append(str(intent.details.get("broker_order_type") or intent.order_type))
            signal = float(intent.details.get("signal_price", 0) or 0)
            if fill is None:
                parts.append(f"Giá tín hiệu {self._price(signal)}" if signal > 0 else "Giá tín hiệu: CHƯA LƯU")
            remainder = float(intent.details.get("remainder_limit_price", 0) or 0)
            if remainder > 0 and intent.remaining_quantity:
                parts.append(f"LO DƯ {self._price(remainder)}")
        if intent.status == "UNKNOWN":
            parts.append(f"KHỚP ≥{intent.filled_quantity:,} CP · CHỜ ĐỐI SOÁT" if intent.filled_quantity else "KHỚP: CHƯA XÁC NHẬN")
        else:
            parts.append(f"KHỚP {intent.filled_quantity:,}/{intent.quantity:,} CP" + (f" @{self._price(fill)}" if fill is not None else " · GIÁ CHỜ ĐỐI SOÁT" if intent.filled_quantity else ""))
        if intent.side == "SELL":
            from ..services.sell_display import sell_request_lines
            if intent.remaining_quantity and intent.status != "UNKNOWN":
                label = "KHÔNG KHỚP" if intent.status in {"FAILED", "REJECTED", "CANCELLED", "EXPIRED"} else "CHƯA KHỚP"
                parts.append(f"{label} {intent.remaining_quantity:,} CP")
            summary = sell_request_lines(intent, compact=True)
            if intent.reason:
                summary[0] = self._exit_reason(intent.reason, compact=True) + " " + summary[0]
            parts.extend(summary)
        else:
            parts.append(f"CÒN {intent.remaining_quantity:,} CP")
        if intent.status == "PENDING" and isinstance(authorization, dict) and authorization.get("session_date"):
            parts.append(f"PHIÊN {authorization['session_date']}")
        if intent.status == "WAITING_REMAINDER":
            remainder = float(intent.details.get("remainder_limit_price", intent.limit_price) or 0)
            if remainder > 0:
                parts.append(f"LO DƯ {self._price(remainder)}")
        if intent.status in {"FAILED", "REJECTED", "CANCELLED", "WAITING_SETTLEMENT", "WAITING_TOKEN"} and intent.result:
            parts.append(" ".join(intent.result.split())[:180])
        if intent.status == "WORKING":
            context = intent.details.get("order_signal") or {}
            evidence = self._technical_line(context.get("indicators") or {},
                                            context.get("ema_enabled") is True,
                                            context.get("rsi_enabled") is True,
                                            side="buy" if intent.side == "BUY" else "sell")
            if evidence:
                parts.append(evidence)
        financial_line = ""
        if intent.side == "SELL":
            financial = sale_financial or {}
            entry = financial.get("entry_price")
            financial_line = f"MUA BQ {self._price(entry)}" if entry and entry > 0 else "GIÁ MUA: CHƯA ĐỦ DỮ LIỆU"
            if intent.filled_quantity:
                financial_line += f" → BÁN BQ {self._price(fill)}" if fill is not None else " · GIÁ BÁN CHỜ ĐỐI SOÁT"
                amount = financial.get("net")
                pending = amount is None
                amount = financial.get("gross") if pending else amount
                basis = financial.get("basis")
                if amount is not None and basis and basis > 0:
                    financial_line += f" · PNL {self._money(amount)} ({amount / basis * 100:+.2f}%) · "
                    financial_line += ("TRƯỚC PHÍ · " + ("PHÍ CHỜ DNSE" if intent.execution_mode == "REAL" else "PHÍ CHƯA ĐỦ")) if pending else "SAU PHÍ"
                else:
                    financial_line += " · PNL: CHƯA ĐỦ DỮ LIỆU"
            else:
                signal = float(intent.details.get("signal_price", 0) or 0)
                if intent.status == "UNKNOWN":
                    financial_line += " · PNL CHỜ ĐỐI SOÁT"
                elif entry and entry > 0 and signal > 0 and intent.status not in {"CANCELLED", "FAILED", "REJECTED", "EXPIRED"}:
                    estimate = (signal - entry) * intent.quantity * 1000
                    financial_line += f" · PNL DỰ KIẾN {self._money(estimate)} ({(signal / entry - 1) * 100:+.2f}%) TRƯỚC PHÍ"
                else:
                    financial_line += " · CHƯA CÓ PNL ĐÃ CHỐT"
            if intent.status in {"PENDING", "WAITING_TOKEN", "WAITING_SETTLEMENT", "PAUSED"}:
                parts.append("PHẦN CÒN LẠI CHƯA GỬI" if intent.filled_quantity else "CHƯA GỬI SÀN")
                if waiting_reason:
                    parts.append(waiting_reason)
                if intent.sell_wait_policy == "RECHECK":
                    parts.append("RECHECK: HẾT ĐIỀU KIỆN → HỦY")
        sent = self._send_progress(
            f"{icon} {intent.symbol} {intent.execution_mode} · {intent.side}{kind} · {status} · #{intent.id[:8]}\n"
            + " · ".join(parts) + ("\n" + financial_line if financial_line else ""),
            message_id=message_id, new_message=new_message, receipt=receipt if receipt is not None else {})
        if sent and intent.side == "BUY":
            with self._buy_lock:
                self._progressed_buys[(intent.execution_mode, intent.id)] = None
                if len(self._progressed_buys) > 512:
                    self._progressed_buys.pop(next(iter(self._progressed_buys)))
                self._pending_buys = {key: item for key, item in self._pending_buys.items()
                                      if not self._buy_has_progress(item)}
                if not self._pending_buys:
                    if self._buy_timer is not None:
                        self._buy_timer.cancel()
                        self._buy_timer = None
                    self._buy_window_started = None
        return sent

    def _buy_has_progress(self, item: dict[str, Any]) -> bool:
        order_id = str((item.get("order_info") or {}).get("order_id", ""))
        return bool(order_id and (item.get("execution_mode", ""), order_id) in self._progressed_buys)

    def notify_buy(
        self,
        *,
        symbol: str,
        signal_id: str,
        price: float,
        market_state: str,
        execution_mode: str = "",
        order_info: dict[str, Any] | None = None,
    ) -> bool:
        if not self._active or not self._delivery_allowed():
            return False
        symbol = str(symbol or "").strip().upper()
        signal_id = str(signal_id or "").strip().upper()
        if not symbol or not signal_id or float(price or 0.0) <= 0:
            return False
        item = {
            "symbol": symbol,
            "signal_id": signal_id,
            "price": float(price),
            "market_state": str(market_state or "UNKNOWN").upper(),
            "execution_mode": str(execution_mode or "").upper(),
            "order_info": deepcopy(order_info or {}),
        }
        with self._buy_lock:
            if self._buy_has_progress(item):
                return True  # A newer order outcome already superseded this queued notice.
            key = self._buy_key(item)
            if key in self._pending_buys:
                return True  # Already retained for delivery; do not send twice.
            if self.buy_batch_seconds > 0:
                self._pending_buys[key] = item
                if self._buy_timer is None:
                    self._buy_window_started = datetime.now()
                    self._buy_timer = threading.Timer(self.buy_batch_seconds, self.flush_buys)
                    self._buy_timer.daemon = True
                    self._buy_timer.start()
                return True
            generation = self._buy_generation
        if self._send(self._format_buys([item])):
            return True
        with self._buy_lock:
            if generation == self._buy_generation and not self._buy_has_progress(item):
                item["immediate_delivery"] = True
                self._pending_buys.setdefault(key, item)
                if self._buy_timer is None:
                    self._buy_window_started = datetime.now()
                    self._buy_timer = threading.Timer(60.0, self.flush_buys)
                    self._buy_timer.daemon = True
                    self._buy_timer.start()
        return False

    def _format_buys(
        self,
        items: list[dict[str, Any]],
        *,
        started: datetime | None = None,
    ) -> str:
        if len(items) == 1:
            item = items[0]
            if item.get("order_info"):
                return "\n".join(self._compact_buy_lines(item))
            return "\n".join(
                (
                    f"🟢 BUY · {item['symbol']}"
                    + (f" · {item['execution_mode']}" if item.get("execution_mode") else "")
                    + " · ĐÃ XẾP LỆNH",
                    f"Giá tín hiệu {self._price(item['price'])} · #{item['signal_id']}",
                )
            )
        started = started or self._buy_window_started or datetime.now()
        codes = len({item["symbol"] for item in items})
        lines = [
            f"🟢 BUY ĐÃ XẾP LỆNH · {len(items)} MÃ" if codes == len(items) else f"🟢 BUY ĐÃ XẾP LỆNH · {len(items)} LỆNH · {codes} MÃ",
        ]
        for item in sorted(items, key=lambda value: str(value.get("symbol", ""))):
            if item.get("order_info"):
                lines.extend(self._compact_buy_lines(item))
            else:
                lines.append(
                    f"{item['symbol']} · "
                    + (f"{item.get('execution_mode')} · " if item.get("execution_mode") else "")
                    + f"{self._price(item['price'])} · {item['market_state']} · {item['signal_id']}"
                )
        return "\n".join(lines)

    def _compact_buy_lines(self, item: dict[str, Any]) -> list[str]:
        info = item["order_info"]
        context = info.get("order_signal") or {}
        marks = context.get("indicators") or {}
        return [f"🟡 {item['symbol']} {item['execution_mode']} · BUY CHỜ GỬI · #{str(info['order_id'])[:8]}",
                f"{info['quantity']:,} CP · Giá tín hiệu {self._price(item['price'])}"
                + (" · " + self._technical_line(marks, context.get("ema_enabled") is True, context.get("rsi_enabled") is True)
                   if context else "")]

    @staticmethod
    def _buy_key(item: dict[str, Any]) -> str:
        return f"{item.get('execution_mode', '')}|{item['symbol']}|{item['signal_id']}"

    def flush_buys(self) -> bool:
        """Send one BUY digest for the current fixed batching window."""
        with self._buy_lock:
            timer = self._buy_timer
            self._buy_timer = None
            if timer is not None and timer is not threading.current_thread():
                timer.cancel()
            items = [item for item in self._pending_buys.values() if not self._buy_has_progress(item)]
            self._pending_buys.clear()
            started = self._buy_window_started
            self._buy_window_started = None
            generation = self._buy_generation
        if not items:
            return False
        # Retry immediate notices individually; they must not become a digest.
        failed = []
        batched = []
        for item in items:
            with self._buy_lock:
                if generation != self._buy_generation:
                    return False  # Category/destination changed while a prior send was in flight.
                if self._buy_has_progress(item):
                    continue
            if item.get("immediate_delivery"):
                if not self._send(self._format_buys([item])):
                    failed.append(item)
            else:
                batched.append(item)
        if batched:
            with self._buy_lock:
                if generation != self._buy_generation:
                    return False
                batched = [item for item in batched if not self._buy_has_progress(item)]
            if batched and not self._send(self._format_buys(batched, started=started)):
                failed.extend(batched)
        sent = not failed
        with self._buy_lock:
            if not sent and generation == self._buy_generation:
                for item in failed:
                    if not self._buy_has_progress(item):
                        self._pending_buys.setdefault(self._buy_key(item), item)
                if self._pending_buys and self._buy_timer is None:
                    self._buy_window_started = started or datetime.now()
                    # Switching to immediate must not cause a zero-delay retry loop.
                    self._buy_timer = threading.Timer(max(60.0, self.buy_batch_seconds), self.flush_buys)
                    self._buy_timer.daemon = True
                    self._buy_timer.start()
        return sent

    def cancel_pending_buys(self) -> int:
        """Drop an unsent BUY digest when the operator turns that category OFF."""
        with self._buy_lock:
            self._buy_generation += 1
            timer = self._buy_timer
            self._buy_timer = None
            if timer is not None:
                timer.cancel()
            count = len(self._pending_buys)
            self._pending_buys.clear()
            self._buy_window_started = None
            return count

    def deactivate(self) -> None:
        """Retire workers/timers from a disabled connection permanently."""
        self._active = False
        self.cancel_pending_buys()

    def notify_signal_only(
        self,
        *,
        symbol: str,
        signal: str,
        price: float,
        market_state: str,
        blocked_by: str = "",
        execution_mode: str = "",
    ) -> bool:
        """A signal the rule produced but the bot could not act on.

        Five slots and forty symbols means most signals never become orders;
        these are the ones that leave no other trace.
        """
        symbol = str(symbol or "").strip().upper()
        signal = str(signal or "").strip().upper()
        if not symbol or signal not in {"BUY", "SELL"}:
            return False
        why = str(blocked_by or "").strip()
        why = {
            "BOT_OFF": "BOT đang tắt mua/bán tự động.",
            "NO_AVAILABLE_CAPITAL": "Không đủ vốn được phép dùng.",
            "MAX_POSITIONS": "Đã đủ số mã BOT.",
            "MAX_SYMBOL_ORDERS": "Đã đủ số lần BUY của mã.",
            "WHIPSAW_LOCK": "WHIPSAW đang khóa BUY.",
            "LOCKED_AFTER_LOSSES": "Đang khóa BUY sau chuỗi lỗ.",
            "BUY_WINDOW_WAIT": "Chờ khung giờ mua đã cài.",
            "BUY_WINDOW_MARKET_CLOSED": "Chờ phiên giao dịch.",
            "BUY_WINDOW_EXPIRED": "Đã hết khung giờ mua.",
            "BUY_CONFIRMATION_WAIT": "Chờ tín hiệu giữ đủ thời gian xác nhận.",
        }.get(why, why)
        lines = [
            f"🟡 TÍN HIỆU {signal} · {symbol}"
            + (f" · {str(execution_mode).upper()}" if execution_mode else ""),
            f"Giá {self._price(price)}" + (f" · {why}" if why else ""),
        ]
        return self._send(chr(10).join(lines))

    def notify_technical_buy(
        self, *, symbol: str, price: float, market_state: str,
        indicators: dict[str, Any], ema_enabled: bool, rsi_enabled: bool,
        execution_mode: str = "", observed_at: str = "", delayed: bool = False, session_closed: bool = False,
        position_context: dict | None = None,
    ) -> bool:
        held = int((position_context or {}).get("held_quantity", 0))
        status = f" · GIỮ {held:,} CP" if held else ""
        if held and (position_context or {}).get("entry_orders_max") is not None:
            status += f" · BUY {position_context.get('entry_orders_used', 0)}/{position_context['entry_orders_max']}"
        late = " · GỬI CHẬM" if delayed else ""
        closed = " · PHIÊN ĐÃ ĐÓNG" if session_closed else ""
        return self._send(f"🟢 {symbol.upper()} {execution_mode.upper()} · TÍN HIỆU BUY · Giá {self._price(price)}{status}{late}{closed}\n"
                          + self._technical_line(indicators, ema_enabled, rsi_enabled))


    def notify_technical_digest(self, notices: list[dict[str, Any]]) -> set[str]:
        """Return only delivered IDs; split large digests instead of truncating."""
        header = "🟡 TÍN HIỆU BUY / MẤT BUY · GOM\n"
        if any((row.get("payload") or {}).get("delayed") for row in notices):
            header = header.rstrip() + " · GỬI CHẬM\n"
        chunks: list[tuple[str, list[str]]] = []
        text, ids = header, []
        for notice in sorted(notices, key=lambda row: (row["symbol"], row["execution_mode"])):
            payload = notice["payload"]
            state = "MẤT BUY" if notice["category"] == "buy_lost" else "BUY"
            line = f"{notice['symbol']} {notice['execution_mode']} · {state} · {self._price(payload['price'])}"
            line += " · " + self._technical_line(payload["indicators"], payload["ema_enabled"], payload["rsi_enabled"])
            if payload.get("session_closed"):
                line += " · PHIÊN ĐÃ ĐÓNG"
            held = int((payload.get("position_context") or {}).get("held_quantity", 0))
            if held:
                line += f" · GIỮ {held:,} CP"
            if ids and len(text) + len(line) + 1 > 3800:
                chunks.append((text, ids))
                text, ids = header, []
            text += line + "\n"
            ids.append(notice["id"])
        if ids:
            chunks.append((text, ids))
        delivered: set[str] = set()
        for text, ids in chunks:
            if not self._send(text.rstrip()):
                break
            delivered.update(ids)
        return delivered

    @staticmethod
    def _comparison(left: float, right: float, *, scale: float = 1.0, digits: int = 2) -> str:
        """Compare unrounded values; expand precision if two labels collide."""
        left, right = float(left), float(right)
        relation = ">" if left > right else "<" if left < right else "="
        for digits in range(digits, 7):
            first, second = f"{left * scale:,.{digits}f}", f"{right * scale:,.{digits}f}"
            if first != second or relation == "=":
                break
        else:
            first, second = repr(left * scale), repr(right * scale)
        return f"{first} {relation} {second}"

    def notify_buy_lost(
        self, *, symbol: str, price: float, indicators: dict[str, Any],
        ema_enabled: bool, rsi_enabled: bool, observed_at: str,
        execution_mode: str = "", delayed: bool = False, session_closed: bool = False,
        position_context: dict | None = None,
    ) -> bool:
        held = int((position_context or {}).get("held_quantity", 0))
        status = f" · GIỮ {held:,} CP" if held else ""
        late = " · GỬI CHẬM" if delayed else ""
        closed = " · PHIÊN ĐÃ ĐÓNG" if session_closed else ""
        return self._send(f"🔴 {symbol.upper()} {execution_mode.upper()} · MẤT BUY · Giá {self._price(price)}{status}{late}{closed}\n"
                          + self._technical_line(indicators, ema_enabled, rsi_enabled))

    def notify_protect_armed(self, *, symbol: str, execution_mode: str, price: float,
                             mfe_pct: float, peak_price: float, protect_price: float,
                             arm_pct: float, policy: str, sellable_quantity: int,
                             armed_at: float, entry_price: float = 0.0, break_even: dict | None = None) -> bool:
        entry = self._protection_entry(peak_price, mfe_pct, entry_price)
        target = self._price(entry * (1 + arm_pct / 100)) if entry > 0 else "THIẾU GIÁ VỐN"
        state = " · CHỜ CỔ VỀ" if sellable_quantity < 100 else ""
        return self._send(f"🟡 {symbol} {execution_mode} · ARM {policy} · Giá {self._price(price)}{state}\n"
                          f"ARM +{arm_pct:g}% {target} · PROTECT {self._price(protect_price)}")

    def notify_dynamic_started(self, *, symbol: str, execution_mode: str, price: float,
                               mfe_pct: float, peak_price: float, protect_price: float,
                               start_pct: float, trail_pct: float, policy: str, started_at: float,
                               start_enabled: bool = True, trail_enabled: bool = True,
                               entry_price: float = 0.0, break_even: dict | None = None,
                               retention_pct: float | None = None, retention_until_pct: float | None = None,
                               retention_enabled: bool | None = None, retention_until_enabled: bool | None = None) -> bool:
        entry = self._protection_entry(peak_price, mfe_pct, entry_price)
        start = (f"START +{start_pct:.2f}% {self._price(entry * (1 + start_pct / 100))}" if entry > 0 else "START: THIẾU GIÁ VỐN") if start_enabled else "START OFF"
        trail = (f"TRAIL −{trail_pct:.2f}% {self._price(peak_price)}→{self._price(peak_price * (1 - trail_pct / 100))}" if peak_price > 0 else "TRAIL: THIẾU DỮ LIỆU") if trail_enabled else "TRAIL OFF"
        keep = (f"GIỮ {retention_pct:g}% LÃI {self._price(entry + (peak_price - entry) * retention_pct / 100)}" if entry > 0 and retention_pct is not None else "GIỮ: CHƯA LƯU") if retention_enabled is not False else "GIỮ OFF"
        until = (f"TỚI +{retention_until_pct:g}% {self._price(entry * (1 + retention_until_pct / 100))}" if entry > 0 and retention_until_pct is not None else "TỚI: CHƯA LƯU") if retention_until_enabled is not False else "TỚI OFF"
        origin = f" · VỐN {self._price(entry)}" if entry > 0 else ""
        return self._send(f"🟡 {symbol} {execution_mode} · DYNAMIC START {policy} · Giá {self._price(price)}{origin}\n"
                          + " · ".join((start, trail, keep, until)))

    def notify_exit_wait(self, *, symbol: str, execution_mode: str, kind: str, policy: str,
                         price: float, sellable_quantity: int, held_quantity: int,
                         peak_price: float, protect_price: float, observed_at: float,
                         occurrence: str = "", auto_sell_paused: bool = False, event_occurrence: str = "",
                         break_even: dict | None = None, entry_price: float = 0, mfe_pct: float = 0,
                         trail_pct: float = 0, retention_pct: float | None = None,
                         retention_until_pct: float | None = None, retention_enabled: bool | None = None,
                         retention_until_enabled: bool | None = None, repeat_enabled: bool = False,
                         repeat_step_pct: float = 0, indicators: dict | None = None,
                         ema_enabled: bool = True, rsi_enabled: bool = True) -> bool:
        state = f"CHỜ CỔ VỀ {sellable_quantity:,}/{held_quantity:,} CP" if sellable_quantity < 100 else "TỰ BÁN TẮT"
        if sellable_quantity < 100 and auto_sell_paused:
            state += " · TỰ BÁN TẮT"
        label = {"PROTECT ARM": "ARM", "PROTECT DYN": "DYNAMIC", "STOP_LOSS": "SL", "TAKE_PROFIT": "TP"}.get(kind, kind)
        if kind.startswith("PROTECT "):
            basis = self._protect_basis(entry=entry_price, peak=peak_price, level=protect_price,
                                       trail=trail_pct, retention=retention_pct, until=retention_until_pct,
                                       retention_enabled=retention_enabled, until_enabled=retention_until_enabled)
        else:
            basis = f"{label} {self._price(protect_price)}" if protect_price > 0 else label
            if kind == "E" and indicators:
                try:
                    basis = self._technical_line(indicators, ema_enabled, rsi_enabled, side="sell")
                except (KeyError, TypeError, ValueError):
                    pass  # A legacy wait must not invent missing indicator evidence.
        return self._send(f"🟡 {symbol} {execution_mode} · {label} {policy} · Giá {self._price(price)}\n"
                          f"{basis} · {state} · CHƯA GỬI SELL")

    def notify_sell_request(self, *, symbol: str, execution_mode: str, order_id: str,
                            quantity: int, status: str, reason: str, break_even: dict | None = None,
                            price: float = 0, observed_at: float | None = None,
                            order_signal: dict | None = None) -> bool:
        return self._send(f"🔴 {symbol} {execution_mode} · SELL {quantity:,} CP · {self._order_status(status)} · #{order_id[:8]}\n"
                          f"Giá tín hiệu {self._price(price) if price > 0 else 'CHƯA LƯU'} · {self._exit_reason(reason)}")

    def notify_protect_alert(
        self,
        *,
        symbol: str,
        price: float,
        mfe_pct: float,
        peak_price: float,
        protect_price: float,
        sell_pct: float,
        dynamic: bool,
        atr_pct: float = 0.0,
        atr_activation_multiplier: float = 0.0,
        atr_multiplier: float = 0.0,
        atr_activation_enabled: bool = True,
        atr_trail_enabled: bool = True,
        retention_pct: float = 0.0,
        retention_until_pct: float = 0.0,
        retention_enabled: bool = True,
        retention_until_enabled: bool = True,
        policy: str = "ALERT",
        execution_mode: str = "",
        stage: str = "",
        atr_value: float = 0.0,
        order_id: str = "",
        order_quantity: int = 0,
        order_status: str = "",
        arm_policy: str = "",
        dynamic_policy: str = "",
        arm_pct: float = 0.0,
        giveback_pct: float = 0.0,
        initial_hit: bool = False,
        protect_step: dict | None = None,
        observed_at: str = "",
        break_even: dict | None = None,
        trail_basis: str = "",
        repeat_below_arm_enabled: bool = False,
    ) -> bool:
        if not str(symbol or "").strip():
            return False
        label = "DYNAMIC" if stage == "DYN" else "ARM" if stage == "ARM" else "PROTECT"
        entry = self._protection_entry(peak_price, mfe_pct)
        basis = self._protect_basis(entry=entry, peak=peak_price, level=protect_price,
                                   trail=atr_pct * atr_multiplier if dynamic and stage != "ARM" and atr_trail_enabled else 0,
                                   retention=retention_pct, until=retention_until_pct,
                                   retention_enabled=dynamic and stage != "ARM" and retention_enabled, until_enabled=retention_until_enabled)
        if stage == "ARM" and giveback_pct > 0 and peak_price > 0:
            if trail_basis == "PROFIT_POINTS":
                basis = f"LÙI {giveback_pct:g} ĐIỂM % LÃI · Mốc {self._price(protect_price)}"
            else:
                basis = f"TRAIL −{giveback_pct:.2f}% {self._price(peak_price)}→{self._price(peak_price * (1 - giveback_pct / 100))}"
        level = float(protect_step["level"]) if protect_step else protect_price
        relation = "≤" if price <= level else ">"
        action = f"SELL {order_quantity:,} CP · {self._order_status(order_status)} · #{order_id[:8]}" if order_id else "CHƯA GỬI SELL" if policy == "AUTO" else ""
        step = f" · LƯỢT {int(protect_step['number'])}" if protect_step else ""
        if protect_step and protect_step.get("repeat") and 0 < float(protect_step["step_pct"]) < 100:
            pct = float(protect_step["step_pct"])
            if stage == "ARM" and trail_basis == "PROFIT_POINTS":
                basis += f" · LẶP: {'TRÊN VỐN' if repeat_below_arm_enabled else f'LÃI ≥{arm_pct:g}%'}"
            else:
                basis += f" · LẶP −{pct:g}% ≤{self._price(min(protect_price, price * (1 - pct / 100)))}"
        return self._send(f"🟡 {symbol} {execution_mode} · {label} {policy}{step} · Giá {self._price(price)} {relation} {self._price(level)}\n"
                          + basis + (f" · {action}" if action else ""))

    def notify_external_sell(
        self,
        *,
        symbol: str,
        quantity: int,
        price: float,
        remaining_quantity: int,
        break_even: dict | None = None,
        execution_mode: str = "REAL",
    ) -> bool:
        if not str(symbol or "").strip() or int(quantity or 0) <= 0:
            return False
        return self._send(f"🔴 {symbol} {execution_mode} · BÁN NGOÀI APP {quantity:,} CP\n"
                          f"Giá {self._price(price) if price > 0 else 'CHỜ ĐỐI SOÁT'} · CÒN {remaining_quantity:,} CP")

    def notify_indicator_exit_alert(
        self,
        *,
        symbol: str,
        price: float,
        ema_fast_period: int,
        ema_slow_period: int,
        ema_fast: float,
        ema_slow: float,
        rsi_period: int,
        rsi: float,
        rsi_previous: float,
        ema_enabled: bool = True,
        observed_at: Any = None,
        rsi_enabled: bool = True,
        execution_mode: str = "",
        break_even: dict | None = None,
    ) -> bool:
        if not str(symbol or "").strip():
            return False
        marks = dict(sell_ema_fast_period=ema_fast_period, sell_ema_slow_period=ema_slow_period,
                     sell_ema_fast=ema_fast, sell_ema_slow=ema_slow, rsi_period=rsi_period,
                     rsi=rsi, rsi_previous=rsi_previous)
        return self._send(f"🔴 {symbol} {execution_mode} · E ALERT · Giá {self._price(price)}\n"
                          + self._technical_line(marks, ema_enabled, rsi_enabled, side="sell"))

    def notify_corporate_action(
        self, *, symbol: str, ex_date: str, execution_mode: str = "",
    ) -> bool:
        if not str(symbol or "").strip() or not str(ex_date or "").strip():
            return False
        return self._send(f"🟡 {symbol} {execution_mode} · CHỐT QUYỀN\nGDKHQ {ex_date} · Kiểm tra quyền DNSE")

    def notify_market_holiday(
        self, *, holiday_date: str, execution_mode: str = "",
    ) -> bool:
        if not str(holiday_date or "").strip():
            return False
        return self._send(f"🟡 {execution_mode} · NGHỈ GIAO DỊCH {holiday_date}\nTạm ngưng BUY mới")

    def notify_system_alert(
        self, *, summary: str, execution_mode: str = "", severity: str = "ERROR",
        observed_at: float | None = None, log_dir: str = "",
    ) -> bool:
        summary = " ".join(str(summary or "").split())
        if not summary:
            return False
        icon = "🟢" if severity == "RECOVERED" else "🟡" if severity == "WARNING" else "🔴"
        label = "ĐÃ PHỤC HỒI" if severity == "RECOVERED" else "CẢNH BÁO" if severity == "WARNING" else "LỖI"
        return self._send(f"{icon} {execution_mode} · HỆ THỐNG · {label} · HEALTH → LOG\n{summary[:180]}")

    def notify_closed(self, *, cycle: TradeCycle, reason: str = "", closing_sale: dict | None = None,
                      message_id: int = 0, receipt: dict | None = None) -> bool:
        if cycle.status != "CLOSED" or cycle.open_quantity != 0:
            return False
        self.flush_buys()
        invested = cycle.buy_notional or cycle.avg_entry_price * cycle.entry_quantity * 1000
        pct = cycle.net_pnl / invested * 100 if invested > 0 else 0
        sale = closing_sale or {}
        if 0 < sale.get("quantity", 0) <= cycle.sold_quantity:
            last = f"CUỐI {sale['quantity']:,} CP @{self._price(sale['price']) if sale.get('price', 0) > 0 else 'CHỜ ĐỐI SOÁT'}"
            previous = cycle.sold_quantity - sale['quantity']
            if previous:
                last += f" · TRƯỚC {previous:,} CP" + (f" @{self._price(sale['previous_price'])}" if sale.get('previous_price', 0) > 0 else "")
        else:
            last = "LẦN CUỐI: THIẾU DỮ LIỆU"
        order_ref = f" · SELL #{str(sale['order_id'])[:8]}" if sale.get("order_id") else ""
        cost = "TẠM TÍNH · PHÍ CHỜ DNSE" if cycle.execution_mode == "REAL" and not cycle.fees_paid else f"RÒNG · PHÍ {cycle.fees_paid:,.0f}đ"
        return self._send_progress(f"🔴 {cycle.symbol} {cycle.execution_mode} · ĐÓNG {cycle.sold_quantity:,}/{cycle.entry_quantity:,} CP · MUA BQ {self._price(invested / cycle.entry_quantity / 1000) if cycle.entry_quantity else 'CHƯA LƯU'} · #{cycle.id[:8]}{order_ref}\n"
                          f"{last} · BÁN BQ {self._price(cycle.avg_exit_price)} · PNL {self._money(cycle.net_pnl)} ({pct:+.2f}%) {cost}",
                          message_id=message_id, new_message=True, receipt=receipt if receipt is not None else {})
