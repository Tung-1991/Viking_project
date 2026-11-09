"""Related regression cases; fixtures and assertions are preserved."""
from tkinter import ttk
import customtkinter as ctk
import pytest
from viking_v2.dashboard.panels import _auto_scrollbar
from viking_v2.dashboard.tables import DashboardTablesMixin, RUNNING_COLUMNS, RUNNING_SAMPLES
from copy import deepcopy
from viking_v2.dashboard.tables import _running_scale, running_font, running_row_height


@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5, 2.0])
@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_filled_sell_amount_is_painted_without_clipping_and_hint_opens_on_fill_details(ui_root, scale, mode):
    from support.tests.execution.test_running_order_groups import sell_subject
    previous = ctk.ScalingTracker.widget_scaling
    ctk.set_widget_scaling(scale)
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    top.geometry("1100x400+0+0")
    subject, tree, intent, cycle, position = sell_subject(top, mode)
    tree.pack(fill="both", expand=True)
    intent.symbol = cycle.symbol = position["symbol"] = "CTS"
    cycle.avg_entry_price = 21.15
    position.update(costPrice=21150, marketPrice=21550)
    intent.details["broker_progress"]["B1"]["notional"] = 2_155_000
    try:
        top.update()
        subject._render_tables({})
        child = "LOCAL:" + intent.id
        tree.selection_set(child)
        top.update()
        tree._viking_table_cells.draw()
        painted = tree._viking_table_cells.canvas.itemcget(
            tree._viking_table_cells.text_items[child, "Order"], "text")
        assert painted == tree.set(child, "Order")
        assert painted.splitlines()[0] == "SELL CTS · KL 100 · KHỚP 2.15tr"
        hint = tree._viking_column_hint
        hint.target = (child, "Order")
        hint.show(hint.target, 20, 20)
        top.update()
        body = hint.popup.body
        text = body.get("1.0", "end-1c")
        assert text == tree._viking_row_hints[child]["Order"]
        assert "KHỚP 100/100 CP @21,550" in text
        assert "TIỀN BÁN KHỚP: 2,155,000đ" in text
        assert body.dlineinfo("3.0") is not None
        assert tree.selection() == (child,)
    finally:
        if hasattr(tree, "_viking_column_hint"):
            tree._viking_column_hint.hide()
        top.destroy()
        ctk.set_widget_scaling(previous)


@pytest.mark.parametrize("selected", [False, True])
@pytest.mark.parametrize("pnl", [40000, -40000])
def test_filled_child_keeps_green_status_but_pnl_uses_its_own_profit_colour(ui_root, selected, pnl):
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    top.geometry("1100x280+0+0")
    tree = ttk.Treeview(top, style="FilledColour.Treeview")
    tree.pack(fill="both", expand=True)
    DashboardTablesMixin._configure_tree(tree, RUNNING_COLUMNS)
    tree.configure(displaycolumns=("STT", "Order", "PnL_MAE_MFE"))
    values = tuple({"Order": "SELL CTS · 100 CP\n✓ ĐÃ KHỚP ĐỦ", "STT": "1.1",
                    "Status": "✓ ĐÃ KHỚP ĐỦ · Khớp 100/100"}.get(key, "") for key in RUNNING_COLUMNS)
    tree.insert("", "end", iid="sell", tags=("filled_order",), values=values)
    tree._viking_sell_pnl = {"sell": pnl}
    if selected:
        tree.selection_set("sell")
    try:
        top.update()
        cells = tree._viking_table_cells
        cells.draw()
        for column in ("Order", "STT"):
            assert cells.canvas.itemcget(cells.text_items["sell", column], "fill") == "#86EFAC"
        assert cells.canvas.itemcget(cells.text_items["sell", "PnL_MAE_MFE"], "fill") == ("#86EFAC" if pnl > 0 else "#FCA5A5")
        assert tree.selection() == (("sell",) if selected else ())
    finally:
        top.destroy()


