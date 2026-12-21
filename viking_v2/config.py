from __future__ import annotations

from dataclasses import asdict, dataclass, field
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import re
import tempfile
from datetime import datetime
from typing import Any

from dotenv import load_dotenv

from .exit_modes import normalize_exit_modes


PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_ROOT.parent
# Product capability, deliberately not controlled by settings, credentials or .env.
VIKING_MODE = True
REAL_DISABLED = "VIKING_REAL_DISABLED"
ENV_PATH = PACKAGE_ROOT / ".env"
RUNTIME_ROOT = PACKAGE_ROOT / "runtime"
ACCOUNTS_ROOT = RUNTIME_ROOT / "accounts"

load_dotenv(ENV_PATH, encoding="utf-8-sig", override=False)


# Technical constants are deliberately not exposed in the UI.
ORDER_TTL_SECONDS = 24 * 60 * 60
HTTP_TIMEOUT_SECONDS = 15.0
HTTP_RETRIES = 1
HEARTBEAT_SECONDS = 2.0
DAEMON_LOOP_SECONDS = 1.0
# REST is only a fallback while the realtime WebSocket is unavailable. Keep it
# deliberately slower so a disconnected WS cannot create an API request storm.
REST_TICK_TTL_SECONDS = 15.0
ACCOUNT_TTL_SECONDS = 5.0
ORDERS_TTL_SECONDS = 5.0
POSITIONS_TTL_SECONDS = 5.0
WORKING_DATES_TTL_SECONDS = 24 * 60 * 60
STOCK_ROUND_LOT = 100
# Fixed defaults for PAPER, backtest and provisional live sizing. Live order
# checks use the DNSE package rate; recorded REAL costs come from broker rows.
# These rates are internal defaults, not editable account settings.
DEFAULT_BUY_FEE_PCT = 0.045
DEFAULT_SELL_FEE_PCT = 0.045
DEFAULT_SELL_TAX_PCT = 0.1
PAPER_BUY_FEE_RATE = DEFAULT_BUY_FEE_PCT / 100.0
PAPER_SELL_FEE_RATE = DEFAULT_SELL_FEE_PCT / 100.0
PAPER_SELL_TAX_RATE = DEFAULT_SELL_TAX_PCT / 100.0
API_BASE_URL = os.getenv("DNSE_BASE_URL", "https://openapi.dnse.com.vn").rstrip("/")
API_VERSION = os.getenv("DNSE_API_VERSION", "2026-05-07")
WS_URL = os.getenv("DNSE_WS_URL", "wss://ws-openapi.dnse.com.vn")

# Official Vietnam stock-exchange closures for 2026 (VNX/HNX schedule).
# DNSE working dates remain the primary calendar; this list is a local
# fail-safe and custom_holidays only contains user additions.
DEFAULT_VN_TRADING_HOLIDAYS = (
    "2026-01-01",
    "2026-01-02",
    "2026-02-16",
    "2026-02-17",
    "2026-02-18",
    "2026-02-19",
    "2026-02-20",
    "2026-04-27",
    "2026-04-30",
    "2026-05-01",
    "2026-08-31",
    "2026-09-01",
    "2026-09-02",
)

# The stock universe carried over from the stable CKCS system.  Keeping the
# default in code means a new account starts with the same universe even when
# DNSE_CKCS_WATCHLIST is not present in .env.
DEFAULT_CKCS_WATCHLIST = (
    "AAA", "ANV", "CTD", "CTP", "DC4", "DBC", "DCM", "DGC", "DGW", "DIG",
    "DRC", "DXS", "GEG", "HAG", "HAP", "HAR", "HPG", "HPX", "HT1", "IDC",
    "ITC", "JVC", "KDH", "LDG", "MBS", "NHA", "NLG", "NVL", "PDR", "PLX",
    "PNJ", "POW", "QCG", "SCR", "SCS", "TDM", "TLG", "TV2", "VIX", "VPG",
)

