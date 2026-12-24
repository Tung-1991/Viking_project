from __future__ import annotations

from datetime import datetime
from copy import deepcopy
import math
import time
import tkinter as tk
from tkinter import ttk
from typing import Any
from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker

from .. import config
from ..services.runtime import recent_ui_logs
from ..services.position_break_even import position_break_even
from ..trading.orders import CLAIMABLE_STATUSES, FINAL_STATUSES, LOCALLY_CONTROLLABLE_STATUSES, retained_sell_result
from ..trading.market import VN_TZ
from ..trading.buy_watch import watch_visible, watch_armable, submitted_day, dismissible_buy_result
from ..trading.portfolio import account_price
from ..trading.validation import decision_is_fresh, decisions_for_mode
from .view import _compact_vnd, _display_price, _number, _price_unit
from .account_money import account_valuation_quotes, displayed_account_snapshot, quote_time_hint
from .position_value import position_mark
from .ui_compat import NativeFontMetrics


RUNNING_COLUMNS = (
    "Ticket",
    "Time",
    "Order",
    "Targets",
    "CostInfo",
    "RR",
    "PnL_MAE_MFE",
    "Status",
    "Bot",
    "Override",
    "STT",
)
RUNNING_HEADERS = {
    "Ticket": "Ticket",
    "Time": "Thời gian",
    "Order": "Lệnh / Vị thế",
    "Targets": "SL / TP / PROTECT",
    "CostInfo": "Phí mua / bán",
    "RR": "Rủi ro/Kỳ vọng (%)",
    "PnL_MAE_MFE": "PnL giữ / chốt · MAE / MFE",
    "Status": "Trạng thái",
    "Bot": "BOT",
    "Override": "Override",
    "STT": "STT",
}
RUNNING_WIDTHS = {
    "Ticket": 170,
    "Time": 150,
    "Order": 240,
    "Targets": 285,
    "CostInfo": 145,
    "RR": 310,
    "PnL_MAE_MFE": 250,
    "Status": 500,
    "Bot": 100,
    "Override": 76,
    "STT": 40,
}
RUNNING_FONT = ("Segoe UI", 12)
RUNNING_HEADING_FONT = ("Segoe UI", 12, "bold")
# Canvas text reserves 8px per side plus its 2px column rule.
RUNNING_COLUMN_PADDING = 18
# Measure representative cells with the same font that operators see. In
# particular, PNL/MAE/MFE must have room for all three amounts and percentages.
RUNNING_SAMPLES = {
    "Ticket": "#b7d6775a40d9",
    "Time": "13/10/2026 14:09:45",
    "Order": "BUY HDB · KL 400/600 @ 23,150 · 9.26tr\nREAL · BOT · 13/10 14:09\nARM 24,236 · START 22,939",
    "Targets": "SL -3.5% -317.1K @ 21,857\nTP +7% +634.2K @ 24,236\nPROTECT ARM CHỜ DỮ LIỆU · AUTO",
    "CostInfo": "ĐÃ GHI 16.3K + THIẾU PHÍ\nBÁN DỰ KIẾN ~10.6K\nTHIẾU PHÍ THỰC THU",
    "Bot": "Chưa bật mua",
    "RR": "R 3.50% · E 7.00% · 1:2.00",
    "PnL_MAE_MFE": "PnL GIỮ ▼-200,000đ (-2.21%) · TRƯỚC PHÍ\nMAE GIÁ -2.21% · 22,150 · QĐ -200,000đ\nMFE GIÁ +3.53% · 23,450 · QĐ +320,000đ",
    "Status": "BÁN ĐƯỢC 400 CP · CHỜ VỀ 100 CP · 15/10 13:00 · CÒN 1g20p\nARM AUTO: CHỜ 76,398 · DYN ALERT: START 72,374 · E AUTO: CHỜ\nGIỮ 72%: 23,046 · ATR TRAIL: 22,769 · Cách mốc 54đ/CP",
}
RUNNING_ANCHORS = {
    "Ticket": "center",
    "Time": "center",
    "Order": "w",
    "Targets": "w",
    "CostInfo": "w",
    "RR": "center",
    "PnL_MAE_MFE": "w",
    "Status": "w",
    "Bot": "center",
    "Override": "center",
    "STT": "center",
}
VISIBLE_LOG_LINE_LIMIT = 2000


def _trade_money(value: float, *, signed: bool = False) -> str:
    return f"{float(value) / 1000:+,.1f}K" if signed else f"{float(value) / 1000:,.1f}K"


def _pnl_money(value: float) -> str:
    # Round only at presentation, never the break-even price used in the math.
    return f"{round(value):+,}đ"


def _running_scale(root) -> float:
    try:
        return ScalingTracker.get_widget_scaling(root)
    except (AttributeError, KeyError):
        return 1.0


def running_font(root, *, heading=False) -> tuple:
    base = RUNNING_HEADING_FONT if heading else RUNNING_FONT
    # ttk does not receive CTk's Windows DPI/widget scaling callbacks.
    return (base[0], -round(base[1] * _running_scale(root)), *base[2:])


def running_row_height(root) -> int:
    return max(round(52 * _running_scale(root)),
               NativeFontMetrics(root, running_font(root)).metrics("linespace") * 3 + round(8 * _running_scale(root)))