# running table compact
@pytest.mark.parametrize("scale", [1.0, 1.5, 2.0])
def test_columns_stay_readable_when_narrow_and_scrollbars_only_show_for_overflow(ui_root, scale):
    original = ctk.ScalingTracker.widget_scaling
    ctk.set_widget_scaling(scale)
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    # Exercise wide content even when the current RDP desktop is narrower.
    top.maxsize(round(2400 * scale), round(600 * scale))
    top.geometry(f"{round(2000 * scale)}x{round(300 * scale)}+0+0")
    top.grid_columnconfigure(0, weight=1)
    top.grid_rowconfigure(0, weight=1)
    tree = ttk.Treeview(top, style="CompactTest.Treeview", selectmode="extended")
    tree.grid(row=0, column=0, sticky="nsew")
    horizontal = ttk.Scrollbar(top, orient="horizontal", command=tree.xview)
    vertical = ttk.Scrollbar(top, orient="vertical", command=tree.yview)
    horizontal.grid(row=1, column=0, sticky="ew")
    vertical.grid(row=0, column=1, sticky="ns")
    tree.configure(xscrollcommand=lambda first, last: _auto_scrollbar(horizontal, first, last),
                   yscrollcommand=lambda first, last: _auto_scrollbar(vertical, first, last))
    DashboardTablesMixin._configure_tree(tree, RUNNING_COLUMNS)
    values = tuple(RUNNING_SAMPLES.get(key, "—") for key in RUNNING_COLUMNS)
    tree.insert("", "end", iid="keep", values=values)
    tree.selection_set("keep")
    try:
        top.update()
        assert tree.xview() == (0.0, 1.0)
        assert not horizontal.winfo_manager() and not vertical.winfo_manager()
        columns = tuple(tree["displaycolumns"])
        widths = {key: int(tree.column(key, "width")) for key in columns}
        assert columns == ("STT", "Order", "Targets", "CostInfo", "PnL_MAE_MFE", "Status", "Bot", "Override")
        for key in columns:
            x, _y, width, _height = tree.bbox("keep", key)
            assert 0 <= x < x + width <= tree.winfo_width()
        cells = tree._viking_table_cells
        cells.draw()
        assert cells.canvas.itemcget(cells.text_items["keep", "PnL_MAE_MFE"], "text") == RUNNING_SAMPLES["PnL_MAE_MFE"]
        top.geometry(f"{round(900 * scale)}x{round(300 * scale)}")
        top.update()
        assert horizontal.winfo_manager() == "grid" and tree.xview()[1] < 1
        for key in ("Order", "Targets", "CostInfo", "PnL_MAE_MFE", "Bot", "Override"):
            assert int(tree.column(key, "width")) == widths[key]
        tree._viking_table_cells.draw()
        cells = tree._viking_table_cells
        assert cells.canvas.itemcget(cells.text_items["keep", "Targets"], "text") == RUNNING_SAMPLES["Targets"]
        assert cells.canvas.itemcget(cells.text_items["keep", "CostInfo"], "text") == RUNNING_SAMPLES["CostInfo"]
        tree.xview_moveto(1)
        top.update()
        tree._viking_table_cells.draw()
        assert cells.canvas.itemcget(cells.text_items["keep", "Bot"], "text") == "Chưa bật mua"
        top.geometry(f"{round(2000 * scale)}x{round(300 * scale)}")
        top.update()
        assert tree.xview() == (0.0, 1.0) and not horizontal.winfo_manager()
        for index in range(40):
            tree.insert("", "end", iid=f"extra-{index}", values=values)
        top.update()
        assert vertical.winfo_manager() == "grid"
        tree.delete(*(f"extra-{index}" for index in range(40)))
        top.update()
        assert not vertical.winfo_manager()
        assert tree.selection() == ("keep",) and tree.item("keep", "values") == values
    finally:
        top.destroy()
        ctk.set_widget_scaling(original)


