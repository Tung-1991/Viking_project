"""Related regression cases; fixtures and assertions are preserved."""
from types import SimpleNamespace
import customtkinter as ctk
import pytest
from tkinter import ttk
from viking_v2.config import AppSettings
from viking_v2.models import OrderIntent, TradeCycle
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.dashboard.tables import RUNNING_COLUMNS
from viking_v2.trading.position_controls import position_override_items
from support.tests.ui.test_demo_order_display import table_subject, _widgets
from support.tests.positions.test_position_modes_and_bulk_close import batch_app
from support.tests.ui.test_rule_build import pump
from support.tests.positions.test_position_repair_and_tplus_alerts import account, g1


# position override display
def default_cycle(settings):
    cycle = TradeCycle("one", "FPT", execution_mode="REAL", em_modes=list(settings.bot_em_modes), sl_enabled=settings.bot_sl_enabled)
    cycle.record_buy_fill(100, 100)
    return cycle


def test_default_position_has_no_override_and_explicit_equal_rule_is_still_fixed():
    settings = AppSettings()
    cycle = default_cycle(settings)
    assert position_override_items(settings, cycle) == []
    cycle.exit_rule_overrides = {"normal_policy": settings.rule_parameters["normal_policy"]}
    assert position_override_items(settings, cycle) == ["SAU ARM: AUTO · RULE AUTO"]
    cycle.exit_rule_overrides = {}
    cycle.tp_mode, cycle.tp_value = "PERCENT", 7
    assert "TP: +7% · RULE +7%" in position_override_items(settings, cycle)
    cycle.tp_mode, cycle.tp_value = "NONE", 0
    cycle.sl_mode, cycle.sl_value = "PERCENT", 3.5
    assert position_override_items(settings, cycle) == ["SL: -3.5% · RULE -3.5%"]


@pytest.mark.parametrize("change", ["hold", "sl_off", "modes_off", "dynamic_off", "price_target"])
def test_only_persisted_local_controls_mark_override(change):
    settings = AppSettings()
    cycle = default_cycle(settings)
    if change == "hold":
        cycle.auto_sell_enabled = False
    elif change == "sl_off":
        cycle.sl_enabled = False
    elif change == "modes_off":
        cycle.em_modes = []
    elif change == "dynamic_off":
        cycle.exit_rule_overrides = {"normal_dynamic_enabled": False}
    else:
        cycle.sl_mode, cycle.sl_value = "PRICE", 98
    before = cycle.to_dict()
    assert position_override_items(settings, cycle)
    assert cycle.to_dict() == before


def test_running_override_column_updates_without_making_x_a_cancel_button(ui_root):
    settings = AppSettings()
    cycle = default_cycle(settings)
    row = {"symbol": "FPT", "openQuantity": 100, "tradeQuantity": 100, "costPrice": 100, "marketPrice": 101}
    order = OrderIntent.create("FPT", "BUY", 100, "LO", execution_mode="REAL", limit_price=100,
                              em_modes=list(settings.bot_em_modes))
    app, tree = table_subject(ui_root, cycles=[cycle], positions=[row], items=[order])
    try:
        app._render_tables({})
        position = next(iid for iid in tree.get_children() if app._running_row_actions["REAL"][iid]["kind"] == "position")
        assert tree.heading("Override", "text") == "Override"
        assert tree.set(position, "Bot") == "Bật" and tree.set(position, "Override") == "—"
        assert tree.set(f"LOCAL:{order.id}", "Override") == "—"
        assert app._running_row_actions["REAL"][f"LOCAL:{order.id}"]["cancellable"]
        cycle.auto_sell_enabled = False
        app._render_tables({})
        assert tree.set(position, "Bot") == "Bán Alert" and tree.set(position, "Override") == "X"
        assert "Tự bán: TẠM DỪNG" in tree._viking_column_hint.text_for(position, "Override")
        cycle.auto_sell_enabled = True
        app._render_tables({})
        assert tree.set(position, "Override") == "—" and position not in tree._viking_override_rows
    finally:
        tree.destroy()