# RULE decides whether an event acts (AUTO) or only observes (ALERT).
# Telegram delivery is configured separately and only in the Telegram panel.
TELEGRAM_NOTIFICATION_DEFAULTS: dict[str, bool] = {
    "buy_queued": True,
    "closed": True,
    "protect": True,
    "indicator_exit": True,
    "blocked_buy": True,
    "buy_lost": True,
    "corporate_action": True,
    "external_sell": True,
    "system": True,
    "protect_armed": True,
    "dynamic_protect": True,
    "exit_wait": True,
    "sl_tp": True,
    "sell_queued": True,
}
TELEGRAM_NOTIFICATION_GROUPS = {
    "buy_signals": ("TÍN HIỆU MUA", ("blocked_buy", "buy_lost")),
    "position_exits": ("QUẢN LÝ THOÁT", ("protect_armed", "protect", "dynamic_protect", "indicator_exit", "sl_tp", "exit_wait")),
    "orders": ("LỆNH & KẾT QUẢ", ("buy_queued", "sell_queued", "closed", "external_sell")),
    "operations": ("HỆ THỐNG & LỊCH", ("system", "corporate_action")),
}
TELEGRAM_COOLDOWN_DEFAULTS: dict[str, int] = {
    "protect": 0,
    "indicator_exit": 30,
    "blocked_buy": 60,
    "buy_lost": 60,
    "corporate_action": 1440,
    "external_sell": 0,
    "system": 30,
    "dynamic_protect": 0,
    "sl_tp": 0,
}

# Canonical operating defaults shared by LIVE, PAPER and backtest.  Keep the
# complete rule here so a new account and an older sparse settings file start
# from the same reviewed strategy instead of inheriting dataclass fallbacks.
DEFAULT_RULE_PARAMETERS: dict[str, Any] = {
    "ma_period": 200,
    "pivot_left": 3,
    "pivot_right": 3,
    "pivot_horizontal_pct": 1.0,
    "ma_zone_pct": 1.0,
    "confirm_sessions": 3,
    "volume_confirmation": False,
    "volume_average_sessions": 20,
    "high_volume_ratio": 1.5,
    "low_volume_ratio": 0.8,
    "buy_ema_fast": 3,
    "buy_ema_slow": 6,
    "sell_ema_fast": 3,
    "sell_ema_slow": 6,
    "rsi_period": 14,
    "buy_signal_use_ema": True,
    "buy_signal_use_rsi": True,
    "buy_signal_require_ema_cross": True,
    "buy_signal_session_cross_enabled": True,
    "buy_ema_cross_mode": "VA",
    "buy_ema_cross_sessions": 3,
    "buy_ema_va_lookback_enabled": False,
    "buy_volume_enabled": False,
    "buy_volume_average_sessions": 20,
    "buy_volume_min_ratio": 1.0,
    "sell_signal_use_ema": True,
    "sell_signal_use_rsi": True,
    "sell_signal_require_ema_cross": False,
    "indicator_exit_policy": "ALERT",
    "indicator_exit_sell_pct": 100.0,
    "indicator_exit_sell_basis": "REMAINING",
    "indicator_exit_repeat_enabled": True,
    "max_positions": 5,
    "initial_sl_pct": -3.5,
    "reentry_sl_pct": -2.5,
    "loss_lock_count": 3,
    "loss_lock_hours": 24,
    "loss_lock_mode": "TIMED",
    "no_compound_enabled": True,
    "force_min_lot_enabled": True,
    "take_profit_pct": 7.0,
    "take_profit_sell_pct": 100.0,
    "normal_arm_pct": 7.0,
    "normal_sell_pct": 33.0,
    "normal_sell_basis": "ORIGINAL",
    "normal_giveback_pct": 2.5,
    "normal_atr_activation_multiplier": 0.55,
    "normal_atr_multiplier": 0.8,
    "normal_atr_activation_enabled": True,
    "normal_atr_trail_enabled": True,
    "normal_retention_pct": 72.0,
    "normal_retention_until_pct": 5.0,
    "normal_retention_enabled": True,
    "normal_retention_until_enabled": True,
    "normal_policy": "AUTO",
    "dynamic_policy": "AUTO",
    "normal_dynamic_enabled": True,
    "normal_t2_reset_enabled": False,
    "normal_repeat_enabled": True,
    "normal_repeat_below_arm_enabled": False,
    "dynamic_sell_pct": 33.0,
    "dynamic_sell_basis": "ORIGINAL",
    "dynamic_repeat_enabled": True,
    "protect_config_version": 2,
    "whipsaw_enabled": True,
    "whipsaw_n": 3,
    "whipsaw_x": 7,
    "buy_confirmation_enabled": False,
    "buy_confirmation_minutes": 5,
    "buy_confirmation_require_ema": True,
    "buy_confirmation_require_rsi": True,
    "buy_window_enabled": True,
    "buy_window_start": "14:00",
    "exposure": {
        "ACCUMULATION": 0.60,
        "DISTRIBUTION": 0.50,
        "UPTREND": 0.90,
        "DOWNTREND": 0.10,
    },
}


