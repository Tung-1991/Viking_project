"""Portable allocation settings must not replace per-machine connection/runtime."""
import json

import pytest

from support.tools import apply_va_preset as tool
from viking_v2 import config
from viking_v2.rules.state import RuleStateStore
from viking_v2.trading.durable import AccountLease
from viking_v2.trading.orders import OrderQueue
from viking_v2.trading.portfolio import PortfolioContextBuilder, size_buy_order
from viking_v2.trading.state import TradeStateStore


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ACCOUNTS_ROOT", tmp_path / "accounts")
    settings = config.AppSettings()
    # Existing VA accounts still contain the outgoing symbol before reloading.
    settings.watchlist = ["MSN", "CTS", "HDB", "IDC"]
    settings.priority_symbols = settings.watchlist.copy()
    settings.priority_capital_enabled = True
    settings.priority_total_capital = 50_000_000
    settings.priority_allocations = {
        symbol: {"limit_vnd": cap, "use_pct": 100, "max_orders": 1}
        for symbol, cap in (("MSN", 16_000_000), ("CTS", 12_000_000),
                            ("HDB", 15_000_000), ("IDC", 7_000_000))
    }
    settings.telegram_enabled = True
    settings.telegram_chat_id = "local-chat-only"
    settings.telegram_token_env = "LOCAL_TOKEN_KEY"
    settings.telegram_notifications["indicator_exit"] = False
    settings.telegram_notifications["blocked_buy"] = False
    settings.telegram_notifications["protect"] = False
    settings.paper_mode = False
    settings.sell_wait_policy = "KEEP"
    settings.rule_parameters.update(buy_ema_fast=5, buy_ema_slow=10, initial_sl_pct=-4,
                                    buy_signal_require_ema_cross=False, sell_signal_require_ema_cross=True)
    settings.signal_trace_enabled = False
    settings.signal_trace_interval_minutes = 5
    config.save_settings(settings, "PARTNER")
    root = config.account_root("PARTNER")
    for name in ("runtime_config.json", "pending_orders.json", "market_bars.json", "state.sqlite"):
        (root / name).write_bytes(b"existing runtime must stay identical")
    env = tmp_path / ".env"
    env.write_bytes(b"DNSE_API_KEY=not-a-real-key\nTELE_BOT_KEY=local-token\n")
    monkeypatch.setattr(config, "ENV_PATH", env)
    return root, settings.to_dict(), env


def test_preset_changes_only_agreed_allocation_e_and_signal_fields_and_backup_is_exact(workspace):
    root, old, env = workspace
    target = root / "settings.json"
    original = target.read_bytes()
    untouched = {path: path.read_bytes() for path in root.iterdir() if path != target}
    untouched[env] = env.read_bytes()
    saved, backup = tool.apply_preset("PARTNER")
    current = config.load_settings("PARTNER").to_dict()
    assert saved == target and backup.read_bytes() == original
    assert current["watchlist"] == current["priority_symbols"] == ["MSN", "VIX", "VPB", "IDC", "HCM", "CTS", "QCG"]
    assert current["priority_alert_symbols"] == ["HCM", "CTS", "QCG"]
    assert current["rule_parameters"]["buy_ema_fast"] == 3
    assert current["rule_parameters"]["buy_ema_slow"] == 6
    assert current["rule_parameters"]["buy_window_enabled"] is True
    assert current["rule_parameters"]["buy_window_start"] == "14:00"
    assert current["rule_parameters"]["take_profit_pct"] == 9
    assert current["rule_parameters"]["take_profit_sell_pct"] == 35
    assert current["sell_wait_policy"] == "RECHECK"
    assert current["priority_total_capital"] == 60_000_000 and current["priority_capital_enabled"]
    assert current["market_phase_override_enabled"] and current["market_phase_override_exposure_pct"] == 100
    assert current["rule_parameters"]["max_positions"] == 4
    assert current["rule_parameters"]["indicator_exit_policy"] == "AUTO"
    assert current["rule_parameters"]["sell_signal_use_ema"] is True
    assert current["rule_parameters"]["sell_signal_use_rsi"] is False
    assert current["rule_parameters"]["sell_signal_require_ema_cross"] is False
    assert current["rule_parameters"]["reentry_sl_pct"] == -2.8
    assert current["rule_parameters"]["normal_giveback_pct"] == 2.8
    assert current["rule_parameters"]["normal_arm_pct"] == 4.5
    assert current["rule_parameters"]["normal_repeat_below_arm_enabled"] is False
    assert current["rule_parameters"]["normal_retention_until_pct"] == 4.5
    assert current["rule_parameters"]["indicator_exit_sell_pct"] == 100
    assert current["rule_parameters"]["indicator_exit_sell_basis"] == "REMAINING"
    assert current["rule_parameters"]["indicator_exit_repeat_enabled"] is True
    assert current["rule_parameters"]["normal_policy"] == "AUTO"
    assert current["rule_parameters"]["dynamic_policy"] == "ALERT"
    assert current["rule_parameters"]["buy_signal_require_ema_cross"] is True
    assert current["rule_parameters"]["buy_signal_session_cross_enabled"] is True
    assert current["rule_parameters"]["buy_ema_va_lookback_enabled"] is True
    assert current["rule_parameters"]["buy_ema_cross_sessions"] == 2
    assert current["signal_trace_enabled"] is True and current["signal_trace_interval_minutes"] == 2
    assert current["signal_trace_start"] == "14:00" and current["signal_trace_end"] == "14:30"
    assert "IND_EXIT" in current["bot_em_modes"]
    assert current["telegram_notifications"]["blocked_buy"] is True
    assert current["telegram_notifications"] == config.TELEGRAM_NOTIFICATION_DEFAULTS
    assert all(current["telegram_notifications"].values())
    assert current["priority_allocations"] == {
        symbol: {"limit_vnd": cap, "use_pct": 100, "max_orders": 1}
        for symbol, cap in (("MSN", 16_000_000), ("VIX", 12_000_000),
                            ("VPB", 15_000_000), ("IDC", 17_000_000), ("HCM", 0), ("CTS", 0), ("QCG", 0))
    }
    for key, value in old.items():
        if key not in tool.PRESET_FIELDS:
            assert current[key] == value
    for key, value in old["rule_parameters"].items():
        if key not in tool.PRESET_RULE_FIELDS:
            assert current["rule_parameters"][key] == value
    assert all(path.read_bytes() == content for path, content in untouched.items())
    # Applying twice is deliberate/idempotent and does not undo old backups.
    tool.apply_preset("PARTNER")
    assert config.load_settings("PARTNER").to_dict() == current
    assert backup.read_bytes() == original


