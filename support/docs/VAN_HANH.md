# VIKING — kênh tín hiệu

Trong **Kết nối**, nhập API Key/Secret DNSE, bot token và chat ID. Thêm bot vào group
Telegram với quyền nhắn tin. Bật BOT ON để phát tín hiệu, kể cả sau khi đóng cửa sổ VIKING.
Muốn dừng báo, mở lại VIKING và chuyển BOT OFF. Khi BOT OFF, mở cửa sổ để tiếp tục xem preview.

THAM SỐ TÍN HIỆU có mặc định volume ±20%, so 20 phiên đã đóng gần nhất với 20 phiên
liền trước. Mã qua bộ lọc được xét BUY theo giao cắt EMA 3/6 từ 14:00. Ô **Dùng RSI khi xét vào** mặc định bỏ chọn.
Khi BOT ON và SL −4% hoặc EMA nhanh dưới EMA chậm đủ điều kiện, VIKING tự chốt giá ra và P/L
trong **Lịch sử**. Chuột phải **Bật báo thoát** để nhận tin chốt SL/EMA. BUY, EXIT SL/EMA và
bản VN100 tự động được gom theo mốc HH:00/HH:30 giờ Việt Nam. **Thông báo** hiện thời điểm
phát sinh, lịch gửi và trạng thái từng sự kiện.
DYNAMIC giữ 72% lãi đỉnh, lượt lặp cách giá báo trước 2,8%. ARM tiếp quản khi lãi đỉnh đạt +4,5%.
Các lượt DYNAMIC/ARM được ghi vào Lịch sử. P/L là phần trăm thay đổi so với giá vào, trước phí.
Ctrl/Shift chọn nhiều mã. Bấm một lần vào mã để mở Preview bên phải. **Watchlist VN100**
hiện biến động khối lượng, các chỉ báo và tiến độ quét. Bấm **Quét lại** để yêu cầu quét nền.
Dùng **Back/Next** hoặc chọn ngày để xem ảnh chụp phiên chỉ đọc. Ngày chỉ có sự kiện mở Lịch sử.

---

# Phiên bản PAPER kế thừa — tài liệu bảo trì

Chạy VIKING ở PAPER (mô phỏng); DNSE chỉ cấp dữ liệu, không gửi lệnh thật hoặc OTP.
RULE nội bộ không mở trên UI. Telegram và số liệu danh mục đều là mô phỏng/tham chiếu,
không xác nhận đã giao dịch tại NSI. Không dùng các hướng dẫn REAL kế thừa bên dưới
để vận hành VIKING; chúng chỉ còn phục vụ bảo trì lõi.

---

# VIKING — đọc nhanh để vận hành

Mẫu báo cáo khi nhờ chạy backtest: [BACKTEST_SAMPLE.md](BACKTEST_SAMPLE.md).
Mỗi mã một file/một sheet, bảng lệnh CTS và các mốc có ngày giờ, EMA, RSI,
WHIPSAW cùng quyết định thực tế. Chỉ nhận Excel cuối; không cần các file trung gian.

## Cài / cập nhật / mở

- Mở `START_SYSTEM.bat`: **4 → 1** chỉ rà soát; **4 → 2** cài phần thiếu
  (Python x64/Tk, Git, VC++ x64, venv, package đúng phiên bản). Cài phần mềm hệ thống
  cần **Run as administrator**. Nếu yêu cầu reboot, reboot rồi kiểm tra lại.
- **2** kiểm tra GitHub; có bản mới thì backup và ghi đè source. Chuyển BOT OFF rồi đóng app trước.
  Bản ZIP thiếu `.git` được tự nối repo; mất mạng lúc nối thì chọn 2 lại để tiếp tục.
  `.env`, runtime và venv giữ tại máy; backup ở `.artifacts/update-backups/`, không lên Git.
  Giữ tối đa 3 bản cập nhật hoàn chỉnh gần nhất; chỉ dọn bản cũ sau khi sao lưu mới thành công.
  Launcher cũng dọn các bản dư khi mở app; lỗi dọn backup không chặn khởi động.
  VPS còn trỏ repo Viking: đóng app, chép đè bộ cập nhật gồm `START_SYSTEM.bat`,
  `support/launcher.ps1`, `support/repository.json` vào đúng thư mục app rồi chọn **2**.
  Launcher chỉ tự chuyển các repo cũ có trong `previous_urls`; repo khác vẫn dừng để kiểm tra.
  Git yêu cầu đăng nhập trên VPS nếu chưa có quyền đọc repo private. Tải/xác thực thất bại
  thì chưa đổi origin hoặc source; đăng nhập/khắc phục kết nối rồi chọn **2** lại.
- **1** mở VIKING. Để dừng daemon, chuyển BOT OFF rồi đóng cửa sổ.
  Giữ PC/VM bật và phiên Windows đang đăng nhập để daemon tiếp tục gửi. Ngắt RDP vẫn giữ phiên đăng nhập.
- **5 Chẩn đoán → 2** mở thư mục log bằng Explorer; nhiều tài khoản thì chọn đúng ID.
  Dùng được khi app đang chạy hoặc đã dừng, không cần OTP/venv, không sửa dữ liệu.
- Xem `daemon.log` để kiểm tra kết nối DNSE và lượt thử lại Telegram. Xem `ui.log` cho lỗi giao diện.
- **5 → 1** kiểm tra môi trường; **5 → 3** kiểm tra cấu trúc dữ liệu local, chỉ đọc.

## Trước khi bật BOT

**BOT OFF** dừng cả mua và bán tự động (SL/TP/E/ARM/DYNAMIC) ở REAL/PAPER;
hủy yêu cầu tự động chưa gửi. Lệnh tay, dữ liệu và đối soát vẫn hoạt động.
Lệnh đã gửi DNSE cần kiểm tra/hủy riêng. **BOT CHỜ** sau bán tay chỉ khóa mua;
**BOT ON** vẫn phải đủ RULE và quyền riêng của vị thế mới được tự giao dịch.

Xem khóa lỗ ngay **P3 · VỐN & KHÓA**: `LỖ 2/3 · 24h` là chuỗi/ngưỡng và thời gian
nghỉ đã đặt; khi khóa hiện gọn `LỖ 3/3 · 5h20` hoặc `LỖ 3/3 · KHÓA`.
Rê chuột để xem mã, REAL/PAPER, kiểu khóa và mốc giờ. Nút **Mở** ngay cạnh chỉ mở mã/sổ
đang hiển thị, sau xác nhận; không cần reset thống kê toàn sổ, không đổi tiền/cổ/lịch sử.
Mở khóa không gửi lại lệnh cũ, BOT vẫn phải ON và đủ điều kiện mua.

1. KẾT NỐI → DNSE: nhập API, **TEST → kiểm tra đúng tài khoản → LƯU API**.
2. EMAIL OTP/SMART OTP đúng phương thức DNSE đang dùng → nhập mã → XÁC THỰC.
   OTP không lưu; Trading Token phải còn hiệu lực để gửi REAL.
   XÓA TOKEN chỉ bỏ token. XÓA API bỏ cả API/token trên máy, giữ settings/vị thế;
   không hủy lệnh DNSE. Muốn giao dịch REAL tiếp phải nhập API và OTP lại.
3. Chọn đúng REAL/PAPER; đối chiếu tiền, danh mục và lệnh chờ với DNSE.
4. Kiểm tra giá/HEALTH/daemon, watchlist và RULE; hover `?` xem điều kiện/ví dụ.
   PREVIEW là ước tính; **CHƯA LƯU** chưa áp dụng, `—` là thiếu dữ liệu/số lượng.
   Để trống KHỐI LƯỢNG = AUTO theo P1/OVERRIDE và hạn mức; không cần tín hiệu BUY.
   Nhập khối lượng = dùng số đặt tay. TP/SL preview tiền là trước phí/thuế.
   P1 CP%/TIỀN% tính trên NAV sổ đang xem; số tiền là giới hạn phân bổ, không phải
   danh mục thực tế. VỐN AUTO là ngân sách gợi ý cho mã đang chọn, không ép lệnh MANUAL.
   Hover P1 xem số tiền; hover P2/ATR xem nguồn nến. Chưa có quyết định thì chỉ số
   vẫn có preview từ nến đã tải, không tạo lệnh. ATR chỉ dùng nến ngày đã đóng.
   ↻ ở P2 tải lại lịch sử; mode VA/X phiên chỉ đổi trong RULE. Lịch sử tự tải nếu thiếu;
   `ĐANG TẢI`/`—` là chưa có kết quả, không phải 0 lần cắt. RULE vẫn giữ mode giao dịch đã chọn.
   XÁC NHẬN GIẢM 1/3 PHIÊN: đang kiểm tra đổi trạng thái; vẫn dùng P1 đã xác nhận,
   không phải chờ giá giảm để mua/bán. Hover dòng/ⓘ xem trạng thái và tỷ trọng trước/sau.
