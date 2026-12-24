"""Render synthetic Telegram examples through the actual formatters; never send a message."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
if __name__ == "__main__":
    import dotenv
    dotenv.load_dotenv = lambda *_a, **_k: False

from viking_v2.connections.telegram import SignalTelegramService
from viking_v2.models import OrderIntent, TradeCycle
from viking_v2.services.signal_tracking import digest_message
from viking_v2.trading.market import VN_TZ


CLOCK = datetime(2026, 10, 16, 9, 17, tzinfo=VN_TZ)


class SampleClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return CLOCK.astimezone(tz) if tz else CLOCK.replace(tzinfo=None)


class SampleClient:
    def __init__(self):
        self.sent = []

    def send_message(self, chat_id, text):
        self.sent.append(text)


def samples() -> list[tuple[str, str]]:
    """Only synthetic symbols/prices and an in-memory client; no account/runtime reads."""
    client = SampleClient()
    service = SignalTelegramService(client, chat_id="SAMPLE_OFFLINE")
    result = []
    break_even = {"price": 22.72, "source": "DNSE"}  # Synthetic broker field, not calculated from PnL.

    def capture(label, method, **kwargs):
        if method.__name__ in {"notify_dynamic_started", "notify_protect_armed", "notify_protect_alert",
                               "notify_exit_wait", "notify_sell_request", "notify_indicator_exit_alert", "notify_external_sell"}:
            kwargs["break_even"] = break_even
        before = len(client.sent)
        assert method(**kwargs)
        assert len(client.sent) == before + 1
        result.append((label, client.sent[-1]))

    at = CLOCK.isoformat()
    marks = {"buy_ema_fast_period": 3, "buy_ema_slow_period": 6, "buy_ema_fast": 22.64,
             "buy_ema_slow": 22.57, "rsi_period": 14, "rsi": 62.7, "rsi_previous": 59.45}
    buy_context = {"ema_enabled": True, "rsi_enabled": True, "indicators": marks}
    with patch("viking_v2.connections.telegram.datetime", SampleClock):
        capture("BUY kỹ thuật", service.notify_technical_buy, symbol="HDB", price=22.65,
                market_state="UPTREND", indicators=marks, ema_enabled=True, rsi_enabled=True,
                execution_mode="REAL", observed_at=at)
        capture("Mất BUY", service.notify_buy_lost, symbol="HDB", price=22.4,
                indicators={**marks, "buy_ema_fast": 22.56, "rsi": 58.2},
                ema_enabled=True, rsi_enabled=True, execution_mode="REAL", observed_at=at)
        capture("Tín hiệu khi đang giữ cổ", service.notify_technical_buy, symbol="HDB", price=22.65,
                market_state="UPTREND", indicators=marks, ema_enabled=True, rsi_enabled=False,
                execution_mode="REAL", observed_at=at, position_context={"held_quantity": 300,
                    "break_even": break_even,
                    "bought_quantity": 400, "sold_quantity": 100, "sellable_quantity": 300,
                    "pending_sell_quantity": 0, "entry_orders_used": 1, "entry_orders_max": 1})
        capture("BUY đã gửi", service.notify_buy_progress,
                intent=OrderIntent("demo-buy-01", "HDB", "BUY", 400, "LO", limit_price=22.65,
                                   execution_mode="REAL", status="WORKING"))
        for status, filled, label in [("WORKING", 0, "BUY MARKET chờ khớp"),
                                      ("FILLED", 300, "BUY MARKET khớp đủ")]:
            intent = OrderIntent("demo-cts-01", "CTS", "BUY", 300, "MARKET", source="BOT",
                                 execution_mode="REAL", status=status, reason="ENTRY_BUY",
                                 filled_quantity=filled, broker_order_id="DEMO-CTS",
                                 broker_filled_quantity=filled, broker_notional_logged=filled * 21_150,
                                 created_at=CLOCK.timestamp(), details={
                                     "signal_price": 21.15, "reservation_price": 22.6,
                                     "broker_order_type": "MTL" if filled else "MARKET",
                                     "order_signal": {**buy_context, "indicators": {**marks,
                                         "buy_ema_fast": 20.5036, "buy_ema_slow": 20.1521,
                                         "rsi": 55.11, "rsi_previous": 47.70}}})
            capture(label, service.notify_buy_progress, intent=intent, observed_at=CLOCK.timestamp())
        for status, filled, label in [("PARTIAL", 200, "BUY khớp một phần"),
                                      ("FILLED", 400, "BUY khớp đủ"),
                                      ("CANCELLED", 0, "BUY bị hủy, chưa mua được"),
                                      ("UNKNOWN", 0, "Lệnh chưa rõ kết quả"),
                                      ("WAITING_REMAINDER", 200, "Chờ mua nốt phần dư")]:
            intent = OrderIntent(id="demo-buy-01", symbol="HDB", side="BUY", quantity=400,
                                 order_type="LO", limit_price=22.65, source="BOT", execution_mode="REAL",
                                 reason="ENTRY_BUY", filled_quantity=filled, status=status,
                                 broker_order_id="DEMO-HDB", broker_filled_quantity=filled,
                                 broker_notional_logged=filled * 22_600, created_at=CLOCK.timestamp(),
                                 details={"signal_price": 22.65, "order_signal": buy_context})
            capture(label, service.notify_buy_progress, intent=intent, observed_at=CLOCK.timestamp())
        capture("DYNAMIC bắt đầu START", service.notify_dynamic_started, symbol="HDB", execution_mode="REAL",
                price=22.15, entry_price=22.65, mfe_pct=(23.45 / 22.65 - 1) * 100,
                peak_price=23.45, protect_price=23.226,
                start_pct=1.31775, trail_pct=1.91673, policy="ALERT", started_at=CLOCK.timestamp(),
                retention_pct=72, retention_until_pct=5, retention_enabled=True, retention_until_enabled=True)
        capture("Đạt ARM", service.notify_protect_armed, symbol="HDB", execution_mode="REAL", price=24.3,
                entry_price=22.65, mfe_pct=(24.3 / 22.65 - 1) * 100,
                peak_price=24.3, protect_price=23.6196, arm_pct=7,
                policy="AUTO", sellable_quantity=400, armed_at=CLOCK.timestamp())
        base = {"symbol": "HDB", "execution_mode": "REAL", "mfe_pct": (23.45 / 22.65 - 1) * 100,
                "peak_price": 23.45, "protect_price": 23.226, "sell_pct": 33, "dynamic": True,
                "retention_pct": 72, "retention_until_pct": 5, "stage": "DYN", "policy": "ALERT"}
        for number, price, level, prior in [(1, 22.5, 23.226, 0), (2, 21.87, 21.87, 22.5)]:
            capture(f"DYNAMIC ALERT · lượt {number}", service.notify_protect_alert, **base, price=price,
                    protect_step={"number": number, "price": price, "level": level,
                                  "previous_price": prior, "step_pct": 2.8, "repeat": True}, observed_at=at)
        capture("ARM ALERT", service.notify_protect_alert, **{**base, "stage": "ARM", "mfe_pct": 10,
                "peak_price": 24.915, "protect_price": 24.21738}, giveback_pct=2.8, price=24.2, protect_step={
                    "number": 1, "price": 24.2, "level": 24.21738, "previous_price": 0,
                    "step_pct": 2.8, "repeat": True}, observed_at=at)
        capture("DYNAMIC AUTO · đã tạo yêu cầu bán", service.notify_buy_progress,
                intent=OrderIntent("demo-sell-01", "HDB", "SELL", 100, "LO", limit_price=23.2,
                    execution_mode="REAL", status="WORKING", reason="DYNAMIC_PROTECTION", details={
                        "normal_trigger_price": 23.226, "exit_allocation": {"requested_pct": 33,
                            "basis": "ORIGINAL", "held_quantity": 300, "entry_quantity": 300}}))
        for sellable, paused, label in [(0, False, "Chờ cổ về"), (400, True, "Tự bán tạm dừng")]:
            capture(label, service.notify_exit_wait, symbol="HDB", execution_mode="REAL", kind="PROTECT DYN",
                    policy="AUTO", price=23.2, sellable_quantity=sellable, held_quantity=400,
                    peak_price=23.45, protect_price=23.226, observed_at=CLOCK.timestamp(), auto_sell_paused=paused,
                    entry_price=22.65, retention_pct=72, retention_until_pct=5,
                    retention_enabled=True, retention_until_enabled=True)
        capture("E ALERT", service.notify_indicator_exit_alert, symbol="HDB", execution_mode="REAL", price=22.4,
                ema_fast_period=3, ema_slow_period=6, ema_fast=22.56, ema_slow=22.57,
                rsi_period=14, rsi=58.2, rsi_previous=59.45)
        capture("E AUTO · SELL đã gửi", service.notify_buy_progress,
                intent=OrderIntent("demo-exit-01", "HDB", "SELL", 400, "LO", limit_price=22.4,
                                   execution_mode="REAL", status="WORKING", reason="SELL_SIGNAL"))
        for status, filled, label in [("PENDING", 0, "CTS ARM · chờ gửi"),
                                      ("WORKING", 0, "CTS ARM · đã gửi"),
                                      ("FILLED", 100, "CTS ARM · khớp đủ")]:
            financial = dict(entry_price=21.15)
            if filled:
                financial.update(basis=2115000, gross=40000, net=None)
            capture(label, service.notify_buy_progress, sale_financial=financial, intent=OrderIntent(
                "demo-cts-sell", "CTS", "SELL", 100, "MARKET", execution_mode="REAL", source="EM",
                trade_id="DEMO-CTS", status=status, reason="NORMAL_PROTECTION", filled_quantity=filled,
                broker_order_id="CTS-SELL", broker_filled_quantity=filled,
                broker_notional_logged=filled * 21_550, details={"signal_price": 21.55,
                    "broker_order_type": "MTL" if filled else "MARKET",
                    "normal_trigger_price": 21.5784, "normal_repeat_enabled": True,
                    "normal_repeat_step_pct": 2.8, "exit_allocation": {"requested_pct": 33,
                        "basis": "ORIGINAL", "held_quantity": 300, "entry_quantity": 300, "sold_quantity": 0}}))
        for phase in ["ATO", "ATC"]:
            capture(f"CTS E · chờ hết {phase}", service.notify_buy_progress,
                sale_financial=dict(entry_price=21.15), waiting_reason=f"CHỜ HẾT {phase}",
                intent=OrderIntent("demo-cts-e", "CTS", "SELL", 200, "MARKET", source="EM",
                    execution_mode="REAL", status="PENDING", reason="INDICATOR_EXIT",
                    details={"signal_price": 21.5, "exit_allocation": {"requested_pct": 100,
                        "basis": "REMAINING", "held_quantity": 200, "entry_quantity": 300, "sold_quantity": 100}}))
        capture("SELL tự động chờ cổ về · 33%", service.notify_buy_progress,
                intent=OrderIntent("demo-exit-02", "HDB", "SELL", 100, "MARKET", execution_mode="REAL",
                    source="EM", trade_id="DEMO-BUY", status="WAITING_SETTLEMENT", reason="NORMAL_PROTECTION",
                    details={"signal_price": 23.1, "normal_trigger_price": 23.1,
                             "normal_repeat_enabled": True, "normal_repeat_step_pct": 2.8,
                             "exit_allocation": {"requested_pct": 33, "basis": "REMAINING", "held_quantity": 200,
                                                 "entry_quantity": 200, "sold_quantity": 0}}))
        capture("Đồng bộ bán ngoài app", service.notify_external_sell, symbol="HDB", quantity=100,
                price=23.2, remaining_quantity=300)
        cycle = TradeCycle("DEMO-CLOSED", "HDB", execution_mode="REAL", opened_at=CLOCK.timestamp(),
                           em_modes=["NORMAL", "IND_EXIT"], exit_events=["DYNAMIC_PROTECTION", "INDICATOR_EXIT"])
        cycle.record_buy_fill(600, 22.65)
        cycle.record_sell_fill(200, 23.15)
        cycle.record_sell_fill(400, 22.05, closed_at=CLOCK.timestamp())
        from viking_v2.services.position_notifications import closed_sale_context
        closing = OrderIntent("DEMO-SELL", "HDB", "SELL", 400, "MARKET", execution_mode="REAL",
                              trade_id=cycle.id, filled_quantity=400, broker_filled_quantity=400,
                              broker_notional_logged=8_820_000)
        capture("Vị thế đã đóng", service.notify_closed, cycle=cycle, reason="INDICATOR_EXIT",
                closing_sale={**closed_sale_context(cycle, closing), "order_id": closing.id})
        capture("Ngày chốt quyền", service.notify_corporate_action, symbol="HDB", ex_date="2026-10-20",
                execution_mode="REAL")
        capture("Ngày nghỉ", service.notify_market_holiday, holiday_date="2026-10-18", execution_mode="REAL")
        capture("Lỗi hệ thống", service.notify_system_alert, summary="DNSE WS mất kết nối · Đang kết nối lại.",
                execution_mode="REAL", observed_at=CLOCK.timestamp())
        capture("API nến lỗi kéo dài", service.notify_system_alert,
                summary="DNSE API HTTP 500 · GET /price/ohlc · CTS 1D · DAEMON · Chưa phục hồi sau 15 giây.",
                execution_mode="REAL")
        capture("API nến đã phục hồi", service.notify_system_alert,
                summary="DNSE API nến CTS 1D đã trả HTTP 200 · DAEMON · GET /price/ohlc",
                execution_mode="REAL", severity="RECOVERED")
        capture("Gom tín hiệu BUY / mất BUY", service.notify_technical_digest, notices=[{
            "id": f"sample-{category}", "symbol": "HDB", "execution_mode": mode, "category": category,
            "payload": {"price": 22.4, "indicators": {**marks, "rsi": rsi}, "ema_enabled": True,
                        "rsi_enabled": True, "observed_at": at}}
            for category, mode, rsi in [("blocked_buy", "REAL", 62.7), ("buy_lost", "PAPER", 58.2)]])
    return result


def render() -> str:
    entry = CLOCK.replace(hour=14, minute=5).timestamp()
    row = {"symbol": "HDB", "entry_price": 22.65, "last_price": 21.7, "status": "CLOSED"}
    digest = digest_message([
        {"kind": "BUY", "observed_at": entry, "record": row},
        {"kind": "SL", "observed_at": entry + 600, "record": row, "price": row["last_price"]},
    ])
    intro = ("# Mẫu Telegram VIKING\n\n"
             "## Bản tin tín hiệu tham chiếu\n\n"
             "Bản tin gom BUY và EXIT SL/EMA đã bật báo theo mốc HH:00/HH:30 giờ Việt Nam. "
             "Giá và giờ lấy từ sự kiện đã lưu. Các mốc DYNAMIC/ARM nằm trong Lịch sử.\n\n"
             f"```text\n{digest}\n```\n\n"
             "## Mẫu của lõi giao dịch/PAPER kế thừa\n\n"
             "Ví dụ giả lập, sinh từ formatter thật; không phải lệnh/tin đã gửi lên tài khoản.\n"
             "Bốn nhóm: tín hiệu mua; quản lý thoát; lệnh & kết quả; hệ thống & lịch. "
             "Tín hiệu thường tối đa hai dòng; tiến độ SELL thêm dòng giá mua/bán và PnL. Giá tiền có đ, EMA không có đơn vị tiền. "
             "Giờ gửi dùng giờ Telegram; ngày nghỉ/quyền vẫn có ngày sự kiện.\n\n"
             "START DYNAMIC báo một lần/vị thế; ARM có tin riêng. ALERT lặp theo bước LÙI ĐỈNH của RULE, "
             "không lặp vì giảm vài tick hoặc hồi qua START/TRAIL. Cooldown dùng cấu hình hiệu lực, "
             "giữ lượt hợp lệ mới nhất; tin CHỜ CỔ VỀ cũ không phát lại sau hồi giá/restart. "
             "Các mẫu trạng thái dưới đây là những trường hợp riêng, không phải chuỗi tin luôn gửi liên tiếp. "
             "BUY/SELL khớp nhanh chỉ gửi một tin kết quả; trạng thái chờ gom trong 10 giây. "
             "Chờ lâu/qua ngày giữ một tin chờ, cập nhật tại chỗ khi broker nhận hoặc khớp một phần, "
             "kể cả qua restart. Khớp đủ/hủy/lỗi báo tin mới ngay; tin chờ cũ chỉ dẫn tới kết quả mới, không sao chép kết quả. "
             "SELL cuối đóng hết vị thế BOT dùng tin tổng kết có PnL thay cho tin KHỚP ĐỦ riêng. "
             "CHỜ GỬI BUY/thủ công thông thường ở app/log. "
             "SELL có trạng thái/ID, khớp/giá, lý do/tỷ lệ/cơ sở và mốc; thêm giá mua, giá bán, PnL tiền/% đúng phần khớp. "
             "Chờ ATO/ATC ghi rõ chưa gửi sàn và RECHECK; PnL dự kiến theo giá tín hiệu là trước phí, không phải PnL đã chốt. "
             "PnL đã khớp dùng chung phân bổ giá vốn/phí với lịch sử; thiếu phí ghi TRƯỚC PHÍ, thiếu giá vốn ghi chưa đủ dữ liệu. "
             "CHƯA KHỚP là phần dư của lệnh; CÒN GIỮ tính từ snapshot KL lúc tạo trừ khớp lệnh này, "
             "không phải truy vấn vị thế mới. UNKNOWN hoặc có SELL khác giữ chỗ không suy ra CÒN GIỮ. "
             "Bỏ phần mua/đã bán trước lệnh và LẶP khỏi tin tiến độ; chi tiết vẫn có ở app/RULE. "
             "Bản gom có một dòng cho mỗi mã/sổ.\n")
    return intro + "".join(f"\n## {label}\n\n```text\n{text}\n```\n" for label, text in samples())


if __name__ == "__main__":
    target = ROOT / "support/docs/TELEGRAM_SAMPLES.md"
    target.write_text(render(), encoding="utf-8", newline="\n")
    print(f"Rendered one reference digest and {len(samples())} inherited examples: {target}")
