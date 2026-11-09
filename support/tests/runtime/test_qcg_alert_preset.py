"""The fifth watched code must not become a fifth trading slot or auto order."""
from datetime import datetime, timedelta
from types import SimpleNamespace
import time

import pytest

from support.tests.runtime.test_va_preset import workspace
from support.tests.integration.test_business_flow_safety_regressions import headless_app, tick
from support.tests.backtest.test_backtest import _payload
from support.tools.apply_va_preset import prepared_settings
from viking_v2 import config
from viking_v2.backtest.data import HistoricalDataStore
from viking_v2.backtest.engine import BacktestEngine
from viking_v2.backtest.models import BacktestConfig, BacktestSettings
from viking_v2.models import StrategyDecision, RuntimeConfig
from viking_v2.services.signal_coordinator import BuySlotAllocator
from viking_v2.trading.portfolio import PortfolioContextBuilder
from viking_v2.trading.market import VN_TZ


def test_preset_keeps_existing_alert_choices_and_adds_qcg(workspace, capsys, monkeypatch):
    from support.tools import apply_va_preset as tool
    saved = config.load_settings("PARTNER")
    saved.watchlist += ["HCM", "VIX"]
    saved.priority_symbols += ["HCM", "VIX"]
    saved.priority_alert_symbols = ["CTS", "HCM", "VIX", "IDC"]
    config.save_settings(saved, "PARTNER")
    settings = prepared_settings("PARTNER")
    assert settings.priority_alert_symbols == ["CTS", "HCM", "IDC", "QCG"]
    assert config.trading_priority_symbols(settings) == ["MSN", "VIX", "VPB"]
    assert settings.priority_allocations["VIX"] == dict(limit_vnd=12_000_000, use_pct=100, max_orders=1)
    assert settings.priority_allocations["HCM"]["limit_vnd"] == 0
    monkeypatch.setattr("sys.argv", ["apply_va_preset.py", "--account", "PARTNER"])
    monkeypatch.setattr("builtins.input", lambda *_args: "n")
    assert tool.main() == 0
    assert "[QCG]" in capsys.readouterr().out


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("private", [False, True])
def test_qcg_watch_only_does_not_take_four_trading_slots_or_capital(workspace, tmp_path, mode, private):
    root, _old, _env = workspace
    original = (root / "settings.json").read_bytes()
    settings = prepared_settings("PARTNER")
    assert settings.priority_alert_symbols == ["HCM", "CTS", "QCG"]
    assert config.trading_priority_symbols(settings) == ["MSN", "VIX", "VPB", "IDC"]
    assert sum(row["limit_vnd"] for row in settings.priority_allocations.values()) == 60_000_000
    app = headless_app(tmp_path / "book", balance={}, positions=[], symbols=settings.watchlist)
    builder = PortfolioContextBuilder(app.queue, app.trade_state, app.rule_state)
    for symbol in settings.priority_symbols:
        context = builder.build(symbol, execution_mode=mode,
            balance=dict(equity=50_000_000, availableCash=50_000_000), positions=[],
            tick=tick(symbol, 10), exposure=1, max_positions=4,
            priority_symbols=settings.priority_symbols, priority_alert_symbols=settings.priority_alert_symbols,
            priority_capital_enabled=private, priority_total_capital=settings.priority_total_capital,
            priority_allocations=settings.priority_allocations)
        assert context["priority_reserved"] == 4
        assert context["entry_slot_available"] is (symbol not in {"HCM", "CTS", "QCG"})
        if symbol in {"HCM", "CTS", "QCG"}:
            assert context["order_budget"] == context["minimum_order_room"] == 0
        elif private:
            assert 0 < context["order_budget"] <= settings.priority_allocations[symbol]["limit_vnd"]
        else:
            assert context["order_budget"] == 12_500_000
    allocator = BuySlotAllocator.from_runtime(4, [], [], mode,
        priority_symbols=config.trading_priority_symbols(settings))
    assert all(allocator.reserve(symbol) for symbol in config.trading_priority_symbols(settings))
    assert allocator.used == 4 and not allocator.reserve("QCG") and not allocator.reserve("CTS")
    assert not app.queue.list_all()
    assert (root / "settings.json").read_bytes() == original


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_enabled_zero_capital_qcg_preserves_its_switch_but_existing_holding_counts(workspace, tmp_path, mode):
    from viking_v2.models import TradeCycle
    from viking_v2.trading.portfolio import size_buy_order
    settings = prepared_settings("PARTNER")
    settings.priority_alert_symbols = []
    app = headless_app(tmp_path, balance={}, positions=[], symbols=settings.watchlist)
    builder = PortfolioContextBuilder(app.queue, app.trade_state, app.rule_state)
    common = dict(execution_mode=mode, balance=dict(equity=50e6, availableCash=50e6),
                  positions=[], tick=tick("QCG", 10), exposure=1, max_positions=4,
                  priority_symbols=settings.priority_symbols, priority_alert_symbols=[],
                  priority_capital_enabled=True, priority_total_capital=50e6,
                  priority_allocations=settings.priority_allocations)
    context = builder.build("QCG", **common)
    assert context["priority_reserved"] == 4 and context["open_positions"] == 0
    assert context["order_budget"] == context["minimum_order_room"] == 0
    size = size_buy_order(budget_vnd=context["order_budget"], price_board=10,
                          available_cash=context["minimum_order_room"], nav=50e6,
                          force_min_lot_enabled=True)
    assert size.quantity == 0
    assert not config.is_priority_alert(settings, "QCG")
    assert config.AppSettings.from_dict(settings.to_dict()).priority_alert_symbols == []
    cycle = TradeCycle(id="EXISTING", symbol="QCG", execution_mode=mode)
    cycle.record_buy_fill(100, 10)
    app.trade_state.save(cycle)
    assert builder.build("MSN", **common)["open_positions"] == 1


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("occupied", [False, True])
@pytest.mark.parametrize("action", ["BUY", "WAIT"])
def test_qcg_signal_reaches_notifier_without_auto_order_even_with_all_slots_reserved(workspace, tmp_path, mode, occupied, action):
    settings = prepared_settings("PARTNER")
    holdings = [dict(symbol=symbol, source="BOT", openQuantity=100, tradeQuantity=100,
                     costPrice=10, marketPrice=10) for symbol in config.trading_priority_symbols(settings)] if occupied else []
    app = headless_app(tmp_path / "book", balance=dict(equity=50e6, availableCash=50e6),
                       positions=holdings, symbols=settings.watchlist)
    app.settings = settings
    app.execution = SimpleNamespace(cancel_unsubmitted_protect_sells=lambda *_args, **_kwargs: ([], []))
    app.bridge = SimpleNamespace(read_config=lambda: RuntimeConfig(settings.watchlist, mode == "PAPER", True))
    app.snapshots = {mode: (dict(equity=50e6, availableCash=50e6), holdings, [])}
    notices = []
    app._notify_rule_signal = lambda symbol, decision, *_args, **_kwargs: notices.append((symbol, decision.signal, decision.reason))
    decision = StrategyDecision(action, "QCG", "BUY_SIGNAL" if action == "BUY" else "MAX_POSITIONS", signal="BUY",
        details=dict(execution_mode=mode, updated_at=time.time(), candle_key="OFFLINE"))
    app._consume_book_decisions(dict(bot_enabled=True, decisions={"QCG": decision.to_dict()},
                                    ticks={"QCG": tick("QCG", 10)}), "RUNNING", mode, False)
    assert notices == [("QCG", "BUY", "PRIORITY_ALERT")]
    assert not app.queue.list_all() and not app.trade_state.list_cycles()
    assert app._slot_summary["priority"] == 4


