"""Related regression cases; fixtures and assertions are preserved."""
from io import BytesIO
from datetime import datetime, timedelta
import json
import logging
from types import SimpleNamespace
import pytest
from viking_v2.services.runtime import DailyLogHandler, capture_process_output, recent_ui_logs, setup_logging
from viking_v2.trading.market import VN_TZ
import customtkinter as ctk
from viking_v2.dashboard.tables import DashboardTablesMixin
from viking_v2.services.runtime import JsonLineFormatter


def test_blocked_console_does_not_block_file_logs_or_logger_close(tmp_path, monkeypatch):
    import threading
    from viking_v2.services.runtime import AsyncConsoleHandler

    entered, release, finished = (threading.Event() for _ in range(3))

    class BlockedConsole:
        def write(self, text):
            entered.set()
            assert release.wait(5)

        def flush(self):
            pass

    monkeypatch.setattr("sys.stderr", BlockedConsole())
    logger = setup_logging(tmp_path, "ui", now=lambda: CLOCK)
    console = next(handler for handler in logger.handlers if isinstance(handler, AsyncConsoleHandler))
    errors = []

    def produce():
        try:
            logger.info("first")
            assert entered.wait(2)
            # Overflow only the console copy; the complete daily log survives.
            for index in range(600):
                logger.info("record %d", index)
            close(logger)
        except BaseException as exc:
            errors.append(exc)
        finally:
            finished.set()

    producer = threading.Thread(target=produce)
    producer.start()
    try:
        assert finished.wait(3), "Console output blocked the logging caller/shutdown"
        assert not errors
        assert console._messages.qsize() <= 256
        lines = daily(tmp_path, "ui.log").read_text(encoding="utf-8").splitlines()
        assert len(lines) == 601 and lines[-1].endswith("record 599")
    finally:
        release.set()
        producer.join(timeout=3)
        close(logger)
        console._worker.join(timeout=2)
    assert not console._worker.is_alive()


def test_watchdog_records_stacks_once_per_hang_then_recovers(tmp_path):
    from viking_v2.services.runtime import UIHangWatchdog

    clock = [0.0]
    logger = setup_logging(tmp_path, "ui", now=lambda: CLOCK)
    watchdog = UIHangWatchdog(logger, clock=lambda: clock[0])
    try:
        clock[0] = 14.0
        watchdog.check()
        assert "UI HANG" not in daily(tmp_path, "ui.log").read_text(encoding="utf-8")
        # Check on the watchdog thread so the main thread stack is captured.
        import threading
        clock[0] = 15.0
        worker = threading.Thread(target=watchdog.check)
        worker.start()
        worker.join(timeout=2)
        watchdog.check()
        text = daily(tmp_path, "ui.log").read_text(encoding="utf-8")
        assert text.count("UI HANG: no Tk heartbeat") == 1
        assert "Thread MainThread:" in text and "test_watchdog_records_stacks" in text
        watchdog.pulse()
        watchdog.check()
        assert "Tk heartbeat recovered" in daily(tmp_path, "ui.log").read_text(encoding="utf-8")
        clock[0] += 15.0
        watchdog.check()
        assert daily(tmp_path, "ui.log").read_text(encoding="utf-8").count("UI HANG: no Tk heartbeat") == 2
    finally:
        watchdog.close()
        close(logger)


