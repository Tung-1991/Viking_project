"""Invoke actual menu buttons and dialogs; fake only data, transport and human replies."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from queue import SimpleQueue, Empty
import gc
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import traceback
import tkinter as tk
from tkinter import ttk
from types import MethodType, SimpleNamespace

import customtkinter as ctk
import pytest

from support.tests.ui.test_demo_order_display import _widgets
from support.tests.positions.test_position_modes_and_bulk_close import batch_app
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.dashboard.windows import _window
from viking_v2.models import BrokerOrderResult, OrderIntent


def pulse(app):
    done = tk.BooleanVar(master=app, value=False)
    app.after(25, lambda: done.set(True))
    app.wait_variable(done)
    while True:
        try:
            callback = app._ui_callbacks.get_nowait()
        except Empty:
            break
        callback()


def until(app, predicate):
    deadline = time.monotonic() + 5
    while not predicate():
        assert time.monotonic() < deadline, "Menu action did not complete"
        pulse(app)


def button(top, text):
    return next(w for w in _widgets(top) if isinstance(w, ctk.CTkButton) and w.cget("text") == text)


def dialogs(app):
    return [w for w in app.winfo_children() if isinstance(w, ctk.CTkToplevel) and w.winfo_exists()]


def click(app, row, label):
    tree = app.trees[app.book]
    tree.selection_set(row)
    _x, y, _width, height = tree.bbox(row)
    tree.event_generate("<ButtonPress-3>", x=10, y=y + height // 2)
    menu = app._running_context_menu
    pulse(app)
    assert menu.winfo_ismapped()
    index = next(i for i in range(menu.index("end") + 1) if menu.entrycget(i, "label") == label)
    menu._entries[index][0].invoke()
    assert not menu.winfo_ismapped()


@contextmanager
def subject(ui_root, monkeypatch, tmp_path, mode, scale=1.):
    # Repeated isolated Tk apps leave Python reference cycles after destroy.
    # Collect the previous app on Tk's thread before starting fresh workers.
    gc.collect()
    data, broker, positions = batch_app(tmp_path, mode)
    ctk.set_widget_scaling(scale)
    app = _window(ui_root, "Offline menu actions", "760x400")
    for key, value in vars(data).items():
        setattr(app, key, value)
    app.book, app.real = mode, broker
    app.running, app._ui_callbacks = True, SimpleQueue()
    app._position_read_executor = ThreadPoolExecutor(1)
    app._io_executor = ThreadPoolExecutor(1)
    app.messages, app.refreshes, errors = [], [], []
    app._log = lambda *args: app.messages.append(args)
    app._refresh_local = lambda: app.refreshes.append(True)
    app._shared_tick = lambda *_: {"price": 100}
    app._row_time = lambda *_: "14:09"
    for name in ("_open_running_selection", "_close_running_selection", "_show_position_management",
                 "_edit_running_order", "_cancel_selected", "_post_ui"):
        setattr(app, name, MethodType(getattr(DashboardActionsMixin, name), app))
    tree = ttk.Treeview(app, columns=("Order", "Status"))
    tree.pack(fill="both", expand=True)
    app.trees = {mode: tree}
    app._running_row_actions = {mode: {}}
    for action in positions:
        tree.insert("", "end", iid=action["symbol"], values=(action["symbol"], "GIỮ"))
        app._running_row_actions[mode][action["symbol"]] = action
    tree.bind("<Button-3>", lambda event: DashboardActionsMixin._running_right_click(app, event))
    monkeypatch.setattr(ui_root, "report_callback_exception", lambda *args: errors.append("".join(traceback.format_exception(*args))))
    try:
        for _ in range(10):
            pulse(app)
        yield app, broker, positions
        assert errors == [], errors
    finally:
        app.running = False
        for top in dialogs(app):
            top.destroy()
        app._position_read_executor.shutdown(wait=True)
        app._io_executor.shutdown(wait=True)
        app.destroy()
        ctk.set_widget_scaling(1.)


@contextmanager
def held_database(app):
    entered, release = threading.Event(), threading.Event()
    def hold():
        with app.queue.store.database:
            entered.set()
            release.wait(2)
            release.set()
    future = app._io_executor.submit(hold)
    assert entered.wait(2)
    try:
        yield release, future
    finally:
        release.set()
        future.result(3)


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("scale", [1., 1.25, 1.5])
@pytest.mark.parametrize("target", ["position", "order", "close", "cancel"])
def test_actual_menu_action_responds_while_account_db_is_locked(ui_root, monkeypatch, tmp_path, mode, scale, target):
    with subject(ui_root, monkeypatch, tmp_path, mode, scale) as (app, broker, positions):
        before = [t.to_dict() for t in app.trade_state.list_cycles()]
        item = app.queue.add(OrderIntent.create("FPT", "BUY", 100, "LO", limit_price=99, execution_mode=mode))
        action = dict(kind="local", symbol="FPT", mode=mode, local_id=item.id, editable=True,
                      cancellable=True, side="BUY", order_type="LO")
        tree = app.trees[mode]
        tree.insert("", "end", iid="order", values=("BUY FPT", "CHỜ"))
        app._running_row_actions[mode]["order"] = action
        prompts = []
        monkeypatch.setattr("viking_v2.dashboard.actions.messagebox.askyesno", lambda *a, **k: prompts.append(a) or False)
        with held_database(app) as (release, blocked):
            click(app, "order" if target in {"order", "cancel"} else "FPT",
                  "Đóng" if target == "close" else "Hủy lệnh chờ" if target == "cancel" else "Mở bảng")
            popup, = dialogs(app)
            pulse(app)
            assert not blocked.done() and not release.is_set(), "Tk waited for the database lock"
            assert not popup._viking_load_future.done()
            assert not prompts
        if target == "position":
            until(app, lambda: any(isinstance(w, ctk.CTkButton) and str(w.cget("text")).startswith("BOT · ") for w in _widgets(popup)))
        elif target == "order":
            until(app, lambda: any(isinstance(w, ctk.CTkButton) and w.cget("text") == "LƯU" for w in _widgets(popup)))
        elif target == "close":
            until(app, lambda: any(isinstance(w, ctk.CTkButton) and w.cget("text") == "BÁN ĐÃ CHỌN" for w in _widgets(popup)))
            button(popup, "ĐÓNG BẢNG").invoke()
        else:
            until(app, lambda: bool(prompts))
            assert not popup.winfo_exists()
        if popup.winfo_exists():
            popup.destroy()
        pulse(app)
        assert app.grab_current() is None
        assert app.queue.get(item.id).status == "PENDING"
        assert [t.to_dict() for t in app.trade_state.list_cycles()] == before
        assert broker.sent == []


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_close_menu_confirmation_queues_only_sellable_lots_once(ui_root, monkeypatch, tmp_path, mode):
    with subject(ui_root, monkeypatch, tmp_path, mode) as (app, broker, positions):
        before = [t.to_dict() for t in app.trade_state.list_cycles()]
        tree = app.trees[mode]
        tree.selection_set("FPT", "HDB", "MSN")
        # Preserve the multi-selection through right click.
        _x, y, _width, height = tree.bbox("HDB")
        tree.event_generate("<ButtonPress-3>", x=10, y=y + height // 2)
        menu = app._running_context_menu
        menu._entries[1][0].invoke()
        popup, = dialogs(app)
        until(app, lambda: any(isinstance(w, ctk.CTkButton) and w.cget("text") == "BÁN ĐÃ CHỌN" for w in _widgets(popup)))
        main_thread = threading.get_ident()
        app._current_market_phase = lambda: "OPEN" if threading.get_ident() == main_thread else pytest.fail("Tk-dependent phase read on worker")
        with held_database(app) as (release, blocked):
            submit = button(popup, "BÁN ĐÃ CHỌN")
            submit.invoke()
            submit.invoke()
            pulse(app)
            assert not blocked.done() and not release.is_set()
            assert submit.cget("state") == "disabled"
        until(app, lambda: not popup.winfo_exists())
        assert [(i.symbol, i.quantity, i.execution_mode, i.source) for i in app.queue.list_all()] == [
            ("FPT", 300, mode, "MANUAL"), ("HDB", 200, mode, "MANUAL")]
        assert [t.to_dict() for t in app.trade_state.list_cycles()] == before
        assert broker.sent == [] and len(app.refreshes) == 1 and app.grab_current() is None


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("grouped", [False, True])
def test_cancel_menu_uses_correct_id_and_pauses_em_position(ui_root, monkeypatch, tmp_path, mode, grouped):
    with subject(ui_root, monkeypatch, tmp_path, mode) as (app, broker, positions):
        item = app.queue.add(OrderIntent.create("FPT", "SELL", 100, "MARKET", execution_mode=mode,
            source="EM", reason="INDICATOR_EXIT", trade_id=positions[0]["trade_id"]))
        app.queue.wait_for_settlement(item.id, "Chờ cổ về")
        local = dict(kind="local", mode=mode, symbol="FPT", local_id=item.id, cancellable=True)
        app._running_row_actions[mode]["child"] = local
        app.trees[mode].insert("FPT" if grouped else "", "end", iid="child", values=("SELL FPT", "CHỜ VỀ"))
        if grouped:
            app._running_row_actions[mode]["FPT"].update(cancellable=True, pending_local_ids=[item.id])
        prompts = []
        monkeypatch.setattr("viking_v2.dashboard.actions.messagebox.askyesno", lambda *a, **k: prompts.append(a) or True)
        click(app, "FPT" if grouped else "child", "Hủy lệnh chờ")
        until(app, lambda: bool(app.refreshes))
        assert len(prompts) == 1
        assert app.queue.get(item.id).status == "CANCELLED"
        assert not app.trade_state.get(item.trade_id).auto_sell_enabled
        assert app.trade_state.get(item.trade_id).open_quantity == 300
        assert app.trade_state.get(positions[1]["trade_id"]).auto_sell_enabled
        assert broker.sent == [] and app.grab_current() is None


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("entry", ["menu", "button"])
@pytest.mark.parametrize("record", ["reference", "cancelled_local", "expired_local"])
def test_cancel_zero_fill_record_uses_local_dismissal_without_token_or_broker(ui_root, monkeypatch, tmp_path, mode, entry, record):
    with subject(ui_root, monkeypatch, tmp_path, mode) as (app, broker, _positions):
        item = app.queue.add(OrderIntent.create("CTS", "BUY", 500, "MARKET", execution_mode=mode, source="BOT"))
        status = "EXPIRED" if record == "expired_local" else "CANCELLED"
        broker_id = "OLD-BROKER-ID" if record == "reference" else ""
        app.queue._update(item.id, status=status, broker_order_id=broker_id,
                          details={"buy_watch": {"origin_date": "2026-11-04", "session_date": "2026-11-05"}} if record == "reference" else {})
        app._running_row_actions[mode]["reference"] = dict(kind="local", mode=mode, symbol="CTS",
            local_id=item.id, broker_order_id=broker_id, cancellable=True, buy_watch=record == "reference")
        app.trees[mode].insert("", "end", iid="reference", values=("BUY CTS", "THAM KHẢO"))
        prompts = []
        monkeypatch.setattr("viking_v2.dashboard.actions.messagebox.askyesno", lambda *a, **k: prompts.append(a) or True)
        def forbidden(*_):
            raise AssertionError("A reference dismissal must not use broker credentials or cancellation")
        broker.has_trading_token = broker.cancel_order = forbidden
        if entry == "menu":
            click(app, "reference", "Hủy lệnh chờ")
        else:
            app.tabs = SimpleNamespace(get=lambda: "CKCS REAL" if mode == "REAL" else "CKCS PAPER")
            app.trees[mode].selection_set("reference")
            app._cancel_selected()
        until(app, lambda: bool(app.refreshes))
        kept = app.queue.get(item.id)
        assert kept.details["buy_watch"]["dismissed_at"]
        assert kept.status == status and kept.broker_order_id == broker_id
        assert len(prompts) == 1 and broker.sent == []
        assert any("ĐÃ BỎ KHỎI BẢNG" in str(message) for message in app.messages)


@pytest.mark.parametrize("fails", [False, True])
def test_cancel_broker_slow_or_failed_does_not_freeze_or_claim_terminal_cancel(ui_root, monkeypatch, tmp_path, fails):
    with subject(ui_root, monkeypatch, tmp_path, "REAL") as (app, broker, positions):
        item = app.queue.add(OrderIntent.create("FPT", "BUY", 100, "LO", limit_price=99, execution_mode="REAL"))
        app.queue._update(item.id, status="WORKING", broker_order_id="B1", working_quantity=100)
        action = dict(kind="local", mode="REAL", symbol="FPT", local_id=item.id,
                      broker_order_id="B1", cancellable=True)
        app._running_row_actions["REAL"]["order"] = action
        app.trees["REAL"].insert("", "end", iid="order", values=("BUY FPT", "DNSE"))
        entered, release, calls = threading.Event(), threading.Event(), []
        def cancel(order_id):
            calls.append(order_id)
            entered.set()
            release.wait(3)
            if fails:
                raise RuntimeError("offline broker unavailable")
            return BrokerOrderResult(True, "Cancelled", order_id=order_id)
        broker.cancel_order = cancel
        monkeypatch.setattr("viking_v2.dashboard.actions.messagebox.askyesno", lambda *a, **k: True)
        try:
            click(app, "order", "Hủy lệnh chờ")
            until(app, entered.is_set)
            pulse(app)
            assert not release.is_set() and calls == ["B1"]
            assert app.queue.get(item.id).status == "CANCEL_PENDING"
            click(app, "order", "Hủy lệnh chờ")
            until(app, lambda: not dialogs(app))
            assert calls == ["B1"]  # Repeated cancel cannot send a second request.
            # Position reads have an independent worker while broker cancel waits.
            click(app, "FPT", "Mở bảng")
            popup, = dialogs(app)
            until(app, lambda: any(isinstance(w, ctk.CTkButton) and str(w.cget("text")).startswith("BOT · ") for w in _widgets(popup)))
            assert not release.is_set()
            popup.destroy()
        finally:
            release.set()
        until(app, lambda: bool(app.refreshes))
        assert calls == ["B1"] and app.queue.get(item.id).status == "CANCEL_PENDING"
        assert broker.sent == [] and app.grab_current() is None
        if fails:
            assert any("Chưa rõ kết quả hủy" in str(m) for m in app.messages)


def test_destroyed_popup_cancels_only_its_own_timers(ui_root):
    top = _window(ui_root, "Offline timer cleanup")
    callbacks = []
    own = top.after(10000, lambda: callbacks.append("closed popup"))
    other = ui_root.after(10000, lambda: callbacks.append("root"))
    try:
        top.destroy()
        pending = ui_root.tk.call("after", "info")
        assert own not in pending and other in pending
        assert top._viking_after_ids == set()
        assert callbacks == []
    finally:
        ui_root.after_cancel(other)


def add_order(app):
    item = app.queue.add(OrderIntent.create("FPT", "BUY", 100, "LO", limit_price=99, execution_mode=app.book))
    app._running_row_actions[app.book]["order"] = dict(
        kind="local", symbol="FPT", mode=app.book, local_id=item.id, editable=True, cancellable=True)
    app.trees[app.book].insert("", "end", iid="order", values=("BUY FPT", "CHỜ"))
    return item


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("target", ["position", "order", "close", "cancel"])
@pytest.mark.parametrize("failure", [False, True])
def test_menu_read_can_fail_or_be_closed_while_pending_without_late_action(ui_root, monkeypatch, tmp_path, mode, target, failure):
    with subject(ui_root, monkeypatch, tmp_path, mode) as (app, broker, positions):
        item = add_order(app)
        before = [t.to_dict() for t in app.trade_state.list_cycles()]
        prompts = []
        monkeypatch.setattr("viking_v2.dashboard.actions.messagebox.askyesno", lambda *a, **k: prompts.append(a) or True)
        row = "order" if target in {"order", "cancel"} else "FPT"
        label = "Đóng" if target == "close" else "Hủy lệnh chờ" if target == "cancel" else "Mở bảng"
        if failure:
            store, method = ((app.trade_state, "get") if target == "position" else
                             (app.queue, "list_all" if target == "close" else "get"))
            with monkeypatch.context() as patch:
                def unavailable(*_args):
                    raise OSError("offline account read failed")
                patch.setattr(store, method, unavailable)
                click(app, row, label)
                popup, = dialogs(app)
                until(app, lambda: any(isinstance(w, ctk.CTkLabel) and str(w.cget("text")).startswith("KHÔNG ĐỌC ĐƯỢC") for w in _widgets(popup)))
                button(popup, "ĐÓNG" if target == "position" else "ĐÓNG BẢNG").invoke()
        else:
            with held_database(app) as (release, blocked):
                click(app, row, label)
                popup, = dialogs(app)
                assert not popup._viking_load_future.done()
                popup.destroy()
                pulse(app)
                assert not blocked.done() and not release.is_set()
            drained = app._position_read_executor.submit(lambda: True)
            until(app, drained.done)
        pulse(app)
        assert not dialogs(app) and not prompts and not app.refreshes
        assert app.queue.get(item.id).status == "PENDING"
        assert [t.to_dict() for t in app.trade_state.list_cycles()] == before
        assert broker.sent == [] and app.grab_current() is None


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_confirmed_close_survives_dialog_dismissal_without_late_widget_callback(ui_root, monkeypatch, tmp_path, mode):
    with subject(ui_root, monkeypatch, tmp_path, mode) as (app, broker, positions):
        click(app, "FPT", "Đóng")
        popup, = dialogs(app)
        until(app, lambda: any(isinstance(w, ctk.CTkButton) and w.cget("text") == "BÁN ĐÃ CHỌN" for w in _widgets(popup)))
        with held_database(app):
            button(popup, "BÁN ĐÃ CHỌN").invoke()
            confirmed = popup._viking_load_future
            popup.destroy()
            assert not confirmed.cancelled()
        until(app, confirmed.done)
        assert len(confirmed.result()) == 1
        assert [(i.symbol, i.quantity, i.source) for i in app.queue.list_all()] == [("FPT", 300, "MANUAL")]
        assert broker.sent == [] and app.grab_current() is None


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_close_revalidates_changed_quantity_and_keeps_error_dialog_usable(ui_root, monkeypatch, tmp_path, mode):
    with subject(ui_root, monkeypatch, tmp_path, mode) as (app, broker, positions):
        click(app, "FPT", "Đóng")
        popup, = dialogs(app)
        until(app, lambda: any(isinstance(w, ctk.CTkButton) and w.cget("text") == "BÁN ĐÃ CHỌN" for w in _widgets(popup)))
        app.snapshots[mode][1][0]["tradeQuantity"] = 100
        submit = button(popup, "BÁN ĐÃ CHỌN")
        submit.invoke()
        until(app, lambda: submit.cget("state") == "normal")
        assert any(isinstance(w, ctk.CTkLabel) and "đã thay đổi" in str(w.cget("text")) for w in _widgets(popup))
        assert app.queue.list_all() == [] and broker.sent == []
        button(popup, "ĐÓNG BẢNG").invoke()
        assert app.grab_current() is None


def test_cancel_real_without_token_warns_without_changing_order(ui_root, monkeypatch, tmp_path):
    with subject(ui_root, monkeypatch, tmp_path, "REAL") as (app, broker, positions):
        item = add_order(app)
        app.queue._update(item.id, status="WORKING", broker_order_id="B1", working_quantity=100)
        app._running_row_actions["REAL"]["order"]["broker_order_id"] = "B1"
        broker.has_trading_token = lambda: False
        warnings = []
        monkeypatch.setattr("viking_v2.dashboard.actions.messagebox.askyesno", lambda *a, **k: True)
        monkeypatch.setattr("viking_v2.dashboard.actions.messagebox.showwarning", lambda *a, **k: warnings.append(a))
        click(app, "order", "Hủy lệnh chờ")
        until(app, lambda: bool(warnings))
        assert app.queue.get(item.id).status == "WORKING"
        assert not app.refreshes and broker.sent == [] and app.grab_current() is None


@pytest.mark.parametrize("kind", ["font", "ctk_font", "variable", "image", "pillow_photo", "pillow_bitmap"])
@pytest.mark.parametrize("cyclic", [False, True])
def test_worker_releases_tk_resources_without_tcl_calls_under_account_lock(ui_root, tmp_path, kind, cyclic):
    from tkinter import font as tkfont
    from PIL import Image, ImageTk
    from viking_v2.dashboard.ui_compat import drain_tk_finalizers
    from viking_v2.trading.orders import OrderQueue

    drain_tk_finalizers(10000)
    gc.collect()
    was_enabled = gc.isenabled()
    gc.disable()
    calls = []
    owner = threading.get_ident()
    class TclCalls:
        def __init__(self, native):
            self.native = native
        def __getattr__(self, name):
            native = getattr(self.native, name)
            if not callable(native):
                return native
            def record(*args):
                calls.append(threading.get_ident())
                assert threading.get_ident() == owner, "Tcl cleanup ran on the database worker"
                return native(*args)
            return record

    if kind in {"font", "ctk_font"}:
        resource = tkfont.Font(root=ui_root) if kind == "font" else ctk.CTkFont()
        name = resource.name
        native = resource._call
        def call(*args):
            calls.append(threading.get_ident())
            assert threading.get_ident() == owner, "Font cleanup ran on the database worker"
            return native(*args)
        resource._call = call
        exists = lambda: name in ui_root.tk.splitlist(ui_root.tk.call("font", "names"))
    elif kind == "variable":
        resource = tk.StringVar(master=ui_root, value="cached BUY")
        name = resource._name
        resource._tk = TclCalls(resource._tk)
        exists = lambda: bool(ui_root.tk.getboolean(ui_root.tk.call("info", "exists", name)))
    else:
        resource = (tk.PhotoImage(master=ui_root, width=2, height=2) if kind == "image" else
                    ImageTk.PhotoImage(Image.new("RGB", (2, 2)), master=ui_root) if kind == "pillow_photo" else
                    ImageTk.BitmapImage(Image.new("1", (2, 2)), master=ui_root))
        name = str(resource)
        inner = (resource if kind == "image" else getattr(resource, "_PhotoImage__photo", None)
                 or getattr(resource, "_BitmapImage__photo"))
        inner.tk = TclCalls(inner.tk)
        del inner
        exists = lambda: name in ui_root.tk.splitlist(ui_root.tk.call("image", "names"))
    assert exists()
    if cyclic:
        resource._offline_cycle = resource
    held = [resource]
    del resource
    orders = OrderQueue(tmp_path / "orders.json")
    def release():
        with orders.store.transaction:
            held.clear()
            if cyclic:
                gc.collect()
            return orders.list_all()
    try:
        with ThreadPoolExecutor(1) as worker:
            assert worker.submit(release).result(timeout=1) == []
        assert calls == [] and exists(), "Worker cleanup must be deferred without calling Tcl"
        assert drain_tk_finalizers(10000) > 0
        assert calls and all(thread == owner for thread in calls)
        assert not exists()
    finally:
        drain_tk_finalizers(10000)
        gc.collect()
        if was_enabled:
            gc.enable()


CACHE_CANCEL_GC_PROBE = r'''
    import gc
    import faulthandler
    import threading
    from viking_v2.models import OrderIntent
    faulthandler.dump_traceback_later(6)
    def failed_callback(*args):
        callback_errors.append(args)
        app.quit()
    app.report_callback_exception = failed_callback
    mode = os.environ["STARTUP_SMOKE_MODE"]
    app.mode.set(mode)
    app.tabs.set("CKCS " + mode)
    item = app.queue.add(OrderIntent.create("CTS", "BUY", 500, "MARKET", execution_mode=mode, source="BOT"))
    app.queue._update(item.id, status="CANCELLED", broker_order_id="OLD-BROKER-ID", details={
        "buy_watch": {"origin_date": "2026-11-04", "session_date": "2026-11-05", "reference_price": 23.05}})
    app._refresh_local()
    app._last_running_render = 0
    app._render_tables()
    app.update()  # Finish CTk's initial Windows titlebar update before scheduling clicks.
    pending_fonts, calls, errors = [], [], []
    dismissed, collected, refreshed = threading.Event(), threading.Event(), threading.Event()
    begin_gc = threading.Event()
    original_destroy, original_post, original_dismiss = ctk.CTkButton.destroy, app._post_ui, app.queue.dismiss_buy_watch
    # Retain an actual default font from the cancellation loading dialog in a
    # cycle, then collect it in the same worker/transaction shown in the log.
    def destroy(widget):
        font = getattr(widget, "_font", None)
        if isinstance(font, ctk.CTkFont):
            font._offline_cycle = font
            pending_fonts.append(font)
        original_destroy(widget)
    ctk.CTkButton.destroy = destroy
    def dismiss(local_id):
        value = original_dismiss(local_id)
        dismissed.set()
        return value
    app.queue.dismiss_buy_watch = dismiss
    def post(callback):
        if (dismissed.is_set() and not collected.is_set()
                and threading.current_thread() is not threading.main_thread()):
            with app.queue.store.transaction:
                def finish():
                    begin_gc.set()  # Popup's Tk callback has returned before worker GC.
                    callback()  # Actual _refresh_local -> PNL and both tables.
                    refreshed.set()
                original_post(finish)
                assert begin_gc.wait(2), "Tk did not begin the post-cancel refresh"
                assert pending_fonts, "No native cancellation dialog font was captured"
                pending_fonts.clear()
                gc.collect()
                collected.set()
        else:
            original_post(callback)
    app._post_ui = post
    def forbidden(*args, **kwargs):
        calls.append(args)
        raise AssertionError("Cache dismissal must not call trading token/order endpoints")
    app.real.has_trading_token = lambda: False  # Preview reads local token readiness.
    app.real.cancel_order = app.real.place_order = forbidden
    app.paper.place_order = app.paper.cancel_order = forbidden
    import viking_v2.dashboard.actions as actions
    actions.messagebox.askyesno = lambda *args, **kwargs: True
    heartbeats = []
    started = time.monotonic()
    def check():
        heartbeats.append(time.monotonic())
        if collected.is_set() and refreshed.is_set():
            app._last_running_render = 0
            app._render_tables()
            kept = app.queue.get(item.id)
            assert kept.details["buy_watch"]["dismissed_at"]
            assert kept.status == "CANCELLED" and kept.broker_order_id == "OLD-BROKER-ID"
            assert not any(row.get("local_id") == item.id for book in app._running_row_actions.values() for row in book.values())
            app.quit()
        elif time.monotonic() - started > 4:
            errors.append("Cache cancellation/GC/real UI refresh did not finish")
            app.quit()
        else:
            app.after(20, check)
    def click():
        tree = app.trees[mode]
        row_id = next(key for key, row in app._running_row_actions[mode].items() if row.get("local_id") == item.id)
        tree.selection_set(row_id)
        app._sync_cancel_button()
        if os.environ["CACHE_CANCEL_ENTRY"] == "button":
            app.cancel_button.invoke()
        else:
            app._running_right_click(type("Event", (), {"widget": tree, "x": 10,
                "y": tree.bbox(row_id)[1] + 5, "x_root": 10, "y_root": 10})())
            menu = app._running_context_menu
            index = next(i for i in range(menu.index("end") + 1) if menu.entrycget(i, "label") == "Hủy lệnh chờ")
            menu._entries[index][0].invoke()
        app.after(20, check)
    try:
        app.after(50, click)
        app.mainloop()
        assert collected.is_set() and refreshed.is_set(), errors
        assert not calls and not errors and not callback_errors, (calls, errors, callback_errors)
        assert time.monotonic() - started < 4
        print("CACHE_CANCEL_GC_OK", mode, os.environ["CACHE_CANCEL_ENTRY"], len(heartbeats), flush=True)
    finally:
        faulthandler.cancel_dump_traceback_later()
        ctk.CTkButton.destroy = original_destroy
        app._post_ui = original_post
        app.close()
        for handler in app.logger.handlers:
            handler.close()
        app.logger.handlers.clear()
'''


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("entry", ["menu", "button"])
def test_actual_app_cache_dismissal_survives_worker_gc_during_pnl_refresh(mode, entry):
    from support.tests.ui.test_app_startup import STARTUP_SMOKE
    prefix = STARTUP_SMOKE.split("    popups = []", 1)[0]
    try:
        result = subprocess.run([sys.executable, "-B", "-c", prefix + CACHE_CANCEL_GC_PROBE],
            cwd=Path(__file__).resolve().parents[3], env={**os.environ,
                "STARTUP_SMOKE_MODE": mode, "CACHE_CANCEL_ENTRY": entry, "PYTHONIOENCODING": "utf-8"},
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
    except subprocess.TimeoutExpired as error:
        output = error.stderr.decode("utf-8", errors="replace") if isinstance(error.stderr, bytes) else error.stderr or ""
        pytest.fail("Cache dismissal hung:\n" + output, pytrace=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CACHE_CANCEL_GC_OK" in result.stdout, result.stdout + result.stderr
