"""Read-only explanations of a crossing's linked order; never repair rule state."""
from ..trading.orders import FINAL_STATUSES


ENTRY_STATUS_HELP = (
    "Trạng thái lệnh/vị thế:\n"
    "ĐANG GIỮ: đã có cổ. VD: HDB còn 200 CP.\n"
    "Khi đang giữ và MAX ≥ 2 còn lượt: CHỜ MUA THÊM hoặc EMA ĐẠT · MUA THÊM.\n"
    "EMA đạt chỉ xác nhận cổng EMA; mua thêm vẫn cần RSI, vốn, giờ mua và các khóa.\n"
    "BUY CHỜ KHỚP: lệnh mua chưa xong. VD: khớp 100/300 CP.\n"
    "KIỂM TRA LỆNH: chưa rõ kết quả gửi. VD: gửi 200 CP mất phản hồi; chặn gửi trùng.\n"
    "Khi chưa có vị thế/lệnh mua đang chạy, ô này giải thích EMA:\n"
    "P2: ✓ xanh = EMA đã cắt hợp lệ, còn lượt mua; × đỏ = chưa có lần cắt hợp lệ; = vàng = đã có lệnh hoặc đủ lượt mua.\n"
    "Màu P2 không phụ thuộc BOT ON/OFF, giờ mua, RSI hay vốn; các kiểm tra đó vẫn áp dụng trước khi đặt lệnh.\n"
    "ĐẠT: lần cắt lên còn hợp lệ, chưa dùng; BUY còn RSI, giờ mua, vốn và các khóa.\n"
    "CHỜ LÊN: đợi cắt lên. CHỜ XUỐNG: cần xuống rồi mới cắt lên.\n"
    "ĐÃ MUA / ĐÃ BÁN: lần cắt đã dùng khi BUY khớp hoặc SELL hết cổ; SELL một phần còn cổ giữ bộ nhớ. HẾT HẠN: cần cắt lên mới.\n"
    "OFF: tắt điều kiện cắt. THIẾU DỮ LIỆU / CHỜ: chưa xác nhận được điều kiện EMA.\n"
    "LỆNH CŨ CHƯA RÕ: dấu đã dùng của bản cũ thiếu bằng chứng khớp, không khẳng định có lệnh chờ."
)


def p2_scale_in_available(checks, order_status):
    """A holding can expose its next entry without implying sufficient cash."""
    from ..rules.observations import finite
    used, maximum = finite(checks.get("entry_orders_used")), finite(checks.get("entry_orders_max"))
    return bool(order_status.get("label") == "ĐANG GIỮ"
                and maximum is not None and maximum >= 2
                and used is not None and used < maximum
                and checks.get("scale_in_allowed")
                and checks.get("entry_orders_available") is not False
                and not checks.get("pending_buy"))


def p2_entry_status(evidence, checks, order_status, *, ema_ready):
    """Summarize EMA and remaining entries, independently of execution guards."""
    used, maximum = checks.get("entry_orders_used"), checks.get("entry_orders_max")
    from ..rules.observations import finite
    used, maximum = finite(used), finite(maximum)
    holding = order_status.get("label") == "ĐANG GIỮ"
    if (checks.get("entry_orders_available") is False or checks.get("pending_buy")
            or order_status and not holding
            or holding and (maximum is None or maximum <= 1 or not checks.get("scale_in_allowed"))
            or evidence.get("used")
            or used is not None and maximum is not None and maximum > 0 and used >= maximum):
        count = f" {int(used)}/{int(maximum)}" if used is not None and maximum is not None else ""
        count = "" if holding and not used else count
        return "=", "wait", f"Đã có lệnh/vị thế hoặc đủ lượt mua{count}."
    if ema_ready:
        return "✓", "ok", "EMA đã cắt hợp lệ, còn lượt mua."
    return "×", "down", "Chưa có lần cắt EMA hợp lệ."


