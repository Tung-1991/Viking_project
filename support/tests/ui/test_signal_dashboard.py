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
    from unittest.mock import patch
    import dotenv
    dotenv.load_dotenv = lambda *a, **k: False
    for key in list(os.environ):
        if key.startswith(('DNSE_', 'TELE_', 'TELEGRAM_')): os.environ.pop(key)
    def forbidden(*a, **k): raise AssertionError('Unexpected network/service/order')
    socket.socket.connect = socket.socket.connect_ex = socket.create_connection = forbidden
    import customtkinter as ctk
    subprocess.Popen = forbidden
    from viking_v2 import config
    from viking_v2.rules.state import RuleStateStore
    from viking_v2.services.runtime import RuntimeBridge
    from viking_v2.services.signal_tracking import SignalEngine, viking_strategy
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
        RuntimeBridge('PAPER').status_store.write({'signal_volume': {'candidates': {'FPT': 25, 'CTS': -20}}})
        app = VikingApp(account_id='PAPER', start_services=False)
        try:
            if os.getenv('VIKING_UI_GEOMETRY'): app.geometry(os.environ['VIKING_UI_GEOMETRY'])
            app.deiconify(); app.update(); time.sleep(.25); app.update()
            assert app.title().startswith('VIKING')
            for attr in ('paper', 'execution', 'queue', 'strategy_planner', 'execute_button', 'rule_button', 'quantity'):
                assert not hasattr(app, attr), attr
            assert {'symbol', 'entry_at', 'entry_price', 'last_price', 'pnl', 'status', 'sl', 'dynamic', 'arm'}.issubset(app.signal_tree['columns'])
            assert app.market_panel.winfo_ismapped() and app.preview_frame.winfo_ismapped()
            assert app.preview_frame.winfo_rootx() > app.market_tree.winfo_rootx()
            assert app.market_tree.get_children() == ('FPT', 'CTS')
            assert app.signal_store.read()['scan_enabled'] is False

            def click_market(symbol):
                app.market_tree.see(symbol)
                app.update_idletasks()
                x, y, width, height = app.market_tree.bbox(symbol, 'symbol')
                point = {'x': x + width // 2, 'y': y + height // 2}
                app.market_tree.event_generate('<ButtonPress-1>', **point)
                app.market_tree.event_generate('<ButtonRelease-1>', **point)
                app.update()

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
            app._open_tracked_signals()
            keys = app.signal_tree.get_children()
            assert len(keys) == 4
            app.signal_tree.selection_set(keys[:2])
            app._transition('FOLLOW')
            assert sum(row['status']=='FOLLOWING' for row in app.signal_store.records()) == 2
            app._transition('PAUSE')
            assert sum(row['status']=='PAUSED' for row in app.signal_store.records()) == 2
            app._transition('FOLLOW')
            tracked = next(row for row in app.signal_store.records() if row['id'] == keys[0])
            step(desk, symbol=tracked['symbol'], price=tracked['entry_price'] * 1.06)
            app._render_signals()
            assert app.signal_tree.set(tracked['id'], 'pnl') == '+6.00%'
            step(desk, symbol=tracked['symbol'], price=tracked['entry_price'] * 1.06, sell=True, buy=False)
            second = next(row for row in app.signal_store.records() if row['id'] == keys[1])
            step(desk, symbol=second['symbol'], price=second['entry_price'] * .95, buy=False)
            app._render_signals()
            assert sum(row['status']=='CLOSED' for row in app.signal_store.records()) == 2
            assert len(app.signal_tree.get_children()) == 4
            assert app.signal_tree.exists(tracked['id'])
            assert app.signal_tree.set(tracked['id'], 'status') == 'Đã EXIT'
            assert app.signal_tree.set(tracked['id'], 'reason') == 'E · EMA'
            assert app.signal_tree.set(tracked['id'], 'closed_at') != '—'
            app.tracked_filter.set('Đang mở'); app._render_signals()
            assert len(app.signal_tree.get_children()) == 2 and not app.signal_tree.exists(tracked['id'])
            app.tracked_filter.set('Tất cả mã'); app._render_signals()
            step(desk, symbol=tracked['symbol'], price=tracked['entry_price'] * 1.20, buy=False)
            app._open_history(); app.update_idletasks()
            assert len(app.history_tree.get_children()) == 6
            assert app.history_tree.set(tracked['id'] + '|ENTRY', 'reason') == 'ENTRY'
            assert app.history_tree.set(tracked['id'] + '|ENTRY', 'entry_at') == app.history_tree.set(tracked['id'], 'entry_at')
            assert app.history_tree.winfo_toplevel() is app._history_window
            assert app.history_tree.set(tracked['id'], 'pnl') == '+6.00%'
            assert app.history_tree.set(tracked['id'], 'reason') == 'E · EMA'
            assert app.history_tree.set(second['id'], 'pnl') == '-5.00%'
            assert app.history_tree.set(second['id'], 'reason') == 'SL'
            app._history_window.withdraw()
            app._status['signal_volume'] = {'candidates': {'FPT': 25, 'CTS': -20}}
            app._open_market(); app.update_idletasks()
            assert app.volume_scan_button.cget('text') == 'Quét'
            assert 'Thiếu API Key/Secret' in app.volume_label.cget('text')
            app.volume_scan_button.invoke(); app.update_idletasks()
            assert app._connection_window is not None and app.bridge.read_volume_scan_request() == 0
            app._connection_window.withdraw()
            assert {'preview', 'buy_ema', 'sell_ema', 'rsi', 'whipsaw'}.issubset(app.market_tree['columns'])
            assert app.market_tree.winfo_toplevel() is app
            assert app.market_panel.winfo_ismapped()
            app._render_signals()
            assert {'FPT','CTS'}.issubset(app.market_tree.get_children())
            assert app.market_tree.set('FPT', 'rank') == '1'
            assert app.market_tree.set('CTS', 'rank') == '2'
            assert app.market_tree.set('FPT', 'volume_change') == '+25.0%'
            assert app.market_tree.set('CTS', 'volume_change') == '-20.0%'
            assert app.market_tree.set('FPT', 'dynamic') == '—'
            app._change_market_sort()
            app._change_market_sort()
            assert app.market_tree.get_children()[:2] == ('CTS', 'FPT')
            assert app.market_tree.set('CTS', 'rank') == '1'
            app._change_market_sort()
            assert app.market_tree.get_children()[:2] == ('FPT', 'CTS')

            desk.settings = viking_strategy(desk.settings)
            closed_bars = [dict(time=f'2026-10-{day:02}', close=10, high=10.1, low=9.9, closed=True)
                           for day in range(1, 16)]
            base_volume = {'candidates': {'FPT': 25, 'CTS': -20}}
            now = time.time()
            screening_days = [(datetime.now(VN_TZ) - timedelta(days=i)).date().isoformat() for i in (4, 3, 2, 1)]
            app._market_cache['symbols'] = {'GAS': [dict(time=day, close=10, volume=qty, closed=True)
                          for day, qty in zip(screening_days, (100000, 100000, 125000, 125000))]}
            ready_marks = {'buy_ema_fast': 10.1, 'buy_ema_slow': 10, 'sell_ema_fast': 10.1, 'sell_ema_slow': 10,
                           'rsi': 55, 'rsi_previous': 50}
            status = {'market_status': 'CLOSED', 'signal_volume': {'candidates': {'FPT': 25, 'CTS': -20, 'GAS': 25},
                'dates': screening_days, 'sessions_per_group': 2, 'threshold_pct': 20},
                'ticks': {'GAS': {'symbol': 'GAS', 'price': 10, 'timestamp': now}}, 'decisions': {}}
            app.bridge.status_store.write(status)
            app._status = status
            app._render_signals()
            click_market('GAS')
            assert app.preview_title.cget('text') == 'Preview · GAS'
            assert app.preview_state.cget('text') == 'Chờ vào'
            assert 'Dữ liệu cuối phiên' in app.preview_source.cget('text')
            assert '100,000 → 125,000' in app.preview_tree.set('volume_filter', 'detail')
            app.signal_store.set_enabled(False)
            now = time.time()
            status.update(market_status='OPEN', heartbeat_at=now, daemon_status='RUNNING', bot_enabled=False)
            status['ticks']['GAS']['timestamp'] = now
            status['decisions']['GAS'] = {'symbol': 'GAS', 'action': 'BUY', 'reason': 'BUY_SIGNAL',
                'details': {'updated_at': now, 'execution_mode': 'PAPER', 'indicators': ready_marks,
                            'ema_cross': {'state': 'SESSION_ACTIVE', 'valid': True, 'ready': True, 'cross_at': now}}}
            app.bridge.status_store.write(status)
            app._status = status
            app._render_signals()
            assert app.preview_state.cget('text') == 'Đủ điều kiện'
            assert '10,000 đ · BOT OFF' in app.preview_reason.cget('text')
            assert 'Giao cắt hợp lệ' in app.preview_tree.set('cross', 'detail')
            assert app.market_tree.selection() == ('GAS',) and app.market_panel.winfo_ismapped()
            app.signal_store.set_enabled(True)
            app._status = {'signal_volume': base_volume}
            app.bridge.status_store.write(app._status)

            def observe_gas(price):
                step(desk, symbol='GAS', price=price, cross_id='VN100-GAS', closed_bars=closed_bars)
                app._render_signals()

            observe_gas(10)
            app.signal_store.transition([app.signal_store.open_for('GAS')['id']], 'FOLLOW', now=desk.now)
            observe_gas(10.44)
            assert app.market_tree.set('GAS', 'sl') == '9,600'
            assert app.market_tree.set('GAS', 'dynamic') == '10,317'
            assert app.market_tree.set('GAS', 'arm') == '—'
            observe_gas(10.315)
            assert app.market_tree.set('GAS', 'dynamic') == '10,026'
            observe_gas(10.45)
            assert app.market_tree.set('GAS', 'dynamic') == '—'
            assert app.market_tree.set('GAS', 'arm') == '10,170'
            assert app.preview_state.cget('text') == 'Đang theo dõi thoát'
            assert '10,170' in app.preview_tree.set('arm', 'detail')
            assert 'Đã bàn giao ARM' in app.preview_tree.set('dynamic', 'detail')
            assert '10,450' in app.preview_tree.set('manual', 'detail')
            assert app.market_tree.selection() == ('GAS',) and app.market_panel.winfo_ismapped()
            app._open_history(); app.update_idletasks()
            dynamic = next(key for key in app.history_tree.get_children()
                           if app.history_tree.set(key, 'reason') == 'DYNAMIC · Lượt 1')
            assert app.history_tree.set(dynamic, 'symbol') == 'GAS'
            assert app.history_tree.set(dynamic, 'pnl') == '+3.15%'
            app._history_window.withdraw()

            from openpyxl import load_workbook
            from viking_v2.dashboard import signals
            export = Path(directory) / 'watchlist.xlsx'
            signals.filedialog.asksaveasfilename = lambda **kw: str(export)
            app._status['ticks'] = {'FPT': {'price': 120.3, 'reference': 120}}
            app._render_signals()
            app.market_export_button.invoke()
            book = load_workbook(export)
            try:
                sheet = book['VN100']
                headers, *exported = sheet.values
                assert headers[:3] == ('STT', 'Mã CK', 'Giá')
                assert [(row[0], row[1]) for row in exported] == list(enumerate(app.market_tree.get_children(), 1))
                assert exported[0][:3] == (1, 'FPT', 120300)
                assert abs(exported[0][3] - .0025) < 1e-9 and exported[0][4] == .25
                assert sheet['D2'].number_format.startswith('+0.00%')
                gas = next(row for row in exported if row[1] == 'GAS')
                assert tuple(gas[headers.index(column)] for column in ('SL', 'DYNAMIC', 'ARM')) == (9600, None, 10170)
            finally:
                book.close()
            os.environ.update(DNSE_API_KEY='offline', DNSE_API_SECRET='offline')
            app.signal_store.set_enabled(False)
            app._status.update(daemon_status='RUNNING', heartbeat_at=time.time(), market_status='OPEN')
            app._status['signal_volume'].update(session='2026-11-10', checked=100, total=100)
            app._render_signals()
            assert app.volume_scan_button.cget('text') == 'Quét lại'
            app.update_idletasks()
            tree_bounds = (app.market_tree.winfo_y(), app.market_tree.winfo_height())
            app.volume_scan_button.invoke()
            request = app.bridge.read_volume_scan_request()
            assert request > 0
            assert not app.signal_store.read()['scan_enabled']
            assert app.volume_scan_button.cget('state') == 'disabled'
            assert 'Đã yêu cầu quét lại' in app.volume_label.cget('text')
            app.market_telegram_feedback.configure(text='Đang gửi Watchlist VN100…')
            app.update_idletasks()
            assert (app.market_tree.winfo_y(), app.market_tree.winfo_height()) == tree_bounds
            assert not app.market_tree.column('volume_change', 'stretch')
            app._status['signal_volume'].update(completed_request=request)
            app._render_signals()
            assert app.volume_scan_button.cget('state') == 'normal'
            os.environ.pop('DNSE_API_KEY')
            os.environ.pop('DNSE_API_SECRET')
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
            app.history_tree.selection_set(tracked['id'])
            app._open_history_details(); app.update_idletasks()
            assert app._selected_symbol == tracked['symbol']
            assert app.preview_frame.winfo_toplevel() is app and app.preview_frame.winfo_ismapped()
            assert app.market_panel.winfo_ismapped()
            assert app.preview_state.cget('text') == 'Đã kết thúc'
            assert {'prices', 'sl', 'tp', 'buy_ema', 'rsi', 'whipsaw'}.issubset(app.preview_tree.get_children())
            assert 'P/L +6.00%' in app.preview_tree.set('prices', 'detail')
            # Archive navigation reads the captured universe without changing live state.
            from viking_v2.models import RuntimeStatus
            archived = datetime.now(VN_TZ) - timedelta(days=1)
            day = archived.date().isoformat()
            prior = (archived.date() - timedelta(days=1)).isoformat()
            captured = RuntimeStatus(archived.timestamp(), 'RUNNING', 'OPEN', True, ['FPT'], working_dates=[day],
                signal_volume={'session': prior, 'checked': 2, 'total': 2, 'candidates': {'FPT': 35},
                    'symbols': ['FPT', 'CTS'], 'results': {'FPT': {'change_pct': 35, 'previous_average': 100, 'recent_average': 135},
                    'CTS': {'change_pct': 10, 'previous_average': 100, 'recent_average': 110}}})
            assert app.session_archive.capture(captured, {}, app.settings, app.signal_store, now=archived.timestamp())
            app._session_options_at = 0
            app._render_signals(); app._move_session(1)
            assert app._session_day == day and app.market_tree.set('FPT', 'volume_change') == '+35.0%'
            assert app.volume_scan_button.cget('state') == 'disabled'
            app.market_filter.set('Tất cả'); app._rerender_market()
            assert app.market_tree.set('CTS', 'filter') == 'Không đạt'
            assert app.market_tree.set('CTS', 'recent_average') == '110'
            original = app.signal_store.read()
            app._transition('EXIT')
            assert app.signal_store.read() == original
            app.market_filter.set('Qua lọc'); app._move_session(-1)
            assert not app._session_day and app.market_tree.set('FPT', 'volume_change') == '+25.0%'
            old_day = '2026-11-11'
            if old_day in app._session_days and not app.session_archive.read(old_day):
                app._select_session(old_day)
                assert app._archived_view['history_only'] and 'chưa lưu bản chụp' in app.session_summary.cget('text')
                assert app.history_tree.exists(tracked['id'] + '|ENTRY')
                app.market_filter.set('Tất cả'); app._rerender_market()
                assert not app.market_tree.get_children()
                app.market_filter.set('Qua lọc')
                app._history_window.withdraw(); app._select_session('Hiện tại')
            assert app.scan_button.cget('text') in {'BOT ON','BOT OFF'}
            assert [app.menu.entrycget(i,'label') for i in range(3)] == [
                'Bật báo thoát','Tạm ngừng báo','Kết thúc mô phỏng']
            saved = config.load_settings(app.account_id)
            saved.viking_signal.update(dynamic_retention_pct=65, protect_step_pct=3.1, arm_pct=5)
            config.save_settings(saved, app.account_id)
            app._open_signal_settings(); app.update()
            panel = app._settings_window
            assert panel.winfo_toplevel() is panel and panel.winfo_toplevel() is not app
            def descendants(widget):
                for child in widget.winfo_children():
                    yield child
                    yield from descendants(child)
            controls = list(descendants(panel))
            entries = [item for item in controls if isinstance(item, ctk.CTkEntry)]
            rsi = next(item for item in controls if isinstance(item, ctk.CTkCheckBox))
            save = next(item for item in controls if isinstance(item, ctk.CTkButton) and item.cget('text') == 'Lưu tham số')
            assert [item.get() for item in entries[-3:]] == ['65', '3.1', '5']
            assert rsi.get() == 0
            rsi.select()
            assert not any(isinstance(item, ctk.CTkScrollableFrame) for item in controls)
            for entry, value in zip(entries, ('15', '25', '4', '8', '13:45', '2', '7', '5', '101', '3', '5.5'), strict=True):
                entry.delete(0, 'end'); entry.insert(0, value)
            entries[0].focus_force(); app.update()
            entries[1].focus_force(); app.update()
            assert panel.winfo_viewable()
            panel.withdraw(); app.update()
            assert not panel.winfo_viewable()
            app._open_signal_settings(); app.update()
            assert app._settings_window is panel and panel.winfo_viewable()
            assert entries[0].get() == '15'
            assert rsi.get() == 1
            save.invoke()
            assert panel.winfo_viewable() and config.load_settings(app.account_id).viking_signal['dynamic_retention_pct'] == 65
            entries[8].delete(0, 'end'); entries[8].insert(0, '70')
            save.invoke()
            assert config.load_settings(app.account_id).viking_signal == dict(
                volume_sessions=15, volume_pct=25, ema_fast=4, ema_slow=8, e_ema_fast=2, e_ema_slow=7,
                buy_start='13:45', sl_pct=5,
                buy_rsi_enabled=True, dynamic_retention_pct=70, protect_step_pct=3, arm_pct=5.5)
            app._open_connections(); app.update_idletasks()
            app.update()
            connection = app._connection_window
            assert connection.winfo_viewable() and connection.winfo_toplevel() is connection
            connection.withdraw(); app.update()
            assert not connection.winfo_viewable()
            app._open_connections(); app.update()
            assert connection.winfo_viewable()
            from requests import HTTPError
            from viking_v2.connections.telegram import TelegramClient
            controls = list(descendants(connection))
            send_test = next(item for item in controls if isinstance(item, ctk.CTkButton)
                             and item.cget('text') == 'Gửi thử Telegram')
            feedback = next(item for item in controls if isinstance(item, ctk.CTkLabel) and not item.cget('text'))
            send_test.invoke()
            assert 'Nhập bot token và chat ID' in feedback.cget('text')
            token, chat = [item for item in controls if isinstance(item, ctk.CTkEntry)][-2:]
            token.insert(0, 'offline-token')
            chat.insert(0, '-12345')
            delivered = []
            def fake_send(client, destination, text):
                delivered.append((client.token, destination, text))
                return {'message_id': 1}

            def reject(client, destination, text):
                raise HTTPError(f'Bot {client.token}', response=SimpleNamespace(status_code=401))

            def wait_for_send(button):
                deadline = time.monotonic() + 3
                while button.cget('state') == 'disabled' and time.monotonic() < deadline:
                    app.update()
                    time.sleep(.02)
                assert button.cget('state') == 'normal'

            signal_state = app.signal_store.read()
            with patch.object(TelegramClient, 'send_message', fake_send):
                send_test.invoke()
                assert send_test.cget('state') == 'disabled'
                wait_for_send(send_test)
            assert delivered == [('offline-token', '-12345', 'VIKING · Tin nhắn kiểm tra Telegram.')]
            assert feedback.cget('text') == 'Đã gửi tin thử lên Telegram.'
            assert app.signal_store.read() == signal_state and not signal_state['scan_enabled']
            assert not config.load_settings(app.account_id).telegram_chat_id
            with patch.object(TelegramClient, 'send_message', reject):
                send_test.invoke()
                wait_for_send(send_test)
            assert feedback.cget('text') == 'Telegram từ chối token bot.'
            connection.withdraw()
            saved = config.load_settings(app.account_id)
            saved.telegram_chat_id = '-98765'
            config.save_settings(saved, app.account_id)
            os.environ[saved.telegram_token_env] = 'offline-token'
            try:
                # Include only volume matches, even though the board also tracks open signals.
                status = app.bridge.read_status()
                status['signal_volume'] = {'session': '2026-11-10', 'total': 100, 'checked': 100,
                    'candidates': {'FPT': 26, 'CTS': -30}, 'sessions_per_group': 20, 'threshold_pct': 20}
                app.bridge.status_store.write(status)
                app._status = status
                app._open_market()
                with patch.object(TelegramClient, 'send_message', fake_send):
                    app.market_telegram_button.invoke()
                    wait_for_send(app.market_telegram_button)
                assert delivered[-1][:2] == ('offline-token', '-98765')
                assert delivered[-1][2].splitlines()[-2:] == ['Tăng mạnh  FPT +26.0%', 'Giảm mạnh  CTS -30.0%']
                assert 'GAS' not in delivered[-1][2]
                assert app.market_telegram_feedback.cget('text') == 'Đã gửi Watchlist VN100 lên Telegram.'
            finally:
                os.environ.pop(saved.telegram_token_env)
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
                app._selected_symbol = 'VPB'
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
        assert app.market_tree.winfo_ismapped() and app.preview_tree.winfo_ismapped()
        assert app.market_tree.winfo_height() > 65
        assert app.preview_tree.winfo_rootx() > app.market_tree.winfo_rootx()
        assert app.preview_tree.winfo_rooty()+app.preview_tree.winfo_height() <= app.winfo_rooty()+app.winfo_height()
        app._open_connections(); app.update_idletasks()
    ''').strip()
    marker = next(line for line in SIGNAL_PROBE.splitlines() if line.strip() == 'app._open_connections(); app.update_idletasks()')
    indentation = marker[:len(marker)-len(marker.lstrip())]
    script = SIGNAL_PROBE.replace(marker, textwrap.indent(insertion, indentation))
    root = Path(__file__).resolve().parents[3]
    result = subprocess.run([sys.executable, '-c', script], cwd=root,
        env={**os.environ, 'PYTHONIOENCODING':'utf-8', 'VIKING_UI_GEOMETRY':'640x440', 'VIKING_UI_IMAGE':''},
        capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr
