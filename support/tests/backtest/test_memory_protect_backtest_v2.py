"""End-to-end replay proof for retained EMA and independent protection sizing."""
from datetime import datetime, timedelta

import pytest

from viking_v2.backtest.data import HistoricalDataStore
from viking_v2.backtest.engine import BacktestEngine, _Position
from viking_v2.backtest.models import BacktestConfig
from viking_v2.backtest.replay import ReplayDataStore
from viking_v2.trading.market import VN_TZ


@pytest.mark.parametrize('exchange,reference,cap', [('HOSE',19.15,20.45),('HOSE',8,8.56),
    ('HOSE',49.95,53.4),('HNX',19.15,21.0)])
def test_historical_ceiling_uses_prior_close_and_exchange_ticks(exchange,reference,cap):
    from viking_v2.backtest.engine import _BuyExecutionCheck
    rows = {'ABC': {'2026-09-30': {'close':reference}, '2026-10-01': {'close':9000},
                    '2026-10-02': {'close':1}}}
    check = _BuyExecutionCheck(rows, {'ABC':exchange})
    assert check.ceiling('ABC','2026-10-01')['ceiling_price'] == cap
    assert check.reject('ABC','2026-10-01',cap-.01,'2026-10-01T14:00:00+07:00') is None
    blocked = check.reject('ABC','2026-10-01',cap,'2026-10-01T14:01:00+07:00')
    assert blocked['ask_quantity'] is None and blocked['filled_quantity'] == 0
    assert blocked['reference_date'] == '2026-09-30'
    assert blocked['reference_price'] == reference
    check.reject('ABC','2026-10-01',cap,'2026-10-01T14:02:00+07:00')
    assert len(check.quality()['unfilled_buys']) == 1 and blocked['attempts'] == 2


@pytest.mark.parametrize('exchange', ['UPCOM','UNKNOWN',''])
def test_missing_historical_reference_never_fabricates_upcom_ceiling(exchange):
    from viking_v2.backtest.engine import _BuyExecutionCheck
    check = _BuyExecutionCheck({'ABC':{'2026-09-30':{'close':10}}}, {'ABC':exchange})
    assert check.ceiling('ABC','2026-10-01') is None
    assert check.reject('ABC','2026-10-01',11.5,'2026-10-01T14:00:00+07:00') is None
    assert _BuyExecutionCheck({}, {'ABC':'HOSE'}).ceiling('ABC','2026-10-01') is None


@pytest.mark.parametrize('days', [('2026-10-12','2026-10-13'),('2026-10-19','2026-10-20')])
def test_ceiling_buy_does_not_book_fill_fee_or_consume_cross_and_next_day_reevaluates(tmp_path,days):
    engine = replay_book(tmp_path,days,[
        [('09:15',99,99),('14:00',107,107),('14:01',107,107),('14:45',107,107)],
        [('09:15',106,106),('14:00',106,106),('14:01',106,106),('14:45',106,106)],
    ],daily_price=100)
    carry = {}
    def run(day):
        return engine.run(BacktestConfig(['FPT'],day,day,initial_capital=100e6,
            fixed_market_phase='UPTREND',fixed_exposure_pct=100,simulation_mode='REPLAY',
            fill_session='CONTINUOUS',symbol_exchanges={'FPT':'HOSE'},em_modes=[],
            rule_parameters={'buy_signal_use_rsi':False,'buy_signal_session_cross_enabled':True,
                'buy_ema_cross_mode':'VA','buy_ema_va_lookback_enabled':False,
                'buy_window_enabled':True,'buy_window_start':'14:00','whipsaw_enabled':False}),
            save=False,carry=carry)
    blocked = run(days[0])
    assert blocked.buy_count == blocked.total_fees == blocked.total_tax == 0
    assert blocked.cash == 100e6 and not blocked.trades and not carry['pending']
    assert not carry['session_crosses']['FPT'].get('used')
    rejection = blocked.data_quality['buy_execution']['unfilled_buys']
    assert len(rejection) == 1 and rejection[0]['ceiling_price'] == 107
    assert any(row['reason']=='BUY_CEILING_LIQUIDITY_UNVERIFIED' for row in blocked.signals)
    filled = run(days[1])
    assert filled.buy_count == 1 and filled.total_fees > 0
    assert carry['session_crosses']['FPT']['used']
    assert not filled.data_quality['buy_execution']['unfilled_buys']
    assert next(e for e in filled.events if e.side=='BUY').price == 106


