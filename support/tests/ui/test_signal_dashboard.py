"""Native signal UI, with all network/services forbidden."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap


SIGNAL_PROBE = textwrap.dedent('''
    import os, socket, subprocess, tempfile, time
    from pathlib import Path
    from types import SimpleNamespace
    import dotenv
    dotenv.load_dotenv = lambda *a, **k: False
    for key in list(os.environ):
        if key.startswith(('DNSE_', 'TELE_', 'TELEGRAM_')): os.environ.pop(key)
    def forbidden(*a, **k): raise AssertionError('Unexpected network/service/order')
    socket.socket.connect = socket.socket.connect_ex = socket.create_connection = forbidden
    subprocess.Popen = forbidden
    import customtkinter as ctk
    from viking_v2 import config
    from viking_v2.rules.state import RuleStateStore
    from viking_v2.services.signal_tracking import SignalEngine
    from support.tests.signals.test_signal_tracking import step
    from datetime import datetime
    from viking_v2.trading.market import VN_TZ
    ctk.set_appearance_mode('Light')
    with tempfile.TemporaryDirectory(prefix='viking-signal-ui-') as directory:
        config.RUNTIME_ROOT = Path(directory)
        config.ACCOUNTS_ROOT = config.RUNTIME_ROOT / 'accounts'
        config.ENV_PATH = config.RUNTIME_ROOT / '.env'
        from viking_v2.dashboard.window import VikingApp
        app = VikingApp(account_id='PAPER', start_services=False)
        try:
            app.update_idletasks()
            assert app.title().startswith('VIKING')
            for attr in ('paper', 'execution', 'queue', 'strategy_planner', 'execute_button', 'rule_button', 'quantity'):
                assert not hasattr(app, attr), attr
            app.signal_store.set_enabled(True)
            settings = config.AppSettings.from_dict({'signal_mode':'REALTIME', 'bot_em_modes':['TP','IND_EXIT'],
                'rule_parameters': {'buy_window_enabled':False, 'buy_confirmation_enabled':False,
                    'buy_signal_require_ema_cross':False, 'buy_signal_use_rsi':False,
                    'sell_signal_use_rsi':False, 'whipsaw_enabled':False}})
            desk = SimpleNamespace(settings=settings, store=app.signal_store,
                engine=SignalEngine(app.signal_store, RuleStateStore(app.bridge.root / 'signal_rules.json')),
                now=datetime(2026,11,11,14,5,tzinfo=VN_TZ).timestamp())
            for symbol in ('VPB','MSN','VIX','IDC'): step(desk, symbol=symbol)
            app._render_signals()
            keys = app.signal_tree.get_children()
            assert len(keys) == 4
            app.signal_tree.selection_set(keys[:2])
            app._transition('FOLLOW')
            assert sum(row['status']=='FOLLOWING' for row in app.signal_store.records()) == 2
            app._transition('PAUSE')
            assert sum(row['status']=='PAUSED' for row in app.signal_store.records()) == 2
            app._transition('FOLLOW')
            app._transition('EXIT')
            assert sum(row['status']=='CLOSED' for row in app.signal_store.records()) == 2
            app.filter.set('Đã EXIT'); app._render_signals()
            assert len(app.signal_tree.get_children()) == 2
            app.filter.set('Tất cả'); app._render_signals()
            assert [app.menu.entrycget(i,'label') for i in range(app.menu.index('end')+1)] == [
                'THEO DÕI / TIẾP TỤC','TẠM NGỪNG BÁO','EXIT — KẾT THÚC']
            app._open_connections(); app.update_idletasks()
            assert app._connection_window.winfo_exists()
            app._connection_window.destroy()
            assert not (app.bridge.root / 'pending_orders.json').exists()
            assert not (app.bridge.root / 'paper_state.json').exists()
            if os.getenv('VIKING_UI_IMAGE'):
                app.update(); time.sleep(.2); app.update()
                from PIL import ImageGrab
                import ctypes
                handle = ctypes.windll.user32.GetParent(app.winfo_id())
                ImageGrab.grab(window=handle).save(os.environ['VIKING_UI_IMAGE'])
            print('VIKING_SIGNAL_UI_OK')
        finally:
            app.close()
''')


def test_signal_dashboard_controls_and_no_order_paths():
    root = Path(__file__).resolve().parents[3]
    result = subprocess.run([sys.executable, "-c", SIGNAL_PROBE], cwd=root,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"}, capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "VIKING_SIGNAL_UI_OK" in result.stdout
