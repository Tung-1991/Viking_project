"""Production Viking capability checks; all brokers/transports are local fakes."""
from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import time

import pytest

from viking_v2 import config
from viking_v2.connections.dnse.client import DNSEClient
from viking_v2.connections.dnse.paper import PaperBroker
from viking_v2.connections.telegram import SignalTelegramService
from viking_v2.models import OrderIntent, RuntimeConfig
from viking_v2.storage import JSONLineJournal
from viking_v2.trading.execution import ExecutionService
from viking_v2.trading.market import VN_TZ
from viking_v2.trading.orders import OrderQueue


def test_viking_preset_only_overrides_the_requested_entry_pair_and_time():
    from support.tools.apply_va_preset import PRESET_PATH
    legacy = PRESET_PATH.with_name("VA_4_MA_50M.json")
    expected = json.loads(legacy.read_text(encoding="utf-8-sig"))
    expected["rule_parameters"].update(buy_ema_fast=3, buy_ema_slow=6, buy_window_start="14:00")
    assert PRESET_PATH.name == "VIKING.json"
    assert json.loads(PRESET_PATH.read_text(encoding="utf-8-sig")) == expected


def test_new_viking_workspace_starts_with_the_launcher_preset(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ACCOUNTS_ROOT", tmp_path / "accounts")
    settings = config.load_settings("NEW_VIKING")
    assert settings.paper_mode is True
    assert settings.watchlist == ["MSN", "VIX", "VPB", "IDC", "HCM", "CTS", "QCG"]
    assert settings.priority_total_capital == 60_000_000
    assert settings.priority_allocations["IDC"]["limit_vnd"] == 17_000_000
    assert settings.rule_parameters["max_positions"] == 4
    assert (settings.rule_parameters["buy_ema_fast"], settings.rule_parameters["buy_ema_slow"]) == (3, 6)
    assert settings.rule_parameters["buy_window_start"] == "14:00"
    assert settings.rule_parameters["buy_ema_va_lookback_enabled"] is True
    assert settings.rule_parameters["buy_ema_cross_sessions"] == 2
    assert settings.rule_parameters["dynamic_policy"] == "ALERT"
    assert settings.rule_parameters["take_profit_pct"] == 9
    assert settings.rule_parameters["take_profit_sell_pct"] == 35
    assert settings.rule_parameters["indicator_exit_policy"] == "AUTO"
    assert settings.rule_parameters["sell_signal_use_rsi"] is False
    assert {"NORMAL", "IND_EXIT", "TP"} == set(settings.bot_em_modes)
    before = (config.account_root("NEW_VIKING") / "settings.json").read_bytes()
    assert config.load_settings("NEW_VIKING").to_dict() == settings.to_dict()
    assert (config.account_root("NEW_VIKING") / "settings.json").read_bytes() == before


def test_viking_keeps_existing_workspace_preferences(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ACCOUNTS_ROOT", tmp_path / "accounts")
    settings = config.AppSettings(watchlist=["FPT"])
    settings.rule_parameters.update(buy_ema_fast=5, buy_ema_slow=10)
    path = config.save_settings(settings, "EXISTING")
    before = path.read_bytes()
    loaded = config.load_settings("EXISTING")
    assert loaded.watchlist == ["FPT"]
    assert loaded.rule_parameters["buy_ema_fast"] == 5
    assert path.read_bytes() == before


def test_invalid_initial_preset_does_not_create_a_default_workspace(tmp_path, monkeypatch):
    from support.tools import apply_va_preset
    monkeypatch.setattr(config, "ACCOUNTS_ROOT", tmp_path / "accounts")
    preset = tmp_path / "invalid.json"
    preset.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(apply_va_preset, "PRESET_PATH", preset)
    with pytest.raises(ValueError, match="Preset"):
        config.load_settings("INVALID")
    assert not (config.account_root("INVALID") / "settings.json").exists()


def test_viking_cannot_restore_live_mode_or_ui_bypass_from_old_settings():
    assert config.VIKING_MODE is True
    settings = config.AppSettings(paper_mode=False)
    rules = deepcopy(settings.rule_parameters)
    assert settings.normalize().paper_mode is True
    assert settings.rule_parameters == rules
    raw = {"watchlist": ["MSN"], "paper_mode": False,
           "ema_cross_overrides": {"REAL|MSN": "old-bypass"}}
    runtime = RuntimeConfig.from_dict(raw)
    assert runtime.paper_mode is True and not runtime.ema_cross_overrides
    runtime.paper_mode = False
    assert runtime.to_dict()["paper_mode"] is True


def test_viking_market_data_uses_keys_without_an_account_or_otp(monkeypatch):
    client = DNSEClient(api_key="test", api_secret="test", account_no="")
    calls = []

    class Response:
        status_code = 200
        headers = {}

        @staticmethod
        def json():
            return {"workingDates": ["2026-11-11"]}

    def request(method, url, **kwargs):
        calls.append((method, url, kwargs["headers"]))
        return Response()

    monkeypatch.setattr(client.session, "request", request)
    assert client.get_working_dates() == ["2026-11-11"]
    method, url, headers = calls.pop()
    assert method == "GET" and url.endswith("/market/working-dates")
    assert headers["X-API-Key"] == "test" and "trading-token" not in headers


def test_viking_daemon_stops_when_ui_closes_its_input_pipe(tmp_path):
    code = textwrap.dedent("""
        import os, socket, sys
        from pathlib import Path
        import dotenv
        dotenv.load_dotenv = lambda *args, **kwargs: False
        for key in list(os.environ):
            if key.startswith(('DNSE_', 'TELE_', 'TELEGRAM_')):
                os.environ.pop(key)
        def blocked(*args, **kwargs):
            raise AssertionError('Unexpected network')
        socket.socket.connect = socket.socket.connect_ex = socket.create_connection = blocked
        from viking_v2 import config
        from viking_v2.services.daemon import run
        config.RUNTIME_ROOT = Path(sys.argv[1])
        config.ACCOUNTS_ROOT = config.RUNTIME_ROOT / 'accounts'
        raise SystemExit(run('PAPER', parent_pipe=True))
    """)
    child = subprocess.Popen([sys.executable, "-X", "utf8", "-c", code, str(tmp_path)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    status = tmp_path / "accounts" / "PAPER" / "state" / "runtime_status.json"
    try:
        deadline = time.monotonic() + 10
        while not status.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert status.exists() and json.loads(status.read_text(encoding="utf-8"))["daemon_status"] == "RUNNING"
        child.stdin.close()
        assert child.wait(timeout=10) == 0, child.stdout.read().decode("utf-8", errors="replace")
        assert json.loads(status.read_text(encoding="utf-8"))["daemon_status"] == "STOPPED"
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        child.stdin.close()
        child.stdout.close()


def test_desktop_worker_sends_after_window_closes_and_stops_when_bot_is_off(tmp_path):
    from viking_v2.services.signal_tracking import DIGEST_SECONDS, SignalTrackingStore

    root = tmp_path / "accounts" / "PAPER"
    store = SignalTrackingStore(root)
    store.set_enabled(True)
    env_path = tmp_path / ".env"
    env_path.write_text("TELE_BOT_KEY=offline-original\n", encoding="utf-8")
    script = textwrap.dedent("""
        import os, socket, sys
        from pathlib import Path
        from types import SimpleNamespace
        import dotenv
        dotenv.load_dotenv = lambda *args, **kwargs: False
        for key in list(os.environ):
            if key.startswith(('DNSE_', 'TELE_', 'TELEGRAM_')):
                os.environ.pop(key)
        def blocked(*args, **kwargs):
            raise AssertionError('Unexpected network')
        socket.socket.connect = socket.socket.connect_ex = socket.create_connection = blocked
        from viking_v2 import config
        from viking_v2.services import signal_tracking
        from viking_v2.services.daemon import run
        signal_tracking.time = SimpleNamespace(time=lambda: float(sys.argv[2]))
        config.RUNTIME_ROOT = Path(sys.argv[1])
        config.ACCOUNTS_ROOT = config.RUNTIME_ROOT / 'accounts'
        config.ENV_PATH = config.RUNTIME_ROOT / '.env'
        os.environ['TELE_BOT_KEY'] = 'offline-original'
        settings = config.load_settings('PAPER')
        settings.telegram_enabled = True
        settings.telegram_chat_id = 'offline'
        config.save_settings(settings, 'PAPER')
        class FakeTelegram:
            def __init__(self, token):
                self.token = token
                self.session = self
            def close(self):
                pass
            def send_message(self, chat, message):
                assert chat == 'offline'
                assert 'TÍN HIỆU THAM CHIẾU' in message
                (config.RUNTIME_ROOT / 'sent.txt').write_text(self.token, encoding='utf-8')
                return {'message_id': 17}
        signal_tracking.TelegramClient = FakeTelegram
        raise SystemExit(run('PAPER', parent_pipe=True, desktop_managed=True))
    """)
    now = datetime(2026, 11, 11, 14, 30, tzinfo=VN_TZ).timestamp()
    child = subprocess.Popen([sys.executable, "-X", "utf8", "-c", script, str(tmp_path), str(now)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    status = root / "state" / "runtime_status.json"
    try:
        deadline = time.monotonic() + 10
        while not status.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert status.exists() and child.poll() is None
        child.stdin.close()
        replacement = env_path.with_suffix(".tmp")
        replacement.write_text("TELE_BOT_KEY=offline-reloaded\n", encoding="utf-8")
        replacement.replace(env_path)
        # Wait for the worker to initialize the updated connection after the
        # detached state, then create a fresh reference signal in its outbox.
        time.sleep(2)
        assert child.poll() is None
        entry_at = now - DIGEST_SECONDS
        with store.database:
            state = store.read()
            row = {"id": "OFFLINE-BUY", "symbol": "VPB", "entry_at": entry_at, "entry_price": 10.0,
                   "last_price": 10.0, "observed_at": now, "status": "NEW", "revision": 1, "buy_valid": True}
            state["signals"][row["id"]] = row
            store.enqueue(state, row, "BUY", "OFFLINE", entry_at)
            store.store.write(state)
        deadline = time.monotonic() + 10
        while not any(item.get("sent_at") for item in store.read()["outbox"].values()):
            assert child.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        assert (tmp_path / "sent.txt").read_text(encoding="utf-8") == "offline-reloaded"
        store.set_enabled(False)
        assert child.wait(timeout=10) == 0, child.stdout.read().decode("utf-8", errors="replace")
        assert json.loads(status.read_text(encoding="utf-8"))["daemon_status"] == "STOPPED"
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        child.stdin.close()
        child.stdout.close()


@pytest.mark.parametrize("operation", ["place", "replace", "cancel"])
def test_viking_rejects_live_operations_even_with_a_valid_token(monkeypatch, operation):
    client = DNSEClient(api_key="test", api_secret="test", account_no="test")
    client.trading_token = "local-token"
    client.trading_token_expires_at = 10**12
    monkeypatch.setattr(client, "has_trading_token", lambda: True)
    def forbidden(*args, **kwargs):
        raise AssertionError("Viking must reject before any broker I/O")
    monkeypatch.setattr(client, "_request", forbidden)
    monkeypatch.setattr(client, "get_order_detail", forbidden)
    monkeypatch.setattr(client, "cash_package", forbidden)
    intent = OrderIntent.create("MSN", "BUY", 100, "LO", limit_price=70, execution_mode="REAL")
    result = (client.place_order(intent) if operation == "place" else
              client.replace_order("old", price=70, quantity=100) if operation == "replace" else
              client.cancel_order("old"))
    assert not result.ok and result.error == config.REAL_DISABLED
    assert not intent.details.get("broker_post_attempted")


@pytest.mark.parametrize("method,path", [("POST", "/accounts/test/orders"),
    ("PUT", "/accounts/test/orders/old"), ("DELETE", "/accounts/test/orders/old"),
    ("POST", "/registration/send-email-otp"), ("POST", "/registration/trading-token")])
def test_viking_transport_rejects_mutation_before_network(monkeypatch, method, path):
    client = DNSEClient(api_key="test", api_secret="test", account_no="test")
    def forbidden(*args, **kwargs):
        raise AssertionError("No broker network request is allowed")
    monkeypatch.setattr(client.session, "request", forbidden)
    assert client._request(method, path) == (False, None, 403, config.REAL_DISABLED)


def test_viking_execution_rejects_new_and_restored_live_orders(tmp_path):
    class ForbiddenBroker:
        def __getattr__(self, name):
            raise AssertionError("Live broker accessed: " + name)
    paper = PaperBroker(tmp_path / "paper.json", initial_balance=100_000_000)
    queue = OrderQueue(tmp_path / "orders.json")
    engine = ExecutionService(ForbiddenBroker(), paper, queue, JSONLineJournal(tmp_path / "journal.jsonl"))
    intent = OrderIntent.create("MSN", "BUY", 100, "LO", limit_price=70, execution_mode="REAL")
    assert engine.submit(intent).status == "REJECTED"
    restored = OrderIntent.create("MSN", "SELL", 100, "LO", limit_price=70, execution_mode="REAL")
    queue.add(restored)
    assert engine.process_due(phase="OPEN", execution_mode="REAL") == []
    assert engine.reconcile_working("REAL") == []
    assert engine.account_snapshot("REAL", force=True) == ({}, [], [])
    assert engine.reconcile_external_sells([], []) == []
    assert engine.account_snapshot("PAPER")[0] == paper.get_balance()


def test_viking_brand_preserves_message_lines_and_progress_receipts():
    class Transport:
        def __init__(self): self.sent, self.edited = [], []
        def send_message(self, chat, text): self.sent.append(text); return {"message_id": 7}
        def edit_message(self, chat, message, text): self.edited.append(text); return {"message_id": message}
    transport = Transport()
    service = SignalTelegramService(transport, chat_id="local")
    original = "MSN PAPER · TÍN HIỆU BUY\nGiá 70.000đ"
    assert service._send(original)
    assert len(transport.sent[0].splitlines()) == len(original.splitlines())
    assert transport.sent[0].startswith("VIKING · MÔ PHỎNG | ")
    receipt = {}
    assert service._send_progress(original, message_id=7, new_message=False, receipt=receipt)
    assert receipt["message_id"] == 7
    assert transport.edited[0].endswith(original)
    assert service._viking_text(transport.edited[0]) == transport.edited[0]


def test_inherited_dashboard_remains_paper_only_and_rule_is_inaccessible(tmp_path):
    root = Path(__file__).resolve().parents[3]
    script = textwrap.dedent('''
        import os, socket, subprocess, tempfile
        from pathlib import Path
        import dotenv
        dotenv.load_dotenv = lambda *a, **k: False
        for key in list(os.environ):
            if key.startswith(('DNSE_', 'TELE_', 'TELEGRAM_')): os.environ.pop(key)
        def forbidden(*a, **k): raise AssertionError('Unexpected network/service')
        socket.socket.connect = socket.socket.connect_ex = socket.create_connection = forbidden
        import customtkinter as ctk
        subprocess.Popen = forbidden
        ctk.set_appearance_mode('Light')
        from viking_v2 import config
        config.RUNTIME_ROOT = Path(os.environ['VIKING_UI_TMP'])
        config.ACCOUNTS_ROOT = config.RUNTIME_ROOT / 'accounts'
        from viking_v2.dashboard.window import TradingDashboard as VikingApp
        for method in ('_start_services','_poll_runtime','_process_orders','_refresh_snapshots'):
            setattr(VikingApp, method, lambda self: None)
        app = VikingApp(account_id='PAPER')
        try:
            app.update_idletasks()
            assert app.title().startswith('VIKING')
            assert app.mode.get() == 'PAPER'
            assert set(app.trees) == {'PAPER'}
            assert not getattr(app, 'rule_button', None)
            assert not app.preview_ema_override.winfo_manager()
            assert app._rule_preload_after is None
            app._rule_settings(); app._preload_rule_settings()
            assert app._rule_settings_popup is None
            assert app.cget('fg_color') == '#F4F7FB'
            assert app.tp.get() == '9%'
            assert '9%' in app.lbl_tp_title.cget('text')
            assert app.lbl_price.cget('text') == 'Chờ giá DNSE'
            def luminance(color):
                values = [int(color[i:i+2], 16) / 255 for i in (1, 3, 5)]
                channels = [v / 12.92 if v <= 0.04045 else ((v + .055) / 1.055) ** 2.4 for v in values]
                return sum(v * w for v, w in zip(channels, (.2126, .7152, .0722)))
            def readable(selector):
                for button in selector._buttons_dict.values():
                    fg, bg = (luminance(button.cget(key)) for key in ('text_color', 'fg_color'))
                    assert (max(fg, bg) + .05) / (min(fg, bg) + .05) >= 4.5
                    assert button.cget('state') == 'normal'
            foreground = app.execute_button.cget('text_color')
            background = app.execute_button.cget('fg_color')
            fg, bg = luminance(foreground), luminance(background)
            assert (max(fg, bg) + .05) / (min(fg, bg) + .05) >= 4.5
            assert app.order_type_menu.cget('text_color_disabled') == '#475569'
            for name in ('LỆNH', 'HỆ THỐNG', 'TỔNG QUAN'):
                app.preview_tab_selector._buttons_dict[name].invoke()
                assert app._preview_active_tab == name
                readable(app.preview_tab_selector)
            for name in ('Manual', 'Bot', 'PREVIEW'):
                app.info_tab_selector._buttons_dict[name].invoke()
                assert app.log_tabview.get() == name
                readable(app.info_tab_selector)
            from viking_v2.connections.window import ConnectionPopup
            popup = ConnectionPopup(app, app.settings, 'PAPER', app.real, lambda: None)
            app.update_idletasks()
            assert not popup.otp_card.winfo_manager()
            popup._close()
            print('VIKING_UI_OK')
        finally:
            app.close()
    ''')
    result = subprocess.run([sys.executable, "-c", script], cwd=root,
        env={**os.environ, "VIKING_UI_TMP": str(tmp_path), "PYTHONIOENCODING": "utf-8"},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "VIKING_UI_OK" in result.stdout