@pytest.mark.parametrize('price,expected', [(107,0),(106.9,1)])
def test_daily_next_open_applies_the_same_ceiling_execution_check(tmp_path,price,expected):
    from viking_v2.backtest.engine import _Pending
    first = datetime(2026,10,12,tzinfo=VN_TZ)
    dates = [first-timedelta(days=260-i) for i in range(260)]+[first]
    values = [100.]*260+[price]
    payload = {'t':[int(at.timestamp()) for at in dates],
               **{key:values for key in ('o','h','l','c')},'v':[1_000_000]*len(values)}
    store = HistoricalDataStore(root=tmp_path/'daily',fetcher=lambda *_:payload)
    carry = {'pending':{'FPT':_Pending('BUY','FPT','2026-10-09','ENTRY_BUY',market_state='UPTREND')}}
    result = BacktestEngine(store).run(BacktestConfig(['FPT'],'2026-10-12','2026-10-12',
        initial_capital=100e6,simulation_mode='DAILY',fixed_market_phase='UPTREND',
        fixed_exposure_pct=100,symbol_exchanges={'FPT':'HOSE'},em_modes=[],
        rule_parameters={'buy_window_enabled':False,'whipsaw_enabled':False}),save=False,carry=carry)
    assert result.buy_count == expected
    assert len(result.data_quality['buy_execution']['unfilled_buys']) == 1-expected
    if not expected:
        assert result.cash == 100e6 and result.total_fees == 0 and not result.trades


def replay_book(tmp_path, days, prices, *, daily_price=8, below_cross=False):
    first = datetime.fromisoformat(days[0]).replace(tzinfo=VN_TZ)
    history = [first - timedelta(days=260-i) for i in range(260)]
    history += [datetime.fromisoformat(day).replace(tzinfo=VN_TZ) for day in days]
    values = ([daily_price + (len(history) - index - 1) * .001 for index in range(len(history))]
              if below_cross else [daily_price] * len(history))
    data = {"t": [int(at.timestamp()) for at in history],
            **{key: list(values) for key in ("o", "h", "l", "c")}, "v": [10000]*len(history)}
    store = HistoricalDataStore(root=tmp_path / "data", fetcher=lambda _s, res, *_: data if res == "1D" else None)
    replay = ReplayDataStore(store.root / "replay")
    source = tmp_path / "HOSE_DLY_FPT, 1.csv"
    lines = ["time,open,high,low,close,Volume"]
    for day, points in zip(days, prices):
        for clock, opened, closed in points:
            at = datetime.fromisoformat(f"{day}T{clock}:00").replace(tzinfo=VN_TZ)
            lines.append(f"{int(at.timestamp())},{opened},{max(opened,closed)},{min(opened,closed)},{closed},100")
    source.write_text("\n".join(lines)+"\n", encoding="utf-8")
    replay.import_file(source, price_scale=1)
    return BacktestEngine(store, replay)


def _tp_settings(day, simulation_mode="REPLAY", policy="RECHECK"):
    return BacktestConfig(["FPT"], day, day, initial_capital=100e6,
        simulation_mode=simulation_mode, fixed_market_phase="UPTREND", fixed_exposure_pct=100,
        symbol_exchanges={"FPT": "HOSE"}, fill_session="CONTINUOUS", sell_wait_policy=policy,
        em_modes=["TP", "NORMAL"], rule_parameters={
            "buy_window_enabled": False, "buy_signal_use_rsi": False,
            "take_profit_pct": 9, "take_profit_sell_pct": 35,
            "normal_arm_pct": 4.5, "normal_giveback_pct": 2.8,
            "normal_retention_until_pct": 4.5, "normal_sell_pct": 35,
            "normal_dynamic_enabled": True, "dynamic_policy": "ALERT"})


