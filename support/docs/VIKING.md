# VIKING — sản phẩm tín hiệu

Luồng vận hành: DNSE → lọc volume VN100 → giao cắt EMA → sổ tín hiệu → UI/Telegram.
Dashboard/daemon Viking không mở queue, danh mục, PAPER broker hoặc execution.

- Phase 1 dùng rổ VN100 lưu trong repo và chạy nền theo phiên HOSE đã đóng. So hai
  nhóm liền nhau, mặc định 20 phiên mỗi nhóm, chọn cả hai chiều từ ±20%. Mã thiếu
  dữ liệu trong một phiên của hai nhóm được thử lại, chưa được cấp BUY.
  Danh sách **VN100** mở sẵn bên trái. Daemon tự quét khi DNSE đủ lịch và nến.
  **Quét lại** yêu cầu một lượt mới qua cùng worker, giữ kết quả hiện có trong lúc chờ.
  Worker xử lý tuần tự và đợi 5 phút sau khi một lượt kết thúc trước khi gọi lại cùng nhóm phiên.
  Bảng mặc định xếp theo độ lệch volume tuyệt đối. Bấm tiêu đề **KL ±%** để đổi thứ tự theo dấu.
  **Gửi Telegram** tóm tắt số mã tăng/giảm, tối đa bốn mã nổi bật mỗi chiều, phiên dữ liệu và số mã đã kiểm tra.
  Khi BOT ON và Telegram bật, daemon đưa bản VN100 vào hàng đợi mỗi thứ Hai từ 08:45 giờ Việt Nam,
  sau khi có kết quả quét. Bản tin đi theo mốc gom kế tiếp.
- Phase 2 dùng EMA nến ngày cập nhật theo giá trong phiên và bằng chứng giao cắt
  P2/VA, mặc định 3/6 từ 14:00. RSI BUY mặc định tắt và có thể bật trong tham số.
  WHIPSAW và xác nhận bổ sung chỉ hiện để quan sát.
  Khi BOT ON, SL −4% hoặc E tự kết thúc mô phỏng với giá tại thời điểm báo. E dùng cặp EMA riêng,
  mặc định 3/6, khi EMA nhanh nằm dưới EMA chậm. EXIT tay dùng giá đã ghi gần nhất.
  DYNAMIC / ARM lưu mốc tham khảo theo lượt vào Lịch sử và tín hiệu tiếp tục mở.
  Các tham số mặc định của sản phẩm được lưu trong `viking_signal`. Mỗi tín hiệu giữ snapshot lúc phát.
- DYNAMIC dùng lõi bảo vệ hiện có: giữ 72% lãi đỉnh trước ARM, lấy sàn cao hơn khi ATR trail
  được bật và giữ sàn qua restart. Khi giá còn trên ENTRY và chạm sàn, báo DYNAMIC.
  Lượt tiếp theo xét giảm thêm 2,8% từ giá đã phát cảnh báo trước. Khi lãi đỉnh đạt +4,5%,
  ARM tiếp quản với bước lùi 2,8 điểm % lãi. Các ngưỡng nằm trong settings, ATR START/TRAIL
  dùng tham số rule của workspace. Tín hiệu mở trước bản cập nhật tiếp tục dùng snapshot cũ.
- `signal_tracking.json` là document SQLite riêng chứa ID, giá/thời điểm entry,
  snapshot rule, NEW/FOLLOWING/PAUSED/CLOSED, diễn biến giá, mốc exit và outbox.
  `signal_rules.json` giữ quan sát chỉ báo/giao cắt riêng, không đổi ledger cũ.
- NEW báo BUY. FOLLOWING nhận tin chốt mô phỏng. NEW và PAUSED vẫn tự chốt khi
  gặp SL hoặc EMA với BOT ON. Tin chốt Telegram cần FOLLOWING ở thời điểm chốt. Một mã một vòng mở.
- Giá mốc cố định lúc phát. Tín hiệu mở vẫn được theo dõi khi mã rời bộ lọc VN100.
  Tín hiệu cũ giữ các mốc exit trong snapshot của chúng.
- Worker Telegram trong daemon ghi TÍN HIỆU THAM CHIẾU; outbox/lease chống trùng theo ID và occurrence.
  BUY, EXIT SL/E và VN100 tự động được gom theo mốc 30 phút (HH:00/HH:30 giờ Việt Nam),
  chỉ gửi khi có sự kiện. Mỗi mã vẫn ghi giá và giờ vào/ra ngay, không trì hoãn rule. Bản tin
  ghi cả BUY đã đóng trong cùng kỳ, có nhãn đã EXIT; retry trong ngày, giữ giá sự kiện và receipt.
  Nếu bản tin vượt giới hạn Telegram thì tách vừa đủ. Gửi thử và gửi tay VN100 vẫn theo yêu cầu trực tiếp.
  **Kết nối → Gửi thử Telegram** gửi một tin kiểm tra bằng token/chat ID trong form, kể cả khi BOT OFF.
  Tin kiểm tra đi trực tiếp tới Telegram và để nguyên sổ tín hiệu.
  Tin tự động theo tín hiệu gồm BUY và EXIT SL/EMA. Tin chốt dùng giá ra và P/L đã lưu, thử lại trong ngày
  khi BOT ON. Tín hiệu thủ công đã kết thúc hoặc chưa bật báo thoát không sinh tin chốt.
  Daemon tiếp tục chạy sau khi đóng cửa sổ nếu BOT ON. Mở lại VIKING, chuyển BOT OFF rồi đóng cửa sổ
  để dừng daemon. Launcher cho mở UI trong khi daemon chạy và vẫn chặn cập nhật source khi daemon còn chạy.
- Restart giữ trạng thái. Không nhập lệnh PAPER hay gửi lại thông báo giao dịch cũ.
- Nút **Tham số** chỉnh **Lọc khối lượng VN100**, **Vào**, **E** và **SL và bảo vệ lãi**.
  Khi đọc bộ tham số cũ, Viking dùng cặp EMA Vào làm mặc định cho E.
  Khóa REAL vẫn cố định ở backend/API.
- Bảng **Đang theo dõi** hiện ngày/giờ vào, giá vào/hiện tại, P/L, trạng thái, SL/DYNAMIC/ARM và giờ cập nhật. P/L giá là phần trăm
  thay đổi từ giá vào đến giá ghi nhận cuối, trước phí. **Lịch sử** hiện thời điểm chốt,
  ENTRY, thời điểm chốt, giá sự kiện, P/L, lý do, tình trạng Telegram và các lượt DYNAMIC/ARM.
  Kết thúc thủ công dùng giá ghi nhận cuối. Có xuất Excel và cửa sổ Thông báo xem hàng đợi/receipt.
  Back/Next và danh sách ngày mở bản chụp phiên đã lưu, không tác động BOT. Daemon lưu riêng
  `history/signal_sessions/YYYY-MM-DD.json` theo giờ Việt Nam, tối đa một phút/lần và khi đổi pha/kết quả lọc;
  giữ lâu dài, không tái dựng các phiên chưa có dữ liệu. Bản lưu chỉ đọc, giữ tham số và giá/nến đã ghi.
  Phiên có ENTRY/EXIT trong sổ tín hiệu nhưng chưa có bản chụp vẫn chọn được; mở Lịch sử sự kiện thật,
  ghi rõ chưa có bản chụp bộ lọc/giá, không dùng dữ liệu hôm nay thay lịch sử.
  VN100 có tìm mã, lọc qua/không qua, tăng/giảm, thiếu dữ liệu; hiển thị KL TB hai nhóm và khoảng phiên.
  Theo dõi mặc định **Tất cả mã**: một vòng mới nhất mỗi mã, ưu tiên đang mở, giữ cả mã đã EXIT
  cùng ngày/giờ và lý do chốt. Bộ chọn **Đang mở / Đã EXIT / Tất cả lượt** tách trạng thái và các vòng lặp.
  Mã đã EXIT không bị xóa, cũng không được mở lại khi xem lịch sử; menu thao tác chỉ áp dụng vòng đang mở.
  Watchlist VN100 có STT, PREVIEW/EMA vào/EMA thoát/RSI/WHIPSAW, giá SL và mốc cảnh báo kế tiếp
  của DYNAMIC/ARM theo tín hiệu đang mở. **Xuất Excel** lưu các hàng đang hiển thị theo đúng thứ tự.
  Bấm một lần vào mã để xem Preview bên phải. Preview hiện **Chờ vào**, **Đủ điều kiện** hoặc
  **Đang theo dõi thoát**, cùng dữ liệu, điều kiện và các mốc tương ứng của mã đó.
  BOT OFF không làm mất preview: daemon vẫn tính quyết định chỉ đọc, không sinh tín hiệu/outbox.
  Cache nến chỉ cung cấp số tham khảo, không được gắn nhãn BUY mới hoặc trộn sai cặp EMA.

Regression: `signals/test_signal_tracking.py`, `runtime/test_viking_mode.py`.
Các mục giao dịch bên dưới chỉ là lõi kế thừa, không phải luồng vận hành hiện tại.

---

# VIKING MODE — ghi chú phiên bản PAPER kế thừa

Bản vận hành VIKING dùng DNSE lấy dữ liệu và Telegram phát tín hiệu; danh mục PAPER
mô phỏng vốn, entry và exit. `config.VIKING_MODE=True` buộc PAPER trong settings/runtime,
khóa gửi/sửa/hủy lệnh REAL và các request thay đổi trạng thái DNSE kể cả có token.
Daemon không đọc danh mục REAL; UI không đối soát tài khoản REAL.

Giữ thuật toán và preset; cập nhật code không tự nạp đè workspace đã có. Workspace
Viking mới dùng preset riêng `VIKING.json` và bộ merge đã kiểm tra của launcher, không dùng bộ
default kỹ thuật khác trong khi RULE bị ẩn. Preset: ngân sách 60 triệu, MAX 4 mã,
EMA BUY 3/6, giờ mua 14:00, VA quét trước X=2, TP +9% bán 35% GỐC,
ARM +4,5% bán 35% GỐC, DYNAMIC ALERT giữ lãi 72%, E AUTO 100% phần còn lại.
Ngân sách phân bổ và số dư PAPER là hai cấu hình riêng; preset không reset số dư PAPER.
RULE, bypass giao cắt,
OTP và sửa chiến lược bị ẩn/chặn trong UI. Các mục mô tả RULE/REAL dưới đây là ghi chú
lõi kế thừa để bảo trì, không cấp khả năng giao dịch thật cho bản VIKING.
Telegram giữ cơ chế gửi/chống trùng/retry, thêm nhãn VIKING và MÔ PHỎNG.
Repo cập nhật chỉ là `Tung-1991/Viking_project`, không chuyển nguồn từ repo khác.

---

# VIKING — ghi chú repo cho AI/dev

Hướng dẫn gửi đối tác: [VAN_HANH.md](VAN_HANH.md). Code là nguồn sự thật;
setting đang chạy nằm riêng theo tài khoản, không suy ra từ ảnh/backtest cũ.
Tên hiển thị chung ở `viking_v2/branding.py`; giữ package/runtime cũ để tương thích.
Chân trang ghi `VIKING V1.0 - <HEAD 7 ký tự>` của checkout tại lúc mở app; không gọi
Git/network trong vòng vẽ UI. Không tìm được Git HEAD thì ghi LOCAL, không dựng mã bản.
Source cập nhật từ repo private `Tung-1991/Viking_project`, được Ngài chỉ định ngày 15/10/2026.
URL trong `support/repository.json`; Git trên mỗi máy cần quyền đọc repo này.
Chuyển VPS bằng bộ ba `START_SYSTEM.bat`, `support/launcher.ps1`, `support/repository.json`
chép thủ công rồi chọn BAT 2. Chỉ đổi origin thuộc `previous_urls`, sau fetch/xác thực,
kiểm tra đường dẫn và backup; không tự đổi repo khác, không dùng ref cũ nếu fetch lỗi.
Backup cập nhật trong `.artifacts/update-backups/` giữ 3 bản hoàn chỉnh gần nhất;
chỉ dọn đúng thư mục timestamp có `revision.txt` sau khi tạo xong bản mới. Không theo junction/symlink.

## Đường đi chính

DNSE → `services/daemon.py` lấy dữ liệu, tạo decision theo từng sổ →
`dashboard/actions.py` điều phối → `rules/planner.py` tạo intent →
`trading/execution.py` gửi/đối soát → `trading/state.py` quản lý vị thế.
UI/Telegram không thay rule.
Nút P2 **BỎ** là override tạm theo mã/sổ cho tùy chọn cần cắt lên trong RULE;
dùng chung nhánh rule OFF, giữ các điều kiện BUY khác, bộ nhớ EMA và chống trùng.
Sau một lần gửi BUY bằng bypass, nút tự về RULE, không đợi khớp; từ chối/timeout
cũng không dùng lại. Chưa gửi/chờ OTP thì giữ ON. Lệnh vừa gửi vẫn được đối soát;
phản hồi cũ không tắt lượt bật mới. Bấm lại/khởi động lại cũng về RULE; trạng thái
chỉ ở runtime, không ghi preset/settings.

| Nơi trong viking_v2 | Trách nhiệm |
|---|---|
| `config.py` | Default duy nhất, chuẩn hóa/nạp/lưu settings |
| `rules/business.py`, `entry_filters.py`, `state.py` | EMA/RSI, P1, BUY/thoát, chờ giờ/xác nhận, chống trùng |
| `trading/portfolio.py`, `services/signal_coordinator.py` | Vốn, sizing, giữ slot Priority, xếp BUY |
| `trading/orders.py`, `execution.py`, `state.py`, `storage.py` | Queue, fill, SQLite, quản lý/đối soát |
| `connections/` | DNSE, giá/WS, Telegram và popup kết nối |
| `dashboard/`, `rules/window.py` | UI/preview/settings; không nhân bản thuật toán |
| `backtest/` | Mô phỏng dùng chung rule/sizing, không chứng minh giá khớp/độ trễ LIVE |

