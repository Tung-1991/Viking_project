from __future__ import annotations

from pathlib import Path
from collections import deque
import codecs
import json
import logging
import os
import queue
import re
import shutil
import sys
import threading
import traceback
from copy import copy
from datetime import datetime, timedelta
import time
from typing import Any

from ..config import account_root
from ..models import RuntimeConfig, RuntimeStatus
from ..storage import AtomicJSONStore
from ..trading.market import VN_TZ


LOG_RETENTION_DAYS = 30
LOG_FILENAMES = {"ui.log", "daemon.log", "daemon-process.log"}


class AsyncConsoleHandler(logging.Handler):
    """Console selection/slow RDP must never hold the UI or trading thread."""

    def __init__(self, stream=None, *, capacity=256):
        super().__init__(logging.INFO)
        self._stream = stream if stream is not None else sys.stderr
        self._raw = getattr(getattr(self._stream, "buffer", None), "raw", None)
        self._encoding = ("utf-8" if type(self._raw).__name__ == "_WindowsConsoleIO"
                          else getattr(self._stream, "encoding", None) or "utf-8")
        self._messages = queue.Queue(maxsize=capacity)
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._write, name="console-log", daemon=True)
        self._worker.start()

    def emit(self, record):
        if not self._closed:
            try:
                self._messages.put_nowait(self.format(record))
            except queue.Full:
                pass  # The daily file already retains the complete record.

    def _write(self):
        while not self._stop.is_set():
            try:
                message = self._messages.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                if self._raw is not None:
                    # Bypass TextIO/BufferedWriter locks: Python shutdown must
                    # not wait on a daemon holding stderr's buffered lock.
                    data = (message + "\n").encode(self._encoding, errors="backslashreplace")
                    while data:
                        written = self._raw.write(data)
                        if not written:
                            return
                        data = data[written:]
                else:
                    self._stream.write(message + "\n")
                    self._stream.flush()
            except Exception:
                return  # Detached/closed console; file logging remains active.

    def close(self):
        self._stop.set()
        # Do not join or flush a worker blocked in Windows console output.
        super().close()


class UIHangWatchdog:
    """Record Python stacks on a missed Tk heartbeat without restarting orders."""

    def __init__(self, logger, *, timeout=15.0, clock=time.monotonic):
        self.logger, self.timeout, self.clock = logger, timeout, clock
        self._last_beat = clock()
        self._reported = False
        self._stop = threading.Event()

    def pulse(self):
        self._last_beat = self.clock()

    def check(self):
        age = self.clock() - self._last_beat
        if age >= self.timeout and not self._reported:
            self._reported = True
            names = {thread.ident: thread.name for thread in threading.enumerate()}
            stacks = []
            for ident, frame in sys._current_frames().items():
                if ident != threading.get_ident():
                    stacks.append(f"Thread {names.get(ident, ident)}:\n" + "".join(traceback.format_stack(frame, limit=30)))
            self.logger.error("UI HANG: no Tk heartbeat for %.1fs\n%s", age, "\n".join(stacks))
        elif age < self.timeout and self._reported:
            self._reported = False
            self.logger.info("UI HANG: Tk heartbeat recovered")

    def start(self):
        def watch():
            while not self._stop.wait(1.0):
                self.check()
        threading.Thread(target=watch, name="ui-watchdog", daemon=True).start()

    def close(self):
        self._stop.set()


