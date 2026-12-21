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
    from datetime import datetime, timedelta
    from viking_v2.rules.business import StaticRuleParameters, indicator_snapshot
    from viking_v2.trading.market import VN_TZ
    ctk.set_appearance_mode('Light')
    with tempfile.TemporaryDirectory(prefix='viking-signal-ui-') as directory:
        config.RUNTIME_ROOT = Path(directory)
        config.ACCOUNTS_ROOT = config.RUNTIME_ROOT / 'accounts'
        config.ENV_PATH = config.RUNTIME_ROOT / '.env'
        from viking_v2.dashboard.window import VikingApp
        app = VikingApp(account_id='PAPER', start_services=False)
        try:
            if os.getenv('VIKING_UI_GEOMETRY'): app.geometry(os.environ['VIKING_UI_GEOMETRY'])
            app.update_idletasks()
            assert app.title().startswith('VIKING')
            for attr in ('paper', 'execution', 'queue', 'strategy_planner', 'execute_button', 'rule_button', 'quantity'):
                assert not hasattr(app, attr), attr
            app.signal_store.set_enabled(True)
            settings = config.AppSettings.from_dict({**app.settings.to_dict(), 'signal_mode':'REALTIME', 'bot_em_modes':['TP','IND_EXIT'],
                'rule_parameters': {**app.settings.rule_parameters, 'buy_window_enabled':False, 'buy_confirmation_enabled':False,
                    'buy_signal_require_ema_cross':False, 'buy_signal_use_rsi':False,
                    'sell_signal_use_rsi':False, 'whipsaw_enabled':False}})
            desk = SimpleNamespace(settings=settings, store=app.signal_store,
                engine=SignalEngine(app.signal_store, RuleStateStore(app.bridge.root / 'signal_rules.json')),
                now=datetime(2026,11,11,14,5,tzinfo=VN_TZ).timestamp())
            for symbol, price in (('VPB',22.3),('MSN',70.5),('VIX',16.25),('IDC',40.1)):
                step(desk, symbol=symbol, price=price)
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
            assert 'preview' in app.market_tree['columns']
            assert {'preview','sl','tp','protect'}.issubset(app.signal_tree['columns'])
            app._status['signal_volume'] = {'candidates': {'FPT': 25, 'CTS': -20}}
            app._render_signals()
            assert {'FPT','CTS'}.issubset(app.market_tree.get_children())
            assert app.market_tree.set('FPT', 'volume_change') == '+25.0%'
            assert app.market_tree.set('CTS', 'volume_change') == '-20.0%'
            old_rows = app.market_tree.get_children()
            archived = next(row for row in app.signal_store.records() if row['status'] == 'CLOSED')
            app.signal_tree.selection_set(archived['id'])
            app._select_signal()
            assert app.symbol.get() == archived['symbol']
            app._render_signals()
            assert app.market_tree.get_children() == old_rows
            assert 'Giá tín hiệu' in app.preview_labels['exit'].cget('text')
            tree_item = app.market_tree.item
            writes = []
            def track_write(iid, option=None, **kw):
                if kw: writes.append(iid)
                return tree_item(iid, option, **kw)
            app.market_tree.item = track_write
            app._render_signals()
            assert writes == []
            app._status['signal_volume']['candidates']['CTS'] = -21
            app._render_signals()
            assert writes == ['CTS']
            app.market_tree.item = tree_item
            assert set(app.preview_labels) == {'entry','indicators','whipsaw','exit'}
            assert 'EMA BUY' in app.preview_labels['indicators'].cget('text')
            assert 'RSI' in app.preview_labels['indicators'].cget('text')
            assert app.scan_button.cget('text') in {'BOT ON','BOT OFF'}
            assert [app.menu.entrycget(i,'label') for i in range(app.menu.index('end')+1)] == [
                'THEO DÕI / TIẾP TỤC','TẠM NGỪNG BÁO','EXIT — KẾT THÚC']
            saved = config.load_settings(app.account_id)
            saved.viking_signal.update(dynamic_retention_pct=65, protect_step_pct=3.1, arm_pct=5)
            config.save_settings(saved, app.account_id)
            app._open_signal_settings(); app.update()
            popup = app._settings_window
            assert str(popup.transient()) == str(app)
            assert int(app.tk.call('wm', 'stackorder', popup._w, 'isabove', app._w)) == 1
            assert popup.grab_current() is None
            controls = popup.winfo_children()
            entries = [item for item in controls if isinstance(item, ctk.CTkEntry)]
            rsi = next(item for item in controls if isinstance(item, ctk.CTkCheckBox))
            assert rsi.get() == 0
            rsi.select()
            for entry, value in zip(entries, ('15', '25', '4', '8', '13:45', '5')):
                entry.delete(0, 'end'); entry.insert(0, value)
            entries[0].focus_force(); app.update()
            entries[1].focus_force(); app.update()
            assert popup.winfo_viewable()
            app.right.event_generate('<ButtonPress-1>', x=4, y=4); app.update()
            assert popup.state() == 'withdrawn'
            app._open_signal_settings(); app.update()
            assert app._settings_window is popup and popup.winfo_viewable()
            assert entries[0].get() == '15'
            assert rsi.get() == 1
            next(item for item in controls if isinstance(item, ctk.CTkButton)).invoke()
            assert config.load_settings(app.account_id).viking_signal == dict(
                volume_sessions=15, volume_pct=25, ema_fast=4, ema_slow=8, buy_start='13:45', sl_pct=5,
                buy_rsi_enabled=True, dynamic_retention_pct=65, protect_step_pct=3.1, arm_pct=5)
            app._open_connections(); app.update_idletasks()
            app.update()
            connection = app._connection_window
            assert connection.winfo_viewable() and str(connection.transient()) == str(app)
            assert int(app.tk.call('wm', 'stackorder', connection._w, 'isabove', app._w)) == 1
            app.focus_force(); app.update()
            assert connection.state() == 'withdrawn'
            app._open_connections(); app.update()
            assert connection.winfo_viewable()
            app._connection_window.destroy()
            assert not (app.bridge.root / 'pending_orders.json').exists()
            assert not (app.bridge.root / 'paper_state.json').exists()
            if os.getenv('VIKING_UI_IMAGE'):
                # Demonstration values exist only inside this isolated process.
                # Nothing is written to the user's workspace or transmitted.
                prices = {'MSN':70.5,'VIX':16.25,'VPB':22.3,'IDC':40.1,'HCM':25.1,'CTS':22.0,'QCG':14.3}
                stamp = datetime.now(VN_TZ)
                rows = lambda price: [dict(time=(stamp-timedelta(days=65-i)).date().isoformat(),
                    open=price*(.9+i*.0015), high=price*(.91+i*.0015), low=price*(.89+i*.0015),
                    close=price*(.9+i*.0015), volume=1000000+i*10000, closed=True) for i in range(65)]
                app._market_cache = {'symbols':{s:rows(p) for s,p in prices.items()}}
                app.signal_store.set_enabled(False)
                app._status = {'heartbeat_at':time.time(),'daemon_status':'RUNNING','market_status':'OPEN',
                    'bot_enabled':False,'ticks':{s:dict(symbol=s,price=p,reference=p*.995,high=p*1.01,
                        low=p*.99,ceiling_price=p*1.07,floor_price=p*.93,volume=1250000,timestamp=time.time()) for s,p in prices.items()},
                    'decisions':{}}
                p = StaticRuleParameters.from_dict(app.settings.rule_parameters)
                for symbol, history in app._market_cache['symbols'].items():
                    marks = indicator_snapshot(history,p.buy_ema_fast,p.buy_ema_slow,p.rsi_period,
                        sell_fast=p.sell_ema_fast,sell_slow=p.sell_ema_slow)
                    app._status['decisions'][symbol] = {'symbol':symbol,'action':'WAIT','reason':'BUY_WINDOW_WAIT',
                        'details':{'updated_at':time.time(),'execution_mode':'PAPER','indicators':marks,
                            'ema_cross':{'state':'SESSION_ACTIVE','valid':True,'ready':True},
                            'entry_checks':{'whipsaw_crossovers':0}}}
                app.bridge.status_store.write(app._status)
                app._selected_signal = None
                app.symbol.set('VPB')
                app.signal_tree.selection_remove(app.signal_tree.selection())
                app._render_signals(); app._render_scan()
                app.notice_label.configure(text='KIỂM THỬ OFFLINE · Dữ liệu minh họa trong runtime tạm, không gửi lệnh/Telegram')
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


def test_compact_window_keeps_preview_visible():
    insertion = textwrap.dedent('''
        app.deiconify(); app.update(); time.sleep(.2); app.update()
        assert app.preview_frame.winfo_ismapped()
        assert app.preview_frame.winfo_rooty()+app.preview_frame.winfo_height() <= app.winfo_rooty()+app.winfo_height()
        assert app.market_tree.winfo_height() > 65
        assert app.signal_tree.winfo_height() > 65
        app._open_connections(); app.update_idletasks()
    ''').strip()
    marker = next(line for line in SIGNAL_PROBE.splitlines() if line.strip() == 'app._open_connections(); app.update_idletasks()')
    indentation = marker[:len(marker)-len(marker.lstrip())]
    script = SIGNAL_PROBE.replace(marker, textwrap.indent(insertion, indentation))
    root = Path(__file__).resolve().parents[3]
    result = subprocess.run([sys.executable, '-c', script], cwd=root,
        env={**os.environ, 'PYTHONIOENCODING':'utf-8', 'VIKING_UI_GEOMETRY':'1200x760', 'VIKING_UI_IMAGE':''},
        capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr
