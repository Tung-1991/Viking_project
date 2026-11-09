"""Run account work off Tk and discard callbacks for a closed dialog."""
import customtkinter as ctk

from .windows import _window


def build_popup_pages(top, tabs, steps, ready):
    """Yield between form pages; cover incomplete controls until ready."""
    tabs.configure(state="disabled")
    cover = ctk.CTkFrame(top, fg_color="#F4F7FB", corner_radius=0)
    cover.place(relx=0, rely=0, relwidth=1, relheight=1)
    ctk.CTkLabel(cover, text="ĐANG TẢI…", font=("Segoe UI", 14, "bold")).place(
        relx=0.5, rely=0.5, anchor="center")
    remaining = iter(steps)

    def build():
        if not top.winfo_exists():
            return
        try:
            step = next(remaining, None)
            if step is None:
                ready()
                tabs.configure(state="normal")
                cover.destroy()
                return
            step()
            cover.lift()
            top.after(16, build)
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Popup form build failed")
            for child in cover.winfo_children():
                child.configure(text="KHÔNG TẢI ĐƯỢC · ĐÓNG VÀ MỞ LẠI", text_color="#DC2626")

    top.after(16, build)


def window_task(top, executor, work, success, failure, *, cancel_on_close=True):
    if executor is None:
        try:
            result = work()
        except Exception as exc:
            failure(exc)
        else:
            success(result)
        return
    try:
        future = executor.submit(work)
    except RuntimeError as exc:
        failure(exc)
        return
    top._viking_load_future = future
    poll_id = None

    def poll():
        nonlocal poll_id
        poll_id = top._viking_load_poll = None
        if not future.done():
            poll_id = top._viking_load_poll = top.after(20, poll)
            return
        try:
            result = future.result()
        except Exception as exc:
            failure(exc)
        else:
            success(result)

    def cancel(event):
        if event.widget is top:
            if poll_id is not None:
                top.after_cancel(poll_id)
            if cancel_on_close:
                future.cancel()

    top.bind("<Destroy>", cancel, add="+")
    poll_id = top._viking_load_poll = top.after(20, poll)


def read_window(app, title, geometry, work, ready):
    top = _window(app, title, geometry)
    top.transient(app)
    top.grab_set()
    top.bind("<Escape>", lambda _event: top.destroy())
    loading = ctk.CTkLabel(top, text="ĐANG ĐỌC DỮ LIỆU…", font=("Segoe UI", 14, "bold"))
    loading.grid(row=0, column=0, padx=14, pady=25)
    close = ctk.CTkButton(top, text="ĐÓNG BẢNG", command=top.destroy, text_color="#FFFFFF")
    close.grid(row=1, column=0, sticky="e", padx=14, pady=12)

    def loaded(result):
        loading.destroy()
        close.destroy()
        ready(top, result)

    def failed(_exc):
        loading.configure(text="KHÔNG ĐỌC ĐƯỢC DỮ LIỆU · ĐÓNG VÀ MỞ LẠI", text_color="#DC2626")

    window_task(top, getattr(app, "_position_read_executor", None), work, loaded, failed)
    return top
