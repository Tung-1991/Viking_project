from datetime import datetime, timedelta
from copy import deepcopy

import pytest

from viking_v2.config import AppSettings
from viking_v2.dashboard.signal_preview import preview, money
from viking_v2.trading.market import VN_TZ


@pytest.fixture
def market():
    now = datetime(2026, 11, 11, 14, 5, tzinfo=VN_TZ)
    settings = AppSettings.from_dict({"signal_mode": "REALTIME", "bot_em_modes": ["TP", "IND_EXIT"],
        "rule_parameters": {"buy_ema_fast": 3, "buy_ema_slow": 6, "sell_ema_fast": 2, "sell_ema_slow": 5,
            "buy_window_enabled": True, "buy_window_start": "14:00", "take_profit_pct": 9}})
    rows = [{"time": (now - timedelta(days=60 - i)).date().isoformat(), "open": 20 + i / 100,
        "high": 20.5 + i / 100, "low": 19.5 + i / 100, "close": 20 + i / 100,
        "volume": 1000000, "closed": True} for i in range(60)]
    cache = {"symbols": {"VPB": rows}}
    return settings, now.timestamp(), cache


def test_cached_candles_restore_numbers_but_never_label_a_new_buy(market):
    settings, now, cache = market
    before = deepcopy(cache)
    m = preview("VPB", settings, {"market_status": "NOT_CONFIGURED"}, cache, now=now)
    assert m["price"] > 0 and m["buy_ema"] != "-- / --" and m["sell_ema"] != "-- / --"
    assert m["rsi"] != "-- → --" and m["atr_pct"] > 0 and not m["live"]
    assert m["preview"] == "PREVIEW NẾN LƯU" and not m["decision_fresh"]
    assert m["tp"] == pytest.approx(m["entry_price"] * 1.09)
    assert cache == before


def test_no_data_keeps_preview_sections_and_rule_parameters_visible(market):
    settings, now, _ = market
    m = preview("VPB", settings, {"market_status": "NOT_CONFIGURED"}, now=now)
    assert m["params"].buy_ema_fast == 3 and m["params"].buy_window_start == "14:00"
    assert m["preview"] == "CHỜ KẾT NỐI DNSE"
    assert m["buy_ema"] == "-- / --" and money(m["tp"]) == "--"


def test_live_bot_off_preview_is_independent_of_notification_switch(market):
    settings, now, cache = market
    marks = {"buy_ema_fast": 22.4, "buy_ema_slow": 22.3, "buy_ema_fast_period": 3, "buy_ema_slow_period": 6,
             "sell_ema_fast": 22.3, "sell_ema_slow": 22.4, "sell_ema_fast_period": 2, "sell_ema_slow_period": 5}
    status = {"heartbeat_at": now, "daemon_status": "RUNNING", "market_status": "OPEN", "bot_enabled": False,
        "ticks": {"VPB": {"symbol": "VPB", "price": 22.3, "reference": 22, "ceiling_price": 25000,
            "floor_price": 21000, "timestamp": now}},
        "decisions": {"VPB": {"symbol": "VPB", "action": "BUY", "reason": "BUY_SIGNAL",
            "details": {"updated_at": now, "execution_mode": "PAPER", "indicators": marks}}}}
    m = preview("VPB", settings, status, cache, now=now)
    assert m["decision_fresh"] and m["live"] and m["preview"] == "ĐẠT BUY · BOT OFF"
    assert money(m["ceiling"]) == "25,000" and money(m["floor"]) == "21,000"
    assert m["change"] == pytest.approx((22.3 / 22 - 1) * 100)


@pytest.mark.parametrize("fault", ["heartbeat", "decision", "pair", "sample", "quote", "phase", "marks"])
def test_stale_or_wrong_pair_cannot_be_presented_as_live_buy(market, fault):
    settings, now, cache = market
    status = {"heartbeat_at": now, "daemon_status": "RUNNING", "market_status": "OPEN", "bot_enabled": True,
        "ticks": {"VPB": {"symbol": "VPB", "price": 22.3, "timestamp": now}},
        "decisions": {"VPB": {"symbol": "VPB", "action": "BUY", "reason": "BUY_SIGNAL",
            "details": {"updated_at": now, "execution_mode": "PAPER", "indicator_interval": "TICK",
                "indicators": {"buy_ema_fast": 22.4, "buy_ema_slow": 22.3, "indicator_observed_at": now}}}}}
    d = status["decisions"]["VPB"]["details"]
    d["ema_cross"] = {"state": "SESSION_ACTIVE", "cross_id": "STALE"}
    if fault == "heartbeat": status["heartbeat_at"] -= 100
    elif fault == "decision": d["updated_at"] -= 100
    elif fault == "pair": d["indicators"]["buy_ema_fast_period"] = 99
    elif fault == "sample": d["indicators"]["indicator_observed_at"] -= 100
    elif fault == "quote": status["ticks"]["VPB"]["stale"] = True
    elif fault == "phase": status["market_status"] = "CLOSED"
    else: del d["indicators"]
    m = preview("VPB", settings, status, cache, now=now)
    assert not m["decision_fresh"] and not m["preview"].startswith("ĐẠT BUY") and not m["cross_details"]


def test_signal_config_and_reference_price_override_new_global_settings(market):
    from viking_v2.services.signal_tracking import strategy_snapshot
    settings, now, cache = market
    record = {"id": "REF", "symbol": "VPB", "entry_price": 20, "last_price": 22,
        "peak_price": 22, "observed_at": now, "metrics": {}, "strategy": strategy_snapshot(settings)}
    settings.rule_parameters.update(take_profit_pct=99, buy_ema_fast=8)
    m = preview("VPB", settings, {}, cache, record, now=now)
    assert m["params"].buy_ema_fast == 3 and m["tp"] == pytest.approx(21.8)


def test_closed_signal_uses_its_saved_quote_and_indicators(market):
    from viking_v2.services.signal_tracking import strategy_snapshot

    settings, now, cache = market
    status = {"market_status": "OPEN", "ticks": {"VPB": {"symbol": "VPB", "price": 35, "timestamp": now}}}
    record = {"id": "CLOSED", "symbol": "VPB", "status": "CLOSED", "entry_price": 20, "last_price": 19,
              "peak_price": 22, "observed_at": now - 3600, "strategy": strategy_snapshot(settings),
              "preview": {"entry": {"indicators": {"sell_ema_fast": 18.5, "sell_ema_slow": 18.6,
                                                  "rsi": 42, "rsi_previous": 47},
                                    "entry_checks": {"whipsaw_crossovers": 2}}}}
    m = preview("VPB", settings, status, cache, record, now=now)
    assert m["price"] == 19 and m["sell_ema"] == "18.50 < 18.60"
    assert m["rsi"] == "47.00 → 42.00" and m["whipsaw"].startswith("2/")
    assert m["preview"] == "ĐÃ EXIT" and not m["live"] and not m["entry_ready"]
