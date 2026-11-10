# Preset VIKING — cấu hình và TRACE

Cập nhật ngày 20/10/2026: thay HDB bằng VPB, giữ nguyên hạn mức 15 triệu. Preset vận hành: `VIKING.json`. Bản `VA_4_MA_50M.json` chỉ giữ làm nguồn tham chiếu.
Từ 29/10/2026 tăng tổng lên 60 triệu, IDC nhận 17 triệu còn lại. Tệp VA cũ giữ để tham chiếu; launcher VIKING nạp `VIKING.json`.
Từ 05/11/2026 chuyển HCM sang Alert, vốn 0; VIX AUTO nhận đủ hạn mức 12 triệu của HCM.

| Thiết lập | Giá trị |
| --- | --- |
| Mã theo dõi/Priority | MSN, VIX, VPB, IDC AUTO; HCM, CTS, QCG Alert |
| Ngân sách / tổng | MSN 16 · VIX 12 · VPB 15 · IDC 17 triệu / 60 triệu; HCM, CTS và QCG 0 |
| LƯU TRACE | ON |
| Từ giờ / đến giờ | 14:00 / 14:30, giờ Việt Nam |
| Nhịp ghi | 2 phút |
| Mốc ghi | 14:00, 14:02, 14:04, …, 14:28, 14:30 |
| Đủ khung giờ | 16 mẫu/mã/sổ; 112 mẫu cho bảy mã mỗi sổ |
| Giờ BUY BOT | Từ 14:00 (preset VIKING của Kaiser); nạp rõ cả công tắc khung giờ |
| EMA BUY | 3/6; EMA SELL/RSI giữ theo máy |
| BUY cần EMA cắt lên | ON, chỉ sau khi theo dõi mã |
| Giữ EMA | ∞ VA; có thể đổi ⏳ X PHIÊN trong RULE (ô X lưu 2) |
| VA quét trước | ON, X=2: phiên hiện tại và một phiên trước khi phiên hiện tại đã mở |
| Dòng số cắt preview | Tổng giao cắt trong đúng X phiên gần nhất, mặc định 3; tải ở cả VA/X, không tự cấp quyền BUY cho VA |
| ARM | AUTO, bán 35% GỐC, REPEAT ON (từ 03/11/2026) |
| DYNAMIC trước ARM | ALERT, 35% GỐC, REPEAT ON; chỉ báo, không tự bán |
| Lùi lãi đỉnh DYNAMIC | 28% phần lãi → GIỮ LÃI 72%; ATR vẫn lấy mức bảo vệ cao hơn |
| E AUTO | Bán 100% phần còn lại |
| Điều kiện E (chốt lại 21/10/2026) | EMA SELL nhanh dưới chậm; RSI SELL OFF |
| E CŨ (cần cắt xuống mới) | OFF; preset tắt rõ kể cả tài khoản đang lưu ON |
| SL vào lại sau LOSS | −2,8%; nạp đè giá trị đang lưu, không đổi SL đầu |
| Lùi đỉnh / bước LẶP ARM–DYNAMIC | 2,8%; nạp đè giá trị đang lưu |
| Chốt thống kê ngày | 15:00 Việt Nam; giữ PNL/phí đến 09:00 sáng hôm sau |

Ghi cả khi không có BUY hoặc BOT OFF. Thiếu giá/quyết định thì ghi tình trạng thiếu dữ liệu; không giả số EMA/RSI. TRACE không gửi Telegram hoặc tạo lệnh.

E chỉ dùng quan hệ nhanh dưới chậm của cặp EMA SELL đang cấu hình (máy hiện tại: 3/6).
Không yêu cầu RSI giảm; bộ lọc RSI của BUY vẫn theo cấu hình cũ. E không cần lần cắt
xuống mới: còn dưới thì yêu cầu thoát còn hiệu lực khi chờ cổ về. Với REALTIME, EMA khung ngày
được cập nhật bằng giá trong phiên; không chuyển sang EMA của nến 1 phút.
Preset giữ lựa chọn `signal_mode` và nhịp cập nhật của máy; kiểm tra hai giá trị
trong phần duyệt trước khi nạp. Chờ cổ về vẫn theo KEEP/RECHECK đang lưu.
RULE → E/M → E có tùy chọn **E CŨ**, mặc định OFF để dùng E mới như VA chốt.
Bật ON chỉ nhận lần EMA SELL từ trên/ngang cắt xuống dưới. Với RECHECK, yêu cầu
chưa gửi có thể bị hủy khi lần kiểm tra sau vẫn dưới nhưng không cắt mới;
cổ về phải đợi lần cắt tiếp. KEEP vẫn giữ yêu cầu. Tùy chọn này độc lập BUY,
RSI SELL và AUTO/ALERT; backtest dùng cùng lựa chọn. Hint mô tả chi tiết khi rê chuột.

