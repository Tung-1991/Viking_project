"""Viking signal desk. Deliberately has no broker/order/execution objects."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
import os
import json
import math
from queue import Empty, SimpleQueue
import subprocess
import sys
from threading import Thread
import time
import tkinter as tk
from tkinter import filedialog, messagebox

import customtkinter as ctk

from .. import config
from ..branding import window_title
from ..config import AppSettings, VikingSignalParameters, load_settings, save_settings
from ..connections.telegram import TelegramClient, telegram_problem
from ..models import RuntimeConfig
from ..services.runtime import RuntimeBridge, setup_logging
from ..services.signal_tracking import PROTECTION_KINDS, SignalTrackingStore, simulation_return_pct, viking_strategy, digest_due_at
from ..services.signal_sessions import SignalSessionArchive, session_day
from ..services.signal_volume import ranked_candidates, watchlist_message
from ..services.volume_scanner import VN100_SYMBOLS_BY_MARKET_CAP, export_watchlist_results
from ..trading.durable import AccountLease
from ..trading.market import VN_TZ
from ..trading.validation import quote_is_fresh, timestamp_value
from .display import initial_geometry, manage_window_display
from .signal_panels import MARKET_COLUMNS, build_history_layout, sync_rows, tree
from .signal_preview import preview, volume_averages, money, PHASES, number


SIMULATION_STATUS = {"NEW": "Mới · chưa báo thoát", "FOLLOWING": "Đang báo thoát", "PAUSED": "Tạm ngừng báo", "CLOSED": "Đã EXIT"}
CLOSE_LABELS = {"SL": "SL", "E": "E · EMA", "MANUAL": "EXIT tay"}
MARKET_SORT_LABELS = {"absolute": "|KL ±%|", "descending": "KL ±% ↓", "ascending": "KL ±% ↑"}
MARKET_PRICE_FIELDS = ("price", "sl", "dynamic", "arm")
MARKET_DISPLAY_FORMAT = {**dict.fromkeys((*MARKET_PRICE_FIELDS, "previous_average", "recent_average"), ",d"), "change": "+.2%", "volume_change": "+.1%"}
MARKET_EXCEL_FORMAT = {**dict.fromkeys((*MARKET_PRICE_FIELDS, "previous_average", "recent_average"), "#,##0"),
    "change": "+0.00%;[Red]-0.00%;0.00%", "volume_change": "+0.0%;[Red]-0.0%;0.0%"}


def tracked_rows(records, mode):
    """One latest cycle per symbol by default; never hide a closed symbol."""
    records = sorted(records, key=lambda row: row["entry_at"], reverse=True)
    if mode == "Đang mở":
        return [row for row in records if row["status"] != "CLOSED"]
    if mode == "Đã EXIT":
        return sorted((row for row in records if row["status"] == "CLOSED"),
                      key=lambda row: row.get("closed_at", row["entry_at"]), reverse=True)
    if mode == "Tất cả lượt":
        return records
    latest = {}
    for row in records:
        previous = latest.get(row["symbol"])
        if previous is None or (previous["status"] == "CLOSED" and row["status"] != "CLOSED"):
            latest[row["symbol"]] = row
    return sorted(latest.values(), key=lambda row: (row["status"] == "CLOSED", -row.get("closed_at", row["entry_at"])))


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
        self.session_archive = SignalSessionArchive(self.bridge.root)
        self.logger = setup_logging(self.bridge.log_dir, "ui")
        self.bridge.write_config(RuntimeConfig([], True, self.signal_store.read()["scan_enabled"]))
        self.daemon_process = None
        self._restart_at = 0
        self._poll_fault = None
        self._start_services_enabled = start_services
        self._connection_window = None
        self._settings_window = None
        self._history_window = None
        self._notification_window = None
        self._session_day = ""
        self._archived_view = {}
        self._session_days = []
        self._session_choices = []
        self._session_options_at = 0
        self._list_mode = "market"
        self._status = self.bridge.read_status()
        self._market_cache = {}
        self._market_export_rows = []
        self._market_sort = "absolute"
        self._cache_mtime = None
        self._volume_refresh = 0
        self._sending_market_telegram = False
        self._selected_signal = None
        self._selected_symbol = ""
        self._selected_history = None
        self.title(window_title("Mô phỏng tín hiệu"))
        self.geometry(initial_geometry(self, 1440, 800))
        self.minsize(640, 440)
        self.configure(fg_color=self.BG)
        manage_window_display(self)
        self._build_signal_layout()
        self._open_market()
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
        if self._session_day:
            return "break"
        key = self.signal_tree.identify_row(event.y)
        if not key:
            return "break"
        if key not in self.signal_tree.selection():
            self.signal_tree.selection_set(key)
        editable = any(self._records.get(item, {}).get("status") in {"NEW", "FOLLOWING", "PAUSED"}
                       for item in self.signal_tree.selection())
        for index in range(3):
            self.menu.entryconfigure(index, state="normal" if editable else "disabled")
        self.menu.tk_popup(event.x_root, event.y_root)
        self.menu.grab_release()
        return "break"

    def _transition(self, action):
        if self._session_day:
            return
        self.signal_store.transition(self.signal_tree.selection(), action)
        self._render_signals()

    @staticmethod
    def _simulation_values(row):
        change = simulation_return_pct(row)
        pnl = f"{change:+.2f}%" if change is not None else "—"
        prices = f"{money(row['entry_price'])} → {money(row['last_price'])}"
        return row["symbol"], prices, pnl

    @staticmethod
    def _stamp(value):
        return datetime.fromtimestamp(value, VN_TZ).strftime("%d/%m/%Y %H:%M") if value else "—"

    def _select_session(self, value):
        day = "" if value == "Hiện tại" else value
        archived = self.session_archive.read(day) if day else {}
        history_only = bool(day and not archived and day in self._session_days)
        if day and not archived and not history_only:
            self.session_choice.set(self._session_day or "Hiện tại")
            return
        if history_only:
            # The ledger predates session capture. Expose the recorded events,
            # never manufacture an old quote/watchlist snapshot from today's bars.
            archived = {"day": day, "captured_at": None, "status": {}, "cache": {},
                        "records": [], "history_only": True}
        elif archived:
            archived["settings"] = AppSettings.from_dict({**self.settings.to_dict(), **archived["strategy"]})
        self._session_day, self._archived_view = day, archived
        self._selected_signal, self._selected_symbol = None, ""
        self._selected_history = None
        self.signal_tree.selection_remove(self.signal_tree.selection())
        self.market_tree.selection_remove(self.market_tree.selection())
        self.session_choice.set(day or "Hiện tại")
        self._render_signals()
        if history_only:
            self._open_history()

    def _move_session(self, offset):
        choices = self._session_choices
        current = self._session_day or "Hiện tại"
        if current in choices:
            target = choices.index(current) + offset
            if 0 <= target < len(choices):
                self._select_session(choices[target])

    def _view_data(self):
        if self._session_day:
            view = self._archived_view
            if view.get("history_only"):
                return {}, {}, viking_strategy(self.settings), None
            return view["status"], view["cache"], view["settings"], view["captured_at"]
        return self._status, self._market_cache, viking_strategy(self.settings), None

    def _update_session_controls(self, records):
        now = time.time()
        if now >= self._session_options_at:
            self._session_options_at = now + 15
            today = session_day(now)
            ledger_days = {session_day(row["entry_at"]) for row in records}
            ledger_days.update(session_day(row["closed_at"]) for row in records if row.get("closed_at"))
            ledger_days.update(session_day(event["observed_at"]) for row in records for event in row.get("protection_history", []))
            self._session_days = sorted((day for day in set(self.session_archive.days()) | ledger_days if day < today), reverse=True)
            choices = ["Hiện tại", *self._session_days]
            if choices != self._session_choices:
                self._session_choices = choices
                self.session_choice.configure(values=choices)
        choices = self._session_choices
        index = choices.index(self._session_day or "Hiện tại") if (self._session_day or "Hiện tại") in choices else 0
        self.session_back.configure(state="normal" if index + 1 < len(choices) else "disabled")
        self.session_next.configure(state="normal" if index else "disabled")
        day = self._session_day or session_day(now)
        entries = sum(session_day(row["entry_at"]) == day for row in records)
        exits = sum(bool(row.get("closed_at") and session_day(row["closed_at"]) == day) for row in records)
        prefix = ("LỊCH SỬ · chưa lưu bản chụp" if self._archived_view.get("history_only") else
                  f"BẢN LƯU · {self._stamp(self._archived_view['captured_at'])}" if self._session_day else "TRỰC TIẾP")
        self.session_summary.configure(text=f"{prefix}  |  Vào {entries} · Thoát {exits}")

    def _tracked_values(self, row, view_data):
        status, cache, settings, observed = view_data
        closed = row["status"] == "CLOSED"
        model = {} if closed else preview(row["symbol"], settings, status, cache, row, now=observed)
        _, _, pnl = self._simulation_values(row)
        return (row["symbol"], self._stamp(row["entry_at"]), money(row["entry_price"]), money(row["last_price"]), pnl,
                SIMULATION_STATUS[row["status"]], self._stamp(row.get("closed_at")),
                CLOSE_LABELS.get(row.get("close_reason"), "—"), money(model.get("watch_sl")), money(model.get("watch_dynamic")),
                money(model.get("watch_arm")), self._stamp(row.get("observed_at")))

    def _render_signals(self, snapshot=None):
        snapshot = self.signal_store.read() if snapshot is None else snapshot
        self._scan_enabled = snapshot["scan_enabled"]
        records = self.signal_store.records(snapshot)
        self._live_records = {row["id"]: row for row in records}
        view_records = self._archived_view["records"] if self._session_day else records
        self._records = {row["id"]: row for row in view_records}
        self._update_session_controls(records)
        self._refresh_market_cache()
        view_data = self._view_data()
        mode = self.tracked_filter.get()
        latest = tracked_rows(view_records, "Tất cả mã")
        visible = latest if mode == "Tất cả mã" else tracked_rows(view_records, mode)
        open_count = sum(row["status"] != "CLOSED" for row in latest)
        self.tracked_summary.configure(text=f"{len(latest)} mã · {open_count} mở · {len(latest)-open_count} đã EXIT · {len(view_records)} lượt")
        rows = {row["id"]: (self._tracked_values(row, view_data), (row["status"],))
                for row in visible}
        sync_rows(self.signal_tree, rows)
        if self._history_window is not None and self._history_window.state() in {"normal", "zoomed"}:
            self._render_history(records, snapshot["outbox"])
        if self._notification_window is not None and self._notification_window.state() in {"normal", "zoomed"}:
            self._render_notifications(snapshot)
        showing_market = self._list_mode == "market"
        if showing_market:
            self._render_market_board(view_records)
        tree = self.market_tree if showing_market else self.signal_tree
        if not showing_market and not self._selected_history and self._selected_signal not in rows:
            self._selected_signal, self._selected_symbol = None, ""
        if not self._selected_symbol and (keys := tree.get_children()):
            key = (tree.selection() or keys)[0]
            self._selected_signal = None if showing_market else key
            self._selected_symbol = key if showing_market else self._records[key]["symbol"]
            if not tree.selection():
                tree.selection_set(key)
        self._render_quote()

    def _render_history(self, records, outbox):
        events = {}
        delivery = {}
        for event in outbox.values():
            delivery[(event["signal_id"], event["kind"], event["observed_at"])] = event
            if event["kind"] in PROTECTION_KINDS:
                events.setdefault(event["signal_id"], {})[event["id"]] = event
        items = []
        for row in records:
            items.append((row["entry_at"], f"{row['id']}|ENTRY", {**row, "last_price": row["entry_price"]}, "ENTRY", "BUY"))
            if row["status"] == "CLOSED":
                items.append((row.get("closed_at", row["entry_at"]), row["id"], row,
                              CLOSE_LABELS.get(row.get("close_reason"), "EXIT tay"), row.get("close_reason")))
            protection = events.get(row["id"], {})
            protection.update({event["id"]: event for event in row.get("protection_history", [])})
            for event in protection.values():
                label = "DYNAMIC" if event["kind"] == "DYN" else event["kind"]
                items.append((event["observed_at"], f"{row['id']}|{event['id']}",
                              {**row, "last_price": event["price"]}, f"{label} · Lượt {event['occurrence']}", event["kind"]))
        rows = {}
        self._history_events = {}
        for when, key, row, reason, kind in sorted(items, key=lambda item: item[0], reverse=True):
            if self._session_day and session_day(when) != self._session_day:
                continue
            _, _, pnl = self._simulation_values(row)
            event = delivery.get((row["id"], kind, when))
            notice = self._notification_state(event, row) if event else "Không gửi"
            rows[key] = ((self._stamp(when), row["symbol"], self._stamp(row["entry_at"]), money(row["entry_price"]),
                          money(row["last_price"]), pnl, reason, notice), ())
            self._history_events[key] = (when, row, reason, kind)
        sync_rows(self.history_tree, rows)
        self._history_export_rows = [values for values, _ in rows.values()]

    def _open_history(self):
        if self._history_window is None:
            self._history_window = self._new_popup("Lịch sử tín hiệu", "1100x560")
            build_history_layout(self, self._history_window)
        self._show_popup(self._history_window)
        self._render_signals()

    def _export_history(self):
        if not getattr(self, "_history_export_rows", []):
            return
        destination = filedialog.asksaveasfilename(parent=self._history_window, defaultextension=".xlsx",
            initialfile=f"Viking_LichSu_{self._session_day or 'TatCa'}.xlsx", filetypes=[("Excel", "*.xlsx")])
        if destination:
            headers = tuple(self.history_tree.heading(key, "text") for key in self.history_tree["columns"])
            try:
                export_watchlist_results(destination, headers, self._history_export_rows, {})
            except (OSError, RuntimeError) as exc:
                messagebox.showerror("Xuất lịch sử", str(exc), parent=self._history_window)

    def _notification_state(self, event, row):
        if event.get("sent_at"):
            return "Đã gửi " + self._stamp(event["sent_at"])
        if event.get("retired") or not self.signal_store.digest_eligible(event, row, time.time()):
            return "Không gửi / hết hạn"
        if event.get("problem"):
            return "Lỗi · chờ thử lại"
        return "Chờ " + self._stamp(max(digest_due_at(event["observed_at"]), event.get("retry_at", 0)))

    def _open_notifications(self):
        if self._notification_window is None:
            self._notification_window = self._new_popup("Thông báo Telegram", "1000x540")
            self.notification_label = self._label(self._notification_window, "", 14, anchor="w")
            self.notification_label.pack(fill="x", padx=12, pady=8)
            self.notification_tree = tree(self, self._notification_window, (("time", "Phát sinh", 135),
                ("symbol", "Mã", 65), ("kind", "Sự kiện", 100), ("price", "Giá", 82),
                ("due", "Dự kiến gửi", 135), ("state", "Trạng thái", 200), ("message_id", "ID bản tin", 90),
                ("problem", "Chi tiết", 180)), height=12)
        self._show_popup(self._notification_window)
        self._render_notifications(self.signal_store.read())

    def _render_notifications(self, snapshot):
        rows = {}
        for event in sorted(snapshot["outbox"].values(), key=lambda item: item["observed_at"], reverse=True):
            if self._session_day and session_day(event["observed_at"]) != self._session_day:
                continue
            row = snapshot["signals"].get(event["signal_id"])
            rows[event["id"]] = ((self._stamp(event["observed_at"]), row["symbol"] if row else "VN100", event["kind"],
                money(event.get("price")), self._stamp(digest_due_at(event["observed_at"])),
                self._notification_state(event, row), str(event.get("message_id") or "—"), str(event.get("problem") or "")), ())
        sync_rows(self.notification_tree, rows)
        scope = self._session_day or f"Mốc kế tiếp {self._stamp(digest_due_at(time.time()))}"
        self.notification_label.configure(text=f"{len(rows)} sự kiện · Gom 30 phút · {scope}")

    def _open_history_details(self, event=None):
        if event is not None and event.type == tk.EventType.ButtonPress and not self.history_tree.identify_row(event.y):
            return
        selected = self.history_tree.selection()
        row = (self._records.get(selected[0].partition("|")[0]) or self._live_records.get(selected[0].partition("|")[0])) if selected else None
        if row:
            self.market_tree.selection_remove(self.market_tree.selection())
            self.signal_tree.selection_remove(self.signal_tree.selection())
            self._selected_signal, self._selected_symbol = row["id"], row["symbol"]
            self._selected_history = self._history_events.get(selected[0])
            self._history_window.withdraw()
            self._render_quote()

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
        status = self._archived_view["status"] if self._session_day else self._status
        return (status.get("signal_volume") or {}).get("candidates") or {}

    def _rerender_market(self):
        if hasattr(self, "_records"):
            self._render_market_board(self._records.values())

    def _change_market_sort(self):
        self._market_sort = {"absolute": "descending", "descending": "ascending", "ascending": "absolute"}[self._market_sort]
        self.market_tree.heading("volume_change", text=MARKET_SORT_LABELS[self._market_sort])
        self._render_market_board(self._records.values())

    def _render_market_board(self, records):
        status, cache, effective, observed = self._view_data()
        volume = status.get("signal_volume") or {}
        candidates = self._candidate_volume()
        results = volume.get("results") or {symbol: {"change_pct": pct} for symbol, pct in candidates.items()}
        open_signals = {row["symbol"]: row for row in records if row["status"] != "CLOSED"}
        direction = self.market_filter.get()
        if self._archived_view.get("history_only"):
            pool, extra = {}, []
        elif direction == "Qua lọc":
            pool = dict(candidates)
            extra = list(open_signals)
        elif direction in {"Tăng", "Giảm"}:
            pool = {symbol: pct for symbol, pct in candidates.items() if (pct > 0 if direction == "Tăng" else pct < 0)}
            extra = []
        else:
            universe = volume.get("symbols") or VN100_SYMBOLS_BY_MARKET_CAP
            pool = {symbol: result["change_pct"] for symbol, result in results.items() if result.get("change_pct") is not None}
            if direction == "Không đạt":
                pool = {symbol: pct for symbol, pct in pool.items() if symbol not in candidates}
                extra = []
            elif direction == "Thiếu dữ liệu":
                pool = {}
                extra = [symbol for symbol in universe if results.get(symbol, {}).get("change_pct") is None]
            else:
                extra = [*universe, *open_signals]
        symbols = dict.fromkeys([*(symbol for symbol, _ in ranked_candidates(pool, self._market_sort)), *extra])
        query = self.market_search.get().strip().upper()
        symbols = [symbol for symbol in symbols if not query or query in symbol]
        rows = {}
        export_rows = []
        for rank, symbol in enumerate(symbols, start=1):
            model = preview(symbol, effective, status, cache, open_signals.get(symbol), now=observed)
            result = results.get(symbol, {})
            pct = result.get("change_pct", candidates.get(symbol))
            averages = (result.get("previous_average"), result.get("recent_average"))
            if averages[0] is None and symbol in candidates:
                averages = volume_averages(symbol, volume, (cache.get("symbols") or {}).get(symbol, [])) or averages
            fields = {"rank": rank, "symbol": symbol, "preview": self._preview_text(model["preview"]),
                "filter": "Đạt · Tăng" if symbol in candidates and candidates[symbol] > 0 else "Đạt · Giảm" if symbol in candidates else
                    "KL gốc = 0" if result.get("reason") == "ZERO_BASE" else "Không đạt" if pct is not None else "Thiếu dữ liệu",
                "previous_average": round(averages[0]) if averages[0] is not None else None,
                "recent_average": round(averages[1]) if averages[1] is not None else None,
                **{key: model[key] for key in ("buy_ema", "sell_ema", "rsi", "whipsaw")}}
            for key, price in zip(MARKET_PRICE_FIELDS, (model["price"], model["watch_sl"],
                                                        model["watch_dynamic"], model["watch_arm"])):
                value = number(price)
                fields[key] = round(value * 1000) if value is not None and value > 0 else None
            change = model["change"]
            fields["change"] = change / 100 if change is not None else None
            fields["volume_change"] = pct / 100 if pct is not None else None
            export_rows.append(tuple(fields[key] for key, _, _ in MARKET_COLUMNS))
            values = tuple("—" if fields[key] is None else format(fields[key], MARKET_DISPLAY_FORMAT.get(key, ""))
                           for key, _, _ in MARKET_COLUMNS)
            tag = "BUY" if not self._session_day and model["decision_fresh"] and model["preview"].startswith("ĐẠT BUY") else "cached" if not model["live"] or self._session_day else ""
            rows[symbol] = values, (tag,) if tag else ()
        sync_rows(self.market_tree, rows)
        self._market_export_rows = export_rows
        export_state = "normal" if export_rows else "disabled"
        if self.market_export_button.cget("state") != export_state:
            self.market_export_button.configure(state=export_state)
        self._render_volume_status(len(candidates))

    def _export_market(self):
        rows = self._market_export_rows
        if not rows:
            return
        timestamp = datetime.now(VN_TZ)
        target = filedialog.asksaveasfilename(parent=self, title="Xuất Watchlist VN100", defaultextension=".xlsx",
            initialfile=f"Viking_VN100_{timestamp:%Y%m%d_%H%M%S}.xlsx", filetypes=[("Excel", "*.xlsx")])
        if not target:
            return
        headers = tuple(label if key != "symbol" else "Mã CK" for key, label, _ in MARKET_COLUMNS)
        formats = {index: MARKET_EXCEL_FORMAT[key] for index, (key, _, _) in enumerate(MARKET_COLUMNS, start=1)
                   if key in MARKET_EXCEL_FORMAT}
        try:
            export_watchlist_results(target, headers, rows, formats)
        except (OSError, RuntimeError) as exc:
            messagebox.showerror("Xuất Watchlist VN100", f"Không lưu được Excel.\n{exc}", parent=self)

    def _send_market_telegram(self):
        if self._session_day:
            return
        settings = load_settings(self.account_id)
        token = os.getenv(settings.telegram_token_env, "").strip()
        chat_id = settings.telegram_chat_id
        if not token or not chat_id:
            self._open_connections()
            return
        volume = self._status.get("signal_volume") or {}
        if self._sending_market_telegram or not volume.get("session") or not volume.get("checked"):
            return

        def show_feedback(text, color):
            self.market_telegram_feedback.configure(text=text, text_color=color)

        def finish(problem):
            self._sending_market_telegram = False
            show_feedback(problem or "Đã gửi Watchlist VN100 lên Telegram.", "#B91C1C" if problem else self.ACCENT)
            self._render_volume_status(len(self._candidate_volume()))

        self._sending_market_telegram = True
        self.market_telegram_button.configure(state="disabled")
        show_feedback("Đang gửi Watchlist VN100…", self.MUTED)
        params = settings.viking_signal
        message = watchlist_message({"sessions_per_group": params["volume_sessions"],
                                    "threshold_pct": params["volume_pct"], **volume})
        self._send_telegram(self, token, chat_id, message, finish)

    @staticmethod
    def _dnse_keys_ready():
        return bool(os.getenv("DNSE_API_KEY", "").strip() and os.getenv("DNSE_API_SECRET", "").strip())

    def _request_volume_scan(self):
        if self._session_day:
            return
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
        status, _, settings, _ = self._view_data()
        volume = status.get("signal_volume") or {}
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
            progress = f"{matched} đạt · {checked}/{total} mã"
            if checked < total and countdown:
                progress += f" · thử lại {countdown // 60}:{countdown % 60:02d}"
        params = settings.viking_signal
        sessions = volume.get("sessions_per_group") or params["volume_sessions"]
        threshold = volume.get("threshold_pct", params["volume_pct"])
        dates = volume.get("dates") or []
        ranges = f"{dates[0]}–{dates[sessions-1]} / {dates[sessions]}–{dates[-1]}" if sessions and len(dates) == 2 * sessions else "Chưa đủ lịch phiên"
        if self._session_day:
            progress = "Chưa có bản chụp bộ lọc của phiên này" if self._archived_view.get("history_only") else f"Bản lưu · {matched} đạt · {checked}/{total} mã"
        completed = self._stamp(volume.get("completed_at"))
        self.volume_label.configure(text=f"KL TB {sessions}/{sessions} phiên · ±{threshold:g}% · {progress}\n{ranges} · Quét {completed}")
        label = "Quét"
        if ready:
            if running:
                label = "Đang quét"
            elif pending:
                label = "Đã yêu cầu"
            elif checked:
                label = "Quét lại"
        self.volume_scan_button.configure(text=label, state="disabled" if self._session_day or (ready and (running or pending)) else "normal")
        can_send = bool(not self._session_day and volume.get("session") and checked and not self._sending_market_telegram)
        self.market_telegram_button.configure(state="normal" if can_send else "disabled")

    @staticmethod
    def _preview_text(text):
        if text == "PREVIEW NẾN LƯU":
            return "Nến lưu"
        return (text.replace("ĐÃ EXIT", "ĐÃ KẾT THÚC").replace("BUY", "VÀO")
                .replace("EXIT", "THOÁT").replace("GIỜ MUA", "GIỜ VÀO"))

    def _open_market(self):
        self._show_list("market")

    def _open_tracked_signals(self):
        self._show_list("tracked")

    def _show_list(self, mode):
        if self._list_mode != mode:
            self._selected_symbol = ""
            self._selected_signal = None
            self._selected_history = None
            self._list_mode = mode
        if mode == "market":
            self.tracked_panel.grid_remove()
            self.market_panel.grid()
        else:
            self.market_panel.grid_remove()
            self.tracked_panel.grid()
        self.market_tab.configure(fg_color=self.ACCENT if mode == "market" else self.TEXT)
        self.signal_tab.configure(fg_color=self.ACCENT if mode == "tracked" else self.TEXT)
        self._render_signals()

    def _select_market(self, _event=None):
        selected = self.market_tree.selection()
        if selected and self._list_mode == "market":
            self._selected_history = None
            self._selected_symbol = selected[0]
            self._selected_signal = None
            self._render_quote()

    def _select_signal(self, _event=None):
        selected = self.signal_tree.selection()
        record = self._records.get(selected[0]) if selected else None
        if record and self._list_mode == "tracked":
            self._selected_history = None
            self._selected_signal = record["id"]
            self._selected_symbol = record["symbol"]
            self._render_quote()

    def _open_signal_details(self, event=None):
        if event is None or event.type != tk.EventType.ButtonPress or self.signal_tree.identify_row(event.y):
            self._select_signal()

    def _open_market_details(self, event=None):
        if event is None or event.type != tk.EventType.ButtonPress or self.market_tree.identify_row(event.y):
            self._select_market()

    def _render_quote(self):
        symbol = self._selected_symbol
        if not symbol:
            self.preview_title.configure(text="Preview")
            self.preview_state.configure(text="")
            self.preview_reason.configure(text="Chọn một mã")
            self.preview_source.configure(text="")
            sync_rows(self.preview_tree, {})
            return

        history = self._selected_history
        record = self._records.get(self._selected_signal)
        if history:
            when, event_record, reason, kind = history
            # ENTRY/protection stamps do not prove the current or previous-session
            # indicators; show the immutable event rather than inventing a replay.
            if kind in {"BUY", *PROTECTION_KINDS}:
                self.preview_title.configure(text=f"Lịch sử · {symbol}")
                self.preview_state.configure(text=reason)
                self.preview_reason.configure(text=f"Giá sự kiện {money(event_record['last_price'])} đ")
                self.preview_source.configure(text=f"{self._stamp(when)} · Chỉ đọc")
                _, _, pnl = self._simulation_values(event_record)
                strategy = event_record.get("strategy", {}).get("viking_signal", {})
                sync_rows(self.preview_tree, {key: (values, ()) for key, values in {
                    "entry": ("Ngày giờ vào", self._stamp(event_record["entry_at"])),
                    "price": ("Giá vào", money(event_record["entry_price"])), "pnl": ("P/L tại mốc", pnl),
                    "ema": ("EMA vào", f"{strategy.get('ema_fast', '—')}/{strategy.get('ema_slow', '—')}"),
                    "sl": ("SL", f"{strategy.get('sl_pct', '—')}%")}.items()})
                return
            record = event_record
        if record is None:
            record = next((row for row in self._records.values()
                           if row["symbol"] == symbol and row["status"] != "CLOSED"), None)
        status, cache, settings, observed = self._view_data()
        if history:
            status, cache = {}, {}
            observed = history[0]
        model = preview(symbol, settings, status, cache, record, now=observed)
        p = model["params"]
        stamp = timestamp_value(record["observed_at"] if record else model["observed_at"])
        local = datetime.fromtimestamp(stamp, VN_TZ) if stamp else None
        data_source = ("Dữ liệu trong phiên" if model["live"] else "Dữ liệu cuối phiên"
                       if model["phase"] in {"Đóng cửa", "Cuối tuần", "Ngày nghỉ"} else "Giá/nến lưu")
        if not record and not model["price"]:
            data_source = "Chờ dữ liệu DNSE"
        source = f"{data_source} · {local:%d/%m %H:%M}" if local else data_source
        if self._session_day:
            source = f"BẢN LƯU · {self._stamp(observed)} · Chỉ đọc"
        if history:
            source = f"SỰ KIỆN LƯU · {self._stamp(history[0])} · Chỉ đọc"

        state = "Chờ vào"
        if record:
            if record["status"] == "CLOSED":
                state = "Đã kết thúc"
                reason = CLOSE_LABELS.get(record.get("close_reason"), "EXIT tay")
            else:
                state = "Đang theo dõi thoát"
                last_exit = record["last_exit"]
                label = "DYNAMIC" if last_exit == "DYN" else last_exit
                reason = f"Mốc mới nhất · {label}" if label else "Đang xét SL và EMA E"
        elif model["entry_ready"]:
            state = "Đủ điều kiện"
            scan_enabled = status.get("bot_enabled") if self._session_day else self._scan_enabled
            reason = f"Giá tín hiệu {money(model['price'])} đ" + ("" if scan_enabled else " · BOT OFF")
        elif not model["decision_fresh"]:
            reason = "Chờ cập nhật điều kiện vào" if model["live"] else "Chờ dữ liệu trong phiên"
        elif p.buy_window_enabled and local and local.strftime("%H:%M") < p.buy_window_start:
            waiting_cross = model["cross_details"].get("state") in {"WAIT_CROSS", "BELOW"}
            reason = f"Chưa tới {p.buy_window_start}" + (" · Chờ giao cắt lên" if waiting_cross else "")
        elif model["preview"] == "CHỜ ENTRY":
            reason = model["cross"] if model["cross_details"].get("state") != "SESSION_ACTIVE" else "Chờ đủ điều kiện vào"
        else:
            reason = self._preview_text(model["preview"])

        self.preview_title.configure(text=f"Preview · {symbol}")
        self.preview_state.configure(text=state)
        self.preview_reason.configure(text=reason)
        self.preview_source.configure(text=source)

        volume = status.get("signal_volume") or {}
        result = (volume.get("results") or {}).get(symbol, {})
        candidates = volume.get("candidates") or {}
        delta = result.get("change_pct", candidates.get(symbol))
        bars = (cache.get("symbols") or {}).get(symbol, [])
        previous = number(result.get("previous_average"))
        recent = number(result.get("recent_average"))
        averages = (previous, recent) if previous is not None and recent is not None else volume_averages(symbol, volume, bars)
        threshold = volume.get("threshold_pct", model["settings"].viking_signal["volume_pct"])
        verdict = "Qua lọc" if symbol in candidates else "Không đạt"
        filter_result = f"{delta:+.1f}% · {verdict} ±{threshold:g}%" if delta is not None else "Chưa xác nhận qua lọc"
        if averages and delta is not None:
            filter_result = f"{averages[0]:,.0f} → {averages[1]:,.0f} cp/phiên · {delta:+.1f}% · {verdict}"
        cross_at = timestamp_value(model["cross_details"].get("cross_at"))
        cross = model["cross"]
        if cross_at:
            cross += f" · {datetime.fromtimestamp(cross_at, VN_TZ):%d/%m %H:%M}"
        entry_window = f"Xét từ {p.buy_window_start}" if p.buy_window_enabled else "Xét cả phiên"
        if local and model["live"]:
            entry_window = f"{local:%H:%M} · {entry_window}"
        if p.buy_ema_cross_mode == "VA":
            cross += f" · P2/VA {p.buy_ema_cross_sessions} phiên"
        items = {"volume_filter": ("Lọc KL", filter_result), "window": ("Giờ vào", entry_window),
                 "buy_ema": ("EMA vào", f"{p.buy_ema_fast}/{p.buy_ema_slow} · {model['buy_ema']}"),
                 "cross": ("Giao cắt", cross),
                 "rsi": ("RSI", f"{p.rsi_period} · {model['rsi']} · {'Bật' if p.buy_signal_use_rsi else 'Tắt'} lọc vào")}
        if record:
            items = {**self._exit_preview_rows(model, record), **items}
        else:
            items["price"] = ("Giá đang xem", money(model["price"]))
            items["sell_ema"] = ("EMA E", f"{p.sell_ema_fast}/{p.sell_ema_slow} · {model['sell_ema']}")
        items["whipsaw"] = ("WHIPSAW", f"{model['whipsaw']} · {p.whipsaw_x} phiên · {'Bật' if p.whipsaw_enabled else 'Tắt'} lọc")
        items["atr"] = ("ATR14", f"{model['atr_pct']:.2f}%" if number(model["atr_pct"]) is not None else "—")
        items["confirm"] = ("Xác nhận vào", (f"{model['confirmation'].get('minutes_held', 0):g}/{p.buy_confirmation_minutes} phút"
                                            if p.buy_confirmation_enabled else "Tắt"))
        for key, label in (("reference", "Tham chiếu"), ("ceiling", "Trần"), ("floor", "Sàn"),
                           ("high", "Cao nhất"), ("low", "Thấp nhất")):
            items[key] = (label, money(model[key]))
        quantity = number(model["volume"])
        items["day_volume"] = ("KL trong phiên", f"{quantity:,.0f}" if quantity is not None else "—")
        sync_rows(self.preview_tree, {key: (values, ()) for key, values in items.items()})

    @staticmethod
    def _exit_preview_rows(model, record):
        p, settings = model["params"], model["settings"]
        archived = record["status"] == "CLOSED"
        change = simulation_return_pct(record)
        pnl = f"P/L {change:+.2f}%" if change is not None else "—"
        direction = "Vào → Ra" if archived else "Vào → Hiện tại"
        rows = {"prices": (direction, f"{money(record['entry_price'])} → {money(record['last_price'])} đ · {pnl}")}
        rows["entry_at"] = ("Ngày giờ vào", SignalApp._stamp(record.get("entry_at")))
        if archived:
            rows["closed_at"] = ("Ngày giờ ra", SignalApp._stamp(record.get("closed_at")))
        if settings.bot_sl_enabled:
            level = model["watch_sl"] or model["sl"]
            rows["sl"] = ("SL", f"−{abs(model['sl_pct']):g}% · {money(level)} đ")
        if "IND_EXIT" in settings.bot_em_modes:
            rows["sell_ema"] = ("E", f"EMA {p.sell_ema_fast}/{p.sell_ema_slow} · {model['sell_ema']} · Nhanh < chậm")
        if "NORMAL" in settings.bot_em_modes:
            reported = record.get("reported", {})
            stage = model["protection_stage"]
            dynamic = f"Mốc {money(model['watch_dynamic'])} đ" if model["watch_dynamic"] else "Chưa có mốc"
            if stage == "ARM":
                dynamic = "Đã bàn giao ARM"
            if archived:
                dynamic = "Đã kết thúc"
            arm = f"Mốc {money(model['watch_arm'])} đ" if model["watch_arm"] else f"Tiếp quản ở {money(model['arm_price'])} đ"
            if archived:
                arm = "Đã kết thúc"
            rows["dynamic"] = ("DYNAMIC", f"{dynamic} · {reported.get('DYN', 0)} lượt")
            rows["arm"] = ("ARM", f"{arm} · {reported.get('ARM', 0)} lượt")
        if "TP" in settings.bot_em_modes:
            rows["tp"] = ("TP", f"+{p.take_profit_pct:g}% · {money(model['tp'])} đ")
        if not archived:
            rows["manual"] = ("EXIT tay", f"Giá ghi gần nhất {money(record['last_price'])} đ")
        return rows

    def _toggle_scan(self):
        enabled = not self.signal_store.read()["scan_enabled"]
        self.signal_store.set_enabled(enabled)
        self.bridge.write_config(RuntimeConfig([], True, enabled))
        self._render_scan()

    def _render_scan(self, enabled=None):
        if enabled is None:
            enabled = self.signal_store.read()["scan_enabled"]
        self._scan_enabled = enabled
        label = "BOT ON" if enabled else "BOT OFF"
        if self.scan_button.cget("text") != label:
            self.scan_button.configure(text=label, fg_color=self.ACCENT if enabled else self.TEXT,
                                       hover_color="#184C3B" if enabled else "#384941")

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

    def _open_signal_settings(self):
        if self._settings_window is not None:
            self._show_popup(self._settings_window)
            return
        top = self._settings_window = self._new_popup("Tham số tín hiệu", "760x456")
        top.resizable(False, False)
        top.grid_rowconfigure(0, weight=1)
        values = load_settings(self.account_id).viking_signal
        form = ctk.CTkFrame(top, fg_color=self.SURFACE, corner_radius=0)
        form.grid(row=0, column=0, sticky="nsew", padx=16, pady=(12, 0))
        form.grid_columnconfigure((0, 1), weight=1, uniform="parameter_group")
        left = ctk.CTkFrame(form, fg_color="transparent")
        right = ctk.CTkFrame(form, fg_color="transparent")
        left.grid(row=0, column=0, sticky="new", padx=(0, 12))
        right.grid(row=0, column=1, sticky="new", padx=(12, 0))
        fields = {}

        def group(parent, title, items):
            pane = ctk.CTkFrame(parent, fg_color="transparent")
            pane.pack(fill="x", pady=(0, 10))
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

        volume = group(left, "Lọc khối lượng VN100", (
            ("volume_sessions", "Số phiên mỗi nhóm", "phiên"),
            ("volume_pct", "Biến động tối thiểu", "%"),
        ))
        self._label(volume, "KL trung bình nhóm mới so với nhóm trước.\nLấy cả tăng và giảm từ ngưỡng đã chọn.",
                    12, self.MUTED, anchor="w", justify="left").grid(
            row=4, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        entry = group(left, "Vào · Giao cắt P2/VA", (
            ("ema_fast", "EMA nhanh", "phiên"),
            ("ema_slow", "EMA chậm", "phiên"),
            ("buy_start", "Xét vào từ", "HH:MM"),
        ))
        buy_rsi = tk.BooleanVar(master=top, value=values["buy_rsi_enabled"])
        ctk.CTkCheckBox(entry, text="Dùng RSI khi xét vào", variable=buy_rsi, text_color=self.TEXT,
                       fg_color=self.ACCENT, hover_color=self.ACCENT, corner_radius=0, font=("Segoe UI", 14)).grid(
            row=5, column=0, columnspan=3, sticky="w", pady=(7, 0))
        self._label(entry, "EMA nhanh cắt lên · Quét trước 2 phiên", 12, self.MUTED, anchor="w").grid(
            row=6, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        e_exit = group(right, "E · EMA thoát tự động", (
            ("e_ema_fast", "EMA E nhanh", "phiên"),
            ("e_ema_slow", "EMA E chậm", "phiên"),
        ))
        self._label(e_exit, "Tự chốt khi EMA E nhanh dưới EMA E chậm.", 12, self.MUTED, anchor="w").grid(
            row=4, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        protection = group(right, "SL và bảo vệ lãi", (
            ("sl_pct", "SL từ giá vào", "% giảm"),
            ("dynamic_retention_pct", "DYNAMIC giữ lãi đỉnh", "%"),
            ("protect_step_pct", "Bước lùi bảo vệ", "%"),
            ("arm_pct", "ARM tiếp quản từ", "% lãi"),
        ))
        self._label(protection, "SL tự chốt. DYNAMIC và ARM ghi lịch sử.\nEXIT tay dùng giá đã ghi gần nhất.",
                    12, self.MUTED, anchor="w", justify="left").grid(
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
        token_key = self.settings.telegram_token_env
        for title, key, value, secret in (
            ("DNSE API Key", "DNSE_API_KEY", os.getenv("DNSE_API_KEY", ""), True),
            ("DNSE API Secret", "DNSE_API_SECRET", os.getenv("DNSE_API_SECRET", ""), True),
            ("Telegram bot token", token_key, os.getenv(token_key, ""), True),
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
        feedback = self._label(top, "", 12, self.MUTED, anchor="w", wraplength=380, justify="left")
        feedback.pack(fill="x", padx=24)

        def finish(problem):
            feedback.configure(text=problem or "Đã gửi tin thử lên Telegram.",
                               text_color="#B91C1C" if problem else self.ACCENT)
            test_button.configure(state="normal")
            save_button.configure(state="normal")

        def send_test():
            token, chat_id = fields[token_key].get().strip(), fields["chat"].get().strip()
            if not token or not chat_id:
                feedback.configure(text="Nhập bot token và chat ID để gửi thử.", text_color="#B91C1C")
                return
            feedback.configure(text="Đang gửi tin thử…", text_color=self.MUTED)
            test_button.configure(state="disabled")
            save_button.configure(state="disabled")
            self._send_telegram(top, token, chat_id, "VIKING · Tin nhắn kiểm tra Telegram.", finish)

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
                feedback.configure(text="Không lưu được kết nối. Thử lại sau.", text_color="#B91C1C")
                return
            self.settings = settings
            top.destroy()
            self._connection_window = None
        actions = ctk.CTkFrame(top, fg_color="transparent")
        actions.pack(fill="x", padx=24, pady=5)
        test_button = self._button(actions, "Gửi thử Telegram", send_test, width=148,
                                   fg_color=self.TEXT, hover_color="#384941")
        test_button.pack(side="left")
        save_button = self._button(actions, "Lưu kết nối", save, width=120)
        save_button.pack(side="right")
        self._show_popup(top)

    @staticmethod
    def _send_telegram(window, token, chat_id, message, on_result):
        result = SimpleQueue()

        def worker():
            try:
                client = TelegramClient(token, timeout=8)
                with client.session:
                    client.send_message(chat_id, message)
            except Exception as exc:
                result.put(telegram_problem(exc))
            else:
                result.put(None)

        def finish():
            try:
                problem = result.get_nowait()
            except Empty:
                window.after(100, finish)
                return
            on_result(problem)

        Thread(target=worker, name="viking-telegram-manual", daemon=True).start()
        window.after(100, finish)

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
        retrying = next((event for event in events if event.get("retry_at", 0) > now and not event.get("lease")
                         and self.signal_store.digest_eligible(event, snapshot["signals"].get(event["signal_id"]), now)), None)
        if not self.settings.telegram_enabled:
            telegram_state = "tắt"
        elif not os.getenv(self.settings.telegram_token_env) or not self.settings.telegram_chat_id:
            telegram_state = "thiếu cấu hình"
        elif snapshot["scan_enabled"] and retrying:
            telegram_state = retrying.get("problem") or "đang chờ thử lại"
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