@pytest.mark.parametrize("rsi_value", [45.0, 50.0, 55.0, None])
def test_va_e_exits_on_intraday_ema_cross_independently_of_rsi(workspace, rsi_value):
    from viking_v2.rules.business import StaticRule, StaticRuleParameters

    _root, old, _env = workspace
    settings = tool.prepared_settings("PARTNER")
    params = StaticRuleParameters.from_dict(settings.rule_parameters)
    current = dict(sell_ema_fast=9.9, sell_ema_slow=10.0, rsi=rsi_value,
                   rsi_previous=50.0, sell_ema_slow_period=6, rsi_period=14)
    previous = dict(sell_ema_fast=10.1, sell_ema_slow=10.0)
    context = dict(symbol="FPT", signal_mode="REALTIME", indicator_snapshot=current,
                   previous_indicators=previous, previous_market_state="UPTREND")
    portfolio = {"position": {"quantity": 200, "avg_price": 10.0,
                              "current_price": 9.99, "em_modes": ["IND_EXIT"]}}
    decision = StaticRule(params).evaluate(context, portfolio)
    assert decision.action == "SELL" and decision.event == "INDICATOR_EXIT"
    assert decision.quantity_fraction == 1.0
    assert decision.details["indicator_exit_use_ema"] is True
    assert decision.details["indicator_exit_use_rsi"] is False
    assert params.buy_signal_use_rsi == old["rule_parameters"]["buy_signal_use_rsi"]
    # E remains active below the exit EMA, including while waiting for T+2.
    still_below = StaticRule(params).evaluate({**context, "previous_indicators": current}, portfolio)
    assert still_below.action == "SELL" and still_below.event == "INDICATOR_EXIT"


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_entry_preset_uses_same_3_6_pair_for_service_and_rule_from_1400(workspace, tmp_path, monkeypatch, mode):
    from datetime import datetime, timedelta
    from support.tests.signals.test_session_ema_cross import MinuteBroker, daily_bars, portfolio, rule_context
    from viking_v2.rules.business import StaticRule, StaticRuleParameters, indicator_snapshot
    from viking_v2.rules.entry_filters import apply_buy_filters
    from viking_v2.services.session_cross import SessionCrossService, SessionPriceCache
    from viking_v2.trading.market import VN_TZ

    settings = tool.prepared_settings("PARTNER")
    params = StaticRuleParameters.from_dict(settings.rule_parameters)
    at = datetime(2026, 11, 4, 13, 59, tzinfo=VN_TZ)
    state = RuleStateStore(tmp_path / "entry-rules.json")
    state.sync_ema_watchlist(["VIX"], mode, now=at)
    service = SessionCrossService(SessionPriceCache(tmp_path / "entry-prices.json", MinuteBroker()), state)
    for minute, price in ((0, 95), (1, 104)):
        now = at + timedelta(minutes=minute)
        monkeypatch.setattr("time.time", lambda now=now: now.timestamp())
        bars = daily_bars(now, price)
        marks = indicator_snapshot(bars, params.buy_ema_fast, params.buy_ema_slow, params.rsi_period)
        cross = service.observe("VIX", mode, bars, marks, params, now, "HOSE")
    assert marks["buy_ema_fast_period"] == 3 and marks["buy_ema_slow_period"] == 6
    assert cross["state"] == "SESSION_ACTIVE"
    context = {**rule_context(bars, marks, cross), "symbol": "VIX"}
    rule = StaticRule(params)
    decision = rule.evaluate(context, portfolio())
    assert decision.action == "BUY"
    _, filtered = apply_buy_filters(rule, decision, context, portfolio(), {}, observed_at=now, exchange="HOSE")
    assert filtered.action == "BUY" and filtered.details["buy_window"]["start"] == "14:00"
    _, early = apply_buy_filters(rule, decision, context, portfolio(), {},
                                 observed_at=now - timedelta(minutes=1), exchange="HOSE")
    assert early.action == "WAIT" and early.reason == "BUY_WINDOW_WAIT"
    assert params.sell_ema_fast == settings.rule_parameters["sell_ema_fast"] == 3
    assert params.sell_ema_slow == settings.rule_parameters["sell_ema_slow"] == 6


