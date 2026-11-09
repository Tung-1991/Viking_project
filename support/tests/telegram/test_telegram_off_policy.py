"""Related regression cases; fixtures and assertions are preserved."""
from copy import deepcopy
from types import SimpleNamespace
import pytest
from support.tests.telegram.helpers import TELEGRAM_START, set_technical_test_session
from support.tests.telegram.test_telegram_buy_lost import Telegram, ImmediateThread, observe
from viking_v2.config import AppSettings
from viking_v2.connections.telegram import SignalTelegramService
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.models import OrderIntent, StrategyDecision, TradeCycle
from viking_v2.rules.state import RuleStateStore
from support.tests.telegram.test_telegram_buy_lost import subject


# telegram off policy
@pytest.fixture
def app(monkeypatch, tmp_path):
    clock = [TELEGRAM_START]
    monkeypatch.setattr("viking_v2.dashboard.actions.time.time", lambda: clock[0])
    monkeypatch.setattr("viking_v2.dashboard.actions.threading.Thread", ImmediateThread)
    client = Telegram()
    monkeypatch.setattr("viking_v2.dashboard.actions.TelegramClient", lambda _token: client)
    value = DashboardActionsMixin()
    value.settings = AppSettings(telegram_enabled=False, telegram_chat_id="offline").normalize()
    value.rule_state = RuleStateStore(tmp_path / "rules.json")
    value.telegram = None
    value._telegram_signature = None
    value._telegram_session_token = "OFFLINE_TOKEN"
    value._log = lambda *_args: None
    value.trade_state = SimpleNamespace(get=lambda _id: None)
    set_technical_test_session(value)
    value._reload_telegram()
    return value, client, clock


def switch(value, clock, enabled):
    clock[0] += 10
    value.settings.telegram_enabled = enabled
    value._reload_telegram()


def position_event(value, kind, mode, at, trade="T", occurrence="1"):
    common = dict(symbol="HDB", execution_mode=mode, price=23., peak_price=24.,
                  protect_price=23.2, policy="AUTO", mfe_pct=5.)
    details = {"trade_id": trade}
    event = ""
    if kind == "START":
        details["protect_dynamic_start_notice"] = dict(common, started_at=at, start_pct=1.2, trail_pct=2.)
    elif kind == "ARM":
        details["protect_arm_notice"] = dict(common, armed_at=at, arm_pct=4.5, sellable_quantity=100)
    elif kind == "WAIT":
        common.pop("mfe_pct")
        details["exit_wait_notices"] = [dict(common, observed_at=at, occurrence=occurrence, kind="E",
                                           held_quantity=100, sellable_quantity=0)]
    elif kind == "E":
        event = "INDICATOR_EXIT_ALERT"
        details.update(indicator_exit_observed_at=at, signal_cycle=occurrence,
                       indicators=dict(sell_ema_fast_period=3, sell_ema_slow_period=6,
                                       sell_ema_fast=23., sell_ema_slow=23.1))
    elif kind == "PROTECT":
        event = "PROTECT_ALERT"
        details.update(protection_stage="DYN", protect_occurrence=f"HDB|{trade}|DYN|1",
                       normal_trigger_price=23.2, normal_peak_price=24., normal_mfe_pct=5.,
                       protect_step=dict(number=1, price=23., level=23.2,
                                         previous_price=0, step_pct=2.8, repeat=True))
    decision = StrategyDecision("WAIT", "HDB", event or "HOLD_POSITION", event=event,
                                timestamp=at, details=details)
    before = deepcopy(decision.to_dict())
    value._notify_rule_signal("HDB", decision, {"price": 23.}, execution_mode=mode)
    assert decision.to_dict() == before


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("kind", ["START", "ARM", "WAIT", "E", "PROTECT"])
def test_retained_off_snapshot_is_never_replayed_but_new_event_sends(app, kind, mode):
    value, client, clock = app
    old = clock[0]
    position_event(value, kind, mode, old)
    assert not client.sent and not value.rule_state.pending_telegram_notices()
    switch(value, clock, True)
    # A stale daemon/UI snapshot arrives repeatedly, including after restart.
    for _ in range(2):
        position_event(value, kind, mode, old)
        value.rule_state = RuleStateStore(value.rule_state.store.path)
        value._reload_telegram(force=True)
        value._retry_telegram_notices()
    assert not client.sent and not value.rule_state.pending_telegram_notices()
    clock[0] += 1
    position_event(value, kind, mode, clock[0], trade="NEW", occurrence="2")
    assert len(client.sent) == 1
    assert not value.rule_state.pending_telegram_notices()


