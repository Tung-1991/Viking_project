"""Paint running-book cells on one surface; Treeview owns data and actions."""
from collections import defaultdict
from functools import lru_cache
from tkinter import Canvas, ttk

from .view import COL_RUNNING_SELECTED
from .ui_compat import NativeFontMetrics


def _fit_lines(text, metrics, width):
    """Shorten painted text only; stored values and hints remain complete."""
    lines = []
    for line in text.split("\n"):
        if metrics.measure(line) <= width:
            lines.append(line)
            continue
        if metrics.measure("…") > width:
            lines.append("")
            continue
        low, high = 0, len(line)
        while low < high:
            middle = (low + high + 1) // 2
            if metrics.measure(line[:middle] + "…") <= width:
                low = middle
            else:
                high = middle - 1
        lines.append(line[:low].rstrip() + "…")
    return "\n".join(lines)


class RunningTableCells:
    def __init__(self, tree):
        self.tree, self.job = tree, None
        self.canvas = Canvas(tree, borderwidth=0, highlightthickness=0, takefocus=False)
        self.text_items, self.row_items, self.rules = {}, {}, {}
        self._pool = defaultdict(list)
        self._options, self._coordinates, self._views = {}, {}, {}
        self._font = self._metrics = self._placement = None
        self._layers_dirty = False
        self._fit = lru_cache(maxsize=512)(self._fit_text)
        for sequence in ("<Motion>", "<Leave>", "<Button-1>", "<ButtonRelease-1>",
                         "<B1-Motion>", "<Button-3>", "<MouseWheel>"):
            self.canvas.bind(sequence, lambda event, sequence=sequence:
                             self.forward(event, sequence, self.canvas))
        for event in ("<Map>", "<Configure>", "<<TreeviewSelect>>", "<<TreeviewOpen>>", "<<TreeviewClose>>"):
            tree.bind(event, self.schedule, add="+")
        tree.bind("<Destroy>", self.close, add="+")
        for option in ("xscrollcommand", "yscrollcommand"):
            previous = tree.tk.splitlist(tree.cget(option))
            def changed(*args, previous=previous, option=option):
                if previous:
                    tree.tk.call(*previous, *args)
                if self._views.get(option) == args:
                    return
                self._views[option] = args
                hint = getattr(tree, "_viking_column_hint", None)
                if hint:
                    hint.hide()
                self.schedule()
            tree.configure(**{option: changed})

    def schedule(self, _event=None):
        if self.job is None and self.tree.winfo_exists():
            self.job = self.tree.after_idle(self.draw)

    def forward(self, event, sequence, widget):
        options = {"x": widget.winfo_x() + event.x, "y": widget.winfo_y() + event.y,
                   "state": getattr(event, "state", 0)}
        if sequence == "<MouseWheel>":
            options["delta"] = event.delta
        self.tree.event_generate(sequence, **options)
        cursor = self.tree.cget("cursor")
        if self.canvas.cget("cursor") != cursor:
            self.canvas.configure(cursor=cursor)
        return "break"

    def _fit_text(self, text, width, lines):
        return _fit_lines("\n".join(text.split("\n")[:lines]), self._metrics, width)

    def _item(self, items, key, kind, coordinates, **options):
        item = items.get(key)
        if item is None:
            if self._pool[kind]:
                item = self._pool[kind].pop()
                self.canvas.itemconfigure(item, state="normal")
            else:
                item = getattr(self.canvas, "create_" + kind)(*coordinates)
                self._layers_dirty = True
            items[key] = item
        if self._options.get(item) != options:
            self.canvas.itemconfigure(item, **options)
            self._options[item] = options
        if self._coordinates.get(item) != coordinates:
            self.canvas.coords(item, *coordinates)
            self._coordinates[item] = coordinates
        return item

    def _release(self, items, active, kind):
        for key in items.keys() - active:
            item = items.pop(key)
            self.canvas.itemconfigure(item, state="hidden")
            self._pool[kind].append(item)

    def draw(self):
        self.job = None
        tree, canvas = self.tree, self.canvas
        if not tree.winfo_exists() or not tree.winfo_ismapped():
            return
        from .tables import _running_scale
        scale = _running_scale(tree.winfo_toplevel())
        style = ttk.Style(tree)
        name = str(tree.cget("style")) or "Treeview"
        font = style.lookup(name, "font")
        if self._font != (font, scale):
            self._metrics = NativeFontMetrics(tree, font)
            self._font = (font, scale)
            self._fit.cache_clear()
        padding, top_padding = round(8 * scale), round(4 * scale)
        line_height = self._metrics.metrics("linespace")
        height = int(style.lookup(name, "rowheight") or 20)
        width, bottom = tree.winfo_width(), tree.winfo_height()
        shown = tuple(tree["displaycolumns"])
        columns = tuple(tree["columns"]) if shown == ("#all",) else shown
        selected = set(tree.selection())
        visible = dict.fromkeys(tree.identify_row(y) for y in range(0, bottom, max(1, height // 2)))
        rows = {iid: tree.bbox(iid) for iid in visible if iid}
        rows = {iid: box for iid, box in rows.items() if box}
        if not rows:
            canvas.place_forget()
            self._placement = None
            self._release(self.row_items, set(), "rectangle")
            self._release(self.text_items, set(), "text")
            self._release(self.rules, set(), "line")
            return
        sample = next(iter(rows))
        boxes = {column: tree.bbox(sample, column) for column in columns}
        left = max(1, boxes[columns[0]][0])
        top = max(0, min(box[1] for box in rows.values()))
        placement = (left, top, max(1, width - left - 1), max(1, bottom - top - 1))
        if self._placement != placement:
            canvas.place(x=left, y=top, width=placement[2], height=placement[3])
            self._placement = placement
        background = style.lookup(name, "background") or "#F1F5F9"
        if canvas.cget("background") != background:
            canvas.configure(background=background)
        column_indexes = {column: index for index, column in enumerate(tree["columns"])}
        paints, colors = {}, {}
        self._release(self.row_items, rows.keys(), "rectangle")
        for iid, (_, y, _, cell_height) in rows.items():
            row = tree.item(iid)
            color_key = (iid in selected, tuple(row["tags"]))
            if color_key not in colors:
                if iid in selected:
                    bg = style.lookup(name, "background", ("selected",)) or COL_RUNNING_SELECTED
                    fg = style.lookup(name, "foreground", ("selected",)) or "#FFFFFF"
                else:
                    tags = [tree.tag_configure(tag) for tag in row["tags"]]
                    bg = next((tag["background"] for tag in tags if tag.get("background")), background)
                    fg = next((tag["foreground"] for tag in tags if tag.get("foreground")),
                              style.lookup(name, "foreground") or "#172B4D")
                colors[color_key] = bg, fg
            bg, fg = colors[color_key]
            self._item(self.row_items, iid, "rectangle", (0, y - top, width, y - top + cell_height),
                       fill=bg, outline="", tags=("rows",))
            for column, box in boxes.items():
                if not box:
                    continue
                x, _, cell_width, _ = box
                if x >= width or x + cell_width <= left:
                    continue
                index = column_indexes[column]
                text = str(row["values"][index]) if index < len(row["values"]) else ""
                lines = max(1, (cell_height - 2 * top_padding) // line_height)
                text = self._fit(text, max(0, cell_width - 2 - 2 * padding), lines)
                color = "#B45309" if column == "Override" and iid in getattr(tree, "_viking_override_rows", {}) else fg
                # Selection keeps its own background without hiding a completed
                # order's success colour or suggesting that it is still pending.
                if "filled_order" in row["tags"] and column in {"STT", "Order", "Status"}:
                    color = "#86EFAC"
                sale_pnl = getattr(tree, "_viking_sell_pnl", {}).get(iid)
                if column == "PnL_MAE_MFE" and sale_pnl is not None and sale_pnl != 0:
                    color = "#86EFAC" if sale_pnl > 0 else "#FCA5A5"
                if column == "STT":
                    coordinates, anchor = (x - left + cell_width / 2, y - top + cell_height / 2), "center"
                elif column in {"Bot", "Override"}:
                    coordinates, anchor = (x - left + cell_width / 2, y - top + top_padding), "n"
                else:
                    coordinates, anchor = (x - left + padding + 1, y - top + top_padding), "nw"
                paints[iid, column] = (coordinates, text, color, anchor)
        self._release(self.text_items, paints.keys(), "text")
        for key, (coordinates, text, color, anchor) in paints.items():
            self._item(self.text_items, key, "text", coordinates, text=text, fill=color,
                       font=font, anchor=anchor, justify="left", tags=("text",))
        active_rules = set()
        for column, box in boxes.items():
            if box and left < box[0] + box[2] < width:
                active_rules.add(column)
                right = box[0] + box[2] - left - 1
                self._item(self.rules, column, "line", (right, 0, right, bottom - top),
                           fill="#94A3B8", width=2, tags=("rules",))
        self._release(self.rules, active_rules, "line")
        # Pooled background rectangles must stay below all text and rules.
        if self._layers_dirty:
            canvas.tag_lower("rows")
            canvas.tag_raise("rules")
            self._layers_dirty = False

    def close(self, event):
        if event.widget is self.tree:
            if self.job is not None:
                self.tree.after_cancel(self.job)
                self.job = None
            self._fit.cache_clear()