@pytest.mark.parametrize("saved_sl,saved_trail", [(-2.5, 2.5), (-3.2, 3.1), (-2.8, 2.8)])
def test_preset_reentry_sl_and_trail_override_old_settings_without_touching_initial_sl(workspace, saved_sl, saved_trail):
    root, _old, _env = workspace
    saved = config.load_settings("PARTNER")
    saved.rule_parameters.update(reentry_sl_pct=saved_sl, normal_giveback_pct=saved_trail)
    config.save_settings(saved, "PARTNER")
    before = (root / "settings.json").read_bytes()
    merged = tool.prepared_settings("PARTNER")
    assert (root / "settings.json").read_bytes() == before
    assert merged.rule_parameters["reentry_sl_pct"] == -2.8
    assert merged.rule_parameters["normal_giveback_pct"] == 2.8
    assert merged.rule_parameters["initial_sl_pct"] == -4
    tool.apply_preset("PARTNER")
    assert config.load_settings("PARTNER").rule_parameters == merged.rule_parameters


@pytest.mark.parametrize("field,value", [
    ("reentry_sl_pct", -2.5), ("reentry_sl_pct", 2.8), ("reentry_sl_pct", "-2.8"),
    ("normal_giveback_pct", 2.5), ("normal_giveback_pct", -2.8), ("normal_giveback_pct", "2.8"),
])
def test_preset_rejects_wrong_sl_or_trail_without_writes(workspace, monkeypatch, tmp_path, field, value):
    root, _old, _env = workspace
    raw = json.loads(tool.PRESET_PATH.read_text(encoding="utf-8"))
    raw["rule_parameters"][field] = value
    preset = tmp_path / "wrong-sl-trail.json"
    preset.write_text(json.dumps(raw), encoding="utf-8")
    monkeypatch.setattr(tool, "PRESET_PATH", preset)
    before = (root / "settings.json").read_bytes()
    with pytest.raises(ValueError, match="Preset sai pham vi"):
        tool.apply_preset("PARTNER")
    assert (root / "settings.json").read_bytes() == before


@pytest.mark.parametrize("field,value", [
    ("sell_signal_use_ema", False), ("sell_signal_use_ema", 1),
    ("sell_signal_use_rsi", True), ("sell_signal_use_rsi", 0),
    ("sell_signal_use_rsi", "false"),
    ("sell_signal_require_ema_cross", True), ("sell_signal_require_ema_cross", 0),
    ("sell_signal_require_ema_cross", "false"),
])
def test_va_preset_rejects_wrong_e_filters_without_writes(workspace, monkeypatch, tmp_path, field, value):
    root, _old, _env = workspace
    raw = json.loads(tool.PRESET_PATH.read_text(encoding="utf-8"))
    raw["rule_parameters"][field] = value
    preset = tmp_path / "wrong-e-preset.json"
    preset.write_text(json.dumps(raw), encoding="utf-8")
    monkeypatch.setattr(tool, "PRESET_PATH", preset)
    before = (root / "settings.json").read_bytes()
    with pytest.raises(ValueError, match="Preset sai pham vi"):
        tool.apply_preset("PARTNER")
    assert (root / "settings.json").read_bytes() == before
    assert not list(root.glob("*.bak"))


