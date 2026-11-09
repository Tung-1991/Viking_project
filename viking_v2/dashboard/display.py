"""Per-window display changes, without rescaling dormant popup trees."""
from functools import lru_cache, wraps
import logging
import math
import sys
import tkinter as tk
from time import monotonic

import customtkinter as ctk

from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker


@lru_cache(maxsize=1)
def _windows_api():
    import ctypes
    from ctypes import wintypes

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                    ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

    api = ctypes.WinDLL("user32", use_last_error=True)
    api.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    api.MonitorFromWindow.restype = wintypes.HANDLE
    api.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
    api.GetMonitorInfoW.restype = wintypes.BOOL
    api.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    api.GetAncestor.restype = wintypes.HWND
    for name in ("GetWindowRect", "GetClientRect"):
        method = getattr(api, name)
        method.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        method.restype = wintypes.BOOL
    if hasattr(api, "GetDpiForWindow"):
        api.GetDpiForWindow.argtypes = [wintypes.HWND]
        api.GetDpiForWindow.restype = wintypes.UINT
    return api, MonitorInfo


def _frame_size(window):
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            api, _ = _windows_api()
            hwnd = api.GetAncestor(window.winfo_id(), 2) or window.winfo_id()
            outer, client = wintypes.RECT(), wintypes.RECT()
            if api.GetWindowRect(hwnd, ctypes.byref(outer)) and api.GetClientRect(hwnd, ctypes.byref(client)):
                return (max(0, outer.right - outer.left - client.right + client.left),
                        max(0, outer.bottom - outer.top - client.bottom + client.top))
        except (AttributeError, OSError, tk.TclError):
            pass
    return 16, 40


def monitor_work_area(window):
    """Return native desktop coordinates, including negative monitor origins."""
    if sys.platform == "win32":
        try:
            import ctypes
            api, info_type = _windows_api()
            info = info_type()
            info.size = ctypes.sizeof(info)
            monitor = api.MonitorFromWindow(window.winfo_id(), 2)
            if api.GetMonitorInfoW(monitor, ctypes.byref(info)):
                area = info.work
                return area.left, area.top, area.right, area.bottom
        except (AttributeError, OSError, tk.TclError):
            pass
    return 0, 0, window.winfo_screenwidth(), window.winfo_screenheight()