5. Lệnh REAL đầu tiên đối chiếu ID, khớp/còn lại, giá vốn và phí trước khi tăng quy mô.

## Quản lý vị thế và lịch sử MAE/MFE

Dòng **THAM KHẢO** của BUY khớp 0 có giá **LO GĐ**, PnL, MAE/MFE, phí và mốc SL/TP/Protect
giả định. Mốc giá lấy LO gốc hoặc giá tín hiệu; thiếu giá cũ dùng mẫu giá khớp G1 đầu tiên
và ghi rõ trong hover. Chuột phải → **Giá LO giả định…** để chọn mốc khác; đổi giá sẽ đo lại.
MAE/MFE chỉ gồm các mẫu đã quan sát sau lệnh gốc/lần đổi mốc, lưu khi restart; không tự
khôi phục đỉnh/đáy lúc app chưa theo dõi. PnL dự kiến trừ phí/thuế; MAE/MFE trước phí.
Mốc chạm SL/TP/Protect chỉ để đánh giá. Muốn gửi BUY thật vẫn phải chọn **Bật mua…** và
xác nhận LO/KL ở popup riêng; dữ liệu giả định không trở thành dữ liệu của vị thế thật.
Chọn dòng tham khảo → **HỦY LỆNH CHỜ** hoặc chuột phải → **Hủy lệnh chờ** để bỏ dòng,
không cần OTP. Dòng không hiện lại sau restart; lịch sử lệnh vẫn giữ nguyên.
BUY khớp 0 đã hủy/hết hạn/từ chối/thất bại cũng dùng nút này để bỏ khỏi bảng,
kể cả yêu cầu chưa gửi sàn bị BOT OFF. Nếu chưa bỏ, kết quả local chỉ hiện trong
ngày kết thúc; bản ghi queue được dọn sau 24 giờ, lịch sử giao dịch vẫn giữ.
BUY BOT đã thử đặt nhưng khớp 0 không tự đặt lại/báo lại cùng tín hiệu sau hủy/từ chối/
hết hiệu lực. Muốn thử tiếp cần tín hiệu mới hoặc xác nhận **Bật mua…** riêng.

Chuột phải vị thế → **Mở bảng**: dropdown ARM/DYNAMIC/E hiển thị chế độ thực tế
`AUTO/ALERT/OFF · RULE` khi kế thừa cấu hình chính. **VỀ RULE** chỉ bỏ cấu hình riêng,
áp dụng sau **LƯU**; không tải lại lịch sử giá.

**Đo lại MAE/MFE → Số phiên** mặc định **3**, cho nhập **1–30 phiên giao dịch**,
gồm hôm nay nếu phiên đã bắt đầu. App tải đỉnh/đáy nến phút sau thời điểm mở vị thế,
loại nến phút chứa lúc mua nếu mua giữa phút; không dùng giá trước lúc mua.
Nếu mới mua chưa đủ số phiên thì chỉ tải các phiên kể từ khi mua và hiện số phiên đã tải.
Các phiên kết thúc nằm trọn trong khoảng tải được đối chiếu đỉnh/đáy nến ngày;
thiếu nến hoặc dữ liệu không khớp thì giữ số cũ. Xác nhận sẽ lưu số cũ đối chiếu,
giữ nguyên cổ/fill, tạm dừng tự bán rồi tiếp tục theo dõi MAE/MFE trên nền lịch sử vừa tải.
Hover MAE/MFE xem khoảng đã tải; muốn tự bán lại, bật BOT vị thế và **LƯU**.
Popup giữ mở và báo tiến độ; thiếu dữ liệu tự tải lại sau 60 giây. Nếu hôm nay chưa có
nến, app có thể dựng các phiên trước sau xác nhận rồi tự bổ sung phiên hiện tại.
Lịch DNSE từ hiện tại không đủ để đếm phiên cũ thì dùng ngày có nến VNINDEX làm lịch;
đỉnh/đáy vẫn lấy nến của chính mã đang đo, không dùng giá VNINDEX.

## Bộ thử MSN / VIX / VPB / IDC; HCM, CTS và QCG Alert

Từ 20/10/2026 thay HDB đã thoát hết bằng VPB, giữ nguyên cap 15 triệu, dùng 100%,
MAX LỆNH 1. Chỉ đổi danh sách/hạn mức; giữ lịch sử HDB và xét tín hiệu VPB riêng.

Từ 04/11/2026, HCM thay CTS nhận đủ hạn mức 12 triệu; CTS chuyển Alert, vốn 0.
Từ 05/11/2026, VIX thay HCM nhận đủ 12 triệu, AUTO, MAX LỆNH 1; HCM về Alert, vốn 0.
Preset nạp rõ EMA BUY 2/6 và bật khung mua từ 13:15 cho tất cả mã (từ 05/11/2026).
Thiết lập khi đây đúng là vốn dành cho bộ thử: watchlist/Priority gồm 4 mã AUTO và 3 mã Alert;
**Nạp nhanh:** đóng app → BAT **3** → kiểm tra tài khoản trên máy đó → **y** → **1**.
VPS chọn **2 → 3 → y → 1** để cập nhật rồi nạp bộ setting này.
Preset đi cùng Git; không tự đồng bộ mọi chỉnh sửa UI trên máy khác. Giữ API/token/
chat Telegram, EMA SELL/RSI, SL đầu và các mốc chưa được preset quy định của máy đó.
Từ 05/11/2026 preset bật TP +9%, bán 35% GỐC và chờ bán theo RECHECK. TP có ô
**Bán TP (% GỐC)** riêng trong RULE → PHASE 3; tỷ lệ ARM/DYNAMIC/E giữ riêng.
TP chỉ có một lượt đã khớp mỗi trade; không bán thêm liên tục khi giá vẫn trên +9%.
Preset gắn TP cho trade BOT mới; vị thế đang giữ muốn dùng TP thì bật riêng tại vị thế.
Từ 21/10/2026 preset nạp rõ **SL vào lại −2,8%**, **Lùi đỉnh 2,8%** (gồm bước LẶP ARM/DYNAMIC).
Hai trường trước đây không có trong preset nên nạp vẫn giữ giá trị cũ trên máy.
Preset bật yêu cầu cắt lên, chọn ∞ VA; từ 03/11/2026 đặt ARM và DYNAMIC **35% GỐC, REPEAT ON** riêng;
VA QUÉT TRƯỚC ON, lùi một phiên giao dịch: X=2 tính cả phiên hôm nay khi đã mở.
P2 ghi **LÙI 1 PHIÊN**; thêm mã ngày 20/10 được xét cả giao cắt 19/10.
**ARM AUTO, DYNAMIC ALERT, E AUTO**; bật E mặc định cho BOT.
Không tự bật PROTECT trên giao dịch đang giữ.
Preset bật các loại tin Telegram gốc của bộ thử, BUY gửi ngay, BUY kỹ thuật/MẤT BUY giãn 60 phút, hệ thống 30 phút.
Các công tắc nhóm và lựa chọn riêng của nhánh tin mới giữ theo máy.
Từ 22/10/2026 preset đặt **Telegram ON, GỬI BÙ TIN CŨ OFF**; không thay token/chat ID.
Máy chưa có token/chat cần điền trước khi có thể gửi; các khoảng giãn khác giữ lựa chọn tại máy.
Backup setting nằm trong `backups/`, giữ tối đa **3 bản cấu hình khác nhau gần nhất**.
Mở app tự gom/dọn các `settings.before-va-*.bak` cũ; nạp lại preset không đổi cấu hình
không sinh backup. Không dọn sổ giao dịch, bộ nhớ EMA hay lịch sử để giảm số file.
Thư mục tài khoản được gom thành `state/` (trạng thái), `cache/` (giá/nến),
`history/` (CSV, journal và Excel), `logs/`, `backups/`. Cấu hình, SQLite và khóa
tiến trình giữ tại gốc. App tự chuyển các file cũ khi GUI/daemon đã dừng; không
reset lệnh, vị thế hay EMA. Không tự di chuyển SQLite/WAL/SHM bằng tay.
Preset bật **TRACE ON, 14:00–14:30, mỗi 2 phút** cho **MSN / VIX / VPB / IDC / HCM / CTS / QCG**.
Có cả mốc 14:30: **16 mẫu/mã/sổ, 112 mẫu cho bảy mã mỗi sổ**, kể cả không BUY.
App phải chạy suốt khung giờ; mở muộn không bù mốc đã bỏ lỡ. Xem ở
**LỊCH SỬ → TÍN HIỆU → LÀM MỚI → Ngày → Mã → ĐỊNH KỲ**.
Ghi chú preset: [VA — cấu hình và lịch ghi bảy mã](../presets/README.md).
RULE → P1 bật OVERRIDE, CP **100%**; tối đa mã BOT **4**.
KẾT NỐI → MÃ CK → VỐN RIÊNG ON, tổng **60 triệu** (từ 29/10/2026), ⚙ từng mã:

