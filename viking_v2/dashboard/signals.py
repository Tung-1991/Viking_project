"""Viking signal desk. Deliberately has no broker/order/execution objects."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime
import os
import json
import subprocess
import sys
import time
import tkinter as tk
from tkinter import ttk, font as tkfont

import customtkinter as ctk

from .. import config
from ..branding import window_title
from ..config import VikingSignalParameters, load_settings, save_settings
from ..connections.telegram import TelegramClient
from ..models import RuntimeConfig
from ..services.runtime import RuntimeBridge, setup_logging, capture_process_output
from ..services.signal_tracking import SignalTrackingStore, STATUSES, deliver_signal, viking_strategy
from ..trading.durable import AccountLease
from ..trading.market import VN_TZ
from .display import initial_geometry, manage_window_display
from .signal_preview import preview, money, PHASES, REASONS, number


class SignalApp(ctk.CTk):
    BG, SURFACE, TEXT, MUTED, BLUE = "#F1F5F9", "#FFFFFF", "#12263F", "#52667D", "#245D94"

    def report_callback_exception(self, exc_type, exc_value, exc_traceback):
        if getattr(self, "logger", None):
            self.logger.error("Tk callback failed", exc_info=(exc_type, exc_value, exc_traceback))
        super().report_callback_exception(exc_type, exc_value, exc_traceback)

    def __init__(self, *, account_id=None, start_services=True):
        super().__init__()
        self.account_id = str(account_id or config.active_account_id())
        self.running = True
        self.settings = load_settings(self.account_id)
        self.bridge = RuntimeBridge(self.account_id)
        self._account_lease = AccountLease(self.bridge.root)
        self.signal_store = SignalTrackingStore(self.bridge.root)
        self.logger = setup_logging(self.bridge.log_dir, "ui")
        self.bridge.write_config(RuntimeConfig([], True, self.signal_store.read()["scan_enabled"]))
        self.daemon_process = None
        self._daemon_output_thread = None
        self._delivery = ThreadPoolExecutor(max_workers=1, thread_name_prefix="viking-signal-telegram")
        self._delivery_future = None
        self._restart_at = 0
        self._start_services_enabled = start_services
        self._connection_window = None
        self._settings_window = None
        self._status = {}
        self._market_cache = {}
        self._cache_mtime = None
        self._preview_models = {}
        self._selected_signal = None
        self.filter = tk.StringVar(value="Tất cả")
        self.symbol = tk.StringVar()
        self.title(window_title("TÍN HIỆU THAM CHIẾU"))
        self.geometry(initial_geometry(self, 1650, 980))
        self.minsize(1100, 730)
        self.configure(fg_color=self.BG)
        manage_window_display(self)
        self._build_signal_layout()
        self.protocol("WM_DELETE_WINDOW", self.close)
        if start_services:
            self.after(150, self._start_daemon)
        self.after(250, self._poll)

    def _label(self, parent, text, size=13, color=None, **kwargs):
        return ctk.CTkLabel(parent, text=text, font=("Segoe UI", size), text_color=color or self.TEXT, **kwargs)

    def _button(self, parent, text, command, **kwargs):
        height = kwargs.pop("height", 36)
        return ctk.CTkButton(parent, text=text, command=command, fg_color=self.BLUE,
                            hover_color="#164A78", text_color="#FFFFFF", height=height, **kwargs)

    def _build_signal_layout(self):
        from .signal_panels import build_layout
        build_layout(self)

    def _select_all(self, _event=None):
        self.signal_tree.selection_set(self.signal_tree.get_children())
        return "break"

    def _context_menu(self, event):
        key = self.signal_tree.identify_row(event.y)
        if not key:
            return "break"
        if key not in self.signal_tree.selection():
            self.signal_tree.selection_set(key)
        self.menu.tk_popup(event.x_root, event.y_root)
        self.menu.grab_release()
        return "break"

    def _transition(self, action):
        self.signal_store.transition(self.signal_tree.selection(), action)
        self._render_signals()

    def _render_signals(self):
        records = self.signal_store.records()
        self._refresh_models(records)
        visible = [row for row in records if self.filter.get() in {"Tất cả", STATUSES[row["status"]]}]
        desired = {row["id"] for row in visible}
        for key in self.signal_tree.get_children():
            if key not in desired:
                self.signal_tree.delete(key)
        for index, row in enumerate(visible):
            model = self._preview_models.get(row["symbol"])
            if not model or model.get("signal_id") != row["id"]:
                model = preview(row["symbol"], self.settings, self._status, self._market_cache, row)
            state = model["preview"]
            if row["status"] in {"FOLLOWING", "PAUSED"}:
                reason = (row.get("preview") or {}).get("exit_reason")
                state = REASONS.get(reason, model["exit_state"]) if model["live"] else "CHỜ GIÁ / GIÁ LƯU"
            fields = {"symbol": row["symbol"], "id": row["id"][:8],
                "entry_at": datetime.fromtimestamp(row["entry_at"], VN_TZ).strftime("%d/%m %H:%M"),
                "entry_price": money(row["entry_price"]), "last_price": money(row["last_price"]),
                "change": f"{(row['last_price'] / row['entry_price'] - 1) * 100:+.2f}%", "preview": state,
                "sl": money(model["sl"]), "tp": money(model["tp"]), "protect": money(model["protect"]),
                "status": STATUSES[row["status"]], "last_exit": row["last_exit"] or "—"}
            values = tuple(fields[key] for key in self.signal_tree["columns"])
            if self.signal_tree.exists(row["id"]):
                self.signal_tree.item(row["id"], values=values, tags=(row["status"],))
                self.signal_tree.move(row["id"], "", index)
            else:
                self.signal_tree.insert("", index, iid=row["id"], values=values, tags=(row["status"],))
        active = sum(row["status"] == "FOLLOWING" for row in records)
        self.count_label.configure(text=f"{len(self._candidate_volume())} mã đạt volume · {active} theo dõi EXIT · {len(records)} tín hiệu")
        self._render_market_board()
        self._render_quote()

    def _refresh_models(self, records=None):
        path = self.bridge.market_cache_path
        try:
            modified = path.stat().st_mtime_ns
            if modified != self._cache_mtime:
                value = json.loads(path.read_text(encoding="utf-8-sig"))
                self._market_cache = value if isinstance(value, dict) else {}
                self._cache_mtime = modified
        except (OSError, ValueError):
            pass
        records = self.signal_store.records() if records is None else records
        self._records = {row["id"]: row for row in records}
        open_by_symbol = {row["symbol"]: row for row in records if row["status"] != "CLOSED"}
        candidates = self._candidate_volume()
        universe = list(dict.fromkeys([*sorted(candidates, key=lambda symbol: -abs(candidates[symbol])), *open_by_symbol]))
        selected = self._records.get(self._selected_signal)
        if selected and selected["symbol"] not in universe:
            universe.append(selected["symbol"])
        values = universe or ["--"]
        if self.symbol_picker.cget("values") != values:
            self.symbol_picker.configure(values=values)
        if self.symbol.get() not in values:
            self.symbol.set(values[0])
        effective = viking_strategy(self.settings)
        models = {}
        for symbol in universe:
            record = selected if selected and selected["symbol"] == symbol else open_by_symbol.get(symbol)
            models[symbol] = preview(symbol, effective, self._status, self._market_cache, record)
            models[symbol]["signal_id"] = record["id"] if record else None
        self._preview_models = models

    def _candidate_volume(self):
        return (self._status.get("signal_volume") or {}).get("candidates") or {}

    def _render_market_board(self):
        models = self._preview_models
        candidates = self._candidate_volume()
        for symbol in self.market_tree.get_children():
            if symbol not in models:
                self.market_tree.delete(symbol)
        for index, (symbol, model) in enumerate(models.items()):
            volume = f"{candidates[symbol]:+.1f}%" if symbol in candidates else "—"
            values = (symbol, money(model["price"]), f"{model['change']:+.2f}%" if model["change"] is not None else "--",
                volume, model["preview"], model["buy_ema"], model["sell_ema"], model["rsi"], model["whipsaw"])
            tag = "BUY" if model["decision_fresh"] and model["preview"].startswith("ĐẠT BUY") else "cached" if not model["live"] else ""
            if self.market_tree.exists(symbol):
                self.market_tree.item(symbol, values=values, tags=(tag,))
                self.market_tree.move(symbol, "", index)
            else:
                self.market_tree.insert("", index, iid=symbol, values=values, tags=(tag,))

    def _select_market(self, _event=None):
        selected = self.market_tree.selection()
        if selected:
            self.symbol.set(selected[0])
            self._selected_signal = None
            self._render_quote()

    def _select_signal(self, _event=None):
        selected = self.signal_tree.selection()
        record = self._records.get(selected[0]) if selected else None
        if record:
            self._selected_signal = record["id"]
            self.symbol.set(record["symbol"])
            self._preview_models[record["symbol"]] = preview(record["symbol"], self.settings, self._status, self._market_cache, record)
            self._render_quote()

    def _select_symbol(self):
        self._selected_signal = None
        self._refresh_models()
        self._render_quote()

    def _render_quote(self):
        symbol = self.symbol.get()
        model = self._preview_models.get(symbol) or preview(symbol, viking_strategy(self.settings), self._status, self._market_cache)
        color = "#15803D" if (model["change"] or 0) > 0 else "#DC2626" if (model["change"] or 0) < 0 else self.BLUE
        self.quote_label.configure(text=f"{money(model['price'])}đ" if model["price"] else "--", text_color=color)
        self.change_label.configure(text=f"{model['change']:+.2f}% so với tham chiếu" if model["change"] is not None else "Chờ giá tham chiếu", text_color=color)
        self.quote_time_label.configure(text=model["source"])
        for key, label in self.quote_metrics.items():
            value = model.get(key)
            label.configure(text=f"{int(value):,}" if key == "volume" and number(value) is not None else money(value))
        p = model["params"]
        self.preview_source.configure(text=f"{symbol or '--'} · {model['source']} · {model['phase']}")
        scope = f"{p.buy_ema_cross_mode} · {p.buy_ema_cross_sessions} phiên"
        self.preview_labels["entry"].configure(text=(f"{model['preview']}\n{model['cross']}\n{scope}\n"
            f"Giờ mua: {p.buy_window_start if p.buy_window_enabled else 'Cả phiên'}\n"
            f"Nguồn: {'giá mới' if model['live'] else 'giá lưu / chờ kết nối'}"))
        atr = f"{model['atr_pct']:.2f}%" if number(model["atr_pct"]) is not None else "--"
        self.preview_labels["indicators"].configure(text=(f"EMA BUY {p.buy_ema_fast}/{p.buy_ema_slow}\n{model['buy_ema']}\n"
            f"EMA SELL {p.sell_ema_fast}/{p.sell_ema_slow}\n{model['sell_ema']}\nRSI {p.rsi_period}: {model['rsi']}\nATR14: {atr}"))
        confirmation = model["confirmation"]
        confirm = f"{confirmation.get('minutes_held', 0):g}/{p.buy_confirmation_minutes} phút" if p.buy_confirmation_enabled else "OFF theo preset"
        self.preview_labels["whipsaw"].configure(text=(f"WHIPSAW: {model['whipsaw']}\nCửa sổ: {p.whipsaw_x} phiên\n"
            f"Bộ lọc: {'ON' if p.whipsaw_enabled else 'OFF theo preset'}\nXác nhận BUY: {confirm}\n"
            f"RSI BUY: {'ON' if p.buy_signal_use_rsi else 'OFF'} · SELL: {'ON' if p.sell_signal_use_rsi else 'OFF'}"))
        modes = model["settings"].bot_em_modes
        reference = "Giá tín hiệu" if model["tracked"] else "Thử theo giá đang xem"
        exit_lines = [f"{reference}: {money(model['entry_price'])}"]
        if model["settings"].bot_sl_enabled:
            exit_lines.append(f"SL {model['sl_pct']:g}%: {money(model['sl'])}")
        if "IND_EXIT" in modes:
            exit_lines.append(f"EXIT khi EMA {p.sell_ema_fast} < EMA {p.sell_ema_slow}")
        if "TP" in modes:
            exit_lines.append(f"TP +{p.take_profit_pct:g}%: {money(model['tp'])}")
        if "NORMAL" in modes:
            exit_lines.extend([f"ARM +{p.normal_arm_pct:g}%: {money(model['arm_price'])}",
                               f"Bảo vệ: {money(model['protect'])} · MFE {model['mfe']:.2f}%"])
        self.preview_labels["exit"].configure(text="\n".join(exit_lines))

    def _toggle_scan(self):
        enabled = not self.signal_store.read()["scan_enabled"]
        self.signal_store.set_enabled(enabled)
        self.bridge.write_config(RuntimeConfig([], True, enabled))
        self._render_scan()

    def _render_scan(self):
        enabled = self.signal_store.read()["scan_enabled"]
        self.scan_button.configure(text="BOT ON" if enabled else "BOT OFF", fg_color="#187447" if enabled else self.BLUE)

    def _open_signal_settings(self):
        if self._settings_window and self._settings_window.winfo_exists():
            self._settings_window.lift()
            return
        top = self._settings_window = ctk.CTkToplevel(self)
        top.title(window_title("THAM SỐ TÍN HIỆU"))
        top.geometry("405x345")
        top.configure(fg_color=self.BG)
        top.grid_columnconfigure(1, weight=1)
        values = load_settings(self.account_id).viking_signal
        fields = {}
        for row, (key, label) in enumerate((
            ("volume_sessions", "Số phiên mỗi nhóm volume"), ("volume_pct", "Ngưỡng tăng/giảm volume (%)"),
            ("ema_fast", "EMA nhanh"), ("ema_slow", "EMA chậm"),
            ("buy_start", "Giờ bắt đầu BUY (HH:MM)"), ("sl_pct", "Cắt lỗ từ giá ENTRY (%)"),
        )):
            self._label(top, label, 12).grid(row=row, column=0, sticky="w", padx=16, pady=5)
            field = fields[key] = ctk.CTkEntry(top, width=100)
            field.insert(0, str(values[key]))
            field.grid(row=row, column=1, sticky="ew", padx=(0, 16), pady=5)
        error = self._label(top, "", 11, "#B91C1C", wraplength=365)
        error.grid(row=6, column=0, columnspan=2, padx=16)

        def save():
            try:
                parsed = VikingSignalParameters.parse({key: field.get() for key, field in fields.items()})
                settings = load_settings(self.account_id)
                settings.viking_signal = asdict(parsed)
                save_settings(settings, self.account_id)
            except (ValueError, OSError) as exc:
                error.configure(text=str(exc))
                return
            self.settings = settings
            top.destroy()
            self._render_signals()

        self._button(top, "LƯU THAM SỐ", save).grid(row=7, column=0, columnspan=2, sticky="ew", padx=16, pady=7)

    def _open_connections(self):
        if self._connection_window and self._connection_window.winfo_exists():
            self._connection_window.lift()
            return
        top = self._connection_window = ctk.CTkToplevel(self)
        top.title(window_title("KẾT NỐI DỮ LIỆU / TELEGRAM"))
        top.geometry("560x410")
        top.configure(fg_color=self.BG)
        fields = {}
        for title, key, value, secret in (
            ("DNSE API Key", "DNSE_API_KEY", os.getenv("DNSE_API_KEY", ""), True),
            ("DNSE API Secret", "DNSE_API_SECRET", os.getenv("DNSE_API_SECRET", ""), True),
            ("Telegram bot token", self.settings.telegram_token_env, os.getenv(self.settings.telegram_token_env, ""), True),
            ("Telegram chat ID", "chat", self.settings.telegram_chat_id, False)):
            self._label(top, title, 12).pack(anchor="w", padx=24, pady=(10, 2))
            field = ctk.CTkEntry(top, width=510, show="*" if secret else "", text_color=self.TEXT, fg_color="#FFFFFF")
            field.insert(0, value)
            field.pack(padx=24)
            fields[key] = field
        telegram_on = tk.BooleanVar(value=self.settings.telegram_enabled)
        ctk.CTkCheckBox(top, text="Bật thông báo Telegram", variable=telegram_on,
                       text_color=self.TEXT).pack(anchor="w", padx=24, pady=12)
        def save():
            config.update_env({key: field.get().strip() for key, field in fields.items() if key != "chat"})
            settings = load_settings(self.account_id)
            settings.telegram_chat_id = fields["chat"].get().strip()
            settings.telegram_enabled = telegram_on.get()
            save_settings(settings, self.account_id)
            self.settings = settings
            top.destroy()
            self._stop_daemon()
            if self._start_services_enabled:
                self._start_daemon()
        self._button(top, "LƯU KẾT NỐI", save).pack(pady=5)

    def _start_daemon(self):
        if not self.running or (self.daemon_process and self.daemon_process.poll() is None):
            return
        self.daemon_process = subprocess.Popen([sys.executable, "-m", "viking_v2.services.daemon", "--account", self.account_id],
            cwd=config.PROJECT_ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self._daemon_output_thread = capture_process_output(self.daemon_process, self.bridge.log_dir / "daemon-process.log")

    def _stop_daemon(self):
        process, self.daemon_process = self.daemon_process, None
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    def _send_pending(self, token, chat):
        client = TelegramClient(token)
        try:
            for _ in range(20):
                if (not self.running or not self.settings.telegram_enabled
                        or self.settings.telegram_chat_id != chat
                        or os.getenv(self.settings.telegram_token_env, "") != token
                        or not deliver_signal(self.signal_store, client, chat)):
                    break
        except Exception as exc:
            # Never log tokens, destinations, headers or raw transport errors.
            self.logger.warning("Signal Telegram retry pending: %s", type(exc).__name__)

    def _poll(self):
        if not self.running:
            return
        try:
            self._poll_state()
        except Exception as exc:
            self.logger.error("Signal dashboard refresh failed: %s", type(exc).__name__)
            self.notice_label.configure(text="Chưa đọc được trạng thái tín hiệu. Đang thử lại.")
        finally:
            if self.running:
                self.after(750, self._poll)

    def _poll_state(self):
        self.settings = load_settings(self.account_id)
        self._status = self.bridge.read_status()
        self._render_signals()
        self._render_quote()
        self._render_scan()
        status = self._status
        healthy = time.time() - float(status.get("heartbeat_at", 0) or 0) < 10 and status.get("daemon_status") == "RUNNING"
        phase = status.get('market_status', 'OFFLINE')
        self.session_label.configure(text=f"PHIÊN · {PHASES.get(phase, phase)}")
        token = os.getenv(self.settings.telegram_token_env, "")
        tele_ready = bool(self.settings.telegram_enabled and token and self.settings.telegram_chat_id)
        data_ready = healthy and status.get("market_status") not in {"NOT_CONFIGURED", "OFFLINE"}
        dnse_state = "Đang cập nhật" if data_ready else "Chưa cấu hình API" if phase == "NOT_CONFIGURED" else "Chờ kết nối"
        self.health_label.configure(text=f"DNSE · {dnse_state}\nTelegram · {'Đã cấu hình' if tele_ready else 'Chưa bật / cấu hình'}")
        volume = status.get("signal_volume") or {}
        params = self.settings.viking_signal
        progress = (f"{volume.get('checked', 0)}/{volume.get('total', 100)} mã có kết quả · {volume['session']}"
                    if volume.get("session") else "Chờ đủ nến ngày DNSE")
        self.volume_label.configure(text=f"±{params['volume_pct']:g}% · {params['volume_sessions']} phiên mỗi nhóm\n{progress}")
        if self._delivery_future is None or self._delivery_future.done():
            if tele_ready and self._start_services_enabled and self.signal_store.read()["scan_enabled"]:
                self._delivery_future = self._delivery.submit(self._send_pending, token, self.settings.telegram_chat_id)
        if self._start_services_enabled and self.daemon_process and self.daemon_process.poll() is not None and time.time() > self._restart_at:
            self._restart_at = time.time() + 15
            self._start_daemon()

    def close(self):
        self.running = False
        self._stop_daemon()
        self._delivery.shutdown(wait=True, cancel_futures=True)
        self._account_lease.close()
        for handler in list(self.logger.handlers):
            self.logger.removeHandler(handler)
            handler.close()
        self.destroy()
