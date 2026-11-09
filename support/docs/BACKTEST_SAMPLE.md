# Mẫu Excel backtest đã chốt

Áp dụng cho các lần người dùng nhờ chạy backtest, chốt ngày **15/10/2026**.
Mẫu gốc là bảng CTS trong `CTS_VA_4_DIEU_KIEN_20260921.xlsx`; phiên bản sạch,
không chứa tài khoản hoặc dữ liệu giao dịch, đã lưu tại
[`support/templates/BACKTEST_SAMPLE.xlsx`](../templates/BACKTEST_SAMPLE.xlsx).

## Đầu ra gửi người dùng

- **Một mã → một file → một sheet**. Giữ 30 cột của bảng CTS, mỗi dòng một lượt
  giao dịch; vị thế còn mở phải hiện CÒN MỞ, không có lệnh phải hiện KHÔNG MUA.
- VÀO/RA có **dd/mm/yyyy hh:mm**, giờ Việt Nam, khi log có giờ khớp. Chỉ có ngày
  thì giữ ngày, không tự thêm giờ 00:00. Giá/EMA theo nghìn đồng; vốn/phí/PNL là đồng.
- RSI ở bảng lệnh vẫn là số; hiển thị thêm RSI phiên trước/ngày tham chiếu và giờ
  xét tín hiệu khi sự kiện có dữ liệu gốc. Giờ này có thể khác giờ khớp, nhất là
  E chờ T+2. Cột bán cuối là lần bán gần nhất, kể cả bán từng phần; chưa bán để —.
- INFO chỉ sáu dòng: kỳ test, nguồn, vốn test/giả định hạn mức, số lệnh mua/bán,
  số cắt lên/xuống, số lần WHIPSAW chặn mua. Hai cột A/B liền nhau, cùng căn trái.
- Bảng mốc ngay dưới INFO: NGÀY, GIỜ, MỐC THỰC TẾ, GIÁ, EMA nhanh, EMA chậm,
  RSI, RSI TRƯỚC, NGÀY RSI TRƯỚC, WHIPSAW, BOT, LÝ DO.
- Chỉ giữ các giao cắt, duyệt mua, khớp, chặn mua có ý nghĩa, tín hiệu bán,
  mốc cổ bắt đầu bán được hoặc mốc làm mất tín hiệu trước giờ mua. Gộp sự kiện
  cùng mã/cùng phút thành một dòng. Không chép toàn bộ WAIT từng phút.
- Với mọi mã, kể cả mã đã có lệnh mua/bán, mỗi phiên chưa có mốc phải thêm **một dòng
  kiểm tra lúc 14h** từ log thực tế, đủ giá/EMA/RSI/WHIPSAW và lý do không mua.
  Nếu không có log đúng 14h, dùng mốc quan sát đầu tiên trong khung mua và giữ
  đúng giờ của mốc đó; không tự bù dữ liệu. Nhờ vậy báo cáo phủ hết kỳ test dù
  không có giao cắt mới. Không thêm dòng cho cuối tuần hoặc phiên không có dữ liệu.
- Không thêm sheet, ô gộp, banner/dashboard, đoạn giải thích rule, chữ viết tắt
  tự đặt hoặc dump cấu hình. Lý do ngắn, cụ thể: “Chưa đến 14h”, “Cổ chưa về”,
  “RSI tăng; tín hiệu E không đạt”. Tham số đầy đủ ở snapshot nội bộ.

## Chạy đúng cấu hình

Mặc định dùng preset VA, trừ khi người dùng chỉ định cấu hình khác. Đọc lại
`support/presets/VA_4_MA_50M.json` và dùng
`support.tools.apply_va_preset.prepared_settings()` để merge như launcher;
không gọi `apply_preset()` vì thao tác đó ghi cấu hình tài khoản thật.
Preset là phần ghi đè: các tham số không nằm trong preset giữ theo cấu hình
nền; `bot_em_modes` được hợp với lựa chọn đang có. Lưu cả nguồn và cấu hình
hiệu lực để tái lập, kiểm tra từng khóa preset trước khi chạy.

LPB/PNJ từng được mô phỏng với tổng 50 triệu, trần 12,5 triệu/mã (50 triệu/4
slot). Đây là **giả định của bài test đó**, không phải hạn mức preset có sẵn
và không được tự biến thành hạn mức mặc định cho mọi mã sau này.

REPLAY dùng nến phút để cập nhật chỉ báo **khung ngày**, không tính EMA/RSI
khung một phút. Ghi số WHIPSAW tại chính mốc đó và ngày RSI tham chiếu.
Không suy số lần cắt intraday từ hai nến ngày. Không kết luận đã bán khi log
chỉ có SELL chờ cổ. Nếu cần phân tích đến ba phiên sau mua, tách kết quả
giả định đó khỏi lãi/lỗ đã khớp và kiểm tra đủ dữ liệu tương lai trong kỳ.

REPLAY theo giá đóng nến phút không chứng minh số lần cắt/tín hiệu TICK thực tế.
Trước khi kết luận không có giao cắt trong phiên, kiểm tra cả open/high/low: giá
có thể vượt ngưỡng EMA rồi quay lại trước lúc đóng phút. Nếu tính chỉ báo tại giá
mở/đỉnh để đối chiếu, ghi rõ **tính lại từ OHLC**, tách khỏi tín hiệu bot đã ghi log;
không cộng vào số giao cắt theo close hoặc đoán thời điểm/thứ tự tick bên trong nến.