def test_va_preset_enables_one_prior_session_without_resetting_memory(workspace):
    root, _old, _env = workspace
    settings = config.load_settings("PARTNER")
    settings.rule_parameters.update(buy_ema_cross_mode="SESSIONS", buy_ema_cross_sessions=7,
                                    buy_ema_va_lookback_enabled=True, buy_signal_session_cross_enabled=False)
    config.save_settings(settings, "PARTNER")
    state = RuleStateStore(root / "rule_state.json")
    from datetime import datetime
    from viking_v2.trading.market import VN_TZ
    state.sync_ema_watchlist(["IDC"], "REAL", now=datetime(2026, 10, 13, 14, tzinfo=VN_TZ))
    before = state.store.read()
    tool.apply_preset("PARTNER")
    saved = config.load_settings("PARTNER").rule_parameters
    assert saved["buy_ema_cross_mode"] == "VA"
    assert saved["buy_signal_session_cross_enabled"] is True
    assert saved["buy_ema_va_lookback_enabled"] is True
    assert saved["buy_ema_cross_sessions"] == 2
    assert state.store.read() == before


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
@pytest.mark.parametrize("day,cross_day,expected", [(20, 19, True), (20, 16, False), (19, 16, True)])
def test_va_preset_one_prior_session_matches_service_rule_and_preview(
        workspace, ui_root, tmp_path, monkeypatch, book, day, cross_day, expected):
    from datetime import datetime
    from types import SimpleNamespace
    import customtkinter as ctk
    from support.tests.signals import test_session_ema_cross as samples
    from viking_v2.dashboard.panels import DashboardPanelsMixin
    from viking_v2.rules.business import StaticRule, StaticRuleParameters, indicator_snapshot
    from viking_v2.services.session_cross import SessionCrossService, SessionPriceCache
    from viking_v2.trading.market import VN_TZ

    now = datetime(2026, 10, day, 14, 20, tzinfo=VN_TZ)
    crossed = now.replace(day=cross_day, hour=14, minute=10)
    monkeypatch.setattr(samples, "CROSS", crossed)
    monkeypatch.setattr("time.time", lambda: now.timestamp())
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: now)
    settings = tool.prepared_settings("PARTNER")
    params = StaticRuleParameters.from_dict(settings.rule_parameters)
    bars = [row for row in samples.daily_bars(now, 104)
            if datetime.fromtimestamp(row["time"], VN_TZ).weekday() < 5]
    for row in bars:
        if datetime.fromtimestamp(row["time"], VN_TZ).date() >= crossed.date():
            row["close"] = 104
    marks = indicator_snapshot(bars, params.buy_ema_fast, params.buy_ema_slow, params.rsi_period)
    marks.update(rsi=55, rsi_previous=50)  # Other BUY filters are explicitly satisfied.
    state = RuleStateStore(tmp_path / "lookback-rules.json")
    state.sync_ema_watchlist(["VIX"], book, now=now)
    broker = samples.MinuteBroker()
    service = SessionCrossService(SessionPriceCache(tmp_path / "prices.json", broker), state)
    cross = service.observe("VIX", book, bars, marks, params, now, "HOSE")
    assert cross["valid"] is expected
    assert cross["lookback_started_at"][:10] == f"2026-10-{19 if day == 20 else 16}"
    assert cross["expires_at"] == 0  # VA retains the verified crossing until consumed.
    assert all(datetime.fromtimestamp(call[2], VN_TZ).date().isoformat() >= cross["lookback_started_at"][:10]
               for call in broker.calls)
    if expected:
        assert cross["cross_at"][:10] == crossed.date().isoformat()
    context = {**samples.rule_context(bars, marks, cross), "symbol": "VIX"}
    decision = StaticRule(params).evaluate(context, samples.portfolio())
    assert (decision.action == "BUY") is expected

    top = ctk.CTkToplevel(ui_root)
    view = DashboardPanelsMixin()
    view.settings = settings
    view.symbol, view.mode = SimpleNamespace(get=lambda: "VIX"), SimpleNamespace(get=lambda: book)
    view._build_order_preview_tab(top)
    view._alternate_ema_history = lambda _: {}
    try:
        assert view.preview_rule_cross_title.cget("text") == "LÙI 1 PHIÊN"
        view._render_ema_cross_preview({"ema_cross": cross, "indicators": marks})
        assert view.preview_rule_cross_title.cget("text") == "LÙI 1 PHIÊN"
        assert view.preview_ema_entry_gate._viking_status_icon[0] == ("✓" if expected else "×")
        assert "hôm nay + 1 phiên giao dịch trước" in view._preview_ema_scope_hint
        view.preview_ema_view_swap.invoke()
        assert view.preview_rule_cross_title.cget("text") == "TỔNG TỪ KHI THEO DÕI"
        assert settings.rule_parameters["buy_ema_cross_mode"] == "VA"
    finally:
        top.destroy()


