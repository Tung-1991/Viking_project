from __future__ import annotations

from copy import deepcopy
from datetime import datetime, time

from openpyxl import load_workbook
import pytest

from support.tools import export_backtest_sample as sample
from viking_v2.backtest.models import BacktestResult


@pytest.fixture
def measured_run():
    result = BacktestResult.from_dict(dict(
        run_id='sample-test', config=dict(symbols=['FPT', 'PNJ'], start_date='2026-09-12', end_date='2026-10-15', rule_parameters={'normal_retention_pct': 72}),
        started_at='2026-10-15T16:00:00+07:00', completed_at='2026-10-15T16:01:00+07:00',
        initial_capital=50_000_000, final_equity=50_000_000, cash=50_000_000,
        market_value=0, net_pnl=0, return_pct=0, total_fees=0, total_tax=0,
        max_drawdown_pct=0, buy_count=1, sell_count=0, closed_trades=0,
        win_count=0, loss_count=0, win_rate_pct=0,
        trades=[dict(trade_id='fpt-1', cycle_id='FPT-01', symbol='FPT', opened_date='2026-09-18', entry_quantity=100, remaining_quantity=100, avg_entry_price=100, entry_value=10_000_000, entry_ema_fast=99.1001, entry_ema_slow=99.1, entry_rsi=50, sl_pct=-3.5)],
        events=[dict(date='2026-09-18', trade_id='fpt-1', symbol='FPT', side='BUY', event='ENTRY_BUY', quantity=100, price=100, gross=10_000_000, fee=0, tax=0, cash_after=40_000_000, fill_time='2026-09-18T07:01:00Z')],
    ))
    point = dict(symbol='FPT', timestamp='2026-09-18T07:00:00Z', kind='Cắt lên; duyệt mua', price=100, ema_fast=99.1001, ema_slow=99.1, rsi=50, rsi_previous=49, rsi_previous_date='2026-09-17', whipsaw_count=0, action='CHO MUA', reason='EMA trên; RSI tăng', cross_up=True, cross_down=False)
    observations = dict(run_id=result.run_id, source='Preset VA · replay 1 phút', capital_note='50 triệu; hạn mức giả định', statistics={'FPT': dict(cross_up=1, cross_down=0, whipsaw_blocks=0), 'PNJ': dict(cross_up=0, cross_down=0, whipsaw_blocks=0)}, points=[point])
    return result, observations


def test_exports_only_one_sheet_per_symbol_with_measured_values(tmp_path, measured_run):
    paths = sample.export_sample(*measured_run, tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == [p.name for p in paths]
    assert len(paths) == 2
    with_books = [load_workbook(p) for p in paths]
    try:
        fpt, pnj = (b.active for b in with_books)
        assert [b.sheetnames for b in with_books] == [['FPT'], ['PNJ']]
        assert fpt.max_column == 30 and not fpt.merged_cells.ranges
        assert fpt['C2'].value == datetime(2026, 9, 18, 14, 1)
        assert fpt['C2'].number_format == 'dd/mm/yyyy hh:mm'
        assert fpt['J2'].value == '—' and fpt['AD2'].value == 'CÒN MỞ'
        assert fpt['F2'].value == 10_000_000
        assert fpt['R2'].value == '—'  # Missing protection observations are not fabricated zeros.
        assert fpt['A4'].value == 'INFO' and fpt['B8'].value == '1 mua / 0 bán'
        assert all(fpt.cell(r, 2).value is not None and fpt.cell(r, 3).value is None for r in range(5, 11))
        assert all(fpt.cell(r, 2).alignment.horizontal == 'left' for r in range(4, 11))
        assert fpt['A12'].value == 'NGÀY' and fpt['J12'].value == 'WHIPSAW'
        assert fpt['A13'].value == datetime(2026, 9, 18)
        assert fpt['B13'].value == time(14, 0)
        assert fpt['E13'].value > fpt['F13'].value
        assert fpt['E13'].number_format == '0.0000'
        assert fpt['I13'].value == datetime(2026, 9, 17) and fpt['J13'].value == 0
        assert pnj['L2'].value == 'KHÔNG MUA' and pnj['C2'].value == '—'
        assert pnj['E2'].value == 0 and pnj['AB2'].value == 0
    finally:
        for book in with_books:
            book.close()


@pytest.mark.parametrize('problem', ['run', 'counts', 'baseline', 'timestamp'])
def test_rejects_unverified_observations_before_creating_output(tmp_path, measured_run, problem):
    result, observations = measured_run
    observations = deepcopy(observations)
    if problem == 'run':
        observations['run_id'] = 'other-run'
    elif problem == 'counts':
        observations['statistics']['FPT']['cross_up'] = 2
    elif problem == 'baseline':
        observations['points'][0]['rsi_previous_date'] = '2026-09-18'
    else:
        observations['points'][0]['timestamp'] = '2026-09-18'
    with pytest.raises(ValueError):
        sample.export_sample(result, observations, tmp_path / 'final')
    assert not (tmp_path / 'final').exists()


def test_reruns_replace_same_names_without_extra_files(tmp_path, measured_run):
    paths = sample.export_sample(*measured_run, tmp_path)
    before = {p.name: p.read_bytes() for p in paths}
    with pytest.raises(FileExistsError):
        sample.export_sample(*measured_run, tmp_path)
    assert before == {p.name: p.read_bytes() for p in paths}
    assert sample.export_sample(*measured_run, tmp_path, overwrite=True) == paths
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(before)


def test_rsi_stays_numeric_and_shows_daily_reference_and_signal_time(tmp_path, measured_run):
    from zoneinfo import ZoneInfo
    result, observations = measured_run
    event = result.events[0]
    event.decision_time = '2026-09-18T14:00:00+07:00'
    event.details = {'indicators': {
        'rsi_previous': 49.0,
        'rsi_previous_time': datetime(2026, 9, 17, 15, tzinfo=ZoneInfo('Asia/Ho_Chi_Minh')).timestamp(),
    }}
    paths = sample.export_sample(result, observations, tmp_path)
    book = load_workbook(paths[0], data_only=True)
    try:
        sheet = book.active
        assert sheet['I2'].value == 50 and sheet['I2'].data_type == 'n'
        assert '49.00 (17/09/2026)' in sheet['I2'].number_format
        assert '18/09 14:00' in sheet['I2'].number_format
        assert sheet['C2'].value == datetime(2026, 9, 18, 14, 1)
        assert sheet['N2'].value == '—'  # An open position has no invented exit RSI.
    finally:
        book.close()


@pytest.mark.parametrize('symbol', ['FPT', 'PNJ'])
def test_missing_session_after_last_event_is_rejected_for_any_symbol(tmp_path, measured_run, symbol):
    result, observations = measured_run
    observations['sessions'] = {'FPT': ['2026-09-18'], 'PNJ': []}
    observations['sessions'][symbol].append('2026-10-06')
    with pytest.raises(ValueError, match=f'Độ phủ {symbol}.*2026-10-06'):
        sample.export_sample(result, observations, tmp_path / 'final')
    assert not (tmp_path / 'final').exists()
    observations['points'].append(dict(
        observations['points'][0], symbol=symbol, timestamp='2026-10-06T14:00:00+07:00',
        kind='Kiểm tra 14h', rsi_previous_date='2026-10-05', cross_up=False,
        action='KHÔNG MUA', reason='EMA chưa đạt',
    ))
    paths = sample.export_sample(result, observations, tmp_path / 'final')
    assert len(paths) == 2


def test_locked_output_keeps_original_and_removes_temporary(tmp_path, measured_run, monkeypatch):
    paths = sample.export_sample(*measured_run, tmp_path)
    before = {p.name: p.read_bytes() for p in paths}

    def locked(*args):
        raise PermissionError('Workbook open in Excel')

    monkeypatch.setattr(sample.os, 'replace', locked)
    with pytest.raises(PermissionError):
        sample.export_sample(*measured_run, tmp_path, overwrite=True)
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(before)
    assert before == {p.name: p.read_bytes() for p in paths}