| Mã | Hạn mức | Sử dụng | Mua tối đa gồm phí | Giữ tiền |
|---|---:|---:|---:|---:|
| MSN | 16 triệu | 100% | 16 triệu | 0 |
| VIX | 12 triệu | 100% | 12 triệu | 0 |
| VPB | 15 triệu | 100% | 15 triệu | 0 |
| IDC | 17 triệu | 100% | 17 triệu | 0 |
| HCM · Alert | 0 | 100% | 0 | 0 |
| CTS · Alert | 0 | 100% | 0 | 0 |
| QCG · Alert | 0 | 100% | 0 | 0 |

**LƯU PRIORITY**. Tổng hạn mức được mua **60 triệu**, IDC = 60 − 16 − 12 − 15 = 17 triệu.
MAX LỆNH **1** mỗi mã; cần tín hiệu BUY, không ép mua hết tiền ngay.
Mã mua trước dùng tối đa hạn mức riêng và tiền còn lại; mã mua sau có thể mua ít hơn
hoặc hết tiền. Không giữ cứng phần được mua nhưng chưa dùng của các mã khác.
Ví dụ tiền mặt 41 triệu, VPB mua trước vẫn được tính tối đa 15 triệu gồm phí;
VIX mua tiếp tối đa 12 triệu nếu tiền còn đủ. IDC vẫn không vượt cap 17 triệu.
Đây là hạn mức cấu hình, không tự tăng khi nạp tiền. Phần để dành/chưa chia vẫn giữ.
VỐN RIÊNG ON: cap 7 triệu vẫn tối đa 7 triệu dù bán được 9 triệu; lượt trước chỉ
mua 3,45 triệu không làm co cap còn 3,45 triệu. Lãi/lỗ thay đổi tiền khả dụng,
không tự đổi cap. Vẫn trừ vốn đang giữ/BUY chờ, phí và xét % sử dụng, MAX LỆNH, P1.
Mã không có cap riêng giữ cách KHÔNG COMPOUND cũ: vốn gốc không tăng theo lãi và trừ lỗ.
PAPER 100 triệu vẫn chịu cap này: MSN tối đa 16 triệu, IDC tối đa 17 triệu gồm phí.
Nếu 100 CP theo giá trần + phí vượt cap, MARKET AUTO không mua; xem hint KL để biết số tiền cần.
Preset đã tăng tổng 50 → 60 triệu, cap **IDC** 7 → 17 triệu; nạp trên máy đích mới áp dụng,
không tự mua bù.
CHIA HẠN MỨC thay các cap nháp bằng Tổng / số mã, không mua lệnh. Khối lượng thực tế
làm tròn lô/dự phòng giá trần nên tiền dùng thấp hơn trần. IDC không mượn cap mã khác.
MANUAL có thể nhập số lượng tay nhưng vẫn bị chặn nếu vượt vốn được dùng sau khi giữ Priority/phần để dành.
Không tự co/chia lại hạn mức để cho một lệnh MANUAL vượt qua; MARKET dự trù giá trần + phí, LO theo giá nhập + phí.
Preview hiện NAV/tiền khả dụng, tổng quỹ, đã/chưa chia và phần giữ tiền.
CÒN HẠN MỨC trừ vốn cổ đang giữ + BUY chờ, không phải tiền khả dụng.
LỆNH **1/2** = còn giữ/đang chờ 1 lượt BUY BOT trên tối đa 2; khớp từng phần tính 1,
đóng hết vị thế nào trả lượt của vị thế đó. REAL/PAPER đếm riêng.
Mỗi lượt BUY mới là một dòng vị thế riêng với giá vốn/ARM/SL/E riêng. SELL dòng 1
chỉ giảm cổ của dòng 1, không thay giá vốn hoặc trạng thái bảo vệ dòng 2. Cùng cặp
EMA E vẫn có thể khiến hai dòng cùng đạt điều kiện thoát; mỗi dòng được xét riêng.
BUY lượt sau cần cắt lên mới chưa dùng, không chỉ EMA nhanh đang lớn hơn chậm.
Preset giữ MAX=1; muốn cho hai vị thế đồng thời phải đặt MAX=2 và còn hạn mức/vốn.
Không tăng tổng hạn mức khi tăng MAX. Mua 100% cap ở lượt đầu có thể không còn room
cho lượt tiếp. BUY dư của cùng lệnh không tạo vị thế mới.
Vị thế cũ đã gộp được giữ nguyên; bản cập nhật không tự tách lại giá vốn lịch sử.
Nếu có nhiều vị thế cùng mã, chọn đúng dòng trong LỆNH ĐANG CHẠY để bán/quản lý;
ô SELL theo mã trên màn hình chính yêu cầu chọn vị thế thay vì tự chọn dòng đầu.
TRẠNG THÁI: **Chờ** / **Vào lệnh**, theo BUY BOT chờ hoặc đã khớp trong vị thế hiện tại.
Trong bánh răng mỗi mã, chọn **AUTO / ALERT**, bấm **ÁP DỤNG** rồi **LƯU PRIORITY**.
Mục ALERT được tô rõ là đang theo dõi; không phải ngừng theo dõi mã.
Alert vẫn tính tín hiệu/gửi Telegram theo cấu hình, chặn BUY/SELL tự động trong cả REAL và PAPER,
kể cả lệnh local chưa gửi. Lệnh broker đã nhận vẫn được đối soát; MANUAL vẫn theo thao tác người dùng.
VỐN RIÊNG OFF dùng ngân sách P1 / số mã BOT như cũ, bỏ qua cap/% nháp.

## Khi đang chạy

- MUA AUTO OFF / đổi PAPER **không dừng quản lý vị thế REAL đã mở**. SELL đang quản lý và
  MANUAL vẫn chạy. Muốn dừng app thì đóng app.
- MUA AUTO ON cho phép BUY tự động ở sổ đang chọn khi đủ tín hiệu, vốn và điều kiện an toàn.
  OFF vẫn tính chỉ báo/lưu lịch sử; tin BUY không thực hiện chỉ gửi nếu bật TÍN HIỆU.
