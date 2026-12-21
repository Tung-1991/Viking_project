"""Viking desk panels: market board, signal table and read-only rule preview."""
import tkinter as tk
from tkinter import ttk

import customtkinter as ctk

from ..branding import footer_text, git_revision


MARKET_COLUMNS = (
    ("rank", "STT", 40), ("symbol", "Mã", 54), ("price", "Giá", 76), ("change", "+/− %", 64),
    ("volume_change", "KL ±%", 76), ("preview", "Điều kiện", 148),
    ("sl", "SL", 69), ("dynamic", "DYNAMIC", 77), ("arm", "ARM", 69),
    ("buy_ema", "EMA vào", 101), ("sell_ema", "EMA E", 101), ("rsi", "RSI", 105),
    ("whipsaw", "WHIPSAW", 80),
)


def section(app, parent, title):
    frame = ctk.CTkFrame(parent, fg_color=app.SURFACE, corner_radius=0)
    header = ctk.CTkFrame(frame, fg_color="transparent")
    header.pack(fill="x", padx=12, pady=(6, 4))
    app._label(header, title, 17, weight="bold").pack(side="left")
    return frame, header


def tree(app, parent, columns, *, height, fixed_columns=False):
    container = ctk.CTkFrame(parent, fg_color=app.SURFACE, corner_radius=0)
    container.pack(fill="both", expand=True, padx=12, pady=(0, 8))
    container.grid_columnconfigure(0, weight=1)
    container.grid_rowconfigure(0, weight=1)
    widget = ttk.Treeview(container, columns=tuple(key for key, _, _ in columns), show="headings",
                          selectmode="extended", style="VikingDesk.Treeview", height=height)
    scale = ctk.ScalingTracker.get_widget_scaling(app)
    for key, label, width in columns:
        widget.heading(key, text=label)
        widget.column(key, width=round(width * scale), minwidth=round(min(width, 55) * scale),
                      anchor="w" if key == "status" else "center",
                      stretch=not fixed_columns and key in {"prices", "preview", "status"})
    widget.grid(row=0, column=0, sticky="nsew")
    sy = ttk.Scrollbar(container, orient="vertical", command=widget.yview, style="VikingDesk.Vertical.TScrollbar")
    sy.grid(row=0, column=1, sticky="ns")
    sx = ttk.Scrollbar(container, orient="horizontal", command=widget.xview, style="VikingDesk.Horizontal.TScrollbar")
    sx.grid(row=1, column=0, sticky="ew")

    def scroll_x(first, last):
        sx.set(first, last)
        if fixed_columns:
            return
        if float(first) <= 0 and float(last) >= 1:
            sx.grid_remove()
        elif not sx.winfo_manager():
            sx.grid()

    widget.configure(yscrollcommand=sy.set, xscrollcommand=scroll_x)
    widget.tag_configure("BUY", foreground=app.ACCENT)
    widget.tag_configure("PAUSED", foreground="#795621")
    widget.tag_configure("CLOSED", foreground=app.MUTED)
    widget.tag_configure("cached", foreground=app.MUTED)
    return widget


def sync_rows(widget, rows):
    """Keep row identity and only repaint cells or ordering that changed."""
    order = widget.get_children()
    for key in order:
        if key not in rows:
            widget.delete(key)
    for key, (values, tags) in rows.items():
        if not widget.exists(key):
            widget.insert("", "end", iid=key, values=values, tags=tags)
            continue
        previous = widget.item(key)
        if tuple(map(str, previous["values"])) != values or tuple(previous["tags"]) != tags:
            widget.item(key, values=values, tags=tags)
    if widget.get_children() != tuple(rows):
        widget.set_children("", *rows)


