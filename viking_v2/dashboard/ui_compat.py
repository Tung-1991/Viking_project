"""Keep Tk layout and resource cleanup on the UI thread."""
from contextlib import contextmanager
from functools import wraps
import logging
from queue import Empty, SimpleQueue
import threading
import tkinter as tk
from tkinter import font as tkfont

import customtkinter as ctk
from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker
from PIL import ImageTk

_missing = object()
_tk_finalizers = SimpleQueue()


def _ui_thread_finalizer(finalize):
    @wraps(finalize)
    def deferred(resource):
        if threading.current_thread() is threading.main_thread():
            finalize(resource)
        else:
            # Cyclic GC can run inside a financial transaction on an I/O
            # worker. Calling Tcl here waits for Tk, which may itself be
            # waiting for that transaction. Retain the resource without any
            # Tcl/after call; the UI heartbeat performs its native cleanup.
            _tk_finalizers.put((finalize, resource))

    deferred._money_hunter_finalizer_guard = True
    return deferred


def install_tk_finalizer_guard() -> None:
    """All app Tk interpreters/resources belong to Python's main thread."""
    for resource in (tkfont.Font, tk.Variable, tk.Image, ImageTk.PhotoImage, ImageTk.BitmapImage):
        finalize = resource.__del__
        if not getattr(finalize, "_money_hunter_finalizer_guard", False):
            resource.__del__ = _ui_thread_finalizer(finalize)


def drain_tk_finalizers(limit: int = 64) -> int:
    """Release worker-collected fonts, variables and images without holding DB locks."""
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("Tk resource cleanup must run on the UI thread")
    count = 0
    for _ in range(limit):
        try:
            finalize, resource = _tk_finalizers.get_nowait()
        except Empty:
            break
        try:
            finalize(resource)
        except tk.TclError:
            pass  # The resource's popup/interpreter may already be destroyed.
        except Exception:
            logging.getLogger(__name__).exception("Deferred Tk resource cleanup failed")
        count += 1
    return count


class NativeFontMetrics:
    """Measure the exact font descriptor Tk paints, retaining pixel sizes.

    tkinter.font.Font(font=...) expands through `font actual`, which can turn
    a negative pixel size into positive points. After an RDP Tk-scale change
    that copy no longer measures the literal pixel font used by the canvas.
    """

    def __init__(self, widget, font):
        self.tk, self.font = widget.tk, font

    def measure(self, text):
        return int(self.tk.call("font", "measure", self.font, text))

    def metrics(self, name):
        return int(self.tk.call("font", "metrics", self.font, "-" + name))


@contextmanager
def _scaling_layout(windows):
    previous = [(window, window._block_update_dimensions_event) for window in windows]
    for window, _value in previous:
        window._block_update_dimensions_event = True
    try:
        yield
    finally:
        for window, value in previous:
            window._block_update_dimensions_event = value


def _without_idle_flush(draw):
    @wraps(draw)
    def deferred(widget, *args, **kwargs):
        # These two CTk draws force a synchronous idle pass on their canvas.
        # Let Tk render it in the normal event loop, after this draw returns.
        canvas = widget._canvas
        previous = canvas.__dict__.get("update_idletasks", _missing)
        canvas.update_idletasks = lambda: None
        try:
            return draw(widget, *args, **kwargs)
        finally:
            if previous is _missing:
                del canvas.update_idletasks
            else:
                canvas.update_idletasks = previous
    return deferred


def _rounded_window_dimensions_event(window, event=None):
    """Native sizes lose fractions of a pixel; never truncate again on decode."""
    if (not window._block_update_dimensions_event
            and not getattr(window, "_viking_geometry_pending", False)):
        if (getattr(window, "_viking_display_managed", False)
                and (window.state() == "zoomed" or window.attributes("-fullscreen"))):
            return
        scale = window._get_window_scaling()
        native = window.winfo_width(), window.winfo_height()
        fitted = getattr(window, "_viking_fitted_geometry", None)
        if fitted is not None and native == fitted[:2]:
            return
        window._current_width = round(native[0] / scale)
        window._current_height = round(native[1] / scale)


def install_dpi_resize_guard() -> None:
    """Defer idle layout until all widgets have received the new DPI.

    CTk scrollbar/option-menu draws call update_idletasks mid-rescale. That
    processes Configure/scroll callbacks against mixed old/new sizes and can
    recurse indefinitely. Tk processes the deferred work normally as soon as
    the scaling callback returns. Preserve logical window dimensions as well:
    the installed CTk block_update_dimensions_event mistakenly clears its flag.
    """
    if getattr(ScalingTracker.update_scaling_callbacks_for_window, "_money_hunter_dpi_guard", False):
        return
    update_window = ScalingTracker.update_scaling_callbacks_for_window

    @classmethod
    @wraps(update_window)
    def guarded_window(cls, window):
        with _scaling_layout((window,)):
            if getattr(window, "_viking_display_managed", False):
                from .display import apply_window_scaling
                return apply_window_scaling(window)
            return update_window(window)

    @classmethod
    def guarded_all(cls):
        from .display import _visible
        for window in tuple(cls.window_widgets_dict):
            if getattr(window, "_viking_display_managed", False) and not _visible(window):
                window._viking_scaling_pending = True
            else:
                cls.update_scaling_callbacks_for_window(window)

    guarded_window.__func__._money_hunter_dpi_guard = True
    ctk.CTkScrollbar._draw = _without_idle_flush(ctk.CTkScrollbar._draw)
    ctk.CTkOptionMenu._draw = _without_idle_flush(ctk.CTkOptionMenu._draw)
    # CTk truncates both logical→native and native→logical dimensions. At
    # 125%/150% that shrinks the window by a pixel on each DPI round trip.
    ctk.CTk._update_dimensions_event = _rounded_window_dimensions_event
    ctk.CTkToplevel._update_dimensions_event = _rounded_window_dimensions_event
    ScalingTracker.update_scaling_callbacks_for_window = guarded_window
    ScalingTracker.update_scaling_callbacks_all = guarded_all
    from .display import fit_work_area, install_display_tracking
    from customtkinter.windows.widgets.scaling.scaling_base_class import CTkScalingBaseClass
    for window_type in (ctk.CTk, ctk.CTkToplevel):
        set_scaling = window_type._set_scaling
        def scale_window(window, widget_scale, window_scale, original=set_scaling):
            if getattr(window, "_viking_display_managed", False):
                # CTk's temporary min=max and delayed restore resize the same
                # window twice. Apply the final monitor bounds in one pass.
                CTkScalingBaseClass._set_scaling(window, widget_scale, window_scale)
                fit_work_area(window)
            else:
                original(window, widget_scale, window_scale)
        window_type._set_scaling = scale_window
    install_display_tracking()