`support/launcher.ps1`/`START_SYSTEM.bat`: môi trường, update, start Windows.
BAT 3: `support/presets/VIKING.json` qua `tools/apply_va_preset.py`; chỉ sửa
danh sách/hạn mức/P1/max mã, EMA BUY 3/6, mua từ 14:00 và E AUTO (tạm từ 15/10/2026: EMA ON, RSI SELL OFF), bổ sung TP/IND_EXIT cho trade BOT mới (không bỏ
mode cũ). Từ 21/10/2026 còn đặt rõ SL vào lại −2,8% và lùi đỉnh/bước LẶP 2,8%,
không giữ lại hai mức 2,5% cũ trên máy. ARM VA từ 21/10/2026 là +4,5%, lùi đỉnh 2,8%,
bán GỐC và LẶP ON; ngưỡng GIỮ LÃI tới MFE cũng hạ về 4,5% cho đúng biên ARM.
Từ 03/11/2026, preset đặt tỷ lệ bán ARM/DYNAMIC **35% GỐC** thay 33%; giữ cách làm
tròn xuống lô 100: 600 CP × 35% = 210 CP → bán 200 CP.
E có tỷ lệ bán riêng `indicator_exit_sell_pct`, mặc định/preset 100%,
`indicator_exit_sell_basis=REMAINING`, `indicator_exit_repeat_enabled=true`.
Từ 05/11/2026 preset bật TP +9%, `take_profit_sell_pct=35` GỐC, một lượt TP đã khớp
mỗi trade và `sell_wait_policy=RECHECK`. TP có tỷ lệ riêng với ARM/DYNAMIC/E;
không tự bật TP cho vị thế cũ khi nạp preset. Từ 22/10/2026,
preset đặt Telegram ON và GỬI BÙ TIN CŨ OFF; giữ token/chat ID, rule khác/runtime;
yêu cầu app/daemon dừng. BAT 2 chỉ update source;
BAT 3 xác nhận nạp preset trên tài khoản máy đích, không đồng bộ settings.json toàn bộ.
Backup preset gom vào `runtime/accounts/<ID>/backups/`, tối đa 3 bản khác nhau gần nhất;
RuntimeBridge tự gom/dọn tên `settings.before-va-YYYYMMDD-HHMMSS-xxxxxxxx.bak` cũ khi mở app.
Preset không đổi không ghi lại settings hay sinh backup; lỗi ghi settings vẫn giữ bản vừa sao lưu.
Chỉ dọn backup thuộc mẫu này; không xóa SQLite, lịch sử, EMA, cache hoặc khóa tiến trình.
Preset VA từ 05/11/2026 là 60 triệu: MSN 16, VIX 12, VPB 15, IDC 17 triệu,
100%, MAX=1; HCM chuyển Alert, hạn mức 0 và chuyển đủ 12 triệu sang VIX AUTO.
HCM/CTS/QCG vẫn được theo dõi nhưng không giữ slot BUY mới. Entry dùng EMA BUY 3/6,
bật khung mua từ 14:00 cho toàn bộ mã (đổi từ 13:00 ngày 05/11); EMA SELL/RSI giữ theo máy. VIX được đặt AUTO
khi nạp preset, các lựa chọn Alert khác vẫn giữ. IDC không mượn cap mã khác.
Preset bật VA QUÉT TRƯỚC với X=2, tương ứng hôm nay + một phiên giao dịch trước
khi phiên hiện tại đã mở; preview ghi LÙI 1 PHIÊN. Ví dụ thêm mã ngày 20/10 được
xét cắt ngày 19/10, không quét lùi thêm 16/10. Không reset bộ nhớ EMA khi nạp preset.
Giữ tên file `VIKING.json` để tương thích đường nạp preset hiện có.
Từ 22/10/2026 thêm QCG (Quốc Cường Gia Lai) vào watchlist/Priority ở chế độ Alert,
hạn mức 0; chỉ theo dõi/báo tín hiệu theo công tắc Telegram và điều kiện EMA/RSI.
Popup Priority chọn AUTO / ALERT, mục đang chọn được tô rõ. ALERT là đang theo dõi,
không phải tắt theo dõi; bảng cũng ghi AUTO / ALERT thay nhãn Bật dễ nhầm.
QCG không giữ slot BUY mới hoặc mượn vốn bốn mã. MAX BOT vẫn 4, tổng 60 triệu.
Merge preset bổ sung QCG Alert và giữ lựa chọn Alert sẵn có của các mã còn trong Priority.
Priority Alert giữ tên trong danh sách theo dõi nhưng được loại khỏi danh sách giữ
slot mới ở service/UI/backtest; cổ BOT đã khớp vẫn tính slot/vốn thực tế.
Khi VỐN RIÊNG OFF, chỉ chia/giữ ngân sách mặc định cho Priority Bật.
Không tạo lệnh BOT cho Alert; lệnh MANUAL vẫn theo quyền riêng. Popup lưu Priority
kiểm tra số mã Bật có vốn, không lấy tổng Bật + Alert so với MAX. Khi VỐN RIÊNG ON,
mã Bật nhưng hạn mức/mức dùng hiệu lực 0 cũng không giữ slot BUY mới; vẫn lưu đúng
công tắc Bật, không tự chuyển sang Alert. VỐN RIÊNG OFF bỏ qua hạn mức nháp nên
mọi mã Bật vẫn giữ slot. Cổ BOT đã khớp luôn tính slot thực tế. BACKTEST đồng bộ cả
`priority_alert_symbols`, không tự mô phỏng BUY mã Alert.
Từ 20/10/2026 thay HDB bằng VPB trong watchlist/Priority và chuyển nguyên cap 15 triệu;
không đổi rule hoặc chuyển lịch sử, chuỗi lỗ/khóa và bộ nhớ EMA của HDB sang VPB.
TRACE ON cho bảy mã, 14:00–14:30 mỗi 2 phút (16 mẫu/mã/sổ, 112 mẫu/sổ, gồm mốc cuối), kể cả không BUY.
`support/tests/`/`support/tools/`: regression offline, preflight, phục hồi có kiểm tra.
Test chia theo chức năng; xem [mục lục kiểm thử](../tests/README.md) để chọn nhóm/file
liên quan. Mở rộng module đang có; script thử dùng một lần nằm ngoài Git trong `.artifacts/`.
Đối chiếu CP bán được từ API thật: tại gốc repo chạy
`ckvnvenv\Scripts\python.exe -X utf8 support/tools/position_payload.py --account <ID> --symbol MSN`.
Tool chỉ GET vị thế đúng tài khoản, không gửi token giao dịch/lệnh/Telegram hoặc ghi
settings/runtime; chỉ in giờ nhận, HTTP status và các trường vị thế của mã đã chọn.
`tradeQuantity_total=null` là thiếu/không hợp lệ, không phải 0; không có mã hoặc lỗi
403 được báo riêng. Payload không chứa API key/secret/header hoặc vị thế mã khác.

Backtest qua yêu cầu người dùng phải theo [BACKTEST_SAMPLE.md](BACKTEST_SAMPLE.md):
đọc preset trước khi chạy, dùng `support/tools/export_backtest_sample.py`, mỗi mã
một Excel/một sheet theo mẫu CTS. Chỉ giao file cuối; snapshot/giá/log trong
`.artifacts/<lần-chạy>/`. Hướng dẫn cho agent được lưu ở `AGENTS.md` gốc repo.

## Bất biến cần giữ

Nghiệp vụ P2 và đối chứng: [P2.md](P2.md).

- P2 giữ nền panel tối, không tô nền/viền theo trạng thái; chỉ màu chữ trạng thái và badge có khung:
  ✓ xanh = EMA cắt hợp lệ, còn lượt mua;
  × đỏ = chưa có lần cắt hợp lệ; = vàng = đã có lệnh hoặc đủ lượt mua. MSN đang giữ
  với MAX=1 phải vàng, kể cả vị thế không thuộc lượt BUY BOT. Có vị thế và được mua
  thêm thì vẫn xét EMA/lượt còn lại. BOT OFF, giờ mua, RSI/vốn không đổi màu P2;
  Đang giữ với MAX ≥ 2 và còn lượt mua thêm: nhãn P2 hiện CHỜ MUA THÊM hoặc
  EMA ĐẠT · MUA THÊM theo cổng EMA; không xác nhận đủ vốn/RSI hay quyền gửi lệnh.
  bộ kiểm tra đặt lệnh giữ nguyên. Regression: `signals/test_p2_buy_badge.py`.
- P2 mặc định giữ tổng số lần cắt cả khi đang giữ/có BUY chờ, cạnh số CP; chỉ cộng số lần
  đã quan sát/tái dựng trong đúng X phiên gần nhất theo setting (mặc định 3,
  gồm phiên hiện tại khi đã mở; trước giờ mở/cuối tuần dùng X phiên đã qua),
  bỏ ngày nghỉ. P2 tự tải lịch sử ở cả VA và X PHIÊN, không cần bấm đổi góc xem;
  mặc định ghi `X PHIÊN GẦN NHẤT` cho bộ đếm X phiên. Nút ⇄ đổi góc xem sang `TỔNG TỪ KHI THEO DÕI`
  (tổng từ khi theo dõi, giữ số hiển thị qua BUY) và ngược lại; không đổi RULE,
  ID/đã dùng hoặc màu cổng BUY. Dòng phạm vi ghi ngày đếm và kèm `TỪ dd/mm` theo
  ngày thêm mã hoặc `BÁN dd/mm` của lần bán hết gần nhất có bằng chứng cùng mã/sổ
  trong giai đoạn theo dõi hiện tại; tooltip giữ ngày giờ đầy đủ. Đây chỉ là thông tin
  hiển thị. Mốc cắt cũ ngoài cửa sổ chỉ giữ tham khảo, không cộng vào tổng X.
  Nhánh đếm state local và API cùng đúng X phiên.
  Khi đủ dữ liệu và 0 lần cắt, bộ đếm ghi `0 LẦN CẮT`; dòng phạm vi ưu tiên ngày
  đếm và mốc theo dõi/bán hết (ví dụ `22–26/10 · TỪ 13/10`);
  thiếu dữ liệu/tải chưa xong ghi riêng, không xác nhận số 0 dự phòng.
  Tổng từ khi theo dõi ghi ngày bắt đầu và `CẮT GẦN NHẤT` nếu đã có mốc;
  nhãn/phạm vi dài tự xuống dòng. Số phiên luôn sửa được trong RULE. Tải để xem không cấp tín hiệu BUY cho VA,
  không thay ID/đã dùng/reset của rule; VA QUÉT TRƯỚC vẫn là quyền dùng tín hiệu riêng.
  Chưa có cổ hiện 0 CP; chưa có số đếm
  hoặc chưa tải được thì UI hiện 0 LẦN CẮT theo yêu cầu người dùng. Đây là giá trị
  dự phòng hiển thị; bằng chứng đếm bên trong vẫn giữ None nếu chưa xác định. Lần cắt gần nhất dùng icon
  mũi tên lớn 20px (lên xanh, xuống đỏ) kèm ngày giờ; không lấy mốc mua làm giao cắt.
  Mốc bắt đầu theo dõi nằm trong tooltip; chưa ghi nhận giao cắt thì hiện CHƯA CÓ MỐC CẮT.
  Đã tải lịch sử nhưng không có giao cắt hiện ĐÃ QUÉT XP ở cả VA/X; đang tải/lỗi
  hiện riêng, không coi API trả rỗng toàn khoảng là đã quét đủ. Hint ghi phạm vi
  phiên thực tế (không kết thúc ở cuối tuần), số mẫu DNSE và số lượt API/cache.
  Nút ↻ tải lại dữ liệu và giữ góc xem. Mode giao dịch chọn trong RULE và là nguồn
  duy nhất cho badge CẮT: ĐẠT/CHỜ; đổi góc xem không đổi màu hoặc quyền BUY.
  VA không dùng lịch sử: nhanh > chậm mà chưa có mốc cắt hợp lệ thì đỏ,
  chờ xuống rồi lên. Đổi cặp EMA BUY không dời mốc theo dõi VA: tính lại theo cặp
  mới trong khoảng đã theo dõi, giữ mốc BUY khớp/SELL hết và chống thử lệnh lặp;
  QUÉT TRƯỚC OFF vẫn phục hồi khoảng đã theo dõi, chỉ cấm cắt trước admission.
  Khi đã có reset khớp (ví dụ E bán hết), dựng lại từ mốc khớp cuối thay vì tải phần
  trước reset; VA không giới hạn ba phiên. Bộ đếm ba phiên trên preview là góc xem riêng.
  Thiếu giá thì CHỜ DỮ LIỆU, không dựng tín hiệu. Nạp lại preset không đổi cặp giữ state.
  X PHIÊN dùng lịch sử: nhanh > chậm và có cắt lên hợp lệ,
  chưa dùng trong X phiên gần nhất thì xanh; không có thì đỏ. Nhanh <= chậm
  ở cả hai mode chỉ chờ cắt lên mới. Đang có BUY chờ hoặc đủ MAX thì vàng.
  Tải giá luôn bật để preview; chỉ mode dùng lịch sử mới nhận mốc lịch sử làm
  tín hiệu. Máy mới chưa có watch/cache vẫn tải nến ngày nền + X phiên giá phút,
  hiện đủ EMA/RSI, tổng số cắt và mốc gần nhất; UI không ghi vào state đặt lệnh.
  Runtime cũ: dựng lại cửa sổ gần nhất bằng API khi bật mode lịch sử, giữ ID/đã dùng;
  giao cắt TICK khôi phục ở cuối cùng phút không được coi là một sự kiện mới.
  Lịch DNSE chỉ có ngày tương lai được bổ sung ngày quá khứ từ nến ngày thật;
  không coi ngày trước đầu lịch là ngày nghỉ, không bịa ngày tương lai.
- Giá nội bộ là **nghìn đồng**; adapter DNSE chuyển giá lệnh/tài khoản sang đồng.
  Phí settings là %, phép tính dùng tỷ lệ; BUY lô 100, kiểm tra tiền gồm phí.
- REAL/PAPER có queue, vị thế, vốn, cooldown/BLOCK riêng. Cả hai quản lý vị thế;
  chỉ sổ đang chọn tạo BUY BOT mới. BOT chung OFF chặn cả BUY BOT và SELL tự động
  SL/TP/E/ARM/DYNAMIC ở cả hai sổ, kể cả yêu cầu chờ chưa gửi và trước hand-off.
  Hủy yêu cầu tự động chắc chắn chưa gửi (gồm phần dư local), không hủy lệnh đã lên
  broker hoặc xóa trạng thái UNKNOWN; dữ liệu/đối soát/MANUAL vẫn hoạt động.
  Nút chung mang nhãn BOT ON/CHỜ/OFF; CHỜ sau SELL MANUAL chỉ khóa BUY, vẫn xét SELL.
  BOT của từng vị thế là quyền riêng, có thể chặn cả BUY thêm và SELL tự động.
  Backtest mặc định mô phỏng BOT ON; không dùng OFF làm ngoại lệ để tự bán.
  Regression offline: `runtime/test_bot_global_switch.py`, `execution/test_execution_regressions.py`.