@pytest.mark.parametrize("batch", [False, True])
def test_active_buy_while_off_needs_a_new_episode_after_on(app, batch):
    value, client, clock = app
    value.settings.telegram_batch_technical_signals = batch
    value.settings.telegram_buy_delivery_mode = "BATCH" if batch else "IMMEDIATE"
    observe(value)
    switch(value, clock, True)
    for _ in range(3):
        clock[0] += 100
        observe(value)
        value._retry_telegram_notices()
    assert not client.sent and not value.rule_state.pending_telegram_notices()
    observe(value, rsi=50)
    clock[0] += 1
    observe(value, cycle="RECOVERY")
    if batch:
        clock[0] += value.settings.telegram_buy_batch_minutes * 60 + 1
        value._retry_telegram_notices()
    assert len(client.sent) == 1 and "BUY" in client.sent[0]


@pytest.mark.parametrize("batch", [False, True])
def test_off_discards_pending_network_failure_or_digest_and_late_worker(app, monkeypatch, batch):
    value, client, clock = app
    value.settings.telegram_batch_technical_signals = batch
    value.settings.telegram_buy_delivery_mode = "BATCH" if batch else "IMMEDIATE"
    switch(value, clock, True)
    clock[0] += 1
    callbacks = []
    class DeferredThread(ImmediateThread):
        def start(self):
            callbacks.append(lambda: self.target(**self.kwargs))
    monkeypatch.setattr("viking_v2.dashboard.actions.threading.Thread", DeferredThread)
    observe(value)
    assert len(value.rule_state.pending_telegram_notices()) == 1
    if batch:
        clock[0] += value.settings.telegram_buy_batch_minutes * 60 + 1
        value._retry_telegram_notices()
    old_service = value.telegram
    switch(value, clock, False)
    assert not value.rule_state.pending_telegram_notices()
    switch(value, clock, True)
    for callback in callbacks:
        callback()
    assert old_service.notify_system_alert(summary="OLD", execution_mode="REAL") is False
    assert old_service.notify_buy(symbol="HDB", signal_id="OLD", price=23., market_state="UPTREND") is False
    assert not old_service._pending_buys and old_service._buy_timer is None
    assert not client.sent and not value.rule_state.pending_telegram_notices()


def test_continuously_on_failure_retries_after_restart_with_original_snapshot(app):
    value, client, clock = app
    switch(value, clock, True)
    clock[0] += 1
    original_send = client.send_message
    client.send_message = lambda *_args: (_ for _ in ()).throw(RuntimeError("OFFLINE"))
    position_event(value, "START", "REAL", clock[0])
    original, = value.rule_state.pending_telegram_notices()
    value.rule_state = RuleStateStore(value.rule_state.store.path)
    value._reload_telegram(force=True)
    assert value.rule_state.pending_telegram_notices()[0]["payload"] == original["payload"]
    client.send_message = original_send
    clock[0] += 61
    value._retry_telegram_notices()
    assert len(client.sent) == 1 and "DYNAMIC START" in client.sent[0]
    assert not value.rule_state.pending_telegram_notices()


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_existing_order_new_fill_after_on_is_not_filtered_by_creation_date(app, mode, side):
    value, client, clock = app
    order = OrderIntent.create("HDB", side, 100, "MARKET", execution_mode=mode, source="BOT" if side == "BUY" else "EM")
    order.status = "WORKING"
    value._sync_order_progress([order])
    switch(value, clock, True)
    value._sync_order_progress([order])
    assert not client.sent
    clock[0] += 1
    order.status, order.filled_quantity, order.remaining_quantity = "FILLED", 100, 0
    order.details.update(fill_price=23., fill_notional=2_300_000)
    value._sync_order_progress([order])
    assert len(client.sent) == 1 and "KHỚP" in client.sent[0]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_closed_while_off_is_dropped_but_new_close_does_not_need_buy_notice(app, mode):
    value, client, clock = app
    cycle = TradeCycle(id="T", symbol="HDB", execution_mode=mode)
    cycle.record_buy_fill(100, 22)
    cycle.record_sell_fill(100, 23)
    order = OrderIntent.create("HDB", "SELL", 100, "MARKET", trade_id=cycle.id, execution_mode=mode)
    value.rule_state.open_telegram_signal("HDB", "OLD_BUY", price=22, market_state="UPTREND", signal_id=cycle.id, stream=mode)
    value._notify_bot_trade_event("CLOSED", cycle, order)
    assert value.rule_state.active_telegram_signal("HDB", mode) is None
    switch(value, clock, True)
    value._notify_bot_trade_event("CLOSED", cycle, order)
    assert not client.sent
    clock[0] += 1
    cycle.id, cycle.closed_at = "NEW", clock[0]
    order.trade_id = cycle.id
    value._notify_bot_trade_event("CLOSED", cycle, order)
    value._notify_bot_trade_event("CLOSED", cycle, order)
    assert len(client.sent) == 1 and "ĐÓNG" in client.sent[0]
    previous = deepcopy(cycle)
    clock[0] += 1
    cycle.id, cycle.closed_at = "THIRD", clock[0]
    value._notify_bot_trade_event("CLOSED", cycle, order)
    value._notify_bot_trade_event("CLOSED", previous, order)
    assert len(client.sent) == 2


