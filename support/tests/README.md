# Kiểm thử theo chức năng

Đọc mục lục này trước, rồi tìm và chạy đúng nhóm liên quan. Test không chạy cùng app.

| Nhóm | Nội dung |
| --- | --- |
| `runtime/` | Tài khoản, settings/preset, BOT chung, launcher, lưu trữ và log |
| `market/` | Nến, giá, phiên thị trường, volume và lô giao dịch |
| `signals/` | P2, EMA/RSI, điều kiện BUY, bộ nhớ và lịch sử tín hiệu |
| `protection/` | E, ARM, DYNAMIC, tỷ lệ bán, REPEAT và thông báo bảo vệ |
| `portfolio/` | Vốn, Priority, slot, WHIPSAW và khóa chuỗi lỗ |
| `execution/` | DNSE, queue, gửi/sửa/hủy/đối soát, SELL và REAL/PAPER |
| `positions/` | Quản lý vị thế, quyền BOT, ghi đè E/ARM/DYNAMIC và LƯU |
| `history/` | Lịch sử lệnh/khớp, PnL, giá hòa vốn và phí |
| `telegram/` | Định dạng, gửi/bỏ/gửi bù, phiên và sự kiện lệnh |
| `backtest/` | Replay, mô phỏng và xuất mẫu Excel |
| `ui/` | Dashboard, preview, bảng/menu, popup, DPI và độ phản hồi |
| `integration/` | Đối chiếu xuyên service/rule/execution/UI và dữ liệu cũ |

Từ gốc repo, ví dụ kiểm tra E/ARM/DYNAMIC:

```powershell
.\ckvnvenv\Scripts\python.exe support/tools/run_offline.py support/tests/protection -q -p no:cacheprovider --tb=short
```

Thay đường dẫn nhóm bằng một file để chạy hẹp hơn. Lệnh chạy toàn bộ nằm bên dưới.
`run_offline.py` dùng runtime tạm, bỏ credentials và chặn kết nối mạng.
Test REAL dùng broker giả; kết quả offline không thay nghiệm thu trên máy giao dịch.

Chạy toàn bộ theo hai lượt để kiểm tra khóa REAL của sản phẩm và các hợp đồng của lõi broker giả.
Lượt sản phẩm giữ cấu hình VIKING mặc định.

```powershell
$runner = 'support/tools/run_offline.py'
$product = @(
    'support/tests/runtime/test_viking_mode.py'
    'support/tests/signals/test_signal_tracking.py'
    'support/tests/ui/test_signal_dashboard.py'
    'support/tests/ui/test_signal_preview.py'
    'support/tests/market/test_volume_scanner.py'
)
.\ckvnvenv\Scripts\python.exe $runner @product -q -p no:cacheprovider --tb=short
$excluded = $product | ForEach-Object { "--ignore=$_" }
.\ckvnvenv\Scripts\python.exe $runner support/tests @excluded -o usefixtures=legacy_kernel -q -p no:cacheprovider --tb=short
```

`legacy_kernel` mở nhánh lõi kế thừa trong fixture khi runner đã chặn mạng.
Giữ hai lượt riêng khi kiểm tra khóa REAL, dashboard và preview của sản phẩm.

Mở rộng module cùng chức năng đang có; chỉ tách khi chủ đề hoặc fixture khác rõ ràng.
Giữ các ca khác đầu vào/trạng thái, dù cùng kiểm tra một phương thức. Khi gộp, cập nhật
import helper, đường dẫn nguồn và đối chiếu danh sách ca để tránh mất kiểm thử.
Fixture Tk dùng chung ở `conftest.py`; helper Telegram ở `telegram/helpers.py`.
Script thử dùng một lần, log, ảnh và báo cáo kiểm tra đặt trong `.artifacts/`, không đưa lên Git.

Các script ở `support/tools/` còn dùng lại: runner offline, preflight, phục hồi lệnh,
nạp preset VA, đọc payload vị thế, đối chiếu ngày vào lệnh, xuất backtest và mẫu Telegram.
Giữ chúng theo [hướng dẫn vận hành](../docs/VAN_HANH.md) và tài liệu nghiệp vụ.