- P3 hiện gọn `LỖ n/ngưỡng · 5h20` khi khóa giờ, `· KHÓA` khi khóa hẳn;
  chưa khóa hiện thời lượng cấu hình hoặc `· TAY`. Chi tiết giữ trong tooltip.
  Rê chuột xem đúng mã/sổ và mốc bắt đầu/kết thúc. Đọc ledger ở nền, không viết
  timestamp/reset chuỗi khi preview; thiếu dữ liệu hiện chờ/lỗi, không giả định 0.
  Nút **MỞ** ở P3 luôn hiện, chỉ bật khi mã đang khóa do chuỗi lỗ; xác nhận đúng mã/REAL-PAPER,
  kiểm tra lại và xóa riêng khóa/chuỗi của mã đó. Không reset PNL/phí, cooldown mã
  khác, vị thế/lịch sử/vốn hoặc quyền EMA/WHIPSAW; vẫn phải đủ tín hiệu mua mới.
  Mốc thiếu ở ledger cũ chỉ lấy từ lượt đóng lỗ đã lưu, không dựng giờ hết khóa.
  Khóa giờ vẫn tự hết theo thời gian thực, khóa hẳn vẫn giữ qua restart/đổi mode.
  Regression: `portfolio/test_loss_lock.py`.
- Fire-and-forget: BUY bị chặn ghi lịch sử/chống trùng rồi bỏ, không mua lại khi có slot.
  Mỗi giao cắt BUY BOT chỉ được thử đặt một yêu cầu; khớp 0 rồi hủy/từ chối/hết hạn/lỗi
  không đặt lại hoặc báo lại cùng tín hiệu. Dấu đã thử đặt lưu riêng theo mã/sổ/ID cắt,
  giữ qua restart/quét lịch sử và dọn queue; nâng cấp nhận dấu từ lệnh cũ còn lưu.
  Dấu này không giả khớp, không tiêu thụ/reset bộ nhớ EMA; giao cắt mới vẫn được xét.
  Chỉ chờ giờ/X phút theo setting; restart bỏ candidate/BUY BOT chưa gửi. BOT OFF
  hủy cả SELL tự động chưa gửi/chờ cổ; giữ MANUAL ngoài giờ, lệnh đã gửi/UNKNOWN,
  vị thế và cooldown. Không phát lại log.
- Timeout gửi là chưa rõ kết quả, không POST lại trước đối soát. PendingCancel chưa
  phải hủy xong. Fill tích lũy chỉ áp dụng phần tăng mới; queue/vị thế cùng transaction
  SQLite. Khớp từng phần thuộc cùng lệnh/trade, không tự tách sổ.
- BUY mới vẫn theo khung giờ mua (default từ 14:00, preset VA từ 05/11 là 14:00). BUY BOT chưa gửi/không khớp
  không chuyển thành yêu cầu mua ngày sau. MTL không có đối ứng có thể bị hủy ngay;
  MARKET trên HOSE/HNX hiện được adapter gửi dưới dạng MTL, không phải LO chờ hàng.
- BUY BOT đã khớp một phần, phần LO hết hiệu lực được mua nốt **chỉ trong 1 ngày
  giao dịch kế tiếp**, giữ giá LO cũ, cùng intent/trade/lượt BUY. Lịch DNSE quyết định
  ngày kế tiếp; không đoán cuối tuần/ngày lễ. Chỉ gửi sau khi lịch sử đúng ngày xác
  nhận lệnh cũ kết thúc và lượng khớp cuối cùng; không rõ thì giữ chờ đối soát.
  Hủy tay, đã thoát/đang thoát hết, OFF, thiếu sức mua/biên giá hợp lệ vẫn chặn. Restart
  giữ phần dư hợp lệ; không đòi tín hiệu BUY mới hoặc khung 14:00 cho phần dư.
  Lệnh bị hủy tay không tự mua lại; MTL chỉ được mua nốt nếu đã xác nhận phần dư LO
  và giá LO từ broker. Bảng chạy giữ kết quả hủy/hết hiệu lực trong ngày; Telegram
  nhóm LỆNH & KẾT QUẢ báo tiến độ và phân biệt MUA MỚI/MUA NỐT PHẦN DƯ/HẾT HIỆU LỰC.
  Hết hiệu lực bình thường không phát ORDER_FAILURE. Regression: `signals/test_buy_remainder.py`.
- BUY dư là con của đúng `trade_id`/mã/sổ/gói, dùng dòng con sẵn có ở bảng chạy;
  khớp thêm không tạo lượt BUY hay vị thế mẹ mới. ARM/DYNAMIC bán một phần còn cổ
  giữ mẹ mở và cho phần dư tiếp tục theo hạn cũ. Tỷ lệ GỐC lấy tổng CP đã khớp của
  mẹ, gồm cổ chưa về T+2; không lấy số đặt mua/phần con chưa khớp làm cơ sở bán.
  Yêu cầu thoát hết đã được kiểm tra để gửi (SL, E/TP bán 100% hoặc bán hết bằng tay), hoặc
  mẹ đã hết cổ, khóa mua nốt và hủy mọi BUY dư của đúng mẹ; không hủy lệnh mẹ khác.
  BUY local được hủy ngay, BUY broker phải gửi hủy và giữ `CANCEL_PENDING` đến
  snapshot kết thúc; thiếu token/ID, timeout hay restart vẫn giữ khóa/đối soát,
  không POST lại BUY. Không gửi hủy bằng ID của phiên cũ có thể bị tái sử dụng.
  SELL thoát rủi ro vẫn xử lý khi đang hủy BUY. CP khớp thêm trong lúc hủy được ghi
  đủ vào cùng mẹ; sau khi BUY kết thúc, nối vào đúng yêu cầu thoát hết đã khớp,
  tiếp tục kiểm tra T+2/KEEP/RECHECK/BOT/quyền vị thế như cũ. Không hồi sinh SELL
  đã hủy/bị từ chối; E RECHECK mất điều kiện giữ cổ còn lại nhưng không tự bật lại
  BUY dư đã hủy. Mẹ chỉ đóng khi hết cổ và BUY con đã kết thúc. UI ghi rõ
  `LƯỢT MẸ ĐANG THOÁT`, `CHỜ XÁC NHẬN HỦY`, `KHÓA MUA NỐT`. Replay backtest
  khớp đủ không có BUY dư, giữ cùng cách tính số CP thực khớp và tỷ lệ bán.
  Regression: `signals/test_buy_remainder.py`, `execution/test_running_order_groups.py`.
- BUY BOT đã gửi nhưng khớp 0 và bị hủy/hết hiệu lực giữ **bản ghi tham khảo** đến hết
  ngày giao dịch kế tiếp, không phải yêu cầu mua: không giữ vốn, slot/lượt BUY hoặc
  chặn tín hiệu mới. Chuột phải **Bật mua…** để chọn khối lượng/giá LO và xác nhận tạo
  lệnh **MANUAL mới**, chỉ đặt trong ngày giao dịch kế tiếp của lệnh gốc, được trước
  14h và khi BOT mua tự động OFF. Không tự nâng giá; vẫn kiểm tra tiền, biên giá,
  quota/slot và đối soát lệnh gốc. Khớp được quản lý như một lượt BUY mới với SL/TP/
  Protect; hủy bản ghi/lệnh cũ không tự bật lại, không lặp cache vô hạn từ lệnh bật tay.
  Dòng tham khảo hiển thị LO/PnL/MAE/MFE/SL/TP/Protect **GIẢ ĐỊNH**, dùng LO gốc hoặc giá
  tín hiệu gốc; không dùng giá trần dự trù vốn. Thiếu giá gốc dùng mẫu giá G1 đầu tiên và
  ghi rõ nguồn, hoặc chuột phải **Giá LO giả định…** để chọn mốc. Số liệu lưu trong metadata
  `buy_watch.simulation`, chỉ đo từ các mẫu khớp G1 quan sát được sau lệnh gốc/reset, không
  lấy high/low cả ngày hoặc tự bù lịch sử. Đổi mốc đo lại; không sửa lệnh/vị thế/PnL thật,
  không tự cấp quyền BUY/SELL. Popup bật mua thật xem lại LO/KL; khớp thật có metrics riêng.
  Nút HỦY LỆNH CHỜ/menu Hủy cho phép bỏ dòng THAM KHẢO ngay tại local, không cần OTP
  hoặc gọi hủy broker cũ. Dòng đã bỏ không hiện lại sau refresh/restart/đối soát;
  giữ nguyên trạng thái/ID broker và lịch sử gốc, không mở lại quyền BUY tự động.
  BUY khớp 0 đã hủy/hết hạn/từ chối/thất bại nhưng chưa có bản ghi THAM KHẢO cũng
  bỏ được bằng HỦY, gồm yêu cầu local bị BOT OFF. Kết quả local hiện hết ngày kết thúc;
  queue tự dọn sau 24 giờ từ lúc kết thúc, lịch sử vẫn giữ. Không bỏ UNKNOWN/lệnh đang
  hoạt động hoặc phần đã khớp theo thao tác này. Cột phí không dùng hạn gửi yêu cầu
  để ghi HẾT HẠN; hint phân biệt hạn gửi với thời gian lưu kết quả.
  Dọn font/biến/ảnh Tk do GC ở worker được chuyển về heartbeat UI; không gọi Tcl
  từ worker đang giữ transaction, tránh treo khi ẩn cache rồi refresh PNL/bảng.
- SL AUTO bán 100%; TP dùng `take_profit_sell_pct` (mặc định tương thích cũ 100%,
  preset VA 35%), luôn tính trên tổng CP mua đã khớp của trade (GỐC), làm tròn lô
  và giới hạn theo cổ còn giữ như ARM. Một lượt TP đã khớp cho cả trade, lấy bằng
  chứng `TAKE_PROFIT` trong `TradeCycle.exit_events`, giữ qua restart; không tự mở
  lượt mới khi giá giữ trên ngưỡng hoặc xuống rồi vượt lại. Chờ/hủy chưa khớp không
  tiêu lượt. Khớp/cổ về từng phần hoàn tất cùng tỷ lệ của yêu cầu đầu; RECHECK vẫn
  bỏ phần chưa gửi khi giá xuống dưới TP. KEEP giữ yêu cầu cũ. Kiểm tra lại giá
  trước hand-off; không hủy lệnh đã gửi chỉ vì giá đổi. TP bán một phần không reset
  đỉnh/lượt ARM hoặc bộ nhớ BUY. Ví dụ đạt +9% bán TP, lên +12% giữ tiếp, xuống
  +9,2% ARM bán thêm theo GỐC. SL/E được thoát hết số còn giữ, có trừ cổ đã dành
  cho lệnh broker đang hoạt động. Ưu tiên: SL → TP 100% → E AUTO → TP một phần → PROTECT;
  yêu cầu TP RECHECK chưa gửi mất điều kiện có thể nhường ARM ngay.
  E dùng `indicator_exit_sell_pct` (mặc định 100%),
  ARM dùng `normal_sell_pct`, DYNAMIC dùng `dynamic_sell_pct`; AUTO/ALERT riêng. E độc lập với ARM.
  E có GỐC/CÒN LẠI và LẶP riêng: GỐC tính trên tổng CP mua đã khớp của trade;
  CÒN LẠI (mặc định) tính trên CP chưa bán. Ví dụ 1.000 CP, 33%: GỐC 300 rồi 300;
  CÒN LẠI 300 rồi 200, theo làm tròn lô hiện hành. 100% đều bán hết phần còn lại.
  E LẶP ON (mặc định) bán một lượt cho mỗi đợt điều kiện; chỉ có đợt mới khi điều kiện
  hết rồi xuất hiện lại. LẶP OFF chỉ cho một lượt E đã khớp trong toàn trade.
  Lưu đợt/đã khớp theo trade, giữ qua restart; khớp một phần hoặc cổ về từng phần cùng
  lệnh vẫn hoàn tất tỷ lệ ban đầu, không mở lượt E mới. Hủy chưa khớp không tiêu lượt.
  Với RECHECK, kiểm tra đúng đợt E ở cả đầu vòng và ngay trước gửi: E cũ không
  được sống lại nhờ một đợt E mới, kể cả còn phần dư chờ cổ. Hủy phần chưa gửi,
  giữ nguyên phần đã khớp; thiếu bằng chứng đợt thì chờ. KEEP vẫn giữ yêu cầu cũ.
  E không dùng bước giảm giá 2,8% hay điều kiện lãi dương của ARM. SL/TP độc lập.
  GỐC/CÒN LẠI và LẶP nằm thay chỗ chú thích cuối thẻ E, không tăng khung/cửa sổ.
  T+2/RECHECK/KEEP và E CŨ giữ nghiệp vụ đã có.
  PROTECT ARM/DYNAMIC chỉ chốt khi giá quan sát còn trên giá vốn (lãi giá trước phí/thuế);
  kể cả REPEAT, gap và trước hand-off. Không khóa E/SL/TP khi đang lỗ.
  ARM từ 27/10/2026 lùi theo **điểm % lãi trên vốn**, không nhân phần trăm giá đỉnh:
  đỉnh lãi +10%, lùi 2,8 điểm % → mốc bán +7,2%; +8% → +5,2%; +4,5% → +1,7%.
  KL bán làm tròn xuống lô 100, tối thiểu một lô, không vượt số cổ còn giữ: 100 CP×33% bán 100;
  200 CP×33% bán 100 (50%); 1.000 CP×33% bán 300. Hai cơ sở GỐC/CÒN LẠI giữ riêng.
  MFE là lãi đỉnh của cả lượt, không reset khi bán một phần. ARM REPEAT dùng
  mốc hoàn tất trước trừ tiếp số điểm % lãi; không bắt buộc có nhịp hồi. Sau bán,
  giá hồi cao hơn mốc trước và đạt ARM thì theo đỉnh mới của vòng sau, dù thấp hơn
  MFE cũ. Lấy mốc cao hơn giữa bậc giảm tiếp và đỉnh vòng mới trừ mức lùi.
  Ví dụ đã chốt ở +2,7%, sau đó lên +8% thì chốt tiếp tại +5,2%, không neo mãi
  +2,7%. Không dùng lại đỉnh cũ để tạo lần bán mới ngay sau khi khớp.
  Công tắc `normal_repeat_below_arm_enabled` (UI: LẶP DƯỚI ARM) mặc định/preset OFF:
  **giá quan sát tại lần bán lặp** phải lãi ít nhất bằng ARM đang đặt (VA +4,5%),
  kể cả gap và ngay trước hand-off. ON cho bán lặp dưới ARM nhưng vẫn phải trên
  vốn trước phí/thuế. Không áp dụng ngưỡng này cho lần ARM đầu, DYNAMIC, E, SL/TP.
  Ví dụ bước 2,8: chốt +10,2% → +7,4% → +4,6%; OFF dừng, không bán bậc +1,8%.
  DYNAMIC giữ cách cũ: giảm thêm tỷ lệ giá từ mốc hoàn tất, ví dụ 105×0,972=102,06;
  hồi nhỏ/chạm lại không mở lượt mới, không hạ sàn DYNAMIC đã lưu.
  `normal_next_trigger_price` là mốc thực của nhánh. Khoảng trống giá chỉ tạo một
  lượt, lấy giá quan sát thực tế làm mốc kế; không bù nhiều lần bán cùng một giá.
  AUTO/ALERT, số lượt và cơ sở KL vẫn riêng từng nhánh. Khớp một phần tính một
  lượt; chờ lệnh kết thúc/đối soát UNKNOWN, giữ mốc qua restart. Giá hồi lúc
  chờ khớp/hủy phần dư không được nâng mốc lặp; lấy mốc không cao hơn các giá
  hợp lệ lúc phát yêu cầu, chuyển broker và hoàn tất. Thiếu mốc hoặc
  bước không hợp lệ không cho bán lặp. Đỉnh vòng ARM lưu riêng AUTO/ALERT, reset khi
  lệnh trước hoàn tất; không dùng giá hồi khi đang chờ khớp để mở vòng sau. Dữ liệu
  cũ giữ lượt/khớp/mốc đã xác nhận, chỉ nhận đỉnh vòng sau từ quote mới, không bịa
  theo MFE cũ. Replay dùng cùng công thức/ngưỡng, kiểm tra open/low trước high.
  E/M mặc định chỉ gắn cho trade BOT mới, không xóa chế độ của vị thế đã mở.
