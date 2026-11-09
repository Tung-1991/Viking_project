"""Display hypothetical BUY values without presenting them as actual holdings."""
from datetime import datetime

from .. import config
from ..trading.buy_watch_preview import positive, reference_price, reference_levels
from ..trading.market import VN_TZ
from ..rules.protection import sale_quantity
from .view import _compact_vnd, _display_price


def _money(value):
    return f"{value / 1000:+,.1f}K"


def reference_cells(item, params, fee_rate):
    watch = item.details.get("buy_watch") or {}
    simulation = watch.get("simulation") or {}
    levels = reference_levels(item, params)
    entry, basis = reference_price(item)
    current = positive(simulation.get("last_price"))
    quantity = item.quantity
    mode = item.execution_mode
    buy_rate = config.PAPER_BUY_FEE_RATE if mode == "PAPER" else fee_rate(item.symbol, "BUY")
    sell_rate = config.PAPER_SELL_FEE_RATE + config.PAPER_SELL_TAX_RATE if mode == "PAPER" else fee_rate(item.symbol, "SELL")
    fallback = buy_rate is None or sell_rate is None
    buy_rate = config.DEFAULT_BUY_FEE_PCT / 100 if buy_rate is None else buy_rate
    if sell_rate is None:
        sell_rate = (config.DEFAULT_SELL_FEE_PCT + config.DEFAULT_SELL_TAX_PCT) / 100
    elif mode == "REAL":
        sell_rate += config.DEFAULT_SELL_TAX_PCT / 100
    buy_fee = entry * quantity * 1000 * buy_rate
    sell_fee = (current or entry) * quantity * 1000 * sell_rate
    basis_text = {"LO_GOC": "LO gốc", "GIA_TIN_HIEU": "giá tín hiệu gốc",
                  "LO_GIA_DINH": "LO do Ngài chọn", "GIA_BAT_DAU_THEO_DOI": "giá khi bắt đầu theo dõi"}.get(basis, "chưa có giá")
    price_text = f"LO GĐ {_display_price(entry)}" if entry else "LO GĐ: CHỜ GIÁ"
    targets, marks = [], []
    if entry:
        targets.append(f"SL {levels['sl_pct']:+g}% {_money((levels['sl'] - entry) * quantity * 1000)} @ {_display_price(levels['sl'])}"
                       if levels["sl"] else "SL OFF")
        tp_quantity = sale_quantity(quantity, quantity, float(params.get("take_profit_sell_pct", 100)) / 100, "ORIGINAL")
        targets.append(f"TP {levels['tp_pct']:+g}% {_money((levels['tp'] - entry) * tp_quantity * 1000)} @ {_display_price(levels['tp'])}"
                       if levels["tp"] else "TP OFF")
        if levels["normal"]:
            marks.append(f"ARM {_display_price(levels['arm'])}" if levels["arm"] else "ARM OFF")
            start = (_display_price(levels["start"]) if levels["start"] else "CHỜ ATR") if levels["start_enabled"] else "CÓ LÃI"
            marks.append(f"START {start}" if levels["dynamic"] else "DYN OFF")
            targets.append(f"PROTECT GĐ {levels['stage']} @ {_display_price(levels['protect'])}" if levels["protect"] else "PROTECT GĐ · " + " · ".join(marks))
        else:
            targets.append("PROTECT OFF")
    else:
        targets = ["GIẢ ĐỊNH · CHỜ GIÁ LO", "Chuột phải → Giá LO giả định…"]
    risk, reward = abs(levels["sl_pct"]), levels["tp_pct"]
    rr = (f"R {risk:.2f}% · E {reward:.2f}%" + (f" · 1:{reward / risk:.2f}" if risk and reward else "")) if entry else "CHỜ GIÁ LO"
    high, low = positive(simulation.get("high_price")) or entry, positive(simulation.get("low_price")) or entry
    extrema = ""
    if entry:
        extrema = (f"MAE GĐ {(low / entry - 1) * 100:+.2f}% · {_display_price(low)} · {_money((low - entry) * quantity * 1000)}\n"
                   f"MFE GĐ {(high / entry - 1) * 100:+.2f}% · {_display_price(high)} · {_money((high - entry) * quantity * 1000)}")
    pnl_text = "PnL GĐ · CHỜ GIÁ KHỚP G1"
    if entry and current:
        pnl = (current - entry) * quantity * 1000 - buy_fee - sell_fee
        pnl_text = f"PnL GĐ {_money(pnl)} ({pnl / (entry * quantity * 1000) * 100:+.2f}%)"
    pnl_text += "\n" + extrema if extrema else "\nChọn giá LO để bắt đầu theo dõi"
    hit = []
    if current and entry:
        if levels["sl"] and current <= levels["sl"]:
            hit.append("CHẠM SL")
        if levels["tp"] and current >= levels["tp"]:
            hit.append("CHẠM TP")
        if levels["protect"] and current <= levels["protect"]:
            hit.append("CHẠM PROTECT")
    expiry = (datetime.fromtimestamp(float(watch["visible_until"]), VN_TZ).strftime("%d/%m %H:%M")
              if watch.get("visible_until") else "CHỜ LỊCH")
    observed = simulation.get("started_at")
    period = datetime.fromtimestamp(float(observed), VN_TZ).strftime("%d/%m %H:%M:%S") if observed else "chưa có mẫu giá hợp lệ"
    basis_hint = f"GIẢ ĐỊNH {quantity:,} CP @ LO {_display_price(entry)} ({basis_text})."
    passive_hint = "Chỉ tham khảo; không có cổ thật, không giữ vốn/lượt, không tự BUY/SELL."
    observation_hint = (f"MAE/MFE: các mẫu khớp G1 từ {period}, lưu qua khởi động lại.\n"
                        "Không lấy đỉnh/đáy cả ngày hoặc bù lịch sử; 0% là mốc LO giả định.")
    pnl_hint = "PnL nếu bán toàn bộ, sau phí/thuế dự kiến; MAE/MFE trước phí."
    fee_hint = (f"Phí mua ~{_compact_vnd(buy_fee)} · bán ~{_compact_vnd(sell_fee)}."
                + (" Dùng phí dự phòng; chờ DNSE." if fallback else ""))
    hint = "\n".join((basis_hint, passive_hint, observation_hint, pnl_hint, fee_hint, f"Lưu đến {expiry}."))
    column_hints = {
        "Targets": "\n".join(filter(None, (basis_hint, "\n".join(targets), " · ".join(marks), passive_hint))),
        "PnL_MAE_MFE": "\n".join((basis_hint, pnl_text, observation_hint, pnl_hint, passive_hint)),
        "CostInfo": "\n".join((basis_hint, fee_hint, f"Lưu đến {expiry}.", passive_hint)),
        "RR": "\n".join((basis_hint, rr, passive_hint)),
    }
    return dict(price_text=price_text, targets="\n".join(targets), rr=rr, pnl=pnl_text,
                cost=(f"MUA GĐ ~{_compact_vnd(buy_fee)}\nBÁN GĐ ~{_compact_vnd(sell_fee)}\nLƯU ĐẾN {expiry}" if entry else f"CHỜ GIÁ LO\nLƯU ĐẾN {expiry}"),
                activation=" · ".join(marks), hint=hint, basis_hint=basis_hint, passive_hint=passive_hint,
                column_hints=column_hints, hits=" · ".join(hit), expiry=expiry)
