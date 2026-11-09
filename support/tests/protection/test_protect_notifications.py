"""Related regression cases; fixtures and assertions are preserved."""
from copy import deepcopy
import pytest
from support.tests.telegram.test_telegram_buy_lost import subject
from support.tests.telegram.helpers import TELEGRAM_START
from viking_v2.models import StrategyDecision
from viking_v2.rules.business import StaticRule, StaticRuleParameters
from viking_v2.rules.state import RuleStateStore


# protect step notifications
def observe(app, price, *, stage="DYN", mode="REAL", step=2.8, repeat=True, clock=TELEGRAM_START):
    trade_id = f"{mode}:trade"
    peak = 4 if stage == "DYN" else 10
    app.rule_state.update_position_metrics("HDB", trade_id, profit_pct=peak, market_price=price, entry_avg_price=100)
    if stage == "ARM":
        app.rule_state.arm_normal("HDB", trade_id)
    params = StaticRuleParameters(normal_policy="ALERT", dynamic_policy="ALERT",
                                  normal_repeat_below_arm_enabled=True,
                                  normal_giveback_pct=step, normal_repeat_enabled=repeat,
                                  dynamic_repeat_enabled=repeat, normal_retention_pct=90,
                                  normal_atr_activation_enabled=False, normal_atr_trail_enabled=False,
                                  normal_retention_until_enabled=False)
    portfolio = {"trade_id": trade_id, "position_quantity": 1000, "position": {
        "avg_price": 100, "current_price": price, "quantity": 1000, "trade_quantity": 1000,
        "entry_quantity": 1000, "em_modes": ["NORMAL"], "sl_enabled": False, "managed_by_app": True,
        **app.rule_state.position_metrics("HDB", trade_id),
    }}
    decision = StaticRule(params).evaluate({"symbol": "HDB", "bars": [],
                                           "confirmed_market_state": "UPTREND"}, portfolio)
    decision.timestamp = clock
    decision.details["trade_id"] = trade_id
    if decision.event == "PROTECT_ALERT":
        app.rule_state.mark_protection_alert("HDB", trade_id, stage=stage,
            occurrence=decision.details["protect_occurrence"], trigger_peak_pct=peak,
            rearm_mfe_pct=0, trigger_price=price, trigger_level=decision.details["normal_trigger_price"])
    before = deepcopy(decision.to_dict())
    app._notify_rule_signal("HDB", decision, {"symbol": "HDB", "price": price, "received_at": clock},
                            execution_mode=mode)
    assert decision.to_dict() == before and decision.action == "WAIT"
    return decision


@pytest.mark.parametrize("stage", ["ARM", "DYN"])
@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_full_steps_alert_once_without_recovery_and_survive_restart(subject, stage, mode):
    app, client = subject
    settings = app.settings.to_dict()
    price = 103.5 if stage == "DYN" else 105
    for index in range(3):
        hit = observe(app, price, stage=stage, mode=mode)
        if price <= 100:
            # A further full step has crossed entry: PROTECT cannot alert/sell at a loss.
            assert hit.event != "PROTECT_ALERT" and len(client.sent) == index
            break
        assert hit.event == "PROTECT_ALERT"
        assert len(client.sent) == index + 1
        assert f"LƯỢT {index + 1}" in client.sent[-1]
        assert "ALERT" in client.sent[-1] and "SELL" not in client.sent[-1]
        # The same saved GUI decision, including an older one, cannot send twice.
        app.rule_state = RuleStateStore(app.rule_state.store.path)
        app._notify_rule_signal("HDB", hit, {"price": price}, execution_mode=mode)
        threshold = price - 2.8 if stage == "ARM" else price * .972
        for small in (price, price - .05, price - .1, threshold + .001, price):
            observe(app, small, stage=stage, mode=mode)
            assert len(client.sent) == index + 1
        price = threshold
    assert app.settings.to_dict() == settings