- E dùng riêng cặp EMA SELL đang cấu hình. Mặc định **E CŨ OFF**
  (`sell_signal_require_ema_cross=false`, preset VA cũng OFF): nhanh < chậm là
  điều kiện thoát, không đòi giao cắt xuống mới và không dùng giao cắt BUY.
  Còn dưới thì E còn hiệu lực, kể cả chờ T+2; RECHECK chỉ bỏ khi điều kiện hết.
  **E CŨ ON** chỉ nhận chuyển từ trên/ngang xuống dưới ở hai lần quan sát liên tiếp;
  với RECHECK, yêu cầu chưa gửi có thể bị hủy ngay lần sau dù EMA vẫn dưới, rồi
  phải đợi lần cắt mới khi cổ bán được. KEEP vẫn giữ yêu cầu như cấu hình hiện có.
  Công tắc ngắn ở RULE → E/M → E và backtest, mô tả T+2 nằm trong hint.
  E REALTIME giữ quan sát hợp lệ qua gián đoạn và xét giá mới, cả TICK và 1M/2M/5M.
  RSI SELL ON vẫn phải đạt
  điều kiện RSI; OFF không xét RSI. E AUTO bán theo tỷ lệ cấu hình, ALERT chỉ cảnh báo; quyền
  quản lý/BOT/auto-sell từng vị thế, cổ bán được và lệnh đang chờ/UNKNOWN vẫn áp dụng.
  Chu kỳ phút giữ `exit_observation` riêng, nhận mẫu giá mới để khôi phục E;
  BUY vẫn chờ nến mới hợp lệ sau gián đoạn, không dùng lại pending close cũ.
  Đổi cặp EMA/chu kỳ chỉ báo không nối hai cấu hình thành một giao cắt giả.
  Regression E chờ cổ về/hồi phục và SELL khác BUY: `protection/test_indicator_exit_lifecycle.py`,
  `execution/test_sell_ema_cross_option.py` (hai cách E, REAL/PAPER, KEEP/RECHECK, UI/preset).
- SELL dùng sellable DNSE; RECHECK cần điều kiện còn đúng, KEEP giữ yêu cầu.
  RECHECK hủy yêu cầu EM chưa gửi ngay khi có quyết định mới xác nhận điều kiện hết,
  kể cả ngoài phiên hoặc API vị thế lỗi; thiếu quyết định thì chặn gửi.
  E phân biệt điều kiện đã hết với dữ liệu chưa đủ: giá vị thế không hợp lệ,
  chỉ báo chưa sẵn sàng/thiếu EMA hoặc RSI đang dùng không xóa đợt E, không hủy
  cache rồi tạo lại. Giữ cùng yêu cầu chờ T+2, chặn gửi tới khi có quyết định hợp lệ;
  áp dụng cả khi dữ liệu thiếu ngay trước hand-off và giữ phần đã khớp.
  Kiểm tra lại sau I/O giá/tài khoản ngay trước hand-off. SELL EM hủy tại local, khớp 0, chưa gửi
  không nằm lại bảng đang chạy; giữ queue/journal và báo Telegram kèm lý do hủy.
  Người dùng hủy SELL EM qua nút/menu: xác nhận nêu rõ tạm dừng TỰ BÁN của vị thế,
  lưu qua restart để SL/TP còn đúng không tạo lại ngay; bật lại trong bảng vị thế.
  SELL đã khớp một phần, phần dư đang chờ cổ về với working_quantity=0: hủy local,
  không dùng ID broker của phần đã kết thúc để gửi hủy; giữ toàn bộ khớp đã ghi.
  RECHECK tự hủy do mất điều kiện không tạm dừng quyền quản lý vị thế.
  Planner chặn SELL theo số cổ còn lại trong sổ khớp, không theo snapshot UI cũ.
  Queue cũ có nhiều SELL tự động cùng trade/mã/sổ/gói/deal: chỉ gom các yêu cầu
  khớp 0 và chắc chắn chưa hand-off, giữ một yêu cầu ưu tiên cao nhất rồi cũ nhất;
  ghi hủy phần trùng vào nhật ký. Không gom MANUAL, UNKNOWN hoặc lệnh broker.
  Snapshot SELL mới lưu tỷ lệ yêu cầu, cơ sở KL, mua/đã bán/còn giữ và phần đang chờ.
  Không tự tăng SELL vượt phần quản lý. BLOCK phải mở tay; restart/WIN/↻ không mở.
- Priority giữ **1 slot/mã bên trong** `max_positions`, kể cả chưa mua. Không bypass,
  không tự bán nhường chỗ; mã thường dùng phần slot còn lại.
- Priority vốn riêng OFF: giữ phần NAV × P1 / max_positions mỗi mã. ON: mỗi BUY ≤ hạn mức
  gồm phí × sử dụng%; tổng ≤ min(hạn mức, mỗi BUY × MAX LỆNH). Mặc định MAX=1 giữ nghiệp vụ cũ.
  Từ 16/10/2026, VỐN RIÊNG ON: mã mua trước dùng tối đa hạn mức riêng và tiền còn lại;
  không giữ tiền cho phần được mua nhưng chưa dùng của Priority khác. Mã mua sau có
  thể mua ít hơn/hết tiền. Vẫn giữ phần để dành theo %/chưa chia, tiền BUY đã xếp,
  hạn mức từng mã và room P1. Mã ngoài Priority và VỐN RIÊNG OFF giữ quy tắc cũ.
  Mỗi BUY mới có `TradeCycle` riêng, giá vốn/ARM/SL/E/MAE/MFE và SELL riêng. Khớp
  từng phần, BUY dư và retry của cùng một lệnh giữ cùng cycle. Không đổi trade ID
  sang một vị thế khác cùng mã lúc hand-off. Vị thế cũ đã gộp giữ nguyên, không tự
  dựng lại các lượt/giá vốn thiếu bằng chứng từ lịch sử.
  MAX LỆNH đếm các vị thế BUY BOT còn cổ + BUY chờ của mã/sổ; UNKNOWN giữ lượt,
  đóng hết một vị thế mới trả lượt đó. Dữ liệu gộp cũ vẫn đếm entry_order_ids đã lưu.
  BUY tiếp cần tín hiệu mới và qua bộ lọc BUY; không BUY/SELL đang chờ, snapshot
  phải đủ tổng cổ đã ghi nhận. Một mã vẫn chiếm một slot dù có nhiều vị thế.
  Broker gộp được chiếu sang từng cycle một lần, dùng giá vốn sổ khớp. Cổ bán được
  bị giới hạn bởi broker, ledger từng vị thế và T+ từng đợt khớp; SELL/RECHECK/
  dedup dùng đúng trade ID. Snapshot thiếu cổ hoặc SELL ngoài app không xác định
  được vị thế thì chờ đối soát, không phân bổ cùng một SELL vào nhiều cycle.
  Giá hòa vốn/phí của broker gộp không gán cho từng cycle; UI dùng giá vốn riêng,
  PnL trước phí và phí đã ghi của đúng cycle khi chưa có hòa vốn riêng được xác nhận.
  Lọc BUY không thay SELL/ARM/ALERT. Khi giờ/xác nhận đã đạt, BUY thêm được xét lại
  mọi khóa/vốn với tín hiệu đã giữ, không yêu cầu một lần giao cắt thứ hai.
  MFE không gộp giữa các lượt BUY. Vị thế gộp cũ vẫn giữ sàn Protect đã lưu. Tiền để dành/chưa chia
  không cho mã khác mượn. Cash/room P1 vẫn chặn.
  VỐN RIÊNG ON: cap cấu hình đã chặn compound; lãi không nâng cap, lượt cũ mua ít
  không làm co cap. Ví dụ cap 7 triệu, mua 3,45 triệu rồi bán vẫn được xét lại trong
  cap 7 triệu; mua 7 triệu bán được 9 triệu cũng chỉ dùng tối đa 7 triệu gồm phí.
  Lãi/lỗ thay đổi tiền khả dụng; vẫn trừ vốn đang giữ/BUY chờ và xét % sử dụng,
  MAX LỆNH, room P1. Không lấy ledger NO-COMPOUND theo tiền khớp lượt cũ đè cap riêng;
  không sửa/xóa ledger tài chính khi nâng cấp. Mã không có cap riêng giữ NO-COMPOUND cũ.
  FORCE 100 không phá cap. MARKET/ATO/ATC dự phòng giá trần,
  LO giá giới hạn. Giảm cap không tự bán/top-up.
  Tiền giữ BUY chưa gửi phải trừ cả khi không cấu hình Priority; lệnh broker đã nhận
  không trừ lại vào availableCash. Sizing REAL dùng phí DNSE từng mã khi đã có,
  PAPER dùng phí mô phỏng; preview và bước kiểm tra BOT dùng cùng nguồn phí.
