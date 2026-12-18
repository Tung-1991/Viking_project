from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime
from math import isfinite
from typing import Any, Iterable

from ..config import DEFAULT_RULE_PARAMETERS, merge_rule_parameters
from ..models import StrategyDecision
from ..exit_modes import normalize_indicator_exit_policy, normalize_normal_policy
from ..trading.market import VN_TZ, active_trading_minutes, normalize_exchange, validate_buy_window
from .observations import ema_cross_evidence


def closes(rows: Iterable[dict[str, Any]]) -> list[float]:
    values: list[float] = []
    for row in rows or []:
        try:
            value = float(row.get("close", 0.0) or 0.0)
        except (AttributeError, TypeError, ValueError):
            continue
        if value > 0:
            values.append(value)
    return values

def ema(values: Iterable[float], period: int) -> list[float]:
    source = [float(value) for value in values]
    if not source:
        return []
    period = max(1, int(period or 1))
    alpha = 2.0 / (period + 1.0)
    output = [source[0]]
    for value in source[1:]:
        output.append((value * alpha) + (output[-1] * (1.0 - alpha)))
    return output

def sma(values: Iterable[float], period: int) -> list[float | None]:
    source = [float(value) for value in values]
    period = max(1, int(period or 1))
    output: list[float | None] = []
    running = 0.0
    for index, value in enumerate(source):
        running += value
        if index >= period:
            running -= source[index - period]
        output.append(running / period if index + 1 >= period else None)
    return output

def rsi(values: Iterable[float], period: int = 14) -> list[float | None]:
    source = [float(value) for value in values]
    if not source:
        return []
    period = max(1, int(period or 14))
    output: list[float | None] = [None] * len(source)
    if len(source) <= period:
        return output
    gains = [max(0.0, source[i] - source[i - 1]) for i in range(1, len(source))]
    losses = [max(0.0, source[i - 1] - source[i]) for i in range(1, len(source))]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    def value(gain: float, loss: float) -> float:
        if loss == 0:
            return 100.0 if gain > 0 else 50.0
        return 100.0 - (100.0 / (1.0 + gain / loss))

    output[period] = value(avg_gain, avg_loss)
    for index in range(period + 1, len(source)):
        avg_gain = ((avg_gain * (period - 1)) + gains[index - 1]) / period
        avg_loss = ((avg_loss * (period - 1)) + losses[index - 1]) / period
        output[index] = value(avg_gain, avg_loss)
    return output

def crossover_signal(
    rows: Iterable[dict[str, Any]],
    fast: int = 3,
    slow: int = 6,
    rsi_period: int = 14,
    *,
    sell_fast: int | None = None,
    sell_slow: int | None = None,
    prefer: str = "BUY",
    buy_use_ema: bool = True,
    buy_use_rsi: bool = True,
    buy_signal_require_ema_cross: bool = True,
    sell_use_ema: bool = True,
    sell_use_rsi: bool = True,
    sell_signal_require_ema_cross: bool = False,
) -> str:
    rows = list(rows or [])
    values = closes(rows)
    buy_fast = max(1, int(fast or 3))
    buy_slow = max(1, int(slow or 6))
    exit_fast = max(1, int(sell_fast if sell_fast is not None else buy_fast))
    exit_slow = max(1, int(sell_slow if sell_slow is not None else buy_slow))
    if len(values) < 2:
        return ""
    current = indicator_snapshot(
        rows, buy_fast, buy_slow, rsi_period,
        sell_fast=exit_fast, sell_slow=exit_slow,
    )
    previous = indicator_snapshot(
        rows[:-1], buy_fast, buy_slow, rsi_period,
        sell_fast=exit_fast, sell_slow=exit_slow,
    )
    return crossover_signal_from_snapshots(
        current,
        previous,
        prefer=prefer,
        buy_use_ema=buy_use_ema,
        buy_use_rsi=buy_use_rsi,
        buy_signal_require_ema_cross=buy_signal_require_ema_cross,
        sell_use_ema=sell_use_ema,
        sell_use_rsi=sell_use_rsi,
        sell_signal_require_ema_cross=sell_signal_require_ema_cross,
    )


def _indicator_number(source: dict[str, Any], key: str) -> float | None:
    try:
        value = source.get(key)
        parsed = None if value is None else float(value)
        return parsed if parsed is not None and isfinite(parsed) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _signal_side_ready(
    current: dict[str, Any] | None, previous: dict[str, Any] | None, *,
    side: str, use_ema: bool, use_rsi: bool, require_cross: bool,
) -> bool:
    """Distinguish an evaluated false condition from unavailable indicator data."""
    current = current if isinstance(current, dict) else {}
    previous = previous if isinstance(previous, dict) else {}
    if current.get("signal_ready") is False:
        return False
    required = []
    if use_ema:
        required.extend(_indicator_number(current, f"{side}_ema_{key}") for key in ("fast", "slow"))
        if require_cross:
            required.extend(_indicator_number(previous, f"{side}_ema_{key}") for key in ("fast", "slow"))
    if use_rsi:
        required.extend(_indicator_number(current, key) for key in ("rsi", "rsi_previous"))
    try:
        count = int(current["sample_count"]) if current.get("sample_count") is not None else None
    except (TypeError, ValueError):
        count = None
    slow_period = int(current.get(f"{side}_ema_slow_period", 1) or 1)
    period = int(current.get("rsi_period", 1) or 1)
    history = max(2, slow_period + 1 if use_ema else 2, period + 2 if use_rsi else 2)
    return (count is None or count >= history) and not any(value is None for value in required)


def crossover_signal_from_snapshots(
    current: dict[str, Any] | None,
    previous: dict[str, Any] | None,
    *,
    prefer: str = "BUY",
    buy_use_ema: bool = True,
    buy_use_rsi: bool = True,
    buy_signal_require_ema_cross: bool = True,
    sell_use_ema: bool = True,
    sell_use_rsi: bool = True,
    sell_signal_require_ema_cross: bool = False,
) -> str:
    """Evaluate BUY levels (or an optional fresh cross) and SELL conditions.

    ``current`` may be an unfinished daily candle rebuilt from a live tick or
    an intraday source bar. BUY defaults to requiring a fresh upward cross.
    When its fresh-cross option is enabled, compare with the preceding
    observation of that same candle, not repeatedly with yesterday's close.
    SELL defaults to exit EMA levels; the optional legacy mode requires a fresh
    downward cross. RSI compares against ``rsi_previous`` in both modes.
    """
    current = current if isinstance(current, dict) else {}
    previous = previous if isinstance(previous, dict) else {}
    if current.get("signal_ready") is False:
        return ""

    number = _indicator_number
    current_rsi = number(current, "rsi")
    previous_daily_rsi = number(current, "rsi_previous")
    current_buy_fast = number(current, "buy_ema_fast")
    current_buy_slow = number(current, "buy_ema_slow")
    previous_buy_fast = number(previous, "buy_ema_fast")
    previous_buy_slow = number(previous, "buy_ema_slow")
    current_sell_fast = number(current, "sell_ema_fast")
    current_sell_slow = number(current, "sell_ema_slow")
    previous_sell_fast = number(previous, "sell_ema_fast")
    previous_sell_slow = number(previous, "sell_ema_slow")
    buy_ready = _signal_side_ready(
        current, previous, side="buy", use_ema=buy_use_ema, use_rsi=buy_use_rsi,
        require_cross=buy_signal_require_ema_cross,
    )
    sell_ready = _signal_side_ready(
        current, previous, side="sell", use_ema=sell_use_ema, use_rsi=sell_use_rsi,
        require_cross=sell_signal_require_ema_cross,
    )

    # Each side requires its own previous EMA only when its cross option is ON.
    buy_ema_ok = buy_ready and (
        not buy_use_ema or (
            current_buy_fast > current_buy_slow
            and (not buy_signal_require_ema_cross or previous_buy_fast <= previous_buy_slow)
        )
    )
    sell_ema_ok = sell_ready and (
        not sell_use_ema or (
            current_sell_fast < current_sell_slow
            and (not sell_signal_require_ema_cross or previous_sell_fast >= previous_sell_slow)
        )
    )
    buy_signal = buy_ready and bool(buy_use_ema or buy_use_rsi) and (
        (not buy_use_ema or buy_ema_ok)
        and (not buy_use_rsi or current_rsi > previous_daily_rsi)
    )
    sell_signal = sell_ready and bool(sell_use_ema or sell_use_rsi) and (
        (not sell_use_ema or sell_ema_ok)
        and (not sell_use_rsi or current_rsi < previous_daily_rsi)
    )
    if str(prefer or "BUY").upper() == "SELL":
        if sell_signal:
            return "SELL"
        if buy_signal:
            return "BUY"
    else:
        if buy_signal:
            return "BUY"
        if sell_signal:
            return "SELL"
    return ""

def indicator_snapshot(
    rows: Iterable[dict[str, Any]],
    fast: int = 3,
    slow: int = 6,
    rsi_period: int = 14,
    *,
    sell_fast: int | None = None,
    sell_slow: int | None = None,
) -> dict[str, Any]:
    """Return the exact latest values used by the static M/B rule."""
    rows = list(rows)
    values = closes(rows)
    fast = max(1, int(fast or 3))
    slow = max(1, int(slow or 6))
    rsi_period = max(1, int(rsi_period or 14))
    sell_fast = max(1, int(sell_fast if sell_fast is not None else fast))
    sell_slow = max(1, int(sell_slow if sell_slow is not None else slow))
    fast_values = ema(values, fast) if values else []
    slow_values = ema(values, slow) if values else []
    sell_fast_values = ema(values, sell_fast) if values else []
    sell_slow_values = ema(values, sell_slow) if values else []
    rsi_values = rsi(values, rsi_period) if values else []
    current_rsi = rsi_values[-1] if rsi_values else None
    previous_rsi = rsi_values[-2] if len(rsi_values) >= 2 else None
    return {
        "sample_count": len(values),
        "ema_fast_period": fast,
        "ema_slow_period": slow,
        "rsi_period": rsi_period,
        "ema_fast": fast_values[-1] if fast_values else None,
        "ema_slow": slow_values[-1] if slow_values else None,
        "buy_ema_fast_period": fast,
        "buy_ema_slow_period": slow,
        "buy_ema_fast": fast_values[-1] if fast_values else None,
        "buy_ema_slow": slow_values[-1] if slow_values else None,
        "sell_ema_fast_period": sell_fast,
        "sell_ema_slow_period": sell_slow,
        "sell_ema_fast": sell_fast_values[-1] if sell_fast_values else None,
        "sell_ema_slow": sell_slow_values[-1] if sell_slow_values else None,
        "rsi": current_rsi,
        "rsi_previous": previous_rsi,
        "rsi_previous_time": rows[-2].get("time", "") if len(rows) >= 2 else "",
    }