def build_layout(app):
    app.grid_columnconfigure(0, weight=1)
    app.grid_rowconfigure(0, weight=1)
    main = app.right = ctk.CTkFrame(app, fg_color="transparent")
    main.grid(row=0, column=0, sticky="nsew", padx=14, pady=(8, 0))
    main.grid_columnconfigure(0, weight=1)
    main.grid_rowconfigure(1, weight=1)

    header = ctk.CTkFrame(main, fg_color="transparent")
    header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
    status_bar = ctk.CTkFrame(header, fg_color="transparent")
    status_bar.pack(fill="x")
    app._label(status_bar, "VIKING", 23, weight="bold").pack(side="left", padx=(0, 14))
    app.scan_button = app._button(status_bar, "BOT OFF", app._toggle_scan, width=100, height=34,
                                  fg_color=app.TEXT, hover_color="#384941")
    app.scan_button.pack(side="right", padx=(8, 0))
    app.health_label = app._label(status_bar, "Chờ dữ liệu", 13, app.MUTED, anchor="w")
    app.health_label.pack(side="left", fill="x", expand=True)

    navigation = ctk.CTkFrame(header, fg_color="transparent")
    navigation.pack(fill="x", pady=(7, 0))
    for label, command, width in (("Watchlist VN100", app._open_market, 132), ("Lịch sử", app._open_history, 76),
                                  ("Tham số", app._open_signal_settings, 80), ("Kết nối", app._open_connections, 80)):
        ctk.CTkButton(navigation, text=label, command=command, width=width, height=31, corner_radius=0,
                      font=("Segoe UI", 14), fg_color=app.SURFACE, hover_color=app.LINE,
                      border_width=1, border_color=app.LINE, text_color=app.TEXT).pack(side="left", padx=(0, 6))

    scale = ctk.ScalingTracker.get_widget_scaling(app)
    style = ttk.Style(app)
    style.theme_use("clam")
    style.configure("VikingDesk.Treeview", background=app.SURFACE, fieldbackground=app.SURFACE,
        foreground=app.TEXT, rowheight=round(32 * scale), font=("Segoe UI", -round(14 * scale)), borderwidth=0)
    style.configure("VikingDesk.Treeview.Heading", background="#EDF0ED", foreground=app.TEXT,
        font=("Segoe UI", -round(13 * scale), "bold"), padding=(5, round(7 * scale)), relief="flat")
    style.map("VikingDesk.Treeview", background=[("selected", "#DDECE4")], foreground=[("selected", app.TEXT)])
    for orientation in ("Horizontal", "Vertical"):
        style.configure(f"VikingDesk.{orientation}.TScrollbar", background="#DFE5DF", troughcolor=app.SURFACE,
                        bordercolor=app.SURFACE, lightcolor=app.SURFACE, darkcolor=app.SURFACE,
                        arrowcolor=app.MUTED, width=max(8, round(10 * scale)))

    signals = ctk.CTkFrame(main, fg_color=app.SURFACE, corner_radius=0)
    signals.grid(row=1, column=0, sticky="nsew")
    app._label(signals, "Đang có", 15, weight="bold", anchor="w").pack(fill="x", padx=12)
    app.signal_tree = tree(app, signals, (("symbol", "Mã", 58), ("prices", "Vào → Hiện tại", 158),
        ("pnl", "P/L giá", 85), ("status", "Trạng thái", 115)), height=6)
    app.signal_tree.bind("<Button-3>", app._context_menu)
    app.signal_tree.bind("<Control-a>", app._select_all)
    app.signal_tree.bind("<<TreeviewSelect>>", app._select_signal)
    app.signal_tree.bind("<Double-Button-1>", app._open_signal_details)
    app.signal_tree.bind("<Return>", app._open_signal_details)
    app.menu = tk.Menu(app, tearoff=False, font=("Segoe UI", -round(14 * scale)),
                       bg=app.SURFACE, fg=app.TEXT, activebackground="#DDECE4")
    for label, action in (("Bật báo thoát", "FOLLOW"), ("Tạm ngừng báo", "PAUSE"), ("Kết thúc mô phỏng", "EXIT")):
        app.menu.add_command(label=label, command=lambda a=action: app._transition(a))
    app.menu.add_separator()
    app.menu.add_command(label="Chi tiết", command=app._open_signal_details)

    app.inline_panel = ctk.CTkFrame(main, fg_color=app.SURFACE, corner_radius=0)
    bar = ctk.CTkFrame(app.inline_panel, fg_color="transparent")
    bar.pack(fill="x", padx=10, pady=(3, 0))
    app.panel_title = app._label(bar, "", 15, weight="bold")
    app.panel_title.pack(side="left")
    ctk.CTkButton(bar, text="Đóng", command=app._hide_panel, height=24, width=52, corner_radius=0,
                  font=("Segoe UI", 13), fg_color=app.SURFACE, hover_color=app.LINE,
                  text_color=app.MUTED).pack(side="right")
    app.panel_content = ctk.CTkFrame(app.inline_panel, fg_color="transparent")
    app.panel_content.pack(fill="both", expand=True)

    footer = ctk.CTkFrame(main, fg_color="transparent")
    footer.grid(row=3, column=0, sticky="ew")
    app.notice_label = app._label(footer, "", 12, app.MUTED, height=22, anchor="w")
    app.notice_label.pack(side="left")
    app._label(footer, footer_text(git_revision()), 12, app.MUTED, height=22).pack(side="right")
    app._render_signals()


def build_history_layout(app, window):
    frame = ctk.CTkFrame(window, fg_color=app.SURFACE, corner_radius=0)
    frame.pack(fill="both", expand=True, padx=8, pady=8)
    app.history_tree = tree(app, frame, (("time", "Thời điểm", 100), ("symbol", "Mã", 58),
        ("prices", "Vào → Mốc giá", 155), ("pnl", "P/L giá", 80), ("reason", "Sự kiện", 114)), height=6)
    app.history_tree.bind("<Double-Button-1>", app._open_history_details)
    app.history_tree.bind("<Return>", app._open_history_details)