def test_yellow_x_retains_selection_color_and_forwards_click_without_cancel(ui_root):
    from viking_v2.dashboard.override_cells import OverrideCells
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    top.geometry("600x220")
    style = ttk.Style(top)
    style.theme_use("clam")
    style.configure("OverrideTest.Treeview", background="#22262D", rowheight=36)
    style.map("OverrideTest.Treeview", background=[("selected", "#5545A6")])
    tree = ttk.Treeview(top, columns=("Status", "Override"), show="headings", style="OverrideTest.Treeview")
    tree.pack(fill="both", expand=True)
    tree.column("Override", width=160)
    tree.insert("", "end", iid="A", values=("CHỜ", "X"), tags=("waiting",))
    tree.tag_configure("waiting", background="#42351B")
    tree._viking_override_rows = {"A": ["E: ALERT"]}
    events = []
    tree.bind("<Button-1>", lambda _e: events.append("select"), add="+")
    markers = OverrideCells(tree)
    try:
        top.deiconify()
        ui_root.update_idletasks()
        markers.draw()
        label = markers.labels["A"]
        assert label.cget("fg") == "#B45309" and label.cget("bg") == "#42351B"
        markers.forward(SimpleNamespace(x=5, y=5, state=0), "<Button-1>", label)
        assert events == ["select"] and tree.selection() == ("A",)
        markers.draw()
        assert label.cget("bg") == "#5545A6" and label.cget("fg") == "#B45309"
        tree._viking_override_rows = {}
        markers.draw()
        assert markers.labels == {}
    finally:
        top.destroy()


@pytest.mark.parametrize("scaling", [1., 1.5])
def test_popup_references_current_rule_keeps_custom_targets_and_colors_each_override(
        ui_root, monkeypatch, tmp_path, scaling):
    app, _, actions = batch_app(tmp_path)
    before = app.trade_state.get(actions[0]["trade_id"]).to_dict()
    for key, value in vars(app).items():
        monkeypatch.setattr(ui_root, key, value, raising=False)
    for key, value in {"_shared_tick": lambda *_a: {"price": 100}, "_row_time": lambda *_a: "14:09",
                       "_log": lambda *_a: None, "_refresh_local": lambda: None}.items():
        monkeypatch.setattr(ui_root, key, value, raising=False)
    previous = set(ui_root.winfo_children())
    top = None
    ctk.set_widget_scaling(scaling)
    ctk.set_window_scaling(scaling)
    try:
        DashboardActionsMixin._show_position_management(ui_root, actions[0])
        top, = [w for w in ui_root.winfo_children() if w not in previous and isinstance(w, ctk.CTkToplevel)]
        widgets = list(_widgets(top))
        menus = [w for w in widgets if isinstance(w, ctk.CTkOptionMenu)]
        fields = [w for w in widgets if isinstance(w, ctk.CTkEntry) and w.cget("placeholder_text") == "Giá hoặc %"]
        assert all(menu.get().endswith(" · RULE") and menu.cget("fg_color") != "#B45309" for menu in menus)
        menus[0].set("ALERT")
        assert menus[0].cget("fg_color") == "#B45309"
        tp_switch = next(w for w in widgets if isinstance(w, ctk.CTkSwitch) and w.cget("text") == "TP")
        tp_switch.toggle()
        fields[0].delete(0, "end")
        fields[0].insert(0, "8%")
        fields[0].event_generate("<KeyRelease>")
        app.settings.rule_parameters.update(take_profit_pct=9, initial_sl_pct=-4,
                                            normal_arm_pct=10, normal_retention_pct=90, rsi_period=17)
        pump(ui_root, lambda: any(isinstance(w, ctk.CTkLabel) and "RULE +9%" in w.cget("text") for w in widgets))
        assert fields[0].get() == "8%" and fields[0].cget("text_color") == "#B45309"
        assert any(isinstance(w, ctk.CTkLabel) and "108,000" in w.cget("text") and "RULE +9%" in w.cget("text") for w in widgets)
        assert any(isinstance(w, ctk.CTkLabel) and "RULE -4%" in w.cget("text") for w in widgets)
        assert any(isinstance(w, ctk.CTkLabel) and "ARM +10%" in w.cget("text") for w in widgets)
        assert any(isinstance(w, ctk.CTkLabel) and "Giữ 90%" in w.cget("text") for w in widgets)
        assert menus[0].get() == "ALERT"
        menus[0].set("Theo RULE")
        assert menus[0].cget("fg_color") != "#B45309"
        fields[0].delete(0, "end")
        fields[0].insert(0, "AUTO")
        fields[0].event_generate("<KeyRelease>")
        # Closing this draft must not save its controls or change broker fills.
        assert app.trade_state.get(actions[0]["trade_id"]).to_dict() == before
    finally:
        if top and top.winfo_exists():
            top.destroy()
        ctk.set_widget_scaling(1.)
        ctk.set_window_scaling(1.)