def crossover_count(rows: Iterable[dict[str, Any]], fast: int = 3, slow: int = 6, window: int = 10,
                    *, after_session: str = "") -> int:
    rows = [row for row in (rows or []) if closes([row])]
    values = closes(rows)
    if len(values) < 2:
        return 0
    fast_values = ema(values, fast)
    slow_values = ema(values, slow)
    start = max(1, len(values) - max(1, int(window or 10)))
    # Equality is neutral, just as it is in the live EMA memory. Find the
    # latest real side before this window, then count strict side changes.
    previous = 0
    for index in range(start - 1, -1, -1):
        previous = 1 if fast_values[index] > slow_values[index] else -1 if fast_values[index] < slow_values[index] else 0
        if previous:
            break
    count = 0
    for index in range(start, len(values)):
        current = 1 if fast_values[index] > slow_values[index] else -1 if fast_values[index] < slow_values[index] else 0
        if current:
            after_reset = True
            if after_session:
                after_reset = datetime.fromtimestamp(float(rows[index]["time"]), VN_TZ).date().isoformat() > after_session
            count += int(previous != 0 and current != previous and after_reset)
            previous = current
    return count


def whipsaw_reset_profile(reset: dict | None, fast: int, slow: int) -> dict:
    """A reset belongs to its BUY EMA pair; changing the pair restores raw history."""
    row = reset if isinstance(reset, dict) else {}
    try:
        cutoff = date.fromisoformat(row.get("after_session", "")).isoformat()
        valid = row.get("id") and row.get("pair") == f"{fast}/{slow}"
    except (ValueError, TypeError):
        return {}
    return {**row, "after_session": cutoff} if valid else {}


def whipsaw_snapshot(rows, fast=3, slow=6, window=10, *, reset=None) -> dict:
    """Shared LIVE/PAPER/replay/preview count; EMA always retains its full seed."""
    rows = list(rows)
    raw = crossover_count(rows, fast, slow, window)
    active = whipsaw_reset_profile(reset, fast, slow)
    if active:
        try:
            count = crossover_count(rows, fast, slow, window, after_session=active["after_session"])
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            # Unverifiable candle dates cannot grant a manual bypass.
            active, count = {}, raw
    else:
        count = raw
    return {"whipsaw_crossovers": count, "whipsaw_raw_crossovers": raw,
            "whipsaw_reset_id": active.get("id", ""),
            "whipsaw_reset_after": active.get("after_session", "")}


def pivot_points(rows: list[dict[str, Any]], left: int = 3, right: int = 3) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
    left = max(1, int(left or 3))
    right = max(1, int(right or 3))
    highs: list[tuple[int, float]] = []
    lows: list[tuple[int, float]] = []
    for index in range(left, len(rows) - right):
        try:
            high = float(rows[index].get("high", 0.0) or 0.0)
            low = float(rows[index].get("low", 0.0) or 0.0)
            left_rows = rows[index - left:index]
            right_rows = rows[index + 1:index + right + 1]
            neighbor_highs = [float(row.get("high", 0.0) or 0.0) for row in left_rows + right_rows]
            neighbor_lows = [float(row.get("low", 0.0) or 0.0) for row in left_rows + right_rows]
        except (AttributeError, TypeError, ValueError):
            continue
        if high > 0 and all(high > value for value in neighbor_highs):
            highs.append((index, high))
        if low > 0 and all(low < value for value in neighbor_lows if value > 0):
            lows.append((index, low))
    return highs, lows

EXPOSURE_DEFAULTS = dict(DEFAULT_RULE_PARAMETERS["exposure"])

