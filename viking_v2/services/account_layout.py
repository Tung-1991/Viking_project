"""Organize account files without changing SQLite or lease paths."""
from __future__ import annotations

from contextlib import ExitStack
import json
from pathlib import Path
import time

from ..storage import AtomicJSONStore
from ..trading.durable import AccountLease
from .maintenance import _digest, _linked


LOCATIONS = {
    **dict.fromkeys(("runtime_config.json", "runtime_status.json", "daily_stats.json"), "state"),
    **dict.fromkeys(("market_bars.json", "session_prices.json", "ema_preview_prices.json"), "cache"),
    **dict.fromkeys(("order_history.csv", "order_journal.jsonl", "signal_log.csv",
                     "signal_log_state.json", "signal_log_observations.json", "signal_log_pending.json",
                     "signal_history_trash.json", "statement_fees.json", "excel_archive"), "history"),
}
MARKER = Path("state") / "layout.json"


class AccountLayoutError(RuntimeError):
    pass


def layout_ready(root: str | Path) -> bool:
    root = Path(root)
    marker = root / MARKER
    if _linked(root / "state") or _linked(marker):
        raise AccountLayoutError("state/layout.json không được nằm ngoài thư mục tài khoản.")
    if not marker.exists():
        return False
    try:
        value = json.loads(marker.read_text(encoding="utf-8-sig"))
        if not isinstance(value, dict) or value.get("version") != 1:
            raise ValueError("Unsupported account layout")
    except (OSError, ValueError) as exc:
        raise AccountLayoutError("Không đọc được state/layout.json; giữ nguyên dữ liệu tài khoản.") from exc
    return True


def account_file(root: str | Path, name: str, *, organized: bool | None = None) -> Path:
    root = Path(root)
    ready = layout_ready(root) if organized is None else organized
    folder = LOCATIONS.get(name) if ready else None
    if folder and _linked(root / folder):
        raise AccountLayoutError(f"Không đọc dữ liệu qua liên kết: {folder}")
    return root / folder / name if folder else root / name


def account_directory(path: str | Path) -> Path:
    """Find the account from a cache/history file, preserving standalone tool paths."""
    parent = Path(path).parent
    if parent.name in {"state", "cache", "history"} and layout_ready(parent.parent):
        return parent.parent
    return parent


def _plain_tree(path: Path, root: Path) -> None:
    """Validate absolute move targets and never traverse links outside the account."""
    todo = [path]
    while todo:
        item = todo.pop()
        if _linked(item) or not item.resolve().is_relative_to(root):
            raise AccountLayoutError(f"Không chuyển dữ liệu qua liên kết: {item.name}")
        if item.is_dir():
            todo.extend(item.iterdir())


def organize_account(root: str | Path) -> bool:
    """Move the old layout once, with resumable renames and rollback on file locks.

    The marker commits the whole group, so CSV and its pending/dedup/Excel files
    always switch together. SQLite and its WAL/SHM, account leases, settings and
    legacy financial JSON remain in the original account directory.
    """
    root = Path(root).resolve()
    if layout_ready(root):
        return True
    root.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + 5
    while True:
        try:
            lease = AccountLease(root, "layout.lock")
            break
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise AccountLayoutError("Đang sắp xếp dữ liệu tài khoản; thử mở lại sau.")
            time.sleep(.05)
    with ExitStack() as locks:
        locks.callback(lease.close)
        if layout_ready(root):
            return True
        try:
            for name in ("execution.lock", "market-worker.lock"):
                held = AccountLease(root, name)
                locks.callback(held.close)
        except RuntimeError:
            return False  # An old process is active: all clients keep the old paths.
        rows, duplicates, moved = [], [], []
        for folder in ("state", "cache", "history"):
            _plain_tree(root / folder, root)
        _plain_tree(root / MARKER, root)
        for name, folder in LOCATIONS.items():
            source, target = root / name, root / folder / name
            _plain_tree(source, root)
            _plain_tree(target, root)
            if source.exists() and target.exists():
                if source.is_file() and target.is_file() and _digest(source) == _digest(target):
                    duplicates.append(source)
                else:
                    raise AccountLayoutError(f"Có hai bản khác nhau của {name}; không ghi đè hoặc xóa dữ liệu.")
            elif source.exists():
                rows.append((source, target))
            elif target.exists():
                # Continue an interrupted migration; roll it back as well if needed.
                moved.append((source, target))
        try:
            for source, target in rows:
                target.parent.mkdir(parents=True, exist_ok=True)
                source.rename(target)
                moved.append((source, target))
            AtomicJSONStore(root / MARKER, default={}).write({"version": 1})
        except OSError:
            for source, target in reversed(moved):
                try:
                    if target.exists() and not source.exists():
                        target.rename(source)
                except OSError as rollback:
                    raise AccountLayoutError("Chưa hoàn tất chuyển dữ liệu; không khởi tạo trạng thái trống.") from rollback
            return False  # A locked file must not stop management with the old layout.
        for source in duplicates:
            try:
                source.unlink()
            except OSError:
                pass
        return True