def _log_link(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _log_days(root):
    try:
        return sorted((path for path in Path(root).iterdir() if path.is_dir() and not _log_link(path)
                       and re.fullmatch(r"\d{4}-\d{2}-\d{2}", path.name)), key=lambda path: path.name)
    except OSError:
        return []


def _move_old_log(path, root, day, *, today, retention_days):
    if not path.is_file() or path.is_symlink():
        return
    if day >= today - timedelta(days=retention_days - 1):
        folder = root / day.isoformat()
        if _log_link(folder):
            raise OSError("Log day must be a real directory")
        folder.mkdir(exist_ok=True)
        filename = path.name.split(".log", 1)[0] + ".log"
        target = folder / filename
        if target.is_symlink():
            raise OSError("Log target must be a regular file")
        with path.open("rb") as reader, target.open("ab") as writer:
            shutil.copyfileobj(reader, writer, length=1024 * 1024)
            writer.flush()
            os.fsync(writer.fileno())
    path.unlink()


def prune_log_days(root, *, today, retention_days=LOG_RETENTION_DAYS):
    cutoff = (today - timedelta(days=max(1, int(retention_days)) - 1)).isoformat()
    for folder in _log_days(root):
        try:
            datetime.strptime(folder.name, "%Y-%m-%d")
            if folder.name >= cutoff:
                continue
            for path in folder.iterdir():
                if path.name in LOG_FILENAMES and path.is_file() and not path.is_symlink():
                    path.unlink()
            folder.rmdir()
        except (OSError, ValueError):
            pass  # Concurrent cleanup or unrelated files must not stop the app.


class DailyLogHandler(logging.FileHandler):
    """Append one file per process/day; retain today and the previous 29 days."""

    def __init__(self, path, *, retention_days=LOG_RETENTION_DAYS, now=None):
        self.root, self.filename = Path(path).parent, Path(path).name
        self.retention_days = max(1, int(retention_days))
        self._now = now or (lambda: datetime.now(VN_TZ))
        self._day = self._now().date()
        self.root.mkdir(parents=True, exist_ok=True)
        prune_log_days(self.root, today=self._day, retention_days=self.retention_days)
        old = self.root / self.filename
        if old.is_file() and not old.is_symlink():
            try:
                _move_old_log(old, self.root, datetime.fromtimestamp(old.stat().st_mtime, VN_TZ).date(),
                              today=self._day, retention_days=self.retention_days)
            except OSError:
                pass  # An old process can hold the flat file open on Windows.
        folder = self.root / self._day.isoformat()
        if _log_link(folder):
            raise OSError("Log day must be a real directory")
        folder.mkdir(exist_ok=True)
        super().__init__(folder / self.filename, encoding="utf-8")

    def emit(self, record):
        try:
            today = self._now().date()
            if today != self._day:
                folder = self.root / today.isoformat()
                if _log_link(folder):
                    raise OSError("Log day must be a real directory")
                folder.mkdir(exist_ok=True)
                self.stream.flush()
                self.stream.close()
                self.baseFilename = os.fspath((folder / self.filename).absolute())
                self.stream = self._open()
                self._day = today
                prune_log_days(self.root, today=today, retention_days=self.retention_days)
            super().emit(record)
        except Exception:
            self.handleError(record)


class CompactLogFormatter(logging.Formatter):
    def __init__(self):
        super().__init__("[%(asctime)s] [%(levelname)s] %(ui_context)s%(message)s", "%Y-%m-%d %H:%M:%S")

    def format(self, record):
        record = copy(record)
        target = getattr(record, "ui_target", "")
        record.ui_context = f"[{target.upper()}] " if target in {"manual", "bot"} else ""
        return super().format(record)


def capture_process_output(process, path, *, retention_days=LOG_RETENTION_DAYS, now=None):
    """Drain child output in bounded chunks into its daily diagnostic file."""
    def drain():
        handler = DailyLogHandler(path, retention_days=retention_days, now=now)
        handler.setFormatter(logging.Formatter("%(message)s"))
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            for raw in iter(lambda: process.stdout.readline(65536), b""):
                message = decoder.decode(raw).rstrip("\r\n")
                handler.handle(logging.LogRecord("daemon-process", logging.INFO, "", 0, message, (), None))
            tail = decoder.decode(b"", final=True)
            if tail:
                handler.handle(logging.LogRecord("daemon-process", logging.INFO, "", 0, tail, (), None))
        finally:
            process.stdout.close()
            handler.close()
    worker = threading.Thread(target=drain, daemon=True, name="daemon-output")
    worker.start()
    return worker


class RuntimeBridge:
    def __init__(self, account_id: str | None = None, root: str | Path | None = None,
                 *, organize: bool | None = None):
        self.root = Path(root) if root is not None else account_root(account_id)
        from .account_layout import layout_ready, organize_account
        should_organize = root is None if organize is None else organize
        self.organized = organize_account(self.root) if should_organize else layout_ready(self.root)
        from .maintenance import prune_settings_backups
        if organize is not False:
            prune_settings_backups(self.root)
        self.config_store = AtomicJSONStore(self.file("runtime_config.json"), default={})
        self.status_store = AtomicJSONStore(
            self.file("runtime_status.json"), default=RuntimeStatus.empty().to_dict
        )
        self.volume_scan_request_store = AtomicJSONStore(self.root / "signal_volume_request.json", default={})

    def file(self, name: str) -> Path:
        from .account_layout import account_file
        return account_file(self.root, name, organized=self.organized)

    @property
    def pending_orders_path(self) -> Path:
        return self.root / "pending_orders.json"

    @property
    def paper_state_path(self) -> Path:
        return self.root / "paper_state.json"

    @property
    def trade_state_path(self) -> Path:
        return self.root / "trade_state.json"

    @property
    def rule_state_path(self) -> Path:
        return self.root / "rule_state.json"

    @property
    def market_cache_path(self) -> Path:
        return self.file("market_bars.json")

    @property
    def journal_path(self) -> Path:
        return self.file("order_journal.jsonl")

    @property
    def signal_log_path(self) -> Path:
        return self.file("signal_log.csv")

    @property
    def history_csv_path(self) -> Path:
        return self.file("order_history.csv")

    @property
    def daily_stats_path(self) -> Path:
        return self.file("daily_stats.json")

    @property
    def log_dir(self) -> Path:
        return self.root / "logs"

    def read_config(self) -> RuntimeConfig:
        return RuntimeConfig.from_dict(self.config_store.read())

    def write_config(self, config: RuntimeConfig) -> None:
        config.updated_at = time.time()
        self.config_store.write(config.to_dict())

    def disarm(self, watchlist: list[str] | None = None, paper_mode: bool | None = None) -> RuntimeConfig:
        current = self.read_config()
        value = RuntimeConfig(
            watchlist=list(current.watchlist if watchlist is None else watchlist),
            paper_mode=current.paper_mode if paper_mode is None else bool(paper_mode),
            bot_enabled=False,
        )
        self.write_config(value)
        return value

    def read_status(self) -> dict[str, Any]:
        value = self.status_store.read()
        return value if isinstance(value, dict) else RuntimeStatus.empty().to_dict()

    def write_status(self, status: RuntimeStatus) -> None:
        self.status_store.write(status.to_dict())

    def read_volume_scan_request(self) -> int:
        record = self.volume_scan_request_store.read()
        value = record.get("id") if isinstance(record, dict) else None
        return value if type(value) is int and value > 0 else 0

    def request_volume_scan(self) -> int:
        request = max(time.time_ns(), self.read_volume_scan_request() + 1)
        self.volume_scan_request_store.write({"id": request})
        return request


class JsonLineFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "process": record.processName,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        target = getattr(record, "ui_target", None)
        if target in {"manual", "bot"}:
            payload["ui_target"] = target
        return json.dumps(payload, ensure_ascii=False)


def _ui_text_tail(path, limit):
    entries: deque[dict[str, str]] = deque(maxlen=min(limit, 2000))
    header = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] \[[A-Z]+\] (?:\[(MANUAL|BOT)\] )?(.*)$")
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            offset = max(0, size - 1_048_576)
            stream.seek(offset)
            if offset:
                stream.readline()
            current = None
            for raw in stream:
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                match = header.match(line)
                if match:
                    stamp, target, message = match.groups()
                    current = None
                    if target:
                        try:
                            datetime.fromisoformat(stamp)
                        except ValueError:
                            continue
                        current = dict(ts=stamp.replace(" ", "T"), target=target.lower(), message=message[:4000])
                        entries.append(current)
                elif current is not None:
                    current["message"] = (current["message"] + "\n" + line)[:4000]
    except OSError:
        pass
    return list(entries)


