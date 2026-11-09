"""Export one CTS-style, single-sheet workbook per symbol from a completed run.

No API calls or strategy changes. Observation inputs are measured values from
the runner; this exporter never invents crossings, RSI baselines or WHIPSAW.
"""
from __future__ import annotations

import argparse
from copy import copy
from datetime import date, datetime
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from typing import Any
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from openpyxl import load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font

from viking_v2.backtest.models import BacktestResult
from viking_v2.backtest.report import exit_detail

TEMPLATE_PATH = PROJECT_ROOT / "support/templates/BACKTEST_SAMPLE.xlsx"
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
POINT_HEADERS = (
    "NGÀY", "GIỜ", "MỐC THỰC TẾ", "GIÁ", "EMA3", "EMA6", "RSI", "RSI TRƯỚC",
    "NGÀY RSI TRƯỚC", "WHIPSAW", "BOT", "LÝ DO",
)


def _moment(value: str) -> datetime:
    if len(str(value)) <= 10:
        raise ValueError(f"Mốc quan sát phải có đủ ngày và giờ: {value}")
    stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=VN_TZ)
    return stamp.astimezone(VN_TZ).replace(tzinfo=None)


def _when(value: str) -> date | datetime | str:
    if not value:
        return "—"
    return date.fromisoformat(str(value)) if len(str(value)) == 10 else _moment(value)


def _date(value: str | None) -> date | str:
    return date.fromisoformat(str(value)[:10]) if value else "—"


def _number(value: Any) -> float | int | str:
    if value is None:
        return "—"
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"Số liệu không hợp lệ: {value!r}")
    return value


def _rsi_format(event: Any) -> str:
    """Keep RSI numeric while displaying the measured baseline and decision time."""
    marks = (event.details or {}).get("indicators", {}) if event else {}
    baseline, reference = marks.get("rsi_previous"), marks.get("rsi_previous_time")
    if (isinstance(baseline, bool) or not isinstance(baseline, (int, float))
            or not math.isfinite(baseline) or not isinstance(reference, (int, float))
            or not math.isfinite(reference) or reference <= 0):
        return "0.00"
    day = datetime.fromtimestamp(reference, VN_TZ)
    decision = event.decision_time or event.signal_time
    caption = f" / {baseline:.2f} ({day:%d/%m/%Y})"
    if decision:
        caption += "\n" + _moment(decision).strftime("%d/%m %H:%M")
    return '0.00"' + caption + '"'


def _symbols(result: BacktestResult) -> list[str]:
    symbols = sorted(set(result.config.symbols) | {t.symbol for t in result.trades})
    if any(not symbol.isalnum() or not 2 <= len(symbol) <= 12 for symbol in symbols):
        raise ValueError("Mã không hợp lệ để đặt tên file.")
    return symbols