@pytest.mark.parametrize("alert,private,fund_qcg,allowed", [
    (True, True, False, True), (False, True, False, True),
    (False, True, True, False), (False, False, False, False),
])
def test_priority_save_counts_trading_codes_and_leaves_alert_visible(workspace, alert, private, fund_qcg, allowed):
    from support.tests.ui.test_rule_capital_preview import Value, Label
    from viking_v2.connections.window import ConnectionPopup

    settings = prepared_settings("PARTNER")
    popup = ConnectionPopup.__new__(ConnectionPopup)
    popup.settings = settings
    popup.priority_picker = SimpleNamespace(get=lambda: list(settings.priority_symbols))
    popup.watchlist_picker = SimpleNamespace(get=lambda: list(settings.watchlist))
    popup.priority_capital_enabled = Value(private)
    popup.priority_total = Value(settings.priority_total_capital / 1_000_000)
    popup._priority_total_vnd = lambda: settings.priority_total_capital
    popup._priority_allocations = {symbol: dict(row) for symbol, row in settings.priority_allocations.items()}
    if fund_qcg:
        popup._priority_allocations["QCG"]["limit_vnd"] = 1_000_000
        popup._priority_allocations["MSN"]["limit_vnd"] -= 1_000_000
    popup._priority_alert_symbols = {"HCM", "CTS", "QCG"} if alert else {"HCM", "CTS"}
    popup.priority_status = Label()
    called = []
    popup._apply_watchlist = lambda *_args, **_kwargs: called.append(True)
    popup._save_priority()
    assert bool(called) is allowed
    if not allowed:
        assert "LƯU THẤT BẠI" in popup.priority_status.options["text"]
        assert settings.priority_alert_symbols == ["HCM", "CTS", "QCG"]
        return
    assert ("GIỮ 4 SLOT · 3 ALERT" if alert else "GIỮ 4 SLOT · 2 ALERT · 1 VỐN 0") in popup.priority_status.options["text"]
    assert settings.priority_alert_symbols == (["HCM", "CTS", "QCG"] if alert else ["HCM", "CTS"])
    assert config.trading_priority_symbols(settings) == ["MSN", "VIX", "VPB", "IDC"]