- Backtest hiện chỉ hỗ trợ MAX LỆNH=1; MAX>1 phải báo lỗi rõ, không giả kết quả tương đương LIVE.
- Telegram BUY/closed lưu theo book + mã; BUY thêm có ID riêng trong digest, không ghi đè BUY trước.
  CLOSED tách mua cả lượt, đã bán trước, bán lần này và tổng đã bán/còn giữ; giá bán
  bình quân cả lượt ghi riêng, không dùng làm giá của lần bán cuối. Lấy KL/notional
  từ SELL cùng trade/mã/sổ đã commit (kể cả khớp từng phần/gửi nhiều lệnh cho cùng
  yêu cầu), lưu vào outbox để retry giữ nguyên nội dung. Thiếu bằng chứng chỉ hiện
  tổng và ghi thiếu phần tách riêng. REAL chưa ghi phí không ghi 0 là phí đầy đủ
  hoặc gọi PnL là ròng; hiện CHỜ DNSE/tạm tính. Không sửa sổ khớp hay phát lại CLOSED cũ.
  Khi đã gửi tiến độ/kết quả của một lệnh, bỏ tin xếp lệnh cũ còn chờ trong digest
  đúng book + ID; không để tin đã xếp xuất hiện sau tin đã hủy/khớp.
  Telegram: tín hiệu thường tối đa hai dòng, không lặp giờ gửi; bản gom một dòng/mã/sổ.
  Từ 30/10/2026, tiến độ SELL thêm dòng giá mua BQ, giá bán BQ và PnL tiền/% của
  đúng phần khớp, dùng chung phân bổ giá vốn/phí với LỊCH SỬ. Thiếu phí ghi TRƯỚC PHÍ,
  đủ phí ghi SAU PHÍ; thiếu giá vốn/giá khớp ghi chưa đủ dữ liệu, không thay bằng 0.
  Cache chưa gửi ghi rõ CHƯA GỬI SÀN, chờ hết ATO/ATC nếu có và chính sách RECHECK;
  PnL theo giá tín hiệu ghi DỰ KIẾN TRƯỚC PHÍ. Snapshot giá vốn/PnL lưu trong outbox
  trước khi gửi, giữ nguyên qua retry/restart; không dùng giá vốn mới sau mua thêm cho lệnh cũ.
  CHỜ GỬI BUY/thủ công thông thường chỉ ở UI/log. Tiến độ BUY/SELL gom theo đúng
  ID yêu cầu/mã/sổ: trạng thái chờ, broker nhận và khớp một phần gom trong 10 giây
  từ quan sát đầu, không kéo dài cửa sổ theo mỗi tick. Khớp nhanh chỉ gửi kết quả.
  Chờ lâu/qua ngày: một tin chờ kèm lý do SL/TP/E/PROTECT, cập nhật tại chỗ khi
  trạng thái/KL khớp đổi; lưu message ID theo bot/chat/đợt bật để dùng qua restart.
  Khớp đủ/hủy/hết hiệu lực/từ chối/thất bại báo tin mới ngay; UNKNOWN/chờ OTP/tạm
  dừng cũng báo ngay vì cần chú ý. Sau khi gửi kết quả thành công, tin chờ cũ chỉ
  dẫn tới tin kết quả mới, không sao chép toàn bộ giá/PnL thành hai tin giống nhau.
  Lần SELL cuối đóng hết vị thế BOT dùng chung tin tổng kết/PnL CLOSED,
  không báo thêm KHỚP ĐỦ; tắt CLOSED vẫn báo kết quả lệnh theo công tắc SELL.
  Lỗi sửa tin tạm thời giữ đúng tin để retry, không gửi tin mới thay thế; chỉ thay
  một tin khi Telegram xác nhận tin cũ không còn hoặc không sửa được. Chống trùng/
  retry chỉ ảnh hưởng thông báo, không giữ lệnh 10 giây hoặc đổi rule/quyền giao dịch.
  Quan sát rule và tiến độ broker cùng trỏ một luồng SELL; ALERT không tạo lệnh
  vẫn theo cơ chế bước/cooldown riêng. Không phát lại SELL_REQUEST/PROTECT_HIT cũ
  có cùng ID đã được tiến độ bao phủ. Giữ snapshot quan sát gốc tới khi được thay
  bằng một sự kiện tiến độ mới; lỗi gửi không dựng giá/KL từ trạng thái thị trường.
  Tiến độ BUY/SELL giữ snapshot quan sát khi retry, giá tín hiệu tách giá đặt LO
  và giá khớp BQ từ notional đã hạch toán đúng số cổ/cùng yêu cầu (gồm phần dư qua phiên).
  Không dùng giá trần dự trù, giá LO hay tín hiệu thay giá khớp. Thiếu giá khớp ghi
  CHỜ ĐỐI SOÁT; khớp 0 ghi CHƯA KHỚP. Lý do và EMA/RSI lấy snapshot lúc xếp lệnh,
  chỉ hiện bộ lọc đã bật trong tin tín hiệu; không dựng chỉ báo cho lệnh cũ.
  Tin tiến độ SELL rút gọn: dòng đầu mã/sổ/SELL/trạng thái/ID lệnh; dòng hai giá,
  khớp, phần chưa khớp, lý do/tỷ lệ/cơ sở và mốc. CÒN GIỮ lấy KL snapshot lúc tạo
  trừ khớp của chính yêu cầu; thiếu snapshot, UNKNOWN hoặc có SELL khác giữ chỗ
  thì không suy ra số còn giữ. Không lặp MUA/ĐÃ BÁN trước lệnh hoặc dump REPEAT;
  tỷ lệ thực hiện khi khác đáng kể do làm tròn lô. Chi tiết vẫn ở bảng/hint/RULE.
  Reject BUY thêm không xóa record tổng kết vị thế đang giữ. Delivery thật phụ thuộc token/chat/mạng.
  Từ 22/10/2026 có tùy chọn `telegram_replay_missed` / GỬI BÙ TIN CŨ, mặc định OFF.
  Khi GỬI BÙ OFF, Telegram tổng OFF bỏ mọi tin phát sinh trong lúc tắt, kể cả START,
  ARM, E, chờ cổ về, BUY/SELL, khớp/CLOSED, tin hệ thống và tin gom chưa gửi.
  Bật lại chỉ nhận sự kiện mới; không phát snapshot/outbox cũ. Mốc bật/tắt lưu bền
  vững qua restart, không reset rule, lượt bán, tín hiệu đã dùng hay lịch sử giao dịch.
  Lệnh có từ trước nhưng phát sinh khớp/đóng mới sau lúc bật vẫn báo bình thường,
  kể cả BUY khi Telegram tắt. Source cũ nâng cấp lần đầu bỏ hàng đợi cũ theo mặc định này.
  GỬI BÙ ON: giữ outbox đang chờ qua OFF/restart và cho phép phát snapshot còn lưu
  khi bật lại, vẫn xét loại tin, phiên/dữ liệu hợp lệ, cooldown và chống trùng.
  Không dựng lại những sự kiện không được lưu/đã bỏ trước khi bật GỬI BÙ.
  Không chuyển tin cũ sang chat khác. Đổi GỬI BÙ về OFF bỏ tin chờ, đặt lại mốc nhận tin mới.
  Nếu Telegram bật liên tục, BUY kỹ thuật/MẤT BUY có hàng đợi bền vững;
  chỉ commit dedup sau delivery thành công,
  lease/thử lại 60 giây. Mỗi lần thử kiểm tra nhóm/tổng/nơi nhận hiện tại.
  PROTECT ALERT mới mang bằng chứng mốc/lượt do rule tạo, riêng mã/sổ/trade/ARM-DYN:
  mỗi bước giảm đủ báo tối đa một tin, giữ số lượt đã gửi qua restart/hồi giá;
  không dùng timestamp/biến động vài tick làm lượt mới. Nếu đang cooldown hoặc
  gửi lỗi, chỉ giữ lượt ALERT hợp lệ mới nhất; giờ quan sát gốc giữ trong outbox/log.
  ALERT/chờ/tạm dừng cũ thiếu bằng chứng bước vẫn chống lặp theo đợt dưới mốc;
  thiếu giá/quyết định không reset. CHỜ CỔ VỀ dùng occurrence gốc và biên nhận bền vững:
  giá hồi không tạo ID mới cho tin cũ. Lần chờ tiếp cần giảm đủ bước REPEAT từ giá báo trước,
  đồng thời hết cooldown hiệu lực. Không tăng bộ đếm alert/bán của rule để chống spam Telegram.
  Cooldown tin chờ/tạm dừng cùng bucket với PROTECT, giữ tin hợp lệ mới nhất; hủy tin chờ đã hồi trên mức bảo vệ.
  DYNAMIC START lưu một snapshot khi lần đầu thấy DYNAMIC hoạt động; một tin/vị thế,
  ghi START tăng % từ giá vốn → giá kích hoạt và TRAIL lùi % từ đỉnh → giá trail;
  kèm GIỮ % lãi và TỚI % cùng giá quy đổi. Snapshot mới giữ giá vốn và tham số tại sự kiện;
  tin cũ thiếu tham số ghi CHƯA LƯU, không lấy cấu hình hiện tại dựng lại lịch sử.
  không tạo SELL hay tiêu thụ lượt REPEAT. Dùng công tắc START / ARM và DYNAMIC;
  ARM vẫn có tin riêng. Tắt tin/nhóm/tổng không thay rule. Retry qua restart chỉ
  giữ trong cùng đợt Telegram tổng đang bật khi GỬI BÙ OFF; OFF kết thúc đợt và bỏ tin chưa gửi.
  Snapshot START không dùng chung biến với đồng hồ vòng lặp daemon; kiểm thử vòng
  lặp thật với vị thế DYNAMIC cho REAL/PAPER, AUTO/ALERT: `signals/test_indicator_startup.py`.
  Cooldown kiểm tra cả khi xếp và trước gửi/retry; cùng bucket chỉ một lượt gửi
  đang chạy. Tin chờ phiên bản cũ cũng được chống lặp khi nạp. Chỉ ghi đã báo sau
  delivery thành công; lỗi gửi giữ một tin với giá mới nhất để thử lại.
  Tin PROTECT ghi giá, mức thực tế, trạng thái và nhánh đang chạy; không trộn policy
  nhánh còn lại hoặc dump hệ số ATR/KL giả định vào tin ALERT.
  Các phần START/ARM, TRAIL, GIỮ, TỚI và LẶP kèm % và giá tương ứng;
  TRAIL ghi giá cao nhất → giá trail. % khối lượng kèm CP; PNL % kèm tiền. EMA ghi số chỉ báo theo thang nội bộ, không hậu tố đ,
  kể cả bản tin gom. Chỉ đổi trình bày; không đổi điều kiện/mốc/lượt hoặc gửi lại tin cũ.
  Mẫu tin sinh offline từ formatter thật: [TELEGRAM_SAMPLES.md](TELEGRAM_SAMPLES.md),
  cập nhật bằng `support/tools/export_telegram_samples.py`; dùng dữ liệu giả lập.
- Preview chỉ báo chọn `decisions_by_mode`.
  Đổi mã lấy ngay quote cùng mã từ status đã có, xóa feedback/quote mã cũ; không
  chờ vòng poll mới để đổi giá. AUTO = 0 vẫn hiện THAM KHẢO 100 CP: phí và tổng
  dự trù, TP/SL có dấu *; đây không phải số cổ được phép mua. Phí REAL vẫn được
  tải khi AUTO bị chặn; chưa có phí ghi CHỜ. Preview compact giữ nhãn tiền
  `100 CP`/`VỐN`, phí `PHÍ`; refresh không ghi lại nhãn dài vào cột ngắn.
  Metric giữ kích thước độc lập với chữ để đổi font
  không tạo vòng Configure; đo đúng font pixel của Tk khi đổi DPI/RDP.
  Menu chuột phải `Sao chép trạng thái` có icon riêng, chỉ chép chi tiết snapshot
  của các dòng đang chọn, không gọi API hay tạo lệnh. Ctrl+C dùng cùng nguồn.
  Menu bảng chạy nằm trong cửa sổ, không dùng vòng menu native Windows giữ luồng
  Tk; không grab, không đọc broker. Escape/bấm ngoài đóng, mũi tên/Enter chọn mục.
  MỞ BẢNG (vị thế/lệnh chờ), ĐÓNG và chuẩn bị HỦY đọc DB ở worker riêng;
  hiện cửa sổ chờ có thể đóng, không chặn Tk khi tài khoản đang ghi/khóa DB.
  ĐÓNG chỉ xếp SELL sau xác nhận BÁN ĐÃ CHỌN, kiểm tra lại KL/lệnh chờ trong
  transaction ở worker; chặn bấm lặp. Đóng popup sau xác nhận không hủy việc đã giao.
  HỦY hỏi lại trước thực hiện; lỗi gọi DNSE giữ chờ đối soát, không nhận là đã hủy.
  Timer riêng của popup được dọn khi destroy; đọc xong muộn không gọi lại UI đã đóng.
  Regression menu thật → ba thao tác, DB/broker chậm/lỗi và REAL/PAPER mô phỏng:
  `ui/test_running_menu_actions.py`. Chỉ giả đầu vào/broker và câu trả lời xác nhận.
  LƯU lệnh chờ (KL/giá/TP/SL/E-PROTECT) và vị thế (TP/SL/ARM-DYNAMIC-E)
  chụp dữ liệu nhập trên Tk rồi ghi ở worker; khóa nút lúc lưu để không gửi lặp.
  Đóng popup không hủy việc lưu đã xác nhận, kết quả muộn không gọi UI đã đóng.
  Sửa lệnh REAL giữ REPLACE_PENDING tới đối soát; reject không ghi đè KL/giá cũ,
  timeout giữ chờ, không coi là đã sửa xong. Chế độ thoát của lệnh đã gửi vẫn sửa
  tại vị thế; không ghi đè từ các ô đang bị vô hiệu hóa trong bảng sửa lệnh.
  Regression LƯU → đọc store mới/mở lại: `ui/test_running_save_actions.py`.
  Regression Tk REAL/PAPER, 100/125/150%: `ui/test_preview_font_stability.py`.
  Nhãn GIỮ VỐN/CHẶN rút gọn trên màn
  hình, hint giữ đủ cash/hạn mức/phần để dành. Click cùng lỗi chỉ ghi log lại sau 30 giây;
  feedback vẫn cập nhật mỗi click. Kiểm tra native REAL/PAPER, đổi IDC/HDB và DPI:
  `ui/test_preview_money_feedback.py`, `ui/test_preview_money_feedback.py`.
  Tooltip nút ⓘ P2 giữ nguồn BOT/THAM KHẢO, giờ mẫu tới giây và giá dùng tính EMA/RSI;
  không thêm dòng giá BOT TICK trên mặt chính. Không lấy
  giá màn hình mới hơn gán cho mẫu cũ. Daemon lưu `indicator_price` và
  `indicator_observed_at` cho TICK cùng snapshot chỉ báo, không đổi phép tính/rule.
  Không trộn chỉ báo bị thiếu với số tính lại ở giá/giờ khác; phần thiếu hiện --.
  Poll mới không làm mẫu TICK cũ thành mới. Fallback từ nến/giá mới ghi THAM KHẢO,
  không kế thừa BUY/SELL từ decision cũ. Lịch sử giữ mẫu tại lúc phát sự kiện,
  preview có thể đã đảo chiều theo giá mới. CẮT: ĐẠT chỉ là điều kiện EMA;
  số CẮT cộng cả lên/xuống đã ghi nhận, không phải số BUY còn hiệu lực. Nhãn
  Khi có vị thế, mặt chính P2 hiện ĐANG GIỮ + KL; khi có BUY đang chạy hiện tiến độ khớp,
  độc lập liên kết ID EMA cũ. Không dùng ĐẠT làm trạng thái chính của mã đang giữ.
  Dòng dưới KL/tiến độ giữ chiều và ngày giờ lần cắt gần nhất, kể cả đã mua;
  không thay bằng số cổ bán được. Nút ⓘ giải thích trạng thái và giữ ngày giờ cắt đầy đủ.
  Dấu ngay cạnh LÊN/XUỐNG: ✓ điều kiện EMA đạt; × chưa đạt; = đang có lệnh/vị thế,
  đã dùng, OFF hoặc chưa xác nhận. Dấu dùng trạng thái cổng EMA hiện có, không chỉ chiều cắt cũ;
  không thay điều kiện BUY, reset bộ nhớ hoặc xác nhận khớp. Hint giải thích ngắn từng dấu.
  Số cổ khả dụng nằm ở thông tin vị thế: Có thể bán / Chờ về; khả dụng 0 thì Chờ cổ về: N CP.
  Bảng và dòng trạng thái preview luôn giữ mốc VỀ khi còn cổ chờ, kể cả có SELL
  cache hoặc tín hiệu thoát ưu tiên; đặt ngày trước lý do dài để không bị cắt mất.
  Ưu tiên ngày/giờ DNSE. REAL thiếu ngày dùng ngày khớp mua đầy đủ của đúng vị thế
  và lịch giao dịch để ghi DỰ KIẾN T+2; API chỉ có lịch từ hiện tại thì phần trước
  phạm vi được ước tính theo ngày làm việc/lịch nghỉ cấu hình, nêu rõ trong hint.
  Nhiều đợt về hiện khoảng ngày; thiếu bằng chứng khớp/lịch thì ghi thiếu. Không tự
  thêm giờ cho REAL chỉ có ngày, không đổi CP bán được hoặc quyền gửi SELL.
  Đây là trạng thái hiển thị, không tự tiêu thụ/reset EMA hay mở quyền BUY thêm.
  Khi chưa có vị thế/lệnh, ghi riêng ĐÃ MUA / ĐÃ BÁN / BUY ĐÃ XẾP / BUY CHỜ KHỚP / LỆNH CHƯA RÕ,
  hoặc CHỜ LÊN / CHỜ XUỐNG / HẾT HẠN. Giờ cắt cũ không tô xanh như tín hiệu mới khi đã có lệnh.
  `SESSION_USED` chỉ ghi khi hạch toán BUY khớp lần đầu hoặc SELL hết cổ;
  xếp/gửi LO, hủy/expired/reject khớp 0 không tiêu thụ EMA. Pending/UNKNOWN chặn
  đặt trùng bằng queue, không coi là đã khớp. BUY khớp một phần tiêu thụ một lần;
  khớp tiếp/hủy phần dư không reset thêm. SELL một phần còn cổ giữ nguyên bộ nhớ
  và bộ đếm, kể cả ARM/DYNAMIC/E/thủ công; SELL yêu cầu hết nhưng mới khớp một phần
  cũng giữ cho tới khi khớp hết cổ. 33% làm tròn bán hết một lô vẫn là hết cổ.
  Giữ bộ nhớ không tự mở quyền mua thêm sau bán một phần. Hủy 0 không phát lại lệnh
  cũ: cùng ID cắt đã thử đặt bị chặn riêng; chỉ tín hiệu mới qua EMA/RSI hiện tại,
  giờ/vốn/quota và các khóa mới được thử đặt tiếp.
  Dấu queue cũ chỉ gỡ bằng đúng ID lệnh + ID giao cắt, khớp 0, cùng sổ/mã/watch;
  thiếu bằng chứng giữ chống trùng, hiện LỆNH CŨ CHƯA RÕ. UI chỉ nhận ĐÃ MUA từ lệnh gốc
  cùng sổ/mã/watch/cross và ID BUY đã ghi vào đúng trade; không tự sửa bộ nhớ nghiệp vụ.
  VA đếm giao cắt từ khi theo dõi mã; BUY có khớp hoặc SELL hết cổ mới reset
  bộ đếm VA về 0 trong cùng transaction với sổ khớp và queue. Chờ RSI/giờ/vốn/BOT OFF, qua ngày hoặc
  restart không reset. Giữ số tổng theo dõi/ngày riêng cho audit và chế độ X phiên,
  không lấy tổng cũ thay số cắt sau BUY. LIVE/PAPER/backtest cùng `consume_cross`.
  Mốc reset ghi ID/giờ ghi nhận khớp và chiều BUY/SELL; dữ liệu cũ thiếu mốc không dựng
  lại 0 hoặc coi tổng cắt cũ là tín hiệu chưa dùng. Chi tiết mốc đếm thiếu chỉ nằm trong hint;
  mặt chính theo trạng thái vị thế/lệnh, hoặc THEO DÕI EMA khi chưa có số đếm.
  khi RSI không tăng, chờ BUY nói rõ RSI CHƯA ĐẠT. Regression:
  `signals/test_indicator_preview.py`, `signals/test_indicator_startup.py`.
  AUTO tính lại từ snapshot đúng sổ và P1/OVERRIDE qua
  `PortfolioContextBuilder.build(budget_only=True)`, không cần decision
  BUY, không đổi cooldown/vị thế. Thiếu dữ liệu không đoán vốn. CHƯA LƯU chưa áp dụng.
  Priority preview dùng bản sao setting nháp và cùng bộ tính vốn; không gọi DNSE.
  NAV trên popup dùng chung `account_money`, snapshot hiển thị và quote định giá
  với thẻ NAV chính; không lấy availableCash + giá trị cổ rồi coi là tổng tài sản.
  Thiếu NAV trực tiếp/totalCash/totalDebt thì hiện thiếu NAV, không dùng tiền mặt
  thay NAV hay suy ra tài sản ngoài ngân sách. Phép tính vốn BUY không đổi theo nhãn này.
  Số đếm WHIPSAW/chuỗi lỗ chưa nhận hiện `--`, không mặc định thành 0. P3 đặt
  WHIPSAW và chuỗi lỗ chia hai ô trên cùng một hàng, vốn ở dải phía trên.
  Mỗi ô có màu riêng: xanh khi ổn, vàng khi chờ/cảnh báo, đỏ khi khóa, xám khi OFF.
  Hai nút MỞ luôn hiện riêng trong ô WHIPSAW và ô chuỗi lỗ; chỉ bật khi đúng
  khóa có hiệu lực, đọc được đúng mã/sổ, đủ dữ liệu và không đang mở khóa đó.
  Hai khóa độc lập. Không tăng chiều cao panel hệ thống; số phiên ghi `7 phiên`,
  đầy đủ nguồn/ngưỡng trong hint.
  Chi tiết nằm trong hint, ngưỡng có thể đọc từ RULE. WHIPSAW đếm EMA BUY đổi phía
  giữa các nến ngày trong cửa sổ trượt X nến (mặc định 7), không cộng các lần cắt
  trong phiên như P2; dưới ngưỡng N (mặc định 3) thì tự gỡ khóa BUY.
  MỞ WHIPSAW thủ công lưu mốc riêng mã + REAL/PAPER trong `whipsaw_resets`:
  bỏ các giao cắt đến hết phiên bấm MỞ, số hiệu lực về 0 và đếm lại từ phiên sau
  trong cùng cửa sổ trượt X phiên. Khởi động lại/giá đổi trong phiên reset không
  khóa lại vì lịch sử cũ; đủ N giao cắt mới thì khóa lại. Không phải chờ đủ X phiên.
  EMA vẫn tính trên toàn nền nến, không xóa lịch sử, quyền giao cắt BUY, chuỗi lỗ,
  vị thế hoặc lệnh. Đổi cặp EMA BUY làm mốc reset cũ hết hiệu lực; đổi N/X vẫn
  giữ mốc phiên reset và áp dụng ngưỡng/cửa sổ mới. Rule/portfolio/preview dùng
  chung phép đếm; backtest mới không tự nạp reset tài khoản thật. Nhật ký lưu
  ngày reset, cặp EMA, số trước reset; đọc lại/refresh không sinh reset mới.
  P3 không phụ thuộc số đếm này vào decision còn hạn: khi chưa có decision mới,
  tính lại bằng cùng bộ đếm rule từ nến ngày đúng mã/cặp EMA/cửa sổ đang chọn.
  REALTIME chỉ ghép giá mới hợp lệ; chưa có giá mới (ví dụ ATO) dùng nến đã đóng,
  ghi `NẾN ĐÓNG` và nguồn/mốc tham khảo trong hint. Không kế thừa BUY/E từ decision cũ.
  Chưa đủ nền EMA + cửa sổ đếm hiện `THIẾU NẾN`, không dựng 0 hay chờ thêm giao cắt.
  REALTIME tính cả nến ngày đang chạy. Preview cảnh báo khi thật sự
  KHÓA BUY do chuỗi lỗ. Thiếu quyết định trong phiên phân biệt CHỜ GIÁ HỢP LỆ qua
  `quote_diagnostics` với CHỜ QUYẾT ĐỊNH; chỉ báo từ nến lưu vẫn là tham khảo.