@pytest.mark.parametrize("name", ["execution.lock", "market-worker.lock"])
def test_running_app_or_daemon_refuses_preset_without_writing_settings(workspace, name):
    root, _old, _env = workspace
    lease = AccountLease(root, name)
    try:
        original = (root / "settings.json").read_bytes()
        with pytest.raises(RuntimeError):
            tool.apply_preset("PARTNER")
        assert (root / "settings.json").read_bytes() == original
        assert list(root.glob("*.bak")) == []
    finally:
        lease.close()


def test_corrupt_settings_are_not_replaced_with_defaults(workspace):
    root, _old, _env = workspace
    (root / "settings.json").write_text("invalid-json", encoding="utf-8")
    with pytest.raises(ValueError):
        tool.apply_preset("PARTNER")
    assert (root / "settings.json").read_text(encoding="utf-8") == "invalid-json"
    assert list(root.glob("*.bak")) == []


def test_canceled_prompt_never_applies_settings(workspace, monkeypatch):
    root, _old, _env = workspace
    monkeypatch.setattr("sys.argv", ["apply_va_preset.py", "--account", "PARTNER"])
    monkeypatch.setattr("builtins.input", lambda *_args: "n")
    original = (root / "settings.json").read_bytes()
    assert tool.main() == 0
    assert (root / "settings.json").read_bytes() == original
    assert list(root.glob("*.bak")) == []


@pytest.mark.parametrize("telegram_enabled", [False, True])
@pytest.mark.parametrize("window_enabled", [False, True])
def test_signal_opt_in_changes_only_agreed_intervals_and_keeps_buy_guards(
    workspace, telegram_enabled, window_enabled,
):
    root, _old, env = workspace
    current = config.load_settings("PARTNER")
    current.telegram_enabled = telegram_enabled
    current.telegram_replay_missed = True
    current.telegram_buy_batch_minutes = 7
    current.telegram_buy_delivery_mode = "BATCH"
    current.telegram_notifications["protect"] = True
    current.telegram_cooldown_minutes["blocked_buy"] = 12
    current.rule_parameters.update(buy_window_enabled=window_enabled, buy_window_start="13:45")
    config.save_settings(current, "PARTNER")
    env_before = env.read_bytes()
    tool.apply_preset("PARTNER")
    saved = config.load_settings("PARTNER")
    assert saved.telegram_enabled is True
    assert saved.telegram_replay_missed is False
    assert saved.telegram_chat_id == current.telegram_chat_id
    assert saved.telegram_token_env == current.telegram_token_env
    assert saved.telegram_buy_batch_minutes == 7
    assert saved.telegram_buy_delivery_mode == "IMMEDIATE"
    assert saved.telegram_notifications == config.TELEGRAM_NOTIFICATION_DEFAULTS
    assert saved.telegram_cooldown_minutes == {
        **current.telegram_cooldown_minutes, "blocked_buy": 60, "buy_lost": 60, "system": 30,
    }
    assert saved.rule_parameters["buy_window_enabled"] is True
    assert saved.rule_parameters["buy_window_start"] == "14:00"
    assert env.read_bytes() == env_before
    assert (root / "runtime_config.json").read_bytes() == b"existing runtime must stay identical"


