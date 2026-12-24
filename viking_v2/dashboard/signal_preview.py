"""Read-only technical preview, shared by the watch board and selected symbol.

Cached candles may supply numbers, never permission to issue a BUY or SELL.
"""
from copy import deepcopy
from datetime import datetime
import math

from ..config import AppSettings
from ..rules.business import (StaticRuleParameters, indicator_snapshot,
    average_true_range_snapshot, whipsaw_snapshot, protect_level)
from ..rules.protection import repeat_trigger_price
from ..services.signal_volume import bar_session
from ..services.volume_scanner import evaluate_volume_change
from ..trading.market import VN_TZ, merge_tick_into_daily_bars
from ..trading.validation import decision_is_fresh, quote_is_fresh, timestamp_value


PHASES = {"OPEN": "Khớp liên tục", "ATO": "Phiên ATO", "ATC": "Phiên ATC",
    "CLOSED": "Đóng cửa", "LUNCH": "Nghỉ trưa", "WEEKEND": "Cuối tuần", "HOLIDAY": "Ngày nghỉ",
    "NOT_CONFIGURED": "Chưa cấu hình DNSE", "NOT_CONFIGURED_API": "Chưa cấu hình DNSE",
    "CALENDAR_LOADING": "Đang tải lịch phiên", "CALENDAR_UNKNOWN": "Chờ lịch phiên",
    "UNKNOWN_EXCHANGE": "Chờ thông tin sàn", "OFFLINE": "Chưa nhận dữ liệu"}

REASONS = {"BUY_SIGNAL": "ĐẠT BUY", "NO_NEW_BUY_SIGNAL": "CHỜ ENTRY", "HOLD_POSITION": "THEO DÕI EXIT",
    "BUY_WINDOW_NOT_OPEN": "CHỜ GIỜ MUA", "BUY_WINDOW_WAIT": "CHỜ GIỜ MUA",
    "BUY_WINDOW_MARKET_CLOSED": "CHỜ PHIÊN", "BUY_WINDOW_EXPIRED": "HẾT GIỜ MUA",
    "BUY_CONFIRMATION_WAIT": "CHỜ XÁC NHẬN", "BUY_CONFIRMATION_CANCELLED": "CHỜ ENTRY",
    "WHIPSAW_LOCK": "WHIPSAW KHÓA", "INDICATOR_BUCKET_WAIT": "CHỜ MẪU CHỈ BÁO",
    "BUY_VOLUME_NOT_READY": "CHỜ VOLUME", "BUY_VOLUME_LOW": "VOLUME CHƯA ĐẠT",
    "MARKET_STATE_UNKNOWN": "CHỜ XU HƯỚNG", "NOT_IN_WATCHLIST": "CHỈ THEO DÕI EXIT",
    "NORMAL_ARMED": "ARM ĐÃ KÍCH HOẠT", "PROTECT_ALERT": "CHẠM BẢO VỆ",
    "PROTECT_HISTORY_UNVERIFIED": "CHỜ LỊCH SỬ GIÁ", "SELL_SIGNAL": "E EXIT",
    "STOP_LOSS": "SL", "TAKE_PROFIT": "TP", "INDICATOR_EXIT_ALERT": "E EXIT"}

CROSSES = {"SESSION_ACTIVE": "Giao cắt hợp lệ", "SESSION_USED": "Lần cắt đã dùng",
    "WAIT_CROSS": "Chờ giao cắt lên", "BELOW": "EMA nhanh chưa vượt chậm", "UNKNOWN": "Chờ dữ liệu giao cắt",
    "MARKET_CLOSED": "Ngoài phiên", "READY": "Giao cắt hợp lệ", "DISABLED": "Không yêu cầu cắt"}


def number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (ValueError, TypeError, OverflowError):
        return None


def money(value):
    value = number(value)
    return f"{value * 1000:,.0f}" if value is not None and value > 0 else "--"


