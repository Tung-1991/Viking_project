"""Viking desk panels: market board, signal table and read-only rule preview."""
import tkinter as tk
from tkinter import ttk

import customtkinter as ctk

from ..branding import footer_text, git_revision


MARKET_COLUMNS = (
    ("rank", "STT", 40), ("symbol", "Mã", 54), ("price", "Giá", 76), ("change", "+/− %", 64),
    ("volume_change", "KL ±%", 76), ("filter", "Lọc KL", 100),
    ("previous_average", "KL TB trước", 108), ("recent_average", "KL TB mới", 108), ("preview", "Điều kiện", 148),
    ("sl", "SL", 69), ("dynamic", "DYNAMIC", 77), ("arm", "ARM", 69),
    ("buy_ema", "EMA vào", 101), ("sell_ema", "EMA E", 101), ("rsi", "RSI", 105),
    ("whipsaw", "WHIPSAW", 80),
)


def tree(app, parent, columns, *, height, fixed_columns=False, preview=False):
    container = ctk.CTkFrame(parent, fg_color=app.SURFACE, corner_radius=0)
    container.pack(fill="both", expand=True, padx=12, pady=(0, 8))
    container.grid_columnconfigure(0, weight=1)
    container.grid_rowconfigure(0, weight=1)
    widget = ttk.Treeview(container, columns=tuple(key for key, _, _ in columns), show="headings",
                          selectmode="none" if preview else "extended",
                          style="VikingPreview.Treeview" if preview else "VikingDesk.Treeview", height=height)
    scale = ctk.ScalingTracker.get_widget_scaling(app)
    for key, label, width in columns:
        widget.heading(key, text=label)
        widget.column(key, width=round(width * scale), minwidth=round(min(width, 55) * scale),
                      anchor="w" if preview or key == "status" else "center",
                      stretch=not fixed_columns and key in {"prices", "preview", "status", "detail"})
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
    existing = set(order)
    for key, (values, tags) in rows.items():
        if key not in existing:
            widget.insert("", "end", iid=key, values=values, tags=tags)
            continue
        previous = widget.item(key)
        if tuple(map(str, previous["values"])) != tuple(map(str, values)) or tuple(previous["tags"]) != tags:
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
    for label, command, width in (("Tham số", app._open_signal_settings, 80), ("Lịch sử", app._open_history, 76),
                                  ("Thông báo", app._open_notifications, 96), ("Kết nối", app._open_connections, 80)):
        ctk.CTkButton(navigation, text=label, command=command, width=width, height=31, corner_radius=0,
                      font=("Segoe UI", 14), fg_color=app.SURFACE, hover_color=app.LINE,
                      border_width=1, border_color=app.LINE, text_color=app.TEXT).pack(side="left", padx=(0, 6))

    session_bar = ctk.CTkFrame(header, fg_color=app.SURFACE, corner_radius=0)
    session_bar.pack(fill="x", pady=(6, 0))
    app.session_back = app._button(session_bar, "‹ Back", lambda: app._move_session(1), width=77, height=30)
    app.session_back.pack(side="left", padx=(6, 3), pady=4)
    app.session_next = app._button(session_bar, "Next ›", lambda: app._move_session(-1), width=77, height=30)
    app.session_next.pack(side="left", padx=3, pady=4)
    app.session_choice = ctk.CTkOptionMenu(session_bar, values=["Hiện tại"], command=app._select_session,
        width=126, height=30, corner_radius=0, fg_color=app.TEXT, button_color=app.ACCENT)
    app.session_choice.pack(side="left", padx=3, pady=4)
    app._button(session_bar, "Hôm nay", lambda: app._select_session("Hiện tại"), width=83, height=30).pack(side="left", padx=3)
    app.session_summary = app._label(session_bar, "", 12, app.MUTED, anchor="w")
    app.session_summary.pack(side="left", padx=8, fill="x", expand=True)

    scale = ctk.ScalingTracker.get_widget_scaling(app)
    style = ttk.Style(app)
    style.theme_use("clam")
    style.configure("VikingDesk.Treeview", background=app.SURFACE, fieldbackground=app.SURFACE,
        foreground=app.TEXT, rowheight=round(32 * scale), font=("Segoe UI", -round(14 * scale)), borderwidth=0)
    style.configure("VikingDesk.Treeview.Heading", background="#EDF0ED", foreground=app.TEXT,
        font=("Segoe UI", -round(13 * scale), "bold"), padding=(5, round(7 * scale)), relief="flat")
    style.configure("VikingPreview.Treeview", background=app.SURFACE, fieldbackground=app.SURFACE,
        foreground=app.TEXT, rowheight=round(25 * scale), font=("Segoe UI", -round(13 * scale)), borderwidth=0)
    style.configure("VikingPreview.Treeview.Heading", background="#EDF0ED", foreground=app.TEXT,
        font=("Segoe UI", -round(12 * scale), "bold"), padding=(5, round(6 * scale)), relief="flat")
    style.map("VikingDesk.Treeview", background=[("selected", "#DDECE4")], foreground=[("selected", app.TEXT)])
    for orientation in ("Horizontal", "Vertical"):
        style.configure(f"VikingDesk.{orientation}.TScrollbar", background="#DFE5DF", troughcolor=app.SURFACE,
                        bordercolor=app.SURFACE, lightcolor=app.SURFACE, darkcolor=app.SURFACE,
                        arrowcolor=app.MUTED, width=max(8, round(10 * scale)))

    workspace = ctk.CTkFrame(main, fg_color="transparent")
    workspace.grid(row=1, column=0, sticky="nsew")
    workspace.grid_columnconfigure(0, weight=2, uniform="signal_desk")
    workspace.grid_columnconfigure(1, weight=1, uniform="signal_desk")
    workspace.grid_rowconfigure(0, weight=1)
    list_panel = ctk.CTkFrame(workspace, fg_color=app.SURFACE, corner_radius=0)
    list_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 7))
    list_tabs = ctk.CTkFrame(list_panel, fg_color="transparent")
    list_tabs.pack(fill="x", padx=10, pady=(8, 4))
    app.market_tab = app._button(list_tabs, "VN100", app._open_market, width=74, height=29)
    app.market_tab.pack(side="left", padx=(0, 5))
    app.signal_tab = app._button(list_tabs, "Đang theo dõi", app._open_tracked_signals, width=117, height=29)
    app.signal_tab.pack(side="left")
    list_body = ctk.CTkFrame(list_panel, fg_color="transparent")
    list_body.pack(fill="both", expand=True)
    list_body.grid_columnconfigure(0, weight=1)
    list_body.grid_rowconfigure(0, weight=1)
    app.market_panel = ctk.CTkFrame(list_body, fg_color=app.SURFACE, corner_radius=0)
    app.market_panel.grid(row=0, column=0, sticky="nsew")
    build_market_layout(app, app.market_panel)

    signals = app.tracked_panel = ctk.CTkFrame(list_body, fg_color=app.SURFACE, corner_radius=0)
    signals.grid(row=0, column=0, sticky="nsew", pady=(6, 0))
    signals.grid_remove()
    tracked_controls = ctk.CTkFrame(signals, fg_color="transparent")
    tracked_controls.pack(fill="x", padx=12, pady=(0, 6))
    app.tracked_filter = ctk.CTkOptionMenu(tracked_controls,
        values=["Tất cả mã", "Đang mở", "Đã EXIT", "Tất cả lượt"], command=lambda _value: app._render_signals(),
        width=125, height=30, corner_radius=0, fg_color=app.TEXT, button_color=app.ACCENT)
    app.tracked_filter.pack(side="left", padx=(0, 7))
    app.tracked_summary = app._label(tracked_controls, "", 12, app.MUTED, anchor="w")
    app.tracked_summary.pack(side="left", fill="x", expand=True)
    app.signal_tree = tree(app, signals, (("symbol", "Mã", 58), ("entry_at", "Ngày giờ vào", 134),
        ("entry_price", "Giá vào", 82), ("last_price", "Hiện tại/Ra", 90), ("pnl", "P/L giá", 74),
        ("status", "Trạng thái", 145), ("closed_at", "Ngày giờ EXIT", 134), ("reason", "Lý do EXIT", 100),
        ("sl", "SL", 75), ("dynamic", "DYNAMIC", 82), ("arm", "ARM", 74),
        ("observed_at", "Cập nhật", 125)), height=6)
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

    app.preview_frame = ctk.CTkFrame(workspace, fg_color=app.SURFACE, corner_radius=0)
    app.preview_frame.grid(row=0, column=1, sticky="nsew")
    build_details_layout(app, app.preview_frame)

    footer = ctk.CTkFrame(main, fg_color="transparent")
    footer.grid(row=3, column=0, sticky="ew")
    app.notice_label = app._label(footer, "", 12, app.MUTED, height=22, anchor="w")
    app.notice_label.pack(side="left")
    app._label(footer, footer_text(git_revision()), 12, app.MUTED, height=22).pack(side="right")


