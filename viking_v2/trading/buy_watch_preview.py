"""Hypothetical BUY observations; never create orders, fills or trade cycles."""
from math import isfinite

from .buy_watch import watch_visible
from .portfolio import board_price
from .validation import decisions_for_mode, quote_is_fresh, timestamp_value
from ..rules.business import StaticRuleParameters, protect_level


def positive(value):
    try:
        number = float(value or 0)
    except (ValueError, TypeError, OverflowError):
        return 0.0
    return number if isfinite(number) and number > 0 else 0.0


def reference_price(intent):
    saved = (intent.details.get("buy_watch") or {}).get("simulation") or {}
    for value, source in ((saved.get("entry_price"), saved.get("price_source", "LO_GIA_DINH")),
                          (intent.limit_price if intent.order_type == "LO" else 0, "LO_GOC"),
                          (intent.details.get("signal_price"), "GIA_TIN_HIEU")):
        price = positive(value)
        if price:
            return price, source
    # reservation_price can be the ceiling used for sizing, never a fill basis.
    return 0.0, "CHUA_CO_GIA"


def reference_levels(intent, params, simulation=None):
    rule = StaticRuleParameters.from_dict(params or {})
    arm_enabled = (params or {}).get("normal_arm_enabled", True)
    simulation = simulation if simulation is not None else (intent.details.get("buy_watch") or {}).get("simulation") or {}
    entry = positive(simulation.get("entry_price")) or reference_price(intent)[0]
    sl_pct = -abs(intent.sl_value) if intent.sl_mode == "PERCENT" and intent.sl_value else rule.initial_sl_pct
    sl = (intent.sl_value if intent.sl_mode == "PRICE" and intent.sl_value > 0 else entry * (1 + sl_pct / 100)) if intent.sl_enabled else 0.0
    sl_pct = (sl / entry - 1) * 100 if sl and entry else 0.0
    tp_pct = intent.tp_value if intent.tp_mode == "PERCENT" and intent.tp_value > 0 else rule.take_profit_pct
    tp = (intent.tp_value if intent.tp_mode == "PRICE" and intent.tp_value > 0 else entry * (1 + tp_pct / 100)) if (
        "TP" in intent.em_modes or intent.tp_mode in {"PRICE", "PERCENT"} and intent.tp_value > 0) else 0.0
    tp_pct = (tp / entry - 1) * 100 if tp and entry else 0.0
    atr = positive(simulation.get("atr_pct")) or positive(intent.details.get("atr14_daily_pct"))
    mfe = max(0.0, (positive(simulation.get("high_price")) / entry - 1) * 100) if entry else 0.0
    previous = positive(simulation.get("protect_floor"))
    if simulation.get("retention_pct", rule.normal_retention_pct) != rule.normal_retention_pct:
        previous = 0.0
    level = protect_level(entry, mfe, rule.normal_arm_pct, rule.normal_giveback_pct,
        dynamic_enabled=rule.normal_dynamic_enabled, sl_price=sl, atr_pct=atr,
        atr_multiplier=rule.normal_atr_multiplier, atr_activation_multiplier=rule.normal_atr_activation_multiplier,
        atr_activation_enabled=rule.normal_atr_activation_enabled, atr_trail_enabled=rule.normal_atr_trail_enabled,
        retention_pct=rule.normal_retention_pct, retention_until_pct=rule.normal_retention_until_pct,
        retention_enabled=rule.normal_retention_enabled, retention_until_enabled=rule.normal_retention_until_enabled,
        previous_trigger_price=previous)
    normal = "NORMAL" in intent.em_modes
    active = normal and level.active and (arm_enabled if level.state == "ARM" else rule.normal_dynamic_enabled)
    start = entry * (1 + atr * rule.normal_atr_activation_multiplier / 100) if atr and rule.normal_atr_activation_enabled else 0.0
    return dict(entry=entry, sl=sl, sl_pct=sl_pct, tp=tp, tp_pct=tp_pct, normal=normal,
                arm=entry * (1 + rule.normal_arm_pct / 100) if normal and arm_enabled else 0.0,
                start=start if normal and rule.normal_dynamic_enabled else 0.0,
                start_enabled=rule.normal_atr_activation_enabled, dynamic=rule.normal_dynamic_enabled,
                atr_pct=atr, protect=level.trigger_price if active else 0.0, stage=level.state,
                retention_pct=rule.normal_retention_pct)