def _validate(result: BacktestResult, observations: dict[str, Any]) -> None:
    if observations.get("run_id") != result.run_id:
        raise ValueError("Log quan sát không thuộc lần chạy này (run_id khác nhau).")
    points = observations.get("points")
    statistics = observations.get("statistics")
    if not isinstance(points, list) or not isinstance(statistics, dict):
        raise ValueError("Cần points và statistics đo từ runner; xem mẫu JSON trong tài liệu.")
    symbols = _symbols(result)
    required = {"symbol", "timestamp", "kind", "price", "ema_fast", "ema_slow", "rsi", "rsi_previous",
                "rsi_previous_date", "whipsaw_count", "action", "reason", "cross_up", "cross_down"}
    seen = set()
    for point in points:
        if not isinstance(point, dict) or not required <= point.keys() or point["symbol"] not in symbols:
            raise ValueError("Mốc quan sát thiếu trường bắt buộc hoặc không thuộc mã đang test.")
        stamp = _moment(point["timestamp"])
        if not result.config.start_date <= stamp.date().isoformat() <= result.config.end_date:
            raise ValueError("Mốc quan sát nằm ngoài kỳ test.")
        key = (point["symbol"], stamp)
        if key in seen:
            raise ValueError("Mỗi mã chỉ có một mốc tổng hợp tại cùng thời điểm.")
        seen.add(key)
        if point["rsi_previous_date"] and _date(point["rsi_previous_date"]) >= stamp.date():
            raise ValueError("RSI phải so với một phiên trước mốc quan sát.")
        for field in ("price", "ema_fast", "ema_slow", "rsi", "rsi_previous", "whipsaw_count"):
            _number(point[field])
        if point["whipsaw_count"] is not None and (type(point["whipsaw_count"]) is not int or point["whipsaw_count"] < 0):
            raise ValueError("WHIPSAW tại mốc phải là số nguyên không âm hoặc null nếu thiếu.")
        for field in ("cross_up", "cross_down"):
            if type(point[field]) is not bool:
                raise ValueError("cross_up/cross_down phải là boolean từ dữ liệu quan sát.")
        if point["cross_up"] and point["cross_down"]:
            raise ValueError("Một mốc không thể vừa cắt lên vừa cắt xuống.")
    for symbol in symbols:
        counts = statistics.get(symbol)
        if not isinstance(counts, dict):
            raise ValueError(f"Thiếu thống kê quan sát cho {symbol}.")
        for name in ("cross_up", "cross_down", "whipsaw_blocks"):
            if type(counts.get(name)) is not int or counts[name] < 0:
                raise ValueError(f"Thiếu thống kê {name} đã kiểm chứng cho {symbol}.")
        for name in ("cross_up", "cross_down"):
            if counts[name] != sum(p[name] for p in points if p["symbol"] == symbol):
                raise ValueError(f"Tổng {name} không khớp các mốc {symbol}.")
    sessions = observations.get("sessions")
    if sessions is not None:
        if not isinstance(sessions, dict) or set(sessions) != set(symbols):
            raise ValueError("Danh sách phiên phải có đủ các mã đang test.")
        for symbol in symbols:
            days = sessions[symbol]
            if not isinstance(days, list) or any(not isinstance(day, str) or len(day) != 10 for day in days):
                raise ValueError("Phiên quan sát phải là danh sách ngày YYYY-MM-DD.")
            if len(days) != len(set(days)) or any(
                not result.config.start_date <= date.fromisoformat(day).isoformat() <= result.config.end_date
                for day in days
            ):
                raise ValueError("Danh sách phiên bị trùng hoặc nằm ngoài kỳ test.")
            covered = {_moment(p["timestamp"]).date().isoformat() for p in points if p["symbol"] == symbol}
            missing, extra = set(days) - covered, covered - set(days)
            if missing or extra:
                raise ValueError(f"Độ phủ {symbol} không khớp phiên có dữ liệu; thiếu: {sorted(missing)}; ngoài danh sách: {sorted(extra)}.")