@dataclass
class StaticRuleParameters:
    ma_period: int = int(DEFAULT_RULE_PARAMETERS["ma_period"])
    pivot_left: int = int(DEFAULT_RULE_PARAMETERS["pivot_left"])
    pivot_right: int = int(DEFAULT_RULE_PARAMETERS["pivot_right"])
    pivot_horizontal_pct: float = float(DEFAULT_RULE_PARAMETERS["pivot_horizontal_pct"])
    ma_zone_pct: float = float(DEFAULT_RULE_PARAMETERS["ma_zone_pct"])
    confirm_sessions: int = int(DEFAULT_RULE_PARAMETERS["confirm_sessions"])
    volume_confirmation: bool = bool(DEFAULT_RULE_PARAMETERS["volume_confirmation"])
    volume_average_sessions: int = int(DEFAULT_RULE_PARAMETERS["volume_average_sessions"])
    high_volume_ratio: float = float(DEFAULT_RULE_PARAMETERS["high_volume_ratio"])
    low_volume_ratio: float = float(DEFAULT_RULE_PARAMETERS["low_volume_ratio"])
    buy_ema_fast: int = int(DEFAULT_RULE_PARAMETERS["buy_ema_fast"])
    buy_ema_slow: int = int(DEFAULT_RULE_PARAMETERS["buy_ema_slow"])
    sell_ema_fast: int = int(DEFAULT_RULE_PARAMETERS["sell_ema_fast"])
    sell_ema_slow: int = int(DEFAULT_RULE_PARAMETERS["sell_ema_slow"])
    rsi_period: int = int(DEFAULT_RULE_PARAMETERS["rsi_period"])
    buy_signal_use_ema: bool = bool(DEFAULT_RULE_PARAMETERS["buy_signal_use_ema"])
    buy_signal_use_rsi: bool = bool(DEFAULT_RULE_PARAMETERS["buy_signal_use_rsi"])
    buy_signal_require_ema_cross: bool = bool(DEFAULT_RULE_PARAMETERS["buy_signal_require_ema_cross"])
    buy_signal_session_cross_enabled: bool = bool(DEFAULT_RULE_PARAMETERS["buy_signal_session_cross_enabled"])
    buy_ema_cross_mode: str = "VA"
    buy_ema_cross_sessions: int = 3
    buy_ema_va_lookback_enabled: bool = False
    buy_volume_enabled: bool = bool(DEFAULT_RULE_PARAMETERS["buy_volume_enabled"])
    buy_volume_average_sessions: int = int(DEFAULT_RULE_PARAMETERS["buy_volume_average_sessions"])
    buy_volume_min_ratio: float = float(DEFAULT_RULE_PARAMETERS["buy_volume_min_ratio"])
    sell_signal_use_ema: bool = bool(DEFAULT_RULE_PARAMETERS["sell_signal_use_ema"])
    sell_signal_use_rsi: bool = bool(DEFAULT_RULE_PARAMETERS["sell_signal_use_rsi"])
    sell_signal_require_ema_cross: bool = bool(DEFAULT_RULE_PARAMETERS["sell_signal_require_ema_cross"])
    # OFF is controlled per trade by the IND_EXIT E/M switch. When E is ON,
    # ALERT reports the original VA EMA/RSI exit without placing an order;
    # E AUTO sells its configured fraction; ARM/DYNAMIC have independent settings.
    indicator_exit_policy: str = str(DEFAULT_RULE_PARAMETERS["indicator_exit_policy"])
    indicator_exit_sell_pct: float = float(DEFAULT_RULE_PARAMETERS["indicator_exit_sell_pct"])
    indicator_exit_sell_basis: str = str(DEFAULT_RULE_PARAMETERS["indicator_exit_sell_basis"])
    indicator_exit_repeat_enabled: bool = bool(DEFAULT_RULE_PARAMETERS["indicator_exit_repeat_enabled"])
    max_positions: int = int(DEFAULT_RULE_PARAMETERS["max_positions"])
    initial_sl_pct: float = float(DEFAULT_RULE_PARAMETERS["initial_sl_pct"])
    reentry_sl_pct: float = float(DEFAULT_RULE_PARAMETERS["reentry_sl_pct"])
    loss_lock_count: int = int(DEFAULT_RULE_PARAMETERS["loss_lock_count"])
    loss_lock_hours: int = int(DEFAULT_RULE_PARAMETERS["loss_lock_hours"])
    loss_lock_mode: str = str(DEFAULT_RULE_PARAMETERS["loss_lock_mode"])
    no_compound_enabled: bool = bool(DEFAULT_RULE_PARAMETERS["no_compound_enabled"])
    force_min_lot_enabled: bool = bool(DEFAULT_RULE_PARAMETERS["force_min_lot_enabled"])
    take_profit_pct: float = float(DEFAULT_RULE_PARAMETERS["take_profit_pct"])
    take_profit_sell_pct: float = float(DEFAULT_RULE_PARAMETERS["take_profit_sell_pct"])
    normal_arm_pct: float = float(DEFAULT_RULE_PARAMETERS["normal_arm_pct"])
    normal_sell_pct: float = float(DEFAULT_RULE_PARAMETERS["normal_sell_pct"])
    normal_sell_basis: str = "ORIGINAL"
    dynamic_sell_pct: float = 33.0
    dynamic_sell_basis: str = "ORIGINAL"
    dynamic_repeat_enabled: bool = True
    protect_config_version: int = 2
    normal_giveback_pct: float = float(DEFAULT_RULE_PARAMETERS["normal_giveback_pct"])
    # DYNAMIC uses Wilder ATR(14) from completed daily candles.  START and
    # TRAIL intentionally have separate multipliers: delaying activation must
    # not also widen the floor once protection is active.
    normal_atr_activation_multiplier: float = float(
        DEFAULT_RULE_PARAMETERS["normal_atr_activation_multiplier"]
    )
    normal_atr_multiplier: float = float(DEFAULT_RULE_PARAMETERS["normal_atr_multiplier"])
    normal_atr_activation_enabled: bool = bool(
        DEFAULT_RULE_PARAMETERS["normal_atr_activation_enabled"]
    )
    normal_atr_trail_enabled: bool = bool(DEFAULT_RULE_PARAMETERS["normal_atr_trail_enabled"])
    normal_retention_pct: float = float(DEFAULT_RULE_PARAMETERS["normal_retention_pct"])
    normal_retention_until_pct: float = float(
        DEFAULT_RULE_PARAMETERS["normal_retention_until_pct"]
    )
    normal_retention_enabled: bool = bool(DEFAULT_RULE_PARAMETERS["normal_retention_enabled"])
    normal_retention_until_enabled: bool = bool(
        DEFAULT_RULE_PARAMETERS["normal_retention_until_enabled"]
    )
    # NORMAL remains the compatibility key; operators only see PROTECT.
    normal_policy: str = str(DEFAULT_RULE_PARAMETERS["normal_policy"])
    dynamic_policy: str | None = None
    normal_dynamic_enabled: bool = bool(DEFAULT_RULE_PARAMETERS["normal_dynamic_enabled"])
    # Research switch: start pre-ARM DYNAMIC from the first sellable quote.
    # Existing accounts keep their pre-settlement floor unless enabled.
    normal_t2_reset_enabled: bool = bool(DEFAULT_RULE_PARAMETERS["normal_t2_reset_enabled"])
    normal_repeat_enabled: bool = bool(DEFAULT_RULE_PARAMETERS["normal_repeat_enabled"])
    normal_repeat_below_arm_enabled: bool = bool(DEFAULT_RULE_PARAMETERS["normal_repeat_below_arm_enabled"])
    whipsaw_enabled: bool = bool(DEFAULT_RULE_PARAMETERS["whipsaw_enabled"])
    whipsaw_n: int = int(DEFAULT_RULE_PARAMETERS["whipsaw_n"])
    whipsaw_x: int = int(DEFAULT_RULE_PARAMETERS["whipsaw_x"])
    buy_confirmation_enabled: bool = bool(DEFAULT_RULE_PARAMETERS["buy_confirmation_enabled"])
    buy_confirmation_minutes: int = int(DEFAULT_RULE_PARAMETERS["buy_confirmation_minutes"])
    buy_confirmation_require_ema: bool = bool(
        DEFAULT_RULE_PARAMETERS["buy_confirmation_require_ema"]
    )
    buy_confirmation_require_rsi: bool = bool(
        DEFAULT_RULE_PARAMETERS["buy_confirmation_require_rsi"]
    )
    buy_window_enabled: bool = bool(DEFAULT_RULE_PARAMETERS["buy_window_enabled"])
    buy_window_start: str = str(DEFAULT_RULE_PARAMETERS["buy_window_start"])
    exposure: dict[str, float] = field(default_factory=lambda: dict(EXPOSURE_DEFAULTS))

    def __post_init__(self) -> None:
        self.buy_confirmation_enabled = bool(self.buy_confirmation_enabled)
        self.buy_signal_use_ema = bool(self.buy_signal_use_ema)
        self.buy_signal_use_rsi = bool(self.buy_signal_use_rsi)
        self.buy_signal_require_ema_cross = bool(self.buy_signal_require_ema_cross)
        self.buy_signal_session_cross_enabled = bool(self.buy_signal_session_cross_enabled)
        self.buy_ema_cross_mode = str(self.buy_ema_cross_mode).upper()
        self.buy_ema_va_lookback_enabled = bool(self.buy_ema_va_lookback_enabled)
        if self.buy_ema_cross_mode not in {"VA", "SESSIONS"}:
            raise ValueError("Giữ EMA phải là VA hoặc SESSIONS")
        self.buy_ema_cross_sessions = int(self.buy_ema_cross_sessions)
        if not 1 <= self.buy_ema_cross_sessions <= 250:
            raise ValueError("Giữ EMA phải từ 1 đến 250 phiên")
        for key in ("normal_sell_basis", "dynamic_sell_basis", "indicator_exit_sell_basis"):
            value = str(getattr(self, key)).upper()
            if value not in {"ORIGINAL", "REMAINING"}:
                raise ValueError("Cơ sở bán phải là ORIGINAL hoặc REMAINING")
            setattr(self, key, value)
        if not 0 < float(self.dynamic_sell_pct) <= 100:
            raise ValueError("KL bán Dynamic phải từ trên 0 đến 100%")
        if not 0 < float(self.indicator_exit_sell_pct) <= 100:
            raise ValueError("KL bán E phải từ trên 0 đến 100%")
        if not 0 < float(self.take_profit_sell_pct) <= 100:
            raise ValueError("KL bán TP phải từ trên 0 đến 100%")
        self.dynamic_repeat_enabled = bool(self.dynamic_repeat_enabled)
        self.indicator_exit_repeat_enabled = bool(self.indicator_exit_repeat_enabled)
        self.buy_volume_enabled = bool(self.buy_volume_enabled)
        self.sell_signal_use_ema = bool(self.sell_signal_use_ema)
        self.sell_signal_use_rsi = bool(self.sell_signal_use_rsi)
        self.sell_signal_require_ema_cross = bool(self.sell_signal_require_ema_cross)
        self.indicator_exit_policy = normalize_indicator_exit_policy(
            self.indicator_exit_policy
        )
        try:
            self.buy_confirmation_minutes = max(1, min(120, int(self.buy_confirmation_minutes or 5)))
        except (TypeError, ValueError):
            self.buy_confirmation_minutes = 5
        self.buy_confirmation_require_ema = bool(self.buy_confirmation_require_ema)
        self.buy_confirmation_require_rsi = bool(self.buy_confirmation_require_rsi)
        self.buy_window_enabled = bool(self.buy_window_enabled)
        self.buy_window_start = str(self.buy_window_start).strip()
        self.normal_policy = normalize_normal_policy(self.normal_policy)
        self.dynamic_policy = normalize_normal_policy(self.dynamic_policy or self.normal_policy)
        self.normal_dynamic_enabled = bool(self.normal_dynamic_enabled)
        self.normal_t2_reset_enabled = bool(self.normal_t2_reset_enabled)
        self.normal_repeat_enabled = bool(self.normal_repeat_enabled)
        self.normal_repeat_below_arm_enabled = bool(self.normal_repeat_below_arm_enabled)
        self.loss_lock_mode = str(self.loss_lock_mode or "TIMED").upper()
        if self.loss_lock_mode not in {"TIMED", "BLOCK"}:
            raise ValueError("Khóa sau lỗ phải là TIMED hoặc BLOCK")
        validate_buy_window(self.buy_window_start, "15:00")

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "StaticRuleParameters":
        configured = dict(raw) if isinstance(raw, dict) else {}
        legacy_protect_policy = str(configured.get("normal_policy", "") or "").upper() in {
            "CLASSIC", "TSL",
        }
        # One normalization path supplies canonical defaults and preserves
        # legacy EMA/ATR migrations for sparse account JSON.
        merged = merge_rule_parameters(configured)
        allowed = {name for name in cls.__dataclass_fields__}
        values = {key: value for key, value in merged.items() if key in allowed}
        if legacy_protect_policy:
            values["normal_policy"] = "AUTO"
            values["normal_dynamic_enabled"] = False
        if isinstance(values.get("exposure"), dict):
            values["exposure"] = {
                **EXPOSURE_DEFAULTS,
                **{str(key).upper(): float(value) for key, value in values["exposure"].items()},
            }
        return cls(**values)

    def to_dict(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}

    def validate(self) -> "StaticRuleParameters":
        """Reject settings the engine cannot execute as the UI describes."""
        positive_integers = {
            "MA dài hạn": self.ma_period,
            "Pivot trái": self.pivot_left,
            "Pivot phải": self.pivot_right,
            "Số phiên xác nhận": self.confirm_sessions,
            "Volume trung bình": self.volume_average_sessions,
            "Volume BUY trung bình": self.buy_volume_average_sessions,
            "BUY EMA nhanh": self.buy_ema_fast,
            "BUY EMA chậm": self.buy_ema_slow,
            "SELL EMA nhanh": self.sell_ema_fast,
            "SELL EMA chậm": self.sell_ema_slow,
            "RSI": self.rsi_period,
            "Số position": self.max_positions,
            "Số LOSS khóa": self.loss_lock_count,
            "Giờ khóa": self.loss_lock_hours,
            "Whipsaw N": self.whipsaw_n,
            "Whipsaw X": self.whipsaw_x,
        }
        invalid = next((name for name, value in positive_integers.items() if int(value) < 1), "")
        if invalid:
            raise ValueError(f"{invalid} phải lớn hơn 0")
        if self.buy_ema_slow <= self.buy_ema_fast:
            raise ValueError("BUY EMA chậm phải lớn hơn BUY EMA nhanh")
        if self.sell_ema_slow <= self.sell_ema_fast:
            raise ValueError("SELL EMA chậm phải lớn hơn SELL EMA nhanh")
        if self.whipsaw_x < 2:
            raise ValueError("Whipsaw X phải từ 2 phiên")
        if not (self.buy_signal_use_ema or self.buy_signal_use_rsi):
            raise ValueError("Tín hiệu BUY phải bật ít nhất EMA hoặc RSI")
        if not (self.sell_signal_use_ema or self.sell_signal_use_rsi):
            raise ValueError("Tín hiệu SELL phải bật ít nhất EMA hoặc RSI")
        if not 0 < self.buy_volume_min_ratio <= 10:
            raise ValueError("Tỷ lệ Volume BUY phải lớn hơn 0 và không quá 10")
        if self.initial_sl_pct >= 0 or self.reentry_sl_pct >= 0:
            raise ValueError("Stop Loss phải là số âm")
        if not 0 < self.normal_sell_pct <= 100:
            raise ValueError("Tỷ lệ bán PROTECT phải lớn hơn 0 và không quá 100%")
        if not 0 < self.take_profit_sell_pct <= 100:
            raise ValueError("Tỷ lệ bán TP phải lớn hơn 0 và không quá 100%")
        if not 0 < self.normal_giveback_pct <= 100:
            raise ValueError("Mức giảm PROTECT phải lớn hơn 0 và không quá 100%")
        if not 0 < self.normal_atr_multiplier <= 10:
            raise ValueError("Hệ số ATR TRAIL của PROTECT phải lớn hơn 0 và không quá 10")
        if not 0 < self.normal_atr_activation_multiplier <= 10:
            raise ValueError("Hệ số ATR START của PROTECT phải lớn hơn 0 và không quá 10")
        if not 0 <= self.normal_retention_pct <= 100:
            raise ValueError("Tỷ lệ giữ MFE của PROTECT phải từ 0 đến 100%")
        if (
            self.normal_retention_enabled and self.normal_retention_until_enabled
            and self.normal_retention_pct > 0
            and not 0 < self.normal_retention_until_pct <= self.normal_arm_pct
        ):
            raise ValueError("Ngưỡng giữ MFE phải nằm từ 0 đến ARM")
        if min(self.take_profit_pct, self.normal_arm_pct) < 0:
            raise ValueError("Ngưỡng lợi nhuận không được là số âm")
        if min(self.pivot_horizontal_pct, self.ma_zone_pct) < 0:
            raise ValueError("Sai số Pivot và vùng MA không được là số âm")
        if self.high_volume_ratio < self.low_volume_ratio or self.low_volume_ratio < 0:
            raise ValueError("Volume cao phải lớn hơn hoặc bằng Volume thấp")
        if any(not 0 <= float(value) <= 1 for value in self.exposure.values()):
            raise ValueError("Tỷ trọng thị trường phải nằm trong 0–100%")
        if self.buy_confirmation_enabled:
            if not (self.buy_confirmation_require_ema or self.buy_confirmation_require_rsi):
                raise ValueError("Xác nhận BUY phải chọn ít nhất EMA hoặc RSI")
            if not 1 <= self.buy_confirmation_minutes <= 120:
                raise ValueError("Xác nhận BUY phải từ 1 đến 120 phút")
        validate_buy_window(self.buy_window_start, "15:00")
        return self

    @property
    def ema_fast(self) -> int:
        """Compatibility alias for callers that still mean the BUY pair."""
        return self.buy_ema_fast

    @ema_fast.setter
    def ema_fast(self, value: int) -> None:
        self.buy_ema_fast = int(value)

    @property
    def ema_slow(self) -> int:
        """Compatibility alias for callers that still mean the BUY pair."""
        return self.buy_ema_slow

    @ema_slow.setter
    def ema_slow(self, value: int) -> None:
        self.buy_ema_slow = int(value)


