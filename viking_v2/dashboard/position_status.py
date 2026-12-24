"""Explain position management from existing snapshots without changing trades."""
from datetime import datetime, timedelta
import math

from ..trading.market import VN_TZ, STOCK_SETTLEMENT_RELEASE
from ..rules.observations import finite
from .view import _display_price, _number
from ..services.position_break_even import position_break_even, break_even_caption


def _settlement_from_fills(cycle, sellable, working_dates, holidays, now):
    """Display an estimate for owned fills; never change broker sellable stock."""
    from ..config import DEFAULT_VN_TRADING_HOLIDAYS
    from ..trading.market import is_working_day

    fills = getattr(cycle, "buy_fills", ())
    if not fills:
        return "Chưa có lịch về", "Thiếu ngày khớp mua để dự kiến T+2; chờ lịch DNSE."
    try:
        fills = sorted((datetime.fromtimestamp(float(fill["at"]), VN_TZ).date(), int(fill["quantity"]))
                       for fill in fills if int(fill["quantity"]) > 0 and float(fill["at"]) > 0)
        if sum(qty for _, qty in fills) != cycle.entry_quantity:
            raise ValueError("incomplete fills")
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return "Chưa có lịch về", "Lịch sử khớp mua chưa đủ tin cậy để dự kiến T+2; chờ lịch DNSE."
    ignored = max(0, cycle.sold_quantity) + max(0, sellable)
    due = set()
    used_config_calendar = working_dates is None
    holidays = set(DEFAULT_VN_TRADING_HOLIDAYS) | {str(day)[:10] for day in holidays or ()}
    for bought, quantity in fills:
        consumed = min(ignored, quantity)
        ignored -= consumed
        if consumed == quantity:
            continue
        if working_dates is not None:
            future = sorted({str(day)[:10] for day in working_dates
                             if str(day)[:10] > bought.isoformat()})
            try:
                future = [datetime.fromisoformat(day).date() for day in future]
                future = [day for day in future if is_working_day(day, holidays=holidays)]
                # DNSE may only publish its calendar from today onward. Do not
                # move an older fill's T+2 forward by silently skipping that gap.
                first_known = min(datetime.fromisoformat(str(day)[:10]).date() for day in working_dates)
                earlier, day = [], bought + timedelta(days=1)
                while day < first_known and len(earlier) < 2:
                    if is_working_day(day, holidays=holidays):
                        earlier.append(day)
                    day += timedelta(days=1)
                if earlier:
                    used_config_calendar = True
                    future = earlier + future
                if len(future) < 2:
                    raise ValueError("incomplete calendar")
                due.add(future[1])
            except (TypeError, ValueError):
                return "Chưa đủ lịch T+2", "Lịch giao dịch chưa đủ hai phiên sau ngày khớp mua; chờ DNSE bổ sung."
        else:
            day, count = bought, 0
            while count < 2:
                day += timedelta(days=1)
                if is_working_day(day, holidays=holidays):
                    count += 1
            due.add(day)
    if not due:
        return "Chưa có lịch về", "Chưa xác định được đợt khớp của phần cổ đang chờ; chờ lịch DNSE."
    dates = sorted(due)
    short = dates[0].strftime("%d/%m")
    if len(dates) > 1:
        short += "–" + dates[-1].strftime("%d/%m")
    note = f"DỰ KIẾN {short}" if dates[-1] > now.date() else f"T+2 {short} · CHỜ DNSE XÁC NHẬN"
    basis = ("ngày làm việc và lịch nghỉ đã cấu hình (lịch DNSE thiếu phạm vi)"
             if used_config_calendar else "lịch giao dịch DNSE")
    hint = ("Dự kiến T+2 từ ngày khớp mua và " + basis + ": "
            + ", ".join(day.strftime("%d/%m/%Y") for day in dates)
            + ". Chưa phải xác nhận cổ đã về; số CP bán được vẫn theo DNSE.")
    return note, hint