Engine DAILY/REPLAY không giả định BUY khớp tại giá trần khi chỉ có OHLCV,
thiếu sổ lệnh lịch sử. Ghi `BUY_CEILING_LIQUIDITY_UNVERIFIED` trong signals và
`data_quality.buy_execution.unfilled_buys`; không ghi cổ, phí hoặc tiêu giao cắt.
Đây là chính sách mô phỏng thận trọng, không phải bằng chứng dư bán thực tế bằng 0.
HOSE/HNX suy trần từ đóng cửa trước phiên, biên độ phiên thường và bước giá;
nguồn/ngày tham chiếu được lưu cùng mốc. Chưa xác minh phiên chốt quyền/đặc biệt;
UPCOM thiếu giá tham chiếu lịch sử không suy trần từ giá đóng cửa. Không dùng
secdef hôm nay cho phiên quá khứ. Các giá khác vẫn giả định khớp đủ, chưa mô phỏng
độ sâu/hàng đợi/trượt giá; khối lượng đã giao dịch không phải dư bán. Không gán
ngoại lệ mã/ngày trong runner để thay kết quả kiểm tra của engine.

## Dùng bộ xuất đã lưu

Runner lưu `result.json` (định dạng `BacktestResult.to_dict()`) và
`observations.json` trong `.artifacts/<lần-chạy>/`. `observations.json` gồm:

```json
{
  "run_id": "cùng run_id với result.json",
  "source": "Preset VA · DNSE nến 1 phút",
  "capital_note": "Vốn danh mục và hạn mức mô phỏng đã xác định",
  "statistics": {
    "FPT": {"cross_up": 0, "cross_down": 0, "whipsaw_blocks": 0}
  },
  "sessions": {"FPT": []},
  "points": [],
  "protection": []
}
```

Mỗi phần tử `points` có các khóa:
`symbol`, `timestamp` (ISO 8601, đủ ngày giờ), `kind`, `price`, `ema_fast`,
`ema_slow`, `rsi`, `rsi_previous`, `rsi_previous_date` (YYYY-MM-DD),
`whipsaw_count`, `action`, `reason`, `cross_up`, `cross_down`.
Số liệu thiếu dùng `null`; riêng tổng thống kê phải được kiểm chứng trước
khi xuất. Hai cờ giao cắt là boolean; tổng cờ phải khớp thống kê của từng mã.
Các mốc phải thuộc kỳ test và RSI tham chiếu phải thuộc một phiên trước đó.
`sessions` ánh xạ mỗi mã sang các ngày thực sự có nến/log trong kỳ (YYYY-MM-DD).
Runner phải truyền danh sách này; bộ xuất kiểm tra mỗi phiên đều có mốc và báo lỗi
nếu thiếu, kể cả các phiên sau khi đã bán hết. Danh sách rỗng trong ví dụ chỉ minh
họa cấu trúc, không thay cho việc kiểm tra dữ liệu. Không suy ngày có giao dịch từ
việc chỉ loại thứ Bảy/Chủ nhật. Bộ xuất vẫn đọc được log cũ chưa có `sessions`.

`protection` tùy chọn, dùng các quan sát `_normal_policy_fill` đã ghi: mỗi phần
tử có `symbol`, `trade_id`, `timestamp`, `atr_pct`, `observation`. Không có số
quan sát thì cột ATR/START/PROTECT tương ứng để “—”, không đoán giá trị.
Việc thu bằng chứng thuộc runner; bộ xuất không tự gọi API hoặc dựng lại quyết định.
Runner phải đưa cả các dòng kiểm tra theo phiên nêu trên vào `points`; không chỉ
đưa các giao cắt rồi để trống phần còn lại của kỳ test.

```powershell
.\ckvnvenv\Scripts\python.exe support\tools\export_backtest_sample.py --result .artifacts\<lan-chay>\result.json --observations .artifacts\<lan-chay>\observations.json --output-dir .artifacts\<lan-chay>\final
```

Tên kết quả duy nhất: `<MÃ>_BACKTEST_<YYYYMMDD>_<YYYYMMDD>.xlsx`.
Bộ xuất chỉ tạo Excel cuối, không tạo manifest/CSV/log ở thư mục xuất.
Muốn thay cùng kỳ dùng `--overwrite`; file đang mở thì báo lỗi, không tạo
bản sao tên khác. Chạy kiểm tra trước ở thư mục `final`, chỉ chuyển đúng các
Excel kết quả sang Downloads sau khi đã xác minh. Giữ mẫu và code trong Git;
dữ liệu chạy, snapshot, file kết quả ở `.artifacts/` hoặc runtime, không commit.

Bộ xuất audit nhiều sheet cũ trong app chưa được đổi bởi việc lưu mẫu này.
Khi làm backtest qua yêu cầu trong chat, dùng bộ xuất mẫu ở trên; chỉ gửi
báo cáo audit đầy đủ nếu người dùng yêu cầu riêng.