Nếu đổi sang X PHIÊN, bot dùng giao cắt hợp lệ trong đúng X phiên gần nhất,
gồm phiên hiện tại khi đã mở; trước mở cửa dùng X phiên đã qua, bỏ ngày nghỉ.
Lần cắt giữ đúng tuổi: X=3 tính cả phiên cắt, không bắt đầu lại ba phiên từ lúc mở app.
∞ VA vẫn chỉ ghi nhận sau khi thêm mã. Preset giữ mặc định ∞ VA.

Ban đầu EMA nhanh < chậm: chỉ cần một lần cắt lên; RSI, vốn và giờ mua vẫn phải đạt.
Preview luôn tải X phiên để hiện EMA/RSI, số cắt và mốc gần nhất; VA không dùng
lịch sử vẫn phải chờ lần cắt được theo dõi. X=3 không phải hôm nay cộng 3 phiên trước.
Bộ nhớ tín hiệu VA chưa dùng giữ qua restart; có khớp thì tiêu tín hiệu theo nghiệp vụ P2.
Preset bật VA quét trước, X=2; giữ bộ nhớ giao cắt hiện có.
Từ 21/10/2026, preset đặt rõ `reentry_sl_pct=-2.8` và `normal_giveback_pct=2.8`.
Trước đó hai trường không có trong preset nên thao tác nạp giữ mức cũ trên máy (thường −2,5% / 2,5%).
Giá trị lùi đỉnh cũng là bước giảm thêm để ARM/DYNAMIC bán lặp theo rule hiện hành.
SL đầu, TP và các mốc chưa có trong preset vẫn giữ lựa chọn của máy.
AUTO chỉ tính số cổ theo ngân sách. Muốn đổi ngân sách dùng RULE → Priority hoặc nạp preset này.

App cần chạy suốt khung giờ. Ngày nghỉ không ghi; mở muộn hoặc app tắt không bù những mốc đã bỏ lỡ. Mẫu đã ghi không bị ghi trùng khi restart.

Xem: **LỊCH SỬ → TÍN HIỆU → LÀM MỚI → Ngày → Mã → ĐỊNH KỲ**. Bốn mã được nhóm riêng dưới ngày ghi; cửa sổ đang mở cần bấm LÀM MỚI để đọc mẫu mới. XUẤT EXCEL lấy cả nhóm chưa xổ.

Git mang theo preset, không tự ghi đè cấu hình tài khoản trên VM. Nếu cần nạp toàn bộ preset VA: đóng app, dùng BAT **2 → 3 → kiểm tra tài khoản và xác nhận → 1**. Preset còn chứa hạn mức, P1, E và lựa chọn tin Telegram đã chốt; muốn chỉ chỉnh lịch TRACE thì dùng **⚙ GHI TÍN HIỆU**.

Với tài khoản đã lưu GIỮ LÃI 90%, update source vẫn giữ lựa chọn đã lưu. Để chỉ đổi mức này,
vào **RULE → E/M → DYNAMIC → GIỮ LÃI (%) = 72 → LƯU**. ARM và DYNAMIC có MODE riêng;
**ALERT** chỉ thông báo và huỷ yêu cầu chưa gửi của đúng nhóm. Preset đặt ARM AUTO / DYNAMIC ALERT / E AUTO.
Không có cổ bán được: PROTECT hiện CHỜ CỔ VỀ, không tạo SELL hoặc phát HIT. Khi cổ về,
AUTO xét lại giá mới; ALERT vẫn không bán. SL/TP/E có cơ chế chờ và huỷ riêng.
Nghiệp vụ hiện hành: [P2/EMA](../docs/P2.md),
[vốn, PnL, ARM/DYNAMIC/E và kiểm thử](../docs/VIKING.md),
[vận hành](../docs/VAN_HANH.md).