def preview_entry_context(view, symbol, book):
    """Current orders/holdings are independent of which old EMA cross they used."""
    from .account_money import displayed_account_snapshot
    from ..rules.observations import finite
    queue = getattr(view, "queue", None)
    read_orders = getattr(queue, "list_all", None)
    orders = [order for order in (read_orders() if callable(read_orders) else ())
              if order.symbol == symbol and order.execution_mode == book and order.side == "BUY"
              and order.status not in FINAL_STATUSES]
    if orders:
        quantity = sum(order.quantity for order in orders)
        filled = sum(order.filled_quantity for order in orders)
        uncertain = any(order.status == "UNKNOWN" for order in orders)
        return dict(label="KIỂM TRA LỆNH" if uncertain else "BUY CHỜ KHỚP", role="wait",
                    count=f"KHỚP {filled:,}/{quantity:,}", info=f"CÒN {max(0, quantity-filled):,} CP",
                    hint="\n".join(f"{symbol} · BUY #{order.id[:8]} · {order.status} · "
                                   f"khớp {order.filled_quantity:,}/{order.quantity:,} CP." for order in orders)
                         + "\nĐang có lệnh mua; không coi điều kiện EMA là quyền gửi thêm lệnh.")
    _, positions, _ = displayed_account_snapshot(view, book)
    matches = [row for row in positions
               if str(row.get("symbol", row.get("instrumentId", ""))).upper() == symbol
               and (finite(row.get("openQuantity", row.get("quantity", 0))) or 0) > 0]
    if not matches:
        return {}
    quantity = sum(int(finite(row.get("openQuantity", row.get("quantity", 0))) or 0) for row in matches)
    sellable = sum(max(0, int(finite(row.get("tradeQuantity", row.get("sellableQuantity", 0))) or 0)) for row in matches)
    return dict(label="ĐANG GIỮ", role="muted", count=f"{quantity:,} CP",
                info=f"BÁN ĐƯỢC {sellable:,} CP",
                hint=f"{symbol} · {book}: đang giữ {quantity:,} CP, bán được {sellable:,} CP.\n"
                     "Bán được là khối lượng tài khoản cho phép bán hiện tại; không phải đã bán "
                     "hoặc đang có tín hiệu SELL. Lịch cổ về xem thông tin vị thế bên dưới.\n"
                     "Các chỉ báo EMA/RSI là mẫu đang quan sát. Mua thêm còn phụ thuộc hạn mức/lượt BUY, "
                     "vốn, giờ mua và các khóa. Có vị thế không chứng minh một lần cắt cụ thể đã được dùng.")


def cross_order_status(evidence, *, symbol="", book="", orders=(), cycles=()):
    used = bool(evidence.get("used"))
    if used and evidence.get("used_phase") == "FILLED":
        side = evidence.get("used_side", "BUY")
        return {"label": "ĐÃ BÁN" if side == "SELL" else "ĐÃ MUA", "role": "muted",
                "hint": "Lần cắt đã dùng khi lệnh có khớp thực tế. LO hủy khớp 0 không tiêu thụ EMA."}

    # A holding in the same symbol is insufficient: require the original
    # intent's exact book, watch and crossing, plus its ledger entry for a fill.
    matches = []
    for order in orders:
        saved = order.details.get("session_ema_cross") or {}
        if (order.symbol != symbol or order.execution_mode != book or order.side != "BUY"
                or not evidence.get("watch_id") or not evidence.get("cross_id")
                or saved.get("watch_id") != evidence["watch_id"]
                or saved.get("cross_id") != evidence["cross_id"]
                or evidence.get("used_order_id") and order.id != evidence["used_order_id"]):
            continue
        matches.append(order)
    accounted = {(cycle.id, order_id) for cycle in cycles
                 if cycle.symbol == symbol and cycle.execution_mode == book and cycle.entry_quantity > 0
                 for order_id in cycle.entry_order_ids}
    for order in matches:
        if (order.filled_quantity > 0 and (order.trade_id, order.id) in accounted
                and not order.details.get("fill_accounting_reconcile_required")
                and not order.details.get("unaccounted_fill_quantity")):
            return {"label": "ĐÃ MUA", "role": "muted",
                    "hint": f"BUY #{order.id[:8]} đã ghi nhận khớp {order.filled_quantity:,} CP trong sổ vị thế. "
                            "Lần cắt này đã dùng để mua; phí thực thu được xác nhận riêng."}
    active = [order for order in matches if order.status not in FINAL_STATUSES]
    if len(active) == 1:
        order = active[0]
        if order.status == "UNKNOWN" or order.details.get("fill_accounting_reconcile_required"):
            label = "LỆNH CHƯA RÕ"
            hint = "Chưa xác nhận được kết quả lệnh gốc; giữ chống gửi BUY trùng."
        elif order.status in {"PENDING", "WAITING_TOKEN", "PAUSED"}:
            label = "BUY ĐÃ XẾP"
            hint = "BUY mới nằm trong hàng đợi, chưa xác nhận khớp; chưa tiêu thụ lần cắt."
        else:
            label = "BUY CHỜ KHỚP"
            hint = "BUY đang xử lý, chưa có khớp được ghi vào sổ vị thế; giữ chống gửi trùng."
        return {"label": label, "role": "wait", "hint": f"BUY #{order.id[:8]}: {hint}"}
    if used:
        return {"label": "LỆNH CŨ CHƯA RÕ", "role": "muted",
                "hint": "Dấu đã dùng của bản cũ thiếu bằng chứng khớp lệnh gốc. "
                        "Chưa thể xác nhận đã mua hoặc cho dùng lại tín hiệu; cần ID lệnh và khớp tương ứng."}
    return {}
