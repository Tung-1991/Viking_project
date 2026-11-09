"""Account-scoped DNSE statement costs, separate from trading/fill ledgers.

Only costs and observations of already identified orders are persisted here.
Statement imports never create orders, positions, fills or trading permissions.
"""
from __future__ import annotations

from collections import Counter
import csv
from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import unicodedata

from ..storage import AtomicJSONStore


def file_signature(path):
    try:
        stat = Path(path).stat()
        return stat.st_mtime_ns, stat.st_size
    except FileNotFoundError:
        return None


def _header(value):
    value = unicodedata.normalize("NFD", str(value or "").lower().replace("đ", "d"))
    return re.sub(r"[^a-z0-9]", "", "".join(char for char in value if not unicodedata.combining(char)))


ALIASES = {
    "account": ("account", "accountno", "taikhoan", "sotaikhoan"),
    "date": ("date", "transdate", "ngaygd", "ngaygiaodich", "ngay"),
    "symbol": ("symbol", "ma", "mack", "matienmat", "macophieu"),
    "side": ("side", "lenh", "giaodich", "muaban", "chieulenh"),
    "quantity": ("quantity", "fillquantity", "filledquantity", "khoiluong", "klkhop", "khoiluongkhop"),
    "price": ("price", "averageprice", "fillpricevnd", "giakhop", "giakhopbq"),
    "dnse_fee": ("dnsefee", "phidnse", "phimoigioi"),
    "exchange_fee": ("exchangefee", "phitraso", "phiso", "phitrasogd"),
    "tax": ("tax", "thue"),
    "order_id": ("orderid", "brokerorderid", "idlenh", "malenh", "solenh"),
}


def _number(value, field, *, integer=False):
    text = str(value if value is not None else "").strip().replace("đ", "").replace("₫", "").replace(" ", "")
    if not text:
        raise ValueError(f"Thiếu {field}; số 0 phải được ghi rõ")
    if re.fullmatch(r"\d{1,3}(,\d{3})+", text):
        text = text.replace(",", "")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", text):
        text = text.replace(".", "")
    elif "," in text and "." not in text:
        text = text.replace(",", ".")
    try:
        number = Decimal(text)
        if not number.is_finite() or number < 0 or integer and number != number.to_integral_value():
            raise ValueError
        return int(number) if integer else float(number)
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field} không hợp lệ: {value}") from None


