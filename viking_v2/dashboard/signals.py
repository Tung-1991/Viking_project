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
from .signal_panels import sync_rows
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
        self._poll_fault = None
        self._start_services_enabled = start_services
        self._connection_window = None
        self._settings_window = None
        self._active_popup = None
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
        self.bind("<ButtonPress-1>", self._hide_popup, add="+")
        self.bind("<ButtonPress-3>", self._hide_popup, add="+")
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
        self._hide_popup()
        if key not in self.signal_tree.selection():
            self.signal_tree.selection_set(key)
        self.menu.tk_popup(event.x_root, event.y_root)
        self.menu.grab_release()
        return "break"

    def _transition(self, action):
        self.signal_store.transition(self.signal_tree.selection(), action)
        self._render_signals()

    def _render_signals(self, records=None):
        records = self.signal_store.records() if records is None else records
        self._refresh_models(records)
        visible = [row for row in records if self.filter.get() in {"Tất cả", STATUSES[row["status"]]}]
        rows = {}
        for row in visible:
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
                "status": STATUSES[row["status"]],
                "last_exit": "DYNAMIC" if row["last_exit"] == "DYN" else row["last_exit"] or "—"}
            values = tuple(fields[key] for key in self.signal_tree["columns"])
            rows[row["id"]] = values, (row["status"],)
        sync_rows(self.signal_tree, rows)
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
        universe = list(dict.fromkeys([*sorted(candidates, key=lambda symbol: (-abs(candidates[symbol]), symbol)),
                                       *open_by_symbol]))
        selected = self._records.get(self._selected_signal)
        values = universe or ["--"]
        if selected and selected["symbol"] not in values:
            values = [*values, selected["symbol"]]
        if self.symbol_picker.cget("values") != values:
            self.symbol_picker.configure(values=values)
        if self.symbol.get() not in values:
            self.symbol.set(values[0])
        effective = viking_strategy(self.settings)
        models = {}
        for symbol in universe:
            record = open_by_symbol.get(symbol)
            models[symbol] = preview(symbol, effective, self._status, self._market_cache, record)
            models[symbol]["signal_id"] = record["id"] if record else None
        self._preview_models = models

    def _candidate_volume(self):
        return (self._status.get("signal_volume") or {}).get("candidates") or {}

    def _render_market_board(self):
        models = self._preview_models
        candidates = self._candidate_volume()
        rows = {}
        for symbol, model in models.items():
            volume = f"{candidates[symbol]:+.1f}%" if symbol in candidates else "—"
            values = (symbol, money(model["price"]), f"{model['change']:+.2f}%" if model["change"] is not None else "--",
                volume, model["preview"], model["buy_ema"], model["sell_ema"], model["rsi"], model["whipsaw"])
            tag = "BUY" if model["decision_fresh"] and model["preview"].startswith("ĐẠT BUY") else "cached" if not model["live"] else ""
            rows[symbol] = values, (tag,) if tag else ()
        sync_rows(self.market_tree, rows)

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
            self._render_quote()

    def _select_symbol(self):
        self._selected_signal = None
        self._render_quote()

    def _render_quote(self):
        symbol = self.symbol.get()
        record = self._records.get(self._selected_signal)
        model = self._preview_models.get(symbol)
        if model is None or (record and model.get("signal_id") != record["id"]):
            model = preview(symbol, viking_strategy(self.settings), self._status, self._market_cache, record)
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
            stage = "ARM" if model["mfe"] + 1e-9 >= p.normal_arm_pct else "DYNAMIC"
            exit_lines.extend([f"ARM +{p.normal_arm_pct:g}%: {money(model['arm_price'])}",
                               f"{stage}: {money(model['protect'])} · MFE {model['mfe']:.2f}%"])
        self.preview_labels["exit"].configure(text="\n".join(exit_lines))

    def _toggle_scan(self):
        enabled = not self.signal_store.read()["scan_enabled"]
        self.signal_store.set_enabled(enabled)
        self.bridge.write_config(RuntimeConfig([], True, enabled))
        self._render_scan()

    def _render_scan(self, enabled=None):
        if enabled is None:
            enabled = self.signal_store.read()["scan_enabled"]
        label = "BOT ON" if enabled else "BOT OFF"
        if self.scan_button.cget("text") != label:
            self.scan_button.configure(text=label, fg_color="#187447" if enabled else self.BLUE)

    def _hide_popup(self, _event=None):
        top, self._active_popup = self._active_popup, None
        if top is not None and top.winfo_exists():
            top.withdraw()

    def _new_popup(self, title, geometry):
        from .windows import _window

        top = _window(self, window_title(title), geometry)
        top.withdraw()
        top.transient(self)
        top.configure(fg_color=self.BG)
        top.protocol("WM_DELETE_WINDOW", self._hide_popup)
        top.bind("<Escape>", lambda _event: self._hide_popup() or "break")

        def check_focus():
            if self._active_popup is top:
                focus = top.focus_get()
                if focus is None or focus.winfo_toplevel() is not top:
                    self._hide_popup()

        def forget(event):
            if event.widget is top and self._active_popup is top:
                self._active_popup = None

        top.bind("<FocusOut>", lambda _event: top.after_idle(check_focus), add="+")
        top.bind("<Destroy>", forget, add="+")
        return top

    def _show_popup(self, top):
        def show():
            if self._active_popup is not top:
                self._hide_popup()
            self._active_popup = top
            top.deiconify()
            top.lift(self)
            (top.focus_lastfor() or top).focus_force()

        # Let the opener's button press finish before arming click-away.
        top.after_idle(show)

    def _open_signal_settings(self):
        if self._settings_window and self._settings_window.winfo_exists():
            self._show_popup(self._settings_window)
            return
        top = self._settings_window = self._new_popup("THAM SỐ TÍN HIỆU", "405x380")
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
        buy_rsi = tk.BooleanVar(master=top, value=values["buy_rsi_enabled"])
        ctk.CTkCheckBox(top, text="Dùng RSI khi xét BUY", variable=buy_rsi, text_color=self.TEXT).grid(
            row=6, column=0, columnspan=2, sticky="w", padx=16, pady=5)
        error = self._label(top, "", 11, "#B91C1C", wraplength=365)
        error.grid(row=7, column=0, columnspan=2, padx=16)

        def save():
            try:
                settings = load_settings(self.account_id)
                parsed = VikingSignalParameters.parse({**settings.viking_signal,
                    **{key: field.get() for key, field in fields.items()}, "buy_rsi_enabled": buy_rsi.get()})
                settings.viking_signal = asdict(parsed)
                save_settings(settings, self.account_id)
            except (ValueError, OSError) as exc:
                error.configure(text=str(exc))
                return
            self.settings = settings
            top.destroy()
            self._render_signals()

        self._button(top, "LƯU THAM SỐ", save).grid(row=8, column=0, columnspan=2, sticky="ew", padx=16, pady=7)
        self._show_popup(top)

    def _open_connections(self):
        if self._connection_window and self._connection_window.winfo_exists():
            self._show_popup(self._connection_window)
            return
        top = self._connection_window = self._new_popup("KẾT NỐI DỮ LIỆU / TELEGRAM", "560x410")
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
        error = self._label(top, "", 11, "#B91C1C")
        error.pack(fill="x", padx=24)

        def save():
            changed = {key: field.get().strip() for key, field in fields.items() if key != "chat"}
            changed = {key: value for key, value in changed.items() if value != os.getenv(key, "")}
            try:
                settings = load_settings(self.account_id)
                settings.telegram_chat_id = fields["chat"].get().strip()
                settings.telegram_enabled = telegram_on.get()
                save_settings(settings, self.account_id)
                if changed:
                    config.update_env(changed)
            except OSError:
                self.logger.warning("Could not save signal connection settings")
                error.configure(text="Không lưu được kết nối. Thử lại sau.")
                return
            self.settings = settings
            top.destroy()
            if changed.keys() & {"DNSE_API_KEY", "DNSE_API_SECRET"}:
                self._stop_daemon()
                self._restart_at = 0
        self._button(top, "LƯU KẾT NỐI", save).pack(pady=5)
        self._show_popup(top)

    def _start_daemon(self):
        if not self.running or (self.daemon_process and self.daemon_process.poll() is None):
            return
        self._restart_at = time.monotonic() + 15
        try:
            self.daemon_process = subprocess.Popen(
                [sys.executable, "-m", "viking_v2.services.daemon", "--account", self.account_id, "--parent-pipe"],
                cwd=config.PROJECT_ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        except OSError as exc:
            self.daemon_process = None
            self.logger.warning("Could not start market daemon: %s", type(exc).__name__)
            return
        self._daemon_output_thread = capture_process_output(self.daemon_process, self.bridge.log_dir / "daemon-process.log")

    def _stop_daemon(self):
        process = self.daemon_process
        if process and process.stdin and not process.stdin.closed:
            try:
                process.stdin.close()
            except OSError:
                pass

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
            fault = type(exc).__name__
            if fault != self._poll_fault:
                self.logger.error("Signal dashboard refresh failed: %s", fault)
            self._poll_fault = fault
            self.notice_label.configure(text="Chưa đọc được trạng thái tín hiệu. Đang thử lại.")
        else:
            self._poll_fault = None
        finally:
            if self.running:
                self.after(750, self._poll)

    def _poll_state(self):
        if self._start_services_enabled and time.monotonic() >= self._restart_at:
            self._start_daemon()
        self.settings = load_settings(self.account_id)
        self._status = self.bridge.read_status()
        snapshot = self.signal_store.read()
        enabled = snapshot["scan_enabled"]
        self._render_signals(self.signal_store.records(snapshot))
        self._render_scan(enabled)
        status = self._status
        healthy = time.time() - float(status.get("heartbeat_at", 0) or 0) < 10 and status.get("daemon_status") == "RUNNING"
        phase = status.get('market_status', 'OFFLINE')
        self.session_label.configure(text=f"PHIÊN · {PHASES.get(phase, phase)}")
        token = os.getenv(self.settings.telegram_token_env, "")
        tele_ready = bool(self.settings.telegram_enabled and token and self.settings.telegram_chat_id)
        keys_ready = bool(os.getenv("DNSE_API_KEY") and os.getenv("DNSE_API_SECRET"))
        if not keys_ready:
            dnse_state = "Chưa nhập API Key/Secret"
        elif not healthy or phase in {"NOT_CONFIGURED", "OFFLINE"}:
            dnse_state = "Chờ kết nối"
        elif phase in {"CALENDAR_LOADING", "CALENDAR_UNKNOWN"}:
            dnse_state = PHASES[phase]
        else:
            dnse_state = "Đang cập nhật"
        self.health_label.configure(text=f"DNSE · {dnse_state}\nTelegram · {'Đã cấu hình' if tele_ready else 'Chưa bật / cấu hình'}")
        volume = status.get("signal_volume") or {}
        params = self.settings.viking_signal
        progress = (f"{volume.get('checked', 0)}/{volume.get('total', 100)} mã có kết quả · {volume['session']}"
                    if volume.get("session") else "Chờ đủ nến ngày DNSE")
        self.volume_label.configure(text=f"±{params['volume_pct']:g}% · {params['volume_sessions']} phiên mỗi nhóm\n{progress}")
        notice = "Vào KẾT NỐI để nhập API Key/Secret DNSE." if not keys_ready else "Tín hiệu tham chiếu qua Telegram"
        self.notice_label.configure(text=notice)
        if self._delivery_future is None or self._delivery_future.done():
            if tele_ready and self._start_services_enabled and enabled:
                self._delivery_future = self._delivery.submit(self._send_pending, token, self.settings.telegram_chat_id)

    def close(self):
        self.running = False
        self._stop_daemon()
        self._delivery.shutdown(wait=False, cancel_futures=True)
        self._account_lease.close()
        for handler in list(self.logger.handlers):
            self.logger.removeHandler(handler)
            handler.close()
        self.destroy()