- SL → TP 100% → E AUTO → TP một phần → PROTECT là thứ tự ưu tiên. TP bán theo
  % GỐC của tổng CP mua đã khớp, làm tròn lô và giới hạn theo cổ còn giữ; TP bán
  một phần không reset ARM. Chờ T+2 theo RECHECK: cổ bán được mà giá vẫn từ ngưỡng
  TP trở lên thì bán; dưới ngưỡng thì bỏ TP chưa gửi, ARM tiếp tục xét điều kiện.
  Ví dụ đỉnh +9%, giá +8% chưa đủ lùi 2,8 điểm; về +5% thì ARM đã đủ điều kiện.
  TP chờ bị hủy chưa khớp chưa tiêu lượt; khớp từng phần chỉ hoàn tất cùng yêu cầu,
  không mở lượt TP mới. KEEP vẫn giữ yêu cầu cũ dù mất điều kiện.
  E AUTO bán theo ô **BÁN (%)**
  cạnh tiêu đề E, mặc định 100%. Cuối thẻ có GỐC/CÒN LẠI và LẶP, thay phần chú thích cũ.
  GỐC tính % CP mua đã khớp; CÒN LẠI tính % CP chưa bán. Mặc định CÒN LẠI, LẶP ON.
  LẶP ON: phải hết điều kiện rồi xuất hiện E mới mới bán tiếp; không bán nốt ở tick sau.
  LẶP OFF: chỉ một lượt E đã khớp cho cả trade. Khớp/cổ về từng phần vẫn hoàn tất cùng
  lệnh; hủy chưa khớp không tiêu lượt. Không dùng bước giảm 2,8% của ARM cho E.
  E mặc định dùng EMA SELL nhanh dưới chậm, không cần thêm lần cắt xuống: còn dưới thì
  RECHECK giữ yêu cầu chờ cổ; đủ cổ bán được thì gửi. Hồi trên thì hủy yêu cầu chưa gửi.
  RULE → E/M → E có **E CŨ**, mặc định OFF trong preset VA. ON chỉ nhận lần cắt xuống mới;
  với RECHECK có thể mất yêu cầu trước T+2 dù EMA vẫn dưới. Chi tiết trong hint khi rê chuột.
  ARM và DYNAMIC có AUTO/ALERT, % bán, GỐC/CÒN LẠI, REPEAT riêng.
  GỐC = % tổng cổ mua đã khớp của giao dịch; CÒN LẠI = % cổ chưa bán. Làm tròn lô, giới hạn theo cổ bán được.
  1.000 CP và 33%: GỐC bán 300 → 300 → 300; CÒN LẠI bán 300 → 200 → 100.
  Preset VA: ARM từ +4,5%, lùi 2,8 điểm % lãi từ đỉnh thì bán 35% GỐC. Không phải giảm về lãi +2,8%.
  REPEAT ON: giảm thêm đủ 2,8% từ giá hoàn tất lượt trước mới bán tiếp. Hồi rồi chạm lại không đủ;
  ARM/DYNAMIC chỉ chốt khi giá còn trên vốn. Bước lặp xuống hòa vốn/âm thì dừng PROTECT;
  E/SL/TP vẫn xử lý bình thường. Không cần đỉnh mới;
  giá đứng yên không lặp, lệnh đang chờ/UNKNOWN không tạo lượt bán tiếp. Một ý định khớp nhiều phần chỉ tính một lượt.
  100% không lặp; ALERT chỉ ghi nhận, không gửi lệnh.
  Chờ giờ mua hoặc xác nhận BUY thêm không trì hoãn SELL, ARM hay ALERT của vị thế đang giữ.
  E không chờ ARM. E/M mặc định chỉ áp dụng trade BOT mới; vị thế đang giữ chỉnh riêng.
  Nạp preset không gắn E vào vị thế cũ đang OFF; vị thế đã bật E dùng chính sách AUTO mới.
- CACHE vàng: chưa gửi ở app. PARTIAL: khớp một phần, phần khớp được quản lý.
  T+ tím: đã mua nhưng chưa đủ cổ được phép bán. PendingCancel: chưa hủy xong.
  Log Bot/Manual ghi đúng sổ, ID, KL đã khớp/còn lại; CHỜ KHỚP không phải đã mua xong.
  Chỉ ghi khi trạng thái/KL đổi, không phát lại log cũ khi restart. Vị thế ngoài app
  chưa nhận quản lý hiển thị SL OFF; PROTECT CHỜ DỮ LIỆU không phải mức lùi bằng 0.
- Bảng LỆNH ĐANG CHẠY: bấm mũi tên ở vị thế để bung/gọn các lệnh app đã liên kết
  với vị thế đó. Dòng cha là số cổ đang nắm giữ; dòng con là lượng đặt và tiến độ lệnh,
  ví dụ `Khớp 400/500 · CÒN 100 CHỜ KHỚP`. Lệnh chưa có vị thế tương ứng vẫn hiện riêng.
  `BÁN ĐƯỢC 400 CP · CHỜ VỀ 100 CP` nghĩa là đã nắm giữ 500 CP, khác với 100 chưa khớp.
  Nút ✖ trên lệnh con yêu cầu hủy phần chưa khớp; cần token REAL và xác nhận của broker.
  Làm mới bảng giữ trạng thái bung/gọn và lệnh đang chọn.
  STT `1.1` là lệnh con của vị thế `1`. BOT và Override có cột riêng; `X` là cấu hình riêng.
  SL/TP hiện giá kích hoạt và tiền lãi/lỗ trên số cổ còn giữ, trước phí. MAE/MFE có
  %, giá và tiền tương đương; PnL là kết quả toàn deal gồm phần đã bán và còn giữ.
  Trạng thái hiện lịch cổ về, lý do PROTECT chờ và tiến độ SELL thực tế; PREVIEW dùng cùng dữ liệu.
  Cột này giữ đúng ba dòng: **cổ/lệnh thực tế → ARM/DYNAMIC/E → tóm tắt hành động**.
  ARM hiện giá cần đạt hoặc giá bảo vệ; DYNAMIC hiện START hoặc mốc chạm đang hiệu lực.
  Khi đỉnh đã đạt ARM, DYNAMIC hiện NHƯỜNG ARM; SAU ARM dùng chính sách/lùi đỉnh riêng.
  Dòng cuối ưu tiên lệnh bán đang xử lý và điều kiện đã chạm, sau đó tới lý do thiếu dữ liệu
  hoặc mốc giá gần nhất. DYNAMIC hiện sàn giữ lãi/ATR trail; E chỉ hiện trạng thái EMA/RSI.
  Mốc tính thử chưa được daemon xác nhận ghi PREVIEW, không được coi là đã kích hoạt hay đã tạo SELL.
  REAL chỉ đếm ngược khi API có giờ cụ thể; PAPER dùng giờ mô phỏng. Hết đếm ngược
  vẫn cần snapshot xác nhận cổ bán được. Hint ngắn vừa nội dung, chi tiết dài có cuộn.
- Mặc định BUY xét EMA nhanh > EMA chậm và RSI hiện tại > RSI phiên trước theo các công tắc RULE.
  RSI hiện tại là nến 1D tạm tính từ giá mới; mốc so sánh là nến 1D phiên trước, không phải tick trước.
  **BUY CẦN EMA CẮT LÊN** ON: cần lần cắt lên hợp lệ theo mode bên dưới.
  Chưa có lần cắt hợp lệ, EMA nhanh đã trên: chờ xuống rồi lên; dưới/bằng: chờ lên.
  OFF chỉ đòi EMA nhanh hiện tại > chậm. RSI, giờ mua, vốn/slot, WHIPSAW và token vẫn kiểm tra.
  **∞ VA** chỉ ghi nhận từ khi thêm mã, giữ qua các phiên đến khi dùng.
  **⏳ X PHIÊN** dùng giao cắt được xác minh trong đúng X phiên giao dịch gần nhất,
  gồm phiên hiện tại khi đã mở. X=3 vào thứ Hai: thứ Năm, thứ Sáu, thứ Hai;
  trước giờ mở dùng ba phiên đã qua. Đang trên và có cắt lên chưa dùng trong cửa sổ thì đạt;
  giữ X phiên tính cả phiên cắt, bỏ ngày nghỉ. Ví dụ cắt thứ Ba, X=3: hết hạn khi đóng phiên thứ Năm;
  mở app thứ Sáu không làm mới tuổi của lần cắt đó.
  EMA xuống/bằng không xóa ghi nhận, nhưng không được BUY; cắt lên mới tính lại hạn.
  ATC ngày 1 cắt lên, chiều ngày 2 vẫn trên và RSI đạt thì có thể BUY; chiều ngày 2 xuống thì chờ.
  BUY khớp lần đầu hoặc SELL khớp hết cổ mới tiêu thụ lần cắt. SELL một phần còn cổ
  giữ nguyên bộ nhớ/đếm EMA, kể cả ARM 33%; không tự cấp thêm lượt BUY.
  Lệnh chờ chặn đặt trùng, hủy khớp 0 không tiêu thụ.
  Restart/tắt bật BOT không xóa ghi nhận hoặc dùng lại lần đã tiêu thụ.
  Xóa rồi thêm lại mã, đổi cặp EMA hoặc chế độ quan sát tạo baseline mới.
  Mã đã có từ bản cũ bắt đầu baseline mới khi nhận mẫu hợp lệ sau cập nhật; X PHIÊN có thể dùng lịch sử xác minh được.
  REALTIME vẫn dùng EMA trên nến ngày tạm tính; dữ liệu phút khôi phục phần thiếu và lịch sử X phiên.
  CLOSED chỉ ghi nhận từ nến ngày đã đóng; không tái tạo giao cắt trong phiên.
  Cache dùng chung REAL/PAPER, chỉ tải khoảng chưa có. Thiếu lịch sử không cho dùng giao cắt cũ chưa xác minh;
  lần cắt mới đã quan sát hợp lệ vẫn dùng được. Backtest REPLAY cần dữ liệu 1 phút FULL để quét các phiên trước,
  không suy ra giao cắt phút từ nến ngày hoặc 2 phút. Ô X luôn sửa được vì cũng dùng cho preview.
  P2 luôn tự tải đúng X phiên gần nhất (mặc định 3), cả VA không dùng lịch sử.
  Máy mới có kết nối DNSE vẫn hiện EMA/RSI, tổng số cắt và ngày giờ cắt, không cần dữ liệu lưu cũ.
  Xanh ✓: cắt lên hợp lệ chưa dùng, còn lượt mua; đỏ ×: chưa có cắt hợp lệ;
  vàng =: có lệnh chờ/đã mua hoặc đủ MAX. Nhanh > chậm một mình không chứng minh đã cắt.
  Số CẮT cộng cả lên/xuống trong cửa sổ, độc lập điều kiện BUY. Nút ↻ chỉ tải lại; mode chọn trong RULE.
  Bấm ⓘ xem phạm vi/mẫu giá, nguồn cache/API, lý do chặn và mốc cắt.
  WHIPSAW vẫn đếm giao cắt từ chuỗi nến ngày trong X phiên; bộ đếm ↑↓ mới không thay đổi bộ lọc đó.
  Ngoài phiên chỉ hiển thị mốc EMA đã lưu trước đóng cửa hoặc nến ngày đóng; không tạo BUY/MẤT BUY Telegram.
  **CHƯA CÓ CỔ** ở ô E nghĩa là sổ đang chọn chưa có cổ của mã đó; REAL là cổ thật, PAPER là cổ mô phỏng.
  Số cổ của hai sổ độc lập; khối lượng ở phiếu BUY là số dự kiến mua.
  Nhịp 1M/2M/5M chờ mẫu đầu tiên hoàn tất sau khởi động hoặc gián đoạn nguồn giá.
  Không dùng số nền phiên trước hay giá chờ cũ để BUY/E; SL/TP/PROTECT vẫn xét giá mới.
  Giờ cắt EMA là mốc hoàn tất mẫu, không đổi theo mỗi lần poll. TRACE lưu riêng giá/mốc mẫu và giá tick mới.
  Khôi phục phút không tái dựng được dao động chỉ xảy ra giữa hai mẫu phút.
  Lệnh bị chặn vốn/slot và tín hiệu chờ có quy tắc riêng; xem lý do, không coi Telegram là xác nhận đã mua.