def recent_ui_logs(log_dir: str | Path, *, limit: int = 400) -> list[dict[str, str]]:
    """Read at most 1 MiB per needed day; stop once the display tail is full."""
    root = Path(log_dir)
    if limit <= 0:
        return []
    limit = min(limit, 2000)
    entries = []
    for path in [*(folder / "ui.log" for folder in reversed(_log_days(root))), root / "ui.log"]:
        entries = _ui_text_tail(path, limit - len(entries)) + entries
        if len(entries) >= limit:
            break
    if entries:
        return entries
    entries = deque(maxlen=limit)
    # Read old JSON logs once during migration, and for older installations.
    try:
        rotated = sorted(root.glob("ui.jsonl.*"), key=lambda path: path.name)[-1:]
        paths = [*rotated, root / "ui.jsonl"]
        for path in paths:
            try:
                with path.open("rb") as stream:
                    size = stream.seek(0, 2)
                    offset = max(0, size - 1_048_576)
                    stream.seek(offset)
                    if offset:
                        stream.readline()  # Skip a possibly cut JSON record.
                    for raw in stream:
                        try:
                            record = json.loads(raw.decode("utf-8"))
                            if not isinstance(record, dict) or record.get("ui_target") not in {"manual", "bot"}:
                                continue
                            message, ts = record.get("message"), record.get("ts")
                            if not isinstance(message, str) or not isinstance(ts, str):
                                continue
                            datetime.fromisoformat(ts)
                            entries.append({"ts": ts, "target": record["ui_target"], "message": message[:4000]})
                        except (UnicodeError, ValueError, TypeError, RecursionError):
                            continue
            except OSError:
                continue
    except OSError:
        return []
    return list(entries)