def settlement_note(mode, settle, *, now=None, cycle=None, sellable=0, working_dates=None, holidays=()):
    now = now or datetime.now(VN_TZ)
    if not settle:
        if cycle is not None and mode == "REAL":
            return _settlement_from_fills(cycle, sellable, working_dates, holidays, now)
        return "Chưa có lịch về", "API chưa có ngày/giờ thanh toán cho phần cổ đang chờ."
    try:
        raw = str(settle).strip()
        target = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        has_time = len(raw) > 10
        if mode == "PAPER" and not has_time:
            target = datetime.combine(target.date(), STOCK_SETTLEMENT_RELEASE)
            has_time = True
        target = target.replace(tzinfo=VN_TZ) if target.tzinfo is None else target.astimezone(VN_TZ)
        day = target.strftime("%d/%m")
        if not has_time:
            note = f"DỰ KIẾN {day}" if target.date() > now.date() else f"{day} · CHỜ DNSE XÁC NHẬN"
            return note, f"DNSE chỉ trả ngày {day}, chưa có giờ cổ được phép bán. Căn cứ số CP bán được từ API."
        minutes = math.ceil((target - now).total_seconds() / 60)
        when = target.strftime("%d/%m %H:%M")
        if minutes <= 0:
            return f"{when} · CHỜ CẬP NHẬT", "Đã tới mốc thanh toán; số cổ bán được vẫn chờ dữ liệu tài khoản cập nhật."
        days, minutes = divmod(minutes, 1440)
        hours, minutes = divmod(minutes, 60)
        remaining = f"{days}n {hours}g" if days else f"{hours}g{minutes:02d}p" if hours else f"{minutes}p"
        origin = "PAPER theo lịch mô phỏng" if mode == "PAPER" else "DNSE theo giờ API cung cấp"
        return f"{when} · CÒN {remaining}", f"{origin}: {when}, còn {remaining}; hết giờ không tự xác nhận cổ đã về."
    except (ValueError, TypeError, OverflowError):
        return "Chờ xác nhận lịch về", "Ngày thanh toán chưa hợp lệ; giữ nguyên số cổ bán được từ API."