- Khóa sau lỗ có hai chế độ: **THEO GIỜ** tự hết sau số giờ đã đặt;
  **KHÓA HẲN** giữ đến khi mở tay. Ô giờ chỉ hiện ở THEO GIỜ.
  Bộ chọn REAL/PAPER và mã chỉ hiện khi có khóa hẳn để mở, không phải chế độ khóa thứ ba.
- BLOCK phải **MỞ BLOCK** đúng mã/sổ. ↻ reset thống kê/khóa chờ, không mở BLOCK,
  không xóa vị thế. THEO NGÀY chốt đúng giờ GMT+7; CỘNG DỒN từ lần ↻ gần nhất.
- Telegram: GOM chờ gom tin BUY, không chờ đặt lệnh; GIÃN hạn chế tin mới cùng mã/loại.
  Tiến độ BUY/SELL gom trạng thái chờ trong 10 giây: khớp nhanh chỉ báo kết quả;
  chờ lâu giữ một tin trạng thái và cập nhật tin đó khi khớp một phần/qua phiên.
  Khớp đủ, hủy hoặc lỗi báo tin mới ngay. SELL cuối đóng hết vị thế BOT dùng tin
  tổng kết có PnL, không báo thêm KHỚP ĐỦ. Thời gian gom không trì hoãn gửi lệnh.
  SELL hiện thêm giá mua BQ, giá bán BQ và PnL tiền/% đúng phần khớp. Thiếu phí ghi
  TRƯỚC PHÍ, đủ xác nhận ghi SAU PHÍ; thiếu giá vốn/khớp ghi chưa đủ dữ liệu.
  Cache ghi CHƯA GỬI SÀN, chờ hết ATO/ATC và RECHECK nếu có; PnL dự kiến chưa phải
  PnL đã chốt. Tin chờ cũ chỉ dẫn tới kết quả mới, không thành bản sao của kết quả.
  LỊCH SỬ có thanh tổng PNL đã chốt, phí/thuế, khớp mua/bán và phạm vi các ngày
  đang xem. Tổng không cộng lại nhóm con; * hoặc + CHỜ là còn thiếu chi phí.
  LỖI API trong cột phí là lỗi truy vấn phí, không phải lỗ giao dịch. Chọn dòng
  lệnh → Ctrl+C hoặc chuột phải Sao chép chi tiết để lấy mã HTTP/lý do DNSE.
  Tin BUY kỹ thuật/MẤT BUY chỉ đánh dấu đã gửi sau khi thành công. Tin lỗi lưu trên đĩa,
  thử lại sau 60 giây với số liệu gốc kể cả sau restart; tắt nhóm/tổng hoặc đổi nơi nhận hủy tin chờ.
  0 phút vẫn chống tin trùng. 1 TIN/VỊ THẾ = tổng kết khi BOT bán hết, không phải mỗi lần khớp.
  Có bốn nhóm: **TÍN HIỆU MUA**, **QUẢN LÝ THOÁT**, **LỆNH & KẾT QUẢ**, **HỆ THỐNG & LỊCH**;
  mỗi nhóm có công tắc tổng và các lựa chọn con. Mặc định các loại tin ON;
  nâng cấp giữ lựa chọn đã lưu. BUY đã xếp mặc định GỬI NGAY;
  có thể đổi GOM TIN (mặc định nhớ 30 phút, chỉnh 1–120). Cửa sổ gom tính từ lệnh đầu tiên;
  không có lệnh mới thì không có tin gom mới, không trì hoãn đặt lệnh.
  Trong cùng popup **KẾT NỐI → TELEGRAM**, bật **GOM CẢ BUY KỸ THUẬT / MẤT BUY**
  để gom thêm tín hiệu tham khảo theo cùng số phút. Mỗi mã/sổ REAL hoặc PAPER chỉ giữ
  trạng thái mới nhất; giãn riêng BUY kỹ thuật/MẤT BUY không áp dụng khi gom.
  Hàng chờ tín hiệu lưu trên đĩa, giữ mốc gom qua restart và thử lại tin lỗi sau 60 giây.
  Tin dài chia phần để không mất mã; phần đã gửi thành công không gửi lại.
  PROTECT, E ALERT, CLOSED và lỗi hệ thống gửi riêng. Checkbox mặc định OFF để giữ lựa chọn cũ;
  chọn GỬI NGAY hoặc tắt checkbox sẽ gửi riêng các tín hiệu còn chờ, vẫn giữ công tắc từng loại.
  GỬI NGAY lỗi mạng giữ tin BUY đã xếp để thử lại sau 60 giây khi app còn chạy;
  tin thử lại vẫn riêng từng lệnh, chỉ thử lại tin thất bại. Tắt nhóm hoặc đổi nơi gửi hủy tin chờ.
  **GỬI BÙ TIN CŨ mặc định OFF:** tắt Telegram bỏ tin chưa gửi; bật lại chỉ nhận sự kiện mới.
  Bật GỬI BÙ sẽ giữ hàng đợi qua OFF/restart và cho phép phát snapshot còn lưu khi bật Telegram lại.
  Không khôi phục sự kiện đã bị bỏ/không được lưu; vẫn chống trùng, xét loại tin và không chuyển tin cũ sang chat khác.
  Giãn mặc định: BUY EMA/RSI 60 phút, MẤT BUY 60, E ALERT 30, hệ thống 30, lịch 1440;
  PROTECT/SELL ngoài app 0 phút nhưng vẫn chống trùng sự kiện. CLOSED 1 tin/vị thế đã bán hết.
  PROTECT ARM/DYNAMIC/E/SL/TP dùng cùng cooldown với tin chờ cổ về/tạm dừng của đúng
  nhánh và vị thế. 0 nghĩa là không giãn thời gian, vẫn có thể báo sự kiện mới.
  Đổi MAX LỆNH không gửi tin; còn lượt và xuất hiện tín hiệu BUY mới thì báo như cấu hình.
  BUY kỹ thuật là tín hiệu, BUY xếp lệnh là yêu cầu đã tạo. Cùng lượt đã xếp BUY thì gộp
  thông tin vào tin xếp lệnh. SELL chỉ báo/chờ cổ về không giảm số cổ hoặc mở lại lượt mua.
  BUY EMA/RSI phải đạt các chỉ báo đang bật; thông báo không bỏ qua RSI. Nó độc lập với giờ/khóa giao dịch.
  MẤT BUY chỉ gửi khi đã báo BUY, điều kiện mất và chưa xếp lệnh; thiếu dữ liệu không coi là mất BUY.
  BUY kỹ thuật/MẤT BUY chỉ ghi nhận khi mã đang ở ATO, khớp liên tục hoặc ATC, theo sàn và lịch giao dịch.
  Nghỉ trưa tạm ngừng ghi nhận, giữ trạng thái qua buổi chiều; đóng phiên kết thúc theo dõi BUY của phiên đó.
  Tải lại nến sau phiên không tạo BUY/MẤT BUY mới. Tin trong phiên gửi muộn giữ giờ ghi nhận gốc,
  ghi GỬI CHẬM và PHIÊN ĐÃ ĐÓNG nếu đã đóng phiên; tin kỹ thuật của ngày cũ hoặc ghi ngoài phiên bị bỏ.
  Tin gom từ bản cũ chưa lưu giờ ghi nhận bị bỏ vì không xác định được giờ của số liệu cuối cùng.
  Quyền đặt lệnh ATO/ATC vẫn theo công tắc thực thi riêng. Tin lệnh đã xếp/CLOSED/PROTECT/E/hệ thống có luồng riêng.
  E AUTO không gửi tin E ALERT; khi bán hết có tin BOT đã đóng. Telegram cần bật tổng, token/chat đúng.
  Cập nhật Git giữ các lựa chọn OFF đã lưu; nạp lại preset VA chủ động bật các loại tin gốc trong preset.