@pytest.mark.parametrize("stage", ["ARM", "DYN"])
def test_cooldown_retains_latest_full_step_without_draining_a_burst(subject, monkeypatch, stage):
    app, client = subject
    app.settings.telegram_cooldown_minutes["protect" if stage == "ARM" else "dynamic_protect"] = 30
    initial = 103.5 if stage == "DYN" else 105
    observe(app, initial, stage=stage)
    steps = [initial - 2.8 * n if stage == "ARM" else initial * .972 ** n for n in (1, 2)]
    for index, price in enumerate(steps, 1):
        monkeypatch.setattr("time.time", lambda: TELEGRAM_START + index * 60)
        observe(app, price, stage=stage, clock=TELEGRAM_START + index * 60)
        assert len(client.sent) == 1
        assert len(app.rule_state.pending_telegram_notices()) == 1
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    monkeypatch.setattr("time.time", lambda: TELEGRAM_START + 1801)
    for _ in range(3):
        app._retry_telegram_notices()
    # The third 2.8% step is below entry, so it must not replace the last profitable alert.
    assert steps[-1] < 100
    assert len(client.sent) == 2 and "LƯỢT 2" in client.sent[-1]
    assert len(client.sent[-1].splitlines()) == 2 and not app.rule_state.pending_telegram_notices()


@pytest.mark.parametrize("stage", ["ARM", "DYN"])
def test_failed_delivery_and_new_step_keep_only_latest_alert(subject, monkeypatch, stage):
    app, client = subject
    original = app.telegram.notify_protect_alert
    monkeypatch.setattr(app.telegram, "notify_protect_alert", lambda **_kwargs: False)
    initial = 103.5 if stage == "DYN" else 105
    old = observe(app, initial, stage=stage)
    observe(app, initial - 2.8 if stage == "ARM" else initial * .972, stage=stage)
    assert not client.sent and len(app.rule_state.pending_telegram_notices()) == 1
    monkeypatch.setattr("time.time", lambda: TELEGRAM_START + 61)
    monkeypatch.setattr(app.telegram, "notify_protect_alert", original)
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    app._retry_telegram_notices()
    assert len(client.sent) == 1 and "LƯỢT 2" in client.sent[0]
    app._notify_rule_signal("HDB", old, {"price": initial}, execution_mode="REAL")
    assert len(client.sent) == 1 and not app.rule_state.pending_telegram_notices()


@pytest.mark.parametrize("repeat", [False, True])
def test_invalid_step_evidence_cannot_bypass_repeat_guards(subject, repeat):
    app, client = subject
    decision = observe(app, 103.5, repeat=repeat)
    decision.details["protect_occurrence"] = "HDB|REAL:trade|DYN|2"
    decision.details["protect_step"].update(number=2, previous_price=103.5, price=103.45)
    app._notify_rule_signal("HDB", decision, {"price": 103.45}, execution_mode="REAL")
    assert len(client.sent) == 1 and not app.rule_state.pending_telegram_notices()


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_dynamic_start_is_retained_once_and_cannot_create_or_consume_a_sale(subject, monkeypatch, mode):
    app, client = subject
    trade = f"{mode}:start"
    app.rule_state.update_position_metrics("HDB", trade, profit_pct=1.4, market_price=22.97)
    snapshot = {"symbol": "HDB", "execution_mode": mode, "price": 22.97, "peak_price": 22.97,
                "mfe_pct": 1.4, "protect_price": 22.88, "start_pct": 1.32, "trail_pct": 1.92, "policy": "AUTO"}
    assert app.rule_state.start_dynamic("HDB", trade, active=False, snapshot=snapshot) == {}
    stored = app.rule_state.start_dynamic("HDB", trade, active=True, snapshot=snapshot)
    assert not stored.get("dynamic_alert_count") and not stored.get("dynamic_protection_count")
    decision = StrategyDecision("WAIT", "HDB", "HOLD_POSITION", details={
        "trade_id": trade, "protect_dynamic_start_notice": stored["protect_dynamic_start_notice"]})
    original = app.telegram.notify_dynamic_started
    monkeypatch.setattr(app.telegram, "notify_dynamic_started", lambda **_kwargs: False)
    app._notify_rule_signal("HDB", decision, {"price": 22.97}, execution_mode=mode)
    assert not client.sent and len(app.rule_state.pending_telegram_notices()) == 1
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    monkeypatch.setattr("time.time", lambda: TELEGRAM_START + 61)
    monkeypatch.setattr(app.telegram, "notify_dynamic_started", original)
    app._retry_telegram_notices()
    assert len(client.sent) == 1 and "DYNAMIC START" in client.sent[0]
    assert "START +1.32% 22,952đ" in client.sent[0]
    assert "TRAIL −1.92% 22,970đ→22,529đ" in client.sent[0]
    assert "SELL" not in client.sent[0]
    assert app.rule_state.start_dynamic("HDB", trade, active=True, snapshot={**snapshot, "price": 23}) == stored
    app._notify_rule_signal("HDB", decision, {"price": 23}, execution_mode=mode)
    assert len(client.sent) == 1 and not app.rule_state.pending_telegram_notices()


