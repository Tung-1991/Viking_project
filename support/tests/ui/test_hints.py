"""Related regression cases; fixtures and assertions are preserved."""
from types import SimpleNamespace
import tkinter as tk
from tkinter import ttk
import customtkinter as ctk
import pytest
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.dashboard.running_hints import RunningTableHint, copy_running_status
from viking_v2.dashboard.windows import _HoverHint
from viking_v2.dashboard.hint_box import HOVER_DELAY_MS
from tkinter import font as tkfont
from viking_v2.dashboard.windows import HINT_FONT


# hint copy
@pytest.mark.parametrize("fixed", [False, True])
def test_hint_select_copy_and_button_keep_readonly_full_text(ui_root, monkeypatch, fixed):
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    top.geometry("800x480+0+0")
    label = ctk.CTkLabel(top, text="ⓘ")
    label.pack()
    text = "\n".join(f"Dòng {n}: Trạng thái · Chưa khớp; chỉ tham khảo." for n in range(60))
    hint = _HoverHint(label, text, fixed_size=fixed)
    copied = []
    try:
        top.update()
        hint._show()
        top.update()
        body = hint.popup.body
        monkeypatch.setattr(body, "clipboard_clear", lambda: copied.append("CLEAR"))
        monkeypatch.setattr(body, "clipboard_append", copied.append)
        assert not copied
        assert body.get("1.0", "end-1c") == text
        body.insert("1.0", "Cannot edit")
        assert body.get("1.0", "end-1c") == text
        assert float(body.yview()[1]) < 1
        body.tag_add("sel", "1.0", "1.end")
        body.event_generate("<<Copy>>")
        assert copied == ["CLEAR", text.splitlines()[0]]
        body.tag_remove("sel", "1.0", "end")
        body.event_generate("<<Copy>>")
        assert copied[-2:] == ["CLEAR", text]
        body.focus_force()
        top.update()
        body.event_generate("<Control-a>")
        body.event_generate("<Control-c>")
        assert copied[-2:] == ["CLEAR", text] and body.tag_ranges("sel")
        copied.clear()
        hint.popup.copy_button.invoke()
        assert copied == ["CLEAR", text]
    finally:
        hint._hide()
        top.destroy()


@pytest.mark.parametrize("table", [False, True])
def test_pointer_can_enter_nested_copy_controls_then_leave(ui_root, monkeypatch, table):
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    top.geometry("700x400+0+0")
    widget = ttk.Treeview(top, columns=("Status",)) if table else ctk.CTkLabel(top, text="ⓘ")
    widget.pack()
    hint = RunningTableHint(widget, ("Status",)) if table else _HoverHint(widget, "Hint · Trạng thái")
    try:
        top.update()
        if table:
            hint.target = ("", "Status")
            hint.show(hint.target, 20, 20)
        else:
            hint._show()
        top.update()
        popup = hint.popup
        inside = [True]
        monkeypatch.setattr("viking_v2.dashboard.hint_box.contains_pointer", lambda w: inside[0] and w is popup)
        monkeypatch.setattr("viking_v2.dashboard.running_hints.contains_pointer", lambda w: inside[0] and w is popup)
        # Both body and nested footer controls must allow crossing into the
        # hint, then dismiss it when leaving the last child widget.
        for expected_open in (True, False):
            inside[0] = expected_open
            popup.copy_button.event_generate("<Leave>")
            done = tk.BooleanVar(master=top)
            top.after(150, lambda: done.set(True))
            top.wait_variable(done)
            assert (hint.popup is popup) == expected_open
    finally:
        (hint.hide if table else hint._hide)()
        top.destroy()