@pytest.mark.parametrize("simulation_mode", ["DAILY", "REPLAY"])
def test_tp_partial_uses_original_quantity_and_survives_next_run(tmp_path, simulation_mode):
    day = "2026-10-13"
    engine = replay_book(tmp_path, [day], [[("09:15", 110, 110), ("13:00", 110, 110),
        ("14:00", 112, 112), ("14:45", 112, 112)]], daily_price=110)
    position = _Position("T", "FPT", 700, 1000, 100, "2026-10-01", "2026-10-05", 0,
        100e6, ["TP"], sold_quantity=300)
    carry = {"positions": {"FPT": position}}
    settings = _tp_settings(day, simulation_mode)
    result = engine.run(settings, carry=carry, save=False)
    sales = [item for item in result.events if item.side == "SELL"]
    assert [(item.event, item.quantity) for item in sales] == [("TAKE_PROFIT", 300)]
    assert position.quantity == 400 and position.exit_events == ["TAKE_PROFIT"]
    assert sales[0].details["sell_basis"] == "ORIGINAL"
    # Rehydrating the carry state must preserve the consumed TP independently
    # from the ARM/E states and from the next source timestamp/session.
    next_day = "2026-10-14"
    engine = replay_book(tmp_path, [next_day], [[("09:15", 110, 110), ("14:45", 112, 112)]], daily_price=110)
    result = engine.run(_tp_settings(next_day, simulation_mode), carry=carry, save=False)
    assert not [item for item in result.events if item.side == "SELL"]
    assert position.quantity == 400


def test_replay_tp_then_arm_keeps_peak_and_original_sizing(tmp_path):
    day = "2026-10-13"
    engine = replay_book(tmp_path, [day], [[("09:15", 108, 108), ("13:00", 109, 109), ("13:01", 112, 112),
        ("13:02", 109.2, 109.2), ("14:45", 109.2, 109.2)]], daily_price=100)
    position = _Position("T", "FPT", 1000, 1000, 100, "2026-10-01", "2026-10-05", 0,
        100e6, ["TP", "NORMAL"], normal_armed=True)
    result = engine.run(_tp_settings(day), carry={"positions": {"FPT": position}}, save=False)
    sales = [item for item in result.events if item.side == "SELL"]
    assert [("NORMAL_PROTECTION" if item.event == "PRICE_PROTECTION" else item.event, item.quantity)
            for item in sales] == [
        ("TAKE_PROFIT", 300), ("NORMAL_PROTECTION", 300)]
    assert position.peak_profit_pct == pytest.approx(12)
    assert [item.price for item in sales] == pytest.approx([109, 109.2])
    assert position.quantity == 400 and position.normal_count == 1


@pytest.mark.parametrize("price,event", [(109, "TAKE_PROFIT"), (110, "TAKE_PROFIT"), (108, None), (105, "NORMAL_PROTECTION")])
@pytest.mark.parametrize("simulation_mode", ["DAILY", "REPLAY"])
def test_tp_waiting_recheck_uses_settlement_price_and_leaves_arm_available(tmp_path, price, event, simulation_mode):
    from viking_v2.backtest.engine import _Pending
    day = "2026-10-13"
    engine = replay_book(tmp_path, [day], [[("09:15", 109, 109), ("11:29", 109, 109), ("13:00", price, price),
        ("13:01", price, price), ("14:45", price, price)]], daily_price=price)
    settle_day = day if simulation_mode == "REPLAY" else "2026-10-12"
    position = _Position("T", "FPT", 1000, 1000, 100, "2026-10-09", settle_day, 0,
        100e6, ["TP", "NORMAL"], peak_profit_pct=9, normal_armed=True)
    carry = {"positions": {"FPT": position}}
    if simulation_mode == "DAILY":
        carry["pending"] = {"FPT": _Pending("SELL", "FPT", "2026-10-12", "TAKE_PROFIT",
            fraction=.35, trade_id="T", settlement_waited=True,
            details={"sell_basis": "ORIGINAL"})}
    result = engine.run(_tp_settings(day, simulation_mode), carry=carry, save=False)
    sales = [item for item in result.events if item.side == "SELL"]
    assert [("NORMAL_PROTECTION" if item.event == "PRICE_PROTECTION" else item.event, item.quantity)
            for item in sales] == ([(event, 300)] if event else [])
    assert ("TAKE_PROFIT" in position.exit_events) == (event == "TAKE_PROFIT")