- Bảng vị thế chọn decision đúng sổ/trade còn mới, TP theo giá trigger thật (không theo
  PNL sau phí); tiền TP dự kiến tính theo KL bán TP, ghi ĐÃ BÁN sau lượt TP đã khớp.
  Vị thế chưa nhận quản lý không hiện SL tự động. Log UI theo snapshot
  queue đã lưu, fingerprint trạng thái/khớp/còn lại; không gọi broker hoặc phát lại khi restart.
  PnL bảng chỉ tính cổ còn giữ: có `breakEvenPrice` hợp lệ thì dùng
  `(giá định giá − giá hòa vốn đầy đủ phần lẻ API) × KL còn giữ`, nhãn SAU PHÍ.
  Giá hòa vốn gồm cơ sở chi phí broker cung cấp, có chi phí bán dự kiến; không
  phải toàn bộ phí đã thu. Thiếu hòa vốn thì dùng giá vốn, ghi rõ TRƯỚC PHÍ trong
  ô và chờ hòa vốn trong hint. Thống nhất REAL/PAPER; tiền PnL/QĐ hiện đến đồng,
  chỉ làm tròn khi hiển thị. % do app tính trên vốn còn giữ, không giả là % DNSE.
  Không cộng lãi/lỗ đã bán hoặc trừ chi phí cả lượt lần nữa vào ô này;
  phần đã bán xem PNL CHỐT trong LỊCH SỬ. Giá vốn/metrics MAE/MFE không đổi.
  Không ưu tiên `current_net_pnl` cũ/rỗng/0 của metrics. Sổ khớp, rule và NAV giữ nguyên.
  Chi phí ở cột riêng: ĐÃ GHI là tổng cả lượt, MUA CÒN GIỮ ~ chỉ quy đổi phí mua
  theo KL còn giữ. REAL thiếu phí ghi THIẾU PHÍ THỰC THU tại cột phí, không coi 0 là miễn phí. BÁN DỰ KIẾN
  là chi phí dự trù của cổ còn giữ, không phải phí của phần đã bán.
  Dự toán bán REAL gồm phí môi giới từ cache DNSE và thuế dự kiến mặc định nội bộ;
  tooltip tách từng khoản, không coi dự toán là thực thu hoặc trừ thêm vào PnL hòa vốn.
  Thiếu phí suất vẫn báo thiếu; hoa hồng 0 vẫn có thuế dự kiến.
  Giá về đúng giá vốn chỉ bảo đảm PnL trước phí bằng 0; đối soát số sau phí
  cần giá hòa vốn đầy đủ phần lẻ của đúng vị thế/thời điểm từ DNSE.
  MAE/MFE GIÁ
  hiện %, giá trong khoảng được xác minh và tiền QĐ theo KL đang giữ, trước phí,
  gồm giá hiện tại hợp lệ. QĐ không phải tiền MAE/MFE lịch sử. Hint nêu rõ KL và phạm vi,
  đặc biệt khi dữ liệu tải bắt đầu sau lúc mua. UI không đo lại metrics/rule chỉ để đổi nhãn.
  Chưa có decision mới: hiển thị ARM/DYN với policy riêng, không tự gán nhánh đang chạy là ARM AUTO.
  Không dùng giá vốn thay giá thị trường: dùng giá khớp hợp lệ, giá G1 đã lưu
  có ghi nguồn, hoặc hiện CHỜ GIÁ. Lệch KL sổ khớp/DNSE hiện CHỜ ĐỒNG BỘ KL.
  Thẻ MARKET, preview MARKET, PnL/phí bán và NAV dùng chung bộ chọn giá DNSE:
  trong phiên ưu tiên mẫu khớp hợp lệ mới; không lấy EXPECTED/G4 làm giá khớp.
  CLOSED/WEEKEND/HOLIDAY tải nến ngày DNSE cho mã đang chọn và vị thế cả REAL/PAPER,
  tối đa một lần/mã/60 giây. Trong phiên/ATO chưa có giá hiển thị hợp lệ cũng tải
  fallback; đã có giá thì không lặp API nến ngày. Chọn nến hoàn tất mới nhất trong
  phạm vi truy vấn 30 ngày lịch; nến hôm nay chỉ hoàn tất sau giờ đóng sàn. Trước mở
  cửa/ngày nghỉ dùng nến phiên đã hoàn tất gần nhất API trả về, ghi ngày thật.
  CLOSE cùng phiên đã xác nhận thay mẫu khớp lưu trước ATC. Khi phiên mới chưa có
  MATCH, giữ CLOSE/G1 phiên trước đóng băng để xem; MATCH phiên mới luôn ưu tiên.
  So ngày/giờ sự kiện trước giờ nhận để mẫu cũ nhận lại không lấn mẫu khớp mới.
  Timestamp sự kiện DNSE chuẩn hóa giây/ms/us/ISO; giữ ngày nến và giờ nhận gốc.
  Khi chưa có CLOSE dùng mẫu G1 hợp lệ đã lưu và ghi đúng nguồn. Tooltip tách giờ khớp, giờ nhận
  và ngày nến/giờ tải; không lấy giờ đầu nến ngày làm giờ khớp đóng cửa.
  Bộ chọn này chỉ phục vụ hiển thị; không sửa tick dùng đặt lệnh hoặc sổ khớp.
  Panel giá lớn hiện SÀN xanh lơ bên trái, TRẦN tím bên phải, lấy `floor_price` /
  `ceiling_price` từ secdef đang có qua cùng tick. Thiếu/không hợp lệ hiện —,
  không giữ biên cũ khi secdef hết hạn và không suy biên từ giá tham chiếu.
  Regression giá/PnL và khởi động MARKET qua đêm: `ui/test_display_price_consistency.py`,
  `ui/test_premarket_display_price.py`, `ui/test_premarket_display_price.py`.
  Cuộn/vẽ lại chỉ đọc; giữ dữ liệu, selection và giá LO/MAE/MFE giả định qua
  lần cuộn và mở lại. Regression: `ui/test_running_position_display.py`.
- Hint dùng font pixel âm, nhân DPI/widget scaling của CTk đúng một lần; không dùng font
  point của Tk vì RDP reconnect có thể đổi thang font riêng. DPI đổi đóng hint đang mở,
  lần hover sau tính lại kích thước/vị trí; hủy timer và callback khi đóng/xóa widget.
  DPI từng cửa sổ đọc lại qua `GetDpiForWindow` (fallback theo CTk), gồm khi đổi
  RDP/Chrome Remote, focus/map và trước khi mở lại popup. Không cố định về 100%.
  Chỉ cập nhật cửa sổ đang hiện, từng cửa sổ một; popup withdrawn/iconic hoặc RULE
  preload alpha 0 giữ nguyên trạng thái, nhận DPI mới trước khi hiện. Tab chưa mở
  nhận scale mới khi Map, giữ draft/tab/chọn dòng/cuộn. Vẽ sau DPI được gộp và chia
  lượt với ngân sách 8 ms để nhường input khi có popup; màn hình chính đơn lẻ giữ
  một lượt gọn, tránh thêm độ trễ hàng vẽ. Không ép flush idle trong vòng scale.
  Geometry dùng kích thước logic và tọa độ desktop native đúng một lần, theo work
  area của monitor chứa cửa sổ (kể cả tọa độ âm), giữ zoom và cỡ logic qua vòng DPI.
  Bảng ttk Danh mục/Backtest/Volume/Tín hiệu có style pixel riêng theo cửa sổ;
  giữ cỡ point ban đầu, scale hàng/cột/tag cùng DPI, không phụ thuộc `tk scaling`
  của phiên RDP và không làm đổi font bảng ở monitor khác.
  Dashboard hai cột bám trực tiếp vùng client, không có Canvas/thanh cuộn ngoài.
  Không giới hạn wm maxsize theo monitor; Windows quản lý maximize/fullscreen.
  KẾT NỐI/BACKTEST mở qua dashboard dựng theo từng trang trên Tk,
  che control chưa hoàn tất và chỉ cho thao tác khi form sẵn sàng; giữ reuse/draft.
  Đổi DPI ghi `UI DISPLAY` trong log để đối chiếu trên máy remote; test offline
  không thay nghiệm thu RDP → Chrome Remote → RDP thật.
  Cỡ chữ 12, khung tối đa 440×220 (hint gọn 340×180), nội dung dài cuộn bên trong.
  Chuột dừng đủ 0,5 giây trên nút/ô mới hiện; rê tiếp kể cả trong cùng ô phải chờ lại.
  Motion trùng tọa độ không đặt lại thời gian; rời trước hạn hủy timer/chưa tính nội dung.
  Mỗi cửa sổ giữ tối đa một khung hint ẩn để tái sử dụng; chỉ đo/bố trí lại hoặc
  thay buffer chữ khi nội dung/font/kích thước thật sự đổi, vẫn nạp nội dung mới khi mở.
  Cho bôi đen/Ctrl+C hoặc nút Sao chép toàn bộ; rê vào hint vẫn giữ để thao tác.
  Bảng lệnh: chọn dòng rồi Ctrl+C hoặc chuột phải → Sao chép trạng thái; lấy chi tiết đầy đủ,
  không lấy chữ đã rút gọn bằng dấu ba chấm. Trạng thái tham khảo giữ 3 dòng, hướng dẫn và
  giải thích chỉ nằm trong hint đúng cột. Regression: `ui/test_hints.py`, `ui/test_hints.py`, `ui/test_app_startup.py`.