def _order_caption(mode: str, source: str, side: str, symbol: str, quantity: int, price: str, opened: str,
                   *, notional: float | None = None, entry_quantity: int | None = None) -> str:
    source = source.replace("EXTERNAL_DNSE", "DNSE").replace("MANUAL_APP", "TAY")
    clock = str(opened or "")
    for pattern in ("%d/%m/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            clock = datetime.strptime(clock[:19].replace("T", " "), pattern).strftime("%d/%m %H:%M")
            break
        except ValueError:
            continue
    money = " · " + _compact_vnd(notional).replace(" tr", "tr") if notional is not None and math.isfinite(notional) and notional > 0 else ""
    quantity_text = f"{quantity:,}/{entry_quantity:,}" if entry_quantity is not None else f"{quantity:,}"
    return (f"{side} {symbol} · KL {quantity_text} @ {price}{money}\n{mode} · {source}"
            + (f" · {clock}" if clock and clock not in {"--", "None"} else ""))


class DashboardTablesMixin:
    def _running_sell_results(self, local_items, cycles, visible_items=None):
        """Load/project accounting in the existing IO worker, never block Tk."""
        from .sell_pnl import sell_pnl_projection
        sales = [item for item in (local_items if visible_items is None else visible_items) if item.side == "SELL" and item.filled_quantity > 0]
        if not sales:
            self._running_pnl_requested_key = None
            return {}, False
        trade_ids = {item.trade_id for item in sales}
        parents = [cycle for cycle in cycles if cycle.id in trade_ids]
        key = repr(([item.to_dict() for item in sales], [cycle.to_dict() for cycle in parents],
                    getattr(self, '_statement_revision', 0)))
        self._running_pnl_requested_key = key
        cached = getattr(self, "_running_pnl_values", {}) if getattr(self, "_running_pnl_value_key", None) == key else {}
        reader = getattr(getattr(self, "daily_fees", None), "history", None)
        executor, post_ui = getattr(self, "_io_executor", None), getattr(self, "_post_ui", None)
        if not sales or reader is None or executor is None or not callable(post_ui) or not getattr(self, "running", True):
            return cached, False
        now = time.monotonic()
        if getattr(self, "_running_pnl_busy", False) or (
                getattr(self, "_running_pnl_job_key", None) == key and now - getattr(self, "_running_pnl_started", 0) < 5):
            return cached, getattr(self, "_running_pnl_busy", False)
        self._running_pnl_busy = True
        self._running_pnl_job_key, self._running_pnl_started = key, now
        items, parents = deepcopy(local_items), deepcopy(parents)
        broker = {mode: deepcopy([*displayed_account_snapshot(self, mode)[2],
            *(getattr(self, "histories", {}).get(mode) or []),
            *(getattr(self, "_running_pnl_broker", []) if mode == "REAL" else [])]) for mode in self.trees}
        real = getattr(self, "real", None)
        history_loader = getattr(real, "get_order_history_with_costs", None) or getattr(real, "get_order_history", None)
        can_load_history = (any(item.execution_mode == "REAL" for item in sales) and callable(history_loader)
                            and now - getattr(self, "_running_pnl_history_attempt", -60) >= 60)
        if can_load_history:
            self._running_pnl_history_attempt = now

        def work():
            journal = reader.read_all()
            from .statement_import import statement_broker_rows
            if 'REAL' in broker:
                broker['REAL'] = statement_broker_rows(self, journal, broker['REAL'], parents, items)
            values = sell_pnl_projection(journal, broker, parents, items)
            extra = None
            real_sales = [item for item in sales if item.execution_mode == "REAL"]
            if can_load_history and any(("REAL", item.id) not in values or values["REAL", item.id]["pending"] for item in real_sales):
                relevant = {item.trade_id for item in real_sales}
                start = min((cycle.opened_at for cycle in parents if cycle.id in relevant and cycle.opened_at > 0),
                            default=min(item.created_at for item in real_sales))
                try:
                    extra = list(history_loader(datetime.fromtimestamp(start, VN_TZ).date().isoformat(),
                                                datetime.now(VN_TZ).date().isoformat()) or [])
                    broker["REAL"] = statement_broker_rows(self, journal, [*broker.get("REAL", []), *extra], parents, items)
                    values = sell_pnl_projection(journal, broker, parents, items)
                except Exception:
                    pass  # Keep known price results; an API failure is not a zero fee.
            return values, extra

        def completed(future):
            try:
                values, extra = future.result()
            except Exception:
                values, extra = {}, None
            def apply():
                self._running_pnl_busy = False
                if not getattr(self, "running", True) or self._running_pnl_requested_key != key:
                    return
                self._running_pnl_values, self._running_pnl_value_key = values, key
                if extra is not None:
                    self._running_pnl_broker = extra
                self._render_tables()
            post_ui(apply)
        try:
            executor.submit(work).add_done_callback(completed)
        except RuntimeError:
            self._running_pnl_busy = False
            return cached, False
        return cached, True

    @staticmethod
    def _fit_running_columns(tree: ttk.Treeview) -> None:
        """Keep readable widths; use horizontal scrolling instead of squeezing."""
        # Unmapped trees must keep their requested size; fitting them to their
        # own request can repeatedly shrink the surrounding layout.
        if tree.winfo_width() <= 1 or not tree.winfo_ismapped():
            return
        shown = tuple(tree["displaycolumns"])
        columns = tuple(tree["columns"]) if shown == ("#all",) else shown
        preferred = getattr(tree, "_viking_preferred_widths", {})
        if not preferred:
            return
        gutter = int(tree.column("#0", "width")) if "tree" in tree.tk.splitlist(tree.cget("show")) else 0
        available = max(0, tree.winfo_width() - gutter - 4)
        widths = {key: preferred[key] for key in columns}
        if "Status" in widths:
            widths["Status"] += max(0, available - sum(widths.values()))
        for key in columns:
            if int(tree.column(key, "width")) != widths[key] or int(tree.column(key, "minwidth")) != preferred[key]:
                tree.column(key, width=widths[key], minwidth=preferred[key])

    @staticmethod
    def _running_column_width(tree: ttk.Treeview, column: str) -> int:
        """Fit the header and representative content without reducing the font."""
        configured = RUNNING_WIDTHS.get(column, 180)
        try:
            root = tree.winfo_toplevel()
            scale = _running_scale(root)
            heading = NativeFontMetrics(root, running_font(root, heading=True))
            body = NativeFontMetrics(root, running_font(root))
            measured = max(heading.measure(RUNNING_HEADERS.get(column, column)),
                           *(body.measure(line) for line in RUNNING_SAMPLES.get(column, "").split("\n")))
            return max(round(configured * scale), measured + round(RUNNING_COLUMN_PADDING * scale))
        except (AttributeError, RuntimeError, TypeError, ValueError, tk.TclError):
            return configured

    def _clear_running_selection_on_blank(self, event: Any) -> None:
        """Clear a sticky selection when the user clicks the empty table area."""
        tree = event.widget
        if tree.identify_row(event.y):
            return
        selected = tree.selection()
        if selected:
            tree.selection_remove(*selected)
            self._sync_cancel_button()

    def _clear_running_selection(self, tree: ttk.Treeview) -> None:
        selected = tree.selection()
        if selected:
            tree.selection_remove(*selected)
            self._sync_cancel_button()

    def _select_all_running_positions(self, event: Any) -> str:
        tree = event.widget
        mode = "REAL" if tree is self.trees.get("REAL") else "PAPER"
        actions = self._running_row_actions.get(mode, {})
        positions = [iid for iid in tree.get_children() if actions.get(iid, {}).get("kind") == "position"]
        tree.selection_set(positions or tree.get_children())
        self._sync_cancel_button()
        return "break"

    @staticmethod
    def _configure_tree(tree: ttk.Treeview, columns: tuple[str, ...]) -> None:
        tree.configure(columns=columns, show="tree headings")
        if isinstance(tree, ttk.Treeview):
            tree.configure(displaycolumns=("STT", *(key for key in columns if key not in {"Ticket", "Time", "RR", "STT"})))
        tree.heading("#0", text="")
        tree.column("#0", width=24, minwidth=24, stretch=False)
        for column in columns:
            width = DashboardTablesMixin._running_column_width(tree, column)
            tree.heading(
                column,
                text=RUNNING_HEADERS.get(column, column),
                anchor=RUNNING_ANCHORS.get(column, "w"),
            )
            tree.column(
                column,
                width=width,
                minwidth=width,
                anchor=RUNNING_ANCHORS.get(column, "w"),
                stretch=column == "Status",
            )
        if isinstance(tree, ttk.Treeview) and not hasattr(tree, "_viking_column_hint"):
            from .running_hints import RunningTableHint
            tree._viking_column_hint = RunningTableHint(tree, columns)
        if isinstance(tree, ttk.Treeview) and not hasattr(tree, "_viking_table_cells"):
            from .table_cells import RunningTableCells
            tree._viking_table_cells = RunningTableCells(tree)
        if isinstance(tree, ttk.Treeview) and not hasattr(tree, "_viking_running_scaling"):
            def rescale(*_scaling):
                tree._viking_column_hint.hide()
                root = tree.winfo_toplevel()
                name = str(tree.cget("style")) or "Running.Treeview"
                tree.configure(style=name)
                style = ttk.Style(tree)
                style.configure(name, font=running_font(root), rowheight=running_row_height(root))
                scale = _running_scale(root)
                style.configure(name + ".Heading", font=running_font(root, heading=True),
                                padding=(round(8 * scale), round(5 * scale)))
                tree._viking_preferred_widths = {}
                for key in columns:
                    width = DashboardTablesMixin._running_column_width(tree, key)
                    tree._viking_preferred_widths[key] = width
                    tree.column(key, width=width, minwidth=width)
                DashboardTablesMixin._fit_running_columns(tree)
                tree._viking_table_cells.schedule()
            tree._viking_running_scaling = rescale
            ScalingTracker.add_widget(rescale, tree)
            tree.bind("<Destroy>", lambda event: ScalingTracker.remove_widget(rescale, tree)
                      if event.widget is tree else None, add="+")
            tree.bind("<Configure>", lambda _event: DashboardTablesMixin._fit_running_columns(tree), add="+")
            tree.bind("<Map>", lambda _event: DashboardTablesMixin._fit_running_columns(tree), add="+")
            rescale()

    @staticmethod
    def _running_rows(tree: ttk.Treeview, parent: str = "") -> tuple[str, ...]:
        """Read all rows, including children of collapsed positions."""
        rows: list[str] = []
        for iid in tree.get_children(parent):
            rows.append(iid)
            rows.extend(DashboardTablesMixin._running_rows(tree, iid))
        return tuple(rows)

    @staticmethod
    def _running_position_parent(actions: dict[str, dict[str, Any]], intent: Any) -> str:
        """Group only an order with one explicitly linked position in this book."""
        if not intent.trade_id:
            return ""
        candidates = [
            iid for iid, action in actions.items()
            if action.get("kind") == "position"
            and action.get("symbol") == intent.symbol
            and action.get("trade_id") == intent.trade_id
            and (not intent.loan_package_id
                 or action.get("loan_package_id") == intent.loan_package_id)
        ]
        return candidates[0] if len(candidates) == 1 else ""

    @staticmethod
    def _update_running_row(
        tree: ttk.Treeview,
        existing: dict[str, dict[str, Any]],
        row_order: list[str],
        *,
        iid: str,
        tags: tuple[str, ...],
        values: tuple[str, ...],
    ) -> None:
        """Update display cells only; action metadata is rebuilt separately."""
        row_order.append(iid)
        previous = existing.get(iid)
        # Keep stable value indexes for row actions; STT is displayed first.
        if len(values) == len(RUNNING_COLUMNS) - 1:
            number = str(previous["values"][-1]) if previous and len(previous["values"]) == len(RUNNING_COLUMNS) else ""
            values = (*values, number)
        if previous is None:
            tree.insert("", "end", iid=iid, tags=tags, values=values)
        elif tuple(map(str, previous["values"])) != tuple(map(str, values)) or tuple(previous["tags"]) != tags:
            tree.item(iid, tags=tags, values=values)

    def _render_tables(self, runtime_status: dict[str, Any] | None = None) -> None:
        runtime_status = runtime_status if isinstance(runtime_status, dict) else self.bridge.read_status()
        runtime_ticks = runtime_status.get("ticks") if isinstance(runtime_status.get("ticks"), dict) else {}
        valuation_ticks = account_valuation_quotes(runtime_status, getattr(self, "_account_close_quotes", {}))
        self._last_running_render = time.time()
        columns = RUNNING_COLUMNS
        local_by_mode = {"REAL": [], "PAPER": []}
        local_items = self.queue.list_all()
        pending_cost_trades = set()
        for item in local_items:
            progress = (item.details or {}).get("broker_progress") or {}
            if not isinstance(progress, dict):
                continue
            if any(isinstance(row, dict) and _number(row.get("filled")) > 0
                   and (str(row.get("fee_known")).lower() not in {"true", "1"}
                        or item.side == "SELL" and str(row.get("tax_known")).lower() not in {"true", "1"})
                   for row in progress.values()):
                pending_cost_trades.add((item.execution_mode, item.trade_id))
        if hasattr(self, "_order_log_states"):
            self._sync_order_progress(local_items)
        # One fresh parent snapshot per render, including old completed SELLs.
        # Rendering this snapshot never changes trading or queue state.
        needs_cycles = any(displayed_account_snapshot(self, mode)[1] for mode in self.trees) or bool(local_items)
        cycles = self.trade_state.list_cycles() if needs_cycles else []
        cycles_by_id = {cycle.id: cycle for cycle in cycles}
        for item in local_items:
            if (item.side == "BUY" and item.filled_quantity == 0 and item.status in FINAL_STATUSES
                    and (item.details.get("buy_watch") or {}).get("dismissed_at")):
                continue
            finished = float(item.details.get("finished_at") or item.handed_off_at or item.claimed_at or item.created_at)
            show_result = (item.status in FINAL_STATUSES and (item.status != "FILLED" or item.side == "SELL")
                           and datetime.fromtimestamp(finished, VN_TZ).date() == datetime.now(VN_TZ).date())
            # Local automatic exits cancelled by RECHECK/replacement are audit
            # records, not working instructions. Progress was observed above;
            # keep their queue/journal evidence without piling up dead SELLs.
            if (item.side == "SELL" and item.source == "EM" and item.status == "CANCELLED"
                    and item.filled_quantity == 0 and not item.broker_order_id and not item.handed_off_at):
                show_result = False
            if (item.status.upper() not in FINAL_STATUSES or show_result
                    or retained_sell_result(item, cycles_by_id.get(item.trade_id)) or watch_visible(item, time.time())):
                local_by_mode[item.execution_mode].append(item)
        for mode, items in local_by_mode.items():
            local_by_mode[mode] = [item for item in items if (
                item.status != "FILLED" and not (item.side == "SELL" and item.filled_quantity > 0 and item.status in FINAL_STATUSES))
                or retained_sell_result(item, cycles_by_id.get(item.trade_id))]
        sell_results, pnl_loading = self._running_sell_results(local_items, cycles,
            [item for items in local_by_mode.values() for item in items])
        active_cycles: dict[tuple[str, ...], Any] = {}
        for cycle in cycles:
            if cycle.status == "OPEN":
                key = (cycle.symbol, cycle.execution_mode)
                active_cycles.setdefault(key, cycle)
                active_cycles.setdefault((*key, cycle.loan_package_id), cycle)
        for mode, tree in self.trees.items():
            tree._viking_row_hints = {}
            tree._viking_override_rows = {}
            tree._viking_sell_pnl = {}
            runtime_decisions = decisions_for_mode(
                runtime_status, mode, default_paper=getattr(self.settings, "paper_mode", True),
            )
            selected_before = tuple(tree.selection())
            yview_before = tree.yview()
            previous_order = self._running_rows(tree)
            previous_parents = {tree.parent(iid) for iid in previous_order if tree.parent(iid)}
            existing = {iid: tree.item(iid) for iid in previous_order}
            row_order: list[str] = []
            row_parents: dict[str, str] = {}
            self._running_row_actions[mode] = {}
            if tuple(tree["columns"]) != columns:
                self._configure_tree(tree, columns)
            balance, positions, broker_orders = displayed_account_snapshot(self, mode)
            from ..trading.position_book import position_rows, position_decision
            positions = position_rows(positions, cycles, mode, orders=local_items)
            params = self.settings.rule_parameters if isinstance(self.settings.rule_parameters, dict) else {}
            take_profit_pct = float(params.get("take_profit_pct", 7.0) or 7.0)
            normal_tp = float(params.get("normal_arm_pct", 7.0) or 7.0)
            close_items = [item for item in local_by_mode[mode] if item.action == "CLOSE" and item.status not in FINAL_STATUSES]
            position_ids: dict[str, int] = {}

            for index, row in enumerate(positions):
                symbol = str(row.get("symbol", row.get("instrumentId", "?")) or "?").upper()
                quantity = int(_number(row.get("openQuantity", row.get("quantity", 0))))
                if quantity <= 0:
                    continue
                sellable = int(_number(row.get("tradeQuantity", row.get("sellableQuantity", 0))))
                avg_price = account_price(row, row.get("costPrice", row.get("averagePrice", 0)))
                trade_id = str(row.get("tradeId", row.get("positionId", "")) or "")
                cycle = cycles_by_id.get(trade_id) if trade_id else None
                if cycle and (cycle.execution_mode != mode or cycle.symbol != symbol):
                    cycle = None
                    trade_id = ""
                if not cycle and not row.get("_external_position"):
                    package_id = str(row.get("loanPackageId", "") or "")
                    key = (symbol, mode, package_id) if package_id else (symbol, mode)
                    cycle = active_cycles.get(key)
                if cycle:
                    trade_id = cycle.id
                from ..trading.position_controls import position_exit_params
                params = position_exit_params(self.settings.rule_parameters, cycle)
                metrics = dict(self.rule_state.position_metrics(symbol, trade_id)) if trade_id else {}
                metrics["take_profit_done"] = bool(cycle and "TAKE_PROFIT" in cycle.exit_events)
                market_price, mark_source = position_mark(symbol, row, valuation_ticks.get(symbol), metrics, now=time.time())
                if cycle and cycle.open_quantity == quantity and cycle.avg_entry_price > 0:
                    avg_price = cycle.avg_entry_price
                cycle_modes = set(cycle.em_modes if cycle else [])
                sl_enabled = bool(cycle.sl_enabled) if cycle else False
                if not sl_enabled:
                    sl_pct = 0.0
                    sl_price = 0.0
                elif cycle and cycle.sl_mode == "PRICE" and cycle.sl_value > 0 and avg_price > 0:
                    sl_pct = (cycle.sl_value / avg_price - 1.0) * 100.0
                    sl_price = float(cycle.sl_value)
                elif cycle and cycle.sl_mode == "PERCENT" and cycle.sl_value:
                    sl_pct = -abs(float(cycle.sl_value))
                    sl_price = avg_price * (1.0 + sl_pct / 100.0) if avg_price > 0 else 0.0
                else:
                    sl_pct = float(
                        params.get("reentry_sl_pct", -2.5)
                        if cycle and cycle.is_reentry
                        else params.get("initial_sl_pct", -3.5)
                        or -3.5
                    )
                    sl_price = avg_price * (1.0 + sl_pct / 100.0) if avg_price > 0 else 0.0
                if cycle and cycle.tp_mode == "PRICE" and cycle.tp_value > 0:
                    tp_price = float(cycle.tp_value)
                    tp_pct = (cycle.tp_value / avg_price - 1.0) * 100.0 if avg_price > 0 else 0.0
                elif cycle and cycle.tp_mode == "PERCENT" and cycle.tp_value > 0:
                    tp_pct = float(cycle.tp_value)
                    tp_price = avg_price * (1.0 + tp_pct / 100.0) if avg_price > 0 else 0.0
                elif "TP" in cycle_modes:
                    tp_pct = take_profit_pct
                    tp_price = avg_price * (1.0 + tp_pct / 100.0) if avg_price > 0 else 0.0
                else:
                    tp_pct = 0.0
                    tp_price = 0.0
                gross = avg_price * quantity * 1000.0
                market_value = market_price * quantity * 1000.0
                fee_value = row.get("buyFee", row.get("fee"))
                try:
                    fee_known = fee_value is not None and math.isfinite(float(fee_value)) and float(fee_value) >= 0
                except (ValueError, TypeError, OverflowError):
                    fee_known = False
                buy_fee = float(fee_value) if fee_known else 0.0
                buy_fee_text = f"PHÍ MUA {_compact_vnd(buy_fee)}"
                if mode == "PAPER":
                    sell_rate = config.PAPER_SELL_FEE_RATE
                    sell_tax_rate = config.PAPER_SELL_TAX_RATE
                    if cycle and cycle.fees_paid > 0:
                        buy_fee_text = f"PHÍ ĐÃ GHI {_compact_vnd(cycle.fees_paid)}"
                else:
                    buy_rate = self._cached_fee_rate(symbol, "BUY")
                    sell_rate = self._cached_fee_rate(symbol, "SELL")
                    # DNSE brokerFirmSellingFeeRate is commission only. Use
                    # the same provisional tax as the reference BUY preview;
                    # actual order fees/taxes and broker break-even stay intact.
                    sell_tax_rate = config.DEFAULT_SELL_TAX_PCT / 100.0
                    if not fee_known and buy_rate is not None:
                        buy_fee = gross * buy_rate
                        buy_fee_text = f"PHÍ MUA CÒN GIỮ ~{_compact_vnd(buy_fee)}"
                    elif not fee_known:
                        buy_fee_text = "PHÍ MUA CHƯA XÁC NHẬN"
                    if cycle and cycle.fees_paid > 0:
                        buy_fee_text = f"PHÍ ĐÃ GHI {_compact_vnd(cycle.fees_paid)}"
                estimated_exit_fee = market_value * sell_rate if sell_rate is not None else None
                estimated_sell_tax = market_value * sell_tax_rate
                estimated_exit_cost = (estimated_exit_fee + estimated_sell_tax
                                       if estimated_exit_fee is not None else 0.0)
                sale_cost_hint = (
                    f"Dự kiến theo {quantity:,} CP × {_display_price(market_price)} = {market_value:,.0f}đ.\n"
                    + (f"Phí môi giới bán dự kiến {sell_rate * 100:g}%: {estimated_exit_fee:,.0f}đ.\n"
                       if estimated_exit_fee is not None else "Phí môi giới bán chưa có phí suất; chưa xác định tổng chi phí bán.\n")
                    + f"Thuế bán dự kiến {sell_tax_rate * 100:g}%: {estimated_sell_tax:,.0f}đ "
                      "(mặc định nội bộ, chưa phải thực thu).\n"
                    + (f"Tổng bán dự kiến: {estimated_exit_cost:,.0f}đ, gồm phí môi giới và thuế.\n"
                       if estimated_exit_fee is not None else "")
                )
                cost_gap = bool(mode == "REAL" and cycle and (
                    (mode, cycle.id) in pending_cost_trades or cycle.fees_paid == 0 and not fee_known))
                if cost_gap and (cycle.fees_paid > 0 or "~" not in buy_fee_text):
                    buy_fee_text = (f"PHÍ ĐÃ GHI {_compact_vnd(cycle.fees_paid)} + THIẾU PHÍ"
                                    if cycle.fees_paid > 0 else "PHÍ MUA CHƯA XÁC NHẬN")
                unrealized = (market_price - avg_price) * quantity * 1000.0
                # Value only remaining shares at the broker's full-precision
                # break-even. Never add realized PnL or deduct cycle fees again.
                break_even = position_break_even(row, mode)
                break_even_price = break_even["price"]
                pnl = ((market_price - break_even_price) * quantity * 1000.0
                       if break_even_price is not None else unrealized)
                pnl_cost_basis = "SAU PHÍ" if break_even_price is not None else "TRƯỚC PHÍ"
                pnl_wait = "CHỜ GIÁ" if market_price <= 0 or avg_price <= 0 else (
                    "CHỜ ĐỒNG BỘ KL" if cycle and cycle.open_quantity != quantity else "")
                if pnl_wait:
                    pnl = 0.0  # Neutral row styling only; never displayed as a numeric zero.
                basis = gross
                pnl_pct = pnl / basis * 100.0 if basis > 0 else 0.0
                history_verified = metrics.get("price_history_verified") is True
                history_untrusted = (metrics.get("price_history_verified") is False or (
                    "peak_profit_pct" in metrics and metrics.get("market_data_policy") != "G1_MATCH_V1"))
                extrema_text = "MAE — · MFE —\nCHỜ XÁC MINH"
                try:
                    mae_pct, mfe_pct = float(metrics["mae_pct"]), float(metrics["mfe_pct"])
                    extrema_available = history_verified and math.isfinite(mae_pct) and math.isfinite(mfe_pct)
                except (KeyError, ValueError, TypeError, OverflowError):
                    extrema_available = False
                if extrema_available:
                    if not pnl_wait:
                        current_move = (market_price / avg_price - 1) * 100
                        mae_pct, mfe_pct = min(0., mae_pct, current_move), max(0., mfe_pct, current_move)
                    mae_price, mfe_price = avg_price * (1 + mae_pct / 100), avg_price * (1 + mfe_pct / 100)
                    mae_money = _pnl_money((mae_price - avg_price) * quantity * 1000)
                    mfe_money = _pnl_money((mfe_price - avg_price) * quantity * 1000)
                    extrema_text = (f"MAE GIÁ {mae_pct:+.2f}% · {_display_price(mae_price)} · QĐ {mae_money}\n"
                                    f"MFE GIÁ {mfe_pct:+.2f}% · {_display_price(mfe_price)} · QĐ {mfe_money}")
                pending = max(0, quantity - sellable)
                row_source = str(row.get("source", "") or "").upper()
                if cycle:
                    source = {
                        "BOT": "BOT",
                        "MANUAL": "MANUAL_APP",
                        "MANUAL_VIKING": "MANUAL_APP",
                        "EXTERNAL": "EXTERNAL_DNSE",
                        "EXTERNAL_DNSE": "EXTERNAL_DNSE",
                    }.get(str(cycle.source).upper(), str(cycle.source).upper())
                    if quantity > cycle.open_quantity:
                        source += "+EXTERNAL_DNSE"
                elif row_source == "BOT":
                    source = "BOT"
                elif row_source in {"MANUAL", "MANUAL_VIKING"}:
                    source = "MANUAL_APP"
                else:
                    source = "EXTERNAL_DNSE" if mode == "REAL" else (row_source or "PAPER")
                opened = row.get("openedAt", row.get("createdAt", row.get("time", "")))
                if not opened and cycle:
                    opened = cycle.opened_at
                broker_position = row.get("id", row.get("positionId", row.get("loanPackageId", "")))
                position_key = f"POSITION:{mode}:{trade_id or symbol}:{broker_position}"
                occurrence = position_ids.get(position_key, 0)
                position_ids[position_key] = occurrence + 1
                iid = position_key if not occurrence else f"{position_key}:ROW{occurrence}"
                normal_enabled = "NORMAL" in cycle_modes
                indicator_enabled = "IND_EXIT" in cycle_modes
                decision = position_decision(runtime_decisions.get(symbol), trade_id) or {}
                if (not decision_is_fresh(decision, symbol, mode)
                        or ((decision.get("details") or {}).get("trade_id")
                            and (decision.get("details") or {})["trade_id"] != trade_id)):
                    decision = {}
                decision_details = decision.get("details") if isinstance(decision.get("details"), dict) else {}
                repeat_effective = bool(
                    params.get("normal_repeat_enabled", False)
                    and float(params.get("normal_sell_pct", 100.0) or 100.0) < 100.0
                )
                normal_state = (
                    "OFF" if not normal_enabled else
                    "DONE" if metrics.get("normal_protection_done") and not repeat_effective else
                    str(decision_details.get("normal_state", "WAIT") or "WAIT").upper()
                )
                from ..rules.protection import policy_for_stage
                protect_mode = policy_for_stage(params, str(decision_details.get("protection_stage", "ARM")))
                if cycle and (not cycle.auto_sell_enabled or not cycle.bot_trade_enabled):
                    protect_mode = "ALERT"
                if (cycle and ((str(decision_details.get("protection_stage", "ARM")) == "ARM" and
                                params.get("normal_arm_enabled") is False) or
                               (str(decision_details.get("protection_stage", "ARM")) == "DYN" and
                                params.get("normal_dynamic_enabled") is False))):
                    protect_mode = "OFF"
                protect_price = decision_details.get("normal_trigger_price")
                linked_sells = [item for item in close_items if trade_id and item.trade_id == trade_id and item.symbol == symbol
                                and (not item.loan_package_id or item.loan_package_id == str(
                                    row.get("loanPackageId", cycle.loan_package_id if cycle else "")))]
                pending_close = next(iter(linked_sells), None)
                cancellable_sells = [item for item in linked_sells if item.status in LOCALLY_CONTROLLABLE_STATUSES
                    or mode == "REAL" and item.broker_order_id and item.status in {"WORKING", "PARTIAL"}]
                if pending_close:
                    pending_event = str(pending_close.reason or "").upper()
                    if (
                        pending_close.status.upper() == "WAITING_SETTLEMENT"
                        and pending_event in {"NORMAL_PROTECTION", "DYNAMIC_PROTECTION", "PRICE_PROTECTION"}
                    ):
                        normal_state = "T+2"
                paused = bool(cycle and (not cycle.auto_sell_enabled or not cycle.bot_trade_enabled))
                if pending_close and pending_close.status.upper() == "WAITING_SETTLEMENT":
                    row_tag = "position_waiting"
                elif pending_close:
                    row_tag = "position_closing"
                elif pending:
                    row_tag = "position_waiting"
                elif pnl > 0:
                    row_tag = "position_profit"
                elif pnl < 0:
                    row_tag = "position_loss"
                else:
                    row_tag = "position_flat"
                pnl_icon = "▲" if pnl > 0 else "▼" if pnl < 0 else "•"
                pnl_caption = (f"PnL {pnl_wait}" if pnl_wait else
                               f"PnL GIỮ {pnl_icon}{_pnl_money(pnl)} ({pnl_pct:+.2f}%) · {pnl_cost_basis}")
                risk_pct = abs(sl_pct) if sl_pct else 0.0
                reward_pct = tp_pct if tp_price > 0 else 0.0
                rr_text = (
                    f"R {risk_pct:.2f}% · E {reward_pct:.2f}% · 1:{reward_pct / risk_pct:.2f}"
                    if risk_pct > 0 and reward_pct > 0
                    else (f"R -- · E {reward_pct:.2f}%" if not sl_enabled else f"R {risk_pct:.2f}% · E --")
                )
                sl_text = (
                    f"SL {sl_pct:+g}% {_trade_money((sl_price - avg_price) * quantity * 1000)} @ {_display_price(sl_price)}"
                    if sl_enabled else "SL OFF"
                )
                from ..rules.protection import sale_quantity
                tp_sell_pct = float(params.get("take_profit_sell_pct", 100))
                tp_quantity = sale_quantity(quantity, cycle.entry_quantity if cycle else quantity,
                                            tp_sell_pct / 100, "ORIGINAL")
                target_lines = [sl_text,
                    ("TP ĐÃ BÁN · 1 LƯỢT" if metrics["take_profit_done"] else
                     f"TP +{tp_pct:g}% +{_trade_money((tp_price - avg_price) * tp_quantity * 1000)} @ {_display_price(tp_price)}"
                     if tp_price > 0 else "TP OFF")]
                activation_text = ""
                if normal_enabled:
                    from .protect_preview import dynamic_start_preview
                    activation = dynamic_start_preview(avg_price, params, decision_details)
                    arm_enabled = params.get("normal_arm_enabled", True)
                    arm_text = _display_price(avg_price * (1 + _number(params.get("normal_arm_pct", 7)) / 100)) if arm_enabled else "OFF"
                    start_price = activation["start"]
                    start_target = (_display_price(start_price) if start_price > 0 else "CHỜ ATR") if activation["start_enabled"] else "CÓ LÃI"
                    if activation["state"] == "OFF":
                        start_target = "OFF"
                    activation_text = f"ARM {arm_text} · START {start_target}"
                    stage = str(decision_details.get("protection_stage", "ARM"))
                    floor = _number(protect_price)
                    floor_text = (_display_price(floor) if floor > 0 else "CHỜ DỮ LIỆU") if not history_untrusted else "CHỜ XÁC MINH"
                    if decision:
                        target_lines.append(f"PROTECT {stage} {floor_text} · {protect_mode}")
                    else:
                        policies = []
                        for branch, switch in (("ARM", "normal_arm_enabled"), ("DYN", "normal_dynamic_enabled")):
                            policy = policy_for_stage(params, branch) if params.get(switch, True) else "OFF"
                            if policy != "OFF" and cycle and (not cycle.auto_sell_enabled or not cycle.bot_trade_enabled):
                                policy = "ALERT"
                            policies.append(f"{branch} {policy}")
                        target_lines.append("PROTECT CHỜ · " + " · ".join(policies))
                from ..trading.position_controls import position_override_items, position_bot_cell
                override_items = position_override_items(self.settings, cycle)
                if override_items:
                    tree._viking_override_rows[iid] = override_items
                from .position_status import position_status
                status_text, status_hint = position_status(
                    symbol=symbol, mode=mode, quantity=quantity, sellable=sellable,
                    settle=row.get("settleDate"), price=market_price, entry=avg_price,
                    break_even=break_even,
                    sl_enabled=sl_enabled, sl_price=sl_price, tp_price=tp_price, tp_pct=tp_pct,
                    params=params, decision=decision, normal_enabled=normal_enabled,
                    indicator_enabled=indicator_enabled, paused=paused, protect_mode=protect_mode,
                    normal_state=normal_state, history_untrusted=history_untrusted, pending_close=pending_close, metrics=metrics,
                    cycle=cycle, working_dates=runtime_status.get("working_dates"),
                    holidays=getattr(self.settings, "trading_holidays", ()),
                )
                if row.get("_broker_shortfall"):
                    status_text = "\n".join(["CHỜ ĐỐI SOÁT CỔ · KHÔNG GỬI SELL", *status_text.splitlines()[1:]])
                    status_hint = "Snapshot broker thiếu tổng cổ đã khớp; giữ từng vị thế trong sổ, chờ đối soát.\n" + status_hint
                self._update_running_row(
                    tree, existing, row_order, iid=iid, tags=(row_tag,),
                    values=(
                        f"#{(trade_id or str(row.get('positionId', index)))[:12]}",
                        self._row_time(opened),
                        _order_caption(mode, source, "BUY", symbol, quantity, _display_price(avg_price), self._row_time(opened), notional=gross,
                                       entry_quantity=cycle.entry_quantity if cycle and cycle.open_quantity == quantity and cycle.entry_quantity >= quantity else None)
                        + (f"\nMUA {cycle.entry_quantity:,} · BÁN {cycle.sold_quantity:,} · CHỜ "
                           f"{sum(item.remaining_quantity for item in linked_sells):,} CP ({len(linked_sells)} lệnh)"
                           if linked_sells and cycle else f"\n{activation_text}" if activation_text else ""),
                        "\n".join(target_lines),
                        f"{buy_fee_text.replace('PHÍ MUA', 'MUA').replace('PHÍ ĐÃ GHI', 'ĐÃ GHI')}\nBÁN DỰ KIẾN "
                        + (f"~{_trade_money(estimated_exit_cost)}" if mode == "PAPER" or sell_rate is not None else "THIẾU PHÍ SUẤT")
                        + ("\nTHIẾU PHÍ THỰC THU" if cost_gap else ""),
                        rr_text,
                        f"{pnl_caption}\n{extrema_text}",
                        status_text,
                        position_bot_cell(self.settings, cycle),
                        "X" if override_items else "—",
                    ),
                )
                evidence = metrics.get("price_history_evidence") or {}
                since = evidence.get("started_at") if evidence.get("coverage") == "FROM_RESTART" else None
                period = f"Đo lại từ {self._row_time(since)}" if since else "Theo dõi từ khi mua"
                if evidence.get("coverage") == "HISTORICAL_SESSIONS":
                    period = (f"Đã tải {evidence.get('loaded_sessions')}/{evidence.get('requested_sessions')} phiên · "
                              f"từ {self._row_time(evidence.get('started_at'))} đến {self._row_time(evidence.get('ended_at'))}; "
                              "tiếp tục theo dõi giá mới")
                    if evidence.get("entry_minute_omitted"):
                        period += " (bỏ nến phút chứa lúc mua)"
                    if evidence.get("pending_sessions"):
                        period += f" · Chờ nến {', '.join(evidence['pending_sessions'])}; tự tải bổ sung"
                    if cycle and _number(evidence.get("started_at")) > cycle.opened_at:
                        period += " · Khoảng đã tải bắt đầu sau lúc mua; chưa đại diện toàn bộ thời gian giữ"
                if pnl_wait:
                    pnl_breakdown = (f"Sổ khớp còn {cycle.open_quantity:,} CP; DNSE {quantity:,} CP.\n"
                                     if cycle and cycle.open_quantity != quantity else "")
                    pnl_breakdown += f"{pnl_wait}; chờ dữ liệu hợp lệ, không coi là hòa vốn.\n"
                else:
                    pnl_breakdown = (
                        f"Đang giữ trước phí: ({_display_price(market_price)} − {_display_price(avg_price)}) × {quantity:,} CP = {_pnl_money(unrealized)}\n"
                    )
                    if break_even_price is not None:
                        precise_break_even = f"{break_even_price * 1000:,.8f}".rstrip("0").rstrip(".")
                        pnl_breakdown += (
                            f"Giá hòa vốn {break_even['source']} dùng tính toán: {precise_break_even}đ/CP (giữ phần lẻ API).\n"
                            f"PnL theo hòa vốn: ({_display_price(market_price)} − {precise_break_even}) × {quantity:,} CP = {_pnl_money(pnl)}\n"
                            f"Chênh do cơ sở chi phí trong giá hòa vốn: {_pnl_money(unrealized - pnl)}.\n"
                            "SAU PHÍ gồm chi phí bán dự kiến trong giá hòa vốn; không phải toàn bộ phí đã thu. Không trừ phí lần nữa.\n"
                        )
                    else:
                        pnl_breakdown += "Chưa có giá hòa vốn hợp lệ; chỉ hiện trước phí/thuế, chưa phải PnL sau phí DNSE.\n"
                    pnl_breakdown += (f"Vốn phần còn giữ {basis:,.0f}đ; PnL / vốn còn giữ = {pnl_pct:+.2f}%.\n"
                                      "% do app tính trên vốn còn giữ, không phải tỷ lệ DNSE trả về.\n")
                target_capital_hint = f"Vốn phần còn giữ {gross:,.0f}đ; SL {sl_pct:+g}% × vốn này.\n"
                if sl_enabled:
                    target_capital_hint += f"Lỗ tại SL: {abs((sl_price - avg_price) * quantity * 1000):,.0f}đ trước phí.\n"
                tree._viking_row_hints[iid] = {
                    "Ticket": f"Vị thế #{trade_id}\nChuột phải → Mở bảng: sửa TP/SL, ARM/DYNAMIC/E hoặc đo lại MAE/MFE.",
                    "Order": f"{mode} · {source} · {symbol}\nMở {self._row_time(opened)}\nGiá vốn {_display_price(avg_price)} · Còn {quantity:,} CP"
                             + f"\nTiền mua phần còn giữ: {gross:,.0f}đ, chưa gồm phí."
                             + (f"\n{activation_text}" if activation_text else "")
                             + (f"\nĐã mua {cycle.entry_quantity:,} CP · Bán khớp {cycle.sold_quantity:,} CP" if cycle else ""),
                    "Targets": f"Còn {quantity:,} CP · Lãi/lỗ tại SL/TP trước phí và trượt giá.\n"
                               + target_capital_hint +
                               f"TP bán {tp_sell_pct:g}% GỐC · {tp_quantity:,} CP · 1 lượt/trade.\n" +
                               f"SL {_display_price(sl_price)} ({sl_pct:+g}%) · TP {_display_price(tp_price)} ({tp_pct:+g}%)\n"
                               "ARM/START bật theo dõi (xem cột Lệnh); PROTECT là mốc giá lùi để xét bán.\n"
                               + (f"{activation_text}\n" if activation_text else "") + "\n".join(target_lines[2:]),
                    "CostInfo": "Phí đã ghi theo sổ giao dịch; ~ là ước tính, CHỜ DNSE là chưa có dữ liệu.\n"
                                "ĐÃ GHI là tổng chi phí đã ghi của cả lượt, gồm phần đã bán; không phải riêng phí mua cổ còn giữ.\n"
                                f"MUA CÒN GIỮ ~ quy đổi phí mua theo {quantity:,} CP còn giữ; không phải phí mua toàn bộ ban đầu.\n"
                                "Phí bán dự kiến áp dụng số cổ còn giữ, không phải phí của phần đã bán.\n"
                                + sale_cost_hint +
                                "PnL theo giá hòa vốn đã gồm cơ sở chi phí broker cung cấp; không trừ thêm ĐÃ GHI hoặc BÁN DỰ KIẾN. Thiếu hòa vốn thì chỉ hiện trước phí.\n"
                                + ("Phí/thuế thực tế còn thiếu; chờ DNSE xác nhận." if cost_gap else ""),
                    "Bot": "Quyền tự động của vị thế. BOT chung OFF chặn cả BUY và SELL tự động; ON vẫn cần đúng cấu hình vị thế.",
                    "PnL_MAE_MFE": "PnL chỉ tính phần cổ đang giữ; có giá hòa vốn thì quy đổi sau phí theo giá đó.\n"
                                    "Phần đã bán xem PNL CHỐT trong LỊCH SỬ.\n"
                                    + f"{pnl_caption} · Giá {_display_price(market_price)} ({mark_source}).\n"
                                    + quote_time_hint(valuation_ticks.get(symbol)) + "\n"
                                    + pnl_breakdown +
                                    f"MAE/MFE theo giá vốn {_display_price(avg_price)}. {period}.\n"
                                    "MAE/MFE GIÁ đo biến động giá so với giá vốn trong khoảng đã theo dõi; không phải PnL toàn lượt.\n"
                                    + (f"Đáy {_display_price(mae_price)} · Đỉnh {_display_price(mfe_price)}\n"
                                       f"QĐ theo {quantity:,} CP đang giữ: đáy {mae_money}, "
                                       f"đỉnh {mfe_money} trước phí; không phải tiền MAE/MFE lịch sử.\n"
                                       if extrema_available else "")
                                    + (extrema_text if extrema_available else
                                       "Lịch sử cũ chưa xác minh; không dùng cho PROTECT. Mở bảng vị thế để đo lại từ giá G1."),
                    "Status": status_hint,
                    "Override": "Cấu hình riêng của vị thế:\n" + "\n".join(override_items) +
                                "\nTP/SL AUTO hoặc chế độ Theo RULE để bỏ ghi đè."
                                if override_items else "BOT vị thế: Bật, tuân theo BOT chung và RULE.\nKhông có cấu hình riêng. X = ghi đè; chuột phải → Mở bảng để chỉnh."
                                if cycle else "Chưa quản lý vị thế này; chuột phải → Mở bảng để cấu hình.",
                }
                self._running_row_actions[mode][iid] = {
                    "kind": "position", "mode": mode, "symbol": symbol,
                    "trade_id": trade_id, "position": row,
                    "loan_package_id": str(row.get("loanPackageId", cycle.loan_package_id if cycle else "") or ""),
                    "local_id": pending_close.id if pending_close else "",
                    "pending_local_ids": [item.id for item in cancellable_sells],
                    "broker_order_id": pending_close.broker_order_id if pending_close else "",
                    "cancellable": bool(cancellable_sells),
                }

            # Include close requests merged into a position row as well.
            local_broker_ids = {value for item in local_by_mode[mode]
                                if not watch_visible(item, time.time()) or submitted_day(item) == datetime.now(VN_TZ).date().isoformat()
                                for value in [item.broker_order_id, *item.broker_order_ids] if value}
            for item in reversed(local_by_mode[mode]):
                passive_watch = watch_visible(item, time.time())
                if not passive_watch or submitted_day(item) == datetime.now(VN_TZ).date().isoformat():
                    if item.broker_order_id:
                        local_broker_ids.add(item.broker_order_id)
                    local_broker_ids.update(item.broker_order_ids)
                price_text = _display_price(item.limit_price) if item.limit_price > 0 else item.order_type
                reference = None
                if passive_watch:
                    from .buy_watch_preview import reference_cells
                    reference = reference_cells(item, self.settings.rule_parameters, self._cached_fee_rate)
                    price_text = reference["price_text"]
                gross = item.limit_price * item.quantity * 1000.0 if item.limit_price > 0 else 0.0
                cycle = cycles_by_id.get(item.trade_id) if item.trade_id else None
                from ..trading.position_controls import position_override_items, position_bot_cell
                override_items = position_override_items(self.settings, cycle or item) if cycle or item.action == "OPEN" else []
                display_source = {
                    "MANUAL": "MANUAL_APP",
                    "MANUAL_VIKING": "MANUAL_APP",
                    "EXTERNAL": "EXTERNAL_DNSE",
                    "EXTERNAL_DNSE": "EXTERNAL_DNSE",
                }.get(str(item.source).upper(), str(item.source).upper())
                item_modes = set(cycle.em_modes if cycle else item.em_modes)
                item_take_profit = "TP" in item_modes or (item.tp_mode in {"PRICE", "PERCENT"} and item.tp_value > 0)
                item_normal = "NORMAL" in item_modes
                item_indicator = "IND_EXIT" in item_modes
                item_sl_enabled = bool(cycle.sl_enabled) if cycle else bool(item.sl_enabled)
                if not item_sl_enabled:
                    item_sl_label = "OFF"
                elif item.sl_mode == "PRICE" and item.sl_value > 0:
                    item_sl_label = _display_price(item.sl_value)
                elif item.sl_mode == "PERCENT" and item.sl_value:
                    item_sl_label = f"{-abs(item.sl_value):+g}%"
                else:
                    item_sl_label = f"{float(params.get('initial_sl_pct', -3.5) or -3.5):+g}%"
                if item.tp_mode == "PRICE" and item.tp_value > 0:
                    item_tp_label = _display_price(item.tp_value)
                elif item.tp_mode == "PERCENT" and item.tp_value > 0:
                    item_tp_label = f"+{item.tp_value:g}%"
                elif item_take_profit:
                    item_tp_label = f"+{take_profit_pct:g}%"
                else:
                    item_tp_label = "--"
                target_text = (
                    "ĐÓNG VỊ THẾ" if item.action == "CLOSE"
                    else f"SL {item_sl_label}   ·   TP {item_tp_label}"
                )
                em_text = (
                    f"TP {item_tp_label if item_take_profit else 'OFF'}"
                    f"   ·   PROTECT {'+' + format(normal_tp, 'g') + '%' if item_normal else 'OFF'}"
                    f"   ·   E {'ON' if item_indicator else 'OFF'}"
                    if item.action == "OPEN" else "--"
                )
                status_upper = item.status.upper()
                remaining_label = f"CÒN {item.remaining_quantity}"
                if status_upper in {"WORKING", "PARTIAL"}:
                    remaining_label += " CHỜ KHỚP"
                elif status_upper == "WAITING_SETTLEMENT":
                    remaining_label += " CHỜ CỔ VỀ ĐỂ BÁN"
                elif status_upper == "WAITING_REMAINDER":
                    remaining_label += " MUA NỐT PHIÊN KẾ TIẾP"
                elif status_upper in FINAL_STATUSES:
                    remaining_label += " · YÊU CẦU ĐÃ KẾT THÚC"
                is_working = status_upper in {"WORKING", "PARTIAL", "UNKNOWN", "CANCEL_PENDING", "REPLACE_PENDING"}
                cancellable = dismissible_buy_result(item) or status_upper in LOCALLY_CONTROLLABLE_STATUSES or (
                    mode == "REAL" and bool(item.broker_order_id) and is_working
                )
                if status_upper == "WAITING_REMAINDER":
                    cancellable = True
                editable = status_upper in LOCALLY_CONTROLLABLE_STATUSES or (
                    mode == "REAL" and bool(item.broker_order_id) and item.order_type == "LO" and is_working
                )
                if status_upper in {"CANCEL_PENDING", "REPLACE_PENDING", "UNKNOWN"}:
                    editable = cancellable = False
                iid = f"LOCAL:{item.id}"
                tag = (
                    "filled_order" if status_upper == "FILLED" else
                    "settlement_order" if status_upper == "WAITING_SETTLEMENT" else
                    "partial_order" if status_upper == "PARTIAL" else
                    "sending_order" if status_upper == "SENDING" else
                    "error_order" if status_upper == "UNKNOWN" else
                    "dnse_order" if is_working else
                    "pending_order"
                )
                status_label = {
                    "PENDING": "[CACHE] CHỜ GỬI",
                    "WAITING_TOKEN": "[CACHE] CHỜ TOKEN",
                    "WAITING_SETTLEMENT": "[T+2] CHỜ CỔ VỀ",
                    "WAITING_REMAINDER": "MUA NỐT PHẦN DƯ · CHỜ PHIÊN KẾ TIẾP",
                    "CANCELLED": "ĐÃ HỦY", "EXPIRED": "HẾT HIỆU LỰC",
                    "REJECTED": "BỊ TỪ CHỐI", "FAILED": "THẤT BẠI",
                    "PAUSED": "[CACHE] TẠM DỪNG",
                    "SENDING": "[DNSE] ĐANG GỬI",
                    "WORKING": "[DNSE] CHỜ KHỚP",
                    "PARTIAL": "[DNSE] KHỚP MỘT PHẦN",
                    "FILLED": "✓ ĐÃ KHỚP ĐỦ",
                    "UNKNOWN": "[DNSE] CHƯA RÕ TRẠNG THÁI",
                    "CANCEL_PENDING": "[DNSE] CHỜ XÁC NHẬN HỦY",
                    "REPLACE_PENDING": "[DNSE] CHỜ XÁC NHẬN SỬA",
                }.get(status_upper, f"[{status_upper}]")
                if mode == "PAPER":
                    status_label = status_label.replace("[DNSE]", "[PAPER]")
                if item.side == "BUY" and item.source == "BOT" and status_upper != "WAITING_REMAINDER":
                    status_label = ("MUA NỐT PHẦN DƯ" if item.details.get("buy_remainder") else "MUA MỚI") + " · " + status_label
                if item.side == "BUY" and item.details.get("parent_exit_order_id"):
                    status_label = "BUY DƯ · LƯỢT MẸ ĐANG THOÁT · " + status_label
                    remaining_label += " · KHÓA MUA NỐT"
                watch = item.details.get("buy_watch") or {}
                if passive_watch:
                    tag = "reference_armed_order" if watch.get("armed_order_id") else "reference_order"
                    status_label = "LƯU THAM KHẢO · " + status_label
                    remaining_label = (f"ĐÃ BẬT MUA TAY #{watch['armed_order_id'][:8]}" if watch.get("armed_order_id")
                                       else ("CHƯA BẬT MUA" if watch.get("session_date") else "CHỜ LỊCH · CHƯA BẬT MUA"))
                elif item.details.get("operator_armed_buy"):
                    if status_upper in {"PENDING", "WAITING_TOKEN"}:
                        tag = "armed_order"
                    status_label = "MUA BẬT TAY · " + status_label
                caption = _order_caption(mode, display_source, item.side, item.symbol, item.quantity, price_text, self._row_time(item.created_at))
                if item.side == "SELL":
                    from ..connections.telegram import SignalTelegramService
                    caption += "\n" + status_label.replace("[CACHE] ", "").replace("[T+2] ", "")
                    reason_label = SignalTelegramService._exit_reason(item.reason)
                    target_text = reason_label or target_text
                    from ..services.sell_display import sell_request_lines
                    sell_lines = sell_request_lines(item)
                    actual = next((line.split(" · ", 1)[0] for line in sell_lines if line.startswith("THỰC ")), "")
                    if actual:
                        caption += " · " + actual
                    target_text += "\n" + "\n".join(sell_lines[:1])
                    if status_upper not in FINAL_STATUSES and item.source == "EM":
                        levels = [line for line in sell_lines if line.startswith(("MỐC ", "LẶP:"))]
                        target_text += "\n" + (" · ".join(levels) or
                            ("RECHECK: kiểm tra lại trước gửi" if item.sell_wait_policy == "RECHECK" else "KEEP: giữ yêu cầu bán"))
                order_hint = (f"{mode} · {display_source} · {item.side} {item.symbol}\n"
                              f"Tạo {self._row_time(item.created_at)} · KL {item.quantity:,} @ {price_text}")
                if passive_watch:
                    context = caption.split("\n", 1)[1]
                    caption = f"{item.side} {item.symbol} · {price_text}\nKL {item.quantity:,} · {context}"
                    caption += "\n✓ ĐÃ TẠO LỆNH TAY" if watch.get("armed_order_id") else "\n○ THAM KHẢO · CHƯA BẬT MUA"
                    order_hint += "\n" + reference["basis_hint"] + "\n" + reference["passive_hint"]
                    order_hint += "\nChuột phải → Giá LO giả định… để chỉnh mốc tính."
                    order_hint += (f"\nĐã tạo lệnh mua tay #{watch['armed_order_id'][:8]}; xem trạng thái ở dòng MUA TAY."
                                   if watch.get("armed_order_id") else
                                   "\nChuột phải → Bật mua… → chọn LO/KL → BẬT MUA TAY mới xác nhận.")
                elif item.details.get("operator_armed_buy"):
                    caption += "\n" + status_label.replace("MUA BẬT TAY", "MUA TAY").replace("[CACHE] ", "").replace("[DNSE] ", "").replace("[PAPER] ", "")
                    session_date = item.details["operator_armed_buy"].get("session_date", "")
                    order_hint += (f"\nMua tay LO · phiên {session_date}; không cần tín hiệu BUY mới, MUA AUTO OFF vẫn được mua.\n"
                                   "Khớp quản lý SL/TP/Protect theo cấu hình. Khớp 0: hết phiên thì hết hiệu lực.")
                estimated_fee = (
                    self._preview_buy_fee(gross, item.symbol, mode)
                    if item.side == "BUY" else None
                )
                fee_text = _compact_vnd(estimated_fee) if estimated_fee is not None else "--"
                cost_text = f"FEE {fee_text}" if gross > 0 else "CHƯA KHỚP" if not item.filled_quantity else "PHÍ: CHỜ"
                progress_text = f"-- · -- · -- · Khớp {item.filled_quantity}/{item.quantity}"
                if item.side == "SELL":
                    from ..services.position_notifications import order_fill_price
                    from ..services.sell_display import sell_fill_costs
                    notional = None
                    if status_upper == "UNKNOWN":
                        fill_text = f"KHỚP ≥{item.filled_quantity:,} CP · CHỜ ĐỐI SOÁT" if item.filled_quantity else "KHỚP: CHỜ ĐỐI SOÁT"
                    else:
                        fill_text = f"KHỚP {item.filled_quantity:,}/{item.quantity:,} CP"
                    if item.filled_quantity:
                        fill_price = order_fill_price(item)
                        realized = sell_results.get((mode, item.id))
                        if fill_price is None and realized:
                            fill_price = realized["fill_price"]
                        fill_text += f" @{_display_price(fill_price)}" if fill_price is not None else " · GIÁ CHỜ ĐỐI SOÁT"
                        fee, tax = sell_fill_costs(item)
                        if realized:
                            fee = realized["fee"] if realized["fee"] is not None else fee
                            tax = realized["tax"] if realized["tax"] is not None else tax
                        sell_rate = self._cached_fee_rate(item.symbol, "SELL")
                        if sell_rate is None:
                            sell_rate = config.PAPER_SELL_FEE_RATE if mode == "PAPER" else config.DEFAULT_SELL_FEE_PCT / 100
                        tax_rate = config.PAPER_SELL_TAX_RATE if mode == "PAPER" else config.DEFAULT_SELL_TAX_PCT / 100
                        notional = item.filled_quantity * fill_price * 1000 if fill_price is not None else None
                        if notional is not None and math.isfinite(notional) and notional > 0:
                            _, rest = caption.split("\n", 1)
                            caption = (f"SELL {item.symbol} · KL {item.quantity:,} · KHỚP "
                                       + _compact_vnd(notional).replace(" tr", "tr") + "\n" + rest)
                        def cost_part(amount, rate):
                            return _compact_vnd(amount) if amount is not None else (
                                "~" + _compact_vnd(notional * rate) if notional is not None else "CHỜ GIÁ KHỚP")
                        cost_text = f"PHÍ {cost_part(fee, sell_rate)}\nTHUẾ {cost_part(tax, tax_rate)}"
                        if fee is None or tax is None:
                            cost_text += "\n" + ("CHỜ XÁC NHẬN" if notional is not None else "CHƯA ĐỦ DỮ LIỆU")
                        from .sell_pnl import sell_pnl_text
                        pnl_text = sell_pnl_text(realized, waiting=pnl_loading)
                        if realized:
                            amount = realized["gross"] if realized["pending"] else realized["pnl"]
                            if amount is not None:
                                tree._viking_sell_pnl[iid] = amount
                    elif status_upper == "UNKNOWN":
                        cost_text, pnl_text = "PHÍ/THUẾ: CHỜ ĐỐI SOÁT", "PnL CHỐT: CHỜ ĐỐI SOÁT"
                    else:
                        cost_text = "PHÍ/THUẾ: CHƯA KHỚP"
                        pnl_text = "PnL CHỐT: CHƯA PHÁT SINH"
                    progress_text = f"{pnl_text}\n{fill_text}"
                    money_hint = (f"TIỀN BÁN KHỚP: {notional:,.0f}đ · CHƯA TRỪ PHÍ/THUẾ"
                                  if notional is not None and math.isfinite(notional) and notional > 0 else
                                  "TIỀN BÁN: CHỜ GIÁ KHỚP" if item.filled_quantity else
                                  "TIỀN BÁN: CHỜ ĐỐI SOÁT" if status_upper == "UNKNOWN" else "TIỀN BÁN: CHƯA KHỚP")
                    context, created = order_hint.split("\n", 1)
                    order_hint = f"{context}\n{fill_text}\n{money_hint}\n{created}"
                    if item.filled_quantity and realized and realized["pending"]:
                        progress_text += "\nSAU PHÍ: CHỜ XÁC NHẬN"
                    if status_upper not in FINAL_STATUSES and item.expires_at:
                        order_hint += f"\nHạn yêu cầu {self._row_time(item.expires_at)}; không phải trạng thái khớp."
                if passive_watch:
                    cost_text = reference["cost"]
                    target_text = reference["targets"]
                risk_text = item_sl_label
                reward_text = item_tp_label
                full_status = (
                    f"{status_label} · Khớp {item.filled_quantity}/{item.quantity}\n"
                    f"{remaining_label}" + (f" · {em_text}" if item.action == "OPEN" else "")
                    + f"\n{item.result or (reason_label if item.side == 'SELL' else item.reason) or 'ĐANG CHỜ'}")
                display_status = full_status
                if passive_watch:
                    result_label = "ĐÃ HỦY" if status_upper == "CANCELLED" else "HẾT HIỆU LỰC"
                    display_status = (f"LƯU THAM KHẢO · {result_label} · Khớp 0/{item.quantity}\n"
                                      f"{remaining_label}\nLƯU ĐẾN {reference['expiry']}")
                    if reference["hits"]:
                        display_status += " · GIẢ ĐỊNH " + reference["hits"]
                self._update_running_row(
                    tree, existing, row_order, iid=iid, tags=(tag,),
                    values=(
                        f"[CACHE] {item.id[:8]}",
                        self._row_time(item.created_at),
                        caption,
                        target_text,
                        cost_text,
                        reference["rr"] if reference else f"R {risk_text} · E {reward_text}" if item.action == "OPEN" else "R/E: xem vị thế",
                        reference["pnl"] if reference else progress_text,
                        display_status,
                        "Chưa bật mua" if passive_watch and not watch.get("armed_order_id") else
                        "Đã bật tay" if passive_watch else
                        position_bot_cell(self.settings, cycle) if cycle else "Bật" if item.source in {"BOT", "EM"} else "—",
                        "X" if override_items else "—",
                    ),
                )
                tree._viking_row_hints[iid] = {
                    "Order": order_hint,
                    "Override": "\n".join(override_items) if override_items else "Không có cấu hình riêng.",
                }
                if item.side == "BUY" and not passive_watch:
                    fee_hint = (cost_text + "\nPhí dự kiến theo giá/khối lượng đặt, chưa phải phí thực thu."
                                if gross > 0 else cost_text + "\nChưa có giá khớp để tính phí mua.")
                    if dismissible_buy_result(item):
                        fee_hint += ("\nBản ghi hiện đến hết ngày kết thúc. Chọn HỦY LỆNH CHỜ để bỏ ngay khỏi bảng; lịch sử vẫn giữ.")
                    if item.expires_at:
                        fee_hint += f"\nHạn gửi yêu cầu {self._row_time(item.expires_at)}; không phải hạn lưu bản ghi."
                    tree._viking_row_hints[iid]["CostInfo"] = fee_hint
                if item.side == "SELL":
                    tree._viking_row_hints[iid].update(
                        Order=order_hint + "\n" + status_label + "\n" + "\n".join(sell_lines),
                        Targets=reason_label + "\n" + "\n".join(sell_lines), Status=full_status,
                        CostInfo=cost_text + "\n~: ước tính trên giá/khối lượng khớp, phí suất cache (thiếu thì mặc định mô phỏng) và thuế suất mặc định; không ghi vào sổ/NAV.",
                        PnL_MAE_MFE=progress_text + "\n" + (realized["detail"] if item.filled_quantity and realized else
                            "Chưa đủ nhật ký khớp/giá vốn để tính PnL lệnh này; không dùng giá thị trường thay thế.")
                            + "\nTỷ lệ PnL tính trên giá vốn của số cổ đã bán.")
                if passive_watch:
                    tree._viking_row_hints[iid]["Status"] = "\n".join(filter(None, (
                        display_status, reference["passive_hint"],
                        f"Kết quả lệnh gốc: {item.result or item.reason}" if item.result or item.reason else "",
                        "Xem lệnh mua tay riêng để biết tiến độ khớp." if watch.get("armed_order_id") else
                        "Chuột phải → Bật mua… → chọn LO/KL → xác nhận mua tay.",
                    )))
                    tree._viking_row_hints[iid].update(reference["column_hints"])
                if override_items:
                    tree._viking_override_rows[iid] = override_items
                self._running_row_actions[mode][iid] = {
                    "kind": "local", "mode": mode, "symbol": item.symbol,
                    "trade_id": item.trade_id, "created_at": item.created_at,
                    "local_id": item.id, "broker_order_id": "" if status_upper == "WAITING_REMAINDER" else item.broker_order_id,
                    "order_type": item.order_type, "quantity": item.quantity,
                    "price": item.limit_price, "editable": editable, "cancellable": cancellable,
                    "pausable": status_upper in CLAIMABLE_STATUSES,
                    "resumable": status_upper == "PAUSED",
                    "status": status_upper, "source": item.source, "side": item.side,
                    "result": item.result, "reason": item.reason,
                    "expires_at": item.expires_at,
                    "buy_watch": passive_watch,
                    "armable": watch_armable(item, time.time()) and not any(
                        other.symbol == item.symbol and other.execution_mode == mode and other.status not in FINAL_STATUSES
                        for other in local_items) and not any(
                        candidate.symbol == item.symbol and candidate.execution_mode == mode and candidate.status == "OPEN"
                        and candidate.open_quantity > 0 for candidate in cycles),
                }
                parent = self._running_position_parent(self._running_row_actions[mode], item)
                if parent:
                    row_parents[iid] = parent

            for index, row in enumerate(reversed(broker_orders)):
                order_id = str(row.get("orderId", row.get("id", "")) or "")
                if order_id and order_id in local_broker_ids:
                    continue
                status = str(row.get("orderStatus", row.get("status", "")) or "").upper()
                compact = status.replace("_", "").replace(" ", "")
                partial = "PART" in compact
                pending_ack = {
                    "PENDINGCANCEL": "CHỜ XÁC NHẬN HỦY", "CANCELPENDING": "CHỜ XÁC NHẬN HỦY",
                    "PENDINGREPLACE": "CHỜ XÁC NHẬN SỬA", "REPLACEPENDING": "CHỜ XÁC NHẬN SỬA",
                    "UNKNOWN": "CHƯA RÕ TRẠNG THÁI",
                }.get(compact, "")
                if not pending_ack and not partial and any(token in compact for token in ("FILLED", "MATCHED", "CANCEL", "REJECT", "EXPIRED", "DONE", "COMPLETED")):
                    continue
                symbol = str(row.get("symbol", row.get("instrumentId", "?")) or "?").upper()
                side_raw = str(row.get("side", "") or "").upper()
                side = "BUY" if side_raw in {"NB", "BUY"} else "SELL" if side_raw in {"NS", "SELL"} else side_raw
                kind = str(row.get("orderType", "") or "")
                price = account_price(row, row.get("price", row.get("orderPrice", 0)))
                quantity = int(_number(row.get("quantity", row.get("orderQuantity", 0))))
                filled = int(_number(row.get("fillQuantity", row.get("filledQuantity", 0))))
                remaining = int(_number(row.get("leaveQuantity", max(0, quantity - filled))))
                gross = price * quantity * 1000.0
                fee = _number(row.get("fee", row.get("totalFee", 0)))
                if fee <= 0 and gross > 0:
                    fee_rate = self._cached_fee_rate(symbol, side)
                    if fee_rate is not None:
                        fee = gross * fee_rate
                iid = f"BROKER:{mode}:{order_id or index}"
                self._update_running_row(
                    tree, existing, row_order, iid=iid,
                    tags=(("error_order",) if compact == "UNKNOWN" else ("partial_order",) if partial else ("dnse_order",)),
                    values=(
                        f"[DNSE] {(order_id or str(index))[:10]}",
                        self._row_time(row.get('createdAt', row.get('createdDate', ''))),
                        _order_caption(mode, "EXTERNAL_DNSE", side, symbol, quantity, _display_price(price) if price else kind,
                                       self._row_time(row.get('createdAt', row.get('createdDate', '')))),
                        "SL/TP SAU KHI KHỚP" if side == "BUY" else "ĐÓNG VỊ THẾ",
                        f"FEE {_compact_vnd(fee)}",
                        "--",
                        f"-- · -- · -- · Khớp {filled}/{quantity}",
                        f"[DNSE][{pending_ack or ('PARTIAL' if partial else 'WORKING')}]\n"
                        f"Khớp {filled}/{quantity} · CÒN {remaining}"
                        + (" CHỜ KHỚP" if not pending_ack else ""),
                        "",
                        "",
                    ),
                )
                self._running_row_actions[mode][iid] = {
                    "kind": "broker", "mode": mode, "symbol": symbol,
                    "broker_order_id": order_id, "order_type": kind,
                    "quantity": quantity, "filled_quantity": filled, "price": price,
                    "editable": mode == "REAL" and kind == "LO" and not pending_ack,
                    "cancellable": mode == "REAL" and bool(order_id) and not pending_ack,
                }
                tree._viking_row_hints[iid] = {
                    "Order": f"{mode} · EXTERNAL_DNSE · {side} {symbol}\n"
                             f"Tạo {self._row_time(row.get('createdAt', row.get('createdDate', '')))}\n"
                             f"Mã lệnh {order_id} · KL {quantity:,}",
                }
            current_ids = set(row_order)
            root_order = [iid for iid in row_order if iid not in row_parents]
            child_order: dict[str, list[str]] = {}
            for iid in row_order:
                if iid in row_parents:
                    child_order.setdefault(row_parents[iid], []).append(iid)
            # Move live rows before deleting an obsolete parent. Treeview
            # deletes descendants too; a lagging position snapshot must not
            # hide its still-working order or lose the operator's selection.
            if tuple(tree.get_children()) != tuple(root_order):
                for index, iid in enumerate(root_order):
                    tree.move(iid, "", index)
            for parent, children in child_order.items():
                # Preserve BUY ordering; SELL subrows follow their original
                # creation time, so the next partial exit follows the first.
                actions = self._running_row_actions[mode]
                sell_rows = sorted((iid for iid in children if actions[iid].get("side") == "SELL"),
                                   key=lambda iid: (actions[iid].get("created_at", 0), iid))
                children[:] = [iid for iid in children if actions[iid].get("side") != "SELL"] + sell_rows
                if tuple(tree.get_children(parent)) != tuple(children):
                    for index, iid in enumerate(children):
                        tree.move(iid, parent, index)
                if parent not in previous_parents:
                    tree.item(parent, open=True)
            removed = [iid for iid in previous_order if iid not in current_ids]
            if removed:
                removed_ids = set(removed)
                tree.delete(*(iid for iid in removed if tree.parent(iid) not in removed_ids))
            for number, iid in enumerate(root_order, 1):
                label = str(number)
                if tree.set(iid, "STT") != label:
                    tree.set(iid, "STT", label)
                for child_number, child in enumerate(child_order.get(iid, []), 1):
                    label = f"{number}.{child_number}"
                    if tree.set(child, "STT") != label:
                        tree.set(child, "STT", label)
            restored = tuple(iid for iid in selected_before if iid in current_ids)
            if tuple(tree.selection()) != restored:
                tree.selection_set(restored)
            if yview_before and previous_order != self._running_rows(tree):
                tree.yview_moveto(yview_before[0])
            decorations = getattr(tree, "_viking_table_cells", None)
            if decorations:
                decorations.schedule()
        self._sync_cancel_button()

    def _log(self, message: str, target: str = "manual") -> None:
        target = "bot" if target == "bot" else "manual"
        self.logger.info(message, extra={"ui_target": target})
        widget = self.log_bot if target == "bot" else self.log_manual
        if widget.winfo_exists():
            widget.insert("end", f"[{datetime.now():%H:%M:%S}] {message}\n")
            # Bound the on-screen Text buffer for 24/7 sessions, not the file log.
            last_line = int(widget.index("end-1c").split(".", 1)[0])
            if last_line > VISIBLE_LOG_LINE_LIMIT + 1:
                widget.delete("1.0", f"{last_line - VISIBLE_LOG_LINE_LIMIT}.0")
            widget.see("end")
            active = self.log_tabview.get() if hasattr(self, "log_tabview") else ""
            active_target = "bot" if active == "Bot" else "manual" if active == "Manual" else ""
            if active_target != target:
                self._set_log_unread(target, True)

    def _restore_visible_logs(self) -> None:
        """Restore text only: no queue changes, unread marks, or log replay."""
        if getattr(self, "_visible_logs_restored", False):
            return
        self._visible_logs_restored = True
        recent = recent_ui_logs(self.bridge.log_dir)
        for target in ("manual", "bot"):
            widget = self.log_bot if target == "bot" else self.log_manual
            rows = [row for row in recent if row["target"] == target][-200:]
            if rows and widget.winfo_exists():
                lines = [f"[{row['ts'][:19].replace('T', ' ')}] {row['message']}" for row in rows]
                widget.insert("end", "Nhật ký đã lưu · chỉ xem lại, không gửi lại lệnh\n" + "\n".join(lines) + "\n")
                last_line = int(widget.index("end-1c").split(".", 1)[0])
                if last_line > VISIBLE_LOG_LINE_LIMIT + 1:
                    widget.delete("1.0", f"{last_line - VISIBLE_LOG_LINE_LIMIT}.0")
                widget.see("end")

    def close(self) -> None:
        self.running = False
        watchdog = getattr(self, "_ui_watchdog", None)
        if watchdog is not None:
            watchdog.close()
        self._stop_ema_history_preview()
        self._cancel_rule_preload()
        self.execution.stopping = True
        if getattr(self, "telegram", None):
            self.telegram.cancel_pending_buys()
        for popup in (
            getattr(self, "_backtest_popup", None),
            getattr(self, "_history_popup", None),
            getattr(self, "_info_popup", None),
        ):
            if popup and popup.top.winfo_exists():
                popup.close()
        for popup in (
            getattr(self, "_rule_settings_popup", None),
            getattr(self, "_advanced_popup", None),
        ):
            if popup and popup.top.winfo_exists():
                popup._close()
        try:
            self.bridge.disarm(self.settings.watchlist, self.settings.paper_mode)
        except Exception:
            pass
        self._stop_daemon()
        self._io_executor.shutdown(wait=True, cancel_futures=True)
        self._position_read_executor.shutdown(wait=False, cancel_futures=True)
        self.real.close()
        if getattr(self, "_account_lease", None):
            self._account_lease.close()
        from .ui_compat import drain_tk_finalizers
        drain_tk_finalizers()
        self.destroy()
        drain_tk_finalizers()
