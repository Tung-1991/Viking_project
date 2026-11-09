"""Bound settings backups without touching account ledgers or market state."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil


SETTINGS_BACKUP_KEEP = 3
_BACKUP_NAME = re.compile(r"settings\.before-va-\d{8}-\d{6}-[0-9a-f]{8}\.bak")


def _linked(path: Path) -> bool:
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _backup_directory(root: Path) -> Path:
    folder = root / "backups"
    if _linked(folder) or folder.resolve() != root / "backups":
        raise OSError("Settings backups must stay inside the account directory")
    return folder


def _backups(folder: Path) -> list[Path]:
    return [path for path in folder.iterdir() if _BACKUP_NAME.fullmatch(path.name)
            and path.is_file() and not _linked(path) and path.resolve().parent == folder]


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(64 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _capture_order(path: Path) -> tuple:
    return path.name[:34], path.stat().st_mtime_ns, path.name


def prune_settings_backups(root: str | Path, *, keep: int = SETTINGS_BACKUP_KEEP,
                           protected: Path | None = None) -> list[Path]:
    """Migrate owned flat backups; keep at most three distinct recent versions.

    Only exact preset-generated file names are eligible. No recursive deletes,
    no symlink traversal, and a locked file cannot prevent application startup.
    """
    root = Path(root).resolve()
    kept: list[Path] = []
    try:
        if not root.is_dir():
            return kept
        folder = _backup_directory(root)
        legacy = _backups(root)
        if legacy:
            folder.mkdir(exist_ok=True)
        for source in legacy:
            try:
                target = folder / source.name
                if target.exists():
                    if not _linked(target) and target.is_file() and _digest(source) == _digest(target):
                        source.unlink()
                else:
                    source.rename(target)
            except OSError:
                continue
        if not folder.is_dir():
            return kept
        # copy2 preserves the old settings mtime: the backup filename records
        # the actual capture time and is the right key for retention.
        paths = sorted(_backups(folder), key=lambda path: (path == protected, _capture_order(path)), reverse=True)
        seen: set[str] = set()
        for path in paths:
            try:
                digest = _digest(path)
                if digest in seen or len(kept) >= max(1, int(keep)):
                    path.unlink()
                else:
                    kept.append(path)
                    seen.add(digest)
            except OSError:
                continue
    except OSError:
        pass
    return kept


def create_settings_backup(root: str | Path, filename: str) -> Path:
    """Publish the complete backup before the caller changes settings.json."""
    root = Path(root).resolve()
    if not _BACKUP_NAME.fullmatch(filename):
        raise ValueError("Invalid settings backup name")
    folder = _backup_directory(root)
    folder.mkdir(exist_ok=True)
    target = folder / filename
    temporary = target.with_suffix(".tmp")
    if target.exists() or temporary.exists() or _linked(target) or _linked(temporary):
        raise OSError("Settings backup target already exists")
    try:
        shutil.copy2(root / "settings.json", temporary)
        with temporary.open("r+b") as handle:
            os.fsync(handle.fileno())
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target