def position_status(*, symbol, mode, quantity, sellable, settle, price, entry, sl_enabled, sl_price,
                    tp_price, tp_pct, params, decision, normal_enabled, indicator_enabled, paused,
                    protect_mode, normal_state, history_untrusted, pending_close=None, metrics=None, now=None,
                    break_even=None, cycle=None, working_dates=None, holidays=()):
    from .position_em import Milestone, em_status

    details = decision.get("details") or {}
    pending = max(0, quantity - sellable)
    available = f"BÁN ĐƯỢC {sellable:,} CP" + (f" · CHỜ VỀ {pending:,} CP" if pending else "")
    settlement = ""
    if pending:
        note, settlement = settlement_note(mode, settle, now=now, cycle=cycle, sellable=sellable,
                                           working_dates=working_dates, holidays=holidays)
        available += f" · VỀ: {note}"
    stock_status = available
    break_even_text = break_even_caption(break_even, mode)
    available += " · " + break_even_text
    availability = available
    em = em_status(entry=entry, price=price, params=params, details=details, metrics=metrics or {}, ready=bool(decision),
        normal_enabled=normal_enabled, indicator_enabled=indicator_enabled, normal_state=normal_state,
        history_untrusted=history_untrusted, signal=str(decision.get("signal", "")).upper(), sl_price=sl_price)
    sl_hit = sl_enabled and price > 0 and sl_price > 0 and price <= sl_price + 1e-9
    tp_done = bool(details.get("take_profit_done") or (metrics or {}).get("take_profit_done"))
    tp_hit = not tp_done and tp_price > 0 and price + 1e-9 >= tp_price
    sl = "SL TẮT" if not sl_enabled else "SL ĐÃ CHẠM" if sl_hit else "SL BẬT"
    tp = ("TP TẮT" if tp_price <= 0 else "TP ĐÃ BÁN · 1 LƯỢT" if tp_done else
          f"TP {'ĐÃ CHẠM' if tp_hit else 'CHỜ'} +{tp_pct:g}% · bán {params.get('take_profit_sell_pct', 100):g}% GỐC")
    trigger, trigger_policy = "", "AUTO"
    event = str(decision.get("event") or decision.get("reason") or "").upper()
    protection_selected = bool(set(event.split("+")).intersection({
        "NORMAL_PROTECTION", "DYNAMIC_PROTECTION", "PRICE_PROTECTION", "PROTECT_ALERT", "PROTECT_WAITING_SETTLEMENT"}))
    if sl_hit:
        trigger = f"SL ĐÃ CHẠM {_display_price(sl_price)}"
    elif tp_hit and not (em.e_hit and em.e_policy == "AUTO" and params.get("take_profit_sell_pct", 100) < 100):
        trigger = f"TP ĐÃ CHẠM +{tp_pct:g}% @ {_display_price(tp_price)}"
    elif em.e_hit and not (em.hit and (protection_selected or em.e_policy != "AUTO")):
        trigger, trigger_policy = "E CÓ TÍN HIỆU EMA/RSI", em.e_policy
    elif em.hit:
        trigger = f"PROTECT {'SAU ARM' if em.stage == 'ARM' else 'DYNAMIC'} · Đã chạm {_display_price(em.floor)}"
        trigger_policy = em.policy
    order = "Chưa có yêu cầu SELL; tín hiệu chưa phải lệnh đã gửi/khớp."
    line1 = availability
    if pending_close is not None:
        state = pending_close.status.upper()
        short, state_text = {
            "PENDING": ("XẾP HÀNG", "SELL đã xếp hàng, chưa gửi"),
            "WAITING_TOKEN": ("CHỜ OTP", "SELL chờ OTP, chưa gửi"),
            "WAITING_SETTLEMENT": ("CHỜ CỔ", "SELL chờ cổ về, chưa gửi"),
            "SENDING": ("ĐANG GỬI", "SELL đang gửi, chưa xác nhận broker"),
            "WORKING": ("CHỜ KHỚP", "SELL đã gửi, chờ khớp"),
            "PARTIAL": ("KHỚP MỘT PHẦN", "SELL đang khớp một phần"),
            "UNKNOWN": ("CHƯA RÕ", "SELL chưa rõ kết quả, cần đối soát"),
            "CANCEL_PENDING": ("CHỜ HỦY", "SELL chờ xác nhận hủy"),
            "REPLACE_PENDING": ("CHỜ SỬA", "SELL chờ xác nhận sửa"),
            "PAUSED": ("TẠM DỪNG", "SELL đang tạm dừng"),
        }.get(state, (state, f"SELL {state}"))
        progress = f"Khớp {pending_close.filled_quantity:,}/{pending_close.quantity:,} CP"
        order = f"{state_text} · {progress}"
        order_stock = stock_status.split(" · ", 1)[1] if pending and sellable == 0 else stock_status
        if (break_even or {}).get("price"):
            order_stock += " · " + break_even_text
        line1 = f"{order_stock} · SELL {short} · {progress}"
        reasons = set(str(pending_close.reason or "").upper().split("+"))
        source = next((label for key, label in (("STOP_LOSS", "SL"), ("TAKE_PROFIT", "TP"),
            ("INDICATOR_EXIT", "E"), ("SELL_SIGNAL", "E"), ("NORMAL_PROTECTION", "SAU ARM"),
            ("DYNAMIC_PROTECTION", "DYNAMIC"), ("PRICE_PROTECTION", "PROTECT")) if key in reasons), "")
        why = f"THOÁT DO {source}" if source else "BÁN TAY" if pending_close.source in {"MANUAL", "MANUAL_VIKING"} else "YÊU CẦU BÁN"
        summary = f"{why} · {state_text}"
        if paused:
            summary += " · TỰ BÁN TẠM DỪNG"
    elif trigger:
        if paused:
            summary = f"{trigger} · TỰ BÁN TẠM DỪNG; chưa tạo SELL"
        elif sellable < 100:
            summary = f"{trigger} · Chờ cổ bán được; chưa tạo SELL"
        elif trigger_policy == "ALERT":
            summary = f"{trigger} · Chỉ báo theo ALERT; chưa tạo SELL"
        else:
            summary = f"{trigger} · Chưa có yêu cầu SELL"
    else:
        milestones = list(em.milestones)
        if sl_enabled and price > sl_price > 0:
            gap = price - sl_price
            milestones.append(Milestone("SL", sl_price, gap,
                f"GẦN SL {_display_price(sl_price)} · Giá {_display_price(price)} · Còn {_display_price(gap)}đ/CP"))
        if not tp_done and tp_price > price > 0:
            gap = tp_price - price
            milestones.append(Milestone("TP", tp_price, gap,
                f"TP CHỜ +{tp_pct:g}% @ {_display_price(tp_price)} · Còn {_display_price(gap)}đ/CP"))
        priority = {"SL": 0, "TP": 1, "DYNAMIC": 2, "ARM": 3, "START": 4}
        nearest = min(milestones, key=lambda item: (item.distance, priority.get(item.name, 5))) if milestones and price > 0 else None
        summary = em.focus if em.blocked or nearest is None else nearest.summary
        if not normal_enabled and not indicator_enabled and not sl_enabled and tp_price <= 0:
            summary = "CHƯA BẬT QUẢN LÝ THOÁT · Theo dõi vị thế"
        if paused:
            summary += " · TỰ BÁN TẠM DỪNG"
    sl_detail = f"SL {_display_price(sl_price)} · {sl}" if sl_enabled else sl
    tp_detail = f"TP {_display_price(tp_price)} · {tp}" if tp_price > 0 else tp
    if sl_enabled and not sl_hit and price > sl_price > 0:
        sl_detail += f" (cách {_display_price(price - sl_price)}đ)"
    if tp_price > 0 and not tp_hit and price > 0:
        tp_detail += f" (còn {_display_price(tp_price - price)}đ)"
    marks = details.get("indicators") or {}
    evidence = []
    if indicator_enabled and params.get("sell_signal_use_ema", True):
        fast, slow = finite(marks.get("sell_ema_fast")), finite(marks.get("sell_ema_slow"))
        if fast is not None and slow is not None:
            evidence.append(f"EMA {params.get('sell_ema_fast', 3)}/{params.get('sell_ema_slow', 6)}: "
                            f"{_display_price(fast)} {'<' if fast < slow else '>' if fast > slow else '='} {_display_price(slow)}")
    if indicator_enabled and params.get("sell_signal_use_rsi", True):
        rsi, previous = finite(marks.get("rsi")), finite(marks.get("rsi_previous"))
        if rsi is not None and previous is not None:
            evidence.append(f"RSI{params.get('rsi_period', 14)}: {previous:.2f} → {rsi:.2f}")
    hints = [f"{symbol} · {mode} · GIỮ {quantity:,} CP · Giá {_display_price(price)} / vốn {_display_price(entry)}",
             availability, settlement, order, em.line, f"{sl_detail} · {tp_detail}", " · ".join(evidence), em.hint, summary]
    hints.append("Giá hòa vốn do " + ("DNSE" if mode == "REAL" else "sổ PAPER")
                 + " cung cấp cho vị thế này; khác giá vốn, gồm cơ sở chi phí. Giá hiển thị làm tròn đến đồng; PnL dùng phần lẻ API.")
    hints.append("BÁN ĐƯỢC là số cổ tài khoản cho phép bán hiện tại, không phải lượng đã bán hay tín hiệu SELL. "
                 "CHỜ VỀ là phần chưa khả dụng để bán; DỰ KIẾN T+2 từ khớp mua không xác nhận cổ đã về.")
    if paused:
        hints.insert(4, "TỰ BÁN TẠM DỪNG: chỉ báo; lệnh đã gửi cần đối soát/hủy riêng.")
    # EM details can already contain the focus shown in the third row line.
    # Preserve all distinct reasons and prices without repeating paragraphs.
    hint_lines = dict.fromkeys(line for block in hints for line in block.splitlines() if line)
    return "\n".join((line1, em.line, summary)), "\n".join(hint_lines)


