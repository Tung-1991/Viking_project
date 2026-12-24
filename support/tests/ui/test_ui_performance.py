"""Related regression cases; fixtures and assertions are preserved."""
from types import SimpleNamespace
from tkinter import ttk
import customtkinter as ctk
import pytest
from viking_v2.dashboard.tables import DashboardTablesMixin, RUNNING_COLUMNS, RUNNING_SAMPLES
from viking_v2.dashboard.windows import _HoverHint
import tkinter as tk
from viking_v2.config import AppSettings
from viking_v2.dashboard.windows import StatusLabel


def test_callback_flood_yields_to_tk_and_keeps_remaining_callbacks(ui_root):
    import queue
    from viking_v2.dashboard.actions import DashboardActionsMixin

    calls, timers, pulses = [], [], []
    subject = SimpleNamespace(running=True, _ui_callbacks=queue.SimpleQueue(),
        _ui_watchdog=SimpleNamespace(pulse=lambda: pulses.append(True)),
        logger=SimpleNamespace(exception=lambda *_: None),
        after=lambda delay, callback: timers.append((delay, callback)))
    subject._drain_ui_callbacks = lambda: DashboardActionsMixin._drain_ui_callbacks(subject)
    for index in range(100):
        subject._ui_callbacks.put(lambda index=index: calls.append(index))
    subject._drain_ui_callbacks()
    assert 0 < len(calls) <= 32 and pulses == [True]
    assert calls == list(range(len(calls)))
    assert timers[0][0] == 50
    while len(calls) < 100:
        timers.pop(0)[1]()
    assert calls == list(range(100))


def test_callback_close_stops_drain_without_touching_closed_tk():
    import queue
    from viking_v2.dashboard.actions import DashboardActionsMixin

    subject = SimpleNamespace(running=True, _ui_callbacks=queue.SimpleQueue(),
        after=lambda *_: pytest.fail("timer scheduled after close"))
    subject._ui_callbacks.put(lambda: setattr(subject, "running", False))
    subject._ui_callbacks.put(lambda: pytest.fail("callback after close"))
    DashboardActionsMixin._drain_ui_callbacks(subject)


@pytest.mark.parametrize("hidden", ["withdrawn", "iconic", "transparent"])
def test_dormant_popup_defers_dpi_and_reveals_latest_scale_without_losing_draft(ui_root, monkeypatch, hidden):
    from viking_v2.dashboard import display
    from viking_v2.dashboard.windows import _window, StableTabview
    from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker
    dpi = [1.0]
    monkeypatch.setattr(ScalingTracker, "get_window_dpi_scaling", classmethod(lambda cls, window: dpi[0]))
    monkeypatch.setattr(display, "monitor_work_area", lambda window: (0, 0, 6000, 4000))
    top = _window(ui_root, "Offline DPI", "650x450")
    tabs = StableTabview(top)
    tabs.pack(fill="both", expand=True)
    tabs.add("FIRST")
    page = tabs.add("DRAFT")
    entry = ctk.CTkEntry(page)
    entry.pack()
    entry.insert(0, "Chưa lưu 123")
    tabs.set("DRAFT")
    calls = []
    callback = lambda *args: calls.append(args)
    ScalingTracker.add_widget(callback, top)
    try:
        top.update()
        if hidden == "transparent":
            top.attributes("-alpha", 0)
        elif hidden == "iconic":
            top.iconify()
        else:
            top.withdraw()
        top.update_idletasks()
        state, alpha = top.state(), top.attributes("-alpha")
        calls.clear()
        for value in (1.5, 1.25, 2.0):
            dpi[0] = value
            ScalingTracker.check_dpi_scaling()
        assert not calls
        assert top.state() == state and top.attributes("-alpha") == alpha
        assert ScalingTracker.window_dpi_scaling_dict[top] == 1.0
        top.deiconify()
        assert len(calls) == 1
        assert entry._get_widget_scaling() == 2.0 * ScalingTracker.widget_scaling
        assert tabs.get() == "DRAFT" and entry.get() == "Chưa lưu 123"
        assert top.attributes("-alpha") == alpha
        calls.clear()
        display.sync_window_display(top, showing=True)
        assert not calls
    finally:
        ScalingTracker.remove_widget(callback, top)
        top.destroy()