def build_history_layout(app, window):
    frame = ctk.CTkFrame(window, fg_color=app.SURFACE, corner_radius=0)
    frame.pack(fill="both", expand=True, padx=8, pady=8)
    app._button(frame, "Xuất Excel", app._export_history, width=100, height=30).pack(anchor="e", padx=12, pady=5)
    app.history_tree = tree(app, frame, (("time", "Thời điểm sự kiện", 140), ("symbol", "Mã", 58),
        ("entry_at", "Ngày giờ vào", 140), ("entry_price", "Giá vào", 82), ("event_price", "Giá sự kiện", 90),
        ("pnl", "P/L giá", 80), ("reason", "Sự kiện", 114), ("telegram", "Telegram", 125)), height=6)
    app.history_tree.bind("<Double-Button-1>", app._open_history_details)
    app.history_tree.bind("<Return>", app._open_history_details)


def build_market_layout(app, window):
    board = ctk.CTkFrame(window, fg_color=app.SURFACE, corner_radius=0)
    board.pack(fill="both", expand=True, padx=10, pady=8)
    controls = ctk.CTkFrame(board, fg_color="transparent", height=32)
    controls.pack(fill="x", padx=6, pady=(0, 4))
    controls.pack_propagate(False)
    app.volume_scan_button = app._button(controls, "Quét", app._request_volume_scan, width=80, height=30)
    app.volume_scan_button.pack(side="left")
    app.market_export_button = app._button(controls, "Xuất Excel", app._export_market, width=86, height=30,
                                          fg_color=app.TEXT, hover_color="#384941", state="disabled")
    app.market_export_button.pack(side="left", padx=(4, 0))
    app.market_telegram_button = app._button(controls, "Gửi Telegram", app._send_market_telegram, width=104,
        height=30, fg_color=app.TEXT, hover_color="#384941", state="disabled")
    app.market_telegram_button.pack(side="left", padx=(4, 0))
    filter_bar = ctk.CTkFrame(board, fg_color="transparent")
    filter_bar.pack(fill="x", padx=6, pady=(4, 0))
    app.market_search = ctk.CTkEntry(filter_bar, placeholder_text="Tìm mã", width=100, height=30)
    app.market_search.pack(side="left")
    app.market_search.bind("<KeyRelease>", lambda _event: app._rerender_market())
    app.market_filter = ctk.CTkOptionMenu(filter_bar, values=["Qua lọc", "Tất cả", "Tăng", "Giảm", "Không đạt", "Thiếu dữ liệu"],
        command=lambda _value: app._rerender_market(), width=125, height=30, corner_radius=0,
        fg_color=app.TEXT, button_color=app.ACCENT)
    app.market_filter.pack(side="left", padx=5)
    app.volume_label = app._label(board, "Chờ đủ nến ngày DNSE", 12, app.MUTED, anchor="w", justify="left", height=38)
    app.volume_label.pack(fill="x", padx=8)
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
    heading = ctk.CTkFrame(window, fg_color="transparent")
    heading.pack(fill="x", padx=12, pady=(8, 4))
    app.preview_title = app._label(heading, "Preview", 17, weight="bold", anchor="w")
    app.preview_title.pack(side="left")
    app.preview_state = app._label(heading, "", 13, app.ACCENT, weight="bold")
    app.preview_state.pack(side="right")
    app.preview_reason = app._label(window, "Chọn một mã", 13, height=23, anchor="w")
    app.preview_reason.pack(fill="x", padx=12)
    app.preview_source = app._label(window, "", 11, app.MUTED, height=20, anchor="w")
    app.preview_source.pack(fill="x", padx=12, pady=(0, 4))
    app.preview_tree = tree(app, window, (("item", "Mục", 100), ("detail", "Giá trị / điều kiện", 250)),
                            height=9, preview=True)