def test_direct_system_event_seen_off_is_suppressed_without_marking_sent(app):
    value, client, clock = app
    assert not value._notify_system_event("HEALTH", "OFFLINE", "REAL", occurrence="OLD")
    assert not value.rule_state.store.read()["processed_alerts"]
    switch(value, clock, True)
    assert not value._notify_system_event("HEALTH", "OFFLINE", "REAL", occurrence="OLD")
    clock[0] += 1
    assert value._notify_system_event("HEALTH", "NEW ERROR", "REAL", occurrence="NEW")
    assert len(client.sent) == 1


def test_migration_drops_legacy_outbox_without_erasing_rule_or_order_history(app):
    value, client, clock = app
    raw = value.rule_state.store.read()
    raw.pop("telegram_delivery")
    raw["symbols"]["HDB|T"] = {"trade_id": "T", "normal_armed": True,
                               "indicator_exit_state": {"active": True, "episode": 7}}
    raw["telegram_notices"] = {"OLD": {"category": "closed", "created_at": clock[0] - 10}}
    raw["processed_signals"] = {"REAL|HDB|BUY": "CROSS_USED"}
    raw["processed_alerts"] = {"TELEGRAM|SENT": {"occurrence": "DONE", "claimed_at": clock[0] - 10}}
    value.rule_state.store.write(raw)
    switch(value, clock, True)
    updated = value.rule_state.store.read()
    assert updated["processed_signals"] == raw["processed_signals"]
    assert updated["processed_alerts"] == raw["processed_alerts"]
    assert updated["symbols"]["HDB|T"]["indicator_exit_state"] == raw["symbols"]["HDB|T"]["indicator_exit_state"]
    assert not value.rule_state.pending_telegram_notices()
    assert value.rule_state.save_indicator_exit_state("HDB", "T", {"active": True, "episode": 7}) == 0
    value.rule_state.save_indicator_exit_state("HDB", "T", {"active": False, "episode": 7})
    clock[0] += 1
    assert value.rule_state.save_indicator_exit_state("HDB", "T", {"active": True, "episode": 8}) == clock[0]
    assert not client.sent


@pytest.mark.parametrize("raw,expected", [(None, False), (False, False), (True, True), ("true", False), (1, False)])
def test_replay_option_defaults_off_and_requires_a_real_boolean(raw, expected):
    settings = AppSettings.from_dict({} if raw is None else {"telegram_replay_missed": raw})
    assert settings.telegram_replay_missed is expected
    assert AppSettings.from_dict(settings.to_dict()).telegram_replay_missed is expected


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("kind", ["START", "ARM", "WAIT", "E", "PROTECT"])
def test_replay_opt_in_allows_retained_snapshots_once(app, mode, kind):
    value, client, clock = app
    old = clock[0]
    position_event(value, kind, mode, old)
    value.settings.telegram_replay_missed = True
    switch(value, clock, True)
    for _ in range(3):
        position_event(value, kind, mode, old)
    assert len(client.sent) == 1


