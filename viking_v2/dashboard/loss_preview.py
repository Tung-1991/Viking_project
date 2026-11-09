"""Compact presentation of the ledger's loss lock; no trading-state writes."""
from datetime import datetime
import math

from ..trading.market import VN_TZ


def loss_lock_key(symbol, mode, params):
    return (str(symbol).strip().upper(), str(mode).upper(),
            int(params.get("loss_lock_count", 3)), float(params.get("loss_lock_hours", 24)),
            str(params.get("loss_lock_mode", "TIMED")).upper())


def loss_lock_kwargs(key):
    return dict(threshold=key[2], lock_hours=key[3], lock_mode=key[4])


def loss_lock_caption(status, key, *, now):
    symbol, mode, limit, hours, lock_mode = key
    title = f"{symbol} · {mode}"
    if not isinstance(status, dict):
        return f"LỖ --/{limit} · CHỜ", title + "\nĐang đọc chuỗi lỗ từ sổ.", False
    if status.get("error"):
        return f"LỖ --/{limit} · LỖI", title + "\nKhông đọc được khóa lỗ; chưa cho mở khóa.", False
    locked = bool(status["locked"])
    text = f"LỖ {status['streak']}/{status['threshold']}"
    hint = title + "\nChuỗi lượt đóng lỗ liên tiếp sau phí; một vị thế chỉ đếm một lượt."
    if status["mode"] == "BLOCK":
        text += " · KHÓA" if locked else " · TAY"
        hint += "\nKhóa hẳn phải mở tay; đổi cấu hình giờ không xóa khóa đã lưu."
    elif locked:
        until = status.get("until")
        if until is None:
            text += " · KHÓA"
            hint += "\nĐang khóa nhưng chưa lưu đủ mốc thời gian; không dựng giờ hết khóa."
        elif until <= now:
            text += " · CHỜ"
            locked = False
        else:
            minutes = math.ceil((until - now) / 60)
            hours_left, minute_part = divmod(minutes, 60)
            clock = (f"{hours_left}h" + (f"{minute_part:02d}" if minute_part else "")
                     if hours_left else f"{minute_part}p")
            text += f" · {clock}"
            start = datetime.fromtimestamp(status["started_at"], VN_TZ).strftime("%d/%m/%Y %H:%M:%S")
            end = datetime.fromtimestamp(until, VN_TZ).strftime("%d/%m/%Y %H:%M:%S")
            hint += f"\nKhóa từ {start}\nTự hết lúc {end} (giờ Việt Nam)."
    else:
        text += f" · {hours:g}h"
    hint += "\nMở khóa chỉ xóa chuỗi/khóa của mã và sổ này; không reset thống kê."
    hint += "\nVẫn cần BOT ON và đủ điều kiện mua; không gửi lại lệnh mua cũ."
    return text, hint, locked
