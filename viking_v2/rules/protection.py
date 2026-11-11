"""Shared sale basis and repeat eligibility for ARM and pre-ARM DYNAMIC."""
from __future__ import annotations

PROTECTION_EVENTS = frozenset({"NORMAL_PROTECTION", "DYNAMIC_PROTECTION"})


def exit_priority(event, fraction=1.0, triggered=()):
    """A partial TP must yield to E, while legacy full TP keeps its priority."""
    priorities = {"STOP_LOSS": 5, "TAKE_PROFIT": 4 if fraction >= 1 else 2,
                  "INDICATOR_EXIT": 3, "NORMAL_PROTECTION": 1,
                  "DYNAMIC_PROTECTION": 1, "PRICE_PROTECTION": 1}
    events = [*str(event or "").upper().split("+"), *(triggered or ())]
    return max((priorities.get(str(value).upper(), 0) for value in events), default=0)


def policy_for_stage(params, stage):
    """Resolve ARM/DYNAMIC independently, retaining legacy shared settings."""
    from ..exit_modes import normalize_normal_policy
    read = params.get if isinstance(params, dict) else lambda key, default=None: getattr(params, key, default)
    arm = read("normal_policy", "AUTO")
    return normalize_normal_policy((read("dynamic_policy", None) or arm) if stage == "DYN" else arm)


def protection_stages(reason, details):
    """Identify old/new protection requests without mistaking SL/E for them."""
    details = details if isinstance(details, dict) else {}
    events = set(str(reason or "").upper().split("+"))
    events.update(str(value).upper() for value in details.get("triggered_events", []) or [])
    stages = {stage for stage, event in (("ARM", "NORMAL_PROTECTION"), ("DYN", "DYNAMIC_PROTECTION"))
              if event in events}
    if not stages and events.intersection({"PRICE_PROTECTION", "PROTECT"}):
        stage = str(details.get("protection_stage", "")).upper()
        # A legacy request with no stage cannot be proved safe under a mixed
        # policy. Cancel it locally if either protection group is now ALERT.
        stages = {stage} if stage in {"ARM", "DYN"} else {"ARM", "DYN"}
    return stages


def dynamic_floor_previous(position, retention_pct):
    """An operator edit to retention rebases DYNAMIC; unchanged rules keep their floor."""
    previous = position.get("dynamic_retention_pct", position.get("normal_retention_pct"))
    if previous is not None and abs(float(previous) - float(retention_pct)) > 1e-9:
        return 0.0
    return float(position.get("dynamic_trigger_price", 0.0) or 0.0)


def observe_protect_floor(position, trigger_price, *, stage, retention_pct=None):
    """Shared price-only floor persistence for trades and reference signals."""
    trigger = max(0.0, float(trigger_price or 0))
    if trigger <= 0:
        return
    prefix = "dynamic" if stage == "DYN" else "normal"
    previous = (dynamic_floor_previous(position, retention_pct) if stage == "DYN" and retention_pct is not None
                else float(position.get(prefix + "_trigger_price", 0) or 0))
    if stage == "ARM" and (position.get("normal_protection_count") or position.get("normal_alert_count")):
        previous = 0.0
    position[prefix + "_trigger_price"] = max(0.0, previous, trigger)


def sale_options(params, stage):
    dynamic = stage == "DYN"
    return (params.dynamic_sell_pct if dynamic else params.normal_sell_pct,
            params.dynamic_sell_basis if dynamic else params.normal_sell_basis,
            bool(params.dynamic_repeat_enabled if dynamic else params.normal_repeat_enabled))


def sale_quantity(remaining, original, fraction, basis="REMAINING"):
    from ..trading.portfolio import round_lot_down, sell_quantity_for_fraction
    base = max(remaining, original) if basis == "ORIGINAL" and fraction < 1 else remaining
    return min(round_lot_down(remaining), sell_quantity_for_fraction(base, fraction))


def arm_repeat_peak_key(policy):
    return "normal_alert_repeat_peak_price" if policy == "ALERT" else "normal_repeat_peak_price"