@pytest.mark.parametrize("change", ["keep", "disable_replay", "change_chat"])
def test_replay_retains_failed_outbox_across_off_restart_only_for_same_destination(app, change):
    value, client, clock = app
    value.settings.telegram_replay_missed = True
    switch(value, clock, True)
    clock[0] += 1
    original_send = client.send_message
    client.send_message = lambda *_args: (_ for _ in ()).throw(RuntimeError("OFFLINE"))
    position_event(value, "START", "REAL", clock[0])
    original, = value.rule_state.pending_telegram_notices()
    switch(value, clock, False)
    value._retry_telegram_notices()
    assert value.rule_state.pending_telegram_notices()[0]["payload"] == original["payload"]
    value.rule_state = RuleStateStore(value.rule_state.store.path)
    value._reload_telegram(force=True)
    if change == "disable_replay":
        value.settings.telegram_replay_missed = False
    elif change == "change_chat":
        value.settings.telegram_chat_id = "ANOTHER_RECIPIENT"
    client.send_message = original_send
    switch(value, clock, True)
    value._retry_telegram_notices()
    assert len(client.sent) == (1 if change == "keep" else 0)
    assert not value.rule_state.pending_telegram_notices()


def test_old_sender_cannot_delete_the_replay_copy_owned_by_new_epoch(app, monkeypatch):
    value, client, clock = app
    value.settings.telegram_replay_missed = True
    switch(value, clock, True)
    callbacks = []
    class DeferredThread(ImmediateThread):
        def start(self):
            callbacks.append(lambda: self.target(**self.kwargs))
    monkeypatch.setattr("viking_v2.dashboard.actions.threading.Thread", DeferredThread)
    clock[0] += 1
    position_event(value, "START", "REAL", clock[0])
    switch(value, clock, False)
    switch(value, clock, True)
    callbacks[0]()
    assert len(value.rule_state.pending_telegram_notices()) == 1 and not client.sent
    monkeypatch.setattr("viking_v2.dashboard.actions.threading.Thread", ImmediateThread)
    clock[0] += 61
    value._retry_telegram_notices()
    assert len(client.sent) == 1 and not value.rule_state.pending_telegram_notices()


def test_replay_keeps_inflight_ack_so_off_on_during_transport_does_not_duplicate(app):
    value, client, clock = app
    value.settings.telegram_replay_missed = True
    switch(value, clock, True)
    original_send = client.send_message
    def sending(chat_id, text):
        switch(value, clock, False)
        switch(value, clock, True)
        original_send(chat_id, text)
    client.send_message = sending
    clock[0] += 1
    original_time = clock[0]
    position_event(value, "START", "REAL", original_time)
    assert len(client.sent) == 1 and not value.rule_state.pending_telegram_notices()
    client.send_message = original_send
    position_event(value, "START", "REAL", original_time)
    value._retry_telegram_notices()
    assert len(client.sent) == 1 and not value.rule_state.pending_telegram_notices()


def test_native_replay_switch_is_a_draft_and_roundtrips_after_save(ui_root, monkeypatch):
    from viking_v2.connections.dnse.client import DNSEClient
    from viking_v2.connections.window import ConnectionPopup
    writes = []
    monkeypatch.setattr("viking_v2.connections.window.save_settings", lambda settings, *_: writes.append(settings.to_dict()))
    monkeypatch.setattr(ConnectionPopup, "_store_telegram_token", lambda *_: "RAM")
    settings = AppSettings().normalize()
    client = DNSEClient(account_no="PAPER", api_key="", api_secret="")
    for expected in [False, True]:
        popup = ConnectionPopup(ui_root, settings, "PAPER", client, lambda: None)
        try:
            assert bool(popup.tele_replay_missed_switch.get()) is expected
            assert popup.tele_replay_missed_switch.cget("text") == "GỬI BÙ TIN CŨ"
            assert popup.tele_replay_missed_switch.grid_info()["row"] == 0
            popup.tabs.set("TELEGRAM")
            popup.top.geometry("760x720")
            popup.top.update_idletasks()
            header = popup.tele_replay_missed_switch.master
            for widget in header.winfo_children():
                assert widget.winfo_x() + widget.winfo_width() <= header.winfo_width() + 1
            if not expected:
                popup.tele_replay_missed_switch.toggle()
                assert settings.telegram_replay_missed is False and not writes
                popup._save_telegram()
                assert writes[-1]["telegram_replay_missed"] is True
                settings = AppSettings.from_dict(writes[-1])
        finally:
            popup._close()
    client.close()