# position reset to rule
def prepare(root, monkeypatch, tmp_path, settings):
    trades, rules, queue, cycle = account(tmp_path)
    trades.update_management(cycle.id, em_modes=[], auto_sell_enabled=False, sl_enabled=False,
        sl_mode="PRICE", sl_value=20, tp_mode="PERCENT", tp_value=12,
        exit_rule_overrides={"normal_policy": "ALERT", "normal_arm_enabled": False,
                             "dynamic_policy": "AUTO", "normal_dynamic_enabled": False,
                             "indicator_exit_policy": "AUTO"})
    other = trades.create("FPT", "REAL", em_modes=["NORMAL"])
    trades.record_buy_fill(other.id, 100, 100)
    manual = queue.add(OrderIntent.create("HDB", "SELL", 100, "LO", limit_price=25,
                                         execution_mode="REAL", trade_id=cycle.id, source="MANUAL"))
    for key, value in {"trade_state": trades, "rule_state": rules, "queue": queue, "settings": settings,
                       "_shared_tick": lambda *_a: g1(), "_row_time": lambda *_a: "14:09",
                       "_log": lambda *_a: None, "_refresh_local": lambda: None}.items():
        monkeypatch.setattr(root, key, value, raising=False)
    return trades, rules, queue, trades.get(cycle.id), trades.get(other.id), manual


def popup(root, cycle):
    previous = set(root.winfo_children())
    DashboardActionsMixin._show_position_management(root, {"symbol": "HDB", "mode": "REAL", "trade_id": cycle.id,
        "position": {"openQuantity": 400, "tradeQuantity": 400, "costPrice": 22.65, "marketPrice": 23.1}})
    top, = [w for w in root.winfo_children() if w not in previous and isinstance(w, ctk.CTkToplevel)]
    return top


@pytest.mark.parametrize("modes,sl,dynamic", [(["NORMAL", "IND_EXIT"], True, True),
                                             ([], False, False), (["TP", "IND_EXIT"], True, False),
                                             (["TP", "NORMAL"], False, False)])