def observe_arm_repeat(position, *, price, entry, arm_pct):
    """Track a post-sale high separately; falling-step repeats need no rebound."""
    from math import isfinite
    if not all(isfinite(value) and value > 0 for value in (price, entry)):
        return
    for policy in ("AUTO", "ALERT"):
        alert = policy == "ALERT"
        count = int(position.get("normal_alert_count" if alert else "normal_protection_count", 0) or 0)
        if not alert and position.get("normal_protection_done"):
            count = max(1, count)
        if not count or (not alert and position.get("normal_repeat_pending")):
            continue
        key = arm_repeat_peak_key(policy)
        peak = float(position.get(key, 0) or 0)
        anchor = float(position.get("normal_last_alert_price" if alert else "normal_last_trigger_price", 0) or 0)
        if not isfinite(anchor) or anchor <= 0:
            continue
        if peak > 0 or (price > anchor + 1e-9 and price + 1e-9 >= entry * (1 + arm_pct / 100)):
            position[key] = max(peak, price)


def repeat_trigger_price(position, *, stage, policy, repeat, level, step_pct, entry_price=0.0):
    """ARM trails each recovery round; pre-ARM DYNAMIC keeps its price steps."""
    from math import isfinite

    prefix = "dynamic" if stage == "DYN" else "normal"
    alert = policy == "ALERT"
    count = int(position.get(prefix + ("_alert_count" if alert else "_protection_count"), 0) or 0)
    if not alert and position.get(prefix + "_protection_done"):
        count = max(1, count)
    if count == 0:
        return level
    if not repeat:
        return 0.0
    if not isfinite(step_pct) or not 0 < step_pct < 100:
        return 0.0
    if stage == "ARM":
        peak = float(position.get(arm_repeat_peak_key(policy), 0) or 0)
        previous = float(position.get("normal_last_alert_price" if alert else "normal_last_trigger_price", 0) or 0)
        entry = float(entry_price or position.get("entry_avg_price", 0) or 0)
        if ((policy != "ALERT" and position.get("normal_repeat_pending"))
                or not all(isfinite(value) and value > 0 for value in (previous, entry))):
            return 0.0
        return max(previous, peak if isfinite(peak) else 0.0) - entry * step_pct / 100
    previous = float(position.get(prefix + ("_last_alert_price" if alert else "_last_trigger_price"), 0) or 0)
    if not isfinite(previous) or previous <= 0 or not isfinite(step_pct) or not 0 < step_pct < 100:
        return 0.0
    return min(level, previous * (1.0 - step_pct / 100.0))


def repeat_ready(position, *, stage, policy, repeat, price, level, step_pct, entry_price=0.0):
    threshold = repeat_trigger_price(position, stage=stage, policy=policy, repeat=repeat,
                                     level=level, step_pct=step_pct, entry_price=entry_price)
    return bool(price > 0 and threshold > 0 and price <= threshold + 1e-9)


def arm_repeat_level(level, position, *, policy, repeat, entry_price, step_pct):
    """Use the next falling step or the new round's higher trailing threshold."""
    from dataclasses import replace
    count = int(position.get("normal_alert_count" if policy == "ALERT" else "normal_protection_count", 0) or 0)
    if policy != "ALERT" and position.get("normal_protection_done"):
        count = max(1, count)
    if not count:
        return level
    anchor = float(position.get("normal_last_alert_price" if policy == "ALERT" else "normal_last_trigger_price", 0) or 0)
    peak = max(anchor, float(position.get(arm_repeat_peak_key(policy), 0) or 0))
    trigger = repeat_trigger_price(position, stage="ARM", policy=policy, repeat=repeat,
        level=level.trigger_price, step_pct=step_pct, entry_price=entry_price)
    return replace(level, peak_price=peak, trigger_price=trigger,
        trigger_profit_pct=(trigger / entry_price - 1) * 100 if entry_price > 0 else 0.0,
        active=trigger > 0, state="ARM" if trigger > 0 else "REARM")