@pytest.mark.parametrize("control", ["protect_armed", "dynamic_protect", "group", "master"])
def test_dynamic_start_obeys_existing_notification_controls(subject, control):
    app, client = subject
    if control == "group":
        app.settings.telegram_groups["position_exits"] = False
    elif control == "master":
        app.settings.telegram_enabled = False
    else:
        app.settings.telegram_notifications[control] = False
    snapshot = {"symbol": "HDB", "execution_mode": "REAL", "price": 23, "peak_price": 23,
                "mfe_pct": 1.5, "protect_price": 22.9, "start_pct": 1.32, "trail_pct": 1.92,
                "policy": "AUTO", "started_at": TELEGRAM_START}
    app._notify_rule_signal("HDB", StrategyDecision("WAIT", "HDB", "HOLD_POSITION", details={
        "trade_id": "trade", "protect_dynamic_start_notice": snapshot}), {"price": 23}, execution_mode="REAL")
    assert not client.sent and not app.rule_state.pending_telegram_notices()


@pytest.mark.parametrize("entry_price", [0.0, 22.65])
def test_start_message_prices_use_cost_and_peak_not_current_quote(subject, entry_price):
    app, client = subject
    assert app.telegram.notify_dynamic_started(
        symbol="HDB", execution_mode="REAL", price=22.15, entry_price=entry_price,
        mfe_pct=(23.45 / 22.65 - 1) * 100, peak_price=23.45, protect_price=23.226,
        start_pct=1.31775, trail_pct=1.91673, policy="ALERT", started_at=TELEGRAM_START,
    )
    text, = client.sent
    assert "START +1.32% 22,948đ" in text
    assert "TRAIL −1.92% 23,450đ→23,001đ" in text
    assert "Giá 22,150đ · VỐN 22,650đ" in text and "GIỮ: CHƯA LƯU" in text


@pytest.mark.parametrize("entry_price", [0.0, 22.65])
def test_arm_message_shows_activation_price_and_peak_from_same_cost_basis(subject, entry_price):
    app, client = subject
    assert app.telegram.notify_protect_armed(
        symbol="HDB", execution_mode="REAL", price=23.5, entry_price=entry_price,
        mfe_pct=(24.3 / 22.65 - 1) * 100, peak_price=24.3, protect_price=23.6196,
        arm_pct=7, policy="AUTO", sellable_quantity=400, armed_at=TELEGRAM_START,
    )
    text, = client.sent
    assert "ARM +7% 24,236đ" in text
    assert len(text.splitlines()) == 2
    assert "Giá 23,500đ" in text and "PROTECT 23,620đ" in text


def test_unknown_cost_cannot_invent_arm_price_from_current_quote(subject):
    app, client = subject
    assert app.telegram.notify_protect_armed(
        symbol="HDB", execution_mode="REAL", price=23.5, mfe_pct=0,
        peak_price=0, protect_price=0, arm_pct=7, policy="ALERT",
        sellable_quantity=400, armed_at=TELEGRAM_START,
    )
    text, = client.sent
    assert "ARM +7% THIẾU GIÁ VỐN" in text
    assert "25,145đ" not in text


def test_disabled_start_and_trail_do_not_show_active_price_thresholds(subject):
    app, client = subject
    assert app.telegram.notify_dynamic_started(
        symbol="HDB", execution_mode="PAPER", price=22.15, entry_price=22.65,
        mfe_pct=3.53, peak_price=23.45, protect_price=23.226,
        start_pct=1.31775, trail_pct=1.91673, policy="ALERT", started_at=TELEGRAM_START,
        start_enabled=False, trail_enabled=False,
    )
    text, = client.sent
    assert "START OFF" in text and "TRAIL OFF" in text
    assert "22,948đ" not in text and "23,001đ" not in text


