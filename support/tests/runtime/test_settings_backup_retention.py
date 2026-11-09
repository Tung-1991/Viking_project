"""Bound owned backups, migrate old files, and preserve all account state."""
import json
import os
from pathlib import Path

import pytest

from support.tools import apply_va_preset as tool
from viking_v2 import config
from viking_v2.services.maintenance import create_settings_backup, prune_settings_backups
from viking_v2.services.runtime import RuntimeBridge
from support.tests.runtime.test_va_preset import workspace


def name(day):
    return f"settings.before-va-202610{day:02d}-120000-{day:08x}.bak"


def test_startup_migrates_fourteen_legacy_backups_and_keeps_three_distinct_versions(tmp_path):
    root = tmp_path / "account"
    root.mkdir()
    untouched = {}
    for filename in ("settings.json", "trading.sqlite3", "signal_trace.sqlite3", "session_prices.json",
                     "order_journal.jsonl", "order_history.csv", "daily_stats.json", "execution.lock",
                     "market-worker.lock", "my-own.bak", "settings.before-va-user-notes.bak"):
        path = root / filename
        untouched[path] = f"unchanged {filename}".encode()
        path.write_bytes(untouched[path])
    for day in range(1, 15):
        path = root / name(day)
        path.write_text(json.dumps({"revision": day}))
        os.utime(path, (1000 + 15 - day, 1000 + 15 - day))  # mtime is not capture order.
    RuntimeBridge(root=root)
    assert not list(root.glob("settings.before-va-2026*.bak"))
    folder = root / "backups"
    assert sorted(path.name for path in folder.iterdir()) == [name(day) for day in (12, 13, 14)]
    assert all(path.read_bytes() == content for path, content in untouched.items())
    before = {path.name: path.read_bytes() for path in folder.iterdir()}
    RuntimeBridge(root=root)
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before


def test_distinct_versions_only_and_unrelated_files_inside_backups_are_preserved(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    for day in range(1, 15):
        (folder / name(day)).write_text(json.dumps({"revision": day if day < 12 else 11}))
    notes = folder / "readme.txt"
    notes.write_text("keep")
    kept = prune_settings_backups(tmp_path)
    assert [path.name for path in kept] == [name(14), name(10), name(9)]
    assert notes.read_text() == "keep"


def test_repeated_unchanged_preset_has_no_new_backup_or_settings_write(workspace):
    root, _old, _env = workspace
    target, backup = tool.apply_preset("PARTNER")
    assert backup and backup.parent == root / "backups"
    content, stamp = target.read_bytes(), target.stat().st_mtime_ns
    for _ in range(10):
        saved, duplicate = tool.apply_preset("PARTNER")
        assert saved == target and duplicate is None
    assert list((root / "backups").iterdir()) == [backup]
    assert target.read_bytes() == content and target.stat().st_mtime_ns == stamp


def test_repeated_changed_preset_keeps_only_three_versions(workspace):
    root, _old, _env = workspace
    for day in range(1, 12):
        current = config.load_settings("PARTNER")
        current.priority_total_capital = 50_000_000 + day
        config.save_settings(current, "PARTNER")
        target, backup = tool.apply_preset("PARTNER")
        assert backup and json.loads(backup.read_text(encoding="utf-8-sig"))["priority_total_capital"] == 50_000_000 + day
        assert len(list((root / "backups").iterdir())) <= 3
    assert not list(root.glob("*.bak"))


def test_settings_write_failure_keeps_the_exact_new_backup(workspace, monkeypatch):
    root, _old, _env = workspace
    original = (root / "settings.json").read_bytes()

    def fail(*args):
        raise OSError("simulated settings write failure")

    monkeypatch.setattr(config, "save_settings", fail)
    with pytest.raises(OSError, match="settings write failure"):
        tool.apply_preset("PARTNER")
    assert (root / "settings.json").read_bytes() == original
    files = list((root / "backups").iterdir())
    assert len(files) == 1 and files[0].read_bytes() == original


def test_locked_old_backup_does_not_stop_startup_or_touch_account_state(tmp_path, monkeypatch):
    folder = tmp_path / "backups"
    folder.mkdir()
    for day in range(1, 6):
        (folder / name(day)).write_text(json.dumps({"revision": day}))
    unlink = Path.unlink

    def locked(path, *args, **kwargs):
        if path.name == name(1):
            raise PermissionError("simulated locked backup")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked)
    RuntimeBridge(root=tmp_path)
    assert (folder / name(1)).exists()
    assert not (folder / name(2)).exists()
    assert len(list(folder.iterdir())) == 4


def test_backup_directory_link_cannot_move_or_delete_outside_files(tmp_path):
    root, outside = tmp_path / "account", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    source = root / name(1)
    source.write_text("local backup")
    (root / "settings.json").write_text('{"keep":true}')
    external = outside / name(1)
    external.write_text("outside")
    try:
        (root / "backups").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("OS does not allow creating symlinks")
    assert prune_settings_backups(root) == []
    assert external.read_text() == "outside" and source.read_text() == "local backup"
    with pytest.raises(OSError, match="inside the account"):
        create_settings_backup(root, name(2))


def test_backup_file_links_cannot_be_followed_or_removed(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("untouched")
    link = folder / name(1)
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("OS does not allow creating symlinks")
    for day in range(2, 7):
        (folder / name(day)).write_text(str(day))
    prune_settings_backups(tmp_path)
    assert link.is_symlink() and outside.read_text() == "untouched"


def test_protected_backup_is_preserved_even_with_wrong_future_machine_dates(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    for day in range(1, 6):
        (folder / name(day)).write_text(str(day))
    protected = folder / name(1)
    kept = prune_settings_backups(tmp_path, protected=protected)
    assert protected in kept and protected.read_text() == "1" and len(kept) == 3


def test_junction_backup_directory_is_skipped_without_requiring_os_symlink_permission(tmp_path, monkeypatch):
    folder = tmp_path / "backups"
    folder.mkdir()
    (folder / name(1)).write_text("keep inside junction")
    source = tmp_path / name(2)
    source.write_text("keep local")
    monkeypatch.setattr(Path, "is_junction", lambda path: path == folder, raising=False)
    assert prune_settings_backups(tmp_path) == []
    assert source.read_text() == "keep local" and (folder / name(1)).read_text() == "keep inside junction"
    with pytest.raises(OSError, match="inside the account"):
        create_settings_backup(tmp_path, name(3))


def test_same_second_versions_are_ordered_by_original_settings_change_time(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    # UUID ordering is deliberately opposite to settings modification order.
    for revision in range(1, 7):
        path = folder / f"settings.before-va-20261016-120000-{10-revision:08x}.bak"
        path.write_text(str(revision))
        os.utime(path, ns=(revision * 1_000_000_000, revision * 1_000_000_000))
    kept = prune_settings_backups(tmp_path)
    assert [path.read_text() for path in kept] == ["6", "5", "4"]