- Bảng lệnh dùng font 12, độ rộng theo nội dung mẫu và DPI; không ép cột hẹp để vừa cửa sổ.
  Giữ đủ cột và dữ liệu gốc cho hover; hiện thanh cuộn trái/phải khi tràn, dư chỗ dồn cho trạng thái.
  Khối HỆ THỐNG tối thiểu 330 khi rộng, 350 khi hẹp, 84 khi thu gọn; đo grid native để đủ
  P1/P2/P3, HEALTH và hai hàng TP/SL/ATR, PROTECT/E khi DPI/font thay đổi;
  cửa sổ hẹp tính cả ba hàng thông số lệnh phía trên, không cắt dòng mô tả DYNAMIC/E.
  Đo theo chiều cao tối thiểu cố định của hàng để refresh/đổi cỡ không làm panel tăng mãi.
  Dòng lý do chính chỉ một dòng, nội dung đầy đủ ở hint.
  Không fit tree chưa hiển thị để tránh lặp thay đổi kích thước yêu cầu.
  Ô lệnh dùng một Canvas cho phần đang nhìn thấy; Treeview giữ dữ liệu/chọn dòng/thao tác.
  Không dựng widget mỗi ô hoặc vẽ lại theo Motion; hint không ép `update_idletasks()`.
  Đo font bảng bằng descriptor pixel đang vẽ (`NativeFontMetrics`); không clone bằng
  `Font(font=...)` vì Tk có thể đổi pixel thành point, làm phồng hàng/cột sau reconnect.
