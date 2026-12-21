"""Viking signal desk. Deliberately has no broker/order/execution objects."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
import os
import json
import math
import subprocess
import sys
import time
import tkinter as tk

import customtkinter as ctk

from .. import config
from ..branding import window_title
from ..config import VikingSignalParameters, load_settings, save_settings
from ..models import RuntimeConfig
from ..services.runtime import RuntimeBridge, setup_logging
from ..services.signal_tracking import SignalTrackingStore, simulation_return_pct, viking_strategy
from ..trading.durable import AccountLease
from ..trading.market import VN_TZ
from ..trading.validation import quote_is_fresh, timestamp_value
from .display import initial_geometry, manage_window_display
from .signal_panels import build_details_layout, build_history_layout, build_market_layout, sync_rows
from .signal_preview import preview, money, PHASES, number


SIMULATION_STATUS = {"NEW": "Mới", "FOLLOWING": "Theo dõi", "PAUSED": "Tạm ngừng", "CLOSED": "Đã kết thúc"}
CLOSE_LABELS = {"SL": "SL", "E": "EMA"}


class SignalApp(ctk.CTk):
    BG, SURFACE, TEXT, MUTED = "#F2F4F1", "#FFFFFF", "#202E28", "#536159"
    ACCENT, LINE = "#23604C", "#D6E0D8"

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
        self._restart_at = 0
        self._poll_fault = None
        self._start_services_enabled = start_services
        self._connection_window = None
        self._settings_window = None
        self._history_window = None
        self._market_panel = None
        self._details_panel = None
        self._active_panel = None
        self._status = {}
        self._market_cache = {}
        self._cache_mtime = None
        self._volume_refresh = 0
        self._selected_signal = None
        self._selected_symbol = ""
        self.title(window_title("Mô phỏng tín hiệu"))
        self.geometry(initial_geometry(self, 960, 650))
        self.minsize(560, 350)
        self.configure(fg_color=self.BG)
        manage_window_display(self)
        self._build_signal_layout()
        self.bind("<Escape>", self._hide_panel, add="+")
        self.protocol("WM_DELETE_WINDOW", self.close)
        if start_services:
            self.after(150, self._start_daemon)
        self.after(250, self._poll)

    def _label(self, parent, text, size=13, color=None, *, weight="normal", **kwargs):
        return ctk.CTkLabel(parent, text=text, font=("Segoe UI", size, weight), text_color=color or self.TEXT, **kwargs)

    def _button(self, parent, text, command, *, height=34, fg_color=None, hover_color="#184C3B", **kwargs):
        return ctk.CTkButton(parent, text=text, command=command, fg_color=fg_color or self.ACCENT,
                            hover_color=hover_color, text_color="#FFFFFF", height=height, corner_radius=0,
                            font=("Segoe UI", 14, "bold"), **kwargs)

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

    @staticmethod
    def _simulation_values(row):
        change = simulation_return_pct(row)
        pnl = f"{change:+.2f}%" if change is not None else "—"
        prices = f"{money(row['entry_price'])} → {money(row['last_price'])}"
        return row["symbol"], prices, pnl

    def _render_signals(self, snapshot=None):
        snapshot = self.signal_store.read() if snapshot is None else snapshot
        records = self.signal_store.records(snapshot)
        self._records = {row["id"]: row for row in records}
        rows = {row["id"]: ((*self._simulation_values(row), SIMULATION_STATUS[row["status"]]), (row["status"],))
                for row in records if row["status"] != "CLOSED"}
        sync_rows(self.signal_tree, rows)
        if self._history_window is not None and self._history_window.state() in {"normal", "zoomed"}:
            self._render_history(records)
        market_open = self._panel_visible(self._market_panel)
        details_open = self._panel_visible(self._details_panel)
        if market_open or details_open:
            self._refresh_market_cache()
        if market_open:
            self._render_market_board(records)
        if details_open:
            self._render_quote()

    def _render_history(self, records):
        closed = [row for row in records if row["status"] == "CLOSED"]
        closed.sort(key=lambda row: row.get("closed_at", row["entry_at"]), reverse=True)
        rows = {}
        for row in closed:
            stamp = datetime.fromtimestamp(row.get("closed_at", row["entry_at"]), VN_TZ).strftime("%d/%m %H:%M")
            reason = CLOSE_LABELS.get(row.get("close_reason"), "Thủ công")
            rows[row["id"]] = ((stamp, *self._simulation_values(row), reason), ())
        sync_rows(self.history_tree, rows)

    def _open_history(self):
        if self._history_window is None:
            self._history_window = self._new_popup("Lịch sử mô phỏng", "650x400")
            build_history_layout(self, self._history_window)
        self._show_popup(self._history_window)
        self._render_signals()

    def _open_history_details(self, event=None):
        if event is not None and event.type == tk.EventType.ButtonPress and not self.history_tree.identify_row(event.y):
            return
        selected = self.history_tree.selection()
        row = self._records.get(selected[0]) if selected else None
        if row:
            self._selected_signal, self._selected_symbol = row["id"], row["symbol"]
            self._history_window.withdraw()
            self._open_details()

    def _refresh_market_cache(self):
        path = self.bridge.market_cache_path
        try:
            modified = path.stat().st_mtime_ns
            if modified != self._cache_mtime:
                value = json.loads(path.read_text(encoding="utf-8-sig"))
                self._market_cache = value if isinstance(value, dict) else {}
                self._cache_mtime = modified
        except (OSError, ValueError):
            pass

    def _candidate_volume(self):
        return (self._status.get("signal_volume") or {}).get("candidates") or {}

    def _render_market_board(self, records):
        candidates = self._candidate_volume()
        open_signals = {row["symbol"]: row for row in records if row["status"] != "CLOSED"}
        symbols = dict.fromkeys([*sorted(candidates, key=lambda symbol: (-abs(candidates[symbol]), symbol)),
                                *open_signals])
        effective = viking_strategy(self.settings)
        rows = {}
        for symbol in symbols:
            model = preview(symbol, effective, self._status, self._market_cache, open_signals.get(symbol))
            volume = f"{candidates[symbol]:+.1f}%" if symbol in candidates else "—"
            values = (symbol, money(model["price"]), f"{model['change']:+.2f}%" if model["change"] is not None else "--",
                volume, self._preview_text(model["preview"]), model["buy_ema"], model["sell_ema"], model["rsi"], model["whipsaw"])
            tag = "BUY" if model["decision_fresh"] and model["preview"].startswith("ĐẠT BUY") else "cached" if not model["live"] else ""
            rows[symbol] = values, (tag,) if tag else ()
        sync_rows(self.market_tree, rows)
        self._render_volume_status(len(candidates))

    @staticmethod
    def _dnse_keys_ready():
        return bool(os.getenv("DNSE_API_KEY", "").strip() and os.getenv("DNSE_API_SECRET", "").strip())

    def _request_volume_scan(self):
        if not self._dnse_keys_ready():
            self._open_connections()
            return
        try:
            self._volume_refresh = self.bridge.request_volume_scan()
        except OSError:
            self.logger.warning("Could not request VN100 scan")
            self.volume_label.configure(text="Không gửi được yêu cầu quét VN100. Thử lại sau.")
            return
        self._render_volume_status(len(self._candidate_volume()))

    def _render_volume_status(self, matched):
        volume = self._status.get("signal_volume") or {}
        now = time.time()
        ready = self._dnse_keys_ready()
        running = bool(volume.get("checking"))
        pending = volume.get("refresh_pending") or self._volume_refresh > volume.get("completed_request", 0)
        checked, total = volume.get("checked", 0), volume.get("total", 100)
        countdown = max(0, math.ceil(volume.get("retry_at", 0) - now))
        if not ready:
            progress = "Thiếu API Key/Secret DNSE. Mở Kết nối để nhập."
        elif running:
            progress = f"Đang quét {volume.get('scanned', 0)}/{volume.get('scan_total', total)} mã"
        elif not self._daemon_healthy(self._status, now):
            progress = "Chờ bộ quét kết nối DNSE"
        elif self._status.get("market_status") in {"CALENDAR_LOADING", "CALENDAR_UNKNOWN"}:
            progress = "Chờ lịch phiên DNSE"
        elif not volume.get("session"):
            progress = "Chờ đủ nến ngày DNSE"
        elif pending:
            progress = f"Quét lại sau {countdown // 60}:{countdown % 60:02d}" if countdown else "Đã yêu cầu quét lại"
        else:
            progress = f"{matched} mã đạt · {checked}/{total} có dữ liệu"
            if checked < total and countdown:
                progress += f" · thử lại mã thiếu sau {countdown // 60}:{countdown % 60:02d}"
        params = self.settings.viking_signal
        self.volume_label.configure(text=f"{progress}\n±{params['volume_pct']:g}% · {params['volume_sessions']} phiên mỗi nhóm")
        label = "Quét"
        if ready:
            if running:
                label = "Đang quét"
            elif pending:
                label = "Đã yêu cầu"
            elif checked:
                label = "Quét lại"
        self.volume_scan_button.configure(text=label, state="disabled" if ready and (running or pending) else "normal")

    def _panel_visible(self, panel):
        return panel is not None and self._active_panel is panel

    @staticmethod
    def _preview_text(text):
        return (text.replace("ĐÃ EXIT", "ĐÃ KẾT THÚC").replace("BUY", "VÀO")
                .replace("EXIT", "THOÁT").replace("GIỜ MUA", "GIỜ VÀO"))

    def _open_market(self):
        if self._market_panel is None:
            self._market_panel = ctk.CTkFrame(self.panel_content, fg_color=self.SURFACE, corner_radius=0)
            build_market_layout(self, self._market_panel)
        self._show_panel(self._market_panel, "VN100")
        self._refresh_market_cache()
        self._render_market_board(self._records.values())

    def _open_details(self):
        if not self._selected_symbol:
            return
        if self._details_panel is None:
            self._details_panel = self._scroll_panel()
            build_details_layout(self, self._details_panel)
        self._show_panel(self._details_panel, self._selected_symbol)
        self._refresh_market_cache()
        self._render_quote()

    def _select_market(self, _event=None):
        selected = self.market_tree.selection()
        if selected:
            self._selected_symbol = selected[0]
            self._selected_signal = None
            if self._panel_visible(self._details_panel):
                self._render_quote()
        return bool(selected)

    def _select_signal(self, _event=None):
        selected = self.signal_tree.selection()
        record = self._records.get(selected[0]) if selected else None
        if record:
            self._selected_signal = record["id"]
            self._selected_symbol = record["symbol"]
            if self._panel_visible(self._details_panel):
                self._render_quote()
        return bool(record)

    def _open_signal_details(self, event=None):
        if (event is None or event.type != tk.EventType.ButtonPress or self.signal_tree.identify_row(event.y)) and self._select_signal():
            self._open_details()

    def _open_market_details(self, event=None):
        if (event is None or event.type != tk.EventType.ButtonPress or self.market_tree.identify_row(event.y)) and self._select_market():
            self._open_details()

    def _render_quote(self):
        symbol = self._selected_symbol
        record = self._records.get(self._selected_signal)
        if record is None:
            record = next((row for row in self._records.values()
                           if row["symbol"] == symbol and row["status"] != "CLOSED"), None)
        model = preview(symbol, viking_strategy(self.settings), self._status, self._market_cache, record)
        self.panel_title.configure(text=symbol)
        visible_price = record["last_price"] if record else model["price"]
        change = simulation_return_pct(record) if record else model["change"]
        color = self.ACCENT if (change or 0) > 0 else "#A23434" if (change or 0) < 0 else self.MUTED
        self.quote_label.configure(text=f"{money(visible_price)} đ" if visible_price else "--")
        change_text = f"{change:+.2f}%" if change is not None else ""
        self.change_label.configure(text=f"P/L {change_text}" if record and change_text else change_text,
                                    text_color=color)
        for key, label in self.quote_metrics.items():
            value = model.get(key)
            label.configure(text=f"{int(value):,}" if key == "volume" and number(value) is not None else money(value))
        p = model["params"]
        source = f"{model['source']} · {model['phase']}"
        if record:
            price_at = datetime.fromtimestamp(record["observed_at"], VN_TZ).strftime("%d/%m %H:%M")
            source = f"Giá ghi lúc {price_at} · #{record['id'][:8]}"
            if record.get("close_reason") in CLOSE_LABELS:
                source += f" · Chốt {CLOSE_LABELS[record['close_reason']]}"
            elif record["last_exit"]:
                stage = "DYNAMIC" if record["last_exit"] == "DYN" else record["last_exit"]
                source += f" · Báo thoát {stage}"
        self.preview_source.configure(text=source)
        scope = f"{p.buy_ema_cross_mode} · {p.buy_ema_cross_sessions} phiên"
        self.preview_labels["entry"].configure(text=(f"{self._preview_text(model['preview'])}\n{model['cross']}\n"
            f"{scope} · {p.buy_window_start if p.buy_window_enabled else 'Cả phiên'}"))
        atr = f"{model['atr_pct']:.2f}%" if number(model["atr_pct"]) is not None else "--"
        self.preview_labels["indicators"].configure(text=(f"EMA vào {p.buy_ema_fast}/{p.buy_ema_slow}   {model['buy_ema']}\n"
            f"EMA thoát {p.sell_ema_fast}/{p.sell_ema_slow}   {model['sell_ema']}\nRSI {p.rsi_period}   {model['rsi']}\nATR14   {atr}"))
        confirmation = model["confirmation"]
        confirm = (f"{confirmation.get('minutes_held', 0):g}/{p.buy_confirmation_minutes} phút"
                   if p.buy_confirmation_enabled else "Tắt")
        self.preview_labels["whipsaw"].configure(text=(f"WHIPSAW {model['whipsaw']} · {p.whipsaw_x} phiên\n"
            f"Lọc WHIPSAW   {'Bật' if p.whipsaw_enabled else 'Tắt'}\nXác nhận vào   {confirm}\n"
            f"RSI vào {'bật' if p.buy_signal_use_rsi else 'tắt'} · thoát {'bật' if p.sell_signal_use_rsi else 'tắt'}"))
        modes = model["settings"].bot_em_modes
        reference = "Giá vào" if model["tracked"] else "Theo giá đang xem"
        exit_lines = [f"{reference}: {money(model['entry_price'])}"]
        if model["settings"].bot_sl_enabled:
            exit_lines.append(f"SL {model['sl_pct']:g}%: {money(model['sl'])}")
        if "IND_EXIT" in modes:
            exit_lines.append(f"Thoát khi EMA {p.sell_ema_fast} < EMA {p.sell_ema_slow}")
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
            self.scan_button.configure(text=label, fg_color=self.ACCENT if enabled else self.TEXT,
                                       hover_color="#184C3B" if enabled else "#384941")

    def _scroll_panel(self):
        return ctk.CTkScrollableFrame(self.panel_content, fg_color=self.SURFACE, corner_radius=0,
                                      width=0, height=0)

    def _new_popup(self, title, geometry):
        from .windows import _window

        top = _window(self, window_title(title), geometry)
        top.configure(fg_color=self.SURFACE)
        top.protocol("WM_DELETE_WINDOW", top.withdraw)
        top.bind("<Escape>", lambda _event: top.withdraw())
        return top

    @staticmethod
    def _show_popup(window):
        window.deiconify()
        window.lift()

    def _hide_panel(self, _event=None):
        if self._active_panel is not None:
            self._active_panel.pack_forget()
            self._active_panel = None
        self.inline_panel.grid_remove()
        self.right.grid_rowconfigure(2, weight=0)
        self.signal_tree.configure(height=6)

    def _show_panel(self, panel, title):
        if self._panel_visible(panel):
            return
        self._hide_panel()
        self._active_panel = panel
        self.panel_title.configure(text=title)
        self.inline_panel.grid(row=2, column=0, sticky="nsew", pady=(6, 0))
        self.right.grid_rowconfigure(2, weight=3)
        self.signal_tree.configure(height=3)
        panel.pack(fill="both", expand=True)

    def _open_signal_settings(self):
        if self._settings_window is not None:
            self._show_popup(self._settings_window)
            return
        top = self._settings_window = self._new_popup("Tham số tín hiệu", "720x430")
        top.minsize(560, 300)
        top.grid_rowconfigure(0, weight=1)
        values = load_settings(self.account_id).viking_signal
        form = ctk.CTkScrollableFrame(top, fg_color=self.SURFACE, corner_radius=0, width=0, height=0,
                                      scrollbar_button_color=self.LINE)
        form.grid(row=0, column=0, sticky="nsew", padx=(16, 8), pady=(12, 0))
        form.grid_columnconfigure((0, 1), weight=1, uniform="parameter_group")
        fields = {}

        def group(title, row, column, items, *, rowspan=1):
            pane = ctk.CTkFrame(form, fg_color="transparent")
            pane.grid(row=row, column=column, rowspan=rowspan, sticky="new", padx=(0, 16), pady=(0, 14))
            pane.grid_columnconfigure(0, weight=1)
            self._label(pane, title, 17, weight="bold", anchor="w").grid(row=0, columnspan=3, sticky="ew")
            ctk.CTkFrame(pane, fg_color=self.LINE, height=1, corner_radius=0).grid(
                row=1, columnspan=3, sticky="ew", pady=(3, 5))
            for index, (key, label, unit) in enumerate(items, start=2):
                self._label(pane, label, 14).grid(row=index, column=0, sticky="w", pady=3)
                field = fields[key] = ctk.CTkEntry(pane, width=76, height=30, corner_radius=0,
                                                  border_width=1, border_color=self.LINE, font=("Segoe UI", 14))
                field.insert(0, str(values[key]).removesuffix(".0"))
                field.grid(row=index, column=1, padx=(8, 6), pady=3)
                self._label(pane, unit, 12, self.MUTED, width=56, anchor="w").grid(row=index, column=2, sticky="w")
            return pane

        volume = group("Lọc VN100", 0, 0, (
            ("volume_sessions", "Số phiên mỗi nhóm", "phiên"),
            ("volume_pct", "Ngưỡng lệch volume", "%"),
        ))
        self._label(volume, "So hai nhóm phiên đã đóng, cả tăng và giảm.", 12, self.MUTED,
                    anchor="w", justify="left", wraplength=265).grid(
            row=4, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        entry = group("Điểm vào", 1, 0, (
            ("ema_fast", "EMA nhanh", "phiên"),
            ("ema_slow", "EMA chậm", "phiên"),
            ("buy_start", "Xét vào từ", "HH:MM"),
        ))
        buy_rsi = tk.BooleanVar(master=top, value=values["buy_rsi_enabled"])
        ctk.CTkCheckBox(entry, text="Dùng RSI khi xét vào", variable=buy_rsi, text_color=self.TEXT,
                       fg_color=self.ACCENT, hover_color=self.ACCENT, corner_radius=0, font=("Segoe UI", 14)).grid(
            row=5, column=0, columnspan=3, sticky="w", pady=(7, 0))
        protection = group("Điểm thoát", 0, 1, (
            ("sl_pct", "SL từ giá vào", "% giảm"),
            ("dynamic_retention_pct", "DYNAMIC giữ lãi đỉnh", "%"),
            ("protect_step_pct", "Bước lùi bảo vệ", "%"),
            ("arm_pct", "ARM tiếp quản từ", "% lãi"),
        ), rowspan=2)
        self._label(protection, "SL hoặc EMA chốt mô phỏng.\nDYNAMIC lùi theo % giá.\nARM lùi theo điểm % lãi.",
                    12, self.MUTED, anchor="w", justify="left", wraplength=265).grid(
            row=6, column=0, columnspan=3, sticky="ew", pady=(7, 0))

        footer = ctk.CTkFrame(top, fg_color=self.BG, corner_radius=0)
        footer.grid(row=1, column=0, sticky="ew")
        feedback = self._label(footer, "Điểm vào và thoát áp dụng cho tín hiệu mới.",
                               12, self.MUTED, anchor="w", justify="left", wraplength=320)

        def save():
            try:
                settings = load_settings(self.account_id)
                parsed = VikingSignalParameters.parse({**settings.viking_signal,
                    **{key: field.get() for key, field in fields.items()}, "buy_rsi_enabled": buy_rsi.get()})
                settings.viking_signal = asdict(parsed)
                save_settings(settings, self.account_id)
            except (ValueError, OSError) as exc:
                feedback.configure(text=str(exc), text_color="#B91C1C")
                return
            self.settings = settings
            top.destroy()
            self._settings_window = None
            self._render_signals()

        self._button(footer, "Lưu tham số", save, width=132).pack(side="right", padx=16, pady=10)
        feedback.pack(side="left", fill="x", expand=True, padx=(16, 0))
        self._show_popup(top)

    def _open_connections(self):
        if self._connection_window is not None:
            self._show_popup(self._connection_window)
            return
        top = self._connection_window = self._new_popup("Kết nối", "445x420")
        fields = {}
        for title, key, value, secret in (
            ("DNSE API Key", "DNSE_API_KEY", os.getenv("DNSE_API_KEY", ""), True),
            ("DNSE API Secret", "DNSE_API_SECRET", os.getenv("DNSE_API_SECRET", ""), True),
            ("Telegram bot token", self.settings.telegram_token_env, os.getenv(self.settings.telegram_token_env, ""), True),
            ("Telegram chat ID", "chat", self.settings.telegram_chat_id, False)):
            self._label(top, title, 12).pack(anchor="w", padx=24, pady=(10, 2))
            field = ctk.CTkEntry(top, width=300, show="*" if secret else "", text_color=self.TEXT,
                                 fg_color=self.SURFACE, corner_radius=0, border_width=1, border_color=self.LINE)
            field.insert(0, value)
            field.pack(fill="x", padx=24)
            fields[key] = field
        telegram_on = tk.BooleanVar(value=self.settings.telegram_enabled)
        ctk.CTkCheckBox(top, text="Bật thông báo Telegram", variable=telegram_on,
                       text_color=self.TEXT, fg_color=self.ACCENT, hover_color=self.ACCENT, corner_radius=0).pack(
                           anchor="w", padx=24, pady=12)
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
            self._connection_window = None
        self._button(top, "Lưu kết nối", save).pack(pady=5)
        self._show_popup(top)

    def _start_daemon(self):
        if not self.running or (self.daemon_process and self.daemon_process.poll() is None):
            return
        if self._daemon_healthy(self.bridge.read_status(), time.time()):
            return  # A detached worker is already serving this workspace.
        self._restart_at = time.monotonic() + 15
        try:
            self.daemon_process = subprocess.Popen(
                [sys.executable, "-m", "viking_v2.services.daemon", "--account", self.account_id,
                 "--parent-pipe", "--desktop-managed"],
                cwd=config.PROJECT_ROOT, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                env={**os.environ, "PYTHONIOENCODING": "utf-8", "MONEY_HUNTER_DAEMON_CAPTURED": "1"})
        except OSError as exc:
            self.daemon_process = None
            self.logger.warning("Could not start market daemon: %s", type(exc).__name__)
            return
    def _release_daemon(self):
        process = self.daemon_process
        if process and process.stdin and not process.stdin.closed:
            try:
                process.stdin.close()
            except OSError:
                pass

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
        self._render_signals(snapshot)
        self._render_scan(snapshot["scan_enabled"])
        self._render_health(snapshot)
        self.notice_label.configure(text="")

    @staticmethod
    def _daemon_healthy(status, now):
        return status.get("daemon_status") == "RUNNING" and -2 <= now - float(status.get("heartbeat_at", 0) or 0) < 10

    def _render_health(self, snapshot):
        status = self._status
        phase = status.get("market_status", "OFFLINE")
        now = time.time()
        quotes = [timestamp_value(tick.get("received_at", tick.get("timestamp")))
                  for symbol, tick in (status.get("ticks") or {}).items()
                  if quote_is_fresh(tick, symbol, now=now)]
        if not self._dnse_keys_ready():
            dnse_state = "Thiếu API Key/Secret"
        elif not self._daemon_healthy(status, now) or phase in {"NOT_CONFIGURED", "OFFLINE"}:
            dnse_state = "Chờ kết nối"
        elif quotes:
            dnse_state = datetime.fromtimestamp(max(quotes), VN_TZ).strftime("%H:%M:%S")
        else:
            dnse_state = "Chờ giá" if phase in {"ATO", "OPEN", "ATC"} else PHASES.get(phase, phase)
        events = snapshot["outbox"].values()
        last_sent = max((event.get("sent_at", 0) for event in events), default=0)
        if not self.settings.telegram_enabled:
            telegram_state = "tắt"
        elif not os.getenv(self.settings.telegram_token_env) or not self.settings.telegram_chat_id:
            telegram_state = "thiếu cấu hình"
        elif snapshot["scan_enabled"] and any(
            event.get("retry_at", 0) > now and not event.get("lease")
            and self.signal_store.eligible(event, snapshot["signals"].get(event["signal_id"]), now)
            for event in events
        ):
            telegram_state = "đang chờ thử lại"
        elif last_sent:
            telegram_state = "đã gửi " + datetime.fromtimestamp(last_sent, VN_TZ).strftime("%d/%m %H:%M")
        else:
            telegram_state = "đã cấu hình"
        self.health_label.configure(text=f"DNSE: {dnse_state}  ·  Telegram: {telegram_state}")

    def close(self):
        self.running = False
        self._release_daemon()
        self._account_lease.close()
        for handler in list(self.logger.handlers):
            self.logger.removeHandler(handler)
            handler.close()
        self.destroy()