@pytest.mark.parametrize("start_enabled,trail_enabled", [(True, True), (False, True), (True, False)])
def test_start_snapshot_uses_the_real_atr_gate_and_preserves_rule_action(subject, start_enabled, trail_enabled):
    app, client = subject
    params = StaticRuleParameters(normal_atr_activation_enabled=start_enabled,
                                  normal_atr_trail_enabled=trail_enabled)
    bars = [{"time": index, "open": 100, "high": 101, "low": 99, "close": 100,
             "closed": True} for index in range(30)]
    for price, expected in [(100.8, not start_enabled), (101.2, True)]:
        decision = StaticRule(params).evaluate({"symbol": "HDB", "bars": bars,
            "confirmed_market_state": "UPTREND"}, {"trade_id": "start", "position_quantity": 1000,
            "position": {"avg_price": 100, "current_price": price, "peak_profit_pct": price - 100,
                         "quantity": 1000, "trade_quantity": 1000, "managed_by_app": True,
                         "em_modes": ["NORMAL"], "sl_enabled": False}})
        assert decision.action == "WAIT" and not decision.event
        assert decision.details["dynamic_start_active"] is expected
        assert decision.details["normal_atr_pct"] == 2
    assert not client.sent and not app.rule_state.pending_telegram_notices()


def test_qualified_step_lease_is_shared_and_failed_old_step_cannot_win_over_newest(subject, monkeypatch):
    app, client = subject
    app.telegram = None  # Record real rule steps without delivering them yet.
    first = observe(app, 103.5)
    second = observe(app, 103.5 * .972)
    from viking_v2.connections.telegram import SignalTelegramService
    app.telegram = SignalTelegramService(client, chat_id="offline")
    queued = []
    from viking_v2.dashboard.actions import DashboardActionsMixin
    monkeypatch.setattr(DashboardActionsMixin, "_dispatch_telegram_notice", lambda self, identity, service: queued.append(identity))
    app._notify_rule_signal("HDB", first, {"price": 103.5}, execution_mode="REAL")
    first_id = queued[-1]
    lease = app.rule_state.claim_telegram_notice(first_id)
    assert lease
    app._notify_rule_signal("HDB", second, {"price": 103.5 * .972}, execution_mode="REAL")
    second_id = queued[-1]
    another = RuleStateStore(app.rule_state.store.path)
    assert another.claim_telegram_notice(second_id) is None
    app.rule_state.finish_telegram_notice(first_id, lease["attempt_id"], sent=False)
    assert another.claim_telegram_notice(first_id) is None
    lease = another.claim_telegram_notice(second_id)
    assert lease
    another.finish_telegram_notice(second_id, lease["attempt_id"], sent=True)
    assert not another.pending_telegram_notices() and not client.sent


def test_start_is_once_per_trade_even_after_another_trade_and_a_stale_snapshot(subject):
    app, client = subject
    def emit(trade):
        snapshot = {"symbol": "HDB", "execution_mode": "REAL", "price": 23, "peak_price": 23,
                    "mfe_pct": 1.5, "protect_price": 22.9, "start_pct": 1.32, "trail_pct": 1.92,
                    "policy": "AUTO", "started_at": TELEGRAM_START}
        app._notify_rule_signal("HDB", StrategyDecision("WAIT", "HDB", "HOLD_POSITION", details={
            "trade_id": trade, "protect_dynamic_start_notice": snapshot}), {"price": 23}, execution_mode="REAL")
    emit("first")
    emit("next")
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    emit("first")
    emit("next")
    assert len(client.sent) == 2


# protect telegram delivery
def event(index=1, *, stage="DYN", trade="trade"):
    return StrategyDecision("WAIT", "HDB", "PROTECT_ALERT", event="PROTECT_ALERT", details={
        "trade_id": trade, "protection_stage": stage, "protect_occurrence": f"{trade}:{stage}:{index}",
        "normal_policy": "ALERT", "normal_dynamic_enabled": True,
        "normal_peak_price": 23.45, "normal_mfe_pct": (23.45 / 22.65 - 1) * 100,
        "normal_trigger_price": 23.226, "sell_share_pct": 33,
        "normal_retention_enabled": True, "normal_retention_pct": 72,
        "normal_retention_until_enabled": True, "normal_retention_until_pct": 5,
    })


