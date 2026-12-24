# Mẫu Telegram VIKING

## Bản tin tín hiệu tham chiếu

Bản tin gom BUY và EXIT SL/EMA đã bật báo theo mốc HH:00/HH:30 giờ Việt Nam. Giá và giờ lấy từ sự kiện đã lưu. Các mốc DYNAMIC/ARM nằm trong Lịch sử.

```text
VIKING · TÍN HIỆU THAM CHIẾU
16/10/2026 14:00–14:30

VÀO (BUY) · 1 mã
HDB · 22,650đ · 14:05 · Đã EXIT

THOÁT (EXIT) · 1 mã
HDB · SL · 21,700đ · -4.19% · 14:15
```

## Mẫu của lõi giao dịch/PAPER kế thừa

Ví dụ giả lập, sinh từ formatter thật; không phải lệnh/tin đã gửi lên tài khoản.
Bốn nhóm: tín hiệu mua; quản lý thoát; lệnh & kết quả; hệ thống & lịch. Tín hiệu thường tối đa hai dòng; tiến độ SELL thêm dòng giá mua/bán và PnL. Giá tiền có đ, EMA không có đơn vị tiền. Giờ gửi dùng giờ Telegram; ngày nghỉ/quyền vẫn có ngày sự kiện.

START DYNAMIC báo một lần/vị thế; ARM có tin riêng. ALERT lặp theo bước LÙI ĐỈNH của RULE, không lặp vì giảm vài tick hoặc hồi qua START/TRAIL. Cooldown dùng cấu hình hiệu lực, giữ lượt hợp lệ mới nhất; tin CHỜ CỔ VỀ cũ không phát lại sau hồi giá/restart. Các mẫu trạng thái dưới đây là những trường hợp riêng, không phải chuỗi tin luôn gửi liên tiếp. BUY/SELL khớp nhanh chỉ gửi một tin kết quả; trạng thái chờ gom trong 10 giây. Chờ lâu/qua ngày giữ một tin chờ, cập nhật tại chỗ khi broker nhận hoặc khớp một phần, kể cả qua restart. Khớp đủ/hủy/lỗi báo tin mới ngay; tin chờ cũ chỉ dẫn tới kết quả mới, không sao chép kết quả. SELL cuối đóng hết vị thế BOT dùng tin tổng kết có PnL thay cho tin KHỚP ĐỦ riêng. CHỜ GỬI BUY/thủ công thông thường ở app/log. SELL có trạng thái/ID, khớp/giá, lý do/tỷ lệ/cơ sở và mốc; thêm giá mua, giá bán, PnL tiền/% đúng phần khớp. Chờ ATO/ATC ghi rõ chưa gửi sàn và RECHECK; PnL dự kiến theo giá tín hiệu là trước phí, không phải PnL đã chốt. PnL đã khớp dùng chung phân bổ giá vốn/phí với lịch sử; thiếu phí ghi TRƯỚC PHÍ, thiếu giá vốn ghi chưa đủ dữ liệu. CHƯA KHỚP là phần dư của lệnh; CÒN GIỮ tính từ snapshot KL lúc tạo trừ khớp lệnh này, không phải truy vấn vị thế mới. UNKNOWN hoặc có SELL khác giữ chỗ không suy ra CÒN GIỮ. Bỏ phần mua/đã bán trước lệnh và LẶP khỏi tin tiến độ; chi tiết vẫn có ở app/RULE. Bản gom có một dòng cho mỗi mã/sổ.

## BUY kỹ thuật

```text
VIKING · MÔ PHỎNG | 🟢 HDB REAL · TÍN HIỆU BUY · Giá 22,650đ
EMA3/6 22.640 > 22.570 · RSI14 62.70 > 59.45
```

## Mất BUY

```text
VIKING · MÔ PHỎNG | 🔴 HDB REAL · MẤT BUY · Giá 22,400đ
EMA3/6 22.560 < 22.570 · RSI14 58.20 < 59.45
```

## Tín hiệu khi đang giữ cổ