def test_blocked_stderr_pipe_does_not_hold_python_shutdown(tmp_path):
    import os
    import subprocess
    import sys

    # Keep stderr unread until the child exits, reproducing stalled console I/O.
    script = """
import sys, time
import dotenv
dotenv.load_dotenv = lambda *args, **kwargs: False
from viking_v2.services.runtime import setup_logging
logger = setup_logging(sys.argv[1], 'ui')
for index in range(300):
    logger.info('%d %s', index, 'x' * 8192)
time.sleep(0.1)
print('CLEAN_EXIT', flush=True)
"""
    process = subprocess.Popen([sys.executable, "-c", script, str(tmp_path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    try:
        assert process.wait(timeout=5) == 0
        stdout, _stderr = process.communicate(timeout=2)
        assert b"CLEAN_EXIT" in stdout
        assert len(next(tmp_path.glob("*/ui.log")).read_text(encoding="utf-8").splitlines()) == 300
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=3)


# compact logs
CLOCK = datetime(2026, 10, 16, 14, tzinfo=VN_TZ)


def daily(root, name, at=CLOCK):
    return root / at.date().isoformat() / name


def close(logger):
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()


@pytest.mark.parametrize("process", ["ui", "daemon"])
def test_dnse_retry_and_recovery_use_the_supplied_process_log(tmp_path, monkeypatch, process):
    from viking_v2.connections.dnse.client import DNSEClient

    monkeypatch.setenv("MONEY_HUNTER_DAEMON_CAPTURED", "1")
    logger = setup_logging(tmp_path, process, now=lambda: CLOCK)
    clock = [CLOCK.timestamp()]
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    replies = iter([(500, {"message": "Internal error FAKESECRET"}), (200, {"data": []}),
                    (500, {"message": "Internal error FAKESECRET"}), (200, {"ceilingPrice": 35})])
    def request(*_args, **_kwargs):
        status, payload = next(replies)
        return SimpleNamespace(status_code=status, headers={}, text="", json=lambda: payload)
    client = DNSEClient(api_key="FAKEKEY", api_secret="FAKESECRET", account_no="123",
                        session=SimpleNamespace(request=request), now=lambda: clock[0], log=logger)
    try:
        assert client._request("GET", "/price/ohlc", params={"symbol": "VNINDEX", "resolution": "1D"})[0]
        assert client.get_secdef("IDC") is None
        clock[0] += 31
        assert client.get_secdef("IDC")["ceilingPrice"] == 35
        text = daily(tmp_path, f"{process}.log").read_text(encoding="utf-8")
        assert "OHLC VNINDEX 1D attempt 1/4 HTTP 500" in text and "retry 1/3" in text
        assert text.count("OHLC VNINDEX 1D PHỤC HỒI") == 1
        assert text.count("SECDEF IDC HTTP 500") == 1 and text.count("SECDEF IDC PHỤC HỒI") == 1
        assert "FAKESECRET" not in text and "FAKEKEY" not in text
    finally:
        close(logger)


@pytest.mark.parametrize("process", ["ui", "daemon"])
def test_one_utf8_file_per_day_replaces_flat_rotations_and_json_duplicates(tmp_path, monkeypatch, process):
    monkeypatch.setenv("MONEY_HUNTER_DAEMON_CAPTURED", "1")
    (tmp_path / f"{process}.log.2026-10-15").write_text("old text", encoding="utf-8")
    (tmp_path / f"{process}.jsonl").write_text("{}\n", encoding="utf-8")
    (tmp_path / f"{process}.jsonl.2026-10-15").write_text("{}\n", encoding="utf-8")
    untouched = tmp_path / "user-notes.log.2026-10-15"
    untouched.write_text("keep", encoding="utf-8")
    logger = setup_logging(tmp_path, process, now=lambda: CLOCK)
    try:
        for index in range(80):
            logger.info("Giao dịch %s · Đã khớp · tiếng Việt", index,
                        extra={"ui_target": "bot"} if process == "ui" else {})
        path = daily(tmp_path, f"{process}.log")
        assert "Giao dịch 79" in path.read_text(encoding="utf-8")
        assert "Giao dịch 0 ·" in path.read_text(encoding="utf-8")
        assert sorted(p.name for p in tmp_path.iterdir()) == ["2026-10-15", "2026-10-16", untouched.name]
        assert "old text" in daily(tmp_path, f"{process}.log", CLOCK - timedelta(days=1)).read_text(encoding="utf-8")
        if process == "ui":
            assert recent_ui_logs(tmp_path)[-1]["message"].startswith("Giao dịch 79")
        else:
            assert len(logger.handlers) == 1  # Captured daemon output does not duplicate its normal logs.
    finally:
        close(logger)


def test_old_ui_json_tail_migrates_once_then_new_text_log_restores_multiline_targets(tmp_path):
    records = [{"ts": "2026-10-15T14:00:01", "message": "Lệnh cũ\nKhớp 200 CP", "ui_target": "bot"}]
    (tmp_path / "ui.jsonl.2026-10-15").write_text(json.dumps(records[0]), encoding="utf-8")
    (tmp_path / "ui.log").write_text("[2026-10-15 14:00:01] [INFO] Lệnh cũ\n", encoding="utf-8")
    # Migration uses file mtime; keep it on the same injected clock as the logger.
    import os
    os.utime(tmp_path / "ui.log", (CLOCK.timestamp(), CLOCK.timestamp()))
    logger = setup_logging(tmp_path, "ui", now=lambda: CLOCK)
    logger.info("Mua tay mới\nGiá 22,750đ", extra={"ui_target": "manual"})
    logger.info("Unclassified diagnostic, not another UI entry")
    expected = recent_ui_logs(tmp_path)
    assert [(r["target"], r["message"]) for r in expected] == [
        ("bot", "Lệnh cũ\nKhớp 200 CP"), ("manual", "Mua tay mới\nGiá 22,750đ")]
    logger = setup_logging(tmp_path, "ui", now=lambda: CLOCK)
    try:
        assert recent_ui_logs(tmp_path) == expected
        assert [p.name for p in tmp_path.iterdir()] == ["2026-10-16"]
    finally:
        close(logger)


def test_reopen_closes_old_handler_and_preserves_more_than_two_megabytes(tmp_path):
    path = tmp_path / "daemon.log"
    path.write_text("old data\n" * 300_000, encoding="utf-8")
    logger = setup_logging(tmp_path, "daemon")
    old = next(h for h in logger.handlers if isinstance(h, DailyLogHandler))
    logger = setup_logging(tmp_path, "daemon")
    try:
        assert old.stream is None
        assert not path.exists()
        path = next(tmp_path.glob("*/daemon.log"))
        assert path.stat().st_size > 2 * 1024 * 1024
        try:
            raise ValueError("REAL ERROR LAST LINE")
        except ValueError:
            logger.exception("callback failed")
        text = path.read_text(encoding="utf-8")
        assert "Traceback" in text and "REAL ERROR LAST LINE" in text
        assert text.count("old data") == 300_000
    finally:
        close(logger)


def test_raw_child_output_keeps_long_utf8_lines_without_splitting_characters(tmp_path):
    path = tmp_path / "daemon-process.log"
    stream = BytesIO(b"noise\n" * 1000 + b"x" + "đ".encode("utf-8") * 100_000 + b"\nUNCAUGHT FINAL ERROR\n")
    worker = capture_process_output(SimpleNamespace(stdout=stream), path, now=lambda: CLOCK)
    worker.join(timeout=3)
    assert not worker.is_alive() and stream.closed
    text = daily(tmp_path, path.name).read_text(encoding="utf-8")
    assert "UNCAUGHT FINAL ERROR" in text and text.count("đ") == 100_000 and "�" not in text
    assert [p.name for p in tmp_path.iterdir()] == ["2026-10-16"]


def test_daemon_launcher_captures_early_errors_without_a_second_stream_of_normal_logs(tmp_path, monkeypatch):
    import subprocess
    from viking_v2.dashboard.actions import DashboardActionsMixin

    class Process:
        stdout = BytesIO(b"EARLY STARTUP ERROR\n")
        stopped = False

        def poll(self):
            return 0 if self.stopped else None

        def terminate(self):
            self.stopped = True

        def wait(self, timeout=None):
            return 0

    calls = []
    process = Process()
    monkeypatch.setattr("viking_v2.dashboard.actions.subprocess.Popen",
                        lambda *args, **kwargs: calls.append((args, kwargs)) or process)
    view = DashboardActionsMixin()
    view.running, view.daemon_process, view.account_id = True, None, "OFFLINE"
    view.bridge = SimpleNamespace(log_dir=tmp_path)
    view._log = lambda *args: None
    view._start_daemon()
    view._daemon_output_thread.join(timeout=3)
    assert calls[0][1]["stdout"] == subprocess.PIPE
    assert calls[0][1]["env"]["MONEY_HUNTER_DAEMON_CAPTURED"] == "1"
    assert "EARLY STARTUP ERROR" in next(tmp_path.glob("*/daemon-process.log")).read_text(encoding="utf-8")
    view._stop_daemon()
    assert process.stopped and view.daemon_process is None


def test_midnight_rotates_without_restart_and_reopen_appends_same_file(tmp_path):
    clock = [CLOCK]
    logger = setup_logging(tmp_path, "ui", now=lambda: clock[0])
    try:
        logger.info("before midnight", extra={"ui_target": "bot"})
        clock[0] += timedelta(days=1)
        logger.info("after midnight", extra={"ui_target": "manual"})
        assert "before midnight" in daily(tmp_path, "ui.log").read_text(encoding="utf-8")
        assert "after midnight" in daily(tmp_path, "ui.log", clock[0]).read_text(encoding="utf-8")
        logger = setup_logging(tmp_path, "ui", now=lambda: clock[0])
        logger.info("after restart", extra={"ui_target": "bot"})
        assert [r["message"] for r in recent_ui_logs(tmp_path)] == ["before midnight", "after midnight", "after restart"]
        assert len(list(tmp_path.rglob("*.log"))) == 2
    finally:
        close(logger)


def test_30_day_retention_has_at_most_three_owned_files_per_date(tmp_path):
    for offset in range(35):
        folder = tmp_path / (CLOCK - timedelta(days=offset)).date().isoformat()
        folder.mkdir()
        for name in ("ui.log", "daemon.log", "daemon-process.log"):
            (folder / name).write_text("stored", encoding="utf-8")
    (tmp_path / "keep-notes").mkdir()
    (tmp_path / "keep-notes" / "notes.txt").write_text("keep", encoding="utf-8")
    logger = setup_logging(tmp_path, "daemon", now=lambda: CLOCK)
    try:
        dates = [p for p in tmp_path.iterdir() if p.name.startswith("2026-")]
        assert len(dates) == 30 and len(list(tmp_path.rglob("*.log"))) == 90
        assert daily(tmp_path, "daemon.log", CLOCK - timedelta(days=29)).exists()
        assert not daily(tmp_path, "daemon.log", CLOCK - timedelta(days=30)).exists()
        assert (tmp_path / "keep-notes" / "notes.txt").read_text() == "keep"
    finally:
        close(logger)


def test_a_locked_old_flat_file_does_not_prevent_new_daily_logging(tmp_path, monkeypatch):
    old = tmp_path / "daemon.log"
    old.write_text("held by older process", encoding="utf-8")
    def locked(*args, **kwargs):
        raise PermissionError("simulated old Windows handle")
    monkeypatch.setattr("viking_v2.services.runtime._move_old_log", locked)
    logger = setup_logging(tmp_path, "daemon", now=lambda: CLOCK)
    try:
        logger.info("new logger works")
        assert old.read_text() == "held by older process"
        assert "new logger works" in daily(tmp_path, "daemon.log").read_text(encoding="utf-8")
    finally:
        close(logger)


# ui log history
def event(index, target="manual", **overrides):
    return {"ts": f"2026-10-08T12:00:{index % 60:02d}", "ui_target": target,
            "message": f"event-{index}", **overrides}


def test_ui_log_formatter_preserves_tab_without_adding_it_to_daemon_records():
    record = logging.LogRecord("ui", logging.INFO, __file__, 1, "message", (), None)
    assert "ui_target" not in json.loads(JsonLineFormatter().format(record))
    record.ui_target = "bot"
    assert json.loads(JsonLineFormatter().format(record))["ui_target"] == "bot"


def test_log_tail_skips_old_unclassified_and_corrupt_records_and_keeps_order(tmp_path):
    rotated = tmp_path / "ui.jsonl.2026-10-07"
    rotated.write_text(json.dumps(event(1, "bot")) + "\n", encoding="utf-8")
    rows = [event(2), event(3, "bot"), event(4, ts="bad-date"),
            event(5, "bad-target"), event(6, message=None), {"message": "old-format"}]
    (tmp_path / "ui.jsonl").write_bytes(
        b"not-json\n\xff\n[]\n" + "\n".join(json.dumps(row) for row in rows).encode("utf-8")
    )
    result = recent_ui_logs(tmp_path)
    assert [row["message"] for row in result] == ["event-1", "event-2", "event-3"]
    assert [row["target"] for row in result] == ["bot", "manual", "bot"]
    assert [row["message"] for row in recent_ui_logs(tmp_path, limit=1)] == ["event-3"]
    assert not recent_ui_logs(tmp_path, limit=0)


def test_log_tail_is_read_bounded_and_account_local(tmp_path):
    # Oversized earlier data is deliberately not loaded into Tk on startup.
    first = json.dumps(event(0, message="x" * 1_100_000))
    (tmp_path / "ui.jsonl").write_text(first + "\n" + json.dumps(event(1)), encoding="utf-8")
    assert [row["message"] for row in recent_ui_logs(tmp_path)] == ["event-1"]
    assert not recent_ui_logs(tmp_path / "another-account")


def test_persisted_logs_return_after_logger_reopen_without_rewriting_file(tmp_path, ui_root):
    logger = setup_logging(tmp_path, "ui")
    try:
        logger.info("REAL BUY MSN · CHƯA GỬI: thiếu tiền", extra={"ui_target": "manual"})
        logger.info("PAPER SELL MSN · KHỚP HẾT · E AUTO", extra={"ui_target": "bot"})
        for handler in logger.handlers:
            handler.flush()
        log_path = next(tmp_path.glob("*/ui.log"))
        before = log_path.read_bytes()
        subject = DashboardTablesMixin()
        subject.bridge = SimpleNamespace(log_dir=tmp_path)
        subject.logger = SimpleNamespace(info=lambda *_args, **_kwargs: pytest.fail("history was logged again"))
        subject._set_log_unread = lambda *_args: pytest.fail("history marked unread")
        subject.log_manual, subject.log_bot = ctk.CTkTextbox(ui_root), ctk.CTkTextbox(ui_root)
        try:
            subject._restore_visible_logs()
            manual, bot = subject.log_manual.get("1.0", "end-1c"), subject.log_bot.get("1.0", "end-1c")
            assert "REAL BUY MSN" in manual and "PAPER SELL MSN" not in manual
            assert "PAPER SELL MSN" in bot and "REAL BUY MSN" not in bot
            subject._restore_visible_logs()
            assert manual == subject.log_manual.get("1.0", "end-1c")
            assert bot == subject.log_bot.get("1.0", "end-1c")
            assert before == log_path.read_bytes()
        finally:
            subject.log_manual.destroy()
            subject.log_bot.destroy()
    finally:
        for handler in logger.handlers:
            handler.close()
        logger.handlers.clear()