def test_preset_details_are_reviewed_before_confirmation_without_writes(workspace, monkeypatch, capsys):
    root, _old, _env = workspace
    monkeypatch.setattr("sys.argv", ["apply_va_preset.py", "--account", "PARTNER"])
    original = (root / "settings.json").read_bytes()

    def review_then_cancel(prompt):
        review = capsys.readouterr().out
        assert "MSN 16 / VIX 12 / VPB 15 / IDC 17 trieu" in review
        assert "[IDC] 17 trieu = 60 - 16 - 12 - 15" in review
        assert "MAX LENH 1" in review and "P1 override 100%" in review
        assert "[SL/TRAIL] SL vao lai -2.8%; ARM lui lai 2.8 diem %" in review
        assert "LAP DUOI ARM OFF" in review
        assert "DYNAMIC giu buoc % gia" in review
        assert "[E] AUTO" in review and "[GIU] API, token" in review
        assert "TIN HIEU ON" in review and "E ALERT ON" in review
        assert "PROTECT ON" in review and "khong thay doi cong tac bao ve" in review
        assert "[TIN HIEU] Gui ngay" in review and "khong doi gio mua" in review
        assert "BUY gui ngay (co the chon GOM TIN trong app)" in review
        assert "Telegram ON; GUI BU TIN CU OFF" in review
        assert "cong tac Telegram tong" not in review
        assert "gian 60 phut/ma/so" in review and "[HE THONG] Gian canh bao 30 phut" in review
        assert "[TRACE] ON, 2 phut/lan tu 14:00 den 14:30; gom ca moc cuoi" in review
        assert "MSN, VIX, VPB, IDC, HCM, CTS, QCG: 16 mau/ma/so, 112 mau/7 ma/so; ke ca KHONG BUY" in review
        assert "App chay suot khung gio" in review and "LAM MOI" in review
        assert "local-chat-only" not in review and "LOCAL_TOKEN_KEY" not in review
        assert "[y/N]" in prompt
        assert (root / "settings.json").read_bytes() == original
        return "n"

    monkeypatch.setattr("builtins.input", review_then_cancel)
    assert tool.main() == 0
    assert (root / "settings.json").read_bytes() == original
    assert list(root.glob("*.bak")) == []


@pytest.mark.parametrize("mode", ["PAPER", "REAL"])
@pytest.mark.parametrize("capital", [60_000_000, 100_000_000])
@pytest.mark.parametrize("symbol,envelope", [("MSN", 16_000_000), ("VIX", 12_000_000),
                                              ("VPB", 15_000_000), ("IDC", 17_000_000)])
def test_preset_budgets_use_existing_real_and_paper_calculator(workspace, mode, capital, symbol, envelope):
    root, _old, _env = workspace
    settings = tool.prepared_settings("PARTNER")
    builder = PortfolioContextBuilder(OrderQueue(root / "test_orders.json"),
                                      TradeStateStore(root / "test_trades.json"),
                                      RuleStateStore(root / "test_rule.json"), lambda: .00045)
    result = builder.build(symbol, execution_mode=mode,
                           balance={"equity": capital, "availableCash": capital},
                           positions=[], tick={"ask": 20, "ceiling_price": 21.4},
                           exposure=settings.market_phase_override_exposure_pct / 100,
                           max_positions=settings.rule_parameters["max_positions"],
                           priority_symbols=settings.priority_symbols,
                           priority_capital_enabled=settings.priority_capital_enabled,
                           priority_total_capital=settings.priority_total_capital,
                           priority_allocations=settings.priority_allocations,
                           budget_only=True)
    assert result["order_budget"] == pytest.approx(envelope / 1.00045)
    assert result["minimum_order_room"] <= envelope


@pytest.mark.parametrize("cash,expected", [(60_000_000, 17_000_000), (47_000_000, 17_000_000),
                                         (40_000_000, 17_000_000), (4_000_000, 4_000_000), (0, 0)])
def test_first_buy_idc_uses_own_cap_and_remaining_cash_without_reserving_other_symbols(workspace, cash, expected):
    root, _old, _env = workspace
    settings = tool.prepared_settings("PARTNER")
    builder = PortfolioContextBuilder(OrderQueue(root / "idc_orders.json"),
                                      TradeStateStore(root / "idc_trades.json"),
                                      RuleStateStore(root / "idc_rules.json"), lambda: .00045)
    result = builder.build("IDC", execution_mode="PAPER",
                           balance={"equity": 60_000_000, "availableCash": cash},
                           positions=[], tick={"ask": 20, "ceiling_price": 21.4},
                           exposure=1, max_positions=4,
                           priority_symbols=settings.priority_symbols,
                           priority_capital_enabled=True, priority_total_capital=settings.priority_total_capital,
                           priority_allocations=settings.priority_allocations, budget_only=True)
    assert result["order_budget"] == pytest.approx(expected / 1.00045)
    assert result["order_budget"] * 1.00045 <= min(17_000_000, cash) + .01