def default_rule_parameters() -> dict[str, Any]:
    """Return an isolated copy so settings normalization cannot mutate defaults."""

    return deepcopy(DEFAULT_RULE_PARAMETERS)


def merge_rule_parameters(values: dict[str, Any] | None) -> dict[str, Any]:
    """Overlay saved values on operating defaults while preserving migrations."""

    configured = dict(values) if isinstance(values, dict) else {}
    # Saved accounts previously shared one policy. Preserve that choice until
    # the operator explicitly configures the independent DYNAMIC policy.
    configured.setdefault("dynamic_policy", configured.get("normal_policy", "AUTO"))
    # The former session-only switch is superseded by the two memory modes.
    configured["buy_signal_session_cross_enabled"] = True
    if "protect_config_version" not in configured:
        previous_share = float(configured.get("normal_sell_pct", 100) or 100)
        if previous_share == 100:
            configured["normal_sell_pct"] = 33.0
            configured["normal_repeat_enabled"] = True
        configured.setdefault("dynamic_sell_pct", configured.get("normal_sell_pct", 33.0))
        configured.setdefault("dynamic_repeat_enabled", configured.get("normal_repeat_enabled", True))
        configured["protect_config_version"] = 2
    legacy_fast = configured.get("ema_fast")
    legacy_slow = configured.get("ema_slow")
    if legacy_fast is not None:
        configured.setdefault("buy_ema_fast", legacy_fast)
        configured.setdefault("sell_ema_fast", legacy_fast)
    if legacy_slow is not None:
        configured.setdefault("buy_ema_slow", legacy_slow)
        configured.setdefault("sell_ema_slow", legacy_slow)
    if (
        "normal_atr_multiplier" in configured
        and "normal_atr_activation_multiplier" not in configured
    ):
        configured["normal_atr_activation_multiplier"] = configured["normal_atr_multiplier"]
    configured_exposure = configured.get("exposure")
    merged = {**default_rule_parameters(), **configured}
    if isinstance(configured_exposure, dict):
        merged["exposure"] = {
            **default_rule_parameters()["exposure"],
            **configured_exposure,
        }
    return merged


def _watchlist_from_env() -> list[str]:
    raw = os.getenv("DNSE_CKCS_WATCHLIST", "")
    configured = list(
        dict.fromkeys(item.strip().upper() for item in raw.split(",") if item.strip())
    )
    return configured or list(DEFAULT_CKCS_WATCHLIST)


def active_account_id() -> str:
    for key in ("DNSE_STOCK_ACCOUNT_NO", "DNSE_ACCOUNT_NO"):
        value = str(os.getenv(key, "") or "").strip()
        if value and value.lower() not in {"none", "true", "false"}:
            return value
    return "PAPER"


def normalize_account_id(account_id: str | None) -> str:
    value = str(account_id or "PAPER").strip().upper() or "PAPER"
    # Account IDs are directory names.  Never allow separators or traversal.
    return re.sub(r"[^A-Z0-9_.-]", "_", value).strip(".") or "PAPER"


def account_root(account_id: str | None = None) -> Path:
    account = normalize_account_id(account_id or active_account_id())
    return ACCOUNTS_ROOT / account


def update_env(values: dict[str, str | None], path: str | Path = ENV_PATH) -> None:
    """Atomically update selected private values in Viking V2's own .env."""
    target = Path(path)
    try:
        current = target.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        current = []
    removals = {str(key) for key, value in values.items() if value is None}
    pending = {str(key): str(value) for key, value in values.items() if value is not None}
    output: list[str] = []
    for line in current:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            output.append(line)
            continue
        key = line.split("=", 1)[0].strip()
        if key in removals:
            continue
        output.append(f"{key}={pending.pop(key)}" if key in pending else line)
    output.extend(f"{key}={value}" for key, value in pending.items())
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".env.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(output).rstrip() + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            pass
    for key, value in values.items():
        if value is None:
            os.environ.pop(str(key), None)
        else:
            os.environ[str(key)] = str(value)


