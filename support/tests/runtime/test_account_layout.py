"""Account layout migration must preserve live state and never create a second ledger."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3

import pytest

from viking_v2 import config
from viking_v2.models import OrderIntent
from viking_v2.rules.ema_memory import advance_memory
from viking_v2.rules.state import RuleStateStore
from viking_v2.services.account_layout import (
    AccountLayoutError, LOCATIONS, MARKER, account_directory, account_file, layout_ready, organize_account,
)
from viking_v2.services.runtime import RuntimeBridge
from viking_v2.storage import AtomicJSONStore, CSVOrderJournal, JSONLineJournal, SignalLog
from viking_v2.trading.durable import AccountLease
from viking_v2.trading.market import VN_TZ
from viking_v2.trading.orders import OrderQueue
from viking_v2.trading.state import TradeStateStore


@pytest.fixture
def legacy(tmp_path):
    root = tmp_path / "account with spaces"
    root.mkdir()
    (root / "settings.json").write_text('{"paper_mode":false,"watchlist":["HDB"]}')
    for name in LOCATIONS:
        path = root / name
        if name == "excel_archive":
            path.mkdir()
            (path / "orders_2026-10.xlsx").write_bytes(b"existing archive bytes")
            (path / ".order_history_bootstrapped").write_bytes(b"1")
        elif name.endswith(".json"):
            path.write_text(json.dumps({"preserve": name, "nested": {"id": "CURRENT"}}))
        elif name.endswith(".csv"):
            path.write_text("timestamp,symbol\n2026-10-16,HDB\n", encoding="utf-8-sig")
        else:
            path.write_text('{"event_id":"old-fill"}\n')
    (root / "notes.txt").write_text("unrelated: keep")
    (root / "signal_trace.sqlite3").write_bytes(b"do not relocate this SQLite database")
    return root


def snapshot(root):
    return {name: ({str(path.relative_to(root / name)): path.read_bytes()
                    for path in (root / name).rglob("*") if path.is_file()}
                   if (root / name).is_dir() else (root / name).read_bytes()) for name in LOCATIONS}


def test_move_preserves_every_file_and_repeated_startup_uses_updated_canonical_state(legacy):
    before = snapshot(legacy)
    unchanged = {name: (legacy / name).read_bytes() for name in ("settings.json", "signal_trace.sqlite3", "notes.txt")}
    bridge = RuntimeBridge(root=legacy, organize=True)
    assert bridge.organized and layout_ready(legacy)
    for name, folder in LOCATIONS.items():
        path = legacy / folder / name
        assert not (legacy / name).exists() and path.exists()
        assert bridge.file(name) == account_file(legacy, name) == path
        actual = ({str(p.relative_to(path)): p.read_bytes() for p in path.rglob("*") if p.is_file()}
                  if path.is_dir() else path.read_bytes())
        assert actual == before[name]
    assert all((legacy / name).read_bytes() == content for name, content in unchanged.items())
    assert account_directory(bridge.market_cache_path) == legacy
    assert account_directory(bridge.journal_path) == legacy
    bridge.config_store.write({"watchlist": ["CTS"], "bot_enabled": False})
    restarted = RuntimeBridge(root=legacy, organize=True)
    assert restarted.read_config().watchlist == ["CTS"]
    assert not (legacy / "runtime_config.json").exists()


def test_csv_pending_dedupe_and_monthly_archives_move_as_one_group(tmp_path, monkeypatch):
    from openpyxl import load_workbook
    root = tmp_path / "account"
    row = {"symbol": "CTS", "signal": "BUY", "signal_cycle": "EXISTING-CROSS", "candle_key": "DAY",
           "timestamp": "2026-10-16 14:05:03", "execution_mode": "REAL", "acted": "BUY",
           "price": 21.15, "signal_event": "ENTRY"}
    signals = SignalLog(root / "signal_log.csv")

    def fail(_value):
        raise OSError("simulated dedup state write failure")

    monkeypatch.setattr(signals.state, "write", fail)
    with pytest.raises(OSError, match="dedup state"):
        signals.record(row)
    assert signals.pending.read() and len(signals.read_all()) == 1
    original_id = signals.read_all()[0]["record_id"]
    event = {"event_id": "EXISTING-FILL", "ts": datetime(2026, 10, 16, 14, tzinfo=VN_TZ).timestamp(),
             "intent": {"symbol": "CTS", "side": "BUY", "execution_mode": "REAL"},
             "result": {"ok": True, "status": "FILLED", "raw": {"fee": 200}}}
    journal, csv = JSONLineJournal(root / "order_journal.jsonl"), CSVOrderJournal(root / "order_history.csv")
    journal.append(event)
    csv.append_event(event)
    old_orders = csv.read_all()
    bridge = RuntimeBridge(root=root, organize=True)
    reopened = SignalLog(bridge.signal_log_path)
    reopened.record(row)  # Finish the pending write, retaining its original identity.
    assert not reopened.record(row)
    assert len(reopened.read_all()) == 1 and reopened.read_all()[0]["record_id"] == original_id
    assert reopened.pending.read() == {}
    assert CSVOrderJournal(bridge.history_csv_path).read_all() == old_orders
    assert JSONLineJournal(bridge.journal_path).read_all() == [event]
    assert not (root / "excel_archive").exists()
    for name in ("signal_log", "order_history"):
        book = load_workbook(root / "history" / "excel_archive" / f"{name}_2026-10.xlsx")
        try:
            assert book.active.max_row == 2
        finally:
            book.close()


def test_old_monthly_excel_can_append_new_fill_audit_columns_after_reorganization(tmp_path):
    from openpyxl import Workbook, load_workbook
    from viking_v2.storage import MonthlyExcelArchive
    root = tmp_path / "account"
    archive = root / "excel_archive" / "signal_log_2026-10.xlsx"
    archive.parent.mkdir(parents=True)
    new_columns = {"ema_memory_used_phase", "ema_memory_used_side", "ema_memory_used_order_id", "ema_memory_used_at"}
    old_fields = tuple(field for field in SignalLog.FIELDS if field not in new_columns)
    row = {"timestamp": "2026-10-16 14:00:00", "symbol": "HDB", "record_id": "OLD-ID",
           "signal_ready": True, "indicator_price": 22.15, "indicator_observed_at": "2026-10-16T14:00:00"}
    book = Workbook()
    sheet = book.active
    sheet.title = "TÍN HIỆU"
    sheet.append(old_fields)
    sheet.append([row.get(field, "") for field in old_fields])
    book.save(archive)
    book.close()
    bridge = RuntimeBridge(root=root, organize=True)
    writer = MonthlyExcelArchive(bridge.signal_log_path, SignalLog.FIELDS, "TÍN HIỆU")
    assert writer.append({**row, "record_id": "NEW-ID", "ema_memory_used_phase": "FILLED"})
    assert writer.append(row)  # Preserve dedup identity across the schema upgrade.
    book = load_workbook(root / "history" / "excel_archive" / archive.name)
    try:
        values = list(book.active.values)
        assert tuple(values[0]) == SignalLog.FIELDS and len(values) == 3
        old = dict(zip(values[0], values[1]))
        assert all(old[field] == value for field, value in row.items())
        assert all(old[field] is None for field in new_columns)
        assert dict(zip(values[0], values[2]))["ema_memory_used_phase"] == "FILLED"
    finally:
        book.close()


def test_real_pending_order_position_and_unused_va_cross_survive_with_same_sqlite(legacy):
    queue = OrderQueue(legacy / "pending_orders.json")
    trades = TradeStateStore(legacy / "trade_state.json")
    rules = RuleStateStore(legacy / "rule_state.json")
    cycle = trades.create("HDB", "REAL", source="BOT", trade_id="EXISTING")
    trades.record_buy_fill(cycle.id, 600, 22.65, 19_977, order_id="FIRST-BUY")
    trades.record_sell_fill(cycle.id, 200, 23.15, 11_496)
    intent = OrderIntent.create("HDB", "SELL", 400, "MARKET", trade_id=cycle.id, execution_mode="REAL")
    intent.status, intent.broker_order_id = "UNKNOWN", "EXISTING-DNSE-ID"
    queue.add(intent)
    now = datetime(2026, 10, 13, 10, tzinfo=VN_TZ)
    args = dict(pair="3/6", mode="VA", sessions=3, exchange="HOSE")
    cross = advance_memory({}, {"buy_ema_fast": 22, "buy_ema_slow": 22.1}, now=now, **args)
    cross = advance_memory(cross, {"buy_ema_fast": 22.2, "buy_ema_slow": 22.1}, now=now + timedelta(seconds=1), **args)
    rules.save_session_cross("HDB", "REAL", cross)
    before = (queue.get(intent.id).to_dict(), trades.get(cycle.id).to_dict(), rules.session_cross("HDB", "REAL"))
    connection = sqlite3.connect(legacy / "trading.sqlite3")
    try:
        documents = connection.execute("SELECT name,payload FROM documents ORDER BY name").fetchall()
    finally:
        connection.close()
    bridge = RuntimeBridge(root=legacy, organize=True)
    reopened_queue, reopened_trades, reopened_rules = (OrderQueue(bridge.pending_orders_path),
        TradeStateStore(bridge.trade_state_path), RuleStateStore(bridge.rule_state_path))
    after = (reopened_queue.get(intent.id).to_dict(), reopened_trades.get(cycle.id).to_dict(), reopened_rules.session_cross("HDB", "REAL"))
    assert after == before and after[1]["sold_quantity"] == 200
    assert reopened_trades.get(cycle.id).open_quantity == 400
    assert after[0]["status"] == "UNKNOWN" and not after[2].get("used")
    assert reopened_queue.store.database is reopened_trades.store.database is reopened_rules.store.database
    assert reopened_queue.store.database.path == legacy / "trading.sqlite3"
    assert not list((legacy / "state").glob("*sqlite*")) and not list((legacy / "history").glob("trading.sqlite*"))
    connection = sqlite3.connect(legacy / "trading.sqlite3")
    try:
        assert connection.execute("SELECT name,payload FROM documents ORDER BY name").fetchall() == documents
    finally:
        connection.close()


@pytest.mark.parametrize("name", ["execution.lock", "market-worker.lock"])
def test_running_old_process_keeps_all_paths_legacy_and_does_not_move_files(legacy, name):
    before = snapshot(legacy)
    held = AccountLease(legacy, name)
    try:
        bridge = RuntimeBridge(root=legacy, organize=True)
        assert not bridge.organized and not layout_ready(legacy)
        assert bridge.market_cache_path == legacy / "market_bars.json"
        assert bridge.signal_log_path == legacy / "signal_log.csv"
        assert snapshot(legacy) == before
    finally:
        held.close()
    assert RuntimeBridge(root=legacy, organize=True).organized


def test_locked_file_rolls_back_the_entire_group_then_retries_cleanly(legacy, monkeypatch):
    before = snapshot(legacy)
    rename = Path.rename

    def locked(source, target):
        if source == legacy / "session_prices.json":
            raise PermissionError("simulated open file")
        return rename(source, target)

    monkeypatch.setattr(Path, "rename", locked)
    bridge = RuntimeBridge(root=legacy, organize=True)
    assert not bridge.organized and not layout_ready(legacy)
    assert snapshot(legacy) == before
    assert bridge.history_csv_path == legacy / "order_history.csv"
    monkeypatch.setattr(Path, "rename", rename)
    assert organize_account(legacy)


def test_power_loss_between_moves_and_marker_is_resumed_without_losing_any_data(legacy, monkeypatch):
    before = snapshot(legacy)
    write = AtomicJSONStore.write

    def crash(store, value):
        if store.path == legacy / MARKER:
            raise SystemExit("simulated interrupted migration")
        return write(store, value)

    monkeypatch.setattr(AtomicJSONStore, "write", crash)
    with pytest.raises(SystemExit):
        organize_account(legacy)
    assert not layout_ready(legacy)
    assert all((legacy / folder / name).exists() for name, folder in LOCATIONS.items())
    monkeypatch.setattr(AtomicJSONStore, "write", write)
    assert organize_account(legacy)
    for name, folder in LOCATIONS.items():
        path = legacy / folder / name
        actual = (path.read_bytes() if path.is_file() else {
            str(p.relative_to(path)): p.read_bytes() for p in path.rglob("*") if p.is_file()})
        assert actual == before[name]


def test_marker_write_failure_restores_old_paths_and_old_values(legacy, monkeypatch):
    before = snapshot(legacy)
    write = AtomicJSONStore.write

    def fail(store, value):
        if store.path == legacy / MARKER:
            raise OSError("simulated disk full")
        return write(store, value)

    monkeypatch.setattr(AtomicJSONStore, "write", fail)
    assert not organize_account(legacy)
    assert not layout_ready(legacy) and snapshot(legacy) == before


def test_conflicting_new_and_old_files_are_never_overwritten(legacy):
    before = snapshot(legacy)
    new = legacy / "cache" / "session_prices.json"
    new.parent.mkdir()
    new.write_text('{"different":true}')
    with pytest.raises(AccountLayoutError, match="session_prices.json"):
        organize_account(legacy)
    assert snapshot(legacy) == before and new.read_text() == '{"different":true}'
    assert not layout_ready(legacy)


def test_identical_duplicate_is_removed_only_after_group_commit(legacy):
    new = legacy / "state" / "runtime_config.json"
    new.parent.mkdir()
    original = (legacy / new.name).read_bytes()
    new.write_bytes(original)
    assert organize_account(legacy)
    assert new.read_bytes() == original and not (legacy / new.name).exists()


def test_read_only_tools_do_not_migrate_or_prune_legacy_backups(legacy):
    old = legacy / "settings.before-va-20261001-120000-00000001.bak"
    old.write_bytes(b"old settings")
    names = {p.name for p in legacy.iterdir()}
    bridge = RuntimeBridge(root=legacy, organize=False)
    assert not bridge.organized and bridge.market_cache_path == legacy / "market_bars.json"
    assert {p.name for p in legacy.iterdir()} == names and old.read_bytes() == b"old settings"


def test_account_startup_uses_canonical_paths_and_standalone_tools_keep_their_own_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ACCOUNTS_ROOT", tmp_path / "accounts")
    bridge = RuntimeBridge("FRESH")
    bridge.config_store.write({"watchlist": ["CTS"]})
    assert bridge.config_store.path == bridge.root / "state" / "runtime_config.json"
    assert bridge.market_cache_path == bridge.root / "cache" / "market_bars.json"
    assert bridge.history_csv_path == bridge.root / "history" / "order_history.csv"
    assert account_directory(tmp_path / "history" / "market_bars.json") == tmp_path / "history"
    assert not (bridge.root / "runtime_config.json").exists()


def test_invalid_layout_marker_is_not_treated_as_a_new_empty_account(legacy):
    marker = legacy / MARKER
    marker.parent.mkdir()
    marker.write_text("damaged json")
    with pytest.raises(AccountLayoutError, match="layout.json"):
        RuntimeBridge(root=legacy, organize=True)
    assert (legacy / "runtime_config.json").exists()


def test_linked_destinations_cannot_move_or_delete_account_data(legacy, monkeypatch):
    from viking_v2.services import account_layout
    before = snapshot(legacy)
    linked = account_layout._linked
    monkeypatch.setattr(account_layout, "_linked", lambda path: path == legacy / "cache" or linked(path))
    with pytest.raises(AccountLayoutError, match="cache"):
        organize_account(legacy)
    assert snapshot(legacy) == before


def test_native_history_reads_the_original_trace_database_and_migrated_cache_and_trash(ui_root, tmp_path):
    from support.tests.signals.test_signal_history import sample
    from viking_v2.dashboard.windows import HistoryPopup
    from viking_v2.services.indicator_comparison import DNSEIndicatorNormalizer
    root = tmp_path / "account"
    root.mkdir()
    (root / "market_bars.json").write_text('{"symbols":{}}')
    (root / "signal_history_trash.json").write_text('{"hidden":[]}')
    row = sample(symbol="CTS")
    row.update(timestamp="2026-10-16T14:00:01+07:00", scheduled_at="2026-10-16T14:00")
    connection = sqlite3.connect(root / "signal_trace.sqlite3")
    try:
        connection.execute("CREATE TABLE samples(day, scheduled, symbol, mode, payload)")
        connection.execute("INSERT INTO samples VALUES (?,?,?,?,?)",
            ("2026-10-16", row["scheduled_at"], "CTS", "REAL", json.dumps(row)))
        connection.commit()
    finally:
        connection.close()
    bridge = RuntimeBridge(root=root, organize=True)
    popup = HistoryPopup(ui_root, lambda _mode: [], signals_provider=lambda: [],
                         indicator_normalizer=DNSEIndicatorNormalizer(bridge.market_cache_path))
    try:
        assert popup.trace_store.path == root / "signal_trace.sqlite3"
        assert popup.indicator_normalizer.cache_path == root / "cache" / "market_bars.json"
        assert popup.history_trash.store.path == root / "history" / "signal_history_trash.json"
        assert len(popup.signal_tree.get_children("symbol:2026-10-16:CTS")) == 1
        assert not (root / "cache" / "signal_trace.sqlite3").exists()
    finally:
        popup.close()