def test_display_poll_yields_between_visible_windows_and_keeps_alpha(ui_root, monkeypatch):
    import time
    from viking_v2.dashboard import display
    from viking_v2.dashboard.windows import _window
    from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker
    dpi = [1.0]
    monkeypatch.setattr(ScalingTracker, "get_window_dpi_scaling", classmethod(lambda cls, window: dpi[0]))
    monkeypatch.setattr(display, "monitor_work_area", lambda window: (0, 0, 6000, 4000))
    tops = [_window(ui_root, "Offline DPI", "300x240") for _ in range(3)]
    counts = [0, 0, 0]
    def record(index):
        def callback(*_):
            counts[index] += 1
        return callback
    callbacks = [record(index) for index in range(3)]
    try:
        for top, callback in zip(tops, callbacks):
            ScalingTracker.add_widget(callback, top)
            top.attributes("-alpha", 0.7)
        ui_root.update()
        dpi[0] = 1.5
        ScalingTracker.check_dpi_scaling()
        assert sum(counts) == 1
        ScalingTracker.check_dpi_scaling()
        assert sum(counts) == 1  # Do not interleave another tree's resize wave.
        deadline = time.monotonic() + 4
        while sum(counts) < 3:
            ready = tk.BooleanVar(master=ui_root, value=False)
            ui_root.after(20, lambda: ready.set(True))
            ui_root.wait_variable(ready)
            assert time.monotonic() < deadline
        assert counts == [1, 1, 1]
        assert all(abs(top.attributes("-alpha") - 0.7) < 0.01 for top in tops)
        dpi[0] = 0.0
        ScalingTracker.check_dpi_scaling()
        assert counts == [1, 1, 1]
    finally:
        for top, callback in zip(tops, callbacks):
            ScalingTracker.remove_widget(callback, top)
            top.destroy()


def test_closing_poll_owner_keeps_automatic_dpi_tracking_alive(ui_root, monkeypatch):
    import time
    from viking_v2.dashboard import display
    from viking_v2.dashboard.windows import _window
    from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker
    dpi = [1.0]
    monkeypatch.setattr(ScalingTracker, "get_window_dpi_scaling", classmethod(lambda cls, window: dpi[0]))
    monkeypatch.setattr(display, "monitor_work_area", lambda window: (0, 0, 6000, 4000))
    first, survivor = (_window(ui_root, "Close", "400x300"), _window(ui_root, "Keep", "400x300"))
    try:
        ui_root.update()
        ScalingTracker.check_dpi_scaling()
        first.event_generate("<FocusIn>")
        assert ScalingTracker._viking_poll[0] is first
        first.destroy()
        owner, handle = ScalingTracker._viking_poll
        assert owner is not first
        assert handle in ui_root.tk.splitlist(ui_root.tk.call("after", "info"))
        dpi[0] = 1.5
        deadline = time.monotonic() + 3
        while survivor._get_window_scaling() != 1.5 * ScalingTracker.window_scaling:
            ready = tk.BooleanVar(master=ui_root, value=False)
            ui_root.after(20, lambda: ready.set(True))
            ui_root.wait_variable(ready)
            assert time.monotonic() < deadline
    finally:
        if first.winfo_exists():
            first.destroy()
        survivor.destroy()


def test_initial_geometry_uses_monitor_work_area_and_scales_size_once(ui_root, monkeypatch):
    from viking_v2.dashboard import display
    monkeypatch.setattr(display, "monitor_work_area", lambda window: (-1920, -100, 0, 980))
    window = SimpleNamespace(_get_window_scaling=lambda: 2.0)
    geometry = display.initial_geometry(window, 1650, 1000)
    width, height, x, y = ctk.CTk._parse_geometry_string(geometry)
    assert (width, height) == (944, 512)
    assert -1920 <= x and x + width * 2 <= 0
    assert -100 <= y and y + height * 2 <= 980