## UI khi vào lại máy ảo / remote

- Ô giá chính khi chọn MARKET và ô PREVIEW → GIÁ TT đổi nền theo giá hiển thị trước đó:
  xanh khi tăng, đỏ khi giảm; giá đứng giữ màu lần đổi gần nhất. Lần đầu, đổi mã,
  ngoài phiên hoặc giá cũ quá 10 giây trở về xám. Màu chữ ô giá chính và dòng REF vẫn theo tham chiếu.
  Giá nhập LO/giá ước tính ATO, ATC ở ô chính giữ nền xám; màu nền chỉ là thông tin UI.
- Windows trong VM có DPI/Scale riêng. Đổi giữa console và remote có thể đổi độ phóng UI.
  Bản sửa DPI giữ kích thước logic, gom callback resize và tránh vẽ lồng nhau ở scrollbar/menu.
- PREVIEW chỉ cập nhật chữ/màu khi giá trị thay đổi; chỉ báo, hạn mức và trạng thái vẫn được
  kiểm tra mỗi vòng như trước. Mở popup để Tk xử lý layout ở vòng sự kiện bình thường,
  tránh ép vẽ lại các cửa sổ khác ngay trong lúc dựng popup. Lần mở đầu vẫn phải tạo widget;
  mở lại popup còn tồn tại dùng cùng cửa sổ đã tạo.
- INFO chỉ dựng lại trang có cấu hình/kịch bản/kết quả thay đổi; mở lại không đổi dữ liệu
  giữ các widget đã dựng. Không ép xử lý toàn bộ callback layout trước khi mở INFO.
- Lịch sử chỉ làm mới tab đang xem khi bấm nút, đổi tab hoặc nhận kết quả DNSE.
  Mẫu TRACE được lọc theo 7 ngày trước khi giải mã; dữ liệu không đổi không đọc lại TRACE
  hoặc xóa/dựng lại bảng. Làm mới khi đang xem giữ vị trí cuộn và dòng chọn.
  Mở lại lịch sử giao dịch vẫn thu gọn các nhóm theo quy ước hiện có.
- RULE đọc danh sách khóa lỗ ở nền. Trong lúc chờ DB, nút mở khóa bị vô hiệu hóa
  và hiện “ĐANG ĐỌC KHÓA LỖ”; đọc lỗi hiện “KHÔNG ĐỌC ĐƯỢC KHÓA”, không coi là không có khóa.
  Việc tính rule và ghi/mở khóa trong ledger giữ nguyên cơ chế hiện có.
- App tự chuẩn bị RULE ẩn khoảng 2 giây sau khởi động, qua từng lượt Tk.
  Khi chuẩn bị xong, bấm RULE hiện các trường đã dựng; các tab cũng đã được bố trí trước.
  Bấm sớm vẫn hiện “ĐANG TẢI RULE…”; tab và nút Lưu tạm vô hiệu hóa cho đến khi đủ trường.
  Đóng bằng X bỏ bản nháp chưa lưu rồi chuẩn bị popup mới; Escape/ẩn giữ bản nháp.
  Chuẩn bị ẩn không lấy focus, đọc tài khoản, tự lưu cấu hình hoặc bật BOT.
- Nếu muốn giao diện có cùng độ lớn, dùng cùng Windows Scale và độ phân giải cho console/remote;
  100% là lựa chọn dễ đối chiếu. Đổi DNS không xử lý được vòng vẽ UI.
- Khi app báo Not responding, ghi lại thời điểm/nút vừa bấm và các dòng cuối của log UI;
  lỗi DNS và lỗi UI cần đối chiếu riêng. Kiểm thử đổi DPI không thay thế quan sát phiên remote thực tế.
  Lỗi callback Tk được ghi kèm traceback trong `logs/<ngày>/ui.log` với nhãn `Tk callback failed`,
  kể cả khi thông báo trên console đã trôi qua.

## Lịch sử tín hiệu / đối chiếu

- TÍN HIỆU xổ **ngày → mã → giờ ghi nhận**; giữ sổ REAL/PAPER, ưu tiên và slot lúc ghi.
  ENTRY, MẤT ENTRY, EXIT · E là sự kiện chỉ báo; ĐÃ XẾP chỉ là tạo yêu cầu, không phải khớp.
  Kết quả gửi/khớp/hủy xem tab lịch sử giao dịch. Không gộp các giờ khác nhau chỉ vì giá giống nhau.
- Trong **TÍN HIỆU**, sự kiện và mẫu **ĐỊNH KỲ** nằm chung dưới từng mã, không có tab/view TRACE riêng.
  Sự kiện ghi khi ENTRY xuất hiện/mất, EXIT E xuất hiện hoặc xử lý/lý do đổi;
  giá thay đổi, phút xác nhận tăng hay raw signal NONE không tự sinh thêm sự kiện.
  Thiếu dữ liệu không coi là mất ENTRY. E chỉ được ghi lại sau khi điều kiện E đã mất rồi xuất hiện lại.
  Lỗi ghi CSV không đánh dấu đã ghi. App giữ các quan sát chưa ghi trong bộ nhớ, thử lại theo thứ tự,
  giữ giờ/số gốc và không dừng vòng cập nhật hay thực hiện lại lệnh. Không đóng app khi lỗi ghi chưa hết nếu cần giữ phần đang chờ.
  Mỗi dòng sự kiện mới có ID và bản ghi chờ trên đĩa trước khi thêm CSV; restart hoàn tất
  trạng thái chống lặp mà không thêm lại dòng CSV đã ghi thành công.
  Bản cũ lặp cùng trạng thái được gộp khi xem (×N cũ), giữ bản ghi đầu và nhật ký gốc,
  không xóa dữ liệu hoặc gộp các chu kỳ ENTRY mới. PROTECT không trộn vào bảng tín hiệu ENTRY/E.
- **⚙ GHI TÍN HIỆU**: một form nhỏ bật/tắt ghi định kỳ, chỉnh từ/đến giờ và nhịp phút.
  Không đổi BOT, rule giao dịch hay cấu hình Telegram. Mẫu ĐỊNH KỲ không gửi Telegram.
  Có nút **?** cho từng mục (bấm hoặc rê chuột); giờ ghi theo Việt Nam, không phải giờ được phép mua.
- Chuột phải vào dòng/mã/ngày: **Chi tiết / Sao chép / Xuất Excel phần đã chọn / Xóa khỏi lịch sử**.
  Delete cũng xóa phần đã chọn, có xác nhận. Chỉ đưa ID vào `signal_history_trash.json` của tài khoản;
  không xóa CSV, SQLite, Excel đã lưu, nhật ký lệnh hay trạng thái chống lặp.
  Chuột phải **Khôi phục các dòng đã xóa** trả lại danh sách, không gửi Telegram/tạo lệnh lần nữa.
  Lý do trong bảng được rút ngắn; số gốc và chi tiết vẫn xem được bằng chuột phải hoặc nhấp đúp dòng.
- Cột **CẮT EMA** dùng chứng cứ backend lúc ghi; bản cũ thiếu hiện **Bản cũ chưa lưu**.
  Tín hiệu chờ giờ còn hiệu lực giữ giờ cắt ban đầu, không đòi cắt lại đúng 14h.
