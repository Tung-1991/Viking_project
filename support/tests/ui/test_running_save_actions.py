"""Save through actual menu dialogs, reload persistence, and keep Tk responsive."""
from copy import deepcopy
from types import MethodType
import threading

import customtkinter as ctk
import pytest

from support.tests.ui.test_running_menu_actions import (
    subject, click, dialogs, button, until, pulse, held_database, add_order,
)
from support.tests.ui.test_demo_order_display import _widgets
from support.tests.integration.test_review_regressions import FakeDNSE
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.models import OrderIntent
from viking_v2.trading.orders import OrderQueue
from viking_v2.trading.state import TradeStateStore


def open_editor(app, row):
    # A physical click activates the parent after a modal dialog closes.
    app.focus_force()
    pulse(app)
    click(app, row, "Mở bảng")
    popup, = dialogs(app)
    until(app, lambda: any(isinstance(w, ctk.CTkButton) and w.cget("text") == "LƯU" for w in _widgets(popup)))
    return popup


def write(entry, text):
    entry.delete(0, "end")
    entry.insert(0, text)


def order_fields(popup):
    return [w for w in _widgets(popup) if isinstance(w, ctk.CTkEntry)]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("scale", [1., 1.25, 1.5])
def test_save_order_round_trips_quantity_price_and_exit_flags_without_blocking(ui_root, monkeypatch, tmp_path, mode, scale):
    with subject(ui_root, monkeypatch, tmp_path, mode, scale) as (app, broker, positions):
        item = add_order(app)
        settings = deepcopy(app.settings.to_dict())
        ledger = [t.to_dict() for t in app.trade_state.list_cycles()]
        popup = open_editor(app, "order")
        for field, text in zip(order_fields(popup), ("200", "98,500", "-2.8%", "6.5%")):
            write(field, text)
        for prefix in ("PROTECT", "E"):
            next(w for w in _widgets(popup) if isinstance(w, ctk.CTkButton) and w.cget("text") == f"{prefix} · OFF").invoke()
        original, calls, main_thread = app.queue.replace_local, [], threading.get_ident()
        def persist(*args, **kwargs):
            calls.append(threading.get_ident())
            return original(*args, **kwargs)
        monkeypatch.setattr(app.queue, "replace_local", persist)
        with held_database(app) as (release, blocked):
            save = button(popup, "LƯU")
            save.invoke()
            save.invoke()
            pulse(app)
            assert not blocked.done() and not release.is_set()
            assert save.cget("state") == "disabled"
        until(app, lambda: not popup.winfo_exists())
        stored = OrderQueue(app.queue.store.path).get(item.id)
        assert (stored.quantity, stored.remaining_quantity, stored.limit_price) == (200, 200, 98.5)
        assert (stored.sl_mode, stored.sl_value, stored.tp_mode, stored.tp_value) == ("PERCENT", 2.8, "PERCENT", 6.5)
        assert stored.em_modes == ["IND_EXIT", "NORMAL"] and stored.status == "PENDING"
        assert len(calls) == 1 and calls[0] != main_thread
        popup = open_editor(app, "order")
        assert [w.get() for w in order_fields(popup)] == ["200", "98,500", "-2.8%", "6.5%"]
        for prefix in ("PROTECT", "E"):
            assert any(isinstance(w, ctk.CTkButton) and w.cget("text") == f"{prefix} · ON" for w in _widgets(popup))
        popup.destroy()
        assert app.settings.to_dict() == settings
        assert [t.to_dict() for t in app.trade_state.list_cycles()] == ledger
        assert broker.sent == []


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("scale", [1., 1.25, 1.5])
@pytest.mark.parametrize("policies", [("AUTO", "ALERT", "OFF"), ("OFF", "OFF", "AUTO"), ("ALERT", "AUTO", "ALERT")])
def test_save_position_round_trips_each_exit_policy_and_targets(ui_root, monkeypatch, tmp_path, mode, scale, policies):
    with subject(ui_root, monkeypatch, tmp_path, mode, scale) as (app, broker, positions):
        settings = deepcopy(app.settings.to_dict())
        trade_id = positions[0]["trade_id"]
        before = app.trade_state.get(trade_id).to_dict()
        other = app.trade_state.get(positions[1]["trade_id"]).to_dict()
        exits = [app.queue.add(OrderIntent.create("FPT", "SELL", 100, "MARKET", execution_mode=mode,
            trade_id=trade_id, source="EM", reason=reason)) for reason in
            ("NORMAL_PROTECTION", "DYNAMIC_PROTECTION", "INDICATOR_EXIT")]
        popup = open_editor(app, "FPT")
        menus = [w for w in _widgets(popup) if isinstance(w, ctk.CTkOptionMenu)]
        for menu, value in zip(menus, policies):
            menu.set(value)
        targets = [w for w in _widgets(popup) if isinstance(w, ctk.CTkEntry) and w.cget("placeholder_text") == "Giá hoặc %"]
        for field, value in zip(targets, ("8%", "96,500")):
            write(field, value)
        next(w for w in _widgets(popup) if isinstance(w, ctk.CTkSwitch) and w.cget("text") == "TP").select()
        with held_database(app) as (release, blocked):
            save = button(popup, "LƯU")
            save.invoke()
            save.invoke()
            pulse(app)
            assert not blocked.done() and not release.is_set()
            assert save.cget("state") == "disabled"
        until(app, lambda: not popup.winfo_exists())
        stored = TradeStateStore(app.trade_state.store.path).get(trade_id)
        assert (stored.tp_mode, stored.tp_value, stored.sl_mode, stored.sl_value) == ("PERCENT", 8., "PRICE", 96.5)
        assert "TP" in stored.em_modes
        assert ("NORMAL" in stored.em_modes) == any(p != "OFF" for p in policies[:2])
        assert ("IND_EXIT" in stored.em_modes) == (policies[2] != "OFF")
        for key, value in zip(("normal_policy", "dynamic_policy", "indicator_exit_policy"), policies):
            if value != "OFF":
                assert stored.exit_rule_overrides[key] == value
        assert stored.exit_rule_overrides["normal_arm_enabled"] == (policies[0] != "OFF")
        assert stored.exit_rule_overrides["normal_dynamic_enabled"] == (policies[1] != "OFF")
        assert [app.queue.get(i.id).status for i in exits] == ["PENDING" if p == "AUTO" else "CANCELLED" for p in policies]
        for field in ("open_quantity", "entry_quantity", "avg_entry_price", "fees_paid", "net_pnl"):
            assert getattr(stored, field) == before[field]
        assert app.trade_state.get(positions[1]["trade_id"]).to_dict() == other
        popup = open_editor(app, "FPT")
        assert [w.get() for w in _widgets(popup) if isinstance(w, ctk.CTkOptionMenu)] == list(policies)
        popup.destroy()
        assert app.settings.to_dict() == settings and broker.sent == []


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("target", ["position", "order"])
def test_save_failure_is_visible_and_retryable_and_late_save_survives_close(ui_root, monkeypatch, tmp_path, mode, target):
    with subject(ui_root, monkeypatch, tmp_path, mode) as (app, broker, positions):
        item = add_order(app)
        popup = open_editor(app, "FPT" if target == "position" else "order")
        if target == "position":
            location, name = "viking_v2.dashboard.position_management", "save_position_controls"
            module = __import__(location, fromlist=[name])
            owner = module
        else:
            owner, name = app.queue, "replace_local"
        with monkeypatch.context() as patch:
            def fail(*args, **kwargs):
                raise OSError("offline persistence failure")
            patch.setattr(owner, name, fail)
            save = button(popup, "LƯU")
            save.invoke()
            until(app, lambda: save.cget("state") == "normal")
            assert any(isinstance(w, ctk.CTkLabel) and "Không lưu được" in str(w.cget("text")) for w in _widgets(popup))
        with held_database(app):
            save.invoke()
            future = popup._viking_load_future
            popup.destroy()
            assert not future.cancelled()
        until(app, future.done)
        assert future.exception() is None
        assert app.queue.get(item.id).status == "PENDING" and broker.sent == []


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_position_save_return_to_rule_removes_overrides(ui_root, monkeypatch, tmp_path, mode):
    with subject(ui_root, monkeypatch, tmp_path, mode) as (app, broker, positions):
        trade_id = positions[0]["trade_id"]
        app.trade_state.update_management(trade_id, exit_rule_overrides={"normal_policy": "ALERT", "dynamic_policy": "AUTO",
            "indicator_exit_policy": "ALERT", "normal_arm_enabled": True, "normal_dynamic_enabled": True})
        popup = open_editor(app, "FPT")
        button(popup, "VỀ RULE").invoke()
        button(popup, "LƯU").invoke()
        until(app, lambda: not popup.winfo_exists())
        assert app.trade_state.get(trade_id).exit_rule_overrides == {}
        assert broker.sent == []