def recover(app, clock, *, mode="REAL", stage="DYN", stale=False):
    quiet = event(stage=stage)
    quiet.reason, quiet.event = "HOLD_POSITION", ""
    app._notify_rule_signal("HDB", quiet, {
        "symbol": "HDB", "price": 23.3, "received_at": clock, "stale": stale,
    }, execution_mode=mode)


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("stage", ["ARM", "DYN"])
@pytest.mark.parametrize("cooldown", [0, 30])
def test_hdb_three_prices_one_floor_send_once_across_restart(subject, monkeypatch, mode, stage, cooldown):
    app, telegram = subject
    app.settings.telegram_cooldown_minutes["protect" if stage == "ARM" else "dynamic_protect"] = cooldown
    before = app.settings.to_dict()
    for index, (seconds, price) in enumerate(((0, 22.5), (120, 22.45), (121, 22.4)), 1):
        monkeypatch.setattr("time.time", lambda: TELEGRAM_START + seconds)
        app.rule_state = RuleStateStore(app.rule_state.store.path)
        app._notify_rule_signal("HDB", event(index, stage=stage), {"price": price}, execution_mode=mode)
        assert len(telegram.sent) == 1
    assert not app.rule_state.pending_telegram_notices()
    assert app.settings.to_dict() == before
    text = telegram.sent[0]
    assert "Giá 22,500đ ≤ 23,226đ" in text
    assert "ALERT" in text and "SELL" not in text
    assert "33%" not in text and "START ATR" not in text and "SAU ARM AUTO" not in text
    if stage == "DYN":
        assert "GIỮ 72% LÃI 23,226đ" in text
    assert len(text.splitlines()) == 2
    assert "HDB" in text and "23,226đ" in text


@pytest.mark.parametrize("stage", ["ARM", "DYN"])
def test_missing_and_stale_quotes_do_not_rearm_but_real_recovery_does(subject, monkeypatch, stage):
    app, telegram = subject
    app._notify_rule_signal("HDB", event(stage=stage), {"price": 22.5}, execution_mode="REAL")
    recover(app, TELEGRAM_START, stage=stage, stale=True)
    app._notify_rule_signal("HDB", StrategyDecision("WAIT", "HDB", "NO_DATA"), {}, execution_mode="REAL")
    app._notify_rule_signal("HDB", event(2, stage=stage), {"price": 22.4}, execution_mode="REAL")
    assert len(telegram.sent) == 1
    recover(app, TELEGRAM_START, stage=stage)
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    app._notify_rule_signal("HDB", event(3, stage=stage), {"price": 22.5}, execution_mode="REAL")
    assert len(telegram.sent) == 2


def test_new_breach_still_obeys_saved_cooldown_after_restart(subject, monkeypatch):
    app, telegram = subject
    app.settings.telegram_cooldown_minutes["dynamic_protect"] = 30
    app._notify_rule_signal("HDB", event(), {"price": 22.5}, execution_mode="REAL")
    recover(app, TELEGRAM_START)
    monkeypatch.setattr("time.time", lambda: TELEGRAM_START + 120)
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    app._notify_rule_signal("HDB", event(2), {"price": 22.45}, execution_mode="REAL")
    assert len(telegram.sent) == 1
    monkeypatch.setattr("time.time", lambda: TELEGRAM_START + 1801)
    app._notify_rule_signal("HDB", event(3), {"price": 22.4}, execution_mode="REAL")
    app._notify_rule_signal("HDB", event(4), {"price": 22.35}, execution_mode="REAL")
    assert len(telegram.sent) == 2


def test_failed_delivery_coalesces_latest_price_and_retries_once(subject, monkeypatch):
    app, telegram = subject
    original = app.telegram.notify_protect_alert
    monkeypatch.setattr(app.telegram, "notify_protect_alert", lambda **_kwargs: False)
    for index, price in enumerate((22.5, 22.45, 22.4), 1):
        app._notify_rule_signal("HDB", event(index), {"price": price}, execution_mode="REAL")
    pending = app.rule_state.pending_telegram_notices()
    assert not telegram.sent and len(pending) == 1
    assert pending[0]["payload"]["price"] == 22.4
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    monkeypatch.setattr("time.time", lambda: TELEGRAM_START + 61)
    monkeypatch.setattr(app.telegram, "notify_protect_alert", original)
    app._retry_telegram_notices()
    app._retry_telegram_notices()
    assert len(telegram.sent) == 1 and "22,400đ" in telegram.sent[0]
    assert not app.rule_state.pending_telegram_notices()