@pytest.mark.parametrize("enable_qcg", [False, True])
def test_native_priority_panel_shows_qcg_alert_zero_and_can_save_five_codes(workspace, ui_root, monkeypatch, enable_qcg):
    import customtkinter as ctk
    from viking_v2.connections.dnse.client import DNSEClient
    from viking_v2.connections.window import ConnectionPopup

    settings = prepared_settings("PARTNER")
    saved = []
    monkeypatch.setattr("viking_v2.connections.window.save_settings", lambda value, *_args: saved.append(value.to_dict()))
    client = DNSEClient(account_no="PAPER")
    popup = ConnectionPopup(ui_root, settings, "PAPER", client, lambda: None)
    previous = set(popup.top.winfo_children())
    top = None
    try:
        row = next(row for row in popup._priority_preview_data()[1] if row[0] == "QCG")
        assert row[5] == "ALERT" and popup._priority_allocations["QCG"]["limit_vnd"] == 0
        popup._configure_priority_symbol("QCG")
        top = next(child for child in popup.top.winfo_children()
                   if child not in previous and isinstance(child, ctk.CTkToplevel))
        switch = next(child for child in top.winfo_children() if isinstance(child, ctk.CTkSegmentedButton))
        assert switch.get() == "ALERT" and switch.cget("values") == ["AUTO", "ALERT"]
        assert switch._buttons_dict["ALERT"].cget("fg_color") == switch.cget("selected_color")
        if enable_qcg:
            switch.set("AUTO")
            next(child for child in top.winfo_children()
                 if isinstance(child, ctk.CTkButton) and child.cget("text") == "ÁP DỤNG").invoke()
        popup._save_priority()
        assert saved[-1]["priority_alert_symbols"] == (["HCM", "CTS"] if enable_qcg else ["HCM", "CTS", "QCG"])
        assert saved[-1]["rule_parameters"]["max_positions"] == 4
        assert "GIỮ 4 SLOT" in popup.priority_status.cget("text")
        if enable_qcg:
            assert "1 VỐN 0" in popup.priority_status.cget("text")
            assert next(row for row in popup._priority_preview_data()[1] if row[0] == "QCG")[5] == "AUTO"
    finally:
        if top is not None and top.winfo_exists():
            top.destroy()
        popup._close()
        client.close()


