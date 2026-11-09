"""Keep the reviewable, offline sample document aligned with real message output."""
from support.tools.export_telegram_samples import ROOT, render, samples


def test_sample_document_is_current_and_contains_no_live_delivery():
    messages = samples()
    assert len(messages) == 35
    assert (ROOT / "support/docs/TELEGRAM_SAMPLES.md").read_text(encoding="utf-8") == render()
    for label, text in messages:
        assert 0 < len(text) < 4096, label
        assert max(map(len, text.splitlines())) < 260, label
        assert len(text.splitlines()) <= (3 if " · SELL" in text or label == "Gom tín hiệu BUY / mất BUY" else 2), label
        assert "16/10" not in text and "09:17" not in text, label
        assert "Sàn" not in text and "HIT" not in text, label
        assert "START ATR: ×" not in text and "SAU ARM AUTO · DYNAMIC ALERT" not in text
        for line in text.splitlines():
            if "%" in line:
                assert "đ" in line or "CP" in line, (label, line)
    lookup = dict(messages)
    assert "ARM 33%" in lookup["SELL tự động chờ cổ về · 33%"]
    assert "THỰC 50%" in lookup["SELL tự động chờ cổ về · 33%"]
    assert "#demo-exi" in lookup["SELL tự động chờ cổ về · 33%"]
    assert "MỐC 21,578đ" in lookup["CTS ARM · chờ gửi"]
    assert "Giá tín hiệu 21,550đ" in lookup["CTS ARM · đã gửi"]
    assert "KHỚP 100/100 CP @21,550đ" in lookup["CTS ARM · khớp đủ"]
    assert "CÒN GIỮ 200 CP" in lookup["CTS ARM · khớp đủ"]
    assert "ĐÃ BÁN 0" not in lookup["CTS ARM · khớp đủ"]
    assert "MUA BQ 21,150đ → BÁN BQ 21,550đ" in lookup["CTS ARM · khớp đủ"]
    assert "PNL +40,000đ (+1.89%) · TRƯỚC PHÍ" in lookup["CTS ARM · khớp đủ"]
    assert "CHỜ HẾT ATO" in lookup["CTS E · chờ hết ATO"]
    assert "CHƯA GỬI SÀN" in lookup["CTS E · chờ hết ATC"]
    assert "PNL DỰ KIẾN +70,000đ" in lookup["CTS E · chờ hết ATC"]
    assert "Giá tín hiệu 21,150đ" in lookup["BUY MARKET chờ khớp"]
    assert "KHỚP 0/300 CP" in lookup["BUY MARKET chờ khớp"]
    assert "KHỚP 300/300 CP @21,150đ" in lookup["BUY MARKET khớp đủ"]
    assert "MTL" in lookup["BUY MARKET khớp đủ"]
    assert "START +1.32% 22,948đ" in lookup["DYNAMIC bắt đầu START"]
    assert "TRAIL −1.92% 23,450đ→23,001đ" in lookup["DYNAMIC bắt đầu START"]
    assert "GIỮ 72% LÃI 23,226đ · TỚI +5% 23,782đ" in lookup["DYNAMIC bắt đầu START"]
    assert "SELL" not in lookup["DYNAMIC ALERT · lượt 2"]
    assert "21,870đ" in lookup["DYNAMIC ALERT · lượt 2"]
    assert "SELL · ĐÃ GỬI" in lookup["DYNAMIC AUTO · đã tạo yêu cầu bán"]
    assert "DYNAMIC 33% GỐC" in lookup["DYNAMIC AUTO · đã tạo yêu cầu bán"]
    assert "SELL #DEMO-SEL" in lookup["Vị thế đã đóng"]
    assert "PNL -140,000đ (-1.03%) TẠM TÍNH" in lookup["Vị thế đã đóng"]
    assert "TRƯỚC 200 CP @23,150đ" in lookup["Vị thế đã đóng"]
    assert "CUỐI 400 CP @22,050đ" in lookup["Vị thế đã đóng"]
    assert "ĐÓNG 600/600 CP" in lookup["Vị thế đã đóng"]
    assert "PHÍ CHỜ DNSE" in lookup["Vị thế đã đóng"]
    assert "ARM +7% 24,236đ" in lookup["Đạt ARM"]
    assert "GIỮ 72% LÃI 23,226đ" in lookup["DYNAMIC ALERT · lượt 1"]
    assert "LẶP −2.8% ≤21,870đ" in lookup["DYNAMIC ALERT · lượt 1"]
    assert "LẶP −2.8% ≤21,258đ" in lookup["DYNAMIC ALERT · lượt 2"]
    assert "TRAIL −2.80% 24,915đ→24,217đ" in lookup["ARM ALERT"]
    assert "EMA3/6 22.640 > 22.570" in lookup["Gom tín hiệu BUY / mất BUY"]
    assert "GIỮ 300 CP" in lookup["Tín hiệu khi đang giữ cổ"]
    assert "CHƯA GỬI SELL" in lookup["Chờ cổ về"]
    assert "SELL · ĐÃ GỬI" in lookup["E AUTO · SELL đã gửi"]
    assert "E TỶ LỆ CHƯA LƯU" in lookup["E AUTO · SELL đã gửi"]