@pytest.mark.parametrize("scale", [1., 1.25, 1.5, 2.])
def test_reset_uses_current_rule_and_removes_overrides_only_when_saved(ui_root, monkeypatch, tmp_path, modes, sl, dynamic, scale):
    settings = AppSettings(bot_em_modes=modes, bot_sl_enabled=sl,
        rule_parameters={"take_profit_pct": 9, "initial_sl_pct": -4, "normal_policy": "AUTO",
                         "dynamic_policy": "ALERT", "indicator_exit_policy": "ALERT", "normal_dynamic_enabled": dynamic})
    trades, rules, queue, cycle, other, manual = prepare(ui_root, monkeypatch, tmp_path, settings)
    before, history, pending = cycle.to_dict(), rules.position_metrics(cycle.symbol, cycle.id), manual.to_dict()
    saved_settings = settings.to_dict()
    ctk.set_widget_scaling(scale)
    ctk.set_window_scaling(scale)
    top = popup(ui_root, cycle)
    try:
        top.transient("")
        top.deiconify()
        ui_root.update_idletasks()
        widgets = list(_widgets(top))
        reset = next(w for w in widgets if isinstance(w, ctk.CTkButton) and w.cget("text") == "VỀ RULE")
        reset.invoke()
        ui_root.update_idletasks()
        assert trades.get(cycle.id).to_dict() == before
        assert rules.position_metrics(cycle.symbol, cycle.id) == history and queue.get(manual.id).to_dict() == pending
        assert all(w.get() == "AUTO" for w in widgets if isinstance(w, ctk.CTkEntry) and w.cget("placeholder_text") == "Giá hoặc %")
        menus = [w for w in widgets if isinstance(w, ctk.CTkOptionMenu)]
        assert [w.get() for w in menus] == ["AUTO · RULE" if "NORMAL" in modes else "OFF",
                                            ("ALERT · RULE" if dynamic else "OFF · RULE") if "NORMAL" in modes else "OFF",
                                            "ALERT · RULE" if "IND_EXIT" in modes else "OFF"]
        assert all(w.cget("fg_color") != "#F59E0B" for w in menus)
        for w in widgets:
            if isinstance(w, ctk.CTkButton):
                assert w.winfo_rootx() + w.winfo_width() <= top.winfo_rootx() + top.winfo_width() + 2
                assert w.winfo_rooty() + w.winfo_height() <= top.winfo_rooty() + top.winfo_height() + 2
        assert not any(isinstance(w, ctk.CTkLabel) and "Bấm LƯU để áp dụng" in w.cget("text") for w in widgets)
        next(w for w in widgets if isinstance(w, ctk.CTkButton) and w.cget("text") == "LƯU").invoke()
        after = trades.get(cycle.id)
        assert set(after.em_modes) == set(modes) and after.exit_rule_overrides == {}
        assert after.sl_enabled == sl and after.auto_sell_enabled is True
        assert (after.sl_mode, after.sl_value, after.tp_mode, after.tp_value) == ("DEFAULT", 0, "NONE", 0)
        assert position_override_items(settings, after) == []
        expected = {**before, "em_modes": after.em_modes, "exit_rule_overrides": {}, "auto_sell_enabled": True,
                    "sl_enabled": sl, "sl_mode": "DEFAULT", "sl_value": 0., "tp_mode": "NONE", "tp_value": 0.}
        assert after.to_dict() == expected
        assert trades.get(other.id).to_dict() == other.to_dict()
        assert rules.position_metrics(cycle.symbol, cycle.id) == history
        assert queue.get(manual.id).to_dict() == pending and settings.to_dict() == saved_settings
    finally:
        if top.winfo_exists():
            top.destroy()
        ctk.set_widget_scaling(1.)
        ctk.set_window_scaling(1.)


def test_reset_then_close_discards_draft_and_reset_then_edit_saves_only_new_override(ui_root, monkeypatch, tmp_path):
    settings = AppSettings()
    trades, rules, queue, cycle, other, manual = prepare(ui_root, monkeypatch, tmp_path, settings)
    before, history = cycle.to_dict(), rules.position_metrics(cycle.symbol, cycle.id)
    top = popup(ui_root, cycle)
    try:
        widgets = list(_widgets(top))
        next(w for w in widgets if isinstance(w, ctk.CTkButton) and w.cget("text") == "VỀ RULE").invoke()
        next(w for w in widgets if isinstance(w, ctk.CTkButton) and w.cget("text") == "ĐÓNG").invoke()
        assert trades.get(cycle.id).to_dict() == before
        top = popup(ui_root, cycle)
        widgets = list(_widgets(top))
        next(w for w in widgets if isinstance(w, ctk.CTkButton) and w.cget("text") == "VỀ RULE").invoke()
        menus = [w for w in widgets if isinstance(w, ctk.CTkOptionMenu)]
        menus[0].set("ALERT")
        next(w for w in widgets if isinstance(w, ctk.CTkButton) and w.cget("text") == "LƯU").invoke()
        after = trades.get(cycle.id)
        assert after.exit_rule_overrides == {"normal_policy": "ALERT", "normal_arm_enabled": True}
        assert after.tp_mode == "NONE" and after.sl_mode == "DEFAULT"
        assert after.open_quantity == 400 and after.sold_quantity == 200
        assert rules.position_metrics(cycle.symbol, cycle.id) == history
        assert queue.get(manual.id).status == "PENDING"
    finally:
        if top.winfo_exists():
            top.destroy()