@pytest.mark.parametrize("mode,fee", [("PAPER", .00045), ("REAL", .0012)])
@pytest.mark.parametrize("ceiling,quantity", [(79.3, 200), (80.0, 100)])
def test_new_msn_cap_sizes_market_shares_by_ceiling_including_fee(workspace, mode, fee, ceiling, quantity):
    root, _old, _env = workspace
    settings = tool.prepared_settings("PARTNER")
    builder = PortfolioContextBuilder(OrderQueue(root / "msn_orders.json"),
                                      TradeStateStore(root / "msn_trades.json"),
                                      RuleStateStore(root / "msn_rules.json"), lambda: fee)
    context = builder.build("MSN", execution_mode=mode,
                            balance={"equity": 50_000_000, "availableCash": 50_000_000},
                            positions=[], tick={"ask": 74.2, "ceiling_price": ceiling},
                            exposure=1, max_positions=4,
                            priority_symbols=settings.priority_symbols,
                            priority_capital_enabled=True, priority_total_capital=settings.priority_total_capital,
                            priority_allocations=settings.priority_allocations, budget_only=True)
    sizing = size_buy_order(budget_vnd=context["order_budget"],
                            price_board=context["buy_budget_price"],
                            available_cash=context["available_cash"], nav=context["nav"],
                            minimum_order_room_vnd=context["minimum_order_room"], buy_fee_rate=fee)
    assert sizing.quantity == quantity
    assert sizing.quantity * ceiling * 1000 * (1 + fee) <= 16_000_000
    assert context["priority_capital"]["reserved_cash"] == 0


def test_review_reads_allocation_from_preset_instead_of_stale_fixed_text(workspace, monkeypatch, tmp_path, capsys):
    root, _old, _env = workspace
    raw = json.loads(tool.PRESET_PATH.read_text(encoding="utf-8"))
    raw["priority_allocations"]["MSN"]["limit_vnd"] = 17_000_000
    raw["priority_allocations"]["VIX"]["limit_vnd"] = 11_000_000
    preset = tmp_path / "adjusted-preset.json"
    preset.write_text(json.dumps(raw), encoding="utf-8")
    monkeypatch.setattr(tool, "PRESET_PATH", preset)
    monkeypatch.setattr("sys.argv", ["apply_va_preset.py", "--account", "PARTNER"])
    monkeypatch.setattr("builtins.input", lambda *_args: "n")
    original = (root / "settings.json").read_bytes()
    assert tool.main() == 0
    review = capsys.readouterr().out
    assert "MSN 17 / VIX 11 / VPB 15 / IDC 17 trieu" in review
    assert "[IDC] 17 trieu = 60 - 17 - 11 - 15" in review
    assert (root / "settings.json").read_bytes() == original
    assert not list(root.glob("*.bak"))


@pytest.mark.parametrize("old_modes", [[], ["TP"], ["NORMAL"], ["TP", "NORMAL", "IND_EXIT"]])
def test_preset_enables_e_without_disabling_other_exit_flags(workspace, old_modes):
    _root, _old, _env = workspace
    current = config.load_settings("PARTNER")
    current.bot_em_modes = old_modes.copy()
    current.bot_sl_enabled = False
    config.save_settings(current, "PARTNER")
    tool.apply_preset("PARTNER")
    saved = config.load_settings("PARTNER")
    assert saved.bot_em_modes == list(dict.fromkeys([*old_modes, "TP", "IND_EXIT"]))
    assert saved.bot_sl_enabled is False
    assert saved.rule_parameters["indicator_exit_policy"] == "AUTO"


@pytest.mark.parametrize("extra", [
    {"telegram_enabled": False},
    {"telegram_enabled": 1},
    {"telegram_replay_missed": True},
    {"telegram_replay_missed": 0},
    {"paper_mode": True},
    {"rule_parameters": {"max_positions": 4, "indicator_exit_policy": "AUTO", "initial_sl_pct": -9}},
    {"bot_em_modes": ["NORMAL", "IND_EXIT"]},
    {"rule_parameters": {"max_positions": 4, "indicator_exit_policy": "ALERT"}},
    {"telegram_notifications": {"blocked_buy": True, "protect": True, "closed": True}},
    {"telegram_notifications": {"blocked_buy": True, "protect": False}},
    {"telegram_notifications": {"blocked_buy": True, "protect": "true"}},
    {"telegram_notifications": {"blocked_buy": True, "protect": 1}},
    {"telegram_notifications": {"blocked_buy": False}},
    {"telegram_notifications": {"blocked_buy": "true"}},
    {"telegram_notifications": {"blocked_buy": 1}},
    {"telegram_notifications": None},
    {"telegram_cooldown_minutes": {"blocked_buy": 60, "system": 15}},
    {"telegram_cooldown_minutes": {"blocked_buy": 30, "system": 30}},
    {"telegram_cooldown_minutes": {"blocked_buy": 60, "system": 30, "protect": 0}},
    {"telegram_cooldown_minutes": {"blocked_buy": 60.0, "system": 30}},
    {"telegram_cooldown_minutes": None},
    {"telegram_buy_delivery_mode": "BATCH"},
    {"telegram_buy_delivery_mode": None},
])
def test_preset_rejects_unagreed_setting_fields_without_writes(workspace, monkeypatch, tmp_path, extra):
    root, _old, _env = workspace
    raw = json.loads(tool.PRESET_PATH.read_text(encoding="utf-8"))
    raw.update(extra)
    preset = tmp_path / "bad-preset.json"
    preset.write_text(json.dumps(raw), encoding="utf-8")
    monkeypatch.setattr(tool, "PRESET_PATH", preset)
    original = (root / "settings.json").read_bytes()
    with pytest.raises(ValueError, match="Preset sai pham vi"):
        tool.apply_preset("PARTNER")
    assert (root / "settings.json").read_bytes() == original
    assert not list(root.glob("*.bak"))