def test_replay_tp_keep_can_sell_below_target_without_new_tp_round(tmp_path):
    day = "2026-10-13"
    engine = replay_book(tmp_path, [day], [[("09:15", 109, 109), ("11:29", 109, 109), ("13:00", 108, 108),
        ("13:01", 108, 108), ("14:45", 110, 110)]], daily_price=100)
    position = _Position("T", "FPT", 1000, 1000, 100, "2026-10-09", day, 0,
        100e6, ["TP"], normal_armed=True)
    result = engine.run(_tp_settings(day, policy="KEEP"), carry={"positions": {"FPT": position}}, save=False)
    sales = [item for item in result.events if item.side == "SELL"]
    assert [(item.event, item.quantity, item.price) for item in sales] == [("TAKE_PROFIT", 300, 108)]


@pytest.mark.parametrize("simulation_mode", ["DAILY", "REPLAY"])
@pytest.mark.parametrize("quantity,fraction,remaining", [(300, 1 / 3, 200), (300, 1, 0), (100, 1 / 3, 0)])
def test_sell_resets_ema_only_when_the_last_shares_are_filled(tmp_path, simulation_mode, quantity, fraction, remaining):
    from viking_v2.backtest.engine import _Pending
    from support.tests.signals.test_va_scan_cycle import observe, START, CROSS
    day = "2026-10-12"
    engine = replay_book(tmp_path, [day], [[("09:15", 8, 8), ("09:16", 8, 8), ("14:45", 8, 8)]])
    memory = observe(observe({}, False, START), True, CROSS)
    position = _Position("T", "FPT", quantity, quantity, 8, "2026-10-01", "2026-10-05", 0, quantity * 8_000, [])
    carry = {"positions": {"FPT": position}, "pending": {
        "FPT": _Pending("SELL", "FPT", "2026-10-09", "MANUAL", fraction=fraction, trade_id="T")},
        "daily_memory": {"FPT": memory}, "session_crosses": {"FPT": memory}}
    result = engine.run(BacktestConfig(["FPT"], day, day, initial_capital=100_000_000,
        simulation_mode=simulation_mode, fixed_market_phase="UPTREND", fixed_exposure_pct=100,
        symbol_exchanges={"FPT": "HOSE"}, fill_session="CONTINUOUS", sell_wait_policy="KEEP", em_modes=[],
        rule_parameters={"buy_window_enabled": False, "buy_signal_use_rsi": False,
            "buy_signal_session_cross_enabled": True, "buy_ema_cross_mode": "VA"}), carry=carry, save=False)
    sales = [event for event in result.events if event.side == "SELL"]
    assert len(sales) == 1 and sales[0].quantity == quantity - remaining
    saved = carry["daily_memory" if simulation_mode == "DAILY" else "session_crosses"]["FPT"]
    assert bool(saved.get("used")) == (remaining == 0)
    assert bool(saved.get("va_count_reset")) == (remaining == 0)


@pytest.mark.parametrize("mode,va_lookback,expected", [("VA",False,0),("VA",True,1),("SESSIONS",False,1)])
@pytest.mark.parametrize("sessions", [2, 3])
def test_starting_replay_after_a_prior_session_cross_uses_configured_lookback(tmp_path,mode,va_lookback,expected,sessions):
    day = datetime(2026,10,5,tzinfo=VN_TZ)
    earlier = [day-timedelta(days=i) for i in range(60,0,-1) if (day-timedelta(days=i)).weekday()<5]
    days = [at.date().isoformat() for at in earlier]+['2026-10-05']
    points = []
    for index, date in enumerate(days):
        if date < '2026-10-02':
            price = 8 - index * .02
            points.append([('09:15',price,price),('14:45',price,price)])
        elif date == '2026-10-02':
            points.append([('09:15',7,7),('14:09',7,9),('14:45',9,9)])
        else:
            points.append([('09:15',9,9),('14:00',9,9),('14:01',9,9),('14:45',9,9)])
    engine = replay_book(tmp_path,days,points)
    carry = {}
    result = engine.run(BacktestConfig(['FPT'],'2026-10-05','2026-10-05',initial_capital=100e6,
        fixed_market_phase='UPTREND',fixed_exposure_pct=100,simulation_mode='REPLAY',fill_session='CONTINUOUS',
         rule_parameters={'buy_ema_cross_mode':mode,'buy_ema_cross_sessions':sessions,
                          'buy_ema_va_lookback_enabled':va_lookback,'buy_signal_use_rsi':False,
                          'buy_window_enabled':True,'buy_window_start':'14:00','whipsaw_enabled':False}),save=False,carry=carry)
    buys = [event for event in result.events if event.side == 'BUY']
    assert len(buys) == expected
    if expected:
        memory = carry['session_crosses']['FPT']
        assert memory['cross_at'] == '2026-10-02T14:10:00+07:00'
        assert memory['used'] and memory['lookback_up_count'] == 1
        assert datetime.fromisoformat(memory['used_at']) == datetime.fromisoformat(buys[0].fill_time)
        assert datetime.fromisoformat(buys[0].fill_time).strftime('%H:%M') == '14:01'