def test_inactive_tab_applies_latest_dpi_on_map_and_preserves_values(ui_root, monkeypatch):
    import time
    from viking_v2.dashboard import display
    from viking_v2.dashboard.windows import _window, StableTabview
    from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker
    dpi = [1.0]
    monkeypatch.setattr(ScalingTracker, "get_window_dpi_scaling", classmethod(lambda cls, window: dpi[0]))
    monkeypatch.setattr(display, "monitor_work_area", lambda window: (0, 0, 6000, 4000))
    top = _window(ui_root, "Inactive page", "700x480")
    tabs = StableTabview(top)
    tabs.pack(fill="both", expand=True)
    tabs.add("ACTIVE")
    page = tabs.add("DRAFT")
    entry = ctk.CTkEntry(page, font=("Segoe UI", 14))
    entry.pack()
    entry.insert(0, "Chưa lưu")
    try:
        top.update_idletasks()
        original = entry._get_widget_scaling()
        for value in (1.5, 1.25, 2.0):
            dpi[0] = value
            display.sync_window_display(top)
        assert entry._get_widget_scaling() == original
        assert entry._viking_pending_scaling is not None
        tabs.set("DRAFT")
        deadline = time.monotonic() + 3
        while (not entry.winfo_ismapped() or entry._viking_pending_scaling is not None
               or getattr(top, "_viking_paints", {})):
            ready = tk.BooleanVar(master=ui_root, value=False)
            ui_root.after(20, lambda: ready.set(True))
            ui_root.wait_variable(ready)
            assert time.monotonic() < deadline
        assert entry._get_widget_scaling() == 2.0 * ScalingTracker.widget_scaling
        assert entry._viking_dpi_draw is None
        assert entry.get() == "Chưa lưu"
    finally:
        top.destroy()


def test_dpi_keeps_maximized_window_and_native_frame_inside_work_area(ui_root, monkeypatch):
    import sys
    if sys.platform != "win32":
        pytest.skip("Windows frame and maximized state")
    from viking_v2.dashboard import display
    from viking_v2.dashboard.windows import _window
    from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker
    dpi = [1.0]
    monkeypatch.setattr(ScalingTracker, "get_window_dpi_scaling", classmethod(lambda cls, window: dpi[0]))
    top = _window(ui_root, "Offline zoom", "900x600")
    try:
        top.update_idletasks()
        preferred = top._current_width, top._current_height
        top.state("zoomed")
        top.update_idletasks()
        dpi[0] = 1.5
        display.sync_window_display(top)
        top.update_idletasks()
        assert top.state() == "zoomed"
        assert (top._current_width, top._current_height) == preferred
        left, upper, right, bottom = display.monitor_work_area(top)
        frame_w, frame_h = display._frame_size(top)
        assert top.winfo_width() >= right - left - frame_w - 8
        assert top.winfo_height() >= bottom - upper - frame_h - 8
        top.attributes("-fullscreen", True)
        top.update_idletasks()
        before = top.winfo_width(), top.winfo_height(), top.winfo_x(), top.winfo_y()
        display.fit_work_area(top)
        top.update_idletasks()
        assert (top.winfo_width(), top.winfo_height(), top.winfo_x(), top.winfo_y()) == before
        top.attributes("-fullscreen", False)
        top.state("normal")
        top.geometry(display.initial_geometry(top, 10000, 10000))
        top.update_idletasks()
        display.fit_work_area(top)
        top.update_idletasks()
        left, upper, right, bottom = display.monitor_work_area(top)
        frame_w, frame_h = display._frame_size(top)
        assert top.winfo_width() + frame_w <= right - left
        assert top.winfo_height() + frame_h <= bottom - upper
    finally:
        top.destroy()
    assert top not in ScalingTracker.window_dpi_scaling_dict


