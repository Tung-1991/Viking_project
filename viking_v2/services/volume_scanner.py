from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo

from .. import config
from ..trading.validation import timestamp_value


VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
VN100_AS_OF = "2026-09-22"
VN100_SOURCE = (
    "https://staticfile.hsx.vn/Uploads/UploadDocuments/2487402/"
    "Form_Factsheet_MCIndices_VN_T08.2026.pdf"
)
VN100_ORDER_SOURCE = "https://vn.tradingview.com/symbols/HOSE-VN100/components/"

# Current VN100 members ordered by market capitalization.  The order is data,
# not strategy: the popup simply takes the first N symbols requested by the
# operator.  Refresh this tuple and VN100_AS_OF after an index rebalance.
VN100_SYMBOLS_BY_MARKET_CAP: tuple[str, ...] = (
    "VIC", "VHM", "VCB", "BID", "CTG", "TCB", "VPB", "GAS", "MBB", "MCH",
    "HPG", "BSR", "VPL", "STB", "HDB", "LPB", "ACB", "GVR", "VNM", "FPT",
    "VJC", "MWG", "MSN", "TCX", "SSB", "VCK", "SSI", "SHB", "SAB", "VRE",
    "BVH", "VIB", "MSB", "PLX", "VPX", "BCM", "GEE", "TPB", "POW", "HCM",
    "GMD", "VIX", "OCB", "GEX", "NVL", "EIB", "REE", "NAB", "KBC", "FRT",
    "VCI", "VND", "VPI", "SBT", "PNJ", "PVD", "VGC", "DCM", "KDH", "HAG",
    "SJS", "DPM", "KDC", "DXG", "SIP", "PVT", "BMP", "TCH", "NLG", "BAF",
    "PDR", "TAL", "VHC", "BWE", "VCG", "DGW", "VTP", "DSE", "CTR", "EVF",
    "CII", "DIG", "PC1", "HSG", "FTS", "PHR", "BSI", "DBC", "CTD", "HDG",
    "KOS", "NT2", "CTS", "HHV", "CMG", "NKG", "VSC", "PAN", "HT1", "ANV",
)


@dataclass(frozen=True, slots=True)
class VolumeScanOptions:
    scan_count: int = 100
    result_count: int = 20
    sessions: int = 5
    threshold_pct: float = 20.0
    direction: str = "CẢ HAI"

    def validate(self) -> "VolumeScanOptions":
        if not 1 <= int(self.scan_count) <= len(VN100_SYMBOLS_BY_MARKET_CAP):
            raise ValueError("Số mã quét phải từ 1 đến 100.")
        if not 1 <= int(self.result_count) <= int(self.scan_count):
            raise ValueError("Số mã lấy phải từ 1 đến số mã quét.")
        if int(self.sessions) not in {5, 10}:
            raise ValueError("Chu kỳ chỉ hỗ trợ 5 hoặc 10 phiên.")
        if float(self.threshold_pct) <= 0:
            raise ValueError("Ngưỡng phải lớn hơn 0%.")
        if str(self.direction).upper() not in {"TĂNG", "GIẢM", "CẢ HAI"}:
            raise ValueError("Hướng lọc không hợp lệ.")
        return self


@dataclass(frozen=True, slots=True)
class VolumeScanRow:
    symbol: str
    previous_average: float
    recent_average: float
    change_pct: float
    status: str


@dataclass(frozen=True, slots=True)
class VolumeScanSummary:
    scanned: int
    matched: int
    returned: int
    insufficient: int
    zero_base: int
    api_errors: int


@dataclass(frozen=True, slots=True)
class VolumeScanResult:
    rows: tuple[VolumeScanRow, ...]
    summary: VolumeScanSummary


@dataclass(frozen=True, slots=True)
class WatchlistSheet:
    symbols: tuple[str, ...]
    priority_symbols: tuple[str, ...]
    symbol_exchanges: dict[str, str]


def evaluate_volume_change(
    symbol: str,
    bars: Iterable[dict[str, Any]],
    sessions: int,
) -> tuple[VolumeScanRow | None, str]:
    """Compare two adjacent blocks of completed daily volume bars."""
    sessions = int(sessions)
    if sessions < 1:
        raise ValueError("Chu kỳ phải có ít nhất một phiên.")

    closed = sorted(
        (dict(row) for row in bars if isinstance(row, dict) and bool(row.get("closed", False))),
        key=lambda row: timestamp_value(row.get("time")),
    )
    required = sessions * 2
    if len(closed) < required:
        return None, "INSUFFICIENT_DATA"

    volumes: list[float] = []
    for row in closed[-required:]:
        try:
            volume = float(row.get("volume"))
        except (TypeError, ValueError):
            return None, "INSUFFICIENT_DATA"
        if not math.isfinite(volume) or volume < 0:
            return None, "INSUFFICIENT_DATA"
        volumes.append(volume)

    previous_average = sum(volumes[:sessions]) / sessions
    recent_average = sum(volumes[sessions:]) / sessions
    if previous_average == 0:
        return None, "ZERO_BASE"
    # Normalize harmless binary floating-point noise so an exact business
    # boundary such as +20% or -20% remains inclusive.
    change_pct = round((recent_average / previous_average - 1.0) * 100.0, 10)
    return (
        VolumeScanRow(
            symbol=str(symbol or "").strip().upper(),
            previous_average=previous_average,
            recent_average=recent_average,
            change_pct=change_pct,
            status="TĂNG" if change_pct >= 0 else "GIẢM",
        ),
        "",
    )