def _observation(tick, symbol, now):
    if (not isinstance(tick, dict) or tick.get("boardId") != "G1"
            or tick.get("price_source") != "MATCH" or tick.get("price_frozen")):
        return None
    # A saved last valid matched tick is usable after close; daily high/low and
    # synthetic CLOSE bars are not observations of this hypothetical position.
    check = dict(tick)
    observed = timestamp_value(check.get("received_at", check.get("timestamp")))
    if tick.get("frozen") and str(tick.get("source", "")).upper() in {"WS", "REST"}:
        check.pop("frozen", None)
        valid = observed <= now + 2 and quote_is_fresh(check, symbol, now=observed)
    else:
        valid = quote_is_fresh(check, symbol, now=now)
    price = board_price(positive(tick.get("price")))
    return (price, observed) if valid and price > 0 and observed > 0 else None


def observe_reference(intent, tick, params, *, now, details=None):
    """Return new metadata only. Extrema cover admitted samples, not full history."""
    watch = dict(intent.details.get("buy_watch") or {})
    simulation = dict(watch.get("simulation") or {})
    entry, source = reference_price(intent)
    if entry:
        simulation.update(entry_price=entry, price_source=source)
        simulation.setdefault("high_price", entry)
        simulation.setdefault("low_price", entry)
    observation = _observation(tick, intent.symbol, now)
    origin = intent.handed_off_at or intent.claimed_at or intent.created_at
    if observation:
        price, observed = observation
        cutoff = max(origin, positive(simulation.get("reset_at")))
        if observed >= cutoff and observed > positive(simulation.get("last_observed_at")):
            if not entry:
                entry = price
                simulation.update(entry_price=entry, price_source="GIA_BAT_DAU_THEO_DOI")
            simulation.setdefault("started_at", observed)
            simulation.update(last_price=price, last_observed_at=observed,
                high_price=max(entry, positive(simulation.get("high_price")), price),
                low_price=min(entry, positive(simulation.get("low_price")) or entry, price),
                samples=int(simulation.get("samples", 0)) + 1)
    # ATR is a closed-daily-bar statistic, never take another position's MFE/floor.
    details = details if isinstance(details, dict) else {}
    atr = positive(details.get("atr14_daily_pct")) or positive(intent.details.get("atr14_daily_pct"))
    if atr:
        simulation.update(atr_pct=atr, atr_asof=details.get("atr14_daily_asof", intent.details.get("atr14_daily_asof", "")))
    if entry:
        levels = reference_levels(intent, params, simulation)
        simulation.update(protect_floor=levels["protect"], retention_pct=levels["retention_pct"])
    if simulation:
        watch["simulation"] = simulation
    return watch


def update_reference_previews(queue, status, params):
    """Persist reference observations on the serialized worker, away from Tk."""
    status = status if isinstance(status, dict) else {}
    now = queue._now()
    ticks, saved = status.get("ticks") or {}, status.get("last_valid_ticks") or {}
    phases = status.get("symbol_phases") or {}
    with queue._lock:
        for intent in queue.list_all():
            if not watch_visible(intent, now):
                continue
            tick = ticks.get(intent.symbol)
            phase = str(phases.get(intent.symbol, status.get("market_status", ""))).upper()
            if phase in {"CLOSED", "BREAK", "LUNCH"} and not _observation(tick, intent.symbol, now):
                last = saved.get(intent.symbol)
                tick = {**last, "frozen": True} if isinstance(last, dict) else tick
            decision = decisions_for_mode(status, intent.execution_mode).get(intent.symbol) or {}
            watch = observe_reference(intent, tick, params, now=now, details=decision.get("details"))
            if watch != intent.details.get("buy_watch"):
                queue._update(intent.id, details={**intent.details, "buy_watch": watch})


def set_reference_price(queue, order_id, price):
    price = positive(price)
    if not price:
        raise ValueError("Giá LO giả định phải lớn hơn 0.")
    with queue._lock:
        intent = queue.get(order_id)
        if not intent or not watch_visible(intent, queue._now()):
            raise ValueError("Bản ghi tham khảo đã hết hạn hoặc thay đổi.")
        if reference_price(intent)[0] == price:
            return intent
        watch = dict(intent.details["buy_watch"])
        watch["simulation"] = dict(entry_price=price, price_source="LO_GIA_DINH", high_price=price, low_price=price,
                                    reset_at=queue._now())
        return queue._update(intent.id, details={**intent.details, "buy_watch": watch})