def test_rule_preload_receives_new_dpi_before_restoring_alpha(ui_root, monkeypatch):
    import sys
    import time
    if sys.platform != "win32":
        pytest.skip("Windows invisible preload")
    from viking_v2.rules.window import RuleSettingsPopup
    from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker
    dpi = [1.0]
    monkeypatch.setattr(ScalingTracker, "get_window_dpi_scaling", classmethod(lambda cls, window: dpi[0]))
    popup = RuleSettingsPopup(ui_root, AppSettings(), "PAPER", lambda: None,
                              defer_build=True, show_on_create=False)
    original_attributes = popup.top.attributes
    restored = []
    def attributes(*args):
        if args == ("-alpha", 1.0):
            restored.append(popup.phase1_market_card._get_widget_scaling())
        return original_attributes(*args)
    monkeypatch.setattr(popup.top, "attributes", attributes)
    try:
        deadline = time.monotonic() + 10
        while popup._building:
            ready = tk.BooleanVar(master=ui_root, value=False)
            ui_root.after(20, lambda: ready.set(True))
            ui_root.wait_variable(ready)
            assert time.monotonic() < deadline
        dpi[0] = 1.5
        ScalingTracker.check_dpi_scaling()
        assert popup.top.attributes("-alpha") == 0
        popup.show()
        assert restored == [1.5 * ScalingTracker.widget_scaling]
        assert popup.top._get_window_scaling() == 1.5 * ScalingTracker.window_scaling
    finally:
        popup._close()


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_native_popup_table_scales_once_and_keeps_rows_selection_and_scroll(ui_root, monkeypatch, mode):
    from viking_v2.dashboard import display
    from viking_v2.dashboard.windows import _window
    from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker
    dpi = [1.0]
    monkeypatch.setattr(ScalingTracker, "get_window_dpi_scaling", classmethod(lambda cls, window: dpi[0]))
    monkeypatch.setattr(display, "monitor_work_area", lambda window: (0, 0, 6000, 4000))
    top = _window(ui_root, mode, "700x420")
    tree = ttk.Treeview(top, columns=("value",), show="headings", selectmode="extended")
    tree.column("value", width=120, minwidth=90)
    tree.pack(fill="both", expand=True)
    tree.tag_configure("day", font=("Segoe UI", 12, "bold"))
    for index in range(120):
        tree.insert("", "end", iid=f"row-{index}", values=(f"{mode} {index}",))
    point_scale = ui_root.tk.call("tk", "scaling")
    try:
        display.scale_native_tree(tree, font=("Segoe UI", 14), heading_font=("Segoe UI", 13, "bold"), rowheight=48)
        top.update()
        tree.selection_set(("row-33", "row-34"))
        tree.focus("row-33")
        tree.yview_moveto(0.4)
        first = tree.yview()[0]
        rows = tree.get_children()
        for scale in (1.5, 1.25, 2.0, 1.0):
            dpi[0] = scale
            ui_root.tk.call("tk", "scaling", 3.0)
            display.sync_window_display(top)
            top.update_idletasks()
            style = ttk.Style(tree)
            name = tree.cget("style")
            font = tree.tk.splitlist(style.lookup(name, "font"))
            assert int(font[1]) == -round(14 * 4 / 3 * scale * ScalingTracker.widget_scaling)
            tag_font = tree.tk.splitlist(tree.tag_configure("day", "font"))
            assert int(tag_font[1]) == -round(12 * 4 / 3 * scale * ScalingTracker.widget_scaling)
            assert int(style.lookup(name, "rowheight")) >= round(48 * scale * ScalingTracker.widget_scaling)
            assert tree.get_children() == rows and tree.selection() == ("row-33", "row-34")
            assert tree.focus() == "row-33"
            assert abs(tree.yview()[0] - first) <= 1 / 120
    finally:
        ui_root.tk.call("tk", "scaling", point_scale)
        top.destroy()



# table interaction performance
@pytest.fixture
def running_table(ui_root):
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    top.geometry("1100x420+0+0")
    style = ttk.Style(top)
    style.configure("Interaction.Treeview", background="#22262D", foreground="#E8EBEF")
    style.map("Interaction.Treeview", background=[("selected", "#5545A6")])
    tree = ttk.Treeview(top, style="Interaction.Treeview", selectmode="extended")
    tree.pack(fill="both", expand=True)
    DashboardTablesMixin._configure_tree(tree, RUNNING_COLUMNS)
    values = tuple(RUNNING_SAMPLES.get(key, "—") for key in RUNNING_COLUMNS)
    for n in range(160):
        tree.insert("", "end", iid=f"row-{n}", values=values, tags=("waiting",))
    tree.tag_configure("waiting", background="#42351B")
    tree._viking_override_rows = {"row-0": ["E: ALERT"]}
    tree.set("row-0", "Override", "X")
    top.update()
    yield top, tree, tree._viking_table_cells
    top.destroy()