# telegram wait replay
def observation(*, mode="REAL", stage="DYN", price=21.5, occurrence="original", at=TELEGRAM_START):
    notice = dict(symbol="CTS", execution_mode=mode, kind=f"PROTECT {stage}", policy="ALERT",
                  price=price, protect_price=21.51, peak_price=21.65, sellable_quantity=0,
                  held_quantity=300, observed_at=at, occurrence=occurrence,
                  repeat_enabled=True, repeat_step_pct=2.5)
    return StrategyDecision("WAIT", "CTS", "PROTECT_WAITING_SETTLEMENT", details={
        "trade_id": "position", "protection_stage": stage, "normal_trigger_price": 21.51,
        "exit_wait_notices": [notice]})


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("stage", ["ARM", "DYN"])
@pytest.mark.parametrize("cooldown", [0, 1, 30])
def test_retained_wait_cannot_replay_after_recovery_cooldown_or_restart(subject, monkeypatch, mode, stage, cooldown):
    app, client = subject
    app.settings.telegram_cooldown_minutes["dynamic_protect" if stage == "DYN" else "protect"] = cooldown
    decision = observation(mode=mode, stage=stage)
    before = deepcopy(decision.details), app.settings.to_dict()
    app._notify_rule_signal("CTS", decision, {"price": 21.5}, execution_mode=mode)
    for index in range(20):
        now = TELEGRAM_START + 540 + index * 60
        monkeypatch.setattr("time.time", lambda: now)
        app.rule_state = RuleStateStore(app.rule_state.store.path)
        # Keep the original historical notice, exactly as daemon polls do.
        app._notify_rule_signal("CTS", decision, {
            "symbol": "CTS", "price": 21.6 if index % 2 else 21.5,
            "received_at": now}, execution_mode=mode)
        app._retry_telegram_notices()
    assert len(client.sent) == 1
    assert not app.rule_state.pending_telegram_notices()
    assert (decision.details, app.settings.to_dict()) == before


def test_wait_needs_full_repeat_drop_and_retains_latest_during_cooldown(subject, monkeypatch):
    app, client = subject
    app.settings.telegram_cooldown_minutes["dynamic_protect"] = 5
    app._notify_rule_signal("CTS", observation(), {"price": 21.5}, execution_mode="REAL")
    for seconds, price, event in [(30, 21.49, "few-ticks"), (60, 20.96, "step2"), (120, 20.43, "step3")]:
        monkeypatch.setattr("time.time", lambda: TELEGRAM_START + seconds)
        app._notify_rule_signal("CTS", observation(price=price, occurrence=event, at=TELEGRAM_START + seconds),
                                {"price": price}, execution_mode="REAL")
    assert len(client.sent) == 1
    pending, = app.rule_state.pending_telegram_notices()
    assert pending["payload"]["price"] == 20.43
    monkeypatch.setattr("time.time", lambda: TELEGRAM_START + 301)
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    app._retry_telegram_notices()
    app._retry_telegram_notices()
    assert len(client.sent) == 2 and "20,430đ" in client.sent[-1]
    assert not app.rule_state.pending_telegram_notices()


def test_failed_wait_is_not_consumed_and_a_cleared_pending_wait_is_discarded(subject, monkeypatch):
    app, client = subject
    original = app.telegram.notify_exit_wait
    monkeypatch.setattr(app.telegram, "notify_exit_wait", lambda **_: False)
    decision = observation()
    app._notify_rule_signal("CTS", decision, {"price": 21.5}, execution_mode="REAL")
    assert len(app.rule_state.pending_telegram_notices()) == 1
    monkeypatch.setattr("time.time", lambda: TELEGRAM_START + 61)
    monkeypatch.setattr(app.telegram, "notify_exit_wait", original)
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    app._retry_telegram_notices()
    assert len(client.sent) == 1
    later = observation(price=20.9, occurrence="step2", at=TELEGRAM_START + 61)
    monkeypatch.setattr(app.telegram, "notify_exit_wait", lambda **_: False)
    app._notify_rule_signal("CTS", later, {"price": 20.9}, execution_mode="REAL")
    assert app.rule_state.pending_telegram_notices()
    monkeypatch.setattr("time.time", lambda: TELEGRAM_START + 122)
    app._notify_rule_signal("CTS", later, {"symbol": "CTS", "price": 21.6,
                                          "received_at": TELEGRAM_START + 122}, execution_mode="REAL")
    assert not app.rule_state.pending_telegram_notices()
    assert len(client.sent) == 1


