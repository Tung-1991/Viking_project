"""Apply agreed VA allocation/E/notification settings; no broker or Telegram calls."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime
import json
from pathlib import Path
import sys
import uuid

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from viking_v2 import config
from viking_v2.exit_modes import normalize_exit_modes
from viking_v2.trading.durable import AccountLease
from viking_v2.services.maintenance import create_settings_backup, prune_settings_backups

PRESET_PATH = PROJECT_ROOT / "support" / "presets" / "VA_4_MA_50M.json"
PRESET_FIELDS = {
    "watchlist", "priority_symbols", "priority_alert_symbols", "priority_capital_enabled", "priority_total_capital",
    "priority_allocations", "market_phase_override_enabled", "market_phase_override_exposure_pct",
    "bot_em_modes", "rule_parameters", "telegram_notifications", "telegram_cooldown_minutes",
    "telegram_buy_delivery_mode", "telegram_enabled", "telegram_replay_missed",
    "signal_trace_enabled", "signal_trace_interval_minutes", "signal_trace_start", "signal_trace_end",
    "daily_stats_mode", "daily_stats_reset_time", "daily_stats_schedule_version",
    "sell_wait_policy",
}
PRESET_RULE_FIELDS = {
    "normal_policy", "dynamic_policy",
    "normal_sell_pct", "dynamic_sell_basis", "normal_repeat_enabled", "dynamic_repeat_enabled",
    "normal_repeat_below_arm_enabled",
    "normal_sell_basis", "buy_ema_cross_mode", "dynamic_sell_pct", "protect_config_version",
    "max_positions", "buy_signal_require_ema_cross", "buy_signal_session_cross_enabled",
    "buy_ema_cross_sessions", "buy_ema_va_lookback_enabled", "indicator_exit_policy", "normal_retention_pct",
    "sell_signal_use_ema", "sell_signal_use_rsi", "sell_signal_require_ema_cross",
    "reentry_sl_pct", "normal_giveback_pct",
    "normal_arm_pct", "normal_retention_until_pct", "indicator_exit_sell_pct",
    "indicator_exit_sell_basis", "indicator_exit_repeat_enabled",
    "buy_ema_fast", "buy_ema_slow", "buy_window_enabled", "buy_window_start",
    "take_profit_pct", "take_profit_sell_pct",
}
PRESET_MEMORY_PROTECTION = {
    "normal_policy": "AUTO", "dynamic_policy": "ALERT",
    "buy_ema_cross_mode": "VA", "buy_ema_cross_sessions": 2,
    "buy_signal_session_cross_enabled": True, "buy_ema_va_lookback_enabled": True,
    "normal_sell_pct": 35, "normal_sell_basis": "ORIGINAL", "normal_repeat_enabled": True,
    "normal_repeat_below_arm_enabled": False,
    "dynamic_sell_pct": 35, "dynamic_sell_basis": "ORIGINAL", "dynamic_repeat_enabled": True,
    "protect_config_version": 2, "normal_retention_pct": 72,
    "reentry_sl_pct": -2.8, "normal_giveback_pct": 2.8,
    "normal_arm_pct": 4.5, "normal_retention_until_pct": 4.5, "indicator_exit_sell_pct": 100,
    "indicator_exit_sell_basis": "REMAINING", "indicator_exit_repeat_enabled": True,
    "buy_ema_fast": 2, "buy_ema_slow": 6, "buy_window_enabled": True, "buy_window_start": "13:15",
    "take_profit_pct": 9, "take_profit_sell_pct": 35,
}


def prepared_settings(account_id: str) -> config.AppSettings:
    path = config.account_root(account_id) / "settings.json"
    # Do not use load_settings' recovery defaults to overwrite a damaged file.
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("settings.json khong hop le; khong ghi de.")
    return merge_preset(config.AppSettings.from_dict(raw))


def merge_preset(settings: config.AppSettings) -> config.AppSettings:
    """Merge the validated launcher preset without reading/writing an account."""
    current = settings.to_dict()
    preset = json.loads(PRESET_PATH.read_text(encoding="utf-8-sig"))
    if (not isinstance(preset, dict) or set(preset) != PRESET_FIELDS
            or preset.get("priority_alert_symbols") != ["HCM", "CTS", "QCG"]
            or any(symbol not in preset.get("watchlist", []) or symbol not in preset.get("priority_symbols", [])
                   for symbol in ("VIX", "HCM", "CTS"))
            or preset.get("priority_allocations", {}).get("HCM") != {"limit_vnd": 0, "use_pct": 100, "max_orders": 1}
            or preset.get("priority_allocations", {}).get("CTS") != {"limit_vnd": 0, "use_pct": 100, "max_orders": 1}
            or "QCG" not in preset.get("watchlist", []) or "QCG" not in preset.get("priority_symbols", [])
            or preset.get("priority_allocations", {}).get("QCG") != {"limit_vnd": 0, "use_pct": 100, "max_orders": 1}
            or not isinstance(preset["rule_parameters"], dict)
            or set(preset["rule_parameters"]) != PRESET_RULE_FIELDS
            or not isinstance(preset["telegram_notifications"], dict)
            or set(preset["telegram_notifications"]) not in (
                set(config.TELEGRAM_NOTIFICATION_DEFAULTS),
                {"buy_queued", "closed", "protect", "indicator_exit", "blocked_buy", "buy_lost",
                 "corporate_action", "external_sell", "system"})
            or any(value is not True for value in preset["telegram_notifications"].values())
            or not isinstance(preset["telegram_cooldown_minutes"], dict)
            or preset["telegram_cooldown_minutes"] != {"blocked_buy": 60, "buy_lost": 60, "system": 30}
            or any(type(value) is not int for value in preset["telegram_cooldown_minutes"].values())
            or preset["telegram_buy_delivery_mode"] != "IMMEDIATE"
            or preset["telegram_enabled"] is not True
            or preset["telegram_replay_missed"] is not False
            or preset["sell_wait_policy"] != "RECHECK"
            or preset["bot_em_modes"] != ["TP", "IND_EXIT"]
            or preset["rule_parameters"]["indicator_exit_policy"] != "AUTO"
            or preset["rule_parameters"]["sell_signal_use_ema"] is not True
            or preset["rule_parameters"]["sell_signal_use_rsi"] is not False
            or preset["rule_parameters"]["sell_signal_require_ema_cross"] is not False
            or preset["rule_parameters"]["buy_signal_require_ema_cross"] is not True
            or preset["rule_parameters"]["buy_signal_session_cross_enabled"] is not True
            or preset["rule_parameters"]["buy_ema_va_lookback_enabled"] is not True
            or any(preset["rule_parameters"].get(key) != value for key, value in PRESET_MEMORY_PROTECTION.items())
            or preset["signal_trace_enabled"] is not True
            or preset["daily_stats_mode"] != "DAILY" or preset["daily_stats_reset_time"] != "15:00"
            or preset["daily_stats_schedule_version"] != 2
            or preset["signal_trace_interval_minutes"] != 2
            or preset["signal_trace_start"] != "14:00" or preset["signal_trace_end"] != "14:30"):
        raise ValueError("Preset sai pham vi; chi nap von VA, E AUTO chi EMA (RSI OFF), "
                         "SL vao lai -2.8%, lui dinh 2.8%, BUY gui ngay, tin ky thuat/PROTECT va gian tin da chot.")
    rules = {**current["rule_parameters"], **preset["rule_parameters"]}
    # Operator-approved VA preset enables every notification category. Keep
    # the connection, unrelated intervals and remembered batching interval.
    notifications = {**current["telegram_notifications"], **preset["telegram_notifications"]}
    cooldowns = {**current["telegram_cooldown_minutes"], **preset["telegram_cooldown_minutes"]}
    # Enable TP/E on future BOT trades without removing PROTECT already selected.
    # Existing trades and their management flags stay in their own runtime store.
    modes = normalize_exit_modes([*current["bot_em_modes"], *preset["bot_em_modes"]])
    alerts = list(dict.fromkeys([symbol for symbol in
        [*current["priority_alert_symbols"], *preset["priority_alert_symbols"]] if symbol != "VIX"]))
    settings = config.AppSettings.from_dict(
        {**current, **preset, "rule_parameters": rules, "bot_em_modes": modes,
         "priority_alert_symbols": alerts,
         "telegram_notifications": notifications, "telegram_cooldown_minutes": cooldowns}
    )
    config.validate_priority_capital(settings.priority_total_capital,
                                    settings.priority_symbols, settings.priority_allocations)
    return settings


def apply_preset(account_id: str) -> tuple[Path, Path | None]:
    root = config.account_root(account_id)
    with ExitStack() as locks:
        # Both GUI/execution and a detached market worker must be stopped.
        for name in ("execution.lock", "market-worker.lock"):
            lease = AccountLease(root, name)
            locks.callback(lease.close)
        settings = prepared_settings(account_id)
        target = root / "settings.json"
        if json.loads(target.read_text(encoding="utf-8-sig")) == settings.to_dict():
            prune_settings_backups(root)
            return target, None
        backup = create_settings_backup(root,
            f"settings.before-va-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}.bak")
        config.save_settings(settings, account_id)
        prune_settings_backups(root, protected=backup)
    return target, backup


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", help="Workspace; mac dinh tai khoan API da luu tren may nay.")
    parser.add_argument("--yes", action="store_true", help="Xac nhan nap preset.")
    args = parser.parse_args()
    account = config.normalize_account_id(args.account or config.active_account_id())
    try:
        settings = prepared_settings(account)
        print(f"[VA] Tai khoan tren MAY NAY: {account} | so {'PAPER' if settings.paper_mode else 'REAL'}")
        caps = {
            symbol: settings.priority_allocations[symbol]["limit_vnd"] / 1_000_000
            for symbol in settings.priority_symbols
            if not config.is_priority_alert(settings, symbol)
            or settings.priority_allocations[symbol]["limit_vnd"] > 0
        }
        allocation_review = " / ".join(f"{symbol} {cap:g}" for symbol, cap in caps.items())
        total_millions = settings.priority_total_capital / 1_000_000
        print(f"[VA] {allocation_review} trieu; moi ma dung 100%, MAX LENH 1.")
        print("[HCM] ALERT, han muc 0 dong; VIX AUTO nhan han muc giao dich thay HCM.")
        print("[CTS] ALERT, han muc 0 dong; giu theo doi.")
        print("[QCG] Quoc Cuong Gia Lai: ALERT, han muc 0 dong; chi theo doi/bao tin hieu, khong giu slot, khong dat lenh BOT.")
        print(f"[VA] Tong {total_millions:g} trieu; P1 override {settings.market_phase_override_exposure_pct:g}%; "
              f"toi da {settings.rule_parameters['max_positions']} ma. Chi thay setting bo thu.")
        other_caps = " - ".join(f"{cap:g}" for symbol, cap in caps.items() if symbol != "IDC")
        print(f"[IDC] {caps['IDC']:g} trieu = {total_millions:g} - {other_caps}; "
              "khong muon ngan sach cac ma khac.")
        print("[E] AUTO: preset 100% CON LAI, LAP ON; co GOC/CON LAI. LAP OFF chi mot luot/trade; ON doi het dieu kien roi E moi.")
        print(f"[TP] +{settings.rule_parameters['take_profit_pct']:g}%, ban "
              f"{settings.rule_parameters['take_profit_sell_pct']:g}% GOC; 1 luot da khop/trade; RECHECK khi cho co ve.")
        print("[E] EMA SELL nhanh duoi cham thi thoat; RSI SELL OFF. BUY giu bo loc RSI dang luu.")
        print("[E] E CU: OFF (E moi); con duoi thi con dieu kien khi cho co ve.")
        print(f"[CHI BAO] {settings.signal_mode} / {settings.realtime_indicator_interval}: EMA khung ngay; REALTIME cap nhat trong phien.")
        print(f"[ENTRY] EMA BUY {settings.rule_parameters['buy_ema_fast']}/{settings.rule_parameters['buy_ema_slow']}; "
              f"mua tu {settings.rule_parameters['buy_window_start']}.")
        print("[TP/E] Chi gan mac dinh cho BOT moi; vi the dang giu bat rieng TP/E neu can.")
        print(f"[TELE] Telegram {'ON' if settings.telegram_enabled else 'OFF'}; GUI BU TIN CU OFF; giu token/chat cua may nay; "
              "BUY gui ngay (co the chon GOM TIN trong app).")
        for row in (
            (("buy_queued", "BUY"), ("closed", "CLOSED"),
             ("indicator_exit", "E ALERT"), ("blocked_buy", "TIN HIEU")),
            (("protect", "PROTECT"), ("corporate_action", "Lich/quyen"),
             ("external_sell", "Ban mobile"), ("system", "He thong")),
        ):
            print("[TELE] " + " / ".join(
                f"{label} {'ON' if settings.telegram_notifications[key] else 'OFF'}"
                for key, label in row
            ))
        print(f"[TIN HIEU] Gui ngay theo EMA/RSI; gian {settings.telegram_cooldown_minutes['blocked_buy']} phut/ma/so; "
              "khong doi gio mua / khoa von.")
        print(f"[MAT BUY] {'ON' if settings.telegram_notifications['buy_lost'] else 'OFF'}; "
              f"gian {settings.telegram_cooldown_minutes['buy_lost']} phut.")
        print(f"[HE THONG] Gian canh bao {settings.telegram_cooldown_minutes['system']} phut.")
        print("[PROTECT] ARM AUTO / DYNAMIC ALERT / E AUTO; khong thay doi cong tac bao ve tren trade.")
        print("[ENTRY] VA: QUET TRUOC ON, LUI 1 PHIEN; cat da xac minh giu toi khi dung.")
        print("[ENTRY] Ban dau EMA nhanh < cham: mot lan cat len la du; RSI/gio mua/von van phai dat.")
        print("[PREVIEW] LUI 1 PHIEN = hom nay + phien giao dich truoc (X=2); doi goc xem tong khong doi RULE.")
        print(f"[KL] AUTO tinh so CP theo ngan sach; preset nay cap IDC {caps['IDC']:g} trieu.")
        print("[PROTECT] ARM +4.5%, lui lai 2.8 diem %: AUTO ban 35% GOC, LAP ON, LAP DUOI ARM OFF. DYNAMIC 35% GOC ALERT; E AUTO 100%.")
        print(f"[SL/TRAIL] SL vao lai {settings.rule_parameters['reentry_sl_pct']:g}%; "
              f"ARM lui lai {settings.rule_parameters['normal_giveback_pct']:g} diem %; DYNAMIC giu buoc % gia.")
        print("[DYNAMIC] Giu 72% lai dinh = cho lai giam 28% tu dinh; ATR van dung muc bao ve cao hon.")
        trace_start = datetime.strptime(settings.signal_trace_start, "%H:%M")
        trace_end = datetime.strptime(settings.signal_trace_end, "%H:%M")
        samples_per_symbol = int((trace_end - trace_start).total_seconds() //
                                 (settings.signal_trace_interval_minutes * 60)) + 1
        print(f"[TRACE] ON, {settings.signal_trace_interval_minutes} phut/lan tu "
              f"{settings.signal_trace_start} den {settings.signal_trace_end}; gom ca moc cuoi.")
        print(f"[TRACE] {', '.join(settings.watchlist)}: {samples_per_symbol} mau/ma/so, "
              f"{samples_per_symbol * len(settings.watchlist)} mau/{len(settings.watchlist)} ma/so; ke ca KHONG BUY.")
        print("[TRACE] App chay suot khung gio; LICH SU > TIN HIEU > LAM MOI > Ngay > Ma > DINH KY. "
              "Khong bu moc bo lo, khong gui Telegram.")
        print("[GIU] API, token, chat ID, gian tin khac, EMA SELL/RSI, "
              "SL dau, ARM, TP, cac moc khac va giao dich.")
        print(f"[GIO MUA] {'Tu ' + str(settings.rule_parameters['buy_window_start']) if settings.rule_parameters['buy_window_enabled'] else 'Trong phien, theo tin hieu'}")
        if not args.yes and input("Nap vao dung tai khoan nay? [y/N]: ").strip().lower() != "y":
            print("[HUY] Khong doi setting.")
            return 0
        target, backup = apply_preset(account)
        print(f"[OK] {target}")
        print(f"[BACKUP] {backup}" if backup else "[GIU] Setting da dung preset; khong tao backup trung.")
        print("[NEXT] Chon BAT > 1; kiem tra 4 ma / han muc, OTP va Telegram; BUY BOT van OFF khi mo app.")
        return 0
    except (OSError, ValueError, TypeError, RuntimeError, EOFError) as exc:
        print(f"[LOI] {exc}. Dong app/daemon truoc; khong reset runtime.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
