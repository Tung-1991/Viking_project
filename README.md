# VIKING

Trạm quét và theo dõi tín hiệu CKCS. **Kết nối** nhận API Key/Secret DNSE để lấy dữ liệu
và bot token/chat ID để gửi Telegram. **Gửi thử Telegram** kiểm tra ngay token/chat ID trong form.
Bật BOT ON để phát tín hiệu tham chiếu.

- Lọc VN100 theo biến động khối lượng trung bình. Mặc định so **20 phiên đã đóng**
  gần nhất với **20 phiên liền trước**, lấy cả hai chiều từ **20%** trở lên.
  Danh sách **VN100** mở sẵn bên trái và tự quét khi có dữ liệu DNSE, kể cả khi BOT OFF.
  **Quét lại** dùng cùng bộ quét nền. **Xuất Excel** lưu bảng đang xem theo đúng thứ tự STT.
  **Gửi Telegram** tóm tắt số mã tăng/giảm và tối đa bốn mã nổi bật mỗi chiều.
  Khi BOT ON và Telegram đã bật, daemon đưa bản VN100 vào hàng đợi một lần mỗi thứ Hai từ
  **08:45 giờ Việt Nam**. Bản tin đi theo mốc gom kế tiếp.
- Mã qua bộ lọc được xét BUY khi có giao cắt EMA nhanh lên chậm, mặc định **3/6**,
  từ **14:00** trong phiên. RSI BUY mặc định tắt. Bảng giá giữ EMA, RSI, WHIPSAW và preview giao cắt.
- Khi **BOT ON**, SL **−4%** từ giá vào hoặc E tự chốt mô phỏng. E dùng cặp EMA riêng (mặc định **3/6**)
  và chốt khi EMA E nhanh dưới EMA E chậm. **EXIT tay** dùng giá đã ghi gần nhất.
  Chuột phải **Bật báo thoát** để nhận tin chốt SL/EMA. **DYNAMIC / ARM** lưu mốc từng lượt trong **Lịch sử**.
- **Tham số** chỉnh bộ lọc VN100, EMA, giờ và RSI xét vào, cùng các ngưỡng SL, DYNAMIC và ARM.
  Tín hiệu đang mở giữ snapshot lúc phát và tiếp tục được theo dõi khi mã rời bộ lọc.
- Bảng **Đang theo dõi** hiện mã, giá vào, giá hiện tại và P/L theo giá. **Lịch sử** hiện giá ra,
  P/L đã chốt và lý do kết thúc. Bấm một lần vào mã để cập nhật Preview bên phải trên cùng màn hình.
  Ngày/giờ ENTRY/EXIT và các mốc bảo vệ được hiển thị riêng; lịch sử gồm cả ENTRY và xuất Excel.
  Theo dõi mặc định giữ một vòng mới nhất cho mọi mã, kể cả đã EXIT; lọc Đang mở/Đã EXIT/Tất cả lượt.
  Back/Next xem các phiên đã lưu (không xóa phiên cũ); VN100 có tìm mã và bộ lọc đạt/không đạt/thiếu dữ liệu.
  Thông báo tự động gom 30 phút theo HH:00/HH:30, lưu thời điểm phát sinh và trạng thái gửi; không trì hoãn ghi nhận tín hiệu.
- Đóng cửa sổ lúc **BOT ON** thì daemon tiếp tục gửi Telegram. Mở lại VIKING và chọn **BOT OFF**
  để dừng báo. Đóng cửa sổ khi BOT OFF sẽ dừng daemon. Restart giữ trạng thái và chống trùng.

Repo duy nhất: `https://github.com/Tung-1991/Viking_project.git`. Không dùng chung
runtime/.env/token/venv với Money Hunter/Midas. Backend giao dịch giữ để bảo trì.

Kiểm tra sản phẩm: `support/tests/signals/test_signal_tracking.py` và
`support/tests/runtime/test_viking_mode.py` qua runner offline. Các ghi chú PAPER
bên dưới là phiên bản kế thừa, không phải luồng vận hành hiện tại.

## Ghi chú phiên bản PAPER kế thừa

Mở `START_SYSTEM.bat`: 1 mở VIKING, 2 cập nhật repo VIKING, 3 nạp preset mô phỏng,
4 cài/kiểm tra môi trường riêng, 5 chẩn đoán. Khởi động với mô phỏng tự động OFF.

- Kết nối DNSE dùng API Key/Secret và tài khoản nguồn dữ liệu; không cần OTP/token giao dịch.
- Kết nối Telegram và chọn danh sách mã trong KẾT NỐI. Không tự nạp preset khi cập nhật code.
- Workspace Viking mới khởi tạo từ `support/presets/VIKING.json`: kế thừa preset đã chốt,
  EMA BUY **3/6**, giờ mua **14:00**, các thông số khác giữ nguyên. Dùng cùng bộ merge
  của launcher; workspace đã có giữ cấu hình, chọn mục 3 để nạp lại preset khi cần.
- VIKING khóa giao dịch REAL tại tầng thực thi và API, kể cả có token/cấu hình REAL cũ.
- PAPER là mô phỏng; giá vốn, khối lượng, phí và PnL không phải kết quả khớp tại NSI.
  Telegram có nhãn `VIKING · MÔ PHỎNG`. Danh mục PAPER giữ quản lý vốn/slot hiện có;
  tín hiệu kỹ thuật tiếp tục dùng cơ chế Telegram độc lập với quyền mua và vốn.
- RULE, bypass EMA và các nút sửa chiến lược không mở trên giao diện vận hành.
  Tham số/preset hiện có giữ nguyên; backend giao dịch giữ lại để bảo trì/tái sử dụng.
- Lưu cache giá, lịch phiên, trạng thái bảo vệ và biên nhận Telegram để phục hồi sau restart.

Repo cập nhật duy nhất: `https://github.com/Tung-1991/Viking_project.git`.
Package vẫn là `viking_v2`; `.env`, runtime, venv và sao kê tài khoản thuộc máy cài,
không được đưa lên Git hoặc gói bàn giao.

## Kiểm tra offline

```powershell
.\ckvnvenv\Scripts\python.exe support/tools/run_offline.py support/tests/runtime/test_viking_mode.py support/tests/runtime/test_branding.py -q -p no:cacheprovider --tb=short
```

Các kiểm tra sản phẩm xác minh khóa REAL, cấu hình cũ, transport, giao diện và nhãn Telegram.
Các nhóm test lõi còn giữ ca broker giả REAL để bảo trì khả năng giao dịch kế thừa;
chúng không thay thế kiểm tra khóa REAL của bản VIKING đang chạy.

Tài liệu: [kiến trúc](support/docs/VIKING.md), [vận hành](support/docs/VAN_HANH.md),
[P2/EMA](support/docs/P2.md), [mục lục kiểm thử](support/tests/README.md).