def test_context_menu_copies_all_selected_rows_full_status_without_changing_selection(ui_root, monkeypatch):
    tree = ttk.Treeview(ui_root, columns=("Order", "Status"))
    tree.insert("", "end", iid="position", values=("BUY HDB…", "Chờ…"))
    tree.insert("position", "end", iid="child", values=("SELL HDB · KL 100", "UNKNOWN · Chưa rõ, cần đối soát"))
    tree.insert("", "end", iid="watch", values=("BUY CTS…", "Tham khảo…"))
    tree._viking_row_hints = {
        "position": {"Order": "REAL · BOT · BUY HDB\nTạo 12/10", "Status": "BÁN ĐƯỢC 400 CP\nPROTECT AUTO · Chờ xác nhận mốc"},
        "watch": {"Order": "REAL · BOT · BUY CTS\nTạo 15/10", "Status": "THAM KHẢO · ĐÃ HỦY · Khớp 0/300\nKhông tự mua, không giữ vốn/lượt."},
    }
    tree.selection_set("position", "child", "watch")
    selected = tree.selection()
    menu = tk.Menu(ui_root, tearoff=False)
    menu._viking_icons = [None, None, None, None]
    subject = SimpleNamespace(trees={"REAL": tree}, _running_row_actions={})
    copied = []
    monkeypatch.setattr(tree, "clipboard_clear", lambda: copied.append("CLEAR"))
    monkeypatch.setattr(tree, "clipboard_append", copied.append)
    monkeypatch.setattr(tree, "identify_row", lambda y: "watch")
    monkeypatch.setattr(menu, "post", lambda *_: None)
    monkeypatch.setattr(DashboardActionsMixin, "_running_menu", lambda *_: menu)
    try:
        DashboardActionsMixin._running_right_click(subject, SimpleNamespace(widget=tree, y=1, x_root=0, y_root=0))
        assert not copied
        menu.invoke(menu.index("end"))
        assert copied[0] == "CLEAR" and len(copied) == 2
        assert "PROTECT AUTO · Chờ xác nhận mốc" in copied[1]
        assert "SELL HDB · KL 100\nUNKNOWN · Chưa rõ, cần đối soát" in copied[1]
        assert "THAM KHẢO · ĐÃ HỦY · Khớp 0/300" in copied[1]
        assert "…" not in copied[1] and tree.selection() == selected
        copied.clear()
        assert copy_running_status(tree, ("deleted",)) == "break" and not copied
        tree.selection_remove(*selected)
        assert copy_running_status(tree) == "break" and not copied
    finally:
        menu.destroy()
        tree.destroy()