def finite_nonnegative(value: Any) -> float:
    try:
        number = float(value or 0.0)
        return number if math.isfinite(number) and number >= 0 else 0.0
    except (ValueError, TypeError, OverflowError):
        return 0.0


def normalize_priority_allocations(raw: Any, symbols: Any) -> dict[str, dict[str, float]]:
    allowed = {str(symbol).strip().upper() for symbol in symbols}
    result = {}
    for symbol, row in (raw.items() if isinstance(raw, dict) else []):
        symbol = str(symbol).strip().upper()
        if symbol not in allowed or not isinstance(row, dict):
            continue
        result[symbol] = {
            "limit_vnd": finite_nonnegative(row.get("limit_vnd")),
            "use_pct": min(100.0, finite_nonnegative(row.get("use_pct", 100.0))),
            "max_orders": priority_max_orders(row.get("max_orders", 1)),
        }
    return result


def priority_max_orders(value: Any) -> int:
    """Invalid persisted values fail closed to the old one-entry policy."""
    try:
        number = float(value)
        return int(number) if math.isfinite(number) and number.is_integer() and 1 <= number <= 100 else 1
    except (TypeError, ValueError, OverflowError):
        return 1


def priority_buy_limit(row: dict[str, Any]) -> float:
    """Total purchasable envelope, distinct from the ceiling of one BUY."""
    limit = finite_nonnegative(row.get("limit_vnd"))
    pct = min(100.0, finite_nonnegative(row.get("use_pct", 100.0)))
    return min(limit, limit * pct / 100.0 * priority_max_orders(row.get("max_orders", 1)))


def validate_priority_capital(total: float, symbols: Any, allocations: Any) -> None:
    if not math.isfinite(total) or total <= 0:
        raise ValueError("Tổng vốn Priority phải lớn hơn 0 và hữu hạn.")
    normalized = normalize_priority_allocations(allocations, symbols)
    if sum(row["limit_vnd"] for row in normalized.values()) > total + 0.01:
        raise ValueError("Tổng hạn mức từng mã không được vượt tổng vốn Priority.")


def is_priority_alert(settings: Any, symbol: str) -> bool:
    normalized = str(symbol or "").strip().upper()
    return (normalized in getattr(settings, "priority_symbols", ())
            and normalized in getattr(settings, "priority_alert_symbols", ()))


def trading_priority_symbols(settings: Any) -> list[str]:
    """Only funded, enabled Priority codes reserve a new BOT slot."""
    return priority_slot_symbols(
        getattr(settings, "priority_symbols", ()),
        getattr(settings, "priority_alert_symbols", ()),
        getattr(settings, "priority_capital_enabled", False),
        getattr(settings, "priority_allocations", {}),
    )


def priority_slot_symbols(symbols: Any, alerts: Any, private: bool, allocations: Any) -> list[str]:
    rows = normalize_priority_allocations(allocations, symbols) if private else {}
    return [symbol for symbol in symbols if symbol not in alerts
            and (not private or priority_buy_limit(rows.get(symbol, {})) > 0)]