def normalize_statement(rows, account, source):
    result, counts = [], Counter()
    explicit = {}
    for index, raw in enumerate(rows, 2):
        if index > 50001:
            raise ValueError('Sao kê quá 50.000 dòng; chọn khoảng ngày ngắn hơn')
        values = {_header(key): value for key, value in raw.items() if key is not None}
        row = {name: next((values[key] for key in aliases if key in values), "") for name, aliases in ALIASES.items()}
        if not any(str(value or "").strip() for value in row.values()):
            continue
        try:
            if row["account"] and str(row["account"]).strip() != account:
                raise ValueError("Tài khoản sao kê khác tài khoản đang xem")
            day = None
            for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y"):
                try:
                    day = datetime.strptime(str(row["date"]).strip()[:10], pattern).date().isoformat()
                    break
                except ValueError:
                    pass
            if day is None:
                raise ValueError("Ngày GD không hợp lệ")
            symbol = str(row["symbol"]).strip().upper()
            if not re.fullmatch(r"[A-Z0-9]{1,12}", symbol):
                raise ValueError("Mã CK không hợp lệ")
            side = {"M": "BUY", "MUA": "BUY", "NB": "BUY", "B": "SELL", "BAN": "SELL", "NS": "SELL"}.get(
                _header(row["side"]).upper(), str(row["side"]).strip().upper())
            if side not in {"BUY", "SELL"}:
                raise ValueError("Chiều lệnh cần M/MUA/BUY hoặc B/BÁN/SELL")
            quantity = str(row["quantity"] or "").split("/", 1)[0]
            quantity = _number(quantity, "KL khớp", integer=True)
            if not quantity:
                continue  # Cancelled/unfilled rows carry no executed costs.
            price = _number(row["price"], "giá khớp")
            if 0 < price < 1000:
                price *= 1000  # Entrade displays 72.90, internal accounting is VND.
            if price <= 0:
                raise ValueError("Giá khớp phải lớn hơn 0")
            identity = str(row["order_id"] or "").strip()
            if identity and not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", identity):
                raise ValueError("Order ID không hợp lệ")
            prefixed = re.fullmatch(r'(\d{8})_(.+)', identity)
            if prefixed:
                if prefixed[1] != day.replace('-', ''):
                    raise ValueError('Ngày trong Order ID khác Ngày GD')
                identity = prefixed[2]
            normalized = dict(date=day, symbol=symbol, side=side, quantity=quantity, price=price,
                              order_id=identity, dnse_fee=_number(row["dnse_fee"], "phí DNSE"),
                              exchange_fee=_number(row["exchange_fee"], "phí Sở"), tax=_number(row["tax"], "thuế"))
            if side == "BUY" and normalized['tax']:
                raise ValueError("Lệnh BUY có thuế khác 0, cần kiểm tra cột sao kê")
            business = tuple(normalized[key] for key in ("date", "symbol", "side", "quantity", "price", "order_id"))
            if identity:
                order_key = day, symbol, side, identity
                if order_key in explicit:
                    if explicit[order_key] != normalized:
                        raise ValueError('Cùng Order ID có nhiều KL/giá/phí khác nhau; cần bản tổng theo lệnh')
                    continue
                explicit[order_key] = normalized
            ordinal = counts[business]
            counts[business] += 1
            key = sha256(json.dumps([account, business, ordinal], ensure_ascii=False).encode()).hexdigest()
            result.append({**normalized, "key": key, "source": source})
        except ValueError as exc:
            raise ValueError(f"Dòng {index}: {exc}") from exc
    if not result:
        raise ValueError("Sao kê không có lệnh đã khớp với đủ phí DNSE, phí Sở và thuế")
    return result


