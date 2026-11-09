"""Statement accounting in background workers; Tk only receives finished data."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from pathlib import Path
import threading

from .. import config
from ..services.account_layout import account_file
from ..services.statement_fees import StatementFeeStore, file_signature, read_statement
from ..storage import CSVOrderJournal
from ..trading.market import VN_TZ
from .trade_history import history_groups


_stores_lock = threading.Lock()


def fee_store(app):
    root = getattr(getattr(app, 'bridge', None), 'root', None)
    if root is None:
        return None
    account = str(getattr(app, 'account_id', '') or getattr(getattr(app, 'real', None), 'account_no', '') or Path(root).name)
    if account == 'PAPER':
        return None
    with _stores_lock:
        store = getattr(app, '_statement_fee_store', None)
        if store is None or store.account != account:
            app._statement_fee_store = store = StatementFeeStore(account_file(root, 'statement_fees.json'), account)
        return store


def statement_signature(app):
    store = fee_store(app)
    return file_signature(store.path) if store else None


def bootstrap_statement(store):
    """Authorized legacy reconciliation is restricted to its exact account."""
    if getattr(store, '_bundled_loaded', False):
        return
    path = config.PACKAGE_ROOT.parent / 'support' / 'presets' / f'dnse_statement_{store.account}.csv'
    with store._lock:
        data = store.read()
        if path.is_file() and path.name not in data.get('bundled', []):
            rows = read_statement(path, store.account)
            # A later statement correction must never be overwritten by bootstrap.
            store.import_rows([row for row in rows if row['key'] not in data['rows']])
            current = store.read()
            store._save({**current, 'bundled': [*current.get('bundled', []), path.name]})
        store._bundled_loaded = True


def statement_broker_rows(app, journal, broker, cycles=(), intents=(), *, store=None):
    store = store or fee_store(app)
    if store is None:
        return broker
    bootstrap_statement(store)
    data = store.read()
    if not data['rows'] and not data['observations']:
        return broker
    # Build descriptors using the same dedup/date/price rules as history/PnL.
    groups = history_groups(journal, broker, list(cycles), 'REAL',
                            day_limit=len(journal) + len(broker) + 1, intents=list(intents))
    descriptors = []
    for group in groups:
        for trade in group['trades']:
            for order in trade['events']:
                identity = order['identity']
                if len(identity) < 4 or not identity[1] or not order['filled'] or order['reconcile']:
                    continue
                created = order['first']
                if created == datetime.min:
                    continue
                descriptors.append(dict(key='|'.join(identity[:4]), date=order['day'], order_id=identity[1],
                    symbol=identity[2], side=identity[3], package=identity[4] if len(identity) > 4 else '',
                    filled=order['filled'], quantity=order['quantity'], price=order['fill_price_vnd'],
                    created_at=created.replace(tzinfo=VN_TZ).timestamp(), status=order['status']))
    result = store.reconcile(descriptors)
    app._statement_fee_summary = {key: value for key, value in result.items() if key != 'rows'}
    return [*(row for row in broker if row.get('_projection_source') != 'SAO KÊ DNSE'), *result['rows']]


def import_statement(app, path):
    """Caller must submit this function to an I/O executor."""
    store = fee_store(app)
    if store is None:
        raise ValueError('Chỉ nạp sao kê khi đã xác định tài khoản REAL')
    bootstrap_statement(store)
    rows = read_statement(path, store.account)
    changed = store.import_rows(rows)
    journal = CSVOrderJournal(app.bridge.history_csv_path).read_all()
    broker = [*getattr(app, 'histories', {}).get('REAL', []),
              *getattr(app, 'snapshots', {}).get('REAL', ({}, [], []))[2]]
    cycles = app.trade_state.list_cycles()
    queue = getattr(app, 'queue', None)
    statement_broker_rows(app, journal, broker, cycles, queue.list_all() if queue else (), store=store)
    return dict(changed=changed, **app._statement_fee_summary)


def history_projection(app, mode, journal, broker, cycles, intents):
    if mode == 'REAL':
        broker = statement_broker_rows(app, journal, broker, cycles, intents)
    from .actions import HISTORY_DAY_LIMIT
    return history_groups(journal, broker, cycles, mode, day_limit=HISTORY_DAY_LIMIT, intents=intents)


def cached_history_groups(app, mode):
    """Read and project histories off Tk; unchanged popup opens are cache reads."""
    cycles = app.trade_state.list_cycles()
    queue = getattr(app, 'queue', None)
    intents = queue.list_all() if queue else []
    broker = [*app.snapshots.get(mode, ({}, [], []))[2], *(app.histories.get(mode) or []),
              *(getattr(app, '_running_pnl_broker', []) if mode == 'REAL' else [])]
    signature = statement_signature(app) if mode == 'REAL' else None
    key = repr((file_signature(app.bridge.history_csv_path), signature, broker,
                [cycle.to_dict() for cycle in cycles], [item.to_dict() for item in intents]))
    cache = getattr(app, '_history_projection_cache', {})
    app._history_projection_cache = cache
    previous = cache.get(mode)
    if previous and previous[0] == key:
        return previous[1]
    executor, post = getattr(app, '_io_executor', None), getattr(app, '_post_ui', None)
    if executor is None or not callable(post):
        # Standalone read-only consumers/tests can use the same projection.
        journal = CSVOrderJournal(app.bridge.history_csv_path).read_all()
        groups = history_projection(app, mode, journal, broker, cycles, intents)
        cache[mode] = key, groups
        return groups
    pending = getattr(app, '_history_projection_pending', {})
    app._history_projection_pending = pending
    if mode in pending:
        return previous[1] if previous else []
    pending[mode] = key
    broker, cycles, intents = deepcopy((broker, cycles, intents))

    def work():
        journal = CSVOrderJournal(app.bridge.history_csv_path).read_all()
        return history_projection(app, mode, journal, broker, cycles, intents)

    def completed(future):
        try:
            groups, error = future.result(), None
        except Exception as exc:
            groups, error = None, exc
        def apply():
            pending.pop(mode, None)
            if not getattr(app, 'running', True):
                return
            if error is None:
                cache[mode] = key, groups
            else:
                logger = getattr(app, 'logger', None)
                if logger:
                    logger.warning('History statement projection failed: %s', error)
                # Cache the fault too; a popup refresh cannot spin a busy retry loop.
                cache[mode] = key, previous[1] if previous else []
            popup = getattr(app, '_history_popup', None)
            if popup and popup.top.winfo_exists():
                popup.refresh(active_only=True)
        post(apply)
    try:
        executor.submit(work).add_done_callback(completed)
    except RuntimeError:
        pending.pop(mode, None)
    return previous[1] if previous else []