def test_portable_preset_contains_no_secrets_or_runtime_fields():
    raw = json.loads(tool.PRESET_PATH.read_text(encoding="utf-8"))
    assert set(raw) == tool.PRESET_FIELDS
    assert not any(word in tool.PRESET_PATH.read_text(encoding="utf-8").lower()
                   for word in ("token", "api_key", "secret", "chat_id"))


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("bot_on", [False, True])
def test_actual_va_preset_captures_all_watched_symbols_at_all_sixteen_slots_without_buy(
    workspace, ui_root, tmp_path, monkeypatch, mode, bot_on,
):
    from copy import deepcopy
    from datetime import datetime, timedelta
    from openpyxl import load_workbook
    from viking_v2.dashboard.windows import HistoryPopup
    from viking_v2.services.indicator_comparison import DNSEIndicatorNormalizer
    from viking_v2.services.signal_trace import SignalTraceStore
    from viking_v2.trading.market import VN_TZ
    from support.tests.signals.test_signal_trace import status

    root, _old, _env = workspace
    tool.apply_preset("PARTNER")
    configured = config.load_settings("PARTNER")
    assert configured.watchlist == ["MSN", "VIX", "VPB", "IDC", "HCM", "CTS", "QCG"]
    assert configured.priority_symbols == configured.watchlist
    store = SignalTraceStore(tmp_path / "trace.sqlite3")
    start = datetime(2026, 10, 12, 14, 0, 2, tzinfo=VN_TZ)
    settings_before = (root / "settings.json").read_bytes()
    for index in range(16):
        observed = start + timedelta(minutes=index * 2)
        source = status(observed, mode=mode, signal="", rsi=65)
        template = source["decisions_by_mode"][mode]["IDC"]
        source["bot_enabled"] = bot_on
        source["active_symbols"] = configured.watchlist
        source["decisions_by_mode"][mode] = {
            symbol: {**deepcopy(template), "symbol": symbol} for symbol in configured.watchlist
        }
        source["ticks"] = {
            symbol: {"symbol": symbol, "price": 35.2, "source": "WS", "timestamp": observed.timestamp()}
            for symbol in configured.watchlist
        }
        before = deepcopy(source)
        assert store.capture(source, configured, active_mode=mode, now=observed) == 7
        assert SignalTraceStore(store.path).capture(source, configured, active_mode=mode, now=observed) == 0
        assert source == before
    rows = store.read()
    assert len(rows) == 112 and all(row["bot_on"] is bot_on for row in rows)
    assert all(row["rule_action"] == "WAIT" and row["entry"] is False for row in rows)
    expected = {(start + timedelta(minutes=index * 2)).replace(second=0).isoformat() for index in range(16)}
    for symbol in configured.watchlist:
        assert {row["scheduled_at"] for row in rows if row["symbol"] == symbol} == expected
    assert (root / "settings.json").read_bytes() == settings_before
    assert (root / "pending_orders.json").read_bytes() == b"existing runtime must stay identical"
    popup = HistoryPopup(
        ui_root, lambda _mode: [], signals_provider=lambda: [], trace_store=store,
        indicator_normalizer=DNSEIndicatorNormalizer(tmp_path / "market_bars.json"),
    )
    try:
        tree = popup.signal_tree
        assert len(tree.get_children("day:2026-10-12")) == 7
        assert tree.set("day:2026-10-12", "display_signal") == "0 sự kiện"
        assert tree.set("day:2026-10-12", "suggestion") == "112 mẫu"
        for symbol in configured.watchlist:
            leaves = tree.get_children(f"symbol:2026-10-12:{symbol}")
            assert len(leaves) == 16
            assert all(tree.set(leaf, "display_signal") == "ĐỊNH KỲ" for leaf in leaves)
        export_path = tmp_path / "va-trace.xlsx"
        monkeypatch.setattr("viking_v2.dashboard.windows.filedialog.asksaveasfilename", lambda **_kw: str(export_path))
        popup._export_signals()
        workbook = load_workbook(export_path)
        try:
            assert workbook["TRACE"].max_row == workbook["DNSE GỐC"].max_row == 113
        finally:
            workbook.close()
    finally:
        popup.close()
