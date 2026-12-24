"""Synthetic reproduction of the HDB/CTS screenshots reported after 24f467f."""
from datetime import datetime
from types import SimpleNamespace

import pytest

from support.tests.history.test_trade_history_display import epoch, local
from viking_v2.dashboard.daily_costs import day_costs
from viking_v2.dashboard.ema_status import preview_entry_context
from viking_v2.trading.market import VN_TZ

NOW = datetime(2026, 10, 16, 20, 38, tzinfo=VN_TZ)


def daily_rows():
    rows = []
    for oid, symbol, side, qty, price in (("HDBBUY", "HDB", "BUY", 200, 22750),
            ("CTSBUY", "CTS", "BUY", 300, 21150), ("HDBSELL", "HDB", "SELL", 400, 22050)):
        rows.append(local("FILLED", day=16, fill=qty, symbol=symbol, side=side, quantity=qty,
                          cache_id=oid, broker_order_id=oid, trade_id=oid,
                          fill_delta_quantity=qty, fill_price_vnd=price, fee_known=False, tax_known=False))
    return rows


def test_day_fee_is_money_for_three_fills_not_a_count_and_does_not_include_old_corrections():
    rows = daily_rows()
    rows += [local("FILLED", day=12, fill=600, fill_price_vnd=22650, fee=16000, fee_known=True),
             local("COST_ADJUSTMENT", day=16, fee=308, fee_known=True)]
    before = repr(rows)
    result = day_costs(rows, [], "REAL", now=NOW,
                       fee_rates={(s, side): .0012 for s in ("HDB", "CTS") for side in ("BUY", "SELL")})
    assert result["amount"] == pytest.approx(32478)
    assert result["estimated"] and "HDB SELL · 400 CP" in result["hint"]
    assert repr(rows) == before
    for row, fee, tax in zip(rows[:3], (5460, 7614, 10584), (0, 0, 8820)):
        row.update(fee=fee, tax=tax, fee_known=True, tax_known=True)
    confirmed = day_costs(rows, [], "REAL", now=NOW)
    assert confirmed["amount"] == 32478 and not confirmed["estimated"]


def test_two_buys_plus_broker_mirrors_are_not_double_charged():
    rows = daily_rows()[:2]
    broker = [dict(id="20261016_"+r["broker_order_id"], symbol=r["symbol"], side="NB",
                   quantity=r["quantity"], fillQuantity=r["quantity"], averagePrice=r["fill_price_vnd"],
                   orderStatus="Filled", createdDate="2026-10-16T07:03:00Z", fee=fee)
              for r, fee in zip(rows, (5460, 7614))]
    result = day_costs(rows, broker + broker, "REAL", now=NOW)
    assert result["amount"] == 13074 and not result["estimated"]
    assert day_costs(rows, [], "PAPER", now=NOW)["amount"] == 0
    for order in broker:
        order.pop("fee")
        order["feeRate"] = .0012
    assert day_costs(rows, broker, "REAL", now=NOW)["amount"] == pytest.approx(13074)
    for order in broker:
        order["feeRate"] = 0
    result = day_costs(rows, broker, "REAL", now=NOW)
    assert result["amount"] == 0 and not result["estimated"]


def test_fee_uses_today_partial_fills_and_explicit_zero_is_not_missing():
    rows = [local("PARTIAL", day=15, fill=100, quantity=200, fill_delta_quantity=100,
                  fill_price_vnd=22500, fee=2700, fee_known=True),
            local("FILLED", day=16, fill=100, quantity=200, fill_delta_quantity=100,
                  fill_price_vnd=22500, fee=2700, fee_known=True)]
    assert day_costs(rows, [], "REAL", now=NOW)["amount"] == 2700
    for row in rows:
        row.update(fee=0, fee_known=True)
    result = day_costs(rows, [], "REAL", now=NOW)
    assert result["amount"] == 0 and not result["estimated"]
    assert day_costs([local(day=16)], [], "REAL", now=NOW)["amount"] == 0
    future = {**daily_rows()[0], "timestamp": NOW.timestamp() + 600}
    assert day_costs([future], [], "REAL", now=NOW)["amount"] == 0