def compact_position_reason(text):
    """Keep settlement visible before a long, fitted preview reason."""
    availability, _em, summary = text.splitlines()
    urgent = any(word in (availability + " " + summary).upper()
                 for word in ("SELL", "ĐÃ CHẠM", "TẠM DỪNG", "CÓ TÍN HIỆU"))
    compact = availability.replace("BÁN ĐƯỢC ", "Có thể bán ").replace("CHỜ VỀ ", "Chờ về ").replace("CÒN", "Còn")
    parts = compact.split(" · ")
    order_parts = [part for part in parts if part.startswith(("SELL ", "Khớp "))]
    settlement_parts = [part for part in parts if part.startswith("VỀ:")]
    quantity_status = compact.split(" · HÒA VỐN", 1)[0]
    if quantity_status.startswith("Có thể bán 0 CP · Chờ về "):
        quantity_status = quantity_status.replace("Có thể bán 0 CP · Chờ về ", "Chờ cổ về: ", 1)
    reason = " · ".join(order_parts) if order_parts else summary if urgent else quantity_status
    if settlement_parts:
        date = settlement_parts[0]
        reason = reason.replace(" · " + date, "")
        reason = date + " · " + reason
    return reason, urgent


def preview_position_status(view, symbol, status):
    """Use the same position status as the table, independently of a BUY draft."""
    from .account_money import displayed_account_snapshot
    from .view import _price_unit
    from ..trading.portfolio import account_price
    from ..trading.position_controls import position_exit_params, exit_stage_policy
    from ..trading.orders import FINAL_STATUSES
    from ..trading.validation import decision_is_fresh, decisions_for_mode

    if not hasattr(view, "snapshots"):
        return None
    mode = str(view.mode.get()).upper()
    _, rows, _ = displayed_account_snapshot(view, mode)
    matches = [row for row in rows if str(row.get("symbol", row.get("instrumentId", ""))).upper() == symbol
               and _number(row.get("openQuantity", row.get("quantity", 0))) > 0]
    if not matches:
        return None
    store = getattr(view, "trade_state", None)
    primary = decisions_for_mode(status, mode, default_paper=getattr(view.settings, "paper_mode", True)).get(symbol) or {}
    target = (primary.get("details") or {}).get("trade_id")
    active = store.get(target) if store and target else store.active_for(symbol, mode) if store else None
    siblings = getattr(store, "active_positions", None)
    if active and (active.independent_entry or callable(siblings) and len(siblings(symbol, mode)) > 1):
        from ..trading.position_book import position_rows
        matches = [row for row in position_rows(rows, store.list_cycles(), mode)
                   if row.get("tradeId") == active.id]
        if not matches:
            return None
    # Multiple loan packages can hold the same symbol. Pick the exact cycle,
    # never combine settlement and SELL progress from different packages.
    row = next((row for row in matches if active and (
        str(row.get("tradeId", row.get("positionId", ""))) == active.id or
        getattr(active, "loan_package_id", "") and str(row.get("loanPackageId", "")) == active.loan_package_id)), matches[0])
    row_id = str(row.get("tradeId", row.get("positionId", "")))
    cycle = store.get(row_id) if store and row_id else None
    if cycle and (cycle.symbol != symbol or cycle.execution_mode != mode):
        cycle = None
    if cycle is None and active and (not row.get("loanPackageId") or str(row["loanPackageId"]) == active.loan_package_id):
        cycle = active
    trade_id = cycle.id if cycle else row_id
    rule_store = getattr(view, "rule_state", None)
    metrics = rule_store.position_metrics(symbol, trade_id) if rule_store and trade_id else {}
    from ..trading.position_book import position_decision
    decision = position_decision(primary, trade_id) or {}
    if not decision_is_fresh(decision, symbol, mode) or (
            (decision.get("details") or {}).get("trade_id") not in {None, "", trade_id}):
        decision = {}
    details = decision.get("details") or {}
    params = position_exit_params(view.settings.rule_parameters, cycle)
    entry = account_price(row, row.get("costPrice", row.get("averagePrice", 0)))
    tick = (status.get("ticks") or {}).get(symbol) or {}
    price = _price_unit(next((tick.get(key) for key in ("price", "lastPrice", "matchPrice", "expected_price", "bid", "ask") if tick.get(key)), 0))
    price = price or account_price(row, row.get("marketPrice", row.get("price", 0))) or entry
    modes = set(cycle.em_modes if cycle else ())
    sl_enabled = bool(cycle and cycle.sl_enabled)
    sl_pct = -abs(cycle.sl_value) if cycle and cycle.sl_mode == "PERCENT" and cycle.sl_value else _number(
        params.get("reentry_sl_pct" if cycle and cycle.is_reentry else "initial_sl_pct", -3.5))
    sl_price = (cycle.sl_value if cycle and cycle.sl_mode == "PRICE" and cycle.sl_value > 0 else entry * (1 + sl_pct / 100)) if sl_enabled else 0
    tp_pct, tp_price = 0, 0
    if cycle and cycle.tp_mode == "PRICE" and cycle.tp_value > 0:
        tp_price = cycle.tp_value
        tp_pct = (tp_price / entry - 1) * 100 if entry > 0 else 0
    elif (cycle and cycle.tp_mode == "PERCENT" and cycle.tp_value > 0) or "TP" in modes:
        tp_pct = cycle.tp_value if cycle.tp_mode == "PERCENT" and cycle.tp_value > 0 else _number(params.get("take_profit_pct", 7))
        tp_price = entry * (1 + tp_pct / 100)
    paused = bool(cycle and (not cycle.auto_sell_enabled or not cycle.bot_trade_enabled))
    stage = str(details.get("protection_stage", "ARM"))
    policy = "ALERT" if paused else exit_stage_policy(params, cycle, stage)
    normal_state = str(details.get("normal_state", "WAIT") or "WAIT").upper()
    if "NORMAL" not in modes:
        normal_state = "OFF"
    elif metrics.get("normal_protection_done") and not (params.get("normal_repeat_enabled") and _number(params.get("normal_sell_pct", 100)) < 100):
        normal_state = "DONE"
    queue = getattr(view, "queue", None)
    pending = next((item for item in queue.list_all() if item.execution_mode == mode and item.action == "CLOSE"
                    and item.status.upper() not in FINAL_STATUSES and (
                        item.trade_id == trade_id or not item.trade_id and item.symbol == symbol)), None) if queue else None
    if pending and pending.status.upper() == "WAITING_SETTLEMENT" and str((pending.details or {}).get("event", pending.reason)) in {
            "NORMAL_PROTECTION", "DYNAMIC_PROTECTION", "PRICE_PROTECTION"}:
        normal_state = "T+2"
    untrusted = metrics.get("price_history_verified") is False or (
        "peak_profit_pct" in metrics and metrics.get("market_data_policy") != "G1_MATCH_V1")
    return position_status(symbol=symbol, mode=mode, quantity=int(_number(row.get("openQuantity", row.get("quantity", 0)))),
        sellable=int(_number(row.get("tradeQuantity", row.get("sellableQuantity", 0)))), settle=row.get("settleDate"),
        price=price, entry=entry, sl_enabled=sl_enabled, sl_price=sl_price, tp_price=tp_price, tp_pct=tp_pct,
        params=params, decision=decision, normal_enabled="NORMAL" in modes, indicator_enabled="IND_EXIT" in modes,
        paused=paused, protect_mode=policy, normal_state=normal_state, history_untrusted=untrusted,
        metrics=metrics, pending_close=pending, break_even=position_break_even(row, mode), cycle=cycle,
        working_dates=status.get("working_dates"), holidays=getattr(view.settings, "trading_holidays", ()))