def buy_confirmation_conditions(
    indicators: dict[str, Any] | None,
    params: StaticRuleParameters,
) -> dict[str, bool]:
    """Current hold conditions layered on the enabled base BUY conditions."""
    values = indicators if isinstance(indicators, dict) else {}
    try:
        ema_ok = float(values.get("buy_ema_fast")) > float(values.get("buy_ema_slow"))
    except (TypeError, ValueError):
        ema_ok = False
    try:
        rsi_ok = float(values.get("rsi")) > float(values.get("rsi_previous"))
    except (TypeError, ValueError):
        rsi_ok = False
    selected_ok = (
        (not params.buy_confirmation_require_ema or ema_ok)
        and (not params.buy_confirmation_require_rsi or rsi_ok)
    )
    return {"ema": ema_ok, "rsi": rsi_ok, "selected": selected_ok}


def advance_buy_confirmation(
    state: dict[str, Any] | None,
    *,
    raw_trigger: bool,
    indicators: dict[str, Any] | None,
    observed_at: datetime,
    exchange: str,
    params: StaticRuleParameters,
    working_dates: Iterable[str] | None = None,
    holidays: Iterable[str] | None = None,
    max_observation_gap_seconds: float | None = None,
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """Advance one BUY candidate using only active minutes of its exchange."""
    if not params.buy_confirmation_enabled:
        return {}, "BYPASS", {}
    if not (params.buy_confirmation_require_ema or params.buy_confirmation_require_rsi):
        return {}, "INVALID", {"reason": "BUY_CONFIRMATION_NO_CONDITION"}
    market = normalize_exchange(exchange)
    if not market:
        return {}, "INVALID", {"reason": "UNKNOWN_EXCHANGE"}
    current = dict(state or {})
    if current.get("updated_at") and max_observation_gap_seconds is not None:
        previous_observation = datetime.fromisoformat(str(current["updated_at"]))
        if active_trading_minutes(previous_observation, observed_at, market,
                                  working_dates=working_dates, holidays=holidays) * 60 > max_observation_gap_seconds:
            current = {}  # Unobserved downtime is not confirmation time.
    rule_signature = (
        f"{params.buy_confirmation_minutes}:"
        f"{int(params.buy_confirmation_require_ema)}:"
        f"{int(params.buy_confirmation_require_rsi)}"
    )
    if current and current.get("rule_signature") != rule_signature:
        current = {}
    started_now = False
    if not current.get("active"):
        if not raw_trigger:
            return {}, "IDLE", {}
        current = {
            "active": True,
            "started_at": observed_at.isoformat(),
            "exchange": market,
            "rule_signature": rule_signature,
        }
        started_now = True
    try:
        started_at = datetime.fromisoformat(str(current.get("started_at") or ""))
    except ValueError:
        return {}, "CANCELLED", {"reason": "BUY_CONFIRMATION_STATE_INVALID"}
    checks = buy_confirmation_conditions(indicators, params)
    held = active_trading_minutes(
        started_at, observed_at, market,
        working_dates=working_dates, holidays=holidays,
    )
    details = {
        "signal_time": started_at.isoformat(),
        "observed_time": observed_at.isoformat(),
        "minutes_held": min(float(params.buy_confirmation_minutes), max(0.0, held)),
        "minutes_required": params.buy_confirmation_minutes,
        "require_ema": params.buy_confirmation_require_ema,
        "require_rsi": params.buy_confirmation_require_rsi,
        "ema_ok": checks["ema"],
        "rsi_ok": checks["rsi"],
    }
    if not checks["selected"]:
        details["reason"] = "BUY_CONFIRMATION_BROKEN"
        return {}, "CANCELLED", details
    if held >= params.buy_confirmation_minutes and not started_now:
        details["confirmed_time"] = observed_at.isoformat()
        return {}, "CONFIRMED", details
    current["updated_at"] = observed_at.isoformat()
    return current, "WAITING", details

def _working_bars(rows: list[dict[str, Any]], signal_mode: str) -> list[dict[str, Any]]:
    values = [dict(row) for row in rows or [] if isinstance(row, dict)]
    # Anything other than an explicit REALTIME drops the unfinished candle: a
    # caller that forgot the mode must not trade on a bar that can still change.
    if str(signal_mode or "CLOSED").upper() != "REALTIME" and values and not bool(values[-1].get("closed", True)):
        values.pop()
    return values


def entry_volume_snapshot(
    bars: list[dict[str, Any]],
    sessions: int = 20,
) -> dict[str, Any]:
    """Compare the current candle volume with completed prior sessions.

    In REALTIME the last daily candle is cumulative volume known at the current
    instant. Historical input only uses preceding candles, so LIVE/PAPER and
    intraday replay never consume future volume.
    """
    rows = [row for row in bars if isinstance(row, dict)]
    lookback = max(1, int(sessions or 20))
    if not rows:
        return {
            "ready": False,
            "current": 0.0,
            "average": 0.0,
            "ratio": 0.0,
            "history_count": 0,
            "sessions": lookback,
        }
    try:
        current = max(0.0, float(rows[-1].get("volume", 0.0) or 0.0))
    except (TypeError, ValueError):
        current = 0.0
    history: list[float] = []
    for row in rows[:-1]:
        try:
            volume = float(row.get("volume", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        if volume > 0 and bool(row.get("closed", True)):
            history.append(volume)
    history = history[-lookback:]
    average = sum(history) / len(history) if history else 0.0
    ready = len(history) >= lookback and average > 0
    return {
        "ready": ready,
        "current": current,
        "average": average,
        "ratio": current / average if average > 0 else 0.0,
        "history_count": len(history),
        "sessions": lookback,
    }


@dataclass(frozen=True, slots=True)
class ProtectLevel:
    """One trader-facing PROTECT level shared by live, PAPER and backtest."""

    mfe_pct: float
    peak_price: float
    activation_mfe_pct: float
    effective_trail_pct: float
    trigger_price: float
    trigger_profit_pct: float
    active: bool
    state: str


def average_true_range_snapshot(
    bars: list[dict[str, Any]],
    period: int = 14,
) -> tuple[float, float]:
    """Return Wilder ATR in price units and % of the last valid closed close."""
    values = [row for row in bars if isinstance(row, dict) and bool(row.get("closed", True))]
    length = max(1, int(period or 14))
    if len(values) < length:
        return 0.0, 0.0
    true_ranges: list[float] = []
    previous_close = 0.0
    for row in values:
        high = float(row.get("high", 0.0) or 0.0)
        low = float(row.get("low", 0.0) or 0.0)
        close = float(row.get("close", 0.0) or 0.0)
        if min(high, low, close) <= 0:
            continue
        true_range = high - low
        if previous_close > 0:
            true_range = max(
                true_range,
                abs(high - previous_close),
                abs(low - previous_close),
            )
        true_ranges.append(true_range)
        previous_close = close
    if len(true_ranges) < length or previous_close <= 0:
        return 0.0, 0.0
    atr = sum(true_ranges[:length]) / length
    for true_range in true_ranges[length:]:
        atr += (true_range - atr) / length
    return max(0.0, atr), max(0.0, atr / previous_close * 100.0)


def average_true_range_pct(bars: list[dict[str, Any]], period: int = 14) -> float:
    return average_true_range_snapshot(bars, period)[1]


def protect_level(
    entry_price: float,
    peak_profit_pct: float,
    arm_pct: float,
    trailing_gap_pct: float,
    *,
    dynamic_enabled: bool = False,
    sl_price: float = 0.0,
    atr_pct: float = 0.0,
    atr_multiplier: float = 0.6,
    atr_activation_multiplier: float | None = None,
    atr_activation_enabled: bool = True,
    atr_trail_enabled: bool = True,
    retention_pct: float = 0.0,
    retention_until_pct: float | None = None,
    retention_enabled: bool = True,
    retention_until_enabled: bool = True,
    previous_trigger_price: float = 0.0,
) -> ProtectLevel:
    """Calculate PROTECT from running MFE without using future data.

    At/above ARM, TRAIL subtracts percentage points from profit on entry cost.
    Below ARM, each enabled floor contributes independently.  START can gate
    both floors; with START off they begin after the first observed gain.
    With the retention cutoff off, retention continues until ARM.
    ``None`` preserves the V2 contract by reusing the trail multiplier.  A
    level below the actual SL is informational only.  A previously active
    level never moves down when ATR changes on a later session.
    """
    entry = max(0.0, float(entry_price or 0.0))
    mfe = max(0.0, float(peak_profit_pct or 0.0))
    arm = max(0.0, float(arm_pct or 0.0))
    trail = max(0.0, float(trailing_gap_pct or 0.0))
    armed = mfe + 1e-9 >= arm
    atr_distance = max(0.0, float(atr_pct or 0.0)) * max(
        0.0, float(atr_multiplier or 0.0),
    )
    activation_multiplier = (
        atr_multiplier
        if atr_activation_multiplier is None
        else atr_activation_multiplier
    )
    activation_distance = (
        max(0.0, float(atr_pct or 0.0)) * max(0.0, float(activation_multiplier or 0.0))
        if atr_activation_enabled else 0.0
    )
    atr_floor_enabled = bool(dynamic_enabled and atr_trail_enabled and float(atr_pct or 0.0) > 0)
    retention_floor_enabled = bool(
        dynamic_enabled and retention_enabled and float(retention_pct or 0.0) > 0
    )
    any_dynamic_floor = atr_floor_enabled or retention_floor_enabled
    effective = trail if armed or not dynamic_enabled else atr_distance if atr_floor_enabled else 0.0
    peak_price = entry * (1.0 + mfe / 100.0) if entry > 0 else 0.0
    calculated = (
        (entry * (1.0 + (mfe - trail) / 100.0) if armed else peak_price * (1.0 - effective / 100.0))
        if peak_price > 0 and (armed or atr_floor_enabled) else 0.0
    )
    retention = (
        min(100.0, max(0.0, float(retention_pct or 0.0)))
        if retention_floor_enabled else 0.0
    )
    retention_until = (
        arm
        if not retention_until_enabled or retention_until_pct is None
        else min(arm, max(0.0, float(retention_until_pct or 0.0)))
    )
    if (
        retention_floor_enabled and not armed and retention > 0 and entry > 0
        and mfe + 1e-9 < retention_until
    ):
        retained_profit_pct = mfe * retention / 100.0
        calculated = max(
            calculated,
            entry * (1.0 + retained_profit_pct / 100.0),
        )
    previous = max(0.0, float(previous_trigger_price or 0.0))
    sl_floor = max(0.0, float(sl_price or 0.0))
    significant = bool(
        armed
        or (
            any_dynamic_floor and (
                (atr_activation_enabled and activation_distance > 0
                 and mfe + 1e-9 >= activation_distance)
                or (not atr_activation_enabled and mfe > 0)
            )
        )
        or (any_dynamic_floor and previous > sl_floor + 1e-9)
    )
    trigger = max(calculated, previous) if significant else (
        previous if any_dynamic_floor else 0.0
    )
    trigger_profit = ((trigger / entry) - 1.0) * 100.0 if entry > 0 else 0.0
    active = bool(
        trigger > 0
        and significant
        and trigger > sl_floor + 1e-9
    )
    state = "ARM" if active and armed else "DYN" if active else "WAIT"
    return ProtectLevel(
        mfe_pct=mfe,
        peak_price=peak_price,
        activation_mfe_pct=activation_distance,
        effective_trail_pct=effective,
        trigger_price=trigger,
        trigger_profit_pct=trigger_profit,
        active=active,
        state=state,
    )


def protect_peak_for_sellable_phase(
    whole_peak_profit_pct: float,
    sellable_peak_profit_pct: float,
    arm_pct: float,
    *,
    reset_applied: bool,
) -> float:
    """Use the sellable peak only while an opted-in position is below ARM."""
    whole_peak = max(0.0, float(whole_peak_profit_pct or 0.0))
    if not reset_applied or whole_peak + 1e-9 >= float(arm_pct or 0.0):
        return whole_peak
    return max(0.0, float(sellable_peak_profit_pct or 0.0))


def normal_auto_stop_profit(
    peak_profit_pct: float,
    arm_pct: float,
    trailing_gap_pct: float,
) -> float:
    """Compatibility helper returning the ARM profit-point trailing P/L."""
    level = protect_level(
        1.0, peak_profit_pct, arm_pct, trailing_gap_pct,
        dynamic_enabled=False,
    )
    return level.trigger_profit_pct


def protect_rearm_mfe(peak_profit_pct: float, trail_pct: float) -> float:
    """MFE required before REPEAT may create another PROTECT event."""
    peak_factor = 1.0 + max(0.0, float(peak_profit_pct or 0.0)) / 100.0
    trail_factor = 1.0 + max(0.0, float(trail_pct or 0.0)) / 100.0
    return (peak_factor * trail_factor - 1.0) * 100.0

def classify_market_state(
    rows: list[dict[str, Any]],
    *,
    previous_state: str = "UNKNOWN",
    params: StaticRuleParameters | None = None,
) -> tuple[str, dict[str, Any]]:
    params = params or StaticRuleParameters()
    previous = str(previous_state or "UNKNOWN").upper()
    values = closes(rows)
    if len(values) < params.ma_period:
        return (previous if previous in EXPOSURE_DEFAULTS else "TRANSITION"), {"reason": "INSUFFICIENT_MARKET_BARS"}
    ma_values = sma(values, params.ma_period)
    ma = float(ma_values[-1] or 0.0)
    current = values[-1]
    highs, lows = pivot_points(rows, params.pivot_left, params.pivot_right)
    details = {"ma200": ma, "price": current, "pivot_highs": highs[-3:], "pivot_lows": lows[-3:]}
    volumes = [float(row.get("volume", 0.0) or 0.0) for row in rows if isinstance(row, dict)]
    lookback = max(1, params.volume_average_sessions)
    history = volumes[-lookback - 1:-1]
    average_volume = sum(history) / len(history) if history else 0.0
    volume_ratio = volumes[-1] / average_volume if volumes and average_volume > 0 else 0.0
    details.update(
        volume_confirmation_enabled=params.volume_confirmation,
        volume_average=average_volume,
        volume_ratio=volume_ratio,
        volume_confidence=(
            "OFF" if not params.volume_confirmation
            else "CAO" if volume_ratio >= params.high_volume_ratio
            else "THẤP" if 0 < volume_ratio < params.low_volume_ratio
            else "TRUNG BÌNH"
        ),
    )
    if len(highs) < 2 or len(lows) < 2:
        return (previous if previous in EXPOSURE_DEFAULTS else "TRANSITION"), details
    previous_high, current_high = highs[-2][1], highs[-1][1]
    previous_low, current_low = lows[-2][1], lows[-1][1]
    above_context = current >= ma * (1.0 - params.ma_zone_pct / 100.0)
    below_context = current <= ma * (1.0 + params.ma_zone_pct / 100.0)
    if current_high > previous_high and current_low > previous_low and above_context:
        return "UPTREND", details
    if current_high < previous_high and current_low < previous_low and below_context:
        return "DOWNTREND", details
    horizontal = params.pivot_horizontal_pct / 100.0
    high_flat = abs(current_high - previous_high) / previous_high <= horizontal if previous_high else False
    low_flat = abs(current_low - previous_low) / previous_low <= horizontal if previous_low else False
    if previous == "DOWNTREND" and current_low >= previous_low * (1.0 - horizontal) and (high_flat or low_flat):
        return "ACCUMULATION", details
    if previous == "UPTREND" and current_high <= previous_high * (1.0 + horizontal) and (high_flat or low_flat):
        return "DISTRIBUTION", details
    return (previous if previous in EXPOSURE_DEFAULTS else "TRANSITION"), details

class StaticRule:
    def __init__(self, params: StaticRuleParameters | None = None):
        self.params = params or StaticRuleParameters()

    def evaluate(self, market_context: dict[str, Any], portfolio_state: dict[str, Any],
                 *, signal_only: bool = False) -> StrategyDecision:
        context = market_context or {}
        if context.get("ema_cross_override") is True:
            # Exactly the existing RULE option, scoped by the caller to one book/symbol.
            decision = StaticRule(replace(self.params, buy_signal_require_ema_cross=False)).evaluate(
                {**context, "ema_cross_override": False}, portfolio_state, signal_only=signal_only)
            decision.details["ema_cross_override"] = True
            return decision
        portfolio = portfolio_state or {}
        symbol = str(context.get("symbol", "") or "").upper()
        signal_mode = str(context.get("signal_mode", "CLOSED") or "CLOSED")
        bars = _working_bars(list(context.get("bars") or []), signal_mode)
        vnindex = _working_bars(list(context.get("vnindex_bars") or []), signal_mode)
        previous_state = str(context.get("previous_market_state", "UNKNOWN") or "UNKNOWN")
        precomputed_market = context.get("precomputed_market")
        if isinstance(precomputed_market, dict):
            raw_market_state = str(
                precomputed_market.get("candidate", precomputed_market.get("state", previous_state))
                or previous_state
            ).upper()
            market_details = dict(precomputed_market.get("details") or {})
        else:
            raw_market_state, market_details = classify_market_state(
                vnindex, previous_state=previous_state, params=self.params
            )
        market_state = str(context.get("confirmed_market_state", raw_market_state) or raw_market_state).upper()
        market_details["candidate_state"] = raw_market_state
        confirmation = context.get("market_confirmation")
        if isinstance(confirmation, dict):
            market_details["confirmed_state"] = str(
                confirmation.get("confirmed", market_state) or market_state
            ).upper()
            market_details["display_state"] = str(
                confirmation.get("display", raw_market_state) or raw_market_state
            ).upper()
            market_details["confirmation_count"] = max(
                0, int(confirmation.get("count", 0) or 0)
            )
            market_details["confirmation_required"] = max(
                1, int(confirmation.get("required", self.params.confirm_sessions) or self.params.confirm_sessions)
            )
            market_details["confirmation_pending"] = bool(confirmation.get("pending", False))
        market_override = context.get("market_override")
        if isinstance(market_override, dict) and bool(market_override.get("enabled")):
            market_details["auto_display_state"] = market_details.get(
                "display_state", raw_market_state,
            )
            market_details["display_state"] = market_state
            market_details["override_enabled"] = True
            market_details["override_state"] = market_state
            market_details["override_exposure"] = float(
                context.get("effective_exposure", 0.0) or 0.0
            )
            market_details["confirmation_pending"] = False
        position = portfolio.get("position") if isinstance(portfolio.get("position"), dict) else {}
        if signal_only:
            position = context.get("signal_position") or {}
        quantity = max(0, int(position.get("quantity", portfolio.get("position_quantity", 0)) or 0))
        positioned = bool(position) if signal_only else quantity > 0
        supplied_indicators = context.get("indicator_snapshot")
        indicators = (
            dict(supplied_indicators)
            if isinstance(supplied_indicators, dict) and supplied_indicators
            else indicator_snapshot(
                bars,
                self.params.buy_ema_fast,
                self.params.buy_ema_slow,
                self.params.rsi_period,
                sell_fast=self.params.sell_ema_fast,
                sell_slow=self.params.sell_ema_slow,
            )
        )
        previous_indicators = context.get("previous_indicators")
        cross_previous = (previous_indicators if isinstance(previous_indicators, dict)
                          else indicator_snapshot(bars[:-1], self.params.buy_ema_fast,
                                                  self.params.buy_ema_slow, self.params.rsi_period,
                                                  sell_fast=self.params.sell_ema_fast,
                                                  sell_slow=self.params.sell_ema_slow))
        cross_evidence = ema_cross_evidence(
            indicators, cross_previous, required=self.params.buy_signal_require_ema_cross,
            use_ema=self.params.buy_signal_use_ema,
            observed_at=str(context.get("observation_time", "") or ""),
        )
        session_mode = bool((signal_mode.upper() == "REALTIME" or
                             (context.get("session_ema_cross") or {}).get("tracking_version") == 2)
                            and self.params.buy_signal_use_ema
                            and self.params.buy_signal_require_ema_cross
                            and self.params.buy_signal_session_cross_enabled)
        if session_mode:
            cross_evidence = dict(context.get("session_ema_cross") or {
                "required": True, "session": True, "state": "UNKNOWN", "valid": False, "ready": False,
            })
        if signal_mode.upper() == "REALTIME" and isinstance(previous_indicators, dict):
            signal = crossover_signal_from_snapshots(
                indicators,
                previous_indicators,
                prefer="SELL" if positioned else "BUY",
                buy_use_ema=self.params.buy_signal_use_ema,
                buy_use_rsi=self.params.buy_signal_use_rsi,
                buy_signal_require_ema_cross=self.params.buy_signal_require_ema_cross and not session_mode,
                sell_use_ema=self.params.sell_signal_use_ema,
                sell_use_rsi=self.params.sell_signal_use_rsi,
                sell_signal_require_ema_cross=self.params.sell_signal_require_ema_cross,
            )
        else:
            signal = crossover_signal(
                bars,
                self.params.buy_ema_fast,
                self.params.buy_ema_slow,
                self.params.rsi_period,
                sell_fast=self.params.sell_ema_fast,
                sell_slow=self.params.sell_ema_slow,
                prefer="SELL" if positioned else "BUY",
                buy_use_ema=self.params.buy_signal_use_ema,
                buy_use_rsi=self.params.buy_signal_use_rsi,
                buy_signal_require_ema_cross=self.params.buy_signal_require_ema_cross and not session_mode,
                sell_use_ema=self.params.sell_signal_use_ema,
                sell_use_rsi=self.params.sell_signal_use_rsi,
                sell_signal_require_ema_cross=self.params.sell_signal_require_ema_cross,
            )
        confirmed_entry = bool(context.get("confirmed_buy")) and indicators.get("signal_ready") is not False
        if not positioned and confirmed_entry:
            signal = "BUY"
        if session_mode and signal == "BUY" and not (
            cross_evidence.get("state") == "SESSION_ACTIVE" and cross_evidence.get("valid")
            and cross_evidence.get("ready")
        ):
            signal = ""
        # Whipsaw is an entry guard, so it follows the BUY EMA pair only.
        whipsaw = whipsaw_snapshot(bars, self.params.buy_ema_fast, self.params.buy_ema_slow,
            self.params.whipsaw_x, reset=context.get("whipsaw_reset", portfolio.get("whipsaw_reset")))
        crosses = whipsaw["whipsaw_crossovers"] if self.params.buy_signal_use_ema else 0
        buy_volume = entry_volume_snapshot(
            bars, self.params.buy_volume_average_sessions,
        )
        buy_volume["enabled"] = self.params.buy_volume_enabled
        buy_volume["minimum_ratio"] = self.params.buy_volume_min_ratio
        details = {
            "exchange": normalize_exchange(context.get("exchange")),
            "market": market_details,
            "exposure": float(
                context.get(
                    "effective_exposure",
                    self.params.exposure.get(market_state, 0.0),
                ) or 0.0
            ),
            "indicators": indicators,
            "indicator_exit_condition_known": _signal_side_ready(
                indicators, cross_previous, side="sell", use_ema=self.params.sell_signal_use_ema,
                use_rsi=self.params.sell_signal_use_rsi,
                require_cross=self.params.sell_signal_require_ema_cross,
            ),
            "ema_cross": cross_evidence,
            "indicator_interval": str(context.get("indicator_interval", "") or ""),
            "indicator_exit_observation": dict(context.get("indicator_exit_observation") or {}),
            "buy_confirmation_forced": bool(context.get("confirmed_buy")),
            "entry_checks": {
                "nav": float(portfolio.get("nav", 0.0) or 0.0),
                "available_cash": float(portfolio.get("available_cash", 0.0) or 0.0),
                "open_positions": int(portfolio.get("open_positions", 0) or 0),
                "max_positions": self.params.max_positions,
                "available_capital": float(portfolio.get("available_capital", 0.0) or 0.0),
                "order_budget": float(portfolio.get("order_budget", 0.0) or 0.0),
                "minimum_order_room": float(portfolio.get("minimum_order_room", 0.0) or 0.0),
                "buy_fee_rate": float(portfolio.get("buy_fee_rate", 0.0) or 0.0),
                "buy_signal_use_ema": self.params.buy_signal_use_ema,
                "buy_signal_use_rsi": self.params.buy_signal_use_rsi,
                "force_min_lot_enabled": self.params.force_min_lot_enabled,
                "loss_streak": int(portfolio.get("loss_streak", 0) or 0),
                "loss_lock_count": self.params.loss_lock_count,
                "loss_lock_hours": self.params.loss_lock_hours,
                "loss_lock_mode": self.params.loss_lock_mode,
                "loss_blocked": bool(portfolio.get("loss_blocked", False)),
                "priority_capital": portfolio.get("priority_capital", {}),
                "priority_capital_enabled": bool(portfolio.get("priority_capital")),
                "priority_reserved": int(portfolio.get("priority_reserved", 0) or 0),
                "entry_slot_available": bool(portfolio.get("entry_slot_available", int(portfolio.get("open_positions", 0) or 0) < self.params.max_positions)),
                "buy_budget_price": float(portfolio.get("buy_budget_price", 0.0) or 0.0),
                "whipsaw_enabled": self.params.whipsaw_enabled,
                **whipsaw,
                "whipsaw_crossovers": crosses,
                "whipsaw_limit": self.params.whipsaw_n,
                "whipsaw_window": self.params.whipsaw_x,
                "corporate_action_blocked": bool(portfolio.get("corporate_action_blocked", False)),
                "pending_buy": bool(portfolio.get("pending_buy", False)),
                "entry_orders_used": int(portfolio.get("entry_orders_used", 0)),
                "entry_orders_max": int(portfolio.get("entry_orders_max", 1)),
                "entry_orders_available": bool(portfolio.get("entry_orders_available", True)),
                "scale_in_allowed": bool(portfolio.get("scale_in_allowed", False)),
                "priority_entry": bool(context.get("priority_entry", False)),
                "buy_volume": buy_volume,
            },
        }
        corporate_action = portfolio.get("corporate_action")
        if isinstance(corporate_action, dict) and corporate_action:
            details["corporate_action"] = dict(corporate_action)
            details["corporate_action_warning"] = bool(portfolio.get("corporate_action_warning", False))

        if positioned:
            if position.get("managed_by_app") is False and position.get("managed_by_bot") is False:
                return StrategyDecision(
                    "WAIT", symbol, "MANUAL_OR_EXTERNAL_POSITION", signal=signal,
                    market_state=market_state, details=details, scope="POSITION_MANAGEMENT",
                )
            exit_decision = self._evaluate_position(symbol, market_state, signal, bars, position, details,
                                                    signal_only=signal_only)
            if signal_only:
                return exit_decision
            bot_alert = position.get("bot_trade_enabled") is False
            if exit_decision.action == "SELL" and (bot_alert or position.get("auto_sell_enabled") is False):
                exit_decision.details.update(auto_sell_paused=True, held_exit_reason=exit_decision.reason)
                exit_decision.details["position_bot_alert"] = bot_alert
                exit_decision.action = "WAIT"
                exit_decision.reason = "POSITION_BOT_ALERT" if bot_alert else "POSITION_AUTO_SELL_PAUSED"
                exit_decision.event = (
                    "PROTECT_ALERT" if exit_decision.event == "PRICE_PROTECTION" else
                    "INDICATOR_EXIT_ALERT" if exit_decision.event == "INDICATOR_EXIT" else "EXIT_ALERT")
            if bot_alert:
                exit_decision.details.update(position_bot_alert=True, auto_sell_paused=True)
                details.update(position_bot_alert=True, auto_sell_paused=True)
                if exit_decision.reason == "HOLD_POSITION":
                    # Keep a valid BUY observation for signal/Telegram delivery.
                    # The planner and executor separately forbid its order.
                    if not (portfolio.get("scale_in_allowed", False) and (signal == "BUY" or confirmed_entry)):
                        exit_decision.reason = "POSITION_BOT_ALERT"
                        return exit_decision
                else:
                    return exit_decision
            if (exit_decision.reason == "HOLD_POSITION" and confirmed_entry
                    and portfolio.get("scale_in_allowed", False)):
                signal = "BUY"
            if (exit_decision.reason == "HOLD_POSITION" and signal == "BUY"
                    and int(portfolio.get("entry_orders_max", 1)) > 1
                    and not portfolio.get("entry_orders_available", True)):
                return StrategyDecision("WAIT", symbol, "MAX_SYMBOL_ORDERS", signal=signal, market_state=market_state, details=details)
            # Always evaluate exits first. Scaling in cannot swallow an SL,
            # PROTECT arm/alert or a pending/partly executed exit.
            if (exit_decision.reason != "HOLD_POSITION" or signal != "BUY"
                    or not portfolio.get("scale_in_allowed", False)):
                return exit_decision

        if signal != "BUY":
            reason = "INDICATOR_BUCKET_WAIT" if indicators.get("signal_ready") is False else "NO_NEW_BUY_SIGNAL"
            return StrategyDecision("WAIT", symbol, reason, signal=signal, market_state=market_state, details=details)
        if not bool(context.get("entry_allowed", True)):
            return StrategyDecision("WAIT", symbol, "NOT_IN_WATCHLIST", signal=signal, market_state=market_state, details=details)
        if self.params.buy_volume_enabled and not bool(buy_volume.get("ready")):
            return StrategyDecision(
                "WAIT", symbol, "BUY_VOLUME_NOT_READY", signal=signal,
                market_state=market_state, details=details,
            )
        if (
            self.params.buy_volume_enabled
            and float(buy_volume.get("ratio", 0.0) or 0.0)
            < self.params.buy_volume_min_ratio
        ):
            return StrategyDecision(
                "WAIT", symbol, "BUY_VOLUME_LOW", signal=signal,
                market_state=market_state, details=details,
            )
        if bool(portfolio.get("corporate_action_blocked")):
            return StrategyDecision("WAIT", symbol, "CORPORATE_ACTION_BLOCK", signal=signal, market_state=market_state, details=details)
        if market_state not in EXPOSURE_DEFAULTS:
            return StrategyDecision("WAIT", symbol, "MARKET_STATE_UNKNOWN", signal=signal, market_state=market_state, details=details)
        if not signal_only and bool(portfolio.get("pending_buy")):
            return StrategyDecision("WAIT", symbol, "BUY_ALREADY_PENDING", signal=signal, market_state=market_state, details=details)
        if not signal_only and not bool(portfolio.get("entry_orders_available", True)):
            return StrategyDecision("WAIT", symbol, "MAX_SYMBOL_ORDERS", signal=signal, market_state=market_state, details=details)
        if not signal_only and (bool(portfolio.get("loss_blocked")) or int(portfolio.get("loss_streak", 0) or 0) >= self.params.loss_lock_count):
            return StrategyDecision("WAIT", symbol, "LOCKED_AFTER_LOSSES", signal=signal, market_state=market_state, details=details)
        details["whipsaw_crossovers"] = crosses
        if self.params.whipsaw_enabled and crosses >= self.params.whipsaw_n:
            return StrategyDecision("WAIT", symbol, "WHIPSAW_LOCK", signal=signal, market_state=market_state, details=details)
        if not signal_only and not bool(portfolio.get("entry_slot_available",
                                   int(portfolio.get("open_positions", 0) or 0) < self.params.max_positions)):
            return StrategyDecision("WAIT", symbol, "MAX_POSITIONS", signal=signal, market_state=market_state, details=details)
        if not signal_only and float(portfolio.get("available_capital", 0.0) or 0.0) <= 0:
            return StrategyDecision("WAIT", symbol, "NO_AVAILABLE_CAPITAL", signal=signal, market_state=market_state, details=details)
        return StrategyDecision(
            "BUY",
            symbol,
            "BUY_SIGNAL",
            event="ENTRY_BUY",
            signal="BUY",
            market_state=market_state,
            quantity_fraction=1.0,
            details=details,
        )

    def _exit_was_reported(self, position, state, signal_only):
        if signal_only:
            reported = int(position.get("reported_e_episode", 0) or 0)
            return bool(reported and (not self.params.indicator_exit_repeat_enabled or reported >= state["episode"]))
        from .indicator_exit import exit_already_filled
        return exit_already_filled(state, repeat=self.params.indicator_exit_repeat_enabled)

    def _evaluate_position(
        self,
        symbol: str,
        market_state: str,
        signal: str,
        bars: list[dict[str, Any]],
        position: dict[str, Any],
        details: dict[str, Any],
        *, signal_only: bool = False,
    ) -> StrategyDecision:
        from ..trading.position_controls import normalize_exit_overrides
        overrides = normalize_exit_overrides(position.get("exit_rule_overrides"))
        changes = {key: value for key, value in overrides.items() if hasattr(self.params, key)}
        if changes:
            effective = StaticRule(replace(self.params, **changes))
            return effective._evaluate_position(symbol, market_state, signal, bars,
                {**position, "exit_rule_overrides": {"normal_arm_enabled": overrides.get("normal_arm_enabled", True)}}, details,
                signal_only=signal_only)
        entry = float(position.get("avg_price", 0.0) or 0.0)
        current = float(position.get("current_price", closes(bars)[-1] if closes(bars) else 0.0) or 0.0)
        current_profit = ((current / entry) - 1.0) * 100.0 if entry > 0 and current > 0 else 0.0
        peak_profit = max(current_profit, float(position.get("peak_profit_pct", current_profit) or current_profit))
        if position.get("analysis_price_available") is False:
            details["indicator_exit_condition_known"] = False
            return StrategyDecision(
                "WAIT", symbol, "NO_MATCHED_POSITION_PRICE", signal=signal,
                market_state=market_state, details=details, scope="POSITION_MANAGEMENT",
            )
        details.update({
            "current_price": current,
            "entry_quantity": int(position.get("entry_quantity", position.get("quantity", 0)) or 0),
            "current_profit_pct": current_profit,
            "peak_profit_pct": peak_profit,
            "protect_arm_notice": position.get("protect_arm_notice"),
            "protect_dynamic_start_notice": position.get("protect_dynamic_start_notice"),
            "market_data_policy": position.get("market_data_policy"),
            "price_history_repaired_at": position.get("price_history_repaired_at", 0.0),
            "auto_sell_enabled": position.get("auto_sell_enabled", True),
            "bot_trade_enabled": position.get("bot_trade_enabled", True),
            "sellable_quantity": int(position.get("trade_quantity", position.get("quantity", 0)) or 0),
            "exit_wait_notices": position.get("exit_wait_notices", []),
        })
        sl_enabled = bool(position.get("sl_enabled", True))
        sl_mode = str(position.get("sl_mode", "DEFAULT") or "DEFAULT").upper()
        sl_value = float(position.get("sl_value", 0.0) or 0.0)
        stop_hit = False
        sl_price = 0.0
        details["sl_enabled"] = sl_enabled
        if not sl_enabled:
            details.update(sl_mode="OFF", sl_value=0.0, sl_price=0.0)
        elif sl_mode == "PRICE" and sl_value > 0:
            stop_hit = current > 0 and current <= sl_value
            sl_price = sl_value
            details.update(sl_mode="PRICE", sl_value=sl_value, sl_price=sl_price)
        else:
            sl_pct = (
                -abs(sl_value)
                if sl_mode == "PERCENT" and sl_value
                else self.params.reentry_sl_pct if position.get("is_reentry") else self.params.initial_sl_pct
            )
            sl_price = entry * (1.0 + float(sl_pct) / 100.0) if entry > 0 else 0.0
            stop_hit = current > 0 and sl_price > 0 and current <= sl_price + 1e-9
            details.update(sl_mode="PERCENT", sl_value=float(sl_pct), sl_price=sl_price)
        if sl_enabled and stop_hit:
            return StrategyDecision(
                "SELL", symbol, "STOP_LOSS", event="STOP_LOSS", signal=signal,
                market_state=market_state, quantity_fraction=1.0, details=details,
                scope="POSITION_MANAGEMENT",
            )

        em_modes = {
            str(value or "").strip().upper()
            for value in (position.get("em_modes") or [])
            if str(value or "").strip()
        }
        details["em_modes"] = sorted(em_modes)

        # Explicit position targets override the global TP threshold. The fill
        # ledger consumes TP once per trade; an unfilled cancellation does not.
        tp_mode = str(position.get("tp_mode", "NONE") or "NONE").upper()
        tp_value = float(position.get("tp_value", 0.0) or 0.0)
        if tp_mode == "PRICE" and tp_value > 0:
            target_hit = current > 0 and current >= tp_value
            details.update(tp_mode="PRICE", tp_value=tp_value)
        elif tp_mode == "PERCENT" and tp_value > 0:
            target_hit = current_profit + 1e-9 >= abs(tp_value)
            details.update(tp_mode="PERCENT", tp_value=abs(tp_value))
        elif "TP" in em_modes and self.params.take_profit_pct > 0:
            target_hit = current_profit + 1e-9 >= self.params.take_profit_pct
            details.update(tp_mode="PERCENT", tp_value=self.params.take_profit_pct)
        else:
            target_hit = False
        tp_done = bool(position.get("take_profit_done") or "TAKE_PROFIT" in (position.get("exit_events") or []))
        if signal_only:
            tp_done = bool(position.get("reported_tp"))
        details.update(take_profit_active=target_hit, take_profit_done=tp_done,
                       take_profit_sell_pct=self.params.take_profit_sell_pct)

        def take_profit_decision():
            return StrategyDecision(
                "SELL", symbol, "TAKE_PROFIT", event="TAKE_PROFIT", signal=signal,
                market_state=market_state, quantity_fraction=self.params.take_profit_sell_pct / 100.0,
                details={**details, "sell_share_pct": self.params.take_profit_sell_pct, "sell_basis": "ORIGINAL"},
                scope="POSITION_MANAGEMENT",
            )

        if target_hit and not tp_done and self.params.take_profit_sell_pct >= 100:
            return take_profit_decision()
        indicator_alert = False
        exit_signal = signal
        condition_known = details.get("indicator_exit_condition_known", False)
        exit_observation = details.get("indicator_exit_observation") or {}
        if exit_observation:
            condition_known = _signal_side_ready(
                exit_observation.get("current"), exit_observation.get("previous"), side="sell",
                use_ema=self.params.sell_signal_use_ema, use_rsi=self.params.sell_signal_use_rsi,
                require_cross=self.params.sell_signal_require_ema_cross,
            )
            exit_signal = crossover_signal_from_snapshots(
                exit_observation.get("current"), exit_observation.get("previous"),
                prefer="SELL", buy_use_ema=False, buy_use_rsi=False,
                sell_use_ema=self.params.sell_signal_use_ema,
                sell_use_rsi=self.params.sell_signal_use_rsi,
                sell_signal_require_ema_cross=self.params.sell_signal_require_ema_cross,
            )
        from .indicator_exit import observe_exit, exit_already_filled
        previous_e = position.get("indicator_exit_state") or {}
        e_state = (observe_exit(previous_e, "IND_EXIT" in em_modes and exit_signal == "SELL")
                   if condition_known else observe_exit(previous_e, bool(previous_e.get("active"))))
        details.update(indicator_exit_condition_known=condition_known,
                       indicator_exit_state=e_state, indicator_exit_active=e_state["active"],
                       indicator_exit_episode=e_state["episode"],
                       indicator_exit_sell_pct=self.params.indicator_exit_sell_pct,
                       indicator_exit_sell_basis=self.params.indicator_exit_sell_basis,
                       indicator_exit_repeat_enabled=self.params.indicator_exit_repeat_enabled)
        if condition_known and e_state["active"]:
            signal = "SELL"
            if exit_observation:
                details["indicators"] = dict(exit_observation.get("current") or {})
                details["indicator_exit_recovered"] = bool(exit_observation.get("recovered"))
            indicator_policy = self.params.indicator_exit_policy
            details.update(
                indicator_exit_policy=indicator_policy,
                indicator_exit_use_ema=self.params.sell_signal_use_ema,
                indicator_exit_use_rsi=self.params.sell_signal_use_rsi,
                indicator_exit_require_ema_cross=self.params.sell_signal_require_ema_cross,
            )
            if indicator_policy == "ALERT":
                indicator_alert = True
            elif not self._exit_was_reported(position, e_state, signal_only):
                details.update(sell_share_pct=self.params.indicator_exit_sell_pct,
                               sell_basis=self.params.indicator_exit_sell_basis)
                return StrategyDecision(
                    "SELL", symbol, "SELL_SIGNAL", event="INDICATOR_EXIT", signal="SELL",
                    market_state=market_state, quantity_fraction=self.params.indicator_exit_sell_pct / 100.0, details=details,
                    scope="POSITION_MANAGEMENT",
                )

        if target_hit and not tp_done:
            return take_profit_decision()

        triggered: list[str] = []
        normal_enabled = "NORMAL" in em_modes and not bool(position.get("normal_execution_managed"))
        if overrides.get("normal_arm_enabled") is False and peak_profit + 1e-9 >= self.params.normal_arm_pct:
            normal_enabled = False
            details["normal_state"] = "OFF"
        if normal_enabled and position.get("price_history_verified") is False:
            details["protection_history_unverified"] = True
            if not indicator_alert:
                return StrategyDecision(
                    "WAIT", symbol, "PROTECT_HISTORY_UNVERIFIED", signal=signal,
                    market_state=market_state, details=details, scope="POSITION_MANAGEMENT",
                )
            normal_enabled = False
        if normal_enabled:
            from .protection import (sale_options, repeat_ready, repeat_trigger_price, dynamic_floor_previous,
                                     policy_for_stage, observe_arm_repeat, arm_repeat_peak_key, arm_repeat_level)
            # The live daily series marks today's in-progress candle as open.
            # DYNAMIC must only use information known before the current
            # session, so ATR never consumes that partial candle.
            completed_bars = [
                row for row in bars
                if isinstance(row, dict) and bool(row.get("closed", True))
            ]
            atr_value, atr_pct = average_true_range_snapshot(completed_bars)
            protection_peak = protect_peak_for_sellable_phase(
                peak_profit,
                float(position.get("normal_sellable_peak_profit_pct", 0.0) or 0.0),
                self.params.normal_arm_pct,
                reset_applied=bool(
                    self.params.normal_dynamic_enabled
                    and self.params.normal_t2_reset_enabled
                    and position.get("normal_t2_reset_applied")
                ),
            )
            stage = "ARM" if protection_peak + 1e-9 >= self.params.normal_arm_pct else "DYN"
            policy = policy_for_stage(self.params, stage)
            if signal_only:
                policy = "ALERT"  # Observed occurrences, never execution/fill counters.
            prefix = "normal" if stage == "ARM" else "dynamic"
            share, basis, repeat = sale_options(self.params, stage)
            repeat = bool(repeat and share < 100)
            position = dict(position)
            observe_arm_repeat(position, price=current, entry=entry, arm_pct=self.params.normal_arm_pct)
            count = int(position.get(prefix + ("_alert_count" if policy == "ALERT" else "_protection_count"), 0) or 0)
            if policy == "AUTO" and position.get(prefix + "_protection_done"):
                count = max(1, count)
            arm_round = stage == "ARM" and count > 0
            round_peak_price = float(position.get(arm_repeat_peak_key(policy), 0) or 0) if arm_round else 0.0
            level = protect_level(
                entry,
                protection_peak,
                self.params.normal_arm_pct,
                self.params.normal_giveback_pct,
                dynamic_enabled=self.params.normal_dynamic_enabled and not arm_round,
                sl_price=sl_price,
                atr_pct=atr_pct,
                atr_multiplier=self.params.normal_atr_multiplier,
                atr_activation_multiplier=self.params.normal_atr_activation_multiplier,
                atr_activation_enabled=self.params.normal_atr_activation_enabled,
                atr_trail_enabled=self.params.normal_atr_trail_enabled,
                retention_pct=self.params.normal_retention_pct,
                retention_until_pct=self.params.normal_retention_until_pct,
                retention_enabled=self.params.normal_retention_enabled,
                retention_until_enabled=self.params.normal_retention_until_enabled,
                previous_trigger_price=(0.0 if arm_round else dynamic_floor_previous(position, self.params.normal_retention_pct)
                                        if stage == "DYN" else float(position.get("normal_trigger_price", 0.0) or 0.0)),
            )
            if arm_round:
                level = arm_repeat_level(level, position, policy=policy, repeat=repeat,
                                         entry_price=entry, step_pct=self.params.normal_giveback_pct)
            details.update(
                normal_policy=policy,
                arm_policy=self.params.normal_policy,
                dynamic_policy=self.params.dynamic_policy,
                normal_arm_pct=self.params.normal_arm_pct,
                normal_giveback_pct=self.params.normal_giveback_pct,
                sell_share_pct=share, sell_basis=basis, protection_stage=stage,
                normal_dynamic_enabled=self.params.normal_dynamic_enabled,
                normal_atr_pct=atr_pct,
                normal_atr_value=atr_value,
                normal_activation_mfe_pct=level.activation_mfe_pct,
                normal_atr_activation_multiplier=self.params.normal_atr_activation_multiplier,
                normal_atr_multiplier=self.params.normal_atr_multiplier,
                normal_atr_activation_enabled=self.params.normal_atr_activation_enabled,
                normal_atr_trail_enabled=self.params.normal_atr_trail_enabled,
                normal_retention_pct=self.params.normal_retention_pct,
                normal_retention_until_pct=self.params.normal_retention_until_pct,
                normal_retention_enabled=self.params.normal_retention_enabled,
                normal_retention_until_enabled=self.params.normal_retention_until_enabled,
                normal_repeat_enabled=repeat,
                normal_mfe_pct=protection_peak,
                normal_repeat_round=arm_round,
                normal_repeat_peak_price=round_peak_price,
                normal_repeat_arm_pct=self.params.normal_arm_pct,
                normal_repeat_below_arm_enabled=self.params.normal_repeat_below_arm_enabled,
                normal_trail_basis="PROFIT_POINTS" if stage == "ARM" else "PRICE_PERCENT",
                normal_peak_price=entry * (1 + protection_peak / 100),
                normal_trail_peak_price=level.peak_price,
                normal_effective_trail_pct=level.effective_trail_pct,
                normal_trigger_price=level.trigger_price,
                normal_protected_profit_pct=level.trigger_profit_pct,
                dynamic_start_active=stage == "DYN" and level.active,
            )
            count_key = prefix + ("_alert_count" if policy == "ALERT" else "_protection_count")
            last_key = prefix + ("_last_alert_peak_pct" if policy == "ALERT" else "_last_trigger_peak_pct")
            count = max(0, int(position.get(count_key, 0) or 0))
            if policy == "AUTO" and bool(position.get(prefix + "_protection_done")):
                count = max(1, count)
            last_trigger_peak = max(0.0, float(position.get(last_key, 0.0) or 0.0))
            rearm_mfe = ((self.params.normal_arm_pct if stage == "ARM" else
                          protect_rearm_mfe(last_trigger_peak, self.params.normal_giveback_pct))
                         if count > 0 and repeat else 0.0)
            details.update(
                normal_event_count=count,
                normal_last_trigger_peak_pct=last_trigger_peak,
                normal_rearm_mfe_pct=rearm_mfe,
            )
            step_pct = self.params.normal_giveback_pct
            repeat_level = repeat_trigger_price(
                position, stage=stage, policy=policy, repeat=repeat,
                level=level.trigger_price, step_pct=step_pct, entry_price=entry,
            )
            details.update(normal_repeat_step_pct=step_pct, normal_next_trigger_price=repeat_level)
            eligible = level.active
            state = level.state
            if count > 0 and not repeat:
                eligible = False
                state = "ALERT" if policy == "ALERT" else "DONE"
            elif count > 0 and not repeat_ready(position, stage=stage, policy=policy, repeat=repeat,
                                               price=current, level=level.trigger_price, step_pct=step_pct, entry_price=entry):
                eligible = False
                state = "REARM"
            if arm_round and not self.params.normal_repeat_below_arm_enabled and current + 1e-9 < entry * (1 + self.params.normal_arm_pct / 100):
                eligible = False
                state = "REARM"
                details["normal_repeat_profit_blocked"] = True
            details["normal_state"] = state

            # Arming and triggering stay separate observations.  Live ticks do
            # this naturally; persisting ARM also makes restart behaviour clear.
            if (
                level.mfe_pct + 1e-9 >= self.params.normal_arm_pct
                and not bool(position.get("normal_armed"))
            ):
                details["normal_should_arm"] = True
                if not indicator_alert:
                    return StrategyDecision(
                        "WAIT", symbol, "NORMAL_ARMED", event="NORMAL_ARMED",
                        signal=signal, market_state=market_state, details=details,
                        scope="POSITION_MANAGEMENT",
                    )

            if eligible and current > entry and current <= level.trigger_price + 1e-9:
                if "trade_quantity" in position and float(position.get("trade_quantity", 0) or 0) < 100:
                    details.update(normal_state="WAITING_SETTLEMENT",
                                   protection_waiting_event="NORMAL_PROTECTION" if stage == "ARM" else "DYNAMIC_PROTECTION")
                    return StrategyDecision(
                        "WAIT", symbol, "PROTECT_WAITING_SETTLEMENT", signal=signal,
                        market_state=market_state, details=details, scope="POSITION_MANAGEMENT",
                    )
                details["normal_trigger_peak_pct"] = level.mfe_pct
                details["normal_rearm_after_pct"] = (self.params.normal_arm_pct if stage == "ARM" else
                    protect_rearm_mfe(level.mfe_pct, self.params.normal_giveback_pct))
                if policy == "ALERT":
                    details["normal_state"] = "ALERT"
                    details["protect_occurrence"] = f"{symbol}|{position.get('trade_id', '')}|{stage}|{count + 1}"
                    details["protect_step"] = {
                        "number": count + 1, "price": current, "level": repeat_level,
                        "previous_price": float(position.get(prefix + "_last_alert_price", 0) or 0),
                        "step_pct": step_pct, "repeat": repeat,
                        "round_peak_price": round_peak_price, "arm_pct": self.params.normal_arm_pct,
                        "entry_price": entry,
                        "below_arm_enabled": self.params.normal_repeat_below_arm_enabled,
                    }
                    return StrategyDecision(
                        "WAIT", symbol, "PROTECT_ALERT", event="PROTECT_ALERT",
                        signal=signal, market_state=market_state, details=details,
                        scope="POSITION_MANAGEMENT",
                    )
                triggered.append("NORMAL_PROTECTION" if stage == "ARM" else "DYNAMIC_PROTECTION")
        if triggered:
            details["triggered_events"] = triggered
            fraction = min(1.0, max(0.0, share / 100.0))
            details["sell_share_pct"] = share
            return StrategyDecision(
                "SELL",
                symbol,
                "+".join(triggered),
                event="PRICE_PROTECTION",
                signal=signal,
                market_state=market_state,
                quantity_fraction=fraction,
                details=details,
                scope="POSITION_MANAGEMENT",
            )
        if indicator_alert:
            return StrategyDecision(
                "WAIT", symbol, "INDICATOR_EXIT_ALERT",
                event="INDICATOR_EXIT_ALERT", signal="SELL",
                market_state=market_state, quantity_fraction=0.0,
                details=details, scope="POSITION_MANAGEMENT",
            )
        return StrategyDecision(
            "WAIT", symbol, "HOLD_POSITION", signal=signal,
            market_state=market_state, details=details, scope="POSITION_MANAGEMENT",
        )

def evaluate(market_context: dict[str, Any], portfolio_state: dict[str, Any]) -> StrategyDecision:
    return StaticRule().evaluate(market_context, portfolio_state)