def test_daily_queue_keeps_ema_until_the_next_session_really_fills(tmp_path):
    from viking_v2.rules.ema_memory import advance_memory, va_scan_counts
    days = ['2026-10-12', '2026-10-13']
    first = datetime.fromisoformat(days[0]).replace(tzinfo=VN_TZ)
    dates = [first - timedelta(days=260-i) for i in range(260)]
    dates += [first, first + timedelta(days=1)]
    values = [8.] * 260 + [9., 9.]
    data = {'t': [int(at.timestamp()) for at in dates],
            **{key: values for key in ('o', 'h', 'l', 'c')}, 'v': [10_000] * len(values)}
    store = HistoricalDataStore(root=tmp_path / 'daily',
                                fetcher=lambda _s, res, *_: data if res == '1D' else None)
    before = advance_memory({}, {'buy_ema_fast': 8, 'buy_ema_slow': 8.5},
        now=first - timedelta(days=1), pair='3/6', mode='VA', sessions=3, exchange='HOSE')
    carry = {'daily_memory': {'FPT': before}}
    engine = BacktestEngine(store)

    def run(day):
        return engine.run(BacktestConfig(['FPT'], day, day, initial_capital=100e6,
            fixed_market_phase='UPTREND', fixed_exposure_pct=100, simulation_mode='DAILY',
            fill_session='ATO', em_modes=[], rule_parameters={'buy_signal_use_rsi': False,
                'buy_signal_session_cross_enabled': True, 'buy_ema_cross_mode': 'VA',
                'buy_window_enabled': False, 'whipsaw_enabled': False}), save=False, carry=carry)

    queued = run(days[0])
    assert not [event for event in queued.events if event.side == 'BUY']
    assert carry['pending']['FPT'].side == 'BUY'
    assert not carry['daily_memory']['FPT'].get('used')
    assert va_scan_counts(carry['daily_memory']['FPT'])['up'] == 1
    filled = run(days[1])
    assert len([event for event in filled.events if event.side == 'BUY']) == 1
    assert carry['daily_memory']['FPT']['used_phase'] == 'FILLED'
    assert carry['daily_memory']['FPT']['used_at'].startswith(days[1])
    assert va_scan_counts(carry['daily_memory']['FPT'])['up'] == 0


@pytest.mark.parametrize("mode,sessions,down,expected", [("VA",3,False,1), ("SESSIONS",3,False,1),
                                                       ("SESSIONS",1,False,0), ("VA",3,True,0)])
def test_atc_cross_survives_carry_to_next_buy_window_without_day2_cross(tmp_path, monkeypatch, mode, sessions, down, expected):
    import viking_v2.backtest.engine as module
    days = ["2026-10-09", "2026-10-12"]
    next_price = 7 if down else 9
    engine = replay_book(tmp_path, days, [
        [("09:15",8,8),("14:29",8,8),("14:30",8,9),("14:45",9,9)],
        [("09:15",next_price,next_price),("14:00",next_price,next_price),
         ("14:01",next_price,next_price),("14:45",next_price,next_price)],
    ], below_cross=True)
    actual = module.indicator_snapshot
    def indicators(rows, *args, **kwargs):
        row = actual(rows, *args, **kwargs)
        date = datetime.fromtimestamp(rows[-1]["time"], VN_TZ).date().isoformat()
        row.update(rsi=60 if date == days[1] else 55, rsi_previous=55)
        return row
    monkeypatch.setattr(module, "indicator_snapshot", indicators)
    params = {"buy_ema_fast":2,"buy_ema_slow":3,"rsi_period":2,"buy_window_start":"14:00",
              "buy_window_enabled":True,"buy_ema_cross_mode":mode,"buy_ema_cross_sessions":sessions,
              "whipsaw_enabled":False,"max_positions":1,"no_compound_enabled":False}
    carry = {}
    def run(day):
        return engine.run(BacktestConfig(["FPT"],day,day,initial_capital=100e6,
                          fixed_market_phase="UPTREND",fixed_exposure_pct=100,
                          fill_session="CONTINUOUS",simulation_mode="REPLAY",rule_parameters=params,export_signals=True),
                          save=False,carry=carry)
    first = run(days[0])
    assert not [event for event in first.events if event.side == "BUY"]
    identity = carry["session_crosses"]["FPT"]["cross_id"]
    second = run(days[1])
    buys = [event for event in second.events if event.side == "BUY"]
    assert len(buys) == expected, [(row.get("time"),row["reason"],row["details"].get("ema_cross"),row["details"].get("indicators")) for row in second.signals]
    assert carry["session_crosses"]["FPT"]["cross_id"] == identity
    assert carry["session_crosses"]["FPT"]["up_count"] == 1
    if expected:
        assert datetime.fromisoformat(buys[0].fill_time).strftime("%H:%M") == "14:01"