def test_pointer_events_reach_tree_without_repainting_and_keep_native_actions(running_table, monkeypatch):
    top, tree, cells = running_table
    draws, actions, copied = [], [], []
    monkeypatch.setattr(cells, "draw", lambda: draws.append(True))
    tree.bind("<Button-3>", lambda event: actions.append((event.widget, tree.identify_row(event.y))))
    tree.bind("<Control-c>", lambda event: copied.append(event.widget))
    x, y, *_ = tree.bbox("row-0", "Order")
    event = SimpleNamespace(x=x - cells.canvas.winfo_x() + 20,
                            y=y - cells.canvas.winfo_y() + 10, state=0)
    for _ in range(100):
        cells.forward(event, "<Motion>", cells.canvas)
    top.update_idletasks()
    assert draws == []
    cells.forward(event, "<Button-1>", cells.canvas)
    cells.forward(event, "<ButtonRelease-1>", cells.canvas)
    top.update()
    assert tree.selection() == ("row-0",)
    assert top.focus_get() is tree
    tree.event_generate("<Control-c>")
    assert copied == [tree]
    cells.forward(event, "<Button-3>", cells.canvas)
    assert actions == [(tree, "row-0")]


@pytest.mark.parametrize("scale", [1.0, 1.5, 2.0])
def test_scroll_reuses_one_surface_preserves_data_and_refreshes_paint(running_table, scale):
    top, tree, cells = running_table
    previous = ctk.ScalingTracker.widget_scaling
    values = tree.item("row-0", "values")
    try:
        ctk.set_widget_scaling(scale)
        tree.selection_set("row-0")
        top.update()
        children = tree.winfo_children()
        assert children == [cells.canvas]
        for step in range(80):
            tree.xview_moveto((step % 16) / 15)
            tree.yview_moveto((step % 20) / 20)
            top.update_idletasks()
            assert tree.winfo_children() == children
            assert tree.selection() == ("row-0",)
        # Repeated traversal must not allocate an item per order in the book.
        item_count = len(cells.canvas.find_all())
        for step in range(20):
            tree.yview_moveto(step / 20)
            top.update_idletasks()
        assert len(cells.canvas.find_all()) <= item_count + len(RUNNING_COLUMNS)
        assert tree.item("row-0", "values") == values
        tree.yview_moveto(0)
        tree.xview_moveto(1)
        top.update_idletasks()
        marker = cells.text_items["row-0", "Override"]
        assert cells.canvas.itemcget(marker, "fill") == "#B45309"
        assert cells.canvas.itemcget(cells.row_items["row-0"], "fill") == "#5545A6"
        long_text = "\n".join(f"Dòng {n}: Chi tiết mới " + "rất dài " * 40 for n in range(9))
        tree.set("row-0", "Status", long_text)
        cells.schedule()
        top.update_idletasks()
        painted = cells.canvas.itemcget(cells.text_items["row-0", "Status"], "text")
        assert painted.startswith("Dòng 0: Chi tiết mới") and "…" in painted
        assert len(painted.splitlines()) == 3
        assert tree._viking_column_hint.text_for("row-0", "Status").endswith(long_text)
        # With no rows the surface must reveal the native empty table.
        tree.delete(*tree.get_children())
        cells.schedule()
        top.update_idletasks()
        assert not cells.canvas.winfo_manager()
    finally:
        ctk.set_widget_scaling(previous)


@pytest.mark.parametrize("table_hint", [False, True])
def test_hint_open_does_not_drain_pending_ui_work(running_table, table_hint):
    top, tree, cells = running_table
    hint = tree._viking_column_hint if table_hint else _HoverHint(tree, "Chi tiết trạng thái")
    pending = []
    top.after_idle(lambda: pending.append(True))
    try:
        if table_hint:
            hint.target = ("row-0", "Order")
            hint.show(hint.target, 50, 50)
        else:
            hint._show()
        assert pending == []
        top.update_idletasks()
        assert pending == [True]
        assert hint.popup.winfo_ismapped()
    finally:
        (hint.hide if table_hint else hint._hide)()


def test_hover_switch_coalesces_motion_and_scroll_dismisses_it(running_table):
    top, tree, cells = running_table
    hint = tree._viking_column_hint
    hint.target = ("row-0", "Order")
    hint.show(hint.target, 50, 50)
    top.update_idletasks()
    x, y, *_ = tree.bbox("row-1", "Order")
    event = SimpleNamespace(x=x + 20, y=y + 10, state=0)
    hint.motion(event)
    timer = hint.timer
    assert timer is not None
    for offset in range(100):
        hint.motion(SimpleNamespace(x=x + 20 + offset, y=y + 10, state=0))
        assert hint.timer == timer
    tree.xview_moveto(1)
    top.update_idletasks()
    assert hint.popup is hint.timer is hint.target is None
    assert timer not in tree.tk.splitlist(tree.tk.call("after", "info"))