# running table dpi
@pytest.mark.parametrize("widget_scale", [1.0, 1.25, 1.5, 2.0])
def test_rows_columns_and_painted_text_stay_in_pixels_when_tk_point_scale_changes(ui_root, widget_scale):
    original_widget_scale = ctk.ScalingTracker.widget_scaling
    original_point_scale = float(ui_root.tk.call("tk", "scaling"))
    ctk.set_widget_scaling(widget_scale)
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    top.geometry("1100x600+0+0")
    tree = ttk.Treeview(top, style="Reconnect.Treeview", selectmode="extended")
    tree.pack(fill="both", expand=True)
    DashboardTablesMixin._configure_tree(tree, RUNNING_COLUMNS)
    values = tuple(RUNNING_SAMPLES.get(key, "—") for key in RUNNING_COLUMNS)
    tree.insert("", "end", iid="position", values=values, open=True)
    tree.insert("position", "end", iid="order", values=values)
    tree.insert("", "end", iid="watch", values=values)
    tree.selection_set("order")
    tree.focus("order")
    top.update()
    cells = tree._viking_table_cells
    original_values = {iid: tree.item(iid, "values") for iid in ("position", "order", "watch")}
    baseline = None
    try:
        for point_scale in (original_point_scale, 1.0, 2.0, 3.0, 1.0, 3.0, original_point_scale):
            top.tk.call("tk", "scaling", point_scale)
            # Exercise both callback orders seen when the two scaling systems
            # update at different times. The paint cache must remain correct.
            cells.draw()
            tree._viking_running_scaling()
            top.update_idletasks()
            native_linespace = int(tree.tk.call("font", "metrics", running_font(top), "-linespace"))
            height = tree.bbox("position")[3]
            assert height == running_row_height(top)
            assert native_linespace * 3 + round(8 * _running_scale(top)) <= height
            assert height <= native_linespace * 3 + round(8 * _running_scale(top)) + 2
            assert cells._metrics.metrics("linespace") == native_linespace
            widths = deepcopy(tree._viking_preferred_widths)
            tree.xview_moveto(0)
            top.update_idletasks()
            painted = {key: cells.canvas.itemcget(cells.text_items["position", key], "text")
                       for key in ("Order", "Targets")}
            snapshot = (height, widths, painted)
            if baseline is None:
                baseline = snapshot
            assert snapshot == baseline
            assert all(len(text.splitlines()) == 3 for text in painted.values())
            assert tree.selection() == ("order",) and tree.focus() == "order"
            assert tree.item("position", "open")
            assert {iid: tree.item(iid, "values") for iid in original_values} == original_values
    finally:
        top.tk.call("tk", "scaling", original_point_scale)
        top.destroy()
        ctk.set_widget_scaling(original_widget_scale)


def test_true_widget_dpi_change_resizes_three_lines_and_returns_to_original_geometry(ui_root):
    original = ctk.ScalingTracker.widget_scaling
    original_points = float(ui_root.tk.call("tk", "scaling"))
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    top.geometry("1100x600+0+0")
    tree = ttk.Treeview(top, style="RoundTrip.Treeview")
    tree.pack(fill="both", expand=True)
    DashboardTablesMixin._configure_tree(tree, RUNNING_COLUMNS)
    values = tuple(RUNNING_SAMPLES.get(key, "—") for key in RUNNING_COLUMNS)
    tree.insert("", "end", iid="position", values=values)
    top.update()
    states = {}
    try:
        for widget_scale, point_scale in ((1., 1.), (1.5, 3.), (2., 1.), (1.25, 3.), (1., 3.), (1.5, 1.), (1., 1.)):
            top.tk.call("tk", "scaling", point_scale)
            ctk.set_widget_scaling(widget_scale)
            top.update_idletasks()
            height = tree.bbox("position")[3]
            actual_line = int(tree.tk.call("font", "metrics", running_font(top), "-linespace"))
            assert height == actual_line * 3 + round(8 * _running_scale(top))
            snapshot = height, deepcopy(tree._viking_preferred_widths)
            if widget_scale in states:
                assert snapshot == states[widget_scale]
            states[widget_scale] = snapshot
        assert states[2.][0] > states[1.5][0] > states[1.][0]
    finally:
        top.tk.call("tk", "scaling", original_points)
        top.destroy()
        ctk.set_widget_scaling(original)