- Giá HÒA VỐN ở dòng 1 Trạng thái đọc riêng `breakEvenPrice` từ đúng hàng vị thế/gói,
  chuyển đơn vị theo adapter; không dùng `costPrice`, lãi đã bán hoặc phí ước tính để thay thế.
  Thiếu giá hiện CHỜ DNSE (PAPER: CHỜ DỮ LIỆU). Giá vốn/SL/TP/PROTECT giữ nguyên;
  PnL hiển thị dùng giá hòa vốn đầy đủ phần lẻ khi có, theo quy ước ở trên.
  Telegram vị thế dùng cùng giá tại dòng trạng thái; nhiều deal không rõ liên kết ghi THEO DEAL.
  Nguồn trường: [DNSE Get positions](https://developers.dnse.com.vn/docs/dnse/get-positions/),
  [SDK DNSE Position](https://github.com/dnse-tech/openapi-sdk/blob/main/python/dnse/websocket/models.py).
  API công khai có `breakEvenPrice`, không công bố trường PnL/% chưa chốt; không ép % app
  khớp ảnh DNSE. Ảnh giá hòa vốn đã làm tròn không đủ chứng minh số tiền chính xác đến đồng.
- Bảng lệnh app gom dưới vị thế khi cùng sổ/mã/trade và gói phù hợp, có đúng một vị thế
  tương ứng; không đoán liên kết chỉ theo mã. Render đọc cả lệnh con khi vị thế đang gọn,
  giữ selection/open, đưa lệnh còn hoạt động về dòng riêng trước khi xóa vị thế mất khỏi
  snapshot. Nhãn KHỚP/CÒN và BÁN ĐƯỢC/CHỜ VỀ tách tiến độ lệnh khỏi cổ chờ thanh toán;
  Mọi SELL đều có dòng con riêng: BUY STT N, các SELL N.1/N.2 theo giờ tạo tăng dần;
  giữ mọi lượt SELL đã khớp qua các ngày dưới vị thế còn mở, kể cả yêu cầu kết thúc
  sau khớp một phần. Dòng mua hiện tổng mua/đã bán/KL
  và số yêu cầu đang chờ. KL dòng cha ghi còn giữ/tổng đã mua, ví dụ `200/300`,
  khi có sổ khớp đồng bộ; thiếu bằng chứng thì giữ KL hiện tại, không đoán tổng mua.
  Cạnh KL/giá mua hiện tiền vốn phần còn giữ dạng `7.68tr`;
  SELL con hiện `KHỚP 2.56tr` ngay dòng đầu theo KL/giá bán đã khớp, chưa gồm phí/thuế.
  Dòng SELL có tiền khớp bỏ giá đặt/nhãn MARKET trên mặt chính để số tiền không bị cắt;
  hint giữ loại lệnh/giá đặt, đưa KL/giá khớp và tiền bán chính xác trước phí/thuế lên đầu.
  Thiếu giá khớp thì không dựng số tiền. Chọn dòng mua để hủy đúng các lệnh con còn hủy được,
  không đếm hai lần khi chọn cả cha/con. Menu lệnh ghi rõ Hủy lệnh chờ; tooltip
  ẩn khi mở menu. SELL hiện lý do, tỷ lệ RULE và tỷ lệ thực sau làm tròn lô;
  mốc/khoảng giảm REPEAT dùng snapshot gốc, thiếu tỷ lệ cũ ghi CHƯA LƯU.
  Dòng SELL đã khớp có dấu ✓; màu chữ xanh của STT/lệnh/trạng thái giữ cả khi
  chọn dòng, nền chọn vẫn riêng. Dòng SELL hiện trực tiếp PnL đã chốt bằng tiền
  và % trên giá vốn của số cổ đã bán, cùng KL/giá khớp BQ. Dùng chung phép phân bổ
  giá vốn/phí của LỊCH SỬ, ghép đúng ID yêu cầu/trade/mã/sổ, không lấy giá thị trường
  hoặc giá vốn mới sau mua thêm thay giá vốn lệnh cũ. Lãi xanh, lỗ đỏ kể cả chọn dòng;
  màu khớp thành công độc lập dấu PnL. Thiếu phí hiện TRƯỚC PHÍ; đủ chi phí mua
  phân bổ + phí/thuế bán thì SAU PHÍ. Thiếu giá vốn/khớp phải ghi thiếu, không dựng 0.
  Ô phí SELL hiện phí/thuế của đúng các phần khớp; thiếu bằng chứng ghi chờ,
  số 0 chỉ hiện khi được xác nhận. Có giá/khối lượng khớp thì hiện ~ phí/thuế tạm tính
  theo phí suất cache (thiếu dùng mặc định mô phỏng) và thuế suất mặc định, không ghi
  ước tính vào sổ/NAV. Không lấy hạn yêu cầu thay ô phí của SELL. Đọc nhật ký/tính PnL
  ở worker I/O, cache theo snapshot lệnh/vị thế; khi thiếu bằng chứng/phí REAL, tự
  GET lịch sử DNSE từ lúc mở các vị thế cần xem, tối đa mỗi 60 giây và dùng chung
  kết quả với LỊCH SỬ. API lỗi giữ số đã biết; không gọi Tk/mở popup hoặc gửi lệnh.
  Chỉ ẩn các lượt SELL đã khớp khi vị thế đóng hết; không xóa lịch sử. Giữ qua
  restart và dọn queue 24h nhờ liên kết đúng trade/mã/sổ/gói; kết quả vẫn là final,
  không giữ cổ/vốn hoặc được gửi lại. Kết quả hủy/không khớp có KL khớp 0 vẫn chỉ
  hiện trong ngày. Bản ghi đã dọn trước khi cập nhật chỉ còn ở lịch sử, không dựng lại.
  metadata hủy/sửa vẫn gắn ID lệnh gốc. Kiểm thử: `execution/test_running_order_groups.py`.
- Refresh tài khoản xử lý lỗi riêng REAL/PAPER; không bỏ kết quả sổ đã đọc được.
  HEALTH kiểm tra cả hai REST client và dùng `quote_is_fresh`, không lấy số request làm mốc mới nhất.
  GET `/price/ohlc` gặp HTTP 500/502/503/504 hoặc lỗi mạng được thử lại tối đa 3 lần,
  nghỉ 1 → 2 → 4 giây, tối đa 4 lượt gọi trong ngân sách 15 giây; chậm thì dừng sớm,
  timeout mỗi lượt bị giới hạn bởi thời gian còn lại, không giữ hàng đợi endpoint quá ngân sách.
  Ghi log ngay từng lỗi/retry và khi phục hồi; không ghi credentials. Theo dõi lỗi riêng
  theo client UI/daemon + mã + chu kỳ nến, không để mã/chu kỳ/API khác thành công che lỗi.
  HEALTH/hint hiện lỗi ngay; Telegram chỉ báo khi lỗi tạm chưa phục hồi sau 15 giây từ lỗi đầu,
  theo nhịp kiểm tra UI/heartbeat. Thiếu nến/giá cần để giao dịch trong phiên và lỗi xác thực
  báo ngay. Giá cũ không được cấp quyền giao dịch; không đổi rule hoặc retry gửi/sửa/hủy lệnh.
  Daemon vẫn đưa trạng thái API mới vào heartbeat trong lúc chờ retry.
  Chỉ gửi một tin ĐÃ PHỤC HỒI cho đợt/mã/chu kỳ/nguồn đã cảnh báo thành công, đúng nơi nhận
  và đợt bật Telegram. Dùng outbox hiện có: gửi lỗi không tiêu dedup, bỏ tin lỗi đã hết hiệu lực,
  retry delivery và tôn trọng công tắc/GỬI BÙ; không phát phục hồi đơn lẻ hoặc để cooldown lỗi
  cũ chặn một đợt mới. Trạng thái lỗi nguồn nằm trong RAM/status của tiến trình, không chứng minh
  nguồn đã phục hồi sau khi tiến trình nguồn restart. Nghiệm thu offline tách riêng API/Telegram REAL.
  Regression: `execution/test_dnse_client.py`, `ui/test_account_refresh_health.py`.
  DNSEClient dùng logger của tiến trình gọi để lỗi/retry/phục hồi vào đúng ui.log hoặc
  daemon.log. SECDEF giữ trạng thái lỗi riêng từng mã, kể cả khi API khác đã trả 200;
  chỉ hết lỗi khi chính mã đó đọc được dữ liệu hợp lệ. Log lần lỗi ghi độ trễ, tuổi
  cache được dùng và nhịp thử lại; lần phục hồi ghi thời gian gián đoạn. HEALTH/hint
  đọc cùng trạng thái của cả UI/daemon. Giữ cache SECDEF 60s, dự phòng tối đa 300s
  cùng ngày Việt Nam, thử lại sau lỗi 30s; không thêm vòng gửi lại lệnh.
  GET `/price/<MÃ>/quotes/latest` gặp lỗi mạng/HTTP 500/502/503/504 được thử lại tối đa
  2 lần, nghỉ 0,25 → 0,5 giây, toàn lượt đọc không quá 3 giây gồm chờ khóa endpoint.
  Theo dõi lỗi/khôi phục riêng từng mã ở cả UI/daemon; GET khác thành công không xóa lỗi
  quote còn treo. HEALTH/hint ghi đúng endpoint, tin tạm chờ 15 giây như OHLC; mất giá
  giao dịch cần dùng báo ngay. Không áp retry này vào POST/sửa/hủy lệnh hoặc lấy giá cũ
  làm giá mới. TRACE ghi mẫu định kỳ không phải lỗi API.
  DNSE `GET /accounts/*/orders` trả HTTP 400 với nội dung ngừng giao dịch để xử lý cuối ngày:
  khi xác nhận CLOSED và không còn lệnh REAL chờ đối soát, chỉ hiện log/HEALTH `API CUỐI NGÀY`,
  không gửi Telegram dù kéo dài quá 10 phút. Tiền/cổ đọc được vẫn hiển thị; không dùng dữ liệu
  thiếu lệnh làm snapshot giao dịch. Lỗi khác, phiên chưa xác nhận đóng hoặc còn lệnh REAL chưa
  rõ kết quả vẫn cảnh báo theo chính sách hiện hành. Regression: `ui/test_account_refresh_health.py`.
- Lịch sử giao dịch nhóm theo **ngày lệnh gốc → trade → lệnh**, không dồn mọi BUY/SELL
  sang ngày cuối của vị thế. Cột LÝ DO lấy mã nguyên nhân đã lưu trong nhật ký lệnh,
  bổ sung từ yêu cầu cùng cache/trade/mã/chiều/sổ khi nhật ký cũ chưa có trường này.
  Hiện SL/TP/E/ARM/DYNAMIC/đặt tay bằng tiếng Việt; nhiều nguyên nhân không tự chọn
  một nguyên nhân thay thế. Khung chi tiết/Ctrl+C giữ đủ nội dung và mã gốc, kể cả
  khi ô bị rút gọn. Thiếu bằng chứng ghi Chưa lưu lý do, không suy từ trạng thái
  khớp/hủy, giá hoặc rule hiện tại. Nhật ký mới/Excel tháng lưu thêm `reason`;
  nâng schema giữ nguyên dữ liệu cũ. Regression: `history/test_history_order_reasons.py`.
  KL đặt/đã khớp/chưa khớp là tiến độ từng lệnh; số cổ
  đang giữ lấy riêng từ sổ vị thế trong trạng thái và chi tiết. Phí/thuế cộng theo
  lệnh trong ngày. PNL CHỐT hiện trên từng SELL đã khớp, gồm bán một phần; nhóm mã/ngày
  cộng PNL của các SELL trong nhóm, không cộng lại PNL toàn lượt ở ngày đóng.
  Thanh tổng dưới bảng cộng PNL đã chốt, phí/thuế và khối lượng BUY/SELL của đúng
  các ngày đang hiển thị theo REAL/PAPER; ghi rõ phạm vi và số lệnh. Không cộng
  lại dòng ngày/nhóm/chi tiết con hoặc PNL toàn lượt. Thiếu giá vốn làm tổng PNL
  CHƯA ĐỦ, số 0 chỉ khi đã xác định; thiếu phí giữ dấu * và phần phí đã có + CHỜ.
  Phân bổ giá vốn bình quân và phí mua theo KL bán từ delta khớp đúng thứ tự thời gian;
  đối chiếu số lượng/notional với sổ vị thế, không dùng thời điểm đặt LO làm giờ khớp.
  Thiếu bằng chứng hiện THIẾU DỮ LIỆU/CHỜ ĐỐI SOÁT; `*` là còn thiếu phí/thuế.
  BUY hiện LỆNH MUA, chưa bán hiện CHƯA CHỐT, SELL khớp 0 hiện CHƯA KHỚP.
  CSV là delta, DNSE là lũy kế: không cộng hai nguồn; giữ điều chỉnh phí đã ghi.
  Thiếu giá khớp/nhật ký thì ghi thiếu; không lấy giá đặt/giá vốn làm giá khớp.
  CSV cũ thiếu giá từng khớp vẫn tính được từ giá khớp bình quân lệnh DNSE khi có
  bằng chứng mọi BUY hoàn tất trước các SELL và KL/notional khớp sổ vị thế. Ghi rõ
  nguồn bình quân; không dựng tick/fill vào nhật ký và không áp dụng cho mua/bán xen kẽ.
  Chọn dòng/Ctrl+C giữ đủ ngày giờ, ID và nguồn; refresh giữ selection/open/scroll.
  Mỗi lần mở Lịch sử, thu gọn toàn bộ nhóm ngày/trade/lệnh REAL/PAPER và bỏ chọn dòng cũ.
  Chi tiết lệnh nối đúng cache ID/sổ/mã/chiều/trade với yêu cầu đã lưu để hiện giờ tạo,
  BOT/EM/MANUAL, tín hiệu, lý do và giá tín hiệu nếu có; không đoán từ cùng mã hoặc giờ gần nhất.
  Nút LÀM MỚI nạp lại lịch sử DNSE khi xem giao dịch. Phần TÍN HIỆU giữ nguyên.
  API `/orders/history` không có phí trong schema DNSE; worker giao diện bổ sung
  từ `/executions/{id}` của đúng tài khoản/ngày/mã/chiều/gói vay/KL/giá khớp.
  Không cộng các `reports` lũy kế. `feeRate` là tổng phí đã gồm `exchangeFeeRate`;
  tách DNSE = tổng phí − Sở, thuế riêng. Ưu tiên số tiền thực trả, nếu chỉ có tỷ lệ
  của chính lệnh thì tính trên giá trị đã khớp, làm tròn từng khoản đến đồng và ghi
  nguồn trong chi tiết; không lấy biểu phí gói vay hiện tại làm thực thu lịch sử.
  Chi tiết ngày/trade/lệnh hiện phần tách khi đủ bằng chứng. Lỗi API phí hiện
  LỖI API PHÍ/HTTP trong chi tiết; dòng lệnh hiện mã HTTP khi có. Giữ lý do DNSE
  đã che secrets trong chi tiết, không dùng nhãn lỗi làm phí 0. Cache theo tiến độ lệnh 5 phút,
  thiếu/lỗi thử lại sau 30 giây khi tải; không thêm truy vấn phí vào vòng execution.
  NẠP PHÍ SAO KÊ nhận CSV/TSV/XLSX chứa ngày GD, mã, BUY/SELL (M/B), KL khớp,
  giá khớp, phí DNSE, phí Sở và thuế; Order ID/tài khoản có thì kiểm tra đúng.
  Số tiền sao kê được ưu tiên so với tỷ lệ API và delta CSV, không cộng hai nguồn.
  Ghép đúng ngày/mã/chiều/KL/giá và ID khi có; thiếu ID chỉ ghép khi tập lệnh đủ
  phân biệt. Nhiều dòng giống nhau cần đúng số lượng và cùng phí, khác phí thì chờ
  ID, không chọn tùy ý. Chỉ bổ sung quan sát phí của lệnh đã có; không tạo fill/vị thế.
  Sao kê và liên kết ID đã xác minh lưu `statement_fees.json` riêng theo tài khoản,
  nhập lại không cộng trùng, điều chỉnh phí thay số cũ; giữ sau restart và khi CSV xoay.
  File lỗi/sai tài khoản không được reset hoặc ghi đè. Chi tiết ghi SAO KÊ DNSE và
  tên nguồn. Dữ liệu Kaiser cung cấp 12–29/10/2026 được nạp một lần chỉ cho
  0004018061 từ preset sao kê; 11 ID ghép với bản VPS, SELL MSN chờ đúng lệnh 29/10.
  Lịch sử đọc/ghép/tính ở worker, cache theo CSV/sổ phí/snapshot/vị thế/yêu cầu;
  không đọc lại CSV hoặc dựng nhóm khi mở lại nguồn không đổi. Nạp phí không chặn Tk.
  Phí ngày cũng tính ở worker cùng PnL, không đọc toàn bộ CSV trên mỗi lần vẽ main.
  Regression: `history/test_statement_fees.py` (lưu bền, nguồn thật đã gửi, lỗi/ambiguity,
  partial sale, REAL/PAPER, CSV/XLSX, heartbeat Tk và mở lại cache).
  Regression: `history/test_trade_history_display.py`, `history/test_trade_history_rebuild.py`, `history/test_history_realized_pnl.py`.
- Lịch sử cache nguồn TRACE theo chữ ký DB + WAL, sự kiện và danh sách ID ẩn;
  truy vấn 7 ngày trước khi giải mã payload nếu không có ID ẩn. Khi có ID ẩn vẫn
  xét nguồn đầy đủ để ngày cũ được đẩy lên đúng. Batch định dạng giữ mọi mẫu định kỳ;
  ID widget trùng có hậu tố, không gộp/mất bản ghi. Dữ liệu không đổi giữ nguyên bảng;
  đổi tab/làm mới chỉ nạp tab đang xem. INFO bỏ dựng lặp lúc mở và chỉ dựng lại trang
  có nguồn thay đổi. Lỗi callback Tk ghi traceback vào logger UI.
  Regression: `signals/test_signal_history.py`, `signals/test_signal_trace.py`,
  `ui/test_ui_performance.py`, `runtime/test_branding.py`.
- Thẻ tài khoản ghi PNL / PHÍ NGÀY; kỳ/ngày thống kê nằm trong hint.
  PNL có số thì lãi xanh/lỗ đỏ, không chuyển vàng vì đang thiếu phí; phí/thuế có ô riêng.
  PnL cộng phần SELL đã khớp trong kỳ, kể cả vị thế còn cổ, cùng phép phân bổ giá vốn/
  phí với dòng 1.1 và LỊCH SỬ. Không cộng thêm tổng PnL vị thế khi đóng hết.
  Tách kỳ theo ngày giờ từng lần khớp SELL, không lấy ngày mở lệnh hay đóng vị thế;
  giữ mốc reset và kết quả tới 09:00 như trước. Thiếu phí: hiện PnL giá trước phí
  với dấu *, đủ phí hiện sau phí. Thiếu giá vốn/ngày khớp hoặc không tách được
  lệnh nhiều ngày từ giá bình quân cũ: hiện CHƯA ĐỦ, không dựng 0 hoặc đẩy toàn bộ
  sang ngày cuối. Tính ở worker I/O, GET lịch sử bổ sung dùng chung cache/throttle
  với bảng; không ghi ước tính vào ledger/NAV/rule hoặc đổi thống kê lưu trữ cũ.
  Phí cộng số đã ghi trong kỳ. PHÍ NGÀY luôn là số tiền của phần khớp trong ngày VN, gồm phí mua/bán và thuế;
  dùng chung phép ghép lịch sử CSV delta/DNSE lũy kế, không cộng trùng và không kéo phí điều chỉnh
  của lệnh cũ vào ngày nhận điều chỉnh. Khớp nhiều ngày dùng ngày từng delta đã quan sát.
  Phí đủ xác nhận hiện số tiền; còn thiếu thì ~ tạm tính từ KL/giá khớp và phí suất cache
  (chưa có cache dùng mặc định mô phỏng, ghi rõ trong hint), không ghi ước tính vào sổ/NAV.
  Không dùng số lệnh thiếu phí thay số tiền trên mặt chính. Hint tách phần xác nhận và nguồn ước tính.
  Footer tự xuống hai dòng khi hẹp,
  giữ nguyên cỡ chữ và nút reset nhìn thấy.
  Khi cập nhật nền hoặc đọc nền lỗi, giữ kết quả PNL cùng tài khoản/sổ/kỳ và phí cùng
  tài khoản/sổ/ngày đã tính; hint ghi đang cập nhật. Đổi sổ, ngày/kỳ hoặc reset không
  lấy số cũ của phạm vi khác. Giá mô phỏng/dọn dòng tham khảo không làm mất cache PNL;
  chỉ vẽ lại nhãn khi chữ/màu đổi. Kết quả nền cũ bị loại nếu đầu vào đã đổi, không
  ghi đè kỳ mới. Tính lại cùng đầu vào cách ít nhất 5 giây sau khi lượt trước kết thúc.
  Số 0 hôm nay không xác nhận phí cả vị thế là 0.
  Hover ghi ngày thống kê, số lệnh thiếu phí và nguồn NAV; không trừ lại phí vào NAV API.
  REAL: sau một snapshot tiền dương, nếu API đột ngột trả availableCash/totalCash/totalDebt
  đều 0, không có NAV trực tiếp và lượng cổ/gói không đổi, thẻ NAV cảnh báo vàng
  `NAV CŨ · API TIỀN 0`, dòng tài khoản ghi `TIỀN API 0 · CHỜ XÁC NHẬN`.
  Chỉ giữ số NAV đã đọc trong cùng ngày, tối đa 5 phút từ snapshot tiền hợp lệ gần nhất;
  quá hạn hiện `CHỜ NAV`, không hạ về riêng giá trị cổ như một NAV đã xác nhận.
  Hint ghi NAV/giờ cũ và đủ số tiền API đang trả. API phục hồi tự bỏ cảnh báo.
  Cache chỉ ở RAM, riêng tài khoản/REAL, không ghi vào snapshot/ledger/settings hoặc cấp vốn BUY.
  Không áp dụng cho PAPER, số 0 lúc mới mở chưa có bằng chứng trước đó, NAV trực tiếp
  broker xác nhận, hoặc lượng cổ/gói thay đổi sau giao dịch. Rule/SL/E/ARM/DYNAMIC giữ nguyên.
  Regression dữ liệu HDB cũ và quyền DYNAMIC ALERT: `history/test_hdb_legacy_accounting.py`.
- Secdef dùng chung cache 60 giây trong mỗi client; 429 nghỉ toàn endpoint 60 giây.
  Lỗi tạm giữ dữ liệu tối đa 5 phút, không qua ngày VN; hết hiệu lực thì chờ giá, không báo hết tiền.
- XÓA API bỏ Key/Secret/token ở RAM và .env, nạp lại daemon cùng workspace;
  giữ account/runtime/settings và lệnh DNSE. XÓA TOKEN không xóa API.
- Chỉ quản lý Deal đã chọn của đúng account/mã/gói. Giao dịch ngoài app đối soát được
  thì cập nhật; dữ liệu mơ hồ giữ `RECONCILE_REQUIRED`, không đoán giá khớp.
  Đối soát ưu tiên đúng Deal ID đã gắn; chưa gắn thì bỏ Deal cũ 0 cổ và chỉ nhận
  một Deal còn cổ. Nhiều Deal còn cổ hoặc thiếu Deal đã gắn vẫn chờ đối soát.
  Poll REAL bị bỏ qua chưa chứng minh cảnh báo Deal đã hết; không reset chống lặp log.
- Log chẩn đoán ở `logs/YYYY-MM-DD/`, mỗi ngày chỉ gồm `ui.log`, `daemon.log`,
  `daemon-process.log`. Ghi nối, không cắt ở 2/50 MiB hoặc sinh file đánh số/JSONL trùng.
  Giữ hôm nay và 29 ngày trước, đổi thư mục lúc qua ngày không cần restart;
  tự dọn ngày quá hạn khi mở logger/qua ngày. Khôi phục bảng UI đọc đuôi tối đa
  1 MiB/ngày và dừng khi đủ số dòng, không nạp toàn bộ log vào Tk.
  Khi logger khởi động, chuyển đuôi UI gần nhất sang text có MANUAL/BOT rồi dọn
  log JSONL/bản theo ngày của tiến trình đó. Không dọn nhật ký lệnh/SQLite/CSV.
  Stdout/stderr daemon được đọc nền theo khối 64 KiB; log backend không in
  trùng ra stdout khi do app khởi chạy. Regression: `runtime/test_logging.py`.
  Console UI ghi nền qua hàng đợi có giới hạn; console bị chọn chữ/chậm không
  chặn Tk hoặc luồng giao dịch. Khi đầy chỉ bỏ bản in console, file ngày vẫn đủ.
  Mỗi lượt Tk nhận tối đa 32 callback/25 ms rồi nhường vòng sự kiện. Mất heartbeat
  Tk 15 giây ghi `UI HANG` cùng stack Python vào `ui.log`, một lần mỗi đợt treo;
  phục hồi ghi riêng, không tự khởi động lại hoặc đổi trạng thái lệnh. Ctrl+C lúc
  import/khởi tạo app cũng thoát bình thường, không báo traceback giả lỗi dotenv.
  Lịch sử bỏ bản audit trùng sau chuẩn hóa (current/history DNSE có thể khác raw
  nhưng cùng nội dung), không cộng lại fill/phí và không sinh IID Tk trùng.

## Dữ liệu / kiểm tra

Git: source, requirements pin, tests/tools/docs, `.env.example`.
Local: `.env`, `runtime/accounts/<id>/` (settings, SQLite, logs), venv, giá/exports,
`.artifacts/` và backup — **không commit, không chép giữa tài khoản**.
SQLite trên ổ local; backup lúc app/daemon dừng hoặc dùng SQLite backup API.
Account layout: gốc giữ `settings.json`, `trading.sqlite3`, `signal_trace.sqlite3` và
các khóa tiến trình; SQLite WAL/SHM và JSON tài chính legacy cũng giữ nguyên vị trí.
`state/`: runtime config/status, daily stats, `layout.json` phiên bản bố cục.
`cache/`: market_bars, session_prices (phục hồi quan sát EMA), ema_preview_prices.
`history/`: order CSV/journal, signal CSV + state/pending/observations, thùng rác tín hiệu,
và `excel_archive/`; `logs/` và `backups/` giữ chính sách dọn riêng.
RuntimeBridge mở account thật tự chuyển bố cục khi cả GUI và daemon đã dừng; giữ nguyên
byte dữ liệu và chuyển CSV/các file chống trùng/Excel cùng nhóm. Marker chỉ ghi sau khi xong.
Bị khóa file: rollback toàn nhóm và dùng đường dẫn cũ; chuyển dở do tắt máy: nối tiếp khi mở lại.
Hai bản khác nội dung không bị ghi đè. SQLite/lệnh/vị thế/EMA không import lại hoặc reset vì đổi bố cục.
Reader/tool dùng `account_file`, không tự nối đường dẫn root cũ. `recover_order` xem trước không chuyển dữ liệu.
Regression: `runtime/test_account_layout.py` và startup/UI/daemon/financial-state offline.

```powershell
.\ckvnvenv\Scripts\python.exe support\tools\run_offline.py support\tests -q -p no:cacheprovider
.\ckvnvenv\Scripts\python.exe -m compileall -q viking_v2 support
.\ckvnvenv\Scripts\python.exe -m pip check
git diff --check
```

Runner bỏ secrets, chặn mạng, runtime tạm. Không chạy money-path với credentials thật.
Đổi nghiệp vụ phải thống nhất LIVE/PAPER/backtest và thêm regression; không refactor
execution/fill để đổi bố cục. Không gửi lệnh/Telegram khi chỉ audit.