@dataclass(frozen=True)
class VikingSignalParameters:
    volume_sessions: int = 20
    volume_pct: float = 20.0
    ema_fast: int = 3
    ema_slow: int = 6
    e_ema_fast: int = 3
    e_ema_slow: int = 6
    buy_start: str = "14:00"
    sl_pct: float = 4.0
    buy_rsi_enabled: bool = False
    dynamic_retention_pct: float = 72.0
    protect_step_pct: float = 2.8
    arm_pct: float = 4.5

    @classmethod
    def parse(cls, values: dict) -> "VikingSignalParameters":
        from .trading.market import validate_buy_window

        defaults = asdict(cls())
        raw = {key: values.get(key, default) for key, default in defaults.items()}
        # Older workspaces used the entry pair for E as well.
        raw["e_ema_fast"] = values.get("e_ema_fast", raw["ema_fast"])
        raw["e_ema_slow"] = values.get("e_ema_slow", raw["ema_slow"])
        result = cls(volume_sessions=int(str(raw["volume_sessions"])), volume_pct=float(raw["volume_pct"]),
                     ema_fast=int(str(raw["ema_fast"])), ema_slow=int(str(raw["ema_slow"])),
                     e_ema_fast=int(str(raw["e_ema_fast"])), e_ema_slow=int(str(raw["e_ema_slow"])),
                     buy_start=str(raw["buy_start"]).strip(), sl_pct=float(raw["sl_pct"]),
                     buy_rsi_enabled=raw["buy_rsi_enabled"] is True,
                     dynamic_retention_pct=float(raw["dynamic_retention_pct"]),
                     protect_step_pct=float(raw["protect_step_pct"]), arm_pct=float(raw["arm_pct"]))
        if not 1 <= result.volume_sessions <= 100:
            raise ValueError("Số phiên so volume phải từ 1 đến 100.")
        if not math.isfinite(result.volume_pct) or result.volume_pct <= 0:
            raise ValueError("Ngưỡng volume phải lớn hơn 0%.")
        if not 1 <= result.ema_fast < result.ema_slow <= 200:
            raise ValueError("EMA vào nhanh phải nhỏ hơn EMA vào chậm, tối đa 200 phiên.")
        if not 1 <= result.e_ema_fast < result.e_ema_slow <= 200:
            raise ValueError("EMA E nhanh phải nhỏ hơn EMA E chậm, tối đa 200 phiên.")
        validate_buy_window(result.buy_start, "14:45")
        if not 0 < result.sl_pct < 100:
            raise ValueError("SL phải lớn hơn 0% và nhỏ hơn 100%.")
        if not 0 < result.dynamic_retention_pct <= 100:
            raise ValueError("Tỷ lệ giữ lãi DYNAMIC phải lớn hơn 0% và không quá 100%.")
        if not 0 < result.protect_step_pct < 100:
            raise ValueError("Bước lùi bảo vệ phải lớn hơn 0% và nhỏ hơn 100%.")
        if not math.isfinite(result.arm_pct) or result.arm_pct <= 0:
            raise ValueError("Ngưỡng ARM phải lớn hơn 0%.")
        return result