def export_sample(
    result: BacktestResult, observations: dict[str, Any], directory: str | Path, *, overwrite: bool = False,
) -> list[Path]:
    """Write final workbooks only. Internal JSON/logs stay with the runner."""
    _validate(result, observations)
    root = Path(directory)
    symbols = _symbols(result)
    period = result.config.start_date.replace("-", "") + "_" + result.config.end_date.replace("-", "")
    targets = [root / f"{symbol}_BACKTEST_{period}.xlsx" for symbol in symbols]
    # Validate all destinations before creating any files.
    if not overwrite and any(path.exists() for path in targets):
        raise FileExistsError("Đã có kết quả cùng mã/kỳ test; dùng --overwrite khi muốn thay bản đó.")
    if not TEMPLATE_PATH.is_file():
        raise FileNotFoundError(f"Thiếu mẫu đã lưu: {TEMPLATE_PATH}")
    root.mkdir(parents=True, exist_ok=True)
    for symbol, target in zip(symbols, targets):
        book = load_workbook(TEMPLATE_PATH)
        sheet = book.active
        row_styles = [copy(sheet.cell(2, col)._style) for col in range(1, 31)]
        sheet.delete_rows(2, sheet.max_row)
        sheet.title = symbol
        params = result.config.rule_parameters
        buy_fast, buy_slow = params.get("buy_ema_fast", 3), params.get("buy_ema_slow", 6)
        sell_fast, sell_slow = params.get("sell_ema_fast", buy_fast), params.get("sell_ema_slow", buy_slow)
        sheet["H1"] = f"EMA{buy_fast} / EMA{buy_slow} VÀO"
        sheet["I1"] = "RSI XÉT MUA / TRƯỚC"
        sheet["M1"] = f"EMA{sell_fast} / EMA{sell_slow} BÁN CUỐI"
        sheet["N1"] = "RSI XÉT BÁN CUỐI / TRƯỚC"
        sheet["V1"] = f"SÀN GIỮ {params.get('normal_retention_pct', 72):g}%"
        trades = sorted((t for t in result.trades if t.symbol == symbol), key=lambda t: (t.opened_date, t.cycle_id))
        events = [e for e in result.events if e.symbol == symbol]
        for trade in trades:
            buys = [e for e in events if e.trade_id == trade.trade_id and e.side == "BUY"]
            sells = [e for e in events if e.trade_id == trade.trade_id and e.side == "SELL"]
            protection = [p for p in observations.get("protection", []) if p.get("trade_id") == trade.trade_id and p.get("symbol") == symbol]
            last = max(protection, key=lambda p: _moment(p["timestamp"])) if protection else {}
            level = last.get("observation") or {}
            row = [trade.cycle_id or trade.trade_id, symbol,
                   _when(buys[0].fill_time if buys and buys[0].fill_time else trade.opened_date),
                   trade.avg_entry_price, trade.entry_quantity, trade.entry_value, trade.stop_price,
                   f"{trade.entry_ema_fast:.2f}/{trade.entry_ema_slow:.2f}", trade.entry_rsi,
                   _when(sells[-1].fill_time if sells and sells[-1].fill_time and trade.closed_date else trade.closed_date),
                   trade.sessions_held, exit_detail(trade),
                   f"{trade.exit_ema_fast:.2f}/{trade.exit_ema_slow:.2f}" if trade.exit_fills else "—",
                   trade.exit_rsi if trade.exit_fills else "—", trade.mfe_before_settlement_pct,
                   _number(trade.mfe_after_settlement_pct), trade.peak_profit_pct, _number(last.get("atr_pct")),
                   _number(level.get("activation_mfe_pct")), _number(level.get("effective_trail_pct")),
                   trade.avg_entry_price*(1+level["peak_profit_pct"]/100) if "peak_profit_pct" in level else "—",
                   "CHƯA BẬT" if level.get("state") == "WAIT" else "—",
                   "CHƯA BẬT" if level.get("state") == "WAIT" else _number(level.get("trigger_price")),
                   _number(params.get("normal_arm_pct")), "ĐÃ ĐẠT" if trade.normal_arm_time else "CHƯA ĐẠT",
                   _number(params.get("normal_giveback_pct")), trade.fees+trade.tax, trade.net_pnl, trade.pnl_pct,
                   {"WIN": "THẮNG", "LOSS": "LỖ", "OPEN": "CÒN MỞ"}[trade.outcome]]
            sheet.append(row)
            if last:
                sheet.cell(sheet.max_row, 18).comment = Comment("Tính tại " + _moment(last["timestamp"]).strftime("%d/%m/%Y %H:%M"), "Backtest")
        if not trades:
            row = ["—"]*30
            row[1], row[4], row[5], row[11], row[26], row[27], row[29] = symbol, 0, 0, "KHÔNG MUA", 0, 0, "KHÔNG MUA"
            sheet.append(row)
        table_end = sheet.max_row
        for row in range(2, table_end+1):
            for col in range(1, 31):
                cell = sheet.cell(row, col)
                cell._style = copy(row_styles[col-1])
                if col in (3, 10) and isinstance(cell.value, (date, datetime)):
                    cell.number_format = "dd/mm/yyyy hh:mm" if isinstance(cell.value, datetime) else "dd/mm/yyyy"
        for row, trade in enumerate(trades, 2):
            buys = [e for e in events if e.trade_id == trade.trade_id and e.side == "BUY"]
            sells = [e for e in events if e.trade_id == trade.trade_id and e.side == "SELL"]
            for col, event in ((9, buys[0] if buys else None), (14, sells[-1] if sells else None)):
                if event:
                    cell = sheet.cell(row, col)
                    cell.number_format = _rsi_format(event)
                    cell.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
            sheet.row_dimensions[row].height = max(sheet.row_dimensions[row].height or 15, 42)
        for col in ("I", "N"):
            sheet.column_dimensions[col].width = 31
        for col in (9, 13, 14):
            sheet.cell(1, col).alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        sheet.row_dimensions[1].height = max(sheet.row_dimensions[1].height or 15, 36)
        sheet.auto_filter.ref = f"A1:AD{table_end}"
        counts = observations["statistics"][symbol]
        info = [
            ("Kỳ test", f"{date.fromisoformat(result.config.start_date):%d/%m/%Y}–{date.fromisoformat(result.config.end_date):%d/%m/%Y}"),
            ("Nguồn test", observations.get("source", "Kết quả đã chạy")),
            ("Vốn test", observations.get("capital_note", f"{result.initial_capital:,.0f} đ (toàn danh mục)")),
            ("Lệnh mua/bán", f"{sum(e.side == 'BUY' for e in events)} mua / {sum(e.side == 'SELL' for e in events)} bán"),
            ("EMA lên/xuống", f"{counts['cross_up']} lần lên / {counts['cross_down']} lần xuống"),
            ("WP chặn mua", f"{counts['whipsaw_blocks']} lần"),
        ]
        info_start = table_end+2
        for offset, pair in enumerate([("INFO", "KẾT QUẢ"), *info]):
            for col, value in enumerate(pair, 1):
                cell = sheet.cell(info_start+offset, col, value)
                cell.font = Font(name="Calibri", size=11, bold=offset == 0)
                cell.alignment = Alignment(horizontal="left", vertical="center")
        point_start = info_start+len(info)+2
        point_headers = list(POINT_HEADERS)
        point_headers[4:6] = [f"EMA{buy_fast}", f"EMA{buy_slow}"]
        for col, value in enumerate(point_headers, 1):
            cell = sheet.cell(point_start, col, value)
            cell._style = copy(sheet.cell(1, col)._style)
            cell.alignment = Alignment(horizontal="left", vertical="center")
        points = sorted((p for p in observations["points"] if p["symbol"] == symbol), key=lambda p: _moment(p["timestamp"]))
        for index, point in enumerate(points, point_start+1):
            stamp = _moment(point["timestamp"])
            values = [stamp.date(), stamp.time(), point["kind"], _number(point["price"]),
                      _number(point["ema_fast"]), _number(point["ema_slow"]), _number(point["rsi"]),
                      _number(point["rsi_previous"]), _date(point["rsi_previous_date"]),
                      _number(point["whipsaw_count"]), point["action"], point["reason"]]
            for col, value in enumerate(values, 1):
                cell = sheet.cell(index, col, value)
                cell.font = Font(name="Calibri", size=11)
                cell.alignment = Alignment(horizontal="left" if col in (3, 11, 12) else "right")
                cell.number_format = "dd/mm/yyyy" if col in (1, 9) else "hh:mm" if col == 2 else "0.0000" if col in (5, 6) else "0.00" if col in (4, 7, 8) else "0"
        sheet.freeze_panes = "C2"
        sheet.print_area = f"A1:AD{sheet.max_row}"
        book.properties.title = f"{symbol} · BACKTEST · {result.config.start_date}–{result.config.end_date}"
        book.properties.subject = str(observations.get("source", ""))
        book.properties.description = "Mẫu CTS: một file/mã, một sheet; bảng lệnh, INFO ngắn và mốc thực tế."
        # Atomically replace one final filename. No suffixes or copies accumulate.
        descriptor, temporary = tempfile.mkstemp(prefix=".backtest-", suffix=".xlsx", dir=root)
        os.close(descriptor)
        try:
            book.save(temporary)
            book.close()
            os.replace(temporary, target)
        finally:
            book.close()
            if os.path.exists(temporary):
                os.unlink(temporary)
    return targets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--observations", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args(argv)
    raw = json.loads(args.result.read_text(encoding="utf-8-sig"))
    result = BacktestResult.from_dict(raw)
    observations = json.loads(args.observations.read_text(encoding="utf-8-sig"))
    for path in export_sample(result, observations, args.output_dir, overwrite=args.overwrite):
        print(path.resolve())
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