- EMA/RSI hiện phép so sánh số gốc; bản ghi mới giữ RSI tham chiếu, phiên tham chiếu và chu kỳ chỉ báo.
  Bản cũ không lưu RSI phiên trước vẫn hiện số hiện tại, ví dụ **52.29 · Trước: chưa lưu**;
  phiên tham chiếu thiếu hiện **Bản cũ chưa lưu**. Đây là trường nhật ký chưa lưu, không phải kết luận bot thiếu dữ liệu lúc chạy.
  Bản ghi mới thiếu dữ liệu vẫn báo thiếu, không che lỗi bằng nhãn bản cũ. Không điền số tính lại vào chứng cứ cũ.
- Chỉ có **một nguồn DNSE**, không còn hai mode hay nút nạp CSV. **CHUẨN HOÁ · OFF** mặc định giữ số đã ghi.
  Bấm **ON** tự đọc cache `market_bars.json` của đúng tài khoản mà daemon đã tải từ DNSE.
  Tính lại chạy nền, không chặn Tk; không gọi thêm nguồn/API, không ghi vào nhật ký, rule hay lệnh.
  Chuẩn hoá đơn vị giá, sắp nến theo phiên Việt Nam và dùng đúng một nến 1D/phiên;
  lịch sử chỉ đến trước ngày sự kiện + **giá tick tại giờ ghi**, không dùng close cuối ngày hoặc các tick trước đó làm nến mới.
  Với nhịp phút, dùng giá đóng mẫu chỉ báo đã lưu; giữ giá tick mới riêng trong chứng cứ gốc.
  Mẫu chưa sẵn sàng giữ số nền, chưa đánh dấu ENTRY hoặc chuẩn hoá thành tín hiệu mới.
  EMA chuẩn, RSI Wilder; giữ độ chính xác giá đầu vào. Đủ lịch sử RSI trước mới tính, không đòi CSV 100 nến.
  Dùng chu kỳ đã ghi; bản cũ thiếu thì dùng 3/6/14, ghi rõ giả định trong Chi tiết và Excel.
  **Bảng luôn giữ số gốc, sự kiện, xử lý, cắt EMA và tiêu đề cột**, cả khi ON/OFF; mẫu không tự thành ENTRY/lệnh mới.
  ON mở **khung đối chiếu dưới bảng**: chọn một dòng giờ để xem **Đã ghi / Tính lại DNSE** cạnh nhau.
  Thiếu cache/mã/giá/chu kỳ hợp lệ: chỉ báo chưa tính được trong khung đối chiếu và Chi tiết; không làm trống hoặc thay số bảng.
  Nút có hint; LÀM MỚI cập nhật đối chiếu nếu cache đã đổi, OFF đóng khung đối chiếu.
  Chi tiết tách số đã ghi và tính lại, có phạm vi lịch sử và mốc cache; lịch sử có thể đã được cập nhật/điều chỉnh sau phiên.
  Đây là **tính lại trên DNSE**, không khẳng định khôi phục quyết định cũ hoặc khớp từng số TradingView;
  không tự đoán hệ số cổ tức, sửa giá hoặc nhân/chia RSI để ép khớp chart. File CSV đối chiếu cũ không bị xóa.
- XUẤT EXCEL luôn có **DNSE GỐC**; bật chuẩn hoá thêm **CHUẨN HOÁ**, không còn sheet TradingView rỗng.
  Sheet CHUẨN HOÁ đặt **EMA/RSI đã ghi** và **EMA/RSI tính lại** ở các cột riêng, không thay số gốc bằng số tính lại.
  Sự kiện/xử lý/cắt EMA có nhãn **ĐÃ GHI**; tính lại thất bại không giả là số tính thành công.
  Bao gồm các dòng trong danh sách (kể cả nhóm chưa xổ), không xuất dòng đã xóa/ẩn và không tự kéo dữ liệu mạng.
  Có mẫu định kỳ thì thêm TRACE/SETTING đầy đủ. Chờ chuẩn hoá xong trước khi xuất số tính lại.
  UI giữ 7 ngày ghi nhận gần nhất; nguồn sự kiện gần nhất tối đa 250 dòng, mẫu định kỳ được gộp thêm.
  CSV gần nhất 500 dòng, Excel sự kiện tự lưu theo tháng.

## TRACE / kiểm tra ENTRY trong phiên

- **LỊCH SỬ → CKCS REAL/PAPER**: ngày → giao dịch → lệnh tổng hợp. Xổ lệnh để xem các lần gửi/khớp/đối soát; giờ Việt Nam, nguồn DNSE cùng ID được ghép với sổ app.
- Lịch sử REAL lấy thêm phí từ diễn biến từng lệnh vì API danh sách lịch sử không có phí.
  Chọn ngày/trade/lệnh xem phí DNSE, phí Sở và thuế; cột tổng không cộng Sở hai lần.
  Đủ phí mua phân bổ và phí/thuế bán thì PNL CHỐT là sau phí; còn dấu `*` là thiếu chi phí.
  Nguồn tỷ lệ của lệnh và sai số làm tròn được ghi trong chi tiết. `LỖI API PHÍ` có HTTP/nguyên nhân;
  LÀM MỚI thử lại sau cache lỗi 30 giây, dữ liệu đủ phí cache 5 phút. Tải ở nền, không đổi lệnh/vị thế.
  Chẩn đoán chỉ đọc trên máy có quyền tài khoản:
  `python support/tools/order_cost_payload.py --account <account> --from YYYY-MM-DD --to YYYY-MM-DD`.
  Tool chỉ GET lịch sử/diễn biến lệnh và in trường tài chính được phép, không ghi runtime/in khóa/token.
- **LỊCH SỬ → CKCS REAL → NẠP PHÍ SAO KÊ**: chọn CSV/TSV UTF-8 hoặc XLSX (sheet đầu).
  Cần cột Ngày GD, Mã/Tiền mặt, Lệnh (M=mua, B=bán), Khối lượng đã khớp, Giá khớp,
  Phí DNSE, Phí trả Sở, Thuế; có Order ID/tài khoản thì giữ nguyên. Giá 72.90 được
  hiểu là 72.900đ; số 0 phải ghi rõ. App báo số dòng đã ghép/chưa đủ thông tin.
  Nhập lặp không cộng thêm phí. Lệnh giống nhau nhưng phí khác cần Order ID để ghép.
  Phí đã ghép lưu ở `history/statement_fees.json` (layout cũ: ngay thư mục tài khoản),
  giữ qua restart; nguồn SAO KÊ DNSE hiện trong chi tiết. Không sửa khớp/queue/vị thế.
  Đủ phí mua phân bổ + phí/thuế bán thì lịch sử và PnL main hiện sau phí dù API thiếu.
  Bản sao kê Kaiser đã gửi được kèm ở `support/presets/dnse_statement_0004018061.csv`:
  pull và mở app tài khoản 0004018061 sẽ tự nạp một lần ở nền, không áp dụng tài khoản khác.
  SELL MSN 29/10 chỉ ghép sau khi nhật ký/API có đúng lệnh; không dựng lệnh còn thiếu.
  Tổng từng dòng là 156.697đ, lệch 1đ so với header 156.696đ; giữ số từng lệnh Ngài đã gửi.