# ui refresh performance
def test_unchanged_status_does_not_redraw_but_changed_values_are_visible(ui_root, monkeypatch):
    label = StatusLabel(ui_root, text="CHỜ BUY", text_color="#FF9900")
    draws = []
    native_updates = []
    original_draw = label._draw
    original_configure = label._label.configure
    monkeypatch.setattr(label, "_draw", lambda *args, **kwargs: (draws.append(True), original_draw(*args, **kwargs))[-1])
    monkeypatch.setattr(label._label, "configure", lambda *args, **kwargs: (
        native_updates.append(kwargs), original_configure(*args, **kwargs))[-1])
    try:
        for _ in range(20):
            label.configure(text="CHỜ BUY", text_color="#FF9900")
        assert draws == native_updates == []
        label.configure(text="ĐÃ XẾP BUY", text_color="#22C55E")
        assert label.cget("text") == label._label.cget("text") == "ĐÃ XẾP BUY"
        assert label._label.cget("fg") == "#22C55E"
        assert len(draws) == 1
        draws.clear()
        native_updates.clear()
        label.configure(text="ĐÃ XẾP BUY", text_color="#22C55E", wraplength=200)
        assert label.cget("wraplength") == 200
        assert native_updates
        label.configure(require_redraw=True)
        assert draws
    finally:
        label.destroy()


def test_status_textvariable_keeps_native_tk_updates(ui_root):
    value = tk.StringVar(master=ui_root, value="OTP CÒN HẠN")
    label = StatusLabel(ui_root, textvariable=value)
    try:
        value.set("OTP HẾT HẠN")
        assert label._label.cget("text") == "OTP HẾT HẠN"
        label.configure(text_color="#EF4444")
        assert label._label.cget("text") == "OTP HẾT HẠN"
    finally:
        label.destroy()


@pytest.mark.parametrize("popup_type", ["RULE", "CONNECTION", "BACKTEST", "HISTORY", "TABLE", "INFO"])
def test_popup_creation_leaves_pending_idle_callbacks_to_normal_event_loop(ui_root, popup_type):
    from viking_v2.backtest.window import BacktestPopup
    from viking_v2.connections.dnse.client import DNSEClient
    from viking_v2.connections.window import ConnectionPopup
    from viking_v2.dashboard.windows import DataTablePopup, HistoryPopup
    from viking_v2.rules.window import RuleSettingsPopup
    from viking_v2.dashboard.info import InfoPopup
    from viking_v2.backtest.data import HistoricalDataStore

    pending = []
    ui_root.after_idle(lambda: pending.append("normal idle"))
    settings = AppSettings()
    factories = {
        "RULE": lambda: RuleSettingsPopup(ui_root, settings, "PAPER", lambda: None),
        "CONNECTION": lambda: ConnectionPopup(ui_root, settings, "PAPER", DNSEClient(), lambda: None),
        "BACKTEST": lambda: BacktestPopup(ui_root, settings, None),
        "HISTORY": lambda: HistoryPopup(ui_root, lambda mode: [], signals_provider=lambda: []),
        "TABLE": lambda: DataTablePopup(ui_root, title="OFFLINE", columns=(("symbol", "MÃ", 100, "w"),),
                                        rows_provider=lambda mode: []),
        "INFO": lambda: InfoPopup(ui_root, lambda: settings, HistoricalDataStore(None)),
    }
    popup = factories[popup_type]()
    try:
        assert pending == []
        ui_root.update_idletasks()
        assert pending == ["normal idle"]
        assert popup.top.winfo_exists()
    finally:
        closer = getattr(popup, "close", None) or popup._close
        closer()