def _matches(row: VolumeScanRow, direction: str, threshold_pct: float) -> bool:
    direction = str(direction).upper()
    threshold = float(threshold_pct)
    if direction == "TĂNG":
        return row.change_pct >= threshold
    if direction == "GIẢM":
        return row.change_pct <= -threshold
    return abs(row.change_pct) >= threshold


def _sort_rows(rows: list[VolumeScanRow], direction: str) -> list[VolumeScanRow]:
    direction = str(direction).upper()
    if direction == "TĂNG":
        return sorted(rows, key=lambda row: (-row.change_pct, row.symbol))
    if direction == "GIẢM":
        return sorted(rows, key=lambda row: (row.change_pct, row.symbol))
    return sorted(rows, key=lambda row: (-abs(row.change_pct), row.symbol))


class VolumeScanner:
    """On-demand VN100 volume scanner; it owns no trading or watchlist state."""

    def __init__(
        self,
        bars_loader: Callable[..., list[dict[str, Any]]],
        *,
        api_health: Callable[[], dict[str, Any]] | None = None,
    ):
        self.bars_loader = bars_loader
        self.api_health = api_health

    def _last_request_failed(self) -> bool:
        if self.api_health is None:
            return False
        try:
            status = self.api_health().get("last_status")
        except Exception:
            return False
        return isinstance(status, (int, float)) and not 200 <= int(status) < 300

    def scan(
        self,
        options: VolumeScanOptions,
        *,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> VolumeScanResult:
        options.validate()
        symbols = VN100_SYMBOLS_BY_MARKET_CAP[: int(options.scan_count)]
        matched: list[VolumeScanRow] = []
        insufficient = zero_base = api_errors = 0

        for index, symbol in enumerate(symbols, start=1):
            try:
                bars = self.bars_loader(symbol, count=40, exchange="HOSE")
            except Exception:
                bars = []
                api_errors += 1
            else:
                if not bars and self._last_request_failed():
                    api_errors += 1
                else:
                    row, reason = evaluate_volume_change(symbol, bars, options.sessions)
                    if reason == "INSUFFICIENT_DATA":
                        insufficient += 1
                    elif reason == "ZERO_BASE":
                        zero_base += 1
                    elif row is not None and _matches(row, options.direction, options.threshold_pct):
                        matched.append(row)
            if progress:
                progress(index, len(symbols), symbol)

        ordered = _sort_rows(matched, options.direction)
        rows = tuple(ordered[: int(options.result_count)])
        return VolumeScanResult(
            rows=rows,
            summary=VolumeScanSummary(
                scanned=len(symbols),
                matched=len(matched),
                returned=len(rows),
                insufficient=insufficient,
                zero_base=zero_base,
                api_errors=api_errors,
            ),
        )


def _new_export_sheet(title):
    try:
        from openpyxl import Workbook
    except ImportError as exc:  # pragma: no cover - dependency ships with Viking
        raise RuntimeError("Thiếu thư viện openpyxl để xuất Excel.") from exc
    book = Workbook()
    sheet = book.active
    sheet.title = title
    return book, sheet


def _save_export_sheet(book, path, widths):
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    sheet = book.active
    header_fill = PatternFill("solid", fgColor="1F4E78")
    for cell in sheet[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    try:
        book.save(path)
    finally:
        book.close()


def export_watchlist_results(path, headers, rows, number_formats):
    """Save the displayed results in order, keeping prices and changes numeric."""
    book, sheet = _new_export_sheet("VN100")
    sheet.append(headers)
    widths = [len(header) for header in headers]
    for values in rows:
        sheet.append(values)
        for index, value in enumerate(values, start=1):
            if value is None:
                continue
            fmt = number_formats.get(index)
            if fmt:
                sheet.cell(sheet.max_row, index).number_format = fmt
            widths[index - 1] = max(widths[index - 1], len(str(value)) if not fmt else 11)
    target = Path(path)
    with NamedTemporaryFile(dir=target.parent, prefix=".viking-vn100-", suffix=".xlsx", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        _save_export_sheet(book, temporary, [min(32, width + 3) for width in widths])
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def export_volume_scan(
    rows: Iterable[VolumeScanRow],
    *,
    output_dir: str | Path | None = None,
    now: datetime | None = None,
) -> Path:
    values = list(rows)
    if not values:
        raise ValueError("Không có kết quả để xuất Excel.")
    book, sheet = _new_export_sheet("VOLUME")

    root = Path(output_dir or (config.RUNTIME_ROOT / "exports"))
    root.mkdir(parents=True, exist_ok=True)
    timestamp = now or datetime.now(VN_TZ)
    stem = f"vn100_volume_{timestamp:%Y%m%d_%H%M%S}"
    path = root / f"{stem}.xlsx"
    suffix = 2
    while path.exists():
        path = root / f"{stem}_{suffix}.xlsx"
        suffix += 1

    headers = ("MÃ CK", "TB KỲ TRƯỚC", "TB KỲ GẦN NHẤT", "% THAY ĐỔI", "TRẠNG THÁI")
    sheet.append(headers)
    for row in values:
        sheet.append((
            row.symbol,
            row.previous_average,
            row.recent_average,
            row.change_pct / 100.0,
            row.status,
        ))

    for row_index in range(2, sheet.max_row + 1):
        sheet.cell(row_index, 2).number_format = "#,##0"
        sheet.cell(row_index, 3).number_format = "#,##0"
        sheet.cell(row_index, 4).number_format = "0.00%;[Red]-0.00%"
    _save_export_sheet(book, path, (12, 20, 22, 18, 16))
    return path


def export_watchlist(
    symbols: Iterable[str],
    *,
    priority_symbols: Iterable[str] = (),
    symbol_exchanges: dict[str, str] | None = None,
    output_dir: str | Path | None = None,
    now: datetime | None = None,
) -> Path:
    values = list(dict.fromkeys(
        str(symbol or "").strip().upper()
        for symbol in symbols
        if str(symbol or "").strip()
    ))
    if not values:
        raise ValueError("Watchlist không có mã để xuất Excel.")
    book, sheet = _new_export_sheet("WATCHLIST")

    priority = {
        str(symbol or "").strip().upper()
        for symbol in priority_symbols
        if str(symbol or "").strip()
    }
    exchanges = {
        str(symbol or "").strip().upper(): str(exchange or "").strip().upper()
        for symbol, exchange in (symbol_exchanges or {}).items()
    }
    root = Path(output_dir or (config.RUNTIME_ROOT / "exports"))
    root.mkdir(parents=True, exist_ok=True)
    timestamp = now or datetime.now(VN_TZ)
    stem = f"watchlist_{timestamp:%Y%m%d_%H%M%S}"
    path = root / f"{stem}.xlsx"
    suffix = 2
    while path.exists():
        path = root / f"{stem}_{suffix}.xlsx"
        suffix += 1

    sheet.append(("THỨ TỰ", "MÃ CK", "SÀN", "PRIORITY"))
    for index, symbol in enumerate(values, start=1):
        sheet.append((index, symbol, exchanges.get(symbol, ""), "CÓ" if symbol in priority else ""))
    _save_export_sheet(book, path, (12, 16, 14, 14))
    return path


def import_watchlist(path: str | Path) -> WatchlistSheet:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - dependency ships with Viking
        raise RuntimeError("Thiếu thư viện openpyxl để nhập Excel.") from exc

    source = Path(path)
    if not source.is_file():
        raise ValueError("Không tìm thấy file watchlist.")
    book = load_workbook(source, read_only=True, data_only=True)
    try:
        sheet = book["WATCHLIST"] if "WATCHLIST" in book.sheetnames else book.active
        headers = {
            str(cell.value or "").strip().upper(): index
            for index, cell in enumerate(sheet[1], start=1)
        }
        symbol_column = headers.get("MÃ CK") or headers.get("SYMBOL")
        if symbol_column is None:
            raise ValueError("File Excel thiếu cột MÃ CK.")
        exchange_column = headers.get("SÀN") or headers.get("EXCHANGE")
        priority_column = headers.get("PRIORITY")
        symbols: list[str] = []
        priority: list[str] = []
        exchanges: dict[str, str] = {}
        for row_index in range(2, sheet.max_row + 1):
            symbol = str(sheet.cell(row_index, symbol_column).value or "").strip().upper()
            if not symbol:
                continue
            if not re.fullmatch(r"[A-Z][A-Z0-9]{2,11}", symbol):
                raise ValueError(f"Mã CK không hợp lệ ở dòng {row_index}: {symbol}")
            if symbol not in symbols:
                symbols.append(symbol)
            if exchange_column is not None:
                exchange = str(sheet.cell(row_index, exchange_column).value or "").strip().upper()
                aliases = {"HSX": "HOSE", "STO": "HOSE", "STX": "HNX", "UPX": "UPCOM"}
                exchange = aliases.get(exchange, exchange)
                if exchange in {"HOSE", "HNX", "UPCOM"}:
                    exchanges[symbol] = exchange
            if priority_column is not None:
                flag = str(sheet.cell(row_index, priority_column).value or "").strip().upper()
                if flag in {"CÓ", "CO", "YES", "TRUE", "1", "X", "PRIORITY"} and symbol not in priority:
                    priority.append(symbol)
        if not symbols:
            raise ValueError("File Excel không có mã CK.")
        return WatchlistSheet(tuple(symbols), tuple(priority), exchanges)
    finally:
        book.close()
