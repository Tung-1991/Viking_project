from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import queue
import subprocess
from typing import Any

import customtkinter as ctk

from .. import config
from ..branding import window_title
from ..config import AppSettings, load_settings
from ..connections.dnse.client import DNSEClient
from ..connections.dnse.paper import PaperBroker
from ..connections.telegram import SignalTelegramService
from ..connections.window import ConnectionPopup
from ..backtest.window import BacktestPopup
from ..rules.planner import StrategyOrderPlanner
from ..rules.state import RuleStateStore
from ..rules.window import RuleSettingsPopup
from ..services.runtime import RuntimeBridge, UIHangWatchdog, setup_logging
from ..storage import DailyFeeTracker, JSONLineJournal, SignalLog
from ..trading.execution import ExecutionService
from ..trading.orders import OrderQueue
from ..trading.state import TradeStateStore
from ..trading.durable import AccountLease
from .info import InfoPopup
from .windows import DataTablePopup, HistoryPopup, install_fast_scroll

from .actions import DashboardActionsMixin
from .panels import DashboardPanelsMixin, INFO_PANEL_HEIGHT
from .tables import DashboardTablesMixin
from .display import initial_geometry, manage_window_display


class VikingApp(DashboardPanelsMixin, DashboardActionsMixin, DashboardTablesMixin, ctk.CTk):
    def report_callback_exception(self, exc_type, exc_value, exc_traceback) -> None:
        logger = getattr(self, "logger", None)
        if logger is not None:
            logger.error("Tk callback failed", exc_info=(exc_type, exc_value, exc_traceback))
        ctk.CTk.report_callback_exception(self, exc_type, exc_value, exc_traceback)

    def __init__(self, *, account_id: str | None = None):
        super().__init__()
        self.account_id = str(account_id or config.active_account_id())
        self.running = True
        self.settings: AppSettings = load_settings(self.account_id)
        self.bridge = RuntimeBridge(self.account_id)
        self._account_lease = AccountLease(self.bridge.root)
        self.bridge.disarm(self.settings.watchlist, self.settings.paper_mode)
        self.logger = setup_logging(self.bridge.log_dir, "ui")
        self._ui_watchdog = UIHangWatchdog(self.logger)
        self.real = DNSEClient(account_no=None if self.account_id == "PAPER" else self.account_id, log=self.logger)
        self.real.connect()
        self.paper = PaperBroker(
            self.bridge.paper_state_path,
            initial_balance=self.settings.paper_initial_balance,
            tick_provider=self._shared_tick,
            working_dates_provider=lambda: [
                value for value in self.real.get_working_dates()
                if str(value)[:10] not in set(self.settings.trading_holidays)
            ],
        )
        self.queue = OrderQueue(self.bridge.pending_orders_path)
        self.queue.recover_claims()
        self.queue.discard_unsubmitted_bot_buys("Restart: bỏ BUY tự động chưa gửi")
        self._order_log_states = {
            (item.execution_mode, item.id): self._order_progress_signature(item)
            for item in self.queue.list_all()
        }
        self.trade_state = TradeStateStore(
            self.bridge.trade_state_path,
            loss_lock_policy=lambda: (
                int(self.settings.rule_parameters.get("loss_lock_count", 3)),
                str(self.settings.rule_parameters.get("loss_lock_mode", "TIMED")),
            ),
        )
        self.rule_state = RuleStateStore(self.bridge.rule_state_path)
        self.signal_log = SignalLog(self.bridge.signal_log_path)
        self.execution = ExecutionService(
            self.real,
            self.paper,
            self.queue,
            JSONLineJournal(self.bridge.journal_path),
            quote_provider=self._shared_tick,
            trade_state=self.trade_state,
            rule_state=self.rule_state,
            sell_decision_provider=self._latest_sell_decision,
            trade_event_callback=self._notify_bot_trade_event,
            manual_sell_pause_seconds_provider=lambda: max(
                0.0,
                float(
                    self.settings.manual_sell_pause_minutes or 0.0
                ) * 60.0,
            ),
            bot_buy_allowed_provider=lambda mode: (
                self.bridge.read_config().bot_enabled
                and not getattr(self, "_decision_poll_fault", False)
                and mode == ("PAPER" if self.bridge.read_config().paper_mode else "REAL")
            ),
            bot_entry_guard=self._check_bot_entry_limits,
            ema_cross_override_provider=lambda symbol, mode: self.bridge.read_config().ema_cross_override_id(symbol, mode),
            ema_cross_override_reset=self._reset_ema_cross_override_after_send,
            manual_buy_guard=self._check_manual_buy_capital,
            protection_policy_provider=self._protection_policy,
            bot_trade_allowed_provider=lambda symbol: not config.is_priority_alert(self.settings, symbol),
            protection_history_allowed_provider=self._protection_history_allowed,
            bot_orders_allowed_provider=lambda _mode: bool(
                getattr(self, "_bot_enabled", False) and self.bridge.read_config().bot_enabled
            ),
            working_dates_provider=lambda: [
                value for value in self.real.get_working_dates()
                if str(value)[:10] not in set(self.settings.trading_holidays)
            ],
        )
        self.daily_fees = DailyFeeTracker(
            self.bridge.history_csv_path,
            self.bridge.daily_stats_path,
        )
        self.strategy_planner = StrategyOrderPlanner(self.queue, self.trade_state, self.rule_state)
        # Account/order I/O is serialized here. Alternate EMA history has a
        # separate price-only client; Tk never waits on either DNSE worker.
        self._io_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="viking-io")
        self._position_read_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="viking-position-view")
        self._order_worker_busy = False
        self._snapshot_busy = False
        self._fee_rates: dict[tuple[str, str], float | None] = {}
        self._fee_rate_pending: set[tuple[str, str]] = set()
        self._fee_rate_retry_after: dict[tuple[str, str], float] = {}
        self._ui_callbacks: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self._history_busy = False
        self.daemon_process: subprocess.Popen[Any] | None = None
        self._daemon_restart_after = 0.0
        self._daemon_started_at = 0.0
        self._daemon_crash_times: list[float] = []
        self._daemon_dead_pid = 0
        self._daemon_restart_blocked = False
        self.telegram: SignalTelegramService | None = None
        self.snapshots: dict[str, tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]] = {
            "REAL": ({}, [], []),
            "PAPER": self.execution.account_snapshot("PAPER"),
        }
        self.histories: dict[str, list[dict[str, Any]]] = {"REAL": [], "PAPER": []}
        self._bot_enabled = False
        self._bot_toggle_busy = False
        self._bot_sync_until = 0.0
        self._last_running_render = 0.0
        self._data_popups: dict[str, DataTablePopup] = {}
        self._history_popup: HistoryPopup | None = None
        self._info_popup: InfoPopup | None = None
        self._rule_settings_popup: RuleSettingsPopup | None = None
        self._rule_preload_after = None
        self._advanced_popup: ConnectionPopup | None = None
        self._backtest_popup: BacktestPopup | None = None
        self._telegram_signature: tuple[Any, ...] | None = None
        self._running_row_actions: dict[str, dict[str, dict[str, Any]]] = {"REAL": {}, "PAPER": {}}
        self._build_window()
        self._build_layout()
        self.after_idle(self._prepare_running_menu)
        install_fast_scroll(self)
        self.bind("<Button-1>", self._minimize_popups_from_main_click, add="+")
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(150, self._start_services)
        self.after(50, self._drain_ui_callbacks)
        self.after(250, self._poll_runtime)
        self.after(600, self._process_orders)
        self.after(800, self._refresh_snapshots)
        self._schedule_rule_preload()
        self._ui_watchdog.pulse()
        self._ui_watchdog.start()

    def _build_window(self) -> None:
        self.title(window_title("TÍN HIỆU · MÔ PHỎNG"))
        self.geometry(initial_geometry(self, 1650, 1000))
        self.minsize(1080, 700)
        manage_window_display(self)

    def _build_layout(self) -> None:
        # Giữ bố cục hai cột cũ. Panel trái chỉ rộng hơn một chút để font lớn
        # không ép hoặc cắt nhãn; phần bảng vẫn nhận toàn bộ không gian còn lại.
        self.configure(fg_color="#F4F7FB")
        self.grid_columnconfigure(0, weight=0, minsize=420)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.left = ctk.CTkScrollableFrame(
            self, width=405, corner_radius=0, fg_color="#FFFFFF",
            scrollbar_fg_color="#FFFFFF",
            scrollbar_button_color="#CBD5E1",
            scrollbar_button_hover_color="#DBEAFE",
        )
        self.left.grid(row=0, column=0, sticky="nsew")
        self.left.grid_columnconfigure(0, weight=1)
        self.right = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        self.right.grid(row=0, column=1, sticky="nsew", padx=12, pady=10)
        self.right.grid_columnconfigure(0, weight=1)
        # Keep the system panel at a predictable height.  Giving this row a
        # weight used to stretch it on tall screens, leaving a large empty
        # strip below PREVIEW while taking space away from the orders table.
        self.right.grid_rowconfigure(1, weight=1)
        self.right.grid_rowconfigure(2, weight=0, minsize=INFO_PANEL_HEIGHT)
        self._left_panel()
        self._right_panel()
        self.after_idle(self._sync_left_scrollbar)
        self.bind("<Configure>", self._on_dashboard_resize, add="+")

    def _on_dashboard_resize(self, _event=None) -> None:
        if _event is not None and _event.widget not in (
            self, self.left, self.left._parent_canvas,
        ):
            return
        # DPI updates emit Configure for many descendants. One deferred pass
        # lets layout settle without creating thousands of recursive idle jobs.
        if not self.running or getattr(self, "_dashboard_resize_after", None) is not None:
            return
        self._dashboard_resize_after = self.after(25, self._flush_dashboard_resize)

    def _flush_dashboard_resize(self) -> None:
        try:
            if self.running:
                self._sync_left_scrollbar()
        finally:
            self._dashboard_resize_after = None


# Keep the inherited dashboard available for core maintenance, but never mount
# its order widgets/workers in the Viking signal product.
TradingDashboard = VikingApp
if config.VIKING_MODE:
    from .signals import SignalApp

    class VikingApp(SignalApp):
        pass