- **PHÍ NGÀY** dùng phí đã ghi nhận. `CHỜ DNSE` là chưa có phí; `~` ở bảng lệnh là ước tính. Số lớn ưu tiên NAV broker báo; khi tự tính từ tổng tiền + giá trị cổ − tổng nợ thì ghi **NAV ƯỚC TÍNH**. Thiếu dữ liệu tính NAV thì ghi **TIỀN KHẢ DỤNG**. Rê chuột lên số lớn để xem nguồn và các số thành phần; NAV ước tính có thể khác ứng dụng DNSE.
- App không còn cấu hình phí/thuế nhập tay trong RULE, INFO hoặc AppSettings. Phí/thuế đã ghi của REAL lấy từ dữ liệu lệnh broker; thiếu thì chờ DNSE. PAPER dùng mức phí nội bộ; dự trù vốn dùng mức nội bộ khi chưa có tỷ lệ DNSE, kiểm tra cuối trước gửi REAL dùng tỷ lệ gói tài khoản DNSE. Ba khóa phí cũ trong setting được bỏ qua khi đọc và bỏ khỏi file ở lần lưu tiếp theo. BACKTEST giữ cấu hình phí riêng để mô phỏng; lấy tham số từ bot không ghi đè phí mô phỏng.
- **API CUỐI NGÀY**: DNSE báo tạm ngừng đọc danh sách lệnh để xử lý cuối ngày. Tiền/cổ vẫn hiện khi hai phần này đọc được; đối soát lệnh chờ API hoạt động lại. Tiền/cổ giữ từ lần đọc trước khi đồng bộ lỗi được tô màu cảnh báo, có giải thích khi rê chuột.
- **HEALTH ⓘ**: rê chuột xem lỗi; bấm để sao chép chẩn đoán với tiến trình UI/daemon, endpoint và mã HTTP. Dấu ✓ xác nhận đã sao chép; thông tin xác thực được che. Sao chép không gọi thêm API hoặc gửi Telegram.
- Lệnh đã kết thúc không còn trong danh sách hiện tại được đối chiếu lịch sử cho phí muộn, dùng cache 5 phút; không tiếp tục hỏi chi tiết ID đã kết thúc. Lịch sử thiếu phí vẫn ghi `CHỜ DNSE`. Lệnh UNKNOWN/chưa kết thúc vẫn được đối soát và không tự gửi lại khi thiếu kết quả.
- **KẾT NỐI → THỐNG KÊ**: mặc định chốt 15:00 Việt Nam, giữ số trên màn hình đến 09:00 sáng hôm sau. Excel audit ghi từng sự kiện ngay, không đợi chốt ngày.
- **LỊCH SỬ → TÍN HIỆU → ⚙ GHI TÍN HIỆU**: mặc định ON, 2 phút/lần, 14:00–14:30 giờ Việt Nam.
  Có thể tắt, chỉnh nhịp 1–30 phút và giờ bắt đầu/kết thúc. Độc lập nhịp EMA/RSI, không tạo lệnh hay tin Telegram.
  Đây là nơi duy nhất chỉnh lịch TRACE. Lưu RULE giữ lịch đã chỉnh tại Lịch sử,
  kể cả khi cửa sổ RULE được mở trước đó.
- App phải đang mở. Ghi tất cả mã theo dõi, kể cả không có ENTRY, giá lỗi hay daemon chưa sẵn sàng.
  Mỗi mốc chỉ ghi một lần/mã/sổ; restart không ghi trùng, không bù các mẫu quá khứ đã bỏ lỡ.
  Giờ ghi thực tế và mốc lấy mẫu được lưu riêng. Bao gồm mẫu 14:30; ngày nghỉ không ghi.
- Mẫu **ĐỊNH KỲ** nằm ngay trong cây ngày → mã → giờ cùng ENTRY/MẤT ENTRY/EXIT E.
  Chế độ REAL/PAPER ghi ở từng dòng. XUẤT EXCEL có sheet TRACE (số gốc)
  và SETTING (setting lúc ghi, không token/chat). Trace lưu SQLite riêng 30 ngày;
  chỉ dọn các mẫu TRACE cũ, không xóa tín hiệu, nhật ký lệnh hay danh mục.
- Mẫu có giá/nguồn/tuổi dữ liệu, EMA/RSI hiện tại và phiên trước, chu kỳ, ENTRY/EXIT E,
  WHIPSAW, khóa lỗ, giờ mua, vốn/slot/hạn mức, BOT/OTP và lệnh app đã ghi cùng mã/sổ/ngày.
  ENTRY là phần EMA/RSI; XỬ LÝ APP/lý do còn phản ánh giao cắt/giờ/khóa/vốn. Lệnh đã xếp không phải đã khớp.
  Giá/quyết định không hợp lệ hiện **—**, không báo ENTRY từ dữ liệu cũ. Chưa có mẫu ngày cũ thì không dựng giả.
- Phát lại chỉ báo một ngày bằng nến 1 phút DNSE:
  `python support/tools/audit_entry_day.py --symbol IDC --date 2026-10-09 --account <account> --exchange HNX --allow-api --output <report.xlsx>`.
  Tool chỉ GET OHLC; dùng nền 1D đến phiên trước + một nến ngày tạm tính theo close mỗi phút,
  không tính EMA/RSI khung 1 phút, không dùng close cuối ngày hôm đó để tính ngược.
  Close được gắn giờ cuối phút. Báo cáo đối chiếu nền cache và API hiện tại, tách đạt EMA/RSI với cần vừa cắt.
  Đây không phải nhật ký tick/vốn/slot/OTP/lệnh thật VPS; không kết luận đã gửi/khớp từ replay.

## Khi có bất thường

Nếu hiện `DECISION: LỖI · ĐANG THỬ LẠI`, app đăng ký lại vòng nhận quyết định
mỗi giây và tạm chặn BUY đến khi xử lý thành công; đối soát và exit vẫn tiếp tục.
Broker báo khớp nhưng thiếu giá: giữ UNKNOWN và hạn mức chờ đối soát, không gửi lại.
Nếu dữ liệu bản cũ đã ghi khớp nhưng notional 0, app giữ UNKNOWN và chặn BUY
với `LEGACY_FILL_ACCOUNTING_UNVERIFIED`; cần đối soát sổ vị thế, không reset runtime.
Cap danh mục của BOT xét cả fill đã xác nhận chưa có trong snapshot broker và
các BUY đang chờ; MARKET REAL tính biên vốn bằng giá trần trước khi gửi.
Sửa lệnh bị từ chối chắc chắn trả quyền sửa/hủy lệnh gốc; UNKNOWN tiếp tục chờ đối soát.
Quy tắc vận hành và các bộ kiểm tra liên quan: [VIKING.md](VIKING.md).

Giá cũ / HEALTH lỗi: kiểm tra mạng, daemon, DNSE và đồng hồ; không dùng giá cũ đặt tay.
CHỜ TIỀN TÀI KHOẢN = chưa có số dư, khác TIỀN KHẢ DỤNG = 0. Hint KL ghi tiền/cap/giá tính lô.
Lỗi làm mới REAL không làm mất số dư PAPER; sổ lỗi giữ snapshot trước, không tạo số dư 0 giả.
Ngoài phiên, không có lệnh REAL chưa rõ kết quả: đồng bộ tài khoản mỗi 5 phút.
Còn lệnh chờ/khớp một phần/UNKNOWN, hoặc trong phiên: giữ nhịp 5 giây;
kiểm tra trước gửi lệnh luôn đọc mới, không dùng snapshot cũ để vượt qua lỗi.
Lỗi ngoài phiên ghi log ngay; kéo dài 10 phút mới gửi cảnh báo Telegram theo GIÃN HỆ THỐNG.
Hint HEALTH/API hiện bước/HTTP/nguyên nhân, lần đồng bộ tốt gần nhất và nhịp thử lại.
Log ghi khi lỗi đổi hoặc phục hồi, không ghi lại cùng lỗi ở mỗi vòng kiểm tra.
LỊCH CHỜ lúc mở app = đang tải; LỊCH LỖI = chưa có lịch dùng được, không gửi lệnh mới.
Token hết hạn: nhập OTP lại. UNKNOWN / RECONCILE_REQUIRED: đối chiếu lệnh DNSE trước,
không đặt lại vì nghĩ chưa gửi. Giữ runtime/logs; không reset/xóa dữ liệu để chữa lỗi.
Log: `<thư mục cài app>/viking_v2/runtime/accounts/<id>/logs/`; BAT **5 → 2** mở đúng tài khoản.
Windows ẩn đuôi `.log` có thể hiện tên `daemon`, `ui`, `daemon-process` (Text Document).

| File | Nội dung / khi cần gửi |
|---|---|
| `daemon.log` | Backend giá/chỉ báo/tài khoản; ưu tiên gửi khi lỗi DNSE hoặc bot không ra quyết định |
| `ui.log` | Giao diện, đồng bộ tài khoản và xử lý lệnh phía app; gửi thêm khi lỗi thao tác/gửi lệnh |
| `daemon-process.log` | stdout/stderr tiến trình daemon; cần khi daemon không khởi động hoặc bị dừng/crash |

Log ở `logs/YYYY-MM-DD/`, mỗi ngày tối đa ba file trong bảng trên. Ghi nối trong
cùng file; giữ hôm nay và 29 ngày trước, tự dọn ngày quá hạn và tự đổi thư mục
khi qua ngày. Không chia theo dung lượng hoặc tạo JSONL trùng. Log text cũ được
gom vào thư mục ngày khi logger mở; JSONL trùng được dọn sau khi chuyển đuôi UI.
Nhật ký giao dịch giữ riêng. Bảng UI chỉ đọc đuôi log cần thiết để tránh nạp cả file lớn.
Gửi đoạn có giờ và chi tiết ngay sau lỗi, không chỉ dòng console lặp; không gửi `.env`/API Secret/token/OTP.
Giá màn hình không bảo đảm là giá khớp.