def test_old_csv_price_uses_accounted_notional_without_treating_zero_cost_as_confirmed():
    from viking_v2.models import OrderIntent
    from viking_v2.dashboard.daily_costs import accounted_order_rows
    rows = daily_rows()[:1]
    rows[0].pop("fill_price_vnd")
    order = OrderIntent("HDBBUY", "HDB", "BUY", 200, "LO", limit_price=24.35, execution_mode="REAL",
                        status="FILLED", filled_quantity=200, broker_order_id="HDBBUY", created_at=epoch(16),
                        broker_notional_logged=4_550_000)
    observations = accounted_order_rows([order], "REAL")
    assert observations[0]["averagePrice"] == 22750 and "fee" not in observations[0]
    result = day_costs(rows, observations, "REAL", now=NOW, fee_rates={("HDB", "BUY"): .0012})
    assert result["amount"] == pytest.approx(5460) and result["estimated"]
    assert order.limit_price == 24.35 and order.broker_fee_logged == 0
    order.details["fill_accounting_reconcile_required"] = True
    assert accounted_order_rows([order], "REAL") == []


@pytest.mark.parametrize("symbol,qty", [("CTS", 300), ("HDB", 200)])
def test_current_holdings_take_priority_over_any_old_cross_state(symbol, qty):
    view = SimpleNamespace(snapshots={"REAL": ({}, [dict(symbol=symbol, openQuantity=qty, tradeQuantity=0)], [])})
    result = preview_entry_context(view, symbol, "REAL")
    assert result["label"] == "ĐANG GIỮ" and result["count"] == f"{qty} CP"
    assert not preview_entry_context(view, symbol, "PAPER")


@pytest.mark.parametrize("state,label", [("PENDING", "BUY CHỜ KHỚP"), ("WORKING", "BUY CHỜ KHỚP"),
                                         ("UNKNOWN", "KIỂM TRA LỆNH")])
def test_pending_buy_does_not_require_a_legacy_ema_link(state, label):
    from viking_v2.models import OrderIntent
    order = OrderIntent("HDB-BUY", "HDB", "BUY", 200, "LO", execution_mode="REAL", status=state)
    view = SimpleNamespace(queue=SimpleNamespace(list_all=lambda: [order]), snapshots={})
    result = preview_entry_context(view, "HDB", "REAL")
    assert result["label"] == label and result["count"] == "KHỚP 0/200"
    assert not order.details


@pytest.mark.parametrize("symbol,qty,price", [("CTS", 300, 21.15), ("HDB", 200, 22.75)])
def test_existing_filled_position_blocks_another_buy_even_with_legacy_active_cross(tmp_path, symbol, qty, price):
    from copy import deepcopy
    from support.tests.portfolio.test_priority_multiple_entries import builder
    from support.tests.signals.test_session_ema_cross import daily_bars, rule_context, parameters
    from support.tests.signals.test_va_scan_cycle import observe, START, CROSS, marks
    from viking_v2.rules.business import StaticRule
    b = builder(tmp_path)
    cycle = b.trades.create(symbol, "REAL", source="BOT")
    b.trades.record_buy_fill(cycle.id, qty, price)
    row = observe(observe({}, False, START), True, CROSS)
    before = deepcopy(row)
    portfolio = b.build(symbol, execution_mode="REAL", balance={"equity": 50_000_000, "availableCash": 30_097_511},
        positions=[dict(symbol=symbol, openQuantity=qty, tradeQuantity=0, costPrice=price, marketPrice=price)],
        tick=dict(symbol=symbol, price=price, ceiling_price=price*1.07), exposure=1, max_positions=4,
        priority_symbols=[symbol], priority_capital_enabled=True, priority_total_capital=50_000_000,
        priority_allocations={symbol:dict(limit_vnd=15_000_000, use_pct=100, max_orders=1)}, no_compound_enabled=False)
    assert portfolio["entry_orders_used"] == 1 and not portfolio["entry_orders_available"]
    context = rule_context(daily_bars(NOW, price), marks(), row)
    context["symbol"] = symbol
    decision = StaticRule(parameters()).evaluate(context, portfolio)
    assert decision.reason in {"MAX_SYMBOL_ORDERS", "HOLD_POSITION"} and decision.action != "BUY"
    assert row["valid"]  # A still-green legacy EMA observation does not grant another entry.
    assert row == before and not row.get("used") and not b.queue.list_all()