def test_native_rule_save_and_backtest_sync_keep_five_watched_four_trading(workspace, ui_root, monkeypatch):
    from viking_v2.rules.window import RuleSettingsPopup
    from viking_v2.backtest.window import BacktestPopup

    settings = prepared_settings("PARTNER")
    config.save_settings(settings, "RULE_QCG")
    saved = []
    monkeypatch.setattr("viking_v2.rules.window.save_settings", lambda value, *_args: saved.append(value.to_dict()))
    rule_popup = RuleSettingsPopup(ui_root, settings, "RULE_QCG", lambda: None)
    try:
        rule_popup.save()
        assert saved and saved[-1]["rule_parameters"]["max_positions"] == 4
        assert saved[-1]["priority_alert_symbols"] == ["HCM", "CTS", "QCG"]
        assert saved[-1]["rule_parameters"]["buy_ema_fast"] == 2
        assert saved[-1]["rule_parameters"]["buy_ema_slow"] == 6
        assert saved[-1]["rule_parameters"]["buy_window_start"] == "13:15"
    finally:
        rule_popup._close()
    backtest = BacktestPopup(ui_root, settings, None)
    try:
        monkeypatch.setattr(backtest.data, "save_settings", lambda *_args: None)
        backtest._sync_from_bot()
        values = backtest._collect()
        assert values.priority_symbols == settings.priority_symbols
        assert values.priority_alert_symbols == ["HCM", "CTS", "QCG"]
        assert values.rule_parameters["max_positions"] == 4
        assert values.rule_parameters["buy_ema_fast"] == 2 and values.rule_parameters["buy_ema_slow"] == 6
        assert values.rule_parameters["buy_window_start"] == "13:15"
    finally:
        backtest.close()


@pytest.mark.parametrize("scale,width", [(1., 760), (1., 1080), (1.25, 760), (1.25, 1080), (1.5, 760), (1.5, 1080)])
def test_telegram_and_qcg_controls_fit_and_remain_selectable(workspace, ui_root, monkeypatch, scale, width):
    import os
    from pathlib import Path
    import tkinter as tk
    import customtkinter as ctk
    from viking_v2.dashboard.ui_compat import NativeFontMetrics
    from viking_v2.connections.dnse.client import DNSEClient
    from viking_v2.connections.window import ConnectionPopup

    def settle():
        ready = tk.BooleanVar(master=ui_root, value=False)
        ui_root.after(220, lambda: ready.set(True))
        ui_root.wait_variable(ready)
        ui_root.update_idletasks()

    def inside(widget, parent):
        assert widget.winfo_width() > 1 and widget.winfo_height() > 1
        assert widget.winfo_x() >= 0 and widget.winfo_y() >= 0
        assert widget.winfo_x() + widget.winfo_width() <= parent.winfo_width() + 1
        assert widget.winfo_y() + widget.winfo_height() <= parent.winfo_height() + 1

    def readable(native):
        font = NativeFontMetrics(native, native.cget("font"))
        measured = [font.measure(line) for line in str(native.cget("text")).splitlines()]
        assert max(measured) <= native.winfo_width(), native.cget("text")
        assert native.winfo_reqwidth() <= native.winfo_width()

    def capture(widget, name):
        if os.getenv("VIKING_CAPTURE_UI") == "1" and scale in {1., 1.5}:
            from PIL import ImageGrab
            folder = Path(__file__).resolve().parents[3] / ".artifacts" / "notification-ui-review"
            folder.mkdir(parents=True, exist_ok=True)
            # Capture only this test-owned HWND, even if another app is foreground.
            ImageGrab.grab(window=widget.winfo_id()).save(folder / f"{name}-{width}-{scale:g}.png")

    settings = prepared_settings("PARTNER")
    writes = []
    monkeypatch.setattr("viking_v2.connections.window.save_settings", lambda value, *_: writes.append(value.to_dict()))
    monkeypatch.setattr(ConnectionPopup, "_store_telegram_token", lambda *_: "RAM")
    client = DNSEClient(account_no="PAPER", api_key="", api_secret="")
    previous_appearance = ctk.get_appearance_mode()
    ctk.set_appearance_mode("dark")
    ctk.set_widget_scaling(scale)
    popup = ConnectionPopup(ui_root, settings, "PAPER", client, lambda: None)
    detail = None
    try:
        popup.top.geometry(f"{int(width * scale)}x{int(720 * scale)}+20+20")
        popup.tabs.set("TELEGRAM")
        settle()
        header = popup.tele_replay_missed_switch.master
        capture(header, "telegram")
        controls = sorted(header.winfo_children(), key=lambda widget: widget.winfo_x())
        assert len(controls) == 4
        for index, widget in enumerate(controls):
            inside(widget, header)
            if index:
                assert controls[index-1].winfo_x() + controls[index-1].winfo_width() <= widget.winfo_x()
            if getattr(widget, "_text_label", None) is not None:
                inside(widget._text_label, widget)
                readable(widget._text_label)
        assert popup.tele_enabled.get() and not popup.tele_replay_missed.get()

        previous = set(popup.top.winfo_children())
        popup._configure_priority_symbol("QCG")
        detail = next(child for child in popup.top.winfo_children()
                      if child not in previous and isinstance(child, ctk.CTkToplevel))
        detail.geometry(f"{int(400 * scale)}x{int(300 * scale)}+40+80")
        settle()
        selector = next(child for child in detail.winfo_children() if isinstance(child, ctk.CTkSegmentedButton))
        assert selector.get() == "ALERT"
        for widget in detail.winfo_children():
            if widget.winfo_manager() == "grid":
                inside(widget, detail)
        for button in selector.winfo_children():
            if isinstance(button, ctk.CTkButton):
                inside(button, selector)
                inside(button._text_label, button)
                readable(button._text_label)
        capture(detail, "qcg")
        next(child for child in detail.winfo_children()
             if isinstance(child, ctk.CTkButton) and child.cget("text") == "ÁP DỤNG").invoke()
        popup._save_priority()
        assert writes[-1]["priority_alert_symbols"] == ["HCM", "CTS", "QCG"]
        assert writes[-1]["priority_allocations"]["QCG"]["limit_vnd"] == 0
    finally:
        if detail is not None and detail.winfo_exists():
            detail.destroy()
        popup._close()
        client.close()
        ctk.set_widget_scaling(1.)
        ctk.set_appearance_mode(previous_appearance)


@pytest.mark.parametrize("qcg_alert", [False, True])
def test_backtest_keeps_qcg_alert_and_trades_the_original_four(workspace, tmp_path, qcg_alert):
    settings = prepared_settings("PARTNER")
    settings.priority_alert_symbols = ["QCG"] if qcg_alert else []
    start = datetime(2023, 1, 1, tzinfo=VN_TZ)
    values = [10.] * 260 + [9.8, 9.6, 9.7, 10., 10.3, 10.1, 9.8, 9.5]
    store = HistoricalDataStore(root=tmp_path / "prices", fetcher=lambda *_args: _payload(values, start))
    params = dict(settings.rule_parameters, buy_window_enabled=False, buy_signal_use_rsi=False,
                  buy_signal_require_ema_cross=False, buy_signal_session_cross_enabled=False,
                  buy_ema_fast=1, buy_ema_slow=2)
    run = BacktestConfig(symbols=settings.watchlist,
        start_date=(start+timedelta(days=255)).date().isoformat(),
        end_date=(start+timedelta(days=len(values)-1)).date().isoformat(),
        initial_capital=50_000_000, fixed_market_phase="UPTREND", fixed_exposure_pct=100,
        priority_symbols=settings.priority_symbols, priority_alert_symbols=settings.priority_alert_symbols,
        priority_capital_enabled=True, priority_total_capital=settings.priority_total_capital,
        priority_allocations=settings.priority_allocations, rule_parameters=params,
        symbol_exchanges={symbol: "HOSE" for symbol in settings.watchlist})
    assert BacktestConfig(**run.to_dict()).priority_alert_symbols == settings.priority_alert_symbols
    assert BacktestSettings.from_dict(dict(priority_alert_symbols=["QCG"])).priority_alert_symbols == ["QCG"]
    result = BacktestEngine(store).run(run, save=False)
    buys = {event.symbol for event in result.events if event.side == "BUY"}
    assert buys == set(config.trading_priority_symbols(settings))