def read_statement(path, account):
    path = Path(path)
    if path.stat().st_size > 20_000_000:
        raise ValueError("Sao kê quá 20 MB; chọn khoảng ngày ngắn hơn")
    if path.suffix.lower() == ".xlsx":
        from openpyxl import load_workbook
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            sheet = book.active
            data = []
            for row in sheet.values:
                data.append(row)
                if len(data) > 50030:
                    raise ValueError('Sao kê quá 50.000 dòng; chọn khoảng ngày ngắn hơn')
            header = next((index for index, row in enumerate(data[:30]) if any(_header(cell) in ALIASES['date'] for cell in row)
                           and any(_header(cell) in ALIASES['dnse_fee'] for cell in row)), None)
            if header is None:
                raise ValueError("Không tìm thấy cột Ngày GD và Phí DNSE trong sheet đầu")
            rows = [dict(zip(data[header], row)) for row in data[header + 1:] if any(cell is not None for cell in row)]
        finally:
            book.close()
    else:
        raw = path.read_text(encoding="utf-8-sig")
        try:
            dialect = csv.Sniffer().sniff(raw[:8192], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        rows = list(csv.DictReader(io.StringIO(raw), dialect=dialect))
    return normalize_statement(rows, account, path.name)


class StatementFeeStore:
    def __init__(self, path, account):
        self.path, self.account = Path(path), str(account)
        self.store = AtomicJSONStore(self.path)
        self._lock = self.store._lock
        self._signature, self._data = object(), None
        self._projection_key, self._projection = None, None

    def read(self):
        with self._lock:
            signature = file_signature(self.path)
            if signature == self._signature:
                return self._data
            if signature is None:
                data = dict(version=1, account=self.account, rows={}, observations={})
            else:
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8-sig"))
                    if (data.get('version') != 1 or data.get('account') != self.account
                            or not isinstance(data.get('rows'), dict) or not isinstance(data.get('observations'), dict)):
                        raise ValueError
                except (ValueError, AttributeError, TypeError):
                    raise ValueError("Sổ phí sao kê lỗi hoặc sai tài khoản; giữ nguyên file để đối soát") from None
            self._signature, self._data = signature, data
            return data

    def _save(self, data):
        self.store.write(data)
        self._signature, self._data = file_signature(self.path), data
        self._projection_key = None

    def import_rows(self, rows):
        with self._lock:
            data = self.read()
            updated = {**data, 'rows': dict(data['rows'])}
            changed = 0
            for row in rows:
                if updated['rows'].get(row['key']) != row:
                    updated['rows'][row['key']] = row
                    changed += 1
            if changed:
                self._save(updated)
            return changed

    def reconcile(self, descriptors):
        """Whole-order match; identical duplicates require the same multiplicity/costs."""
        with self._lock:
            data = self.read()
            key = repr((self._signature, descriptors))
            if key == self._projection_key:
                return self._projection
            rows = list(data['rows'].values())
            observations = dict(data['observations'])
            matched, blocked, ambiguous = set(), set(), 0
            buckets = {}
            for row in rows:
                business = tuple(row[field] for field in ('date', 'symbol', 'side', 'quantity', 'price'))
                buckets.setdefault(business, []).append(row)
            for (day, symbol, side, quantity, price), statements in buckets.items():
                candidates = [order for order in descriptors if order['date'] == day and order['symbol'] == symbol
                              and order['side'] == side and order['filled'] == quantity
                              and (not order['price'] or abs(order['price'] - price) < .02)]
                assigned = []
                for row in statements:
                    if not row['order_id']:
                        continue
                    exact = [order for order in candidates if row['order_id'] in {order['order_id'], day.replace('-', '') + '_' + order['order_id']}]
                    if len(exact) == 1:
                        assigned.append((row, exact[0]))
                        candidates.remove(exact[0])
                unspecified = [row for row in statements if not row['order_id']]
                signatures = {(row['dnse_fee'], row['exchange_fee'], row['tax']) for row in unspecified}
                if unspecified and len(unspecified) == len(candidates) and len(signatures) == 1:
                    assigned += list(zip(sorted(unspecified, key=lambda row: row['key']), sorted(candidates, key=lambda order: order['key'])))
                elif unspecified and candidates:
                    ambiguous += len(unspecified)
                    blocked.update(row['key'] for row in unspecified)
                if len(signatures) > 1:
                    blocked.update(row['key'] for row in unspecified)
                for row, order in assigned:
                    # Statement confirms an existing order; this is not a fill event.
                    previous = observations.get(order['key'], {}).get('row', {})
                    observation = dict(id=day.replace('-', '') + '_' + order['order_id'], accountNo=self.account,
                        symbol=symbol, side=side, quantity=order['quantity'], fillQuantity=quantity, averagePrice=price,
                        price_unit='VND', transDate=day, createdAt=order['created_at'], orderStatus=order['status'],
                        loanPackageId=order['package'] or previous.get('loanPackageId', ''), fee=row['dnse_fee'] + row['exchange_fee'],
                        exchangeFee=row['exchange_fee'], tax=row['tax'], fee_known=True, tax_known=True,
                        cost_source='DNSE_STATEMENT', statement_source=row['source'], _projection_source='SAO KÊ DNSE')
                    observations[order['key']] = dict(statement_key=row['key'], row=observation)
                    matched.add(row['key'])
            # Retain verified bindings when old journals rotate, update their cost revisions.
            for key, item in list(observations.items()):
                if item['statement_key'] in blocked:
                    observations.pop(key)
                    continue
                row = data['rows'].get(item['statement_key'])
                if row is None:
                    continue
                matched.add(row['key'])
                old = item['row']
                observations[key] = {**item, 'row': {**old, 'fee': row['dnse_fee'] + row['exchange_fee'],
                    'exchangeFee': row['exchange_fee'], 'tax': row['tax'], 'statement_source': row['source']}}
            if observations != data['observations']:
                self._save({**data, 'observations': observations})
            result = dict(rows=[item['row'] for item in observations.values()], matched=len(matched),
                          total=len(rows), unmatched=len(rows) - len(matched), ambiguous=ambiguous)
            self._projection_key, self._projection = repr((self._signature, descriptors)), result
            return result
