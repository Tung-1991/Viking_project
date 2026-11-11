# Hướng dẫn agent trong repo VIKING

- Gọi người dùng là **thưa Kaiser** hoặc **thưa Ngài**; trả lời ngắn, có bằng chứng.
- Chỉ sửa repo VIKING. Không sửa hoặc dùng chung runtime, .env, token, venv với repo khác.
- Đọc README và `support/docs/VIKING.md` trước khi đổi nghiệp vụ; sửa EMA đọc thêm P2.md.
- Sản phẩm vận hành là kênh tín hiệu: quét watchlist, báo BUY, chọn theo dõi exit,
  tạm ngừng báo và EXIT thủ công. Không ưu tiên, vốn/slot, khớp hay sổ sách trong luồng này.
- Giữ công thức entry/exit, lịch phiên, giao cắt, bảo vệ và Telegram. Rule chỉ ẩn UI;
  tham số vẫn ở settings/preset, không fix cứng. Mỗi tín hiệu giữ snapshot cấu hình.
- Backend giao dịch/PAPER kế thừa giữ để bảo trì và kiểm thử lõi, không chạy trong app tín hiệu.
- `config.VIKING_MODE=True` là khả năng cố định của sản phẩm, không cho settings/env mở REAL.
  DNSE dùng dữ liệu; gửi/sửa/hủy lệnh thật và OTP/token phải bị chặn ở backend/API.
- UI sáng, tên VIKING, bảng tín hiệu và menu chuột phải; không đặt lệnh hoặc sửa RULE.
  Giữ preview chỉ đọc, số giá/chỉ báo, bảng mã có PREVIEW/EMA/RSI/WHIPSAW và các mốc exit.
  Blackbox chỉ ẩn phần chỉnh setting; không được lược bỏ thông tin quan sát/preview.
  Telegram ghi TÍN HIỆU THAM CHIẾU, không coi tín hiệu là giao dịch NSI đã khớp.
- Một agent mặc định. Chỉ dùng subagent hoặc Linear khi Kaiser yêu cầu cho VIKING.
- Repo đích duy nhất `https://github.com/Tung-1991/Viking_project.git`, nhánh main.
  Không đẩy lịch sử Git nền nhập từ repo khác; không force-push. Mã từ nguồn mới người dùng
  cung cấp cần được giữ khi chỉnh VIKING; không reset đè thay đổi chưa commit.
- Đọc mục lục `support/tests/README.md`, chạy nhóm liên quan offline. Không gửi lệnh hay
  Telegram thật để kiểm tra. Phân biệt kiểm tra khả năng sản phẩm với test lõi broker giả.
- Giữ tài liệu nghiệp vụ trong `support/docs/`; không thêm báo cáo audit theo ngày vào Git.
  Script/log/ảnh kiểm tra tạm ở `.artifacts/`. Không commit credentials, runtime hoặc sao kê.
- Backtest theo `support/docs/BACKTEST_SAMPLE.md`, dùng template và exporter đã có;
  không tự nạp preset vào tài khoản thật, không gửi lệnh/Telegram khi backtest.
