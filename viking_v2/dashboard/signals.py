"""Viking signal desk. Deliberately has no broker/order/execution objects."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import os
import re
import subprocess
import sys
import time
import tkinter as tk
from tkinter import ttk, font as tkfont

import customtkinter as ctk

from .. import config
from ..branding import window_title, footer_text, git_revision
from ..config import load_settings, save_settings
from ..connections.telegram import TelegramClient
from ..models import RuntimeConfig
from ..services.runtime import RuntimeBridge, setup_logging, capture_process_output
from ..services.signal_tracking import SignalTrackingStore, STATUSES, deliver_signal
from ..trading.durable import AccountLease
from ..trading.market import VN_TZ
from .display import initial_geometry, manage_window_display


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
        self.bridge.write_config(RuntimeConfig(self.settings.watchlist, True, self.signal_store.read()["scan_enabled"]))
        self.daemon_process = None
        self._daemon_output_thread = None
        self._delivery = ThreadPoolExecutor(max_workers=1, thread_name_prefix="viking-signal-telegram")
        self._delivery_future = None
        self._restart_at = 0
        self._start_services_enabled = start_services
        self._connection_window = None
        self._status = {}
        self.filter = tk.StringVar(value="Tất cả")
        self.symbol = tk.StringVar(value=next(iter(self.settings.watchlist), ""))
        self.title(window_title("TÍN HIỆU THAM CHIẾU"))
        self.geometry(initial_geometry(self, 1480, 880))
        self.minsize(1050, 640)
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
        return ctk.CTkButton(parent, text=text, command=command, fg_color=self.BLUE,
                            hover_color="#164A78", text_color="#FFFFFF", height=36, **kwargs)

    def _build_signal_layout(self):
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        left = ctk.CTkFrame(self, fg_color=self.SURFACE, width=290, corner_radius=0)
        left.grid(row=0, column=0, sticky="nsew")
        left.grid_propagate(False)
        self._label(left, "VIKING", 32, self.BLUE, anchor="w").pack(fill="x", padx=22, pady=(24, 0))
        self._label(left, "TRẠM TÍN HIỆU CKCS", 12, self.MUTED, anchor="w").pack(fill="x", padx=23)
        self.session_label = self._label(left, "PHIÊN · CHỜ DỮ LIỆU", 12, self.MUTED, anchor="w")
        self.session_label.pack(fill="x", padx=22, pady=(24, 5))
        self.health_label = self._label(left, "DNSE · --\nTelegram · --", 12, self.MUTED, anchor="w", justify="left")
        self.health_label.pack(fill="x", padx=22, pady=(0, 12))
        self.scan_button = self._button(left, "BẬT QUÉT", self._toggle_scan)
        self.scan_button.pack(fill="x", padx=20, pady=5)
        self._button(left, "KẾT NỐI", self._open_connections).pack(fill="x", padx=20, pady=5)
        self._label(left, "DANH SÁCH MÃ QUÉT", 13, self.MUTED, anchor="w").pack(fill="x", padx=22, pady=(22, 7))
        self.watchlist_box = ctk.CTkTextbox(left, height=140, font=("Segoe UI", 14),
                                          fg_color="#F1F5F9", text_color=self.TEXT, corner_radius=8, wrap="word")
        self.watchlist_box.pack(fill="x", padx=20)
        self.watchlist_box.insert("1.0", ", ".join(self.settings.watchlist))
        self._button(left, "LƯU DANH SÁCH", self._save_watchlist).pack(fill="x", padx=20, pady=(8, 5))
        self.symbol_picker = ctk.CTkOptionMenu(left, variable=self.symbol,
            values=self.settings.watchlist or ["--"], fg_color="#E2E8F0", button_color=self.BLUE,
            text_color=self.TEXT, command=lambda _: self._render_quote())
        self.symbol_picker.pack(fill="x", padx=20, pady=(22, 5))
        self.quote_label = self._label(left, "--", 30, self.BLUE)
        self.quote_label.pack(fill="x", padx=20)
        self.quote_time_label = self._label(left, "Giá tham chiếu", 11, self.MUTED)
        self.quote_time_label.pack(fill="x", padx=20)
        self._label(left, footer_text(git_revision()), 11, self.MUTED).pack(side="bottom", pady=14)

        main = ctk.CTkFrame(self, fg_color="transparent")
        main.grid(row=0, column=1, sticky="nsew", padx=22, pady=22)
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(3, weight=1)
        self._label(main, "BẢNG TÍN HIỆU", 25, self.TEXT, anchor="w").grid(row=0, column=0, sticky="w")
        self._label(main, "Chọn tín hiệu để theo dõi exit · EXIT kết thúc vòng theo dõi", 12,
                    self.MUTED, anchor="w").grid(row=1, column=0, sticky="w", pady=(2, 16))
        controls = ctk.CTkFrame(main, fg_color="transparent")
        controls.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        self.filter_picker = ctk.CTkOptionMenu(controls, variable=self.filter,
            values=["Tất cả", *STATUSES.values()], fg_color=self.BLUE,
            command=lambda _: self._render_signals())
        self.filter_picker.pack(side="left")
        self.count_label = self._label(controls, "", 12, self.MUTED)
        self.count_label.pack(side="right")
        surface = ctk.CTkFrame(main, fg_color=self.SURFACE, corner_radius=10)
        surface.grid(row=3, column=0, sticky="nsew")
        surface.grid_rowconfigure(0, weight=1)
        surface.grid_columnconfigure(0, weight=1)
        style = ttk.Style(self)
        style.theme_use("clam")
        scale = ctk.ScalingTracker.get_widget_scaling(self)
        style.configure("Signal.Treeview", background=self.SURFACE, fieldbackground=self.SURFACE,
            foreground=self.TEXT, rowheight=round(38 * scale), font=("Segoe UI", round(11 * scale)), borderwidth=0)
        style.configure("Signal.Treeview.Heading", background="#E8EEF5", foreground=self.TEXT,
            font=("Segoe UI", round(10 * scale), "bold"), padding=(8, round(10 * scale)), relief="flat")
        style.map("Signal.Treeview", background=[("selected", "#245D94")], foreground=[("selected", "#FFFFFF")])
        columns = ("symbol", "id", "entry_at", "entry_price", "last_price", "change", "status", "last_exit")
        self.signal_tree = ttk.Treeview(surface, columns=columns, show="headings", selectmode="extended", style="Signal.Treeview")
        heading_font = tkfont.Font(self, family="Segoe UI", size=round(10 * scale), weight="bold")
        for key, title, width in zip(columns,
                ("MÃ", "ID", "THỜI ĐIỂM ENTRY", "GIÁ ENTRY", "GIÁ HIỆN TẠI", "BIẾN ĐỘNG", "TRẠNG THÁI", "EXIT GẦN NHẤT"),
                (65, 85, 145, 100, 100, 90, 135, 100)):
            self.signal_tree.heading(key, text=title)
            minimum = heading_font.measure(title) + round(18 * scale)
            self.signal_tree.column(key, width=max(round(width * scale), minimum), minwidth=minimum,
                                    anchor="center", stretch=key in {"entry_at", "status"})
        self.signal_tree.tag_configure("FOLLOWING", background="#EFF8F3")
        self.signal_tree.tag_configure("PAUSED", background="#FFF7E6")
        self.signal_tree.tag_configure("CLOSED", foreground="#7C8B9C")
        self.signal_tree.grid(row=0, column=0, sticky="nsew", padx=8, pady=(8, 0))
        sy = ttk.Scrollbar(surface, orient="vertical", command=self.signal_tree.yview)
        sy.grid(row=0, column=1, sticky="ns", pady=8)
        sx = ttk.Scrollbar(surface, orient="horizontal", command=self.signal_tree.xview)
        sx.grid(row=1, column=0, sticky="ew", padx=8)
        self.signal_tree.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        self.signal_tree.bind("<Button-3>", self._context_menu)
        self.signal_tree.bind("<Control-a>", self._select_all)
        self.menu = tk.Menu(self, tearoff=False, bg="#FFFFFF", fg=self.TEXT, activebackground="#DCEAF7")
        for label, action in (("THEO DÕI / TIẾP TỤC", "FOLLOW"), ("TẠM NGỪNG BÁO", "PAUSE"), ("EXIT — KẾT THÚC", "EXIT")):
            self.menu.add_command(label=label, command=lambda a=action: self._transition(a))
        self.notice_label = self._label(main, "Chuột phải để thao tác · Ctrl/Shift để chọn nhiều tín hiệu", 12, self.MUTED, anchor="w")
        self.notice_label.grid(row=4, column=0, sticky="ew", pady=(12, 0))
        self._render_signals()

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
        visible = [row for row in records if self.filter.get() in {"Tất cả", STATUSES[row["status"]]}]
        desired = {row["id"] for row in visible}
        for key in self.signal_tree.get_children():
            if key not in desired:
                self.signal_tree.delete(key)
        for index, row in enumerate(visible):
            values = (row["symbol"], row["id"][:8], datetime.fromtimestamp(row["entry_at"], VN_TZ).strftime("%d/%m %H:%M:%S"),
                f"{row['entry_price'] * 1000:,.0f}", f"{row['last_price'] * 1000:,.0f}",
                f"{(row['last_price'] / row['entry_price'] - 1) * 100:+.2f}%", STATUSES[row["status"]], row["last_exit"] or "—")
            if self.signal_tree.exists(row["id"]):
                self.signal_tree.item(row["id"], values=values, tags=(row["status"],))
                self.signal_tree.move(row["id"], "", index)
            else:
                self.signal_tree.insert("", index, iid=row["id"], values=values, tags=(row["status"],))
        active = sum(row["status"] == "FOLLOWING" for row in records)
        self.count_label.configure(text=f"{len(self.settings.watchlist)} mã quét  ·  {active} đang theo dõi  ·  {len(records)} tín hiệu")

    def _render_quote(self):
        symbol = self.symbol.get()
        tick = (self._status.get("ticks") or {}).get(symbol) or (self._status.get("last_valid_ticks") or {}).get(symbol) or {}
        price = tick.get("price", 0) or 0
        self.quote_label.configure(text=f"{float(price) * 1000:,.0f}đ" if price else "--")
        self.quote_time_label.configure(text="Giá lưu / ngoài phiên" if tick.get("frozen") or tick.get("stale") else "Giá thị trường · DNSE")

    def _toggle_scan(self):
        enabled = not self.signal_store.read()["scan_enabled"]
        self.signal_store.set_enabled(enabled)
        self.bridge.write_config(RuntimeConfig(self.settings.watchlist, True, enabled))
        self._render_scan()

    def _render_scan(self):
        self.scan_button.configure(text="DỪNG QUÉT" if self.signal_store.read()["scan_enabled"] else "BẬT QUÉT")

    def _save_watchlist(self):
        symbols = list(dict.fromkeys(re.findall(r"[A-Z][A-Z0-9]{1,9}", self.watchlist_box.get("1.0", "end").upper())))
        settings = load_settings(self.account_id)
        settings.watchlist = symbols
        save_settings(settings, self.account_id)
        self.settings = settings
        self.bridge.write_config(RuntimeConfig(symbols, True, self.signal_store.read()["scan_enabled"]))
        self.symbol_picker.configure(values=symbols or ["--"])
        if self.symbol.get() not in symbols:
            self.symbol.set(next(iter(symbols), "--"))
        self.notice_label.configure(text=f"Đã lưu {len(symbols)} mã. Tín hiệu đang mở tiếp tục được theo dõi.")
        self._render_signals()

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
        self.session_label.configure(text=f"PHIÊN · {status.get('market_status', '--')}")
        token = os.getenv(self.settings.telegram_token_env, "")
        tele_ready = bool(self.settings.telegram_enabled and token and self.settings.telegram_chat_id)
        data_ready = healthy and status.get("market_status") not in {"NOT_CONFIGURED", "OFFLINE"}
        self.health_label.configure(text=f"DNSE · {'Đang cập nhật' if data_ready else 'Chờ kết nối'}\nTelegram · {'Đã cấu hình' if tele_ready else 'Chưa bật / cấu hình'}")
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
