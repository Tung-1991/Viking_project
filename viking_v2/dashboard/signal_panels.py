"""Viking desk panels: market board, signal table and read-only rule preview."""
import tkinter as tk
from tkinter import ttk

import customtkinter as ctk

from ..branding import footer_text, git_revision
from ..services.signal_tracking import STATUSES


def section(app, parent, title):
    frame = ctk.CTkFrame(parent, fg_color=app.SURFACE, corner_radius=10,
                         border_width=1, border_color="#D5DFEB")
    app._label(frame, title, 12, app.BLUE, anchor="w").pack(fill="x", padx=12, pady=(8, 4))
    return frame


def tree(app, parent, columns, *, height):
    container = ctk.CTkFrame(parent, fg_color=app.SURFACE, corner_radius=6)
    container.pack(fill="both", expand=True, padx=8, pady=(0, 7))
    container.grid_columnconfigure(0, weight=1)
    container.grid_rowconfigure(0, weight=1)
    widget = ttk.Treeview(container, columns=tuple(key for key, _, _ in columns), show="headings",
                          selectmode="extended", style="VikingDesk.Treeview", height=height)
    scale = ctk.ScalingTracker.get_widget_scaling(app)
    for key, label, width in columns:
        widget.heading(key, text=label)
        widget.column(key, width=round(width * scale), minwidth=round(min(width, 55) * scale),
                      anchor="center", stretch=key in {"preview", "status", "entry_at"})
    widget.grid(row=0, column=0, sticky="nsew")
    sy = ttk.Scrollbar(container, orient="vertical", command=widget.yview)
    sy.grid(row=0, column=1, sticky="ns")
    sx = ttk.Scrollbar(container, orient="horizontal", command=widget.xview)
    sx.grid(row=1, column=0, sticky="ew")
    widget.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
    widget.tag_configure("BUY", background="#EDF8F0", foreground="#176738")
    widget.tag_configure("FOLLOWING", background="#EDF8F0")
    widget.tag_configure("PAUSED", background="#FFF7E6")
    widget.tag_configure("CLOSED", foreground="#7C8B9C")
    widget.tag_configure("cached", foreground="#607086")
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
    app.grid_columnconfigure(0, weight=0)
    app.grid_columnconfigure(1, weight=1)
    app.grid_rowconfigure(0, weight=1)
    app.left = ctk.CTkScrollableFrame(app, width=312, fg_color=app.SURFACE, corner_radius=0)
    app.left.grid(row=0, column=0, sticky="nsew")
    left = app.left
    brand = ctk.CTkFrame(left, fg_color="transparent")
    brand.pack(fill="x", padx=10, pady=(8, 4))
    app._label(brand, "VIKING", 27, app.BLUE, anchor="w").pack(side="left")
    app._label(brand, "TÍN HIỆU CKCS", 10, app.MUTED).pack(side="right", pady=(8, 0))
    app.session_label = app._label(left, "PHIÊN · Chờ dữ liệu", 12, app.MUTED, anchor="w")
    app.session_label.pack(fill="x", padx=12, pady=2)
    app.health_label = app._label(left, "DNSE · Chưa cấu hình\nTelegram · Chưa bật", 11,
                                   app.MUTED, anchor="w", justify="left")
    app.health_label.pack(fill="x", padx=12, pady=(0, 6))
    toolbar = ctk.CTkFrame(left, fg_color="transparent")
    toolbar.pack(fill="x", padx=10)
    app.scan_button = app._button(toolbar, "BOT OFF", app._toggle_scan, width=135)
    app.scan_button.pack(side="left", fill="x", expand=True, padx=(0, 5))
    app._button(toolbar, "KẾT NỐI", app._open_connections, width=135).pack(side="left", fill="x", expand=True)
    app._label(left, "BOT ON · báo BUY và EXIT đang theo dõi\nBOT OFF · dừng báo, vẫn cập nhật giá", 10,
                app.MUTED, anchor="w", justify="left", wraplength=295).pack(fill="x", padx=12, pady=(5, 6))

    quote = section(app, left, "GIÁ / THÔNG TIN MÃ")
    quote.pack(fill="x", padx=8, pady=5)
    app.symbol_picker = ctk.CTkOptionMenu(quote, variable=app.symbol, values=["--"],
        fg_color="#E7EFF8", button_color=app.BLUE, text_color=app.TEXT,
        command=lambda _: app._select_symbol())
    app.symbol_picker.pack(fill="x", padx=10, pady=(0, 5))
    app.quote_label = app._label(quote, "--", 31, app.BLUE)
    app.quote_label.pack(fill="x", padx=10)
    app.change_label = app._label(quote, "-- / --%", 12, app.MUTED)
    app.change_label.pack(fill="x", padx=10)
    app.quote_time_label = app._label(quote, "Chờ giá DNSE", 10, app.MUTED, wraplength=285)
    app.quote_time_label.pack(fill="x", padx=10, pady=(1, 7))
    grid = ctk.CTkFrame(quote, fg_color="transparent")
    grid.pack(fill="x", padx=8, pady=(0, 8))
    app.quote_metrics = {}
    for index, (key, title, color) in enumerate((
            ("reference", "THAM CHIẾU", app.MUTED), ("ceiling", "TRẦN", "#7C3AED"),
            ("floor", "SÀN", "#00839C"), ("high", "CAO NHẤT", "#15803D"),
            ("low", "THẤP NHẤT", "#DC2626"), ("volume", "KHỐI LƯỢNG", app.MUTED))):
        col, row = index % 3, index // 3
        grid.grid_columnconfigure(col, weight=1, uniform="quote")
        cell = ctk.CTkFrame(grid, fg_color="#F1F5FA", corner_radius=6)
        cell.grid(row=row, column=col, sticky="nsew", padx=2, pady=2)
        app._label(cell, title, 9, color).pack(padx=2, pady=(4, 0))
        value = app._label(cell, "--", 12, color)
        value.pack(pady=(0, 4))
        app.quote_metrics[key] = value

    watch = section(app, left, "LỌC VOLUME VN100")
    watch.pack(fill="x", padx=8, pady=5)
    app.volume_label = app._label(watch, "Chờ đủ nến ngày DNSE", 11, app.MUTED, justify="left", anchor="w")
    app.volume_label.pack(fill="x", padx=12, pady=(0, 5))
    app._button(watch, "THAM SỐ TÍN HIỆU", app._open_signal_settings, height=30).pack(fill="x", padx=8, pady=(2, 8))
    app._label(left, footer_text(git_revision()), 10, app.MUTED).pack(fill="x", pady=9)

    main = app.right = ctk.CTkFrame(app, fg_color="transparent")
    main.grid(row=0, column=1, sticky="nsew", padx=12, pady=12)
    main.grid_columnconfigure(0, weight=1)
    main.grid_rowconfigure(1, weight=4, minsize=130)
    main.grid_rowconfigure(2, weight=2, minsize=120)
    main.grid_rowconfigure(3, weight=0)
    header = ctk.CTkFrame(main, fg_color="transparent")
    header.grid(row=0, column=0, sticky="ew", pady=(0, 6))
    app._label(header, "THEO DÕI THỊ TRƯỜNG", 18, app.TEXT).pack(side="left")
    app.count_label = app._label(header, "", 11, app.MUTED)
    app.count_label.pack(side="right")
    scale = ctk.ScalingTracker.get_widget_scaling(app)
    style = ttk.Style(app)
    style.theme_use("clam")
    style.configure("VikingDesk.Treeview", background=app.SURFACE, fieldbackground=app.SURFACE,
        foreground=app.TEXT, rowheight=round(28 * scale), font=("Segoe UI", -round(12 * scale)), borderwidth=0)
    style.configure("VikingDesk.Treeview.Heading", background="#E7EEF7", foreground=app.TEXT,
        font=("Segoe UI", -round(12 * scale), "bold"), padding=(5, round(7 * scale)), relief="flat")
    style.map("VikingDesk.Treeview", background=[("selected", app.BLUE)], foreground=[("selected", "white")])
    board = section(app, main, "BẢNG MÃ · PREVIEW ENTRY / EXIT")
    board.grid(row=1, column=0, sticky="nsew", pady=(0, 7))
    app.market_tree = tree(app, board, (("symbol", "MÃ", 52), ("price", "GIÁ", 72), ("change", "+/- %", 65),
        ("volume_change", "VOL +/-", 75), ("preview", "PREVIEW", 145), ("buy_ema", "EMA BUY", 135), ("sell_ema", "EMA SELL", 135),
        ("rsi", "RSI", 105), ("whipsaw", "WHIPSAW", 80)), height=6)
    app.market_tree.bind("<<TreeviewSelect>>", app._select_market)

    signals = section(app, main, "TÍN HIỆU / THEO DÕI EXIT")
    signals.grid(row=2, column=0, sticky="nsew", pady=(0, 7))
    controls = ctk.CTkFrame(signals, fg_color="transparent")
    controls.pack(fill="x", padx=8, pady=(0, 4))
    app.filter_picker = ctk.CTkOptionMenu(controls, variable=app.filter, values=["Tất cả", *STATUSES.values()],
        fg_color=app.BLUE, width=150, height=26, font=("Segoe UI", 11), command=lambda _: app._render_signals())
    app.filter_picker.pack(side="left")
    app._label(controls, "Chuột phải: theo dõi / tạm ngừng / EXIT", 10, app.MUTED).pack(side="right")
    app.signal_tree = tree(app, signals, (("symbol", "MÃ", 50), ("entry_price", "ENTRY", 70),
        ("last_price", "GIÁ", 70), ("change", "+/- %", 60), ("preview", "PREVIEW", 130),
        ("sl", "SL", 70), ("tp", "TP", 70), ("protect", "BẢO VỆ", 78),
        ("status", "TRẠNG THÁI", 105), ("last_exit", "EXIT", 65), ("id", "ID", 67),
        ("entry_at", "LÚC ENTRY", 110)), height=4)
    app.signal_tree.bind("<Button-3>", app._context_menu)
    app.signal_tree.bind("<Control-a>", app._select_all)
    app.signal_tree.bind("<<TreeviewSelect>>", app._select_signal)
    app.menu = tk.Menu(app, tearoff=False, bg="#FFFFFF", fg=app.TEXT, activebackground="#DCEAF7")
    for label, action in (("THEO DÕI / TIẾP TỤC", "FOLLOW"), ("TẠM NGỪNG BÁO", "PAUSE"), ("EXIT — KẾT THÚC", "EXIT")):
        app.menu.add_command(label=label, command=lambda a=action: app._transition(a))

    app.preview_frame = section(app, main, "PREVIEW · CHỈ ĐỌC")
    app.preview_frame.grid(row=3, column=0, sticky="ew", pady=(0, 4))
    app.preview_source = app._label(app.preview_frame, "Chọn mã để xem preview", 10, app.MUTED, anchor="w")
    app.preview_source.pack(fill="x", padx=12, pady=(0, 4))
    cards = ctk.CTkFrame(app.preview_frame, fg_color="transparent")
    cards.pack(fill="x", padx=6, pady=(0, 7))
    app.preview_labels = {}
    for index, (key, title) in enumerate((("entry", "ENTRY / GIAO CẮT"), ("indicators", "EMA / RSI / ATR"),
                                        ("whipsaw", "WHIPSAW / XÁC NHẬN"), ("exit", "ĐIỀU KIỆN EXIT"))):
        cards.grid_columnconfigure(index, weight=1, uniform="previews")
        card = ctk.CTkFrame(cards, fg_color="#F1F5FA", corner_radius=7)
        card.grid(row=0, column=index, sticky="nsew", padx=3)
        app._label(card, title, 10, app.BLUE, anchor="w").pack(fill="x", padx=9, pady=(7, 3))
        body = app._label(card, "--", 11, app.TEXT, anchor="nw", justify="left")
        body.pack(fill="both", expand=True, padx=9, pady=(0, 8))
        app.preview_labels[key] = body
    def wrap_previews(_event=None):
        for label in app.preview_labels.values():
            label.configure(wraplength=max(100, int(label.winfo_width() / scale) - 8))
    cards.bind("<Configure>", wrap_previews)
    app.notice_label = app._label(main, "Tín hiệu tham chiếu qua Telegram", 10,
                                  app.MUTED, anchor="w")
    app.notice_label.grid(row=4, column=0, sticky="ew", pady=(3, 0))
    app._render_signals()
