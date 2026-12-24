"""Product acceptance: price signals without financial ledgers or transports."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from viking_v2 import config
from viking_v2.rules.business import StaticRule, StaticRuleParameters
from viking_v2.rules.state import RuleStateStore
from viking_v2.services.signal_tracking import (
    DIGEST_SECONDS, TELEGRAM_DIGEST_LIMIT, SignalEngine, SignalTrackingStore,
    deliver_signal, digest_due_at, viking_strategy,
)
from viking_v2.trading.market import VN_TZ


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "VIKING_MODE", True)
    settings = config.AppSettings.from_dict({"signal_mode": "REALTIME", "bot_sl_enabled": True,
        "bot_em_modes": ["TP", "IND_EXIT"], "rule_parameters": {
            "buy_signal_use_rsi": False, "buy_signal_require_ema_cross": False,
            "buy_window_enabled": False, "buy_confirmation_enabled": False,
            "whipsaw_enabled": False, "sell_signal_use_rsi": False,
            "sell_signal_require_ema_cross": False, "take_profit_pct": 9, "take_profit_sell_pct": 35}})
    store = SignalTrackingStore(tmp_path)
    store.set_enabled(True)
    engine = SignalEngine(store, RuleStateStore(tmp_path / "signal_rules.json"))
    now = datetime(2026, 11, 11, 14, 5, tzinfo=VN_TZ).timestamp()
    return SimpleNamespace(settings=settings, store=store, engine=engine, now=now, root=tmp_path)


def sample(desk, *, symbol="VPB", price=10, buy=True, sell=False, ready=True,
           cross_id=None, closed_bars=(), **marks):
    indicators = dict(sample_count=100, signal_ready=ready, buy_ema_fast=11 if buy else 9,
        buy_ema_slow=10, sell_ema_fast=9 if sell else 11, sell_ema_slow=10,
        buy_ema_fast_period=3, buy_ema_slow_period=6, sell_ema_fast_period=3, sell_ema_slow_period=6,
        rsi=60, rsi_previous=50, **marks)
    context = dict(symbol=symbol, market_phase="OPEN", exchange="HOSE", signal_mode="REALTIME",
        indicator_snapshot=indicators, previous_indicators=indicators,
        confirmed_market_state="UPTREND", entry_allowed=True,
        bars=[*closed_bars, dict(time="2026-11-11", close=price, high=price, low=price, open=price,
                                 volume=100000, closed=False)])
    if cross_id:
        context["session_ema_cross"] = {"session": True, "ready": True, "valid": True,
                                        "state": "SESSION_ACTIVE", "cross_id": cross_id}
    tick = dict(symbol=symbol, price=price, timestamp=desk.now, boardId="G1", source="WS")
    return context, tick


def step(desk, **kwargs):
    context, tick = sample(desk, **kwargs)
    result = desk.engine.process(context, desk.settings, tick, now=desk.now, working_dates=["2026-11-11"])
    desk.now += 1
    return result


def follow(desk):
    key = desk.store.records()[0]["id"]
    desk.store.transition([key], "FOLLOW", now=desk.now)
    return key


def test_signal_preview_reads_committed_snapshot_while_another_writer_holds_lock(desk):
    step(desk)
    writer = sqlite3.connect(desk.store.database.path, isolation_level=None)
    try:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE documents SET payload = ? WHERE name = ?", ('{}', 'signal_tracking.json'))
        snapshot = desk.store.read()
        assert snapshot["scan_enabled"] and len(desk.store.records(snapshot)) == 1
    finally:
        writer.rollback()
        writer.close()


def test_fifty_symbols_use_one_blackbox_four_buys_only_selected_exits(desk):
    for i in range(50):
        step(desk, symbol=f"TEST{i}", buy=i < 4)
    assert len(desk.store.records()) == 4
    selected = [row["id"] for row in desk.store.records()[:2]]
    desk.store.transition(selected, "FOLLOW", now=desk.now)
    for row in desk.store.records():
        step(desk, symbol=row["symbol"], sell=True)
    raw = desk.store.read()
    assert len([e for e in raw["outbox"].values() if e["kind"] == "BUY"]) == 4
    exits = [e for e in raw["outbox"].values() if e["kind"] == "E"]
    assert {e["signal_id"] for e in exits} == set(selected)
    assert all(row["status"] == "CLOSED" and row["close_reason"] == "E" for row in desk.store.records())
    assert not (desk.root / "pending_orders.json").exists()
    assert not (desk.root / "paper_state.json").exists()


def test_cash_slots_and_orders_are_irrelevant_but_whipsaw_and_indicators_still_apply(desk):
    context, _ = sample(desk)
    empty_account = dict(available_capital=0, available_cash=0, entry_slot_available=False,
        open_positions=999, pending_buy=True, entry_orders_available=False, loss_blocked=True)
    rule = StaticRule(StaticRuleParameters.from_dict(desk.settings.rule_parameters))
    assert rule.evaluate(context, empty_account).action == "WAIT"
    assert rule.evaluate(context, empty_account, signal_only=True).action == "BUY"
    context["indicator_snapshot"]["buy_ema_fast"] = 9
    assert rule.evaluate(context, {}, signal_only=True).action == "WAIT"
    context, _ = sample(desk)
    whipsaw = StaticRule(StaticRuleParameters.from_dict({**desk.settings.rule_parameters,
        "whipsaw_enabled": True, "whipsaw_n": 1}))
    context["bars"] = [dict(time=f"2026-11-{i:02}", close=10 + (-1)**i) for i in range(1, 25)]
    # Signal-only follows the same technical reason as a funded account.
    normal = whipsaw.evaluate(context, dict(available_capital=1000000))
    signal = whipsaw.evaluate(context, {}, signal_only=True)
    assert signal.reason == normal.reason


def test_late_follow_pause_and_restart_preserve_price_high_and_configuration(desk):
    step(desk)
    original = desk.store.records()[0]
    step(desk, price=11)
    key = follow(desk)
    desk.store.transition([key], "PAUSE", now=desk.now)
    step(desk, price=12)
    assert not [e for e in desk.store.read()["outbox"].values() if e["kind"] != "BUY"]
    desk.store = SignalTrackingStore(desk.root)
    desk.engine = SignalEngine(desk.store, RuleStateStore(desk.root / "signal_rules.json"))
    desk.settings.rule_parameters["take_profit_pct"] = 99
    desk.store.transition([key], "FOLLOW", now=desk.now)
    step(desk, price=11)
    row = desk.store.records()[0]
    assert row["id"] == key and row["entry_price"] == original["entry_price"] == 10
    assert row["peak_price"] == 12 and row["last_exit"] == "TP"
    assert row["strategy"]["rule_parameters"]["take_profit_pct"] == 9
    assert row["status"] == "FOLLOWING"


def test_tp_keeps_tracking_and_ema_closes_the_simulation(desk):
    step(desk)
    key = follow(desk)
    step(desk, price=11)
    for _ in range(5):
        step(desk, price=11)
    assert desk.store.open_for("VPB")["reported"] == {"TP": 1}
    step(desk, price=10.5, sell=True)
    for _ in range(5):
        step(desk, price=10.5, sell=True)
    events = list(desk.store.read()["outbox"].values())
    assert [e["kind"] for e in events].count("TP") == 0
    assert [e["kind"] for e in events].count("E") == 1
    row = desk.store.records()[0]
    assert [event["kind"] for event in row["protection_history"]] == ["TP"]
    assert row["status"] == "CLOSED" and row["reported"] == {"TP": 1, "E": 1}
    assert row["close_reason"] == "E" and row["last_price"] == 10.5
    assert row["metrics"]["indicator_exit_state"]["filled_episode"] == 0
    closed = deepcopy(row)
    desk.store.transition([key], "FOLLOW", now=desk.now)
    desk.store.transition([key], "EXIT", now=desk.now)
    step(desk)
    assert desk.store.records() == [closed]  # Old level cannot become another BUY.
    step(desk, buy=False)
    step(desk, buy=True)
    assert len(desk.store.records()) == 2


def test_removed_watchlist_symbol_keeps_its_exit_tracking(desk):
    step(desk)
    follow(desk)
    context, tick = sample(desk, sell=True)
    context["entry_allowed"] = False
    desk.settings.watchlist = []
    desk.engine.process(context, desk.settings, tick, now=desk.now)
    assert desk.store.symbols() == []
    assert desk.store.records()[0]["close_reason"] == "E"


@pytest.mark.parametrize("fault", ["stale", "unknown", "other_symbol", "outside", "bucket"])
def test_bad_observations_do_not_create_cancel_or_replace_signals(desk, fault):
    step(desk)
    follow(desk)
    before = deepcopy(desk.store.records())
    context, tick = sample(desk, sell=True)
    if fault == "stale":
        tick["timestamp"] -= 1000
    elif fault == "unknown":
        context["market_phase"] = "CALENDAR_UNKNOWN"
    elif fault == "other_symbol":
        tick["symbol"] = "OTHER"
    elif fault == "outside":
        context["market_phase"] = "CLOSED"
    else:
        context["indicator_snapshot"]["signal_ready"] = False
    desk.engine.process(context, desk.settings, tick, now=desk.now)
    if fault == "bucket":
        row = desk.store.records()[0]
        assert row["id"] == before[0]["id"] and row["status"] == "FOLLOWING" and not row["last_exit"]
    else:
        assert desk.store.records() == before


def test_delivery_retry_shared_lease_and_old_callback_cannot_resurrect(desk):
    step(desk)
    desk.now += DIGEST_SECONDS
    calls = []
    class Client:
        def send_message(self, chat, text):
            calls.append(text)
            raise TimeoutError()
    with pytest.raises(TimeoutError):
        deliver_signal(desk.store, Client(), "offline", now=desk.now)
    desk.now += 31
    step(desk)
    claim = desk.store.claim(now=desk.now, destination="offline")
    assert claim
    assert SignalTrackingStore(desk.root).claim(now=desk.now) is None
    desk.store.finish(claim, success=False, now=desk.now)
    # A stale completion from the first lease cannot steal the retry's receipt.
    desk.now += 31
    step(desk)
    later = desk.store.claim(now=desk.now, destination="offline")
    assert later
    desk.store.finish(claim, success=True, now=desk.now)
    assert desk.store.valid_claim(later, now=desk.now)
    desk.store.finish(later, success=True, message_id=42, now=desk.now)
    assert desk.store.read()["outbox"][later["id"]]["message_id"] == 42
    row = desk.store.records()[0]
    desk.store.transition([row["id"]], "EXIT", now=desk.now)
    desk.store.finish(claim, success=True, now=desk.now)
    assert desk.store.claim(now=desk.now + 100) is None


def test_paused_simulation_closes_without_sending_exit_notice(desk):
    step(desk)
    key = follow(desk)
    desk.store.transition([key], "PAUSE", now=desk.now)
    step(desk, buy=False, sell=True, price=10.25)
    desk.store.transition([key], "FOLLOW", now=desk.now)
    row = desk.store.records()[0]
    assert row["status"] == "CLOSED" and row["last_price"] == 10.25
    assert [event["kind"] for event in desk.store.read()["outbox"].values()] == ["BUY"]


def test_arm_reuses_formula_and_recovers_new_round_without_share_counts(desk):
    desk.settings.bot_em_modes = ["NORMAL"]
    desk.settings.rule_parameters.update(normal_dynamic_enabled=False, normal_arm_pct=4.5,
        normal_giveback_pct=2.8, normal_sell_pct=35, normal_repeat_enabled=True)
    step(desk)
    follow(desk)
    for price in (11, 11, 10.65, 10.6, 11.2, 10.8):
        step(desk, price=price)
    row = desk.store.records()[0]
    assert [event["kind"] for event in row["protection_history"]] == ["ARM", "ARM"]
    assert {event["kind"] for event in desk.store.read()["outbox"].values()} == {"BUY"}
    assert row["status"] == "FOLLOWING" and "quantity" not in row["metrics"]


def test_real_preset_buy_window_and_separate_sell_pair(desk):
    desk.settings.rule_parameters.update(buy_window_enabled=True, buy_window_start="14:00")
    desk.now = datetime(2026, 11, 11, 13, 55, tzinfo=VN_TZ).timestamp()
    assert step(desk).action == "WAIT"
    assert desk.store.records() == []
    desk.now = datetime(2026, 11, 11, 14, 5, tzinfo=VN_TZ).timestamp()
    assert step(desk).action == "BUY"
    follow(desk)
    step(desk, buy=True, sell=True)
    assert desk.store.records()[0]["last_exit"] == "E"


def test_restart_dedup_uses_real_cross_identity_and_does_not_reopen_old_cross(desk):
    desk.settings.rule_parameters.update(buy_signal_require_ema_cross=True,
        buy_signal_session_cross_enabled=True)
    def crossing(cross):
        context, tick = sample(desk)
        context["session_ema_cross"] = {"session": True, "state": "SESSION_ACTIVE", "valid": True,
            "ready": True, "cross_id": cross, "tracking_version": 2}
        desk.engine.process(context, desk.settings, tick, now=desk.now)
        desk.now += 1
    crossing("FIRST")
    key = follow(desk)
    desk.store.transition([key], "EXIT", now=desk.now)
    desk.engine = SignalEngine(SignalTrackingStore(desk.root), RuleStateStore(desk.root / "signal_rules.json"))
    crossing("FIRST")
    assert len(desk.store.records()) == 1
    crossing("SECOND")
    assert len(desk.store.records()) == 2


def test_stale_decision_and_unknown_evidence_never_authorize_old_exit(desk):
    step(desk)
    follow(desk)
    desk.store.set_enabled(False)
    step(desk, sell=True)
    desk.store.set_enabled(True)
    context, tick = sample(desk, sell=True)
    context["observation_time"] = datetime.fromtimestamp(desk.now - 1000, VN_TZ).isoformat()
    before = deepcopy(desk.store.records())
    assert desk.engine.process(context, desk.settings, tick, now=desk.now) is None
    assert desk.store.records() == before
    context.pop("observation_time")
    context["indicator_snapshot"]["sell_ema_fast"] = None
    desk.engine.process(context, desk.settings, tick, now=desk.now)
    row = desk.store.records()[0]
    assert row["metrics"]["indicator_exit_state"]["active"]
    assert row["status"] == "FOLLOWING"
    assert not any(event["kind"] == "E" for event in desk.store.read()["outbox"].values())


@pytest.mark.parametrize(("price", "reason"), [(9.5, "SL"), (10.3, "E")])
def test_terminal_notice_retries_after_restart_with_the_frozen_price(desk, price, reason):
    step(desk)
    key = follow(desk)
    exit_at = desk.now
    step(desk, buy=False, sell=True, price=price)
    closed = deepcopy(desk.store.records()[0])
    assert closed["id"] == key and closed["status"] == "CLOSED"
    assert closed["close_reason"] == reason and closed["closed_at"] == exit_at
    claim = desk.store.claim(now=desk.now, destination="offline")
    assert claim["kind"] == reason and claim["terminal"] and claim["price"] == price
    assert not desk.store.eligible(claim, closed, desk.now + 86400)
    desk.store.finish(claim, success=False, now=desk.now)
    desk.store = SignalTrackingStore(desk.root)
    desk.engine = SignalEngine(desk.store, RuleStateStore(desk.root / "signal_rules.json"))
    step(desk, buy=False, sell=False, price=12)
    assert desk.store.records() == [closed]
    desk.now = max(desk.now + 31, digest_due_at(exit_at))
    sent = []
    client = SimpleNamespace(send_message=lambda chat, message: sent.append(message))
    assert deliver_signal(desk.store, client, "offline", now=desk.now)
    assert f"{price * 1000:,.0f}đ · {(price / 10 - 1) * 100:+.2f}%" in sent[0]
    assert "Đã EXIT" in sent[0] and "THOÁT (EXIT)" in sent[0]
    assert not deliver_signal(desk.store, client, "offline", now=desk.now)


def test_legacy_reported_ema_closes_on_fresh_evidence_without_sending_again(desk):
    step(desk)
    key = follow(desk)
    desk.store.set_enabled(False)
    step(desk, buy=False, sell=True, price=10.3)
    with desk.store.database:
        raw = desk.store.read()
        row = raw["signals"][key]
        episode = row["metrics"]["indicator_exit_state"]["episode"]
        row["reported"]["E"] = episode
        event_id = desk.store.enqueue(raw, row, "E", str(episode), desk.now)
        raw["outbox"][event_id]["sent_at"] = desk.now
        desk.store.store.write(raw)
    desk.store.set_enabled(True)
    step(desk, buy=False, sell=True, price=10.2)
    row = desk.store.records()[0]
    assert row["status"] == "CLOSED" and row["last_price"] == 10.2
    assert desk.store.claim(now=desk.now) is None


def test_delivery_uses_reference_message_and_never_order_or_fill_language(desk):
    step(desk)
    desk.now += DIGEST_SECONDS
    sent = []
    class Client:
        def send_message(self, chat, text):
            sent.append(text)
            return {"message_id": 123}
    assert deliver_signal(desk.store, Client(), "offline", now=desk.now)
    assert not deliver_signal(desk.store, Client(), "offline", now=desk.now)
    assert "VIKING · TÍN HIỆU THAM CHIẾU" in sent[0] and "VPB · 10,000đ" in sent[0]
    assert all(word not in sent[0] for word in ("KHỚP", "PNL", "CANCELLED", " CP"))


def test_buy_batch_groups_first_nine_signals_and_survives_restart(desk):
    sent = []

    def send(chat, text):
        sent.append(text)
        return {"message_id": 42}

    client = SimpleNamespace(send_message=send)
    first = desk.now
    symbols = ("BSI", "CMG", "PAN", "SHB", "SAB", "GEE", "PNJ", "HAG", "DSE")
    for symbol in symbols:
        step(desk, symbol=symbol, price=28.2)
    due = digest_due_at(first)
    assert not deliver_signal(desk.store, client, "offline", now=due - 0.1)
    assert len(desk.store.records()) == len(symbols)
    desk.store = SignalTrackingStore(desk.root)
    assert deliver_signal(desk.store, client, "offline", now=due)
    assert len(sent) == 1 and "VÀO (BUY) · 9 mã" in sent[0]
    assert all(f"\n{symbol} · 28,200đ" in sent[0] for symbol in symbols)
    assert {event["message_id"] for event in desk.store.read()["outbox"].values()} == {42}
    assert not deliver_signal(desk.store, client, "offline", now=due + 1)


def test_entry_and_exit_share_digest_and_preserve_closed_buy(desk):
    sent = []
    client = SimpleNamespace(send_message=lambda chat, text: sent.append(text))
    step(desk, symbol="BSI")
    step(desk, symbol="CMG")
    desk.store.transition([desk.store.open_for("BSI")["id"]], "FOLLOW", now=desk.now)
    step(desk, symbol="BSI", price=9.5)
    assert not deliver_signal(desk.store, client, "offline", now=desk.now)
    desk.now = digest_due_at(desk.now)
    assert deliver_signal(desk.store, client, "offline", now=desk.now)
    assert len(sent) == 1 and "BSI · SL · 9,500đ · -5.00%" in sent[0]
    assert "VÀO (BUY) · 2 mã" in sent[0] and "Đã EXIT" in sent[0] and "CMG" in sent[0]
    assert not deliver_signal(desk.store, client, "offline", now=desk.now + 1)


def test_digest_separates_windows_and_splits_large_batches(desk):
    client_messages = []

    def acknowledge(chat, text):
        client_messages.append(text)
        return True

    client = SimpleNamespace(send_message=acknowledge)
    first_due = digest_due_at(desk.now)
    for index in range(100):
        step(desk, symbol=f"CODE{index:03d}")
    desk.now = first_due
    step(desk, symbol="NEXT")
    second_due = digest_due_at(desk.now)
    while deliver_signal(desk.store, client, "offline", now=second_due):
        pass
    assert len(client_messages) == 3
    assert all(len(message) <= TELEGRAM_DIGEST_LIMIT for message in client_messages)
    assert all("14:00–14:30" in message and "NEXT" not in message for message in client_messages[:2])
    assert all(sum(f"\nCODE{index:03d} ·" in message for message in client_messages) == 1 for index in range(100))
    assert "14:30–15:00" in client_messages[-1] and "\nNEXT ·" in client_messages[-1]


def test_session_archive_keeps_five_separate_days_and_frozen_settings(desk):
    from datetime import timedelta
    from viking_v2.models import RuntimeStatus
    from viking_v2.services.signal_sessions import SignalSessionArchive, session_day

    archive = SignalSessionArchive(desk.root)
    step(desk)
    first = datetime.fromtimestamp(desk.now, VN_TZ)
    for offset in range(5):
        stamp = (first + timedelta(days=offset)).timestamp()
        day = session_day(stamp)
        previous = (first + timedelta(days=offset - 1)).date().isoformat()
        volume = {"session": previous, "checked": 100, "candidates": {"VPB": 25 + offset}, "completed_at": stamp}
        status = RuntimeStatus(stamp, "RUNNING", "OPEN", True, ["VPB"], working_dates=[day], signal_volume=volume)
        assert archive.capture(status, {"VPB": [{"time": day, "close": 10 + offset}]}, desk.settings, desk.store, now=stamp)
        assert not archive.capture(status, {}, desk.settings, desk.store, now=stamp + 1)
        status.signal_volume = {**volume, "session": day, "candidates": {"VPB": 999}}
        assert not archive.capture(status, {}, desk.settings, desk.store, now=stamp + 3600)
    reopened = SignalSessionArchive(desk.root)
    assert len(reopened.days()) == 5
    saved = reopened.read(first.date().isoformat())
    assert saved["status"]["signal_volume"]["candidates"] == {"VPB": 25}
    assert saved["cache"]["symbols"]["VPB"][0]["close"] == 10
    desk.settings.viking_signal["sl_pct"] = 8
    assert reopened.read(first.date().isoformat())["strategy"]["viking_signal"]["sl_pct"] == 4


def test_session_archive_retries_failed_write_without_requiring_volume(desk, monkeypatch):
    from viking_v2.models import RuntimeStatus
    from viking_v2.services.signal_sessions import SignalSessionArchive, session_day
    from viking_v2.storage import AtomicJSONStore

    archive = SignalSessionArchive(desk.root)
    day = session_day(desk.now)
    status = RuntimeStatus(desk.now, "RUNNING", "OPEN", True, ["VPB"], working_dates=[day])
    bars = {"VPB": [{"time": day, "close": 10}]}
    with monkeypatch.context() as failing:
        def fail_write(*args):
            raise OSError("Temporary write failure")
        failing.setattr(AtomicJSONStore, "write", fail_write)
        with pytest.raises(OSError, match="Temporary write failure"):
            archive.capture(status, bars, desk.settings, desk.store, now=desk.now)
    assert archive.capture(status, bars, desk.settings, desk.store, now=desk.now + 1)
    assert archive.read(day)["cache"]["symbols"] == bars


def test_weekly_watchlist_waits_for_scan_and_sends_once_per_monday(desk):
    monday = datetime(2026, 11, 9, 8, 45, tzinfo=VN_TZ).timestamp()
    volume = {"session": "2026-11-06", "checking": False, "checked": 100, "total": 100,
              "sessions_per_group": 20, "threshold_pct": 20,
              "candidates": {"FPT": 20, "CTS": -30}}
    sent = []
    client = SimpleNamespace(send_message=lambda chat, text: sent.append((chat, text)))
    desk.store.queue_weekly_watchlist(volume, now=monday - 1)
    desk.store.queue_weekly_watchlist({**volume, "checking": True}, now=monday)
    desk.store.queue_weekly_watchlist({**volume, "checked": 0}, now=monday)
    assert not desk.store.read()["outbox"]
    desk.store.set_enabled(False)
    desk.store.queue_weekly_watchlist(volume, now=monday)
    assert not desk.store.read()["outbox"]
    desk.store.set_enabled(True)
    desk.store.queue_weekly_watchlist(volume, now=monday)
    desk.store = SignalTrackingStore(desk.root)
    desk.store.queue_weekly_watchlist(volume, now=monday + 60)
    assert not deliver_signal(desk.store, client, "offline", now=monday + 60)
    assert deliver_signal(desk.store, client, "offline", now=digest_due_at(monday))
    assert not deliver_signal(desk.store, client, "offline", now=digest_due_at(monday))
    assert len(sent) == 1 and sent[0][0] == "offline"
    assert "Tăng mạnh  FPT +20.0%\nGiảm mạnh  CTS -30.0%" in sent[0][1]
    assert "20 phiên mới / 20 phiên trước · ngưỡng ±20%" in sent[0][1]
    desk.store.queue_weekly_watchlist(volume, now=monday + 86400)
    assert len(desk.store.read()["outbox"]) == 1
    desk.store.queue_weekly_watchlist({**volume, "candidates": {}}, now=monday + 7 * 86400)
    assert deliver_signal(desk.store, client, "offline", now=digest_due_at(monday + 7 * 86400))
    assert "0 mã đạt" in sent[-1][1]


def test_legacy_signal_preset_keeps_its_pair_until_e_is_configured_separately(desk):
    desk.settings = config.AppSettings.from_dict({**desk.settings.to_dict(),
        "viking_signal": {"ema_fast": 4, "ema_slow": 8}})
    old = viking_strategy(desk.settings)
    assert (old.rule_parameters["sell_ema_fast"], old.rule_parameters["sell_ema_slow"]) == (4, 8)

    desk.settings.viking_signal.update(e_ema_fast=2, e_ema_slow=9)
    desk.settings = viking_strategy(desk.settings)
    assert (desk.settings.rule_parameters["buy_ema_fast"], desk.settings.rule_parameters["buy_ema_slow"]) == (4, 8)
    assert (desk.settings.rule_parameters["sell_ema_fast"], desk.settings.rule_parameters["sell_ema_slow"]) == (2, 9)

    def observe(symbol, sell):
        context, tick = sample(desk, symbol=symbol, cross_id=f"cross-{symbol}", sell=sell)
        context["indicator_snapshot"].update(buy_ema_fast_period=4, buy_ema_slow_period=8,
                                              sell_ema_fast_period=2, sell_ema_slow_period=9)
        desk.engine.process(context, desk.settings, tick, now=desk.now, working_dates=["2026-11-11"])
        desk.now += 1

    observe("VPB", False)
    observe("FPT", False)
    key = desk.store.open_for("FPT")["id"]
    desk.store.transition([key], "EXIT", now=desk.now)
    assert next(row for row in desk.store.records() if row["id"] == key)["close_reason"] == "MANUAL"
    observe("VPB", True)
    assert next(row for row in desk.store.records() if row["symbol"] == "VPB")["close_reason"] == "E"


def test_signal_daemon_does_not_construct_financial_services(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "VIKING_MODE", True)
    from viking_v2.services import daemon
    from viking_v2.services.signal_volume import SignalVolumeFilter
    from support.tests.signals.test_indicator_startup import _run_two_daemon_cycles
    def forbidden(*args, **kwargs):
        raise AssertionError("Signal daemon opened a financial service")
    for name in ("PaperBroker", "PortfolioContextBuilder", "TradeStateStore", "OrderQueue"):
        monkeypatch.setattr(daemon, name, forbidden)
    candidates = {"MSN": 20.0, "CTS": -21.0, "HDB": 24.0}
    monkeypatch.setattr(SignalVolumeFilter, "poll", lambda *_, **_options: ({"candidates": candidates}, {}))
    store = SignalTrackingStore(tmp_path / "accounts" / "COLD_START")
    store.set_enabled(True)
    fake_desk = SimpleNamespace(settings=config.AppSettings.from_dict({"rule_parameters": {
        "buy_signal_require_ema_cross": False, "buy_signal_use_rsi": False, "buy_window_enabled": False}}),
        engine=SignalEngine(store, RuleStateStore(tmp_path / "seed.json")),
        now=datetime(2026, 11, 11, 14, 5, tzinfo=VN_TZ).timestamp())
    step(fake_desk, symbol="IDC")
    statuses, _ = _run_two_daemon_cycles(monkeypatch, tmp_path, mode="PAPER")
    completed = [row for row in statuses if row["daemon_status"] == "RUNNING" and row["decisions"]]
    assert completed and not any(row["error"] for row in completed)
    assert set(completed[-1]["decisions"]) == {"MSN", "CTS", "HDB", "IDC"}
    assert completed[-1]["signal_volume"]["candidates"] == candidates


@pytest.mark.parametrize("price,sell,expected", [(9.60, False, "SL"), (10.30, True, "E")])
def test_vn100_signal_requires_eligible_ema_cross_and_preserves_exit_snapshot(desk, price, sell, expected):
    desk.settings = viking_strategy(desk.settings)
    original = desk.settings
    p = StaticRuleParameters.from_dict(original.rule_parameters)
    assert (p.buy_ema_fast, p.buy_ema_slow, p.sell_ema_fast, p.sell_ema_slow) == (3, 6, 3, 6)
    assert not p.buy_signal_use_rsi and not p.sell_signal_use_rsi
    assert original.bot_em_modes == ["NORMAL", "IND_EXIT"]

    def observe(*, allowed=True, cross=True, current=10.0, falling=False):
        context, tick = sample(desk, price=current, buy=not falling, sell=falling)
        context["indicator_snapshot"]["rsi"] = 5.0
        context["entry_allowed"] = allowed
        context["session_ema_cross"] = {"session": True, "ready": True, "valid": cross,
            "state": "SESSION_ACTIVE" if cross else "WAIT_CROSS", "cross_id": "VN100-EMA" if cross else ""}
        result = desk.engine.process(context, desk.settings, tick, now=desk.now, working_dates=["2026-11-11"])
        desk.now += 1
        return result

    desk.now = datetime(2026, 11, 11, 13, 59, 55, tzinfo=VN_TZ).timestamp()
    assert observe().action == "WAIT"
    desk.now = datetime(2026, 11, 11, 14, 0, tzinfo=VN_TZ).timestamp()
    assert observe(allowed=False, cross=False).action == "WAIT"
    assert observe(cross=False).action == "WAIT"
    assert desk.store.records() == []
    assert observe().action == "BUY"
    assert desk.store.records()[0]["strategy"]["viking_signal"]["volume_sessions"] == 20
    follow(desk)
    # The symbol can leave the volume screen and still get its original SL/EMA exit.
    desk.settings.viking_signal = {**original.viking_signal, "sl_pct": 10, "ema_fast": 4}
    desk.settings = viking_strategy(desk.settings)
    observe(allowed=False, current=11.0)
    observe(allowed=False, current=9.61)
    observe(allowed=False, current=price, falling=sell)
    assert [event["kind"] for event in desk.store.read()["outbox"].values()] == ["BUY", expected]
    row = desk.store.records()[0]
    assert row["status"] == "CLOSED" and row["close_reason"] == expected


def test_buy_rsi_switch_requires_rising_rsi_alongside_valid_ema_cross(desk):
    desk.settings.viking_signal["buy_rsi_enabled"] = True
    desk.settings = viking_strategy(desk.settings)
    for rsi, action in ((49, "WAIT"), (51, "BUY")):
        context, tick = sample(desk)
        context["indicator_snapshot"]["rsi"] = rsi
        context["session_ema_cross"] = {"session": True, "ready": True, "valid": True,
                                        "state": "SESSION_ACTIVE", "cross_id": "RSI-SWITCH-EMA"}
        decision = desk.engine.process(context, desk.settings, tick, now=desk.now, working_dates=["2026-11-11"])
        assert decision.action == action
        desk.now += 1
    rule = desk.store.records()[0]["strategy"]["rule_parameters"]
    assert rule["buy_signal_use_rsi"] and not rule["sell_signal_use_rsi"]


@pytest.mark.parametrize("price,event", [(9, "SL"), (11, "TP")])
def test_price_exits_still_work_when_ema_bucket_is_initializing(desk, price, event):
    step(desk)
    follow(desk)
    step(desk, price=price, ready=False)
    assert desk.store.records()[0]["last_exit"] == event


def test_dynamic_floor_remains_monotonic_across_restart(desk):
    desk.settings.bot_em_modes = ["NORMAL"]
    desk.settings.rule_parameters.update(normal_dynamic_enabled=True, normal_arm_pct=20,
        normal_retention_pct=72, normal_retention_enabled=True,
        normal_retention_until_enabled=False,
        normal_atr_activation_enabled=False, normal_atr_trail_enabled=False)
    step(desk)
    follow(desk)
    step(desk, price=10.8)
    row = desk.store.records()[0]
    floor = row["metrics"]["dynamic_trigger_price"]
    assert floor > 10
    desk.engine = SignalEngine(SignalTrackingStore(desk.root), RuleStateStore(desk.root / "signal_rules.json"))
    step(desk, price=10.6)
    assert desk.store.records()[0]["metrics"]["dynamic_trigger_price"] >= floor


def test_viking_dynamic_alert_repeats_after_two_point_eight_percent_and_yields_to_arm(desk):
    desk.settings = viking_strategy(desk.settings)
    closed_bars = [dict(time=f"2026-10-{day:02}", close=10, high=10.10, low=9.90, closed=True)
                   for day in range(1, 16)]

    def observe(price):
        return step(desk, price=price, cross_id="VN100-DYNAMIC", closed_bars=closed_bars)

    sent = []
    client = SimpleNamespace(send_message=lambda chat, message: sent.append(message))
    assert observe(10).action == "BUY"
    desk.now += DIGEST_SECONDS
    assert deliver_signal(desk.store, client, "offline", now=desk.now)
    observe(10.44)
    first_price = 10.315
    observe(first_price)
    assert len(desk.store.read()["outbox"]) == 1
    key = follow(desk)
    observe(first_price)
    row = desk.store.open_for("VPB")
    assert row["metrics"]["dynamic_trigger_price"] == pytest.approx(10 + (10.44 - 10) * .72)
    assert row["last_exit"] == "DYN"
    assert len(row["protection_history"]) == 1
    assert not deliver_signal(desk.store, client, "offline", now=desk.now)

    desk.store = SignalTrackingStore(desk.root)
    desk.engine = SignalEngine(desk.store, RuleStateStore(desk.root / "signal_rules.json"))
    desk.settings.viking_signal.update(dynamic_retention_pct=65, protect_step_pct=3.1, arm_pct=9)
    desk.settings = viking_strategy(desk.settings)
    observe(10.40)
    repeat_price = first_price * .972
    observe(repeat_price + .001)
    row = desk.store.open_for("VPB")
    assert row["preview"]["exit"]["normal_next_trigger_price"] == pytest.approx(repeat_price)
    assert row["reported"] == {"DYN": 1}

    desk.store.transition([key], "PAUSE", now=desk.now)
    observe(repeat_price)
    assert desk.store.open_for("VPB")["reported"] == {"DYN": 2}
    desk.store.transition([key], "FOLLOW", now=desk.now)
    observe(repeat_price)

    observe(10.45)
    row = desk.store.open_for("VPB")
    assert row["preview"]["exit"]["protection_stage"] == "ARM"
    assert row["metrics"]["normal_armed"]
    observe(10.25)  # Below the old DYNAMIC floor, above the ARM floor.
    assert desk.store.open_for("VPB")["reported"] == {"DYN": 2}
    observe(10.17)
    assert desk.store.open_for("VPB")["reported"] == {"DYN": 2, "ARM": 1}
    assert [(event["kind"], event["occurrence"]) for event in desk.store.open_for("VPB")["protection_history"]] == [
        ("DYN", "1"), ("DYN", "2"), ("ARM", "1")]
    assert {event["kind"] for event in desk.store.read()["outbox"].values()} == {"BUY"}
    assert len(sent) == 1
    assert not deliver_signal(desk.store, client, "offline", now=desk.now)


def test_existing_signal_keeps_its_exit_modes_after_dynamic_is_enabled(desk):
    desk.settings = viking_strategy(desk.settings)
    desk.settings.bot_em_modes = ["IND_EXIT"]
    step(desk, cross_id="OLD-SIGNAL")
    follow(desk)
    desk.settings = viking_strategy(desk.settings)
    step(desk, price=11)
    step(desk, price=10.5)
    row = desk.store.open_for("VPB")
    assert row["strategy"]["bot_em_modes"] == ["IND_EXIT"]
    assert not row["last_exit"] and "protection_stage" not in row["preview"]["exit"]
    step(desk, price=9.6)
    assert desk.store.open_for("VPB") is None
    assert desk.store.records()[0]["id"] == row["id"]
    assert [e["kind"] for e in desk.store.read()["outbox"].values()] == ["BUY", "SL"]


def test_invalid_prices_and_mismatched_strategy_evidence_are_ignored(desk):
    context, tick = sample(desk)
    for price in (0, -1, float("nan"), float("inf")):
        assert desk.engine.process(context, desk.settings, {**tick, "price": price}, now=desk.now) is None
    context["_signal_strategy"] = {"rule_parameters": {"buy_ema_fast": 99}}
    assert desk.engine.process(context, desk.settings, tick, now=desk.now) is None
    assert desk.store.records() == []


def test_bot_off_still_computes_preview_but_cannot_create_or_deliver_signals(desk):
    desk.store.set_enabled(False)
    decision = step(desk)
    assert decision.action == "BUY" and decision.details["indicators"]["buy_ema_fast"] > 0
    assert desk.store.records() == [] and desk.store.read()["outbox"] == {}
    desk.store.set_enabled(True)
    step(desk)
    key = follow(desk)
    desk.store.set_enabled(False)
    step(desk, price=11, sell=True)
    row = desk.store.records()[0]
    assert row["id"] == key and row["last_price"] == 11 and not row["last_exit"]
    assert row["status"] == "FOLLOWING"
    assert row["preview"]["exit"]
    assert not [e for e in desk.store.read()["outbox"].values() if e["kind"] != "BUY"]
    assert desk.store.claim(now=desk.now) is None