@pytest.mark.parametrize("popup_type", ["CONNECTION", "BACKTEST"])
@pytest.mark.parametrize("close_while_loading", [False, True])
def test_staged_popup_yields_preserves_draft_and_can_close_during_build(ui_root, popup_type, close_while_loading):
    import time
    from viking_v2.backtest.window import BacktestPopup
    from viking_v2.connections.dnse.client import DNSEClient
    from viking_v2.connections.window import ConnectionPopup
    settings = AppSettings()
    before = settings.to_dict()
    if popup_type == "CONNECTION":
        popup = ConnectionPopup(ui_root, settings, "PAPER", DNSEClient(), lambda: None, defer_build=True)
    else:
        popup = BacktestPopup(ui_root, settings, None, defer_build=True)
    assert popup._building and all(button.cget("state") == "disabled"
        for button in popup.tabs._segmented_button._buttons_dict.values())
    closer = getattr(popup, "close", None) or popup._close
    if close_while_loading:
        handles = tuple(popup.top._viking_after_ids)
        closer()
        current = ui_root.tk.splitlist(ui_root.tk.call("after", "info"))
        assert not set(handles).intersection(current)
        assert settings.to_dict() == before
        return
    pulses = []
    deadline = time.monotonic() + 10
    try:
        while popup._building:
            heartbeat = tk.BooleanVar(master=ui_root, value=False)
            ui_root.after(20, lambda: (pulses.append(time.monotonic()), heartbeat.set(True)))
            ui_root.wait_variable(heartbeat)
            assert time.monotonic() < deadline
        assert len(pulses) >= 3 and all(button.cget("state") == "normal"
            for button in popup.tabs._segmented_button._buttons_dict.values())
        if popup_type == "CONNECTION":
            editor = popup.dnse_key
        else:
            editor = next(iter(popup._rule_entries.values()))
        editor.delete(0, "end")
        editor.insert(0, "DRAFT")
        popup.hide()
        popup.show()
        assert editor.get() == "DRAFT" and settings.to_dict() == before
    finally:
        closer()


def test_info_reuses_unchanged_pages_and_updates_each_source(ui_root, monkeypatch):
    from viking_v2.backtest.data import HistoricalDataStore
    from viking_v2.dashboard.info import InfoPopup

    settings = AppSettings()
    store = HistoricalDataStore(None)
    rendered = []
    original = InfoPopup._clear
    monkeypatch.setattr(InfoPopup, "_clear", lambda self, name: (rendered.append(name), original(self, name))[-1])
    popup = InfoPopup(ui_root, lambda: settings, store)
    try:
        assert rendered == ["REAL", "BACKTEST"]
        real_children = popup.bodies["REAL"].winfo_children()
        backtest_children = popup.bodies["BACKTEST"].winfo_children()
        for _ in range(3):
            popup.hide()
            popup.show()
            popup.refresh()
        assert rendered == ["REAL", "BACKTEST"]
        assert popup.bodies["REAL"].winfo_children() == real_children
        assert popup.bodies["BACKTEST"].winfo_children() == backtest_children
        settings.manual_sell_pause_minutes += 5
        popup.show()
        assert rendered[-1] == "REAL" and len(rendered) == 3
        assert popup.bodies["BACKTEST"].winfo_children() == backtest_children
        store.save_settings({"initial_capital": 75_000_000})
        popup.refresh()
        assert rendered[-1] == "BACKTEST" and len(rendered) == 4
        store.save_scenarios([{"name": "New scenario"}])
        popup.refresh()
        assert rendered[-1] == "BACKTEST" and len(rendered) == 5
        monkeypatch.setattr(store, "list_runs", lambda: [{"run_id": "new-run"}])
        popup.refresh()
        assert rendered[-1] == "BACKTEST" and len(rendered) == 6
    finally:
        popup.close()
    popup.refresh()  # A delayed refresh after X must not call destroyed Tcl widgets.


def test_native_tk_callback_errors_reach_ui_log_and_keep_tk_running(ui_root, monkeypatch, caplog, capsys):
    import logging
    from viking_v2.dashboard.window import VikingApp

    monkeypatch.setattr(ui_root, "logger", logging.getLogger("offline-tk-callback"), raising=False)
    monkeypatch.setattr(ui_root, "report_callback_exception",
                        lambda *error: VikingApp.report_callback_exception(ui_root, *error))
    def failed_popup_callback():
        raise RuntimeError("offline popup callback failure")
    ready = tk.BooleanVar(master=ui_root, value=False)
    with caplog.at_level(logging.ERROR, logger="offline-tk-callback"):
        ui_root.after(0, failed_popup_callback)
        ui_root.after(10, lambda: ready.set(True))
        ui_root.wait_variable(ready)
    assert "Tk callback failed" in caplog.text
    assert "failed_popup_callback" in caplog.text
    assert "RuntimeError: offline popup callback failure" in caplog.text
    assert "offline popup callback failure" in capsys.readouterr().err