def initial_geometry(window, width, height, *, parent=None):
    """CTk geometry takes logical sizes but native desktop positions."""
    left, top, right, bottom = monitor_work_area(parent or window)
    scale = (ScalingTracker.get_window_dpi_scaling(parent) * ScalingTracker.window_scaling
             if parent is not None else window._get_window_scaling())
    frame_w, frame_h = _frame_size(window)
    width = max(1, min(width, math.floor((right - left - frame_w - 16) / scale)))
    height = max(1, min(height, math.floor((bottom - top - frame_h - 16) / scale)))
    x = left + max(0, (right - left - round(width * scale)) // 2)
    y = top + max(0, (bottom - top - round(height * scale) - frame_h) // 3)
    return f"{width}x{height}+{x}+{y}"


def fit_work_area(window, *, showing=False):
    """Clamp native geometry without erasing the preferred logical size."""
    if not getattr(window, "_viking_display_managed", False):
        return
    if not showing and window.state() in {"iconic", "withdrawn"}:
        return
    left, top, right, bottom = monitor_work_area(window)
    scale = window._get_window_scaling()
    frame_w, frame_h = _frame_size(window)
    max_width = max(1, right - left - frame_w - 16)
    max_height = max(1, bottom - top - frame_h - 16)
    # Native bounds include the frame/caption; CTk retains logical preferences.
    bounds = (min(round(window._min_width * scale), max_width),
              min(round(window._min_height * scale), max_height),
              round(window._max_width * scale), round(window._max_height * scale))
    if getattr(window, "_viking_native_bounds", None) != bounds:
        tk.Wm.wm_minsize(window, *bounds[:2])
        tk.Wm.wm_maxsize(window, *bounds[2:])
        window._viking_native_bounds = bounds
    # Windows owns the maximized/fullscreen rectangle. A monitor-sized
    # wm maxsize also constrains maximize, leaving the app short of the screen.
    if window.state() == "zoomed" or window.attributes("-fullscreen"):
        return
    width = min(round(window._current_width * scale), max_width)
    height = min(round(window._current_height * scale), max_height)
    x = min(max(window.winfo_x(), left + 8), right - width - frame_w - 8)
    y = min(max(window.winfo_y(), top + 8), bottom - height - frame_h - 8)
    target = (width, height, x, y)
    if getattr(window, "_viking_fitted_geometry", None) == target:
        return
    window._viking_fitted_geometry = target
    window._viking_geometry_pending = True
    previous_job = getattr(window, "_viking_geometry_after", None)
    if previous_job is not None:
        window.after_cancel(previous_job)
    def settled():
        if getattr(window, "_viking_paints", {}):
            window._viking_geometry_after = window.after(50, settled)
            return
        window._viking_geometry_after = None
        window._viking_geometry_pending = False
        window._viking_atomic_paint = False
    window._viking_geometry_after = window.after(50, settled)
    # Keep _current_width/height as the requested logical size. Configure from
    # this clamp must not make every 125/150% round trip progressively shrink.
    tk.Wm.wm_geometry(window, f"{width}x{height}+{x}+{y}")


def _visible(window):
    return (window.state() not in {"withdrawn", "iconic"}
            and float(window.attributes("-alpha")) > 0)


def apply_window_scaling(window):
    """Inactive notebook pages catch up on Map, without changing their draft."""
    from customtkinter.windows.widgets.core_widget_classes import CTkBaseClass
    factor = (ScalingTracker.window_dpi_scaling_dict[window]
              if not ScalingTracker.deactivate_automatic_dpi_awareness else 1.0)
    scales = factor * ScalingTracker.widget_scaling, factor * ScalingTracker.window_scaling
    for callback in tuple(ScalingTracker.window_widgets_dict[window]):
        owner = getattr(callback, "__self__", None)
        active = True
        if isinstance(owner, CTkBaseClass):
            ancestor = owner
            while ancestor is not window:
                if not ancestor.winfo_manager():
                    active = False
                    break
                ancestor = ancestor.master
        if active:
            if owner is not None:
                owner._viking_pending_scaling = None
            callback(*scales)
        else:
            owner._viking_pending_scaling = (callback, scales)
            if not getattr(owner, "_viking_scale_bound", False):
                owner._viking_scale_bound = True
                def mapped(event, widget=owner):
                    pending = getattr(widget, "_viking_pending_scaling", None)
                    if event.widget is widget and pending:
                        widget._viking_pending_scaling = None
                        pending[0](*pending[1])
                tk.Misc.bind(owner, "<Map>", mapped, add="+")


def _queue_draw(widget, draw, args, kwargs):
    """Coalesce scale + Configure paints; give input a turn every 8 ms."""
    root = ScalingTracker.get_window_root_of_widget(widget)
    previous = getattr(widget, "_viking_dpi_draw", None)
    if previous and not previous[2].get("no_color_updates", False):
        kwargs = dict(kwargs, no_color_updates=False)
    widget._viking_dpi_draw = (draw, args, kwargs)
    queue = getattr(root, "_viking_paints", None)
    if queue is None:
        queue = root._viking_paints = {}
    queue[widget] = None
    if not getattr(widget, "_viking_paint_bound", False):
        widget._viking_paint_bound = True
        def mapped(event):
            pending = getattr(widget, "_viking_dpi_draw", None)
            if event.widget is widget and pending:
                _queue_draw(widget, *pending)
        def destroyed(event):
            if event.widget is widget:
                queue.pop(widget, None)
                widget._viking_dpi_draw = None
        tk.Misc.bind(widget, "<Map>", mapped, add="+")
        tk.Misc.bind(widget, "<Destroy>", destroyed, add="+")
    if getattr(root, "_viking_paint_after", None) is not None:
        return

    def paint():
        root._viking_paint_after = None
        deadline = monotonic() + 0.008
        while queue and monotonic() < deadline:
            target = next(iter(queue))
            del queue[target]
            if not target.winfo_exists() or not target.winfo_ismapped():
                continue  # Its current tab will paint at Map, with fresh sizes.
            pending = target._viking_dpi_draw
            target._viking_dpi_draw = None
            if pending:
                root._viking_painting = True
                try:
                    pending[0](target, *pending[1], **pending[2])
                finally:
                    root._viking_painting = False
        if queue:
            root._viking_paint_after = root.after(1, paint)
    root._viking_paint_after = root.after(1, paint)


def _install_deferred_scale_paints():
    def wrap(draw):
        @wraps(draw)
        def draw_when_ready(widget, *args, **kwargs):
            root = ScalingTracker.get_window_root_of_widget(widget)
            if (not getattr(root, "_viking_atomic_paint", False)
                    and not getattr(root, "_viking_painting", False)
                    and (getattr(root, "_viking_display_syncing", False)
                         or getattr(root, "_viking_geometry_pending", False)
                         or getattr(widget, "_viking_dpi_draw", None))):
                _queue_draw(widget, draw, args, kwargs)
                return
            return draw(widget, *args, **kwargs)
        return draw_when_ready
    for value in vars(ctk).values():
        if isinstance(value, type) and "_draw" in value.__dict__:
            value._draw = wrap(value._draw)


def sync_window_display(window, *, showing=False):
    """Synchronize just this window, on Tk, before revealing its cached form."""
    if not getattr(window, "_viking_display_managed", False):
        return False
    if getattr(window, "_viking_display_syncing", False):
        return False
    if not showing and not _visible(window):
        return False
    value = ScalingTracker.get_window_dpi_scaling(window)
    if not math.isfinite(value) or value <= 0:
        return False  # A disconnected/transient display is not a new 100% DPI.
    previous = ScalingTracker.window_dpi_scaling_dict.get(window)
    changed = previous != value or getattr(window, "_viking_scaling_pending", False)
    window._viking_display_syncing = True
    try:
        if changed:
            # The small main tree already fits one input turn. Avoid adding
            # paint-queue latency when all the expensive popup trees are idle.
            window._viking_atomic_paint = isinstance(window, tk.Tk) and not any(
                other is not window and _visible(other) for other in ScalingTracker.window_widgets_dict)
            ScalingTracker.window_dpi_scaling_dict[window] = value
            ScalingTracker.update_scaling_callbacks_for_window(window)
            window._viking_scaling_pending = False
            logger = getattr(window._root(), "logger", logging.getLogger(__name__))
            logger.info("UI DISPLAY DPI %s -> %s; work area %s", previous, value, monitor_work_area(window))
        fit_work_area(window, showing=showing)
    finally:
        window._viking_display_syncing = False
        if not getattr(window, "_viking_geometry_pending", False):
            window._viking_atomic_paint = False
    return changed


def manage_window_display(window):
    window._viking_display_managed = True

    def request(event):
        if event.widget is not window or getattr(ScalingTracker, "_viking_display_requested", False):
            return
        pending = getattr(ScalingTracker, "_viking_poll", None)
        if pending:
            try:
                pending[0].after_cancel(pending[1])
            except tk.TclError:
                pass
        ScalingTracker._viking_display_requested = True
        handle = window.after(40, ScalingTracker.check_dpi_scaling)
        ScalingTracker._viking_poll = (window, handle)

    for event in ("<Map>", "<FocusIn>", "<Configure>"):
        window.bind(event, request, add="+")

    def destroyed(event):
        if event.widget is not window:
            return
        ScalingTracker.window_dpi_scaling_dict.pop(window, None)
        pending = getattr(ScalingTracker, "_viking_poll", None)
        if pending and pending[0] is window:
            window.after_cancel(pending[1])
            ScalingTracker._viking_poll = None
            ScalingTracker._viking_display_requested = False
            ScalingTracker.update_loop_running = False
            for other in tuple(ScalingTracker.window_widgets_dict):
                if other is not window and other.winfo_exists():
                    handle = other.after(100, ScalingTracker.check_dpi_scaling)
                    ScalingTracker._viking_poll = (other, handle)
                    ScalingTracker.update_loop_running = True
                    break
        handle = getattr(window, "_viking_geometry_after", None)
        if handle is not None:
            window.after_cancel(handle)
        paint = getattr(window, "_viking_paint_after", None)
        if paint is not None:
            window.after_cancel(paint)
        getattr(window, "_viking_paints", {}).clear()
    window.bind("<Destroy>", destroyed, add="+")


def scale_native_tree(tree, *, font, heading_font, rowheight):
    """ttk does not receive CTk scaling. Keep its existing point-font size."""
    from tkinter import ttk
    from .ui_compat import NativeFontMetrics
    base_style = str(tree.cget("style")) or "Treeview"
    name = f"NativeDpi{id(tree)}.{base_style}"
    style = ttk.Style(tree)
    columns = ("#0", *tree["columns"]) if "tree" in tree.tk.splitlist(tree.cget("show")) else tuple(tree["columns"])
    widths = {key: (int(tree.column(key, "width")), int(tree.column(key, "minwidth"))) for key in columns}
    tags = {}
    for tag in tree.tk.splitlist(tree.tk.call(tree._w, "tag", "names")):
        descriptor = tree.tk.splitlist(tree.tag_configure(tag, "font"))
        if len(descriptor) >= 2:
            try:
                tags[tag] = (descriptor[0], int(descriptor[1]), *descriptor[2:])
            except ValueError:
                pass
    last_scale = None

    def pixels(descriptor, scale):
        family, size, *flags = descriptor
        # Positive ttk sizes are points (96 / 72 pixels at baseline DPI).
        logical = abs(size) * (4 / 3 if size > 0 else 1)
        return (family, -max(1, round(logical * scale)), *flags)

    def refresh(*_):
        nonlocal last_scale
        if not tree.winfo_ismapped():
            return
        scale = ScalingTracker.get_widget_scaling(tree)
        if scale == last_scale:
            return
        body, heading = pixels(font, scale), pixels(heading_font, scale)
        metrics = NativeFontMetrics(tree, body)
        style.configure(name, font=body, rowheight=max(round(rowheight * scale),
                        metrics.metrics("linespace") + round(12 * scale)))
        style.configure(name + ".Heading", font=heading,
                        padding=(round(10 * scale), round(9 * scale)))
        x, y = tree.xview(), tree.yview()
        tree.configure(style=name)
        for key, (width, minimum) in widths.items():
            logical_width = int(tree.column(key, "width")) / last_scale if last_scale else width
            tree.column(key, width=round(logical_width * scale), minwidth=round(minimum * scale))
        for tag, descriptor in tags.items():
            tree.tag_configure(tag, font=pixels(descriptor, scale))
        if x:
            tree.xview_moveto(x[0])
        if y:
            tree.yview_moveto(y[0])
        last_scale = scale

    ScalingTracker.add_widget(refresh, tree)
    tree.bind("<Map>", refresh, add="+")
    def destroyed(event):
        if event.widget is tree:
            ScalingTracker.remove_widget(refresh, tree)
    tree.bind("<Destroy>", destroyed, add="+")
    refresh()


def install_display_tracking():
    """Replace CTk's all-window synchronous poll; retain its single timer."""
    original_reader = ScalingTracker.get_window_dpi_scaling

    @classmethod
    def read_dpi(cls, window):
        if sys.platform == "win32" and not cls.deactivate_automatic_dpi_awareness:
            try:
                api, _ = _windows_api()
                dpi = api.GetDpiForWindow(window.winfo_id())
                if dpi:
                    return dpi / 96
            except (AttributeError, OSError, tk.TclError):
                pass
        value = original_reader(window)
        return value if value > 0 else cls.window_dpi_scaling_dict.get(window, 1.0)

    @classmethod
    def check_dpi(cls):
        cls._viking_display_requested = False
        pending = getattr(cls, "_viking_poll", None)
        cls._viking_poll = None
        if pending:
            try:
                pending[0].after_cancel(pending[1])
            except tk.TclError:
                pass
        windows = tuple(cls.window_widgets_dict)
        # Prefer the focused popup, then the main window. Each complete window
        # is atomic, with an event-loop turn between different window trees.
        def priority(window):
            try:
                focus = window.focus_get()
                return 0 if focus and focus.winfo_toplevel() is window else 1
            except (KeyError, tk.TclError):
                return 1
        updated = False
        # Finish one window's native layout before changing another. Otherwise
        # several CTk trees emit interleaved Configure/paint waves at once.
        busy = any(getattr(window, "_viking_geometry_pending", False)
                   or getattr(window, "_viking_paints", {}) for window in windows
                   if window.winfo_exists() and _visible(window))
        for window in sorted(windows, key=priority):
            if busy:
                updated = True
                break
            try:
                if not window.winfo_exists():
                    continue
                if getattr(window, "_viking_display_managed", False):
                    updated = sync_window_display(window)
                elif _visible(window):
                    value = cls.get_window_dpi_scaling(window)
                    if value > 0 and value != cls.window_dpi_scaling_dict[window]:
                        cls.window_dpi_scaling_dict[window] = value
                        cls.update_scaling_callbacks_for_window(window)
                        updated = True
                if updated:
                    break
            except tk.TclError:
                continue
            except Exception:
                logging.getLogger(__name__).exception("Display synchronization failed")
        for window in windows:
            try:
                if not window.winfo_exists():
                    continue
                handle = window.after(16 if updated else 100, cls.check_dpi_scaling)
                cls._viking_poll = (window, handle)
                cls.update_loop_running = True
                return
            except tk.TclError:
                continue
        cls.update_loop_running = False

    ScalingTracker.get_window_dpi_scaling = read_dpi
    ScalingTracker.check_dpi_scaling = check_dpi
    _install_deferred_scale_paints()