def wait_payload():
    return {"notice_kind": "EXIT_WAIT", "symbol": "HDB", "execution_mode": "REAL", "kind": "PROTECT DYN",
            "policy": "ALERT", "price": 22.45, "sellable_quantity": 400, "held_quantity": 400,
            "auto_sell_paused": True, "peak_price": 23.45, "protect_price": 23.226,
            "observed_at": TELEGRAM_START, "occurrence": "paused"}


def test_switching_notice_type_cannot_resend_a_delivered_state(subject):
    app, telegram = subject
    app._notify_rule_signal("HDB", event(), {"price": 22.5}, execution_mode="REAL")
    paused = event(2)
    paused.details.update(auto_sell_paused=True, exit_wait_notices=[wait_payload()])
    app._notify_rule_signal("HDB", paused, {"price": 22.45}, execution_mode="REAL")
    app._notify_rule_signal("HDB", event(3), {"price": 22.4}, execution_mode="REAL")
    assert len(telegram.sent) == 2 and "TỰ BÁN TẮT" in telegram.sent[1]


def test_trade_and_book_keep_independent_notification_episodes(subject):
    app, telegram = subject
    for mode, trade in (("REAL", "trade"), ("PAPER", "trade"), ("REAL", "next-trade")):
        app._notify_rule_signal("HDB", event(trade=trade), {"price": 22.5}, execution_mode=mode)
    assert len(telegram.sent) == 3


@pytest.mark.parametrize("cooldown", [0, 30])
def test_legacy_pending_protect_prices_do_not_drain_as_a_burst(subject, monkeypatch, cooldown):
    app, telegram = subject
    app.settings.telegram_cooldown_minutes["dynamic_protect"] = cooldown
    key = "TELEGRAM|EXIT|DYN|REAL|TRADE|HDB"
    with app.rule_state._lock:
        raw = app.rule_state._read()
        for index, price in enumerate((22.5, 22.45, 22.4)):
            identity = f"legacy-{index}"
            raw["telegram_notices"][identity] = {
                "id": identity, "alert_key": key, "occurrence": identity, "category": "dynamic_protect",
                "symbol": "HDB", "execution_mode": "REAL", "destination": "offline",
                "created_at": TELEGRAM_START - 120 + index, "retry_at": 0,
                "payload": {"notice_kind": "PROTECT_HIT", "symbol": "HDB", "execution_mode": "REAL",
                    "price": price, "mfe_pct": 3.53, "peak_price": 23.45, "protect_price": 23.226,
                    "sell_pct": 33, "dynamic": True, "stage": "DYN", "policy": "ALERT"},
            }
        app.rule_state.store.write(raw)
    app.rule_state = RuleStateStore(app.rule_state.store.path)
    app._retry_telegram_notices()
    assert len(telegram.sent) == 1 and not app.rule_state.pending_telegram_notices()


def test_claim_serializes_bucket_and_rechecks_current_cooldown(subject):
    app, _ = subject
    state = app.rule_state
    key = "TELEGRAM|EXIT|DYN|REAL|TRADE|HDB"
    notice = {"category": "dynamic_protect", "symbol": "HDB", "execution_mode": "REAL",
              "destination": "offline", "payload": wait_payload()}
    first = state.queue_telegram_notice(key, "first", notice)
    other = deepcopy(notice)
    other["payload"].update(auto_sell_paused=False, sellable_quantity=0)
    second = state.queue_telegram_notice(key, "second", other)
    another_process = RuleStateStore(state.store.path)
    leased = state.claim_telegram_notice(first, cooldowns={"dynamic_protect": 1800})
    assert leased and another_process.claim_telegram_notice(second, cooldowns={"dynamic_protect": 1800}) is None
    state.finish_telegram_notice(first, leased["attempt_id"], sent=True)
    assert another_process.claim_telegram_notice(second, cooldowns={"dynamic_protect": 1800}) is None
    assert len(state.pending_telegram_notices()) == 1  # Retain the other valid state until cooldown ends.