def test_upgrade_preserves_a_legacy_delivered_wait_even_when_its_episode_is_inactive(subject):
    app, client = subject
    key = "TELEGRAM|EXIT|DYN|REAL|POSITION|CTS"
    with app.rule_state._lock:
        raw = app.rule_state._read()
        raw["telegram_protect_episodes"][key] = {"id": "old-generated-id", "active": False,
                                                  "delivered": ["WAITING_STOCK"]}
        app.rule_state.store.write(raw)
    app._notify_rule_signal("CTS", observation(), {"price": 21.5}, execution_mode="REAL")
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    app._notify_rule_signal("CTS", observation(), {"price": 21.5}, execution_mode="REAL")
    assert not client.sent
    app._notify_rule_signal("CTS", observation(price=20.9, occurrence="next-step"),
                            {"price": 20.9}, execution_mode="REAL")
    assert len(client.sent) == 1 and "20,900đ" in client.sent[0]


def test_wait_capture_advances_only_on_a_full_price_step_without_consuming_rule_counts(subject):
    app, _ = subject
    state = app.rule_state
    state.update_position_metrics("CTS", "position", profit_pct=2.36, market_price=21.65)
    original = state.position_metrics("CTS", "position")
    snapshot = observation().details["exit_wait_notices"][0]
    first, = state.observe_exit_wait("CTS", "position", snapshot)
    for price in (21.5, 21.49, 21.0, 20.963):
        assert state.observe_exit_wait("CTS", "position", {**snapshot, "price": price}) == [first]
    second, = state.observe_exit_wait("CTS", "position", {**snapshot, "price": 20.9625})
    assert second["occurrence"] != first["occurrence"] and second["price"] == 20.9625
    assert state.observe_exit_wait("CTS", "position", {**snapshot, "price": 20.9625}) == [second]
    after = state.position_metrics("CTS", "position")
    for field in ("dynamic_alert_count", "normal_alert_count", "dynamic_protection_count", "normal_protection_count"):
        assert after.get(field) == original.get(field)


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_normal_order_queues_are_silent_and_broker_progress_is_distinct_and_durable(subject, side, monkeypatch):
    from viking_v2.models import OrderIntent
    app, client = subject
    order = OrderIntent("ORDER", "CTS", side, 300, "LO", limit_price=21.5,
                        execution_mode="REAL", source="BOT", status="PENDING")
    for status in ("PENDING", "SENDING"):
        order.status = status
        app._notify_buy_order_progress(order)
    assert not client.sent
    order.status = "WORKING"
    before = deepcopy(order.to_dict())
    app._notify_buy_order_progress(order)
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    app._notify_buy_order_progress(order)
    assert order.to_dict() == before
    from support.tests.telegram.helpers import advance_order_notices
    advance_order_notices(app, monkeypatch)
    assert len(client.sent) == 1 and "ĐÃ GỬI" in client.sent[0]
    assert "LO 21,500đ" in client.sent[0] and "TÍN HIỆU" not in client.sent[0]
    order.status, order.filled_quantity, order.broker_filled_quantity = "PARTIAL", 100, 100
    order.broker_order_id, order.broker_notional_logged = "B1", 2_148_000
    app._notify_buy_order_progress(order)
    advance_order_notices(app, monkeypatch)
    assert len(client.sent) == 1 and "KHỚP 100/300 CP @21,480đ" in client.edited[-1]
    assert all(len(message.splitlines()) == (3 if side == "SELL" else 2) for message in client.sent)


def test_external_sell_uses_its_sync_notification_instead_of_a_second_order_progress_notice(subject):
    from viking_v2.models import OrderIntent
    app, client = subject
    order = OrderIntent("EXTERNAL", "CTS", "SELL", 100, "LO", limit_price=21.5,
                        execution_mode="REAL", source="EXTERNAL_DNSE", status="FILLED", filled_quantity=100)
    app._notify_buy_order_progress(order)
    assert not client.sent and not app.rule_state.pending_telegram_notices()