@pytest.mark.parametrize("region", ["cell", "nothing"])
def test_crossing_other_rows_or_blank_space_does_not_destroy_hint_before_copy(ui_root, monkeypatch, region):
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    top.geometry("700x400+0+0")
    tree = ttk.Treeview(top, columns=("Status",))
    tree.pack()
    tree.insert("", "end", iid="first", values=("FIRST STATUS",))
    tree.insert("", "end", iid="second", values=("SECOND STATUS",))
    hint = RunningTableHint(tree, ("Status",))
    inside = [True]
    monkeypatch.setattr(tree, "identify_region", lambda *_: region)
    monkeypatch.setattr(tree, "identify_column", lambda *_: "#1")
    monkeypatch.setattr(tree, "identify_row", lambda *_: "second")
    monkeypatch.setattr("viking_v2.dashboard.running_hints.contains_pointer", lambda w: inside[0] and w is hint.popup)
    try:
        top.update()
        hint.target = ("first", "Status")
        hint.show(hint.target, 20, 20)
        top.update()
        popup = hint.popup
        for arrived in (True, False):
            inside[0] = arrived
            hint.motion(SimpleNamespace(x=20, y=75))
            assert hint.popup is popup
            done = tk.BooleanVar(master=top)
            # Inspect the copy bridge before the next hint's dwell expires.
            top.after(min(500, HOVER_DELAY_MS // 4), lambda: done.set(True))
            top.wait_variable(done)
            if arrived:
                assert hint.popup is popup and "FIRST STATUS" in popup.body.get("1.0", "end")
            else:
                assert hint.popup is None
                done = tk.BooleanVar(master=top)
                top.after(HOVER_DELAY_MS + 100, lambda: done.set(True))
                top.wait_variable(done)
                if region == "cell":
                    assert "SECOND STATUS" in hint.popup.body.get("1.0", "end")
                else:
                    assert hint.popup is None
    finally:
        hint.hide()
        top.destroy()


# hint dpi
@pytest.mark.parametrize("font", [HINT_FONT, ("Segoe UI", 14, "bold")])
def test_hint_font_does_not_inflate_when_tk_point_scaling_changes(ui_root, font):
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    top.geometry("900x500+0+0")
    label = ctk.CTkLabel(top, text="P1: Chọn tay / VNINDEX", font=font)
    label.pack()
    hint = _HoverHint(label, "Đổi góc xem P1: chọn tay ↔ theo rule VNINDEX.", font=font)
    previous = float(top.tk.call("tk", "scaling"))
    baseline = None
    try:
        top.update()
        for point_scale in (1.0, 2.0, 3.0, 1.0):
            top.tk.call("tk", "scaling", point_scale)
            hint._show()
            top.update_idletasks()
            native = tkfont.Font(root=top, font=hint.popup.body.cget("font"))
            expected = tkfont.Font(root=top, font=label._label.cget("font"))
            assert native.metrics("linespace") == expected.metrics("linespace")
            assert native.measure("VNINDEX") == expected.measure("VNINDEX")
            dimensions = (hint.popup.winfo_reqwidth(), hint.popup.winfo_reqheight())
            baseline = baseline or dimensions
            assert dimensions == baseline
            hint._hide()
    finally:
        hint._hide()
        top.tk.call("tk", "scaling", previous)
        top.destroy()


@pytest.mark.parametrize("fixed_size", [False, True])
def test_visible_hint_closes_on_dpi_change_and_reopens_without_scaling_callback_leaks(ui_root, fixed_size):
    tracker = ctk.ScalingTracker
    original_scale = tracker.widget_scaling
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    top.geometry("1000x650+0+0")
    top.minsize(800, 500)
    label = ctk.CTkLabel(top, text="P1")
    label.pack()
    # This widget is registered after the hint. Removing the hint callback
    # during CTk's iteration must not skip this widget's scaling update.
    peer = None
    hint = _HoverHint(label, "Đổi góc xem P1; không đổi vốn hoặc đặt lệnh.", fixed_size=fixed_size)
    try:
        top.update()
        hint._show()
        peer = ctk.CTkLabel(top, text="P2", font=HINT_FONT)
        peer.pack()
        for scale in (1.0, 1.5, 2.0, 1.25, 1.0):
            ctk.set_widget_scaling(scale)
            top.update_idletasks()
            assert hint.popup is None and hint.dpi_timer is None
            assert hint._dpi_changed not in tracker.window_widgets_dict[top]
            expected = tracker.get_widget_scaling(top)
            assert peer._get_widget_scaling() == expected
            hint._show()
            top.update_idletasks()
            assert tracker.window_widgets_dict[top].count(hint._dpi_changed) == 1
            hint_font = hint.popup.body.cget("font")
            native = tkfont.Font(root=top, font=hint_font)
            reference = tkfont.Font(root=top, font=("Segoe UI", -round(HINT_FONT[1] * expected)))
            assert native.metrics("linespace") == reference.metrics("linespace"), (scale, expected, hint_font, native.actual(), reference.actual())
            assert hint.popup.winfo_x() + hint.popup.winfo_reqwidth() <= top.winfo_width()
            hint._hide()
            assert hint._dpi_changed not in tracker.window_widgets_dict[top]
            hint._show()
        ctk.set_widget_scaling(1.5)
        assert hint.dpi_timer is not None
        label.destroy()
        top.update_idletasks()
        assert hint.popup is None and hint.dpi_timer is None
        assert hint._dpi_changed not in tracker.window_widgets_dict[top]
    finally:
        hint._hide()
        top.destroy()
        ctk.set_widget_scaling(original_scale)


# hint hover delay
def wait(top, milliseconds):
    done = tk.BooleanVar(master=top)
    top.after(milliseconds, lambda: done.set(True))
    top.wait_variable(done)


@pytest.mark.parametrize("table", [False, True])
def test_hover_waits_half_a_second_after_last_movement_and_leaving_cancels_pending_work(ui_root, monkeypatch, table):
    assert HOVER_DELAY_MS == 500
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    top.geometry("700x420+0+0")
    widget = ttk.Treeview(top, columns=("Status",), show="headings") if table else ctk.CTkLabel(top, text="ⓘ")
    widget.pack()
    if table:
        widget.insert("", "end", iid="row", values=("Chi tiết mới",))
    calls = []
    def content():
        calls.append(True)
        return "Chi tiết mới"
    hint = RunningTableHint(widget, ("Status",)) if table else _HoverHint(widget, content)
    top.update()
    def pointer(sequence, x):
        if table:
            hint.motion(SimpleNamespace(x=x, y=30, state=0))
        else:
            widget._label.event_generate(sequence, x=x, y=5,
                                         rootx=widget.winfo_rootx() + x, rooty=widget.winfo_rooty() + 5)
    enter = lambda: pointer("<Enter>", 5)
    if table:
        monkeypatch.setattr(widget, "identify_region", lambda *_: "cell")
        monkeypatch.setattr(widget, "identify_column", lambda *_: "#1")
        monkeypatch.setattr(widget, "identify_row", lambda *_: "row")
        monkeypatch.setattr(hint, "text_for", lambda *_: content())
    hide = hint.hide if table else hint._hide
    try:
        hide()  # Ignore incidental physical pointer entry while mapping.
        enter()
        timer = hint.timer if table else hint.show_timer
        wait(top, 200)
        assert hint.popup is None and calls == []
        (hint.leave if table else hint._leave)()
        assert timer not in top.tk.splitlist(top.tk.call("after", "info"))
        wait(top, 450)  # Past the canceled hover's original deadline.
        assert hint.popup is None and calls == []
        enter()
        wait(top, 300)
        assert hint.popup is None and calls == []
        pointer("<Motion>", 10)  # Same control/cell, but still moving.
        wait(top, 300)
        assert hint.popup is None and calls == []  # Already 0.6 s since entry.
        pointer("<Motion>", 10)  # Duplicate remote event is not movement.
        wait(top, 300)
        assert hint.popup is not None and calls == [True]
        assert hint.popup.body.get("1.0", "end-1c") == "Chi tiết mới"
        hide()
        enter()
        timer = hint.timer if table else hint.show_timer
        widget.destroy()
        assert timer not in top.tk.splitlist(top.tk.call("after", "info"))
    finally:
        if widget.winfo_exists():
            hide()
        top.destroy()


def test_reused_panel_updates_text_copy_scroll_and_leave_owner(ui_root, monkeypatch):
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    top.geometry("800x500+0+0")
    first, second = (ctk.CTkLabel(top, text=caption) for caption in ("P1", "P2"))
    first.pack()
    second.pack()
    old = _HoverHint(first, "Chi tiết cũ")
    text = "\n".join(f"Mới {n}: nội dung đầy đủ" for n in range(50))
    new = _HoverHint(second, text, fixed_size=True)
    copied = []
    try:
        top.update()
        old._show()
        top.update_idletasks()
        panel = old.popup
        old._hide()
        new._show()
        top.update()
        assert new.popup is panel
        assert panel.body.get("1.0", "end-1c") == text
        assert panel.body.yview()[0] == 0 and panel.body.yview()[1] < 1
        monkeypatch.setattr(panel.body, "clipboard_clear", lambda: copied.clear())
        monkeypatch.setattr(panel.body, "clipboard_append", copied.append)
        panel.copy_button.invoke()
        assert copied == [text]
        monkeypatch.setattr("viking_v2.dashboard.hint_box.contains_pointer", lambda _widget: False)
        panel.copy_button.event_generate("<Leave>")
        wait(top, 150)
        assert new.popup is old.popup is None
        assert not panel.winfo_ismapped()
        # Reopening identical content does not replace the entire Text buffer.
        writes = []
        original_delete, original_insert = panel.body.delete, panel.body.insert
        monkeypatch.setattr(panel.body, "delete", lambda *args: (writes.append("delete"), original_delete(*args))[-1])
        monkeypatch.setattr(panel.body, "insert", lambda *args: (writes.append("insert"), original_insert(*args))[-1])
        new._show()
        assert new.popup is panel and writes == []
        new._hide()
        new.text = "Nội dung cập nhật"
        new._show()
        assert writes == ["delete", "insert"]
        assert new.popup.body.get("1.0", "end-1c") == "Nội dung cập nhật"
    finally:
        old._hide()
        new._hide()
        top.destroy()


def test_pending_hint_ignores_hidden_controls_and_rows_removed_during_delay(ui_root, monkeypatch):
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    label = ctk.CTkLabel(top, text="ⓘ")
    label.pack()
    tree = ttk.Treeview(top, columns=("Status",), show="headings")
    tree.pack()
    tree.insert("", "end", iid="removed", values=("Cũ",))
    calls = []
    icon_hint = _HoverHint(label, lambda: calls.append(True) or "Chi tiết")
    table_hint = RunningTableHint(tree, ("Status",))
    try:
        top.update()
        icon_hint._enter()
        top.withdraw()
        icon_hint._show()
        assert icon_hint.popup is icon_hint.show_timer is None and calls == []
        top.deiconify()
        top.update()
        table_hint.target = ("removed", "Status")
        tree.delete("removed")
        monkeypatch.setattr(table_hint, "text_for", lambda *_: calls.append(True) or "Cũ")
        table_hint.show(("removed", "Status"), 20, 30)
        assert table_hint.popup is table_hint.target is None and calls == []
    finally:
        icon_hint._hide()
        table_hint.hide()
        top.destroy()