@dataclass(slots=True)
class AppSettings:
    watchlist: list[str] = field(default_factory=_watchlist_from_env)
    # Symbols promoted inside the watchlist. They keep every normal entry
    # guard, are ranked first and own slots inside the total BOT quota.
    priority_symbols: list[str] = field(default_factory=list)
    # Alert-only symbols remain monitored, but cannot submit BOT/EM orders.
    priority_alert_symbols: list[str] = field(default_factory=list)
    priority_capital_enabled: bool = False
    priority_total_capital: float = 0.0
    priority_allocations: dict[str, dict[str, float]] = field(default_factory=dict)
    # Manual fallback only. LIVE/PAPER normally learns the exchange from DNSE.
    symbol_exchanges: dict[str, str] = field(default_factory=dict)
    paper_mode: bool = True
    paper_initial_balance: float = 100_000_000.0
    # Dashboard account counters either roll with the Vietnam calendar day or
    # accumulate until the operator resets their shared display cutoff.
    daily_stats_mode: str = "DAILY"
    daily_stats_reset_time: str = "15:00"
    daily_stats_schedule_version: int = 2
    # UI convenience only: manual order confirmations/errors become inline
    # notices. Broker validation, cash, quantities, tokens and sessions remain.
    skip_order_popups: bool = True
    telegram_enabled: bool = False
    telegram_replay_missed: bool = False
    telegram_chat_id: str = ""
    telegram_token_env: str = "TELE_BOT_KEY"
    telegram_buy_delivery_mode: str = "IMMEDIATE"
    telegram_buy_batch_minutes: int = 30
    telegram_batch_technical_signals: bool = False
    # Per-event delivery controls shared by PAPER and REAL.
    telegram_notifications: dict[str, bool] = field(
        default_factory=lambda: dict(TELEGRAM_NOTIFICATION_DEFAULTS)
    )
    telegram_groups: dict[str, bool] = field(default_factory=lambda: {key: True for key in TELEGRAM_NOTIFICATION_GROUPS})
    telegram_cooldown_minutes: dict[str, int] = field(
        default_factory=lambda: dict(TELEGRAM_COOLDOWN_DEFAULTS)
    )
    bot_order_mode: str = "MARKET"
    # Operational guard: after a MANUAL SELL fill, pause only new BOT BUYs.
    manual_sell_pause_minutes: int = 15
    allow_ato: bool = False
    allow_atc: bool = False
    # Defaults attached to each new BOT trade. Existing/manual trades keep
    # their own persisted management flags.
    bot_sl_enabled: bool = True
    bot_em_modes: list[str] = field(default_factory=lambda: ["NORMAL", "IND_EXIT"])
    # Optional live/PAPER Phase-1 override. The automatic classifier keeps
    # running for observability while this state/exposure drives new entries.
    market_phase_override_enabled: bool = False
    market_phase_override: str = "ACCUMULATION"
    market_phase_override_exposure_pct: float = 60.0
    sell_wait_policy: str = "RECHECK"
    # Live/PAPER operation follows the unfinished 1D candle so EMA/RSI can
    # react during the session. Backtest explicitly opts into CLOSED when it
    # only has completed daily candles.
    signal_mode: str = "REALTIME"
    # REALTIME still calculates indicators on the unfinished 1D candle.  This
    # setting only controls how often a new provisional close is accepted.
    realtime_indicator_interval: str = "TICK"
    # Observation only: never changes rule timing, indicators or submissions.
    signal_trace_enabled: bool = True
    signal_trace_interval_minutes: int = 2
    signal_trace_start: str = "14:00"
    signal_trace_end: str = "14:30"
    rule_parameters: dict[str, Any] = field(default_factory=default_rule_parameters)
    viking_signal: dict[str, Any] = field(default_factory=lambda: asdict(VikingSignalParameters()))
    corporate_actions: list[dict[str, Any]] = field(default_factory=list)
    custom_holidays: list[str] = field(default_factory=list)

    @property
    def trading_holidays(self) -> list[str]:
        """Official exchange closures plus account-specific additions."""
        return sorted(set(DEFAULT_VN_TRADING_HOLIDAYS).union(self.custom_holidays))

    def normalize(self) -> "AppSettings":
        try:
            self.viking_signal = asdict(VikingSignalParameters.parse(self.viking_signal or {}))
        except (AttributeError, TypeError, ValueError):
            self.viking_signal = asdict(VikingSignalParameters())
        self.watchlist = list(
            dict.fromkeys(str(item).strip().upper() for item in self.watchlist if str(item).strip())
        )
        if not self.watchlist:
            self.watchlist = list(DEFAULT_CKCS_WATCHLIST)
        watchlist_set = set(self.watchlist)
        self.priority_symbols = [
            symbol for symbol in dict.fromkeys(
                str(item).strip().upper()
                for item in self.priority_symbols
                if str(item).strip()
            )
            if symbol in watchlist_set
        ]
        self.priority_capital_enabled = bool(self.priority_capital_enabled)
        self.priority_alert_symbols = [
            symbol for symbol in dict.fromkeys(
                str(item).strip().upper() for item in self.priority_alert_symbols
                if str(item).strip()
            ) if symbol in self.priority_symbols
        ]
        self.priority_total_capital = finite_nonnegative(self.priority_total_capital)
        self.priority_allocations = normalize_priority_allocations(
            self.priority_allocations, self.priority_symbols,
        )
        aliases = {"HOSE": "HOSE", "HSX": "HOSE", "STO": "HOSE",
                   "HNX": "HNX", "STX": "HNX", "UPCOM": "UPCOM", "UPX": "UPCOM"}
        self.symbol_exchanges = {
            str(symbol).strip().upper(): aliases[str(exchange).strip().upper()]
            for symbol, exchange in (self.symbol_exchanges or {}).items()
            if str(symbol).strip() and str(exchange).strip().upper() in aliases
        }
        if VIKING_MODE:
            self.paper_mode = True
        self.paper_initial_balance = max(0.0, float(self.paper_initial_balance or 0.0))
        self.daily_stats_mode = str(self.daily_stats_mode or "DAILY").strip().upper()
        if self.daily_stats_mode not in {"DAILY", "SINCE_RESET"}:
            self.daily_stats_mode = "DAILY"
        self.daily_stats_reset_time = str(self.daily_stats_reset_time or "15:00").strip()
        self.daily_stats_schedule_version = 2
        try:
            self.daily_stats_reset_time = datetime.strptime(
                self.daily_stats_reset_time, "%H:%M",
            ).strftime("%H:%M")
        except ValueError:
            self.daily_stats_reset_time = "15:00"
        # Malformed values must not silently enable confirmation bypass.
        self.skip_order_popups = self.skip_order_popups is True
        self.telegram_chat_id = str(self.telegram_chat_id or "").strip()
        self.telegram_replay_missed = self.telegram_replay_missed is True
        self.telegram_token_env = str(self.telegram_token_env or "TELE_BOT_KEY").strip()
        self.telegram_buy_delivery_mode = str(
            self.telegram_buy_delivery_mode or "IMMEDIATE"
        ).strip().upper()
        if self.telegram_buy_delivery_mode not in {"IMMEDIATE", "BATCH"}:
            self.telegram_buy_delivery_mode = "IMMEDIATE"
        self.telegram_batch_technical_signals = self.telegram_batch_technical_signals is True
        try:
            self.telegram_buy_batch_minutes = max(
                1, min(120, int(float(self.telegram_buy_batch_minutes or 30)))
            )
        except (TypeError, ValueError):
            self.telegram_buy_batch_minutes = 30
        raw_notifications = (
            self.telegram_notifications
            if isinstance(self.telegram_notifications, dict) else {}
        )
        self.telegram_notifications = {
            key: bool(raw_notifications.get(key, raw_notifications.get("protect", default)
                      if key in {"protect_armed", "dynamic_protect", "exit_wait", "sl_tp"} else default))
            for key, default in TELEGRAM_NOTIFICATION_DEFAULTS.items()
        }
        groups = self.telegram_groups if isinstance(self.telegram_groups, dict) else {}
        self.telegram_groups = {key: bool(groups.get(key, True)) for key in TELEGRAM_NOTIFICATION_GROUPS}
        raw_cooldowns = (
            self.telegram_cooldown_minutes
            if isinstance(self.telegram_cooldown_minutes, dict) else {}
        )
        normalized_cooldowns: dict[str, int] = {}
        for key, default in TELEGRAM_COOLDOWN_DEFAULTS.items():
            try:
                normalized_cooldowns[key] = max(
                    0, min(10080, int(float(raw_cooldowns.get(key, raw_cooldowns.get("protect", default)
                        if key in {"dynamic_protect", "sl_tp"} else default))))
                )
            except (TypeError, ValueError):
                normalized_cooldowns[key] = default
        self.telegram_cooldown_minutes = normalized_cooldowns
        self.bot_order_mode = str(self.bot_order_mode or "MARKET").strip().upper()
        if self.bot_order_mode not in {"MARKET", "LO_LOCAL"}:
            self.bot_order_mode = "MARKET"
        try:
            self.manual_sell_pause_minutes = max(
                0, min(1440, int(float(self.manual_sell_pause_minutes or 0))),
            )
        except (TypeError, ValueError):
            self.manual_sell_pause_minutes = 15
        self.allow_ato = bool(self.allow_ato)
        self.allow_atc = bool(self.allow_atc)
        self.bot_sl_enabled = bool(self.bot_sl_enabled)
        self.bot_em_modes = normalize_exit_modes(self.bot_em_modes)
        self.market_phase_override_enabled = bool(self.market_phase_override_enabled)
        self.market_phase_override = str(
            self.market_phase_override or "ACCUMULATION"
        ).strip().upper()
        if self.market_phase_override not in {
            "UPTREND", "DOWNTREND", "ACCUMULATION", "DISTRIBUTION",
        }:
            self.market_phase_override = "ACCUMULATION"
        try:
            self.market_phase_override_exposure_pct = min(
                100.0,
                max(0.0, float(self.market_phase_override_exposure_pct or 0.0)),
            )
        except (TypeError, ValueError):
            self.market_phase_override_exposure_pct = 60.0
        self.sell_wait_policy = str(self.sell_wait_policy or "RECHECK").strip().upper()
        if self.sell_wait_policy not in {"RECHECK", "KEEP"}:
            self.sell_wait_policy = "RECHECK"
        self.signal_mode = str(self.signal_mode or "REALTIME").strip().upper()
        if self.signal_mode not in {"REALTIME", "CLOSED"}:
            self.signal_mode = "REALTIME"
        self.realtime_indicator_interval = str(
            self.realtime_indicator_interval or "TICK"
        ).strip().upper()
        if self.realtime_indicator_interval not in {"TICK", "1M", "2M", "5M"}:
            self.realtime_indicator_interval = "TICK"
        self.signal_trace_enabled = self.signal_trace_enabled is True
        try:
            self.signal_trace_interval_minutes = max(1, min(30, int(self.signal_trace_interval_minutes)))
        except (TypeError, ValueError, OverflowError):
            self.signal_trace_interval_minutes = 2
        try:
            self.signal_trace_start = datetime.strptime(str(self.signal_trace_start), "%H:%M").strftime("%H:%M")
            self.signal_trace_end = datetime.strptime(str(self.signal_trace_end), "%H:%M").strftime("%H:%M")
            if self.signal_trace_start > self.signal_trace_end:
                raise ValueError("Invalid trace window")
        except (TypeError, ValueError):
            self.signal_trace_start, self.signal_trace_end = "14:00", "14:30"
        self.rule_parameters = merge_rule_parameters(self.rule_parameters)
        self.corporate_actions = [
            dict(item) for item in self.corporate_actions if isinstance(item, dict) and str(item.get("symbol", "")).strip()
        ]
        holidays: list[str] = []
        for raw in self.custom_holidays or []:
            text = str(raw or "").strip()[:10]
            try:
                datetime.strptime(text, "%Y-%m-%d")
            except ValueError:
                continue
            if text not in DEFAULT_VN_TRADING_HOLIDAYS:
                holidays.append(text)
        self.custom_holidays = sorted(set(holidays))
        return self

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.normalize())

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "AppSettings":
        raw = raw if isinstance(raw, dict) else {}
        # Move the former midnight default once. Explicit custom schedules,
        # including midnight chosen in the new version, remain editable.
        if "daily_stats_schedule_version" not in raw and raw.get("daily_stats_reset_time") == "00:00":
            raw = {**raw, "daily_stats_reset_time": "15:00"}
        # Migrate the former all-in-one alert switch once, without retaining
        # it in the current settings model.
        if "telegram_notifications" not in raw and "telegram_signal_alerts" in raw:
            legacy = bool(raw.get("telegram_signal_alerts"))
            raw = dict(raw)
            raw["telegram_notifications"] = {
                **TELEGRAM_NOTIFICATION_DEFAULTS,
                "protect": legacy,
                "indicator_exit": legacy,
                "blocked_buy": legacy,
            }
        # Preserve an explicit choice from the former confirmation-only option.
        if "skip_order_popups" not in raw and "skip_real_order_confirmation" in raw:
            raw = {**raw, "skip_order_popups": raw["skip_real_order_confirmation"]}
        # The old positive confirm_real_orders flag is retired. Missing new
        # preferences use skip-by-default; explicit new False keeps dialogs.
        allowed = {name for name in cls.__dataclass_fields__}
        return cls(**{key: value for key, value in raw.items() if key in allowed}).normalize()


def load_settings(account_id: str | None = None) -> AppSettings:
    path = account_root(account_id) / "settings.json"
    try:
        with path.open("r", encoding="utf-8-sig") as handle:
            return AppSettings.from_dict(json.load(handle))
    except (OSError, ValueError, TypeError):
        settings = AppSettings().normalize()
        if not path.exists():
            if VIKING_MODE:
                # A hidden RULE must not leave a new workspace on unrelated
                # dataclass defaults. Reuse the exact validated launcher merge.
                from support.tools.apply_va_preset import merge_preset
                settings = merge_preset(settings)
            save_settings(settings, account_id)
        return settings


def save_settings(settings: AppSettings, account_id: str | None = None) -> Path:
    path = account_root(account_id) / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(settings.to_dict(), handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
    return path
