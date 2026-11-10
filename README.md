# VIKING

Ứng dụng theo dõi tín hiệu CKCS qua dữ liệu DNSE và Telegram. Giữ bố cục quen thuộc,
giao diện sáng, RULE nội bộ và danh mục PAPER để mô phỏng vốn/entry/exit.

## Vận hành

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