def board_bound(value):
    value = number(value)
    return value / 1000 if value is not None and value >= 1000 else value


def relation(fast, slow):
    a, b = number(fast), number(slow)
    if a is None or b is None:
        return "-- / --"
    sign = ">" if a > b else "<" if a < b else "="
    digits = 4 if abs(a - b) < .001 else 3 if abs(a - b) < .01 else 2
    return f"{a:.{digits}f} {sign} {b:.{digits}f}"


def volume_averages(symbol, volume, bars):
    dates = volume.get("dates") or []
    change = (volume.get("candidates") or {}).get(symbol)
    if len(dates) < 2 or len(dates) % 2 or change is None:
        return None
    by_date = {bar_session(bar): bar for bar in bars if isinstance(bar, dict) and bar.get("time") and bar.get("closed")}
    if not all(day in by_date for day in dates):
        return None
    row, _ = evaluate_volume_change(symbol, (by_date[day] for day in dates), len(dates) // 2)
    if row and math.isclose(row.change_pct, change, abs_tol=1e-9):
        return row.previous_average, row.recent_average
    return None


def preview(symbol, settings, status, cache=None, record=None, *, now=None):
    now = datetime.now(VN_TZ).timestamp() if now is None else now
    local_now = datetime.fromtimestamp(now, VN_TZ)
    cache = cache or {}
    effective = AppSettings.from_dict({**settings.to_dict(), **record["strategy"]}) if record else settings
    params = StaticRuleParameters.from_dict(effective.rule_parameters)
    phase = (status.get("symbol_phases") or {}).get(symbol, status.get("market_status", "OFFLINE"))
    raw = (status.get("decisions") or {}).get(symbol) or {}
    ticks = status.get("ticks") or {}
    tick = ticks.get(symbol) or (status.get("last_valid_ticks") or {}).get(symbol) or {}
    live = (phase in {"ATO", "OPEN", "ATC"} and quote_is_fresh(tick, symbol, now=now)
            and not tick.get("price_frozen") and (number(tick.get("price")) or 0) > 0)
    heartbeat = number(status.get("heartbeat_at")) or 0
    archived = bool(record and record.get("status") == "CLOSED")
    fresh = (live and not archived and status.get("daemon_status") == "RUNNING" and -2 <= now - heartbeat <= 10
             and decision_is_fresh(raw, symbol, "PAPER", now=now))
    details = (raw.get("details") or {}) if fresh else {}
    marks = details.get("indicators") or {}
    expected = {"buy_ema_fast_period": params.buy_ema_fast, "buy_ema_slow_period": params.buy_ema_slow,
                "sell_ema_fast_period": params.sell_ema_fast, "sell_ema_slow_period": params.sell_ema_slow,
                "rsi_period": params.rsi_period}
    sample_at = timestamp_value(marks.get("indicator_observed_at"))
    if not marks or any(marks.get(key, value) != value for key, value in expected.items()) or (
            details.get("indicator_interval") == "TICK" and sample_at and not -2 <= now - sample_at <= 15):
        details, marks, fresh = {}, {}, False
    if archived:
        # A closed signal must not borrow EMA/RSI or prices from today's market.
        saved = record.get("preview") or {}
        details = saved.get("entry") or {}
        marks = details.get("indicators") or (saved.get("exit") or {}).get("indicators") or {}
        tick = {"price": record["last_price"], "timestamp": record["observed_at"], "frozen": True}
        cache, live, fresh = {}, False, False
    checks = details.get("entry_checks") or {}
    count = checks.get("whipsaw_crossovers")
    atr_known = "atr14_daily_value" in details and "atr14_daily_pct" in details
    atr, atr_pct = details.get("atr14_daily_value"), details.get("atr14_daily_pct")
    rows = []
    if not marks or count is None or not atr_known or not number(tick.get("price")):
        today = local_now.date()
        for item in (cache.get("symbols") or {}).get(symbol, []):
            if not isinstance(item, dict):
                continue
            row = dict(item)
            stamp = timestamp_value(row.get("time"))
            try:
                day = datetime.fromtimestamp(stamp, VN_TZ).date() if stamp else datetime.fromisoformat(str(row.get("time"))[:10]).date()
                if day > today:
                    continue
                if day < today:
                    row["closed"] = True
            except (ValueError, TypeError, OSError, OverflowError):
                continue
            rows.append(row)
    if not number(tick.get("price")) and rows:
        last = rows[-1]
        tick = {"price": last.get("close"), "reference": (rows[-2] if len(rows) > 1 else last).get("close"),
                "high": last.get("high"), "low": last.get("low"), "volume": last.get("volume"),
                "frozen": True, "timestamp": timestamp_value(last.get("time"))}
    if not number(tick.get("price")) and record:
        tick = {"price": record["last_price"], "timestamp": record["observed_at"], "frozen": True}
    closed = [row for row in rows if row.get("closed", True)]
    calculation_rows = (merge_tick_into_daily_bars(rows, tick, now=local_now)
                        if rows and live and effective.signal_mode == "REALTIME" else closed)
    source = ("DỮ LIỆU ĐÃ LƯU" if archived else
              "BOT · DỮ LIỆU MỚI" if fresh and marks else "CHỜ DỮ LIỆU DNSE")
    if not marks and calculation_rows:
        marks = indicator_snapshot(calculation_rows, params.buy_ema_fast, params.buy_ema_slow, params.rsi_period,
                                   sell_fast=params.sell_ema_fast, sell_slow=params.sell_ema_slow)
        source = "PREVIEW GIÁ ĐANG NHẬN" if live else "PREVIEW NẾN LƯU · KHÔNG PHẢI TÍN HIỆU MỚI"
    if count is None and calculation_rows:
        count = whipsaw_snapshot(calculation_rows, params.buy_ema_fast, params.buy_ema_slow,
                                 params.whipsaw_x).get("whipsaw_crossovers")
    if not atr_known and closed:
        atr, atr_pct = average_true_range_snapshot(closed)
    price = number(tick.get("price"))
    reference = number(tick.get("reference", tick.get("referencePrice")))
    change = (price / reference - 1) * 100 if price and reference and reference > 0 else None
    cross = details.get("ema_cross") or {}
    cross_text = CROSSES.get(cross.get("state"), str(cross.get("state") or "Chờ dữ liệu giao cắt"))
    if not params.buy_signal_require_ema_cross or not params.buy_signal_use_ema:
        cross_text = "Không yêu cầu cắt lên"
    rsi_now, rsi_before = number(marks.get("rsi")), number(marks.get("rsi_previous"))
    reason = raw.get("reason", "") if fresh else ""
    action = raw.get("action") if fresh else "WAIT"
    label = REASONS.get(reason, details.get("status_text") or ("CHỜ ENTRY" if fresh else "CHỜ DỮ LIỆU"))
    if action == "BUY":
        label = "ĐẠT BUY" if status.get("bot_enabled") else "ĐẠT BUY · BOT OFF"
    if not fresh and calculation_rows:
        label = "PREVIEW NẾN LƯU" if not live else "PREVIEW · CHỜ BOT"
    if phase == "NOT_CONFIGURED" and not calculation_rows:
        label = "CHỜ KẾT NỐI DNSE"
    if archived:
        label = "ĐÃ EXIT"
    entry_price = record["entry_price"] if record else price
    metrics = record.get("metrics", {}) if record else {}
    exit_details = ((record.get("preview") or {}).get("exit") or {}) if record else {}
    mfe = max(0, (record["peak_price"] / entry_price - 1) * 100) if record and entry_price else 0
    sl_pct = params.reentry_sl_pct if metrics.get("is_reentry") else params.initial_sl_pct
    sl = entry_price * (1 - abs(sl_pct) / 100) if entry_price and effective.bot_sl_enabled else None
    tp = entry_price * (1 + params.take_profit_pct / 100) if entry_price and "TP" in effective.bot_em_modes else None
    level = protect_level(entry_price or 0, mfe, params.normal_arm_pct, params.normal_giveback_pct,
        dynamic_enabled=params.normal_dynamic_enabled, sl_price=sl or 0, atr_pct=atr_pct or 0,
        atr_multiplier=params.normal_atr_multiplier, atr_activation_multiplier=params.normal_atr_activation_multiplier,
        atr_activation_enabled=params.normal_atr_activation_enabled, atr_trail_enabled=params.normal_atr_trail_enabled,
        retention_pct=params.normal_retention_pct, retention_until_pct=params.normal_retention_until_pct,
        retention_enabled=params.normal_retention_enabled, retention_until_enabled=params.normal_retention_until_enabled,
        previous_trigger_price=metrics.get("dynamic_trigger_price", 0) if mfe < params.normal_arm_pct else metrics.get("normal_trigger_price", 0))
    protect = exit_details.get("normal_trigger_price", level.trigger_price) if "NORMAL" in effective.bot_em_modes else None
    stage = exit_details.get("protection_stage")
    next_trigger = None
    if not archived and (stage == "ARM" or (stage == "DYN" and exit_details.get("dynamic_start_active"))):
        # An alert can update the repeat counters after the exit preview was recorded.
        target = repeat_trigger_price(metrics, stage=stage, policy="ALERT", entry_price=entry_price,
            repeat=exit_details.get("normal_repeat_enabled", False), step_pct=params.normal_giveback_pct,
            level=number(exit_details.get("normal_trigger_price")) or 0)
        if target > entry_price:
            next_trigger = target
    return {"symbol": symbol, "params": params, "settings": effective, "price": price, "change": change,
        "reference": reference, "ceiling": board_bound(tick.get("ceiling_price", tick.get("ceilingPrice"))),
        "floor": board_bound(tick.get("floor_price", tick.get("floorPrice"))), "high": tick.get("high"), "low": tick.get("low"),
        "volume": tick.get("volume"), "bid": tick.get("bid"), "ask": tick.get("ask"),
        "live": live, "source": source, "phase": PHASES.get(phase, phase), "preview": label,
        "buy_ema": relation(marks.get("buy_ema_fast"), marks.get("buy_ema_slow")),
        "sell_ema": relation(marks.get("sell_ema_fast"), marks.get("sell_ema_slow")),
        "rsi": f"{rsi_before:.2f} → {rsi_now:.2f}" if rsi_now is not None and rsi_before is not None else "-- → --",
        "atr": atr, "atr_pct": atr_pct, "cross": cross_text, "cross_details": deepcopy(cross),
        "whipsaw": f"{count}/{params.whipsaw_n}" if count is not None else f"--/{params.whipsaw_n}",
        "window": deepcopy(details.get("buy_window") or {}), "confirmation": deepcopy(details.get("buy_confirmation") or {}),
        "entry_price": entry_price, "sl": sl, "sl_pct": sl_pct, "tp": tp, "protect": protect,
        "watch_sl": exit_details.get("sl_price", sl) if record and not archived else None,
        "watch_dynamic": next_trigger if stage == "DYN" else None,
        "watch_arm": next_trigger if stage == "ARM" else None,
        "protection_stage": stage,
        "arm_price": entry_price * (1 + params.normal_arm_pct / 100) if entry_price else None,
        "mfe": mfe, "exit_state": exit_details.get("normal_state", "Chờ diễn biến giá"),
        "tracked": record is not None, "exit_active": exit_details.get("indicator_exit_active"),
        "observed_at": details.get("updated_at") or tick.get("timestamp"), "decision_fresh": fresh,
        "entry_ready": fresh and action == "BUY"}