```text
VIKING · MÔ PHỎNG | 🟢 HDB REAL · TÍN HIỆU BUY · Giá 22,650đ · GIỮ 300 CP · BUY 1/1
EMA3/6 22.640 > 22.570
```

## BUY đã gửi

```text
VIKING · MÔ PHỎNG | 🟢 HDB REAL · BUY · ĐÃ GỬI · CHỜ KHỚP · #demo-buy
LO 22,650đ · KHỚP 0/400 CP · CÒN 400 CP
```

## BUY MARKET chờ khớp

```text
VIKING · MÔ PHỎNG | 🟢 CTS REAL · BUY · ĐÃ GỬI · CHỜ KHỚP · #demo-cts
MARKET · Giá tín hiệu 21,150đ · KHỚP 0/300 CP · CÒN 300 CP · EMA3/6 20.504 > 20.152 · RSI14 55.11 > 47.70
```

## BUY MARKET khớp đủ

```text
VIKING · MÔ PHỎNG | 🟢 CTS REAL · BUY · KHỚP ĐỦ · #demo-cts
MTL · KHỚP 300/300 CP @21,150đ · CÒN 0 CP
```

## BUY khớp một phần

```text
VIKING · MÔ PHỎNG | 🟢 HDB REAL · BUY · KHỚP MỘT PHẦN · #demo-buy
LO 22,650đ · KHỚP 200/400 CP @22,600đ · CÒN 200 CP
```

## BUY khớp đủ

```text
VIKING · MÔ PHỎNG | 🟢 HDB REAL · BUY · KHỚP ĐỦ · #demo-buy
LO 22,650đ · KHỚP 400/400 CP @22,600đ · CÒN 0 CP
```

## BUY bị hủy, chưa mua được

```text
VIKING · MÔ PHỎNG | 🔴 HDB REAL · BUY · ĐÃ HỦY · #demo-buy
LO 22,650đ · KHỚP 0/400 CP · CÒN 400 CP
```

## Lệnh chưa rõ kết quả

```text
VIKING · MÔ PHỎNG | 🔴 HDB REAL · BUY · CHỜ ĐỐI SOÁT · #demo-buy
LO 22,650đ · KHỚP: CHƯA XÁC NHẬN · CÒN 400 CP
```

## Chờ mua nốt phần dư

```text
VIKING · MÔ PHỎNG | 🟢 HDB REAL · BUY · CHỜ MUA NỐT PHẦN DƯ · #demo-buy
LO 22,650đ · KHỚP 200/400 CP @22,600đ · CÒN 200 CP · LO DƯ 22,650đ
```

## DYNAMIC bắt đầu START

```text
VIKING · MÔ PHỎNG | 🟡 HDB REAL · DYNAMIC START ALERT · Giá 22,150đ · VỐN 22,650đ
START +1.32% 22,948đ · TRAIL −1.92% 23,450đ→23,001đ · GIỮ 72% LÃI 23,226đ · TỚI +5% 23,782đ
```

## Đạt ARM

```text
VIKING · MÔ PHỎNG | 🟡 HDB REAL · ARM AUTO · Giá 24,300đ
ARM +7% 24,236đ · PROTECT 23,620đ
```

## DYNAMIC ALERT · lượt 1

```text
VIKING · MÔ PHỎNG | 🟡 HDB REAL · DYNAMIC ALERT · LƯỢT 1 · Giá 22,500đ ≤ 23,226đ
GIỮ 72% LÃI 23,226đ · LẶP −2.8% ≤21,870đ
```

## DYNAMIC ALERT · lượt 2

```text
VIKING · MÔ PHỎNG | 🟡 HDB REAL · DYNAMIC ALERT · LƯỢT 2 · Giá 21,870đ ≤ 21,870đ
GIỮ 72% LÃI 23,226đ · LẶP −2.8% ≤21,258đ
```

## ARM ALERT

```text
VIKING · MÔ PHỎNG | 🟡 HDB REAL · ARM ALERT · LƯỢT 1 · Giá 24,200đ ≤ 24,217đ
TRAIL −2.80% 24,915đ→24,217đ · LẶP −2.8% ≤23,522đ
```