NATIVE = r'''
        import re
        from viking_v2.storage import DailyFeeTracker, CSVOrderJournal
        from support.tests.ui.test_screenshot_preview_money import daily_rows, NOW
        from support.tests.signals.test_va_scan_cycle import observe, START, CROSS
        import viking_v2.dashboard.panels as panels
        import viking_v2.dashboard.daily_costs as costs_module
        panels.market_now = lambda: NOW
        costs_module.datetime = SimpleNamespace(now=lambda *_: NOW)
        app._fee_rates = {(s, side): .0012 for s in ("HDB", "CTS") for side in ("BUY", "SELL")}
        app.daily_fees = DailyFeeTracker(app.bridge.history_csv_path, app.bridge.daily_stats_path)
        # Native screen data is synthetic and only written inside the temporary account.
        app.daily_fees.history.read_all = daily_rows
        # PROBE's fixed footer stub must use this scenario's three fills now.
        def holding_account_result(view, *args):
            result = account_result(view, *args)
            view._day_cost_value.update(costs_module.day_costs(
                daily_rows(), [], view.mode.get(), now=NOW, fee_rates=view._fee_rates))
            return result
        DashboardActionsMixin._account_realized_result = holding_account_result
        data = []
        for sym, qty, price in (("HDB", 200, 22.75), ("CTS", 300, 21.15)):
            cycle = app.trade_state.create(sym, app.mode.get(), source="BOT", em_modes=["NORMAL", "IND_EXIT"])
            app.trade_state.record_buy_fill(cycle.id, qty, price)
            data.append(dict(symbol=sym, tradeId=cycle.id, openQuantity=qty, tradeQuantity=0,
                             costPrice=price*1000, marketPrice=price*1000, breakEvenPrice=(price+.09)*1000,
                             price_unit="VND", settleDate="2026-10-20"))
            last_up = NOW.replace(hour=13, minute=58) if sym == "HDB" else NOW.replace(day=15, hour=11, minute=16)
            row = observe(observe({}, False, START), True, last_up)
            if sym == "HDB":
                row.update(used=True, state="SESSION_USED")  # Old HDB lacks reset metadata.
            else:
                row.update(up_count=5, down_count=4)  # Old CTS still says the cross is available.
            app.rule_state.save_session_cross(sym, app.mode.get(), row)
            mark = 22.8 if sym == "HDB" else 21.1
            status["ticks"][sym] = dict(symbol=sym, price=mark, timestamp=time.time())
            status.setdefault("symbol_phases", {})[sym] = "CLOSED"
            marks = dict(buy_ema_fast=22.84 if sym == "HDB" else 20.48,
                         buy_ema_slow=22.69 if sym == "HDB" else 20.14,
                         sell_ema_fast=22.84 if sym == "HDB" else 20.48,
                         sell_ema_slow=22.69 if sym == "HDB" else 20.14,
                         rsi=67.04 if sym == "HDB" else 54.65,
                         rsi_previous=67.04 if sym == "HDB" else 47.70,
                         signal_ready=True, indicator_price=mark, indicator_observed_at=time.time())
            status.setdefault("decisions_by_mode", {}).setdefault(app.mode.get(), {})[sym] = dict(
                symbol=sym, action="WAIT", signal="HOLD", reason="HOLD_POSITION", details=dict(
                    execution_mode=app.mode.get(), updated_at=time.time(), indicators=marks,
                    indicator_interval="TICK", ema_cross=row))
        app.snapshots[app.mode.get()] = (dict(netAssetValue=49_783_816, availableCash=30_097_511), data, [])
        app.histories = {}
        app.geometry(os.environ["AUDIT_UI_SIZE"] + "+0+0")
        for sym, qty in (("HDB", 200), ("CTS", 300)):
            app.symbol.set(sym)
            app._symbol_changed(sym)
            for page in ("TỔNG QUAN", "HỆ THỐNG"):
                app._select_preview_tab(page)
                app._refresh_rule_preview(status, sym)
                app._paint_account(status=status)
                ready = tk.BooleanVar(master=app, value=False)
                app.after(700, lambda: ready.set(True))
                app.wait_variable(ready)
                assert app.preview_ema_entry_gate.cget("text") == "ĐANG GIỮ"
                assert re.fullmatch(rf"{qty} CP · \d+ LẦN CẮT", app.preview_rule_cross_counts.cget("text"))
                assert "ĐẠT" not in app.preview_ema_entry_gate.cget("text")
                assert "THIẾU" not in app.preview_rule_cross_counts.cget("text")
                last_up_text = "16/10 13:58" if sym == "HDB" else "15/10 11:16"
                assert app.preview_rule_cross_detail.cget("text") == last_up_text, (sym, page, app.preview_rule_cross_detail.cget("text"))
                hint = app._ema_cross_hint()
                assert "Trạng thái lệnh/vị thế:" in hint and "KIỂM TRA LỆNH:" in hint
                assert "✓ xanh = EMA đã cắt hợp lệ, còn lượt mua; × đỏ = chưa có lần cắt hợp lệ; = vàng" in hint
                from viking_v2.dashboard.view import COL_GREEN, COL_WARN
                assert app.preview_rule_cross_detail._viking_status_icon == ("↑", COL_GREEN)
                assert app.preview_rule_cross_detail.cget("image").cget("size") == (20, 20)
                assert app.preview_ema_entry_gate._viking_status_icon == ("=", COL_WARN)
                assert app.preview_ema_entry_gate.cget("image").cget("size") == (14, 14)
                assert "Lần cắt gần nhất: LÊN " in hint and "/2026" in hint
                assert "không phải đã bán" in hint
                assert app.preview_rule_reason.cget("text").startswith("VỀ:")
                assert "20/10" in app.preview_rule_reason.cget("text")
                assert ("22.84" if sym == "HDB" else "20.48") in app.preview_rule_ema.cget("text")
                assert "\\n" not in app.preview_rule_reason.cget("text")
                for label in (app.lbl_cash, app.preview_ema_entry_gate, app.preview_rule_cross_counts,
                              app.preview_rule_cross_detail, app.preview_rule_reason):
                    font = NativeFontMetrics(label, label._label.cget("font"))
                    assert font.measure(label.cget("text")) <= label.winfo_width(), label.cget("text")
                    ancestor = label.master
                    while ancestor is not app:
                        assert label.winfo_rooty()+label.winfo_height() <= ancestor.winfo_rooty()+ancestor.winfo_height(), (
                            page, label.cget("text"), label.winfo_rooty()+label.winfo_height(),
                            ancestor.winfo_rooty()+ancestor.winfo_height(), str(ancestor))
                        ancestor = ancestor.master
                assert app.preview_rule_reason.winfo_rooty()+app.preview_rule_reason.winfo_height() <= app.preview_health_group.winfo_rooty()
                expected = "PHÍ NGÀY: ~32,478đ" if app.mode.get() == "REAL" else "PHÍ NGÀY: 0đ"
                assert app.lbl_cash.cget("text") == expected, app.lbl_cash.cget("text")
                current = status["decisions_by_mode"][app.mode.get()][sym]
                saved_details = current["details"]
                if sym == "HDB":
                    current["details"] = {**saved_details, "normal_state": "DYN", "protection_stage": "DYN",
                        "normal_mfe_pct": 2.43, "normal_trigger_price": 22.9, "normal_atr_pct": 2.32}
                    app._refresh_rule_preview(status, sym)
                    app.update()
                    assert "PROTECT DYNAMIC" in app._preview_rule_reason_full
                    assert app.preview_rule_reason.cget("text").startswith("VỀ:")
                    assert "20/10" in app.preview_rule_reason.cget("text")
                    font = NativeFontMetrics(app.preview_rule_reason, app.preview_rule_reason._label.cget("font"))
                    assert font.measure(app.preview_rule_reason.cget("text")) <= app.preview_rule_reason.winfo_width()
                assert not callback_errors, callback_errors
                if os.environ.get("HOLDING_UI_CAPTURE") and app.mode.get() == "REAL":
                    from PIL import ImageGrab
                    import ctypes
                    output = Path(os.environ["HOLDING_UI_CAPTURE"])
                    output.mkdir(parents=True, exist_ok=True)
                    hwnd = ctypes.windll.user32.GetParent(app.winfo_id())
                    ImageGrab.grab(window=hwnd).save(output / f"{sym}-{page}-{os.environ['AUDIT_UI_DPI']}.png")
                current["details"] = saved_details
'''


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("dpi,size", [("1.0", "1080x700"), ("1.5", "1440x900"), ("2.0", "1440x900")])
def test_native_hdb_and_cts_holdings_and_money_are_readable(mode, dpi, size):
    import os, subprocess, sys
    from pathlib import Path
    from support.tests.ui.test_app_startup import STARTUP_SMOKE
    from support.tests.ui.test_preview_money_feedback import PROBE
    prefix = STARTUP_SMOKE.split('        # Native Tk typing must survive periodic AUTO refreshes.')[0]
    cleanup = STARTUP_SMOKE[STARTUP_SMOKE.rindex('    finally:\n        for popup in popups:'):]
    script = (prefix + PROBE + NATIVE + cleanup).replace('    app = VikingApp(account_id="PAPER")', '''    from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker
    ScalingTracker.get_window_dpi_scaling = classmethod(lambda cls, window: float(os.environ["AUDIT_UI_DPI"]))
    app = VikingApp(account_id="PAPER")''', 1)
    result = subprocess.run([sys.executable, "-X", "utf8", "-B", "-c", script],
        cwd=Path(__file__).resolve().parents[3], env={**os.environ, "STARTUP_SMOKE_MODE": mode,
        "STARTUP_SMOKE_SCALING": "1.0", "AUDIT_UI_DPI": dpi, "AUDIT_UI_SIZE": size},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=40)
    assert result.returncode == 0, result.stdout + result.stderr
