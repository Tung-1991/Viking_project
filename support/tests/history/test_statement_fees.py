"""Persistent statement costs reconcile existing orders, never duplicate fills."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import os

from support.tests.history.test_history_realized_pnl import scenario, flatten
from support.tests.history.test_trade_history_display import epoch
from viking_v2.dashboard.statement_import import statement_broker_rows, import_statement
from viking_v2.dashboard.trade_history import history_groups
from viking_v2.dashboard.sell_pnl import realized_account_pnl
from viking_v2.dashboard.daily_costs import day_costs
from viking_v2.services.statement_fees import StatementFeeStore, normalize_statement, read_statement
from viking_v2.trading.market import VN_TZ


ACCOUNT = os.getenv('VIKING_TEST_ACCOUNT', 'LOCAL_TEST_ACCOUNT')
BUNDLED = Path(os.getenv('VIKING_TEST_STATEMENT', '.artifacts/private-statement.csv'))


def statement_app(tmp_path, account=ACCOUNT):
    return SimpleNamespace(account_id=account, bridge=SimpleNamespace(root=tmp_path), histories={}, snapshots={})


def supplied_orders():
    if not BUNDLED.is_file():
        pytest.skip("Optional local statement fixture is not distributed")
    source = read_statement(BUNDLED, ACCOUNT)
    specs = {}
    for index, row in enumerate(source):
        trade = ('HDB1' if index < 4 else 'HDB2') if row['symbol'] == 'HDB' else row['symbol']
        specs.setdefault(trade, []).append((int(row['date'][-2:]), f'14:{index:02d}:00', row['side'],
            row['quantity'], row['price'], 0, 0, row['order_id'] or 'MSN_SELL'))
    journal, cycles = [], []
    for key, spec in specs.items():
        rows, cycle = scenario(spec)
        cycle.id, cycle.symbol = key, 'HDB' if key.startswith('HDB') else key
        for index, row in enumerate(rows):
            row.update(event_id=f'{key}:{index}', trade_id=key, symbol=cycle.symbol, fee_known=False, tax_known=False)
        journal += rows
        cycles.append(cycle)
    # The oldest VPS BUY has confirmed quantity but no per-fill price in its CSV.
    journal[0].pop('fill_price_vnd')
    return journal, cycles


def test_supplied_12_orders_bootstrap_only_exact_account_net_pnl_survives_restart(tmp_path):
    journal, cycles = supplied_orders()
    original = deepcopy((journal, [cycle.to_dict() for cycle in cycles]))
    app = statement_app(tmp_path)
    broker = statement_broker_rows(app, journal, [], cycles)
    assert app._statement_fee_summary == dict(matched=12, total=12, unmatched=0, ambiguous=0)
    groups = history_groups(journal, broker, cycles, 'REAL', day_limit=30)
    orders = flatten(groups)
    assert len([order for order in orders.values() if order['filled']]) == 12
    assert sum(order['costs'] for order in orders.values()) == 156697
    assert sum(order.get('pnl') or 0 for order in orders.values()) == pytest.approx(-170479)
    assert orders['MSN_SELL']['pnl'] == 22672
    assert orders['252912']['pnl'] == 31568 and orders['252132']['pnl'] == 106110
    assert orders['163842']['pnl'] == pytest.approx(40952.5)
    assert orders['164322']['pnl'] == pytest.approx(40952.5)
    assert not any(order['pending_fee'] for order in orders.values() if order['filled'])
    assert 'sao kê DNSE' in orders['252912']['detail']
    total = realized_account_pnl(journal, broker, cycles, [], 'REAL', 0, epoch(29, '15:00:00'))
    assert total['amount'] == pytest.approx(-170479) and not total['pending']
    fees = day_costs(journal, broker, 'REAL', now=datetime(2026, 10, 29, 15, 0, tzinfo=VN_TZ))
    assert fees['amount'] == 36013 and not fees['estimated']
    path = tmp_path / 'statement_fees.json'
    saved = path.read_bytes()
    restarted = statement_app(tmp_path)
    recovered = statement_broker_rows(restarted, journal, [], cycles)
    assert recovered == broker and path.read_bytes() == saved
    assert (journal, [cycle.to_dict() for cycle in cycles]) == original
    assert list(tmp_path.iterdir()) == [path]
    other = statement_app(tmp_path / 'other', '0003810158')
    assert statement_broker_rows(other, journal, [], cycles) == []
    assert not (tmp_path / 'other' / 'statement_fees.json').exists()


def test_later_journal_order_can_match_previously_unmatched_statement_without_api(tmp_path):
    journal, cycles = supplied_orders()
    early = [row for row in journal if row['broker_order_id'] != 'MSN_SELL']
    early_cycles = deepcopy(cycles)
    msn = next(cycle for cycle in early_cycles if cycle.symbol == 'MSN')
    msn.status, msn.open_quantity, msn.sold_quantity, msn.sell_notional = 'OPEN', 200, 0, 0
    app = statement_app(tmp_path)
    statement_broker_rows(app, early, [], early_cycles)
    assert app._statement_fee_summary['matched'] == 11
    assert app._statement_fee_summary['unmatched'] == 1
    statement_broker_rows(app, journal, [], cycles)
    assert app._statement_fee_summary['matched'] == 12


def test_running_and_account_views_share_one_binding_even_when_only_one_has_package_context(tmp_path):
    journal, cycles = supplied_orders()
    for cycle in cycles:
        cycle.loan_package_id = 'CASH'
    app = statement_app(tmp_path)
    statement_broker_rows(app, journal, [], cycles)
    assert len(app._statement_fee_store.read()['observations']) == 12
    statement_broker_rows(app, journal, [], [])
    data = app._statement_fee_store.read()
    assert len(data['observations']) == 12
    assert all(item['row']['loanPackageId'] == 'CASH' for item in data['observations'].values())


def raw_fee(**changes):
    return dict(date='2026-10-14', symbol='HDB', side='SELL', quantity=100, price=23150,
                dnse_fee=2778, exchange_fee=625, tax=2315, **changes)


def descriptor(identity):
    return dict(key='20261014|' + identity + '|HDB|SELL', date='2026-10-14', order_id=identity,
                symbol='HDB', side='SELL', package='', filled=100, quantity=100, price=23150,
                created_at=epoch(14), status='FILLED')


def test_identical_statement_rows_require_exact_multiplicity_and_never_guess_different_costs(tmp_path):
    store = StatementFeeStore(tmp_path / 'fees.json', '123')
    source = normalize_statement([raw_fee(), raw_fee()], '123', 'statement.csv')
    assert store.import_rows(source) == 2
    assert store.import_rows(source) == 0
    one = store.reconcile([descriptor('A')])
    assert not one['rows'] and one['unmatched'] == 2 and one['ambiguous'] == 2
    two = store.reconcile([descriptor('A'), descriptor('B')])
    assert len(two['rows']) == 2 and two['matched'] == 2
    assert sum(row['fee'] + row['tax'] for row in two['rows']) == 11436
    corrected = deepcopy(source)
    corrected[0]['dnse_fee'] = 3000
    store.import_rows(corrected)
    assert not store.reconcile([descriptor('A'), descriptor('B')])['rows']
    fresh = StatementFeeStore(tmp_path / 'ambiguous.json', '123')
    changed = [raw_fee(), {**raw_fee(), 'dnse_fee': 3000}]
    fresh.import_rows(normalize_statement(changed, '123', 'statement.csv'))
    assert not fresh.reconcile([descriptor('A'), descriptor('B')])['rows']


def test_fee_correction_is_durable_replacement_and_does_not_double_with_api_or_csv(tmp_path):
    journal, cycles = supplied_orders()
    app = statement_app(tmp_path)
    broker = statement_broker_rows(app, journal, [], cycles)
    store = app._statement_fee_store
    data = deepcopy(list(store.read()['rows'].values()))
    changed = next(row for row in data if row['order_id'] == '252132')
    changed['dnse_fee'] -= 100
    assert store.import_rows([changed]) == 1
    wrong_api = {**next(row for row in broker if row['id'] == '20261026_252132'),
                 'fee': 0, 'tax': 0, 'exchangeFee': 0, '_projection_source': 'DNSE'}
    recovered = statement_broker_rows(statement_app(tmp_path), journal, [wrong_api], cycles)
    orders = flatten(history_groups(journal, recovered, cycles, 'REAL', day_limit=30))
    assert orders['252132']['pnl'] == 106210
    assert orders['252132']['costs'] == 8718


@pytest.mark.parametrize('change', [dict(account='456'), dict(tax=''), dict(dnse_fee=-1), dict(exchange_fee='nan'),
    dict(price=0), dict(quantity='100.5'), dict(date='2026-99-99'), dict(side='???')])
def test_invalid_statement_fails_before_any_cost_is_saved(tmp_path, change):
    with pytest.raises(ValueError):
        normalize_statement([{**raw_fee(), **change}], '123', 'statement.csv')
    assert not list(tmp_path.iterdir())


def test_foreign_store_is_rejected_and_full_cost_bindings_survive_journal_rotation(tmp_path):
    store = StatementFeeStore(tmp_path / 'fees.json', '123')
    store.import_rows(normalize_statement([{**raw_fee(), 'order_id': 'A'}], '123', 'statement.csv'))
    known = store.reconcile([descriptor('A')])['rows']
    assert StatementFeeStore(store.path, '123').reconcile([])['rows'] == known
    with pytest.raises(ValueError, match='sai tài khoản'):
        StatementFeeStore(store.path, '456').read()


def test_daily_prefixed_order_ids_normalize_for_reimports_and_reject_wrong_day():
    plain = normalize_statement([{**raw_fee(), 'order_id': 'A'}], '123', 'statement.csv')
    prefixed = normalize_statement([{**raw_fee(), 'order_id': '20261014_A'}], '123', 'statement.csv')
    assert plain == prefixed
    with pytest.raises(ValueError, match='khác Ngày GD'):
        normalize_statement([{**raw_fee(), 'order_id': '20261015_A'}], '123', 'statement.csv')


def test_explicit_zero_vietnamese_headers_and_corrupt_store_never_become_missing_or_reset(tmp_path):
    row = {'Ngày GD': '14/10/26', 'Mã/ Tiền mặt': 'HDB', 'Lệnh': 'B', 'Khối lượng': '100/100',
           'Giá khớp': '23.15', 'Phí DNSE': '0', 'Phí trả Sở': '0', 'Thuế': '0'}
    normalized, = normalize_statement([row], '123', 'entrade.csv')
    assert normalized['price'] == 23150 and normalized['quantity'] == 100
    assert normalized['dnse_fee'] == normalized['tax'] == 0
    store = StatementFeeStore(tmp_path / 'fees.json', '123')
    store.path.write_text('{broken', encoding='utf-8')
    with pytest.raises(ValueError, match='giữ nguyên'):
        store.import_rows([normalized])
    assert store.path.read_text(encoding='utf-8') == '{broken'


def test_csv_and_excel_statement_readers_return_the_same_costs(tmp_path):
    from openpyxl import Workbook
    headers = ['Ngày GD', 'Mã/ Tiền mặt', 'Lệnh', 'Khối lượng', 'Giá khớp', 'Phí DNSE', 'Phí trả Sở', 'Thuế']
    values = ['14/10/26', 'HDB', 'B', '100/100', '23.15', 2778, 625, 2315]
    book = Workbook()
    book.active.append(['Sao kê lệnh DNSE'])
    book.active.append(headers)
    book.active.append(values)
    excel = tmp_path / 'statement.xlsx'
    book.save(excel)
    csv = tmp_path / 'statement.csv'
    csv.write_text(';'.join(headers) + '\n' + ';'.join(map(str, values)), encoding='utf-8-sig')
    xlsx_rows, csv_rows = read_statement(excel, '123'), read_statement(csv, '123')
    assert [{k: v for k, v in row.items() if k != 'source'} for row in xlsx_rows] == [
        {k: v for k, v in row.items() if k != 'source'} for row in csv_rows]


def write_journal(path, journal):
    import csv
    from viking_v2.storage import CSVOrderJournal
    fields = CSVOrderJournal.FIELDS
    with path.open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(journal)


def test_history_projection_runs_off_tk_and_reopening_reuses_cache(ui_root, tmp_path, monkeypatch):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    from queue import SimpleQueue
    from viking_v2.dashboard.actions import DashboardActionsMixin
    from viking_v2.dashboard.windows import HistoryPopup
    from viking_v2.storage import CSVOrderJournal

    journal, cycles = supplied_orders()
    path = tmp_path / 'order_history.csv'
    write_journal(path, journal)
    class Subject(DashboardActionsMixin):
        pass
    app = Subject()
    app.__dict__.update(statement_app(tmp_path).__dict__)
    app.bridge.history_csv_path = path
    app.trade_state = SimpleNamespace(list_cycles=lambda: cycles)
    app.queue = SimpleNamespace(list_all=lambda: [])
    app.running = True
    statement_broker_rows(app, journal, [], cycles)
    ui_thread = threading.get_ident()
    entered, release = threading.Event(), threading.Event()
    calls, callbacks = [], SimpleQueue()
    app._post_ui = callbacks.put
    real_read = CSVOrderJournal.read_all
    def slow_read(self, *args, **kwargs):
        assert threading.get_ident() != ui_thread
        calls.append(True)
        entered.set()
        assert release.wait(4)
        return real_read(self, *args, **kwargs)
    monkeypatch.setattr(CSVOrderJournal, 'read_all', slow_read)
    popup = None
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            app._io_executor = executor
            begin = time.monotonic()
            assert app._history_popup_groups('REAL') == []
            assert time.monotonic() - begin < .2
            assert entered.wait(1)
            pulse = []
            ui_root.after_idle(lambda: pulse.append(True))
            ui_root.update()
            assert pulse == [True]
            release.set()
            callbacks.get(timeout=4)()
            groups = app._history_popup_groups('REAL')
            assert groups and groups[0]['values'][7] == '22,672'
            # Opening/reopening does not read CSV or reconstruct unchanged groups.
            before = len(calls)
            trace = SimpleNamespace(path=tmp_path / 'trace.sqlite3', read=lambda **_: [])
            popup = HistoryPopup(ui_root, app._history_popup_groups, initial_mode='REAL', trace_store=trace,
                                 on_import_fees=lambda: None)
            app._history_popup = popup
            ui_root.update()
            for _ in range(3):
                popup.refresh(active_only=True)
                popup.hide()
                popup.show()
            assert len(calls) <= before + 1  # PAPER initial load only.
            tree = popup.trees['REAL']
            day = tree.get_children()[0]
            tree.item(day, open=True)
            popup.refresh(active_only=True)
            assert tree.item(day, 'open')
            assert popup.import_fee_button.cget('state') == 'normal'
    finally:
        release.set()
        app.running = False
        if popup:
            popup.close()


def test_import_button_parses_saves_in_worker_and_updates_ui_only_on_completion(ui_root, tmp_path, monkeypatch):
    if not BUNDLED.is_file():
        pytest.skip("Optional local statement fixture is not distributed")
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from queue import SimpleQueue
    from viking_v2.dashboard.actions import DashboardActionsMixin
    import viking_v2.dashboard.statement_import as importer

    journal, cycles = supplied_orders()
    path = tmp_path / 'order_history.csv'
    write_journal(path, journal)
    class Subject(DashboardActionsMixin):
        pass
    app = Subject()
    app.__dict__.update(statement_app(tmp_path).__dict__)
    app.bridge.history_csv_path = path
    app.trade_state = SimpleNamespace(list_cycles=lambda: cycles)
    app.queue = SimpleNamespace(list_all=lambda: [])
    app.running = True
    changes, refreshes, notices, callbacks = [], [], [], SimpleQueue()
    popup = SimpleNamespace(top=ui_root, refresh=lambda **_: refreshes.append(True),
                            import_fee_button=SimpleNamespace(configure=lambda **values: changes.append(values)))
    app._history_popup, app._post_ui = popup, callbacks.put
    app._refresh_local = lambda: refreshes.append('main')
    monkeypatch.setattr('viking_v2.dashboard.actions.filedialog.askopenfilename', lambda **_: str(BUNDLED))
    monkeypatch.setattr('viking_v2.dashboard.actions.messagebox.showinfo', lambda *args, **_: notices.append(args))
    entered, release = threading.Event(), threading.Event()
    ui_thread = threading.get_ident()
    real_read = importer.read_statement
    def slow_parse(*args, **kwargs):
        assert threading.get_ident() != ui_thread
        entered.set()
        assert release.wait(4)
        return real_read(*args, **kwargs)
    monkeypatch.setattr(importer, 'read_statement', slow_parse)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            app._io_executor = executor
            app._import_statement_fees()
            assert entered.wait(1) and app._statement_import_busy
            pulse = []
            ui_root.after_idle(lambda: pulse.append(True))
            ui_root.update()
            assert pulse == [True] and not notices
            release.set()
            callbacks.get(timeout=4)()
            assert not app._statement_import_busy and notices and refreshes == [True, 'main']
            assert changes[-1]['state'] == 'normal'
            assert '12/12' in notices[0][1]
            saved = (tmp_path / 'statement_fees.json').read_bytes()
            app._import_statement_fees()
            callbacks.get(timeout=4)()
            assert 'Đã lưu 0 dòng' in notices[-1][1]
            assert (tmp_path / 'statement_fees.json').read_bytes() == saved
    finally:
        release.set()
        app.running = False