@pytest.mark.parametrize("stage", ["ARM", "DYN"])
@pytest.mark.parametrize("basis,expected", [("ORIGINAL",[300,300]),("REMAINING",[300,200])])
def test_replay_full_repeat_steps_not_stationary_and_uses_filled_original(tmp_path, stage, basis, expected):
    day = "2026-10-13"
    prices = [105,102.375,99.815625] if stage == "ARM" else [102.8,100.23,97.72425]
    points = [(f"09:{15+i:02d}",price,price) for i, price in enumerate(
        [prices[0],prices[0],prices[1],prices[1],prices[2],prices[2]])]
    points.append(("14:45",prices[-1],prices[-1]))
    engine = replay_book(tmp_path,[day],[points],daily_price=100)
    position = _Position("T","FPT",1000,1000,100,"2026-10-05","2026-10-07",0,100e6,["NORMAL"],
                         peak_profit_pct=10 if stage == "ARM" else 4, normal_armed=stage == "ARM",sl_pct=-3.5)
    config = BacktestConfig(["FPT"],day,day,initial_capital=100e6,simulation_mode="REPLAY",
                           fill_session="CONTINUOUS",rule_parameters={"buy_window_enabled":False,
                           "normal_sell_basis":basis,"dynamic_sell_basis":basis,"normal_atr_activation_enabled":False,
                           "normal_repeat_below_arm_enabled":True,
                           "normal_atr_trail_enabled":False,"normal_retention_until_enabled":False})
    result = engine.run(config,save=False,carry={"cash":0,"positions":{"FPT":position}})
    sells = [event for event in result.events if event.side == "SELL"]
    assert [event.quantity for event in sells] == expected, [(event.price, event.quantity) for event in sells]
    assert all(event.price > position.avg_price for event in sells)
    assert all(event.reason == ("NORMAL_PROTECTION" if stage == "ARM" else "DYNAMIC_PROTECTION") for event in sells)
    assert position.quantity == 1000-sum(expected)


def test_e_auto_wins_full_remainder_over_protect_on_same_replay_observation(tmp_path, monkeypatch):
    import viking_v2.backtest.engine as module
    day = "2026-10-13"
    engine = replay_book(tmp_path,[day],[[("09:15",105,105),("09:16",104,104),("14:45",104,104)]],daily_price=100)
    actual = module.indicator_snapshot
    def e_marks(*args,**kwargs):
        marks = actual(*args,**kwargs)
        marks.update(sell_ema_fast=101 if args[0][-1].get("closed", True) else 99,
                     sell_ema_slow=100,rsi=54,rsi_previous=55)
        return marks
    monkeypatch.setattr(module,"indicator_snapshot",e_marks)
    position = _Position("T","FPT",1000,1000,100,"2026-10-05","2026-10-07",0,100e6,["NORMAL","IND_EXIT"],
                         peak_profit_pct=10,normal_armed=True,sl_pct=-3.5)
    result = engine.run(BacktestConfig(["FPT"],day,day,simulation_mode="REPLAY",fill_session="CONTINUOUS",
                        rule_parameters={"buy_window_enabled":False,"indicator_exit_policy":"AUTO"}),
                        save=False,carry={"cash":0,"positions":{"FPT":position}})
    sells = [event for event in result.events if event.side == "SELL"]
    assert len(sells) == 1 and sells[0].quantity == 1000
    assert sells[0].event == "INDICATOR_EXIT"