## DYNAMIC AUTO · đã tạo yêu cầu bán

```text
VIKING · MÔ PHỎNG | 🔴 HDB REAL · SELL · ĐÃ GỬI · CHỜ KHỚP · #demo-sel
LO 23,200đ · KHỚP 0/100 CP · CHƯA KHỚP 100 CP · DYNAMIC 33% GỐC · MỐC 23,226đ · CÒN GIỮ 300 CP
GIÁ MUA: CHƯA ĐỦ DỮ LIỆU · CHƯA CÓ PNL ĐÃ CHỐT
```

## Chờ cổ về

```text
VIKING · MÔ PHỎNG | 🟡 HDB REAL · DYNAMIC AUTO · Giá 23,200đ
GIỮ 72% LÃI 23,226đ · CHỜ CỔ VỀ 0/400 CP · CHƯA GỬI SELL
```

## Tự bán tạm dừng

```text
VIKING · MÔ PHỎNG | 🟡 HDB REAL · DYNAMIC AUTO · Giá 23,200đ
GIỮ 72% LÃI 23,226đ · TỰ BÁN TẮT · CHƯA GỬI SELL
```

## E ALERT

```text
VIKING · MÔ PHỎNG | 🔴 HDB REAL · E ALERT · Giá 22,400đ
EMA3/6 22.560 < 22.570 · RSI14 58.20 < 59.45
```

## E AUTO · SELL đã gửi

```text
VIKING · MÔ PHỎNG | 🔴 HDB REAL · SELL · ĐÃ GỬI · CHỜ KHỚP · #demo-exi
LO 22,400đ · KHỚP 0/400 CP · CHƯA KHỚP 400 CP · E TỶ LỆ CHƯA LƯU
GIÁ MUA: CHƯA ĐỦ DỮ LIỆU · CHƯA CÓ PNL ĐÃ CHỐT
```

## CTS ARM · chờ gửi

```text
VIKING · MÔ PHỎNG | 🔴 CTS REAL · SELL · CHỜ GỬI · #demo-cts
MARKET · Giá tín hiệu 21,550đ · KHỚP 0/100 CP · CHƯA KHỚP 100 CP · ARM 33% GỐC · MỐC 21,578đ · CÒN GIỮ 300 CP · CHƯA GỬI SÀN · RECHECK: HẾT ĐIỀU KIỆN → HỦY
MUA BQ 21,150đ · PNL DỰ KIẾN +40,000đ (+1.89%) TRƯỚC PHÍ
```

## CTS ARM · đã gửi

```text
VIKING · MÔ PHỎNG | 🔴 CTS REAL · SELL · ĐÃ GỬI · CHỜ KHỚP · #demo-cts
MARKET · Giá tín hiệu 21,550đ · KHỚP 0/100 CP · CHƯA KHỚP 100 CP · ARM 33% GỐC · MỐC 21,578đ · CÒN GIỮ 300 CP
MUA BQ 21,150đ · PNL DỰ KIẾN +40,000đ (+1.89%) TRƯỚC PHÍ
```

## CTS ARM · khớp đủ

```text
VIKING · MÔ PHỎNG | 🔴 CTS REAL · SELL · KHỚP ĐỦ · #demo-cts
MTL · KHỚP 100/100 CP @21,550đ · ARM 33% GỐC · MỐC 21,578đ · CÒN GIỮ 200 CP
MUA BQ 21,150đ → BÁN BQ 21,550đ · PNL +40,000đ (+1.89%) · TRƯỚC PHÍ · PHÍ CHỜ DNSE
```

## CTS E · chờ hết ATO

```text
VIKING · MÔ PHỎNG | 🔴 CTS REAL · SELL · CHỜ GỬI · #demo-cts
MARKET · Giá tín hiệu 21,500đ · KHỚP 0/200 CP · CHƯA KHỚP 200 CP · E 100% CÒN GIỮ · CÒN GIỮ 200 CP · CHƯA GỬI SÀN · CHỜ HẾT ATO · RECHECK: HẾT ĐIỀU KIỆN → HỦY
MUA BQ 21,150đ · PNL DỰ KIẾN +70,000đ (+1.65%) TRƯỚC PHÍ
```

