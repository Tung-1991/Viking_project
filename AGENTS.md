# Hướng dẫn agent trong repo VIKING

- Gọi người dùng là **thưa Kaiser** hoặc **thưa Ngài**; trả lời ngắn, có bằng chứng.
- Chỉ sửa repo VIKING. Không sửa hoặc dùng chung runtime, .env, token, venv với repo khác.
- Đọc README và `support/docs/VIKING.md` trước khi đổi nghiệp vụ; sửa EMA đọc thêm P2.md.
- Giữ các patch và thuật toán hiện có: entry/exit, danh mục, vốn, PAPER, lịch phiên,
  giao cắt, bảo vệ và Telegram. Không tự đổi preset hay tham số chiến lược.
- `config.VIKING_MODE=True` là khả năng cố định của sản phẩm, không cho settings/env mở REAL.
  DNSE dùng dữ liệu; gửi/sửa/hủy lệnh thật và OTP/token phải bị chặn ở backend/API.
- UI sáng, tên VIKING, RULE và các đường sửa chiến lược bị ẩn/chặn. PAPER và Telegram
  ghi rõ mô phỏng/tham chiếu, không coi tín hiệu là giao dịch NSI đã khớp.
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