@pytest.mark.parametrize("outcome", ["accepted", "rejected", "timeout", "closed", "no_token"])
def test_broker_replace_save_is_nonblocking_once_and_safe_after_dialog_close(ui_root, monkeypatch, tmp_path, outcome):
    with subject(ui_root, monkeypatch, tmp_path, "REAL") as (app, broker, positions):
        fake = FakeDNSE()
        fake.positions = [{**row, "loanPackageId": 1} for row in app.snapshots["REAL"][1]]
        fake.rows = [dict(id="B1", symbol="FPT", side="NS", orderStatus="New", quantity=100,
                         fillQuantity=0, price=100000, price_unit="VND", loanPackageId=1)]
        app.real = fake
        app._reserve_running_order_replace = MethodType(DashboardActionsMixin._reserve_running_order_replace, app)
        item = app.queue.add(OrderIntent.create("FPT", "SELL", 100, "LO", limit_price=100, execution_mode="REAL",
            trade_id=positions[0]["trade_id"], em_modes=["IND_EXIT"], sl_enabled=False))
        app.queue._update(item.id, status="WORKING", broker_order_id="B1", working_quantity=100, loan_package_id="1")
        app._running_row_actions["REAL"]["order"] = dict(kind="local", symbol="FPT", mode="REAL", side="SELL",
            local_id=item.id, broker_order_id="B1", editable=True, order_type="LO")
        app.trees["REAL"].insert("", "end", iid="order", values=("SELL FPT", "DNSE"))
        popup = open_editor(app, "order")
        fields = order_fields(popup)
        write(fields[0], "200")
        write(fields[1], "99,000")
        assert all(w.cget("state") == "disabled" for w in fields[2:])
        assert all(w.cget("state") == "disabled" for w in _widgets(popup)
                   if isinstance(w, ctk.CTkButton) and any(str(w.cget("text")).startswith(p + " · ") for p in ("TP", "PROTECT", "E")))
        if outcome == "no_token":
            fake.has_trading_token = lambda: False
            button(popup, "LƯU").invoke()
            assert button(popup, "LƯU").cget("state") == "normal"
            assert fake.calls == [] and app.queue.get(item.id).status == "WORKING"
            popup.destroy()
            return
        entered, release = threading.Event(), threading.Event()
        requests = []
        original = fake._request
        def request(method, path, **kwargs):
            if method == "PUT":
                requests.append((method, deepcopy(kwargs["payload"])))
                entered.set()
                assert release.wait(3)
                if outcome == "timeout":
                    return False, {}, 0, "offline timeout"
                if outcome == "rejected":
                    return False, {}, 400, "offline rejected"
            return original(method, path, **kwargs)
        monkeypatch.setattr(fake, "_request", request)
        try:
            save = button(popup, "LƯU")
            save.invoke()
            save.invoke()
            until(app, entered.is_set)
            pulse(app)
            assert save.cget("state") == "disabled" and not release.is_set()
            if outcome == "closed":
                popup.destroy()
        finally:
            release.set()
        done = app._io_executor.submit(lambda: True)
        until(app, done.done)
        if popup.winfo_exists():
            until(app, lambda: save.cget("state") == "normal")
            popup.destroy()
        stored = app.queue.get(item.id)
        assert requests == [("PUT", {"price": 99000., "quantity": 200})]
        assert stored.em_modes == ["IND_EXIT"] and not stored.sl_enabled
        if outcome in {"accepted", "closed"}:
            assert fake.rows[0]["quantity"] == 200 and fake.rows[0]["price"] == 99000
            assert len([c for c in fake.calls if c[0] == "PUT"]) == 1
        else:
            assert fake.rows[0]["quantity"] == 100 and fake.rows[0]["price"] == 100000
        assert stored.status == ("WORKING" if outcome == "rejected" else "REPLACE_PENDING")
        if outcome in {"accepted", "closed"}:
            app.execution.real = fake
            for _ in range(2):
                app.execution.reconcile_working("REAL")
            stored = OrderQueue(app.queue.store.path).get(item.id)
            assert (stored.quantity, stored.limit_price, stored.status) == (200, 99., "WORKING")
            popup = open_editor(app, "order")
            assert [w.get() for w in order_fields(popup)[:2]] == ["200", "99,000"]
            popup.destroy()
        elif outcome == "rejected":
            assert (stored.quantity, stored.limit_price) == (100, 100.)


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("invalid", ["quantity", "price", "target", "position"])
def test_save_rejects_invalid_fields_without_writing(ui_root, monkeypatch, tmp_path, mode, invalid):
    with subject(ui_root, monkeypatch, tmp_path, mode) as (app, broker, positions):
        item = add_order(app)
        before_order = app.queue.get(item.id).to_dict()
        before_position = app.trade_state.get(positions[0]["trade_id"]).to_dict()
        popup = open_editor(app, "FPT" if invalid == "position" else "order")
        fields = order_fields(popup)
        if invalid == "position":
            field = next(w for w in fields if w.cget("placeholder_text") == "Giá hoặc %")
            write(field, "không hợp lệ")
        else:
            index, value = {"quantity": (0, "150"), "price": (1, "nan"), "target": (2, "0%")}[invalid]
            write(fields[index], value)
        button(popup, "LƯU").invoke()
        pulse(app)
        assert button(popup, "LƯU").cget("state") == "normal"
        assert any(isinstance(w, ctk.CTkLabel) and "không hợp lệ" in str(w.cget("text")) for w in _widgets(popup))
        assert app.queue.get(item.id).to_dict() == before_order
        assert app.trade_state.get(positions[0]["trade_id"]).to_dict() == before_position
        assert broker.sent == []
        popup.destroy()