## CTS E · chờ hết ATC

```text
VIKING · MÔ PHỎNG | 🔴 CTS REAL · SELL · CHỜ GỬI · #demo-cts
MARKET · Giá tín hiệu 21,500đ · KHỚP 0/200 CP · CHƯA KHỚP 200 CP · E 100% CÒN GIỮ · CÒN GIỮ 200 CP · CHƯA GỬI SÀN · CHỜ HẾT ATC · RECHECK: HẾT ĐIỀU KIỆN → HỦY
MUA BQ 21,150đ · PNL DỰ KIẾN +70,000đ (+1.65%) TRƯỚC PHÍ
```

## SELL tự động chờ cổ về · 33%

```text
VIKING · MÔ PHỎNG | 🔴 HDB REAL · SELL · CHỜ CỔ VỀ · #demo-exi
MARKET · Giá tín hiệu 23,100đ · KHỚP 0/100 CP · CHƯA KHỚP 100 CP · ARM 33% CÒN GIỮ · THỰC 50% · MỐC 23,100đ · CÒN GIỮ 200 CP · CHƯA GỬI SÀN · RECHECK: HẾT ĐIỀU KIỆN → HỦY
GIÁ MUA: CHƯA ĐỦ DỮ LIỆU · CHƯA CÓ PNL ĐÃ CHỐT
```

## Đồng bộ bán ngoài app

```text
VIKING · MÔ PHỎNG | 🔴 HDB REAL · BÁN NGOÀI APP 100 CP
Giá 23,200đ · CÒN 300 CP
```

## Vị thế đã đóng

```text
VIKING · MÔ PHỎNG | 🔴 HDB REAL · ĐÓNG 600/600 CP · MUA BQ 22,650đ · #DEMO-CLO · SELL #DEMO-SEL
CUỐI 400 CP @22,050đ · TRƯỚC 200 CP @23,150đ · BÁN BQ 22,417đ · PNL -140,000đ (-1.03%) TẠM TÍNH · PHÍ CHỜ DNSE
```

## Ngày chốt quyền

```text
VIKING · MÔ PHỎNG | 🟡 HDB REAL · CHỐT QUYỀN
GDKHQ 2026-10-20 · Kiểm tra quyền DNSE
```

## Ngày nghỉ

```text
VIKING · MÔ PHỎNG | 🟡 REAL · NGHỈ GIAO DỊCH 2026-10-18
Tạm ngưng BUY mới
```

## Lỗi hệ thống

```text
VIKING · MÔ PHỎNG | 🔴 REAL · HỆ THỐNG · LỖI · HEALTH → LOG
DNSE WS mất kết nối · Đang kết nối lại.
```

## API nến lỗi kéo dài

```text
VIKING · MÔ PHỎNG | 🔴 REAL · HỆ THỐNG · LỖI · HEALTH → LOG
DNSE API HTTP 500 · GET /price/ohlc · CTS 1D · DAEMON · Chưa phục hồi sau 15 giây.
```

## API nến đã phục hồi

```text
VIKING · MÔ PHỎNG | 🟢 REAL · HỆ THỐNG · ĐÃ PHỤC HỒI · HEALTH → LOG
DNSE API nến CTS 1D đã trả HTTP 200 · DAEMON · GET /price/ohlc
```

## Gom tín hiệu BUY / mất BUY

```text
VIKING · MÔ PHỎNG | 🟡 TÍN HIỆU BUY / MẤT BUY · GOM
HDB PAPER · MẤT BUY · 22,400đ · EMA3/6 22.640 > 22.570 · RSI14 58.20 < 59.45
HDB REAL · BUY · 22,400đ · EMA3/6 22.640 > 22.570 · RSI14 62.70 > 59.45
```