def build_market_layout(app, window):
    board = ctk.CTkFrame(window, fg_color=app.SURFACE, corner_radius=0)
    board.pack(fill="both", expand=True, padx=10, pady=8)
    controls = ctk.CTkFrame(board, fg_color="transparent", height=46)
    controls.pack(fill="x", padx=12, pady=(0, 6))
    controls.pack_propagate(False)
    app.volume_scan_button = app._button(controls, "Quét", app._request_volume_scan, width=92, height=32)
    app.volume_scan_button.pack(side="right")
    app.market_export_button = app._button(controls, "Xuất Excel", app._export_market, width=92, height=32,
                                          fg_color=app.TEXT, hover_color="#384941", state="disabled")
    app.market_export_button.pack(side="right", padx=(0, 6))
    app.market_telegram_button = app._button(controls, "Gửi Telegram", app._send_market_telegram, width=112,
        height=32, fg_color=app.TEXT, hover_color="#384941", state="disabled")
    app.market_telegram_button.pack(side="right", padx=(0, 6))
    app.volume_label = app._label(controls, "Chờ đủ nến ngày DNSE", 13, app.MUTED, anchor="w", justify="left")
    app.volume_label.pack(side="left", fill="x", expand=True, padx=(0, 8))
    app.market_telegram_feedback = app._label(board, "", 12, app.MUTED, anchor="w", height=20)
    app.market_telegram_feedback.pack(side="bottom", fill="x", padx=12)
    app.market_tree = tree(app, board, MARKET_COLUMNS, height=4, fixed_columns=True)
    app.market_tree.heading("volume_change", text="|KL ±%|", command=app._change_market_sort)
    app.market_tree.bind("<ButtonPress-1>",
        lambda event: "break" if app.market_tree.identify_region(event.x, event.y) == "separator" else None)
    app.market_tree.bind("<<TreeviewSelect>>", app._select_market)
    app.market_tree.bind("<Double-Button-1>", app._open_market_details)
    app.market_tree.bind("<Return>", app._open_market_details)


def build_details_layout(app, window):
    app.preview_frame, quote = section(app, window, "Giá")
    app.preview_frame.pack(fill="both", expand=True, padx=10, pady=8)
    app.quote_label = app._label(quote, "--", 18, weight="bold")
    app.quote_label.pack(side="left", padx=(10, 0))
    app.change_label = app._label(quote, "", 12, app.MUTED)
    app.change_label.pack(side="left", padx=7)
    app.preview_source = app._label(app.preview_frame, "", 11, app.MUTED, anchor="w")
    app.preview_source.pack(fill="x", padx=12)
    metrics = ctk.CTkFrame(app.preview_frame, fg_color="#F3F5F2", corner_radius=0)
    metrics.pack(fill="x", padx=12, pady=(0, 4))
    app.quote_metrics = {}
    for index, (key, title) in enumerate((("reference", "Tham chiếu"), ("ceiling", "Trần"),
                                         ("floor", "Sàn"), ("high", "Cao nhất"),
                                         ("low", "Thấp nhất"), ("volume", "Khối lượng"))):
        col = index % 3
        metrics.grid_columnconfigure(col, weight=1, uniform="quotes")
        cell = ctk.CTkFrame(metrics, fg_color="transparent")
        cell.grid(row=index // 3, column=col, sticky="ew", padx=8, pady=3)
        app._label(cell, title, 11, app.MUTED, height=19).pack(side="left")
        value = app._label(cell, "--", 12, height=19)
        value.pack(side="left", padx=(6, 0))
        app.quote_metrics[key] = value

    details = ctk.CTkFrame(app.preview_frame, fg_color="transparent")
    details.pack(fill="x", padx=12, pady=(0, 9))
    app.preview_labels = {}
    for index, (key, title) in enumerate((("entry", "Điều kiện vào"), ("exit", "Mốc thoát"),
                                        ("indicators", "Chỉ báo"), ("whipsaw", "Bộ lọc"))):
        col = index % 2
        details.grid_columnconfigure(col, weight=1, uniform="previews")
        column = ctk.CTkFrame(details, fg_color="transparent")
        column.grid(row=index // 2, column=col, sticky="nsew", padx=(0, 10), pady=(0, 8))
        app._label(column, title, 12, weight="bold", anchor="w", height=22).pack(fill="x")
        body = app._label(column, "--", 12, anchor="nw", justify="left", height=0)
        body.pack(fill="both", expand=True)
        column.bind("<Configure>", lambda event, label=body: label.configure(
            wraplength=max(75, int(event.width / ctk.ScalingTracker.get_widget_scaling(app)) - 3)))
        app.preview_labels[key] = body