def setup_logging(log_dir: str | Path, process_name: str, *, debug: bool = False,
                  retention_days: int = LOG_RETENTION_DAYS, now=None) -> logging.Logger:
    root = Path(log_dir)
    root.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(f"VIKING_V2.{process_name}")
    logger.setLevel(logging.DEBUG if debug else logging.INFO)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    legacy = recent_ui_logs(root) if process_name == "ui" and any(root.glob("ui.jsonl*")) else []
    text_handler = DailyLogHandler(root / f"{process_name}.log", retention_days=retention_days, now=now)
    text_handler.setLevel(logging.DEBUG if debug else logging.INFO)
    text_handler.setFormatter(CompactLogFormatter())
    # Preserve the last UI messages before removing duplicate/date-suffixed logs.
    if legacy and not _ui_text_tail(Path(text_handler.baseFilename), 1):
        for item in legacy:
            record = logging.LogRecord(logger.name, logging.INFO, "", 0, item["message"], (), None)
            record.created = datetime.fromisoformat(item["ts"]).timestamp()
            record.ui_target = item["target"]
            text_handler.handle(record)
    if process_name in {"ui", "daemon"}:
        retired = re.compile(rf"{process_name}\.(?:jsonl(?:\.\d{{4}}-\d{{2}}-\d{{2}})?|log\.\d{{4}}-\d{{2}}-\d{{2}})$")
        for path in root.iterdir():
            if retired.fullmatch(path.name) and path.is_file() and not path.is_symlink():
                try:
                    if ".log." in path.name:
                        day = datetime.strptime(path.name.rsplit(".", 1)[-1], "%Y-%m-%d").date()
                        _move_old_log(path, root, day, today=text_handler._now().date(), retention_days=text_handler.retention_days)
                    else:
                        path.unlink()
                except (OSError, ValueError):
                    pass  # An old running Windows process can still hold its file.
    logger.addHandler(text_handler)
    if process_name != "daemon" or os.getenv("MONEY_HUNTER_DAEMON_CAPTURED") != "1":
        console = AsyncConsoleHandler()
        console.setLevel(logging.INFO)
        console.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(console)
    logger.propagate = False
    return logger
