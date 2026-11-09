"""Read one symbol's live DNSE position fields; GET only, no account-state writes."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from math import isfinite
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from viking_v2.connections.dnse.client import DNSEClient, _unwrap
from viking_v2.trading.market import VN_TZ


POSITION_FIELDS = (
    "symbol", "instrumentId", "accountNo", "accountId", "loanPackageId", "id",
    "openQuantity", "tradeQuantity", "sellableQuantity", "settleDate",
)


class PositionReadOnlyClient(DNSEClient):
    def _request(self, method, path, **kwargs):
        if (method.upper() != "GET" or path != f"/accounts/{self.account_no}/positions"
                or kwargs.get("require_token") or kwargs.get("payload") is not None):
            raise RuntimeError("POSITION_PROBE_GET_ONLY")
        return super()._request(method, path, **kwargs)


def _quantity_total(rows, field):
    if not rows:
        return None
    total = 0
    for row in rows:
        value = row.get(field)
        if value is None or isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (ValueError, TypeError, OverflowError):
            return None
        if not isfinite(number) or number < 0 or not number.is_integer():
            return None
        total += int(number)
    return total


def inspect_position(client, symbol):
    """Print only original whitelisted fields; missing quantities stay unknown."""
    endpoint = f"/accounts/{client.account_no}/positions"
    report = dict(read_only=True, account=client.account_no, symbol=symbol,
                  endpoint=endpoint, requested_at=datetime.now(VN_TZ).isoformat())
    if not client.configured():
        return {**report, "result": "NO_API_CREDENTIALS", "http_status": None}, 1
    ok, data, status, _message = client._request(
        "GET", endpoint, params={"marketType": "STOCK", "pageSize": 1000}, timeout=12,
    )
    report.update(http_status=status, received_at=datetime.now(VN_TZ).isoformat())
    if not ok:
        result = {401: "UNAUTHORIZED", 403: "FORBIDDEN", 404: "ACCOUNT_NOT_FOUND"}.get(status, "API_REQUEST_FAILED")
        return {**report, "result": result}, 1
    body = _unwrap(data)
    rows = body.get("positions") if isinstance(body, dict) else body
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        return {**report, "result": "INVALID_POSITIONS_RESPONSE"}, 1
    if isinstance(body, dict):
        try:
            if int(body.get("total", len(rows))) > len(rows):
                return {**report, "result": "INCOMPLETE_POSITIONS_RESPONSE"}, 1
        except (ValueError, TypeError, OverflowError):
            return {**report, "result": "INVALID_POSITIONS_RESPONSE"}, 1
    matches = [row for row in rows
               if str(row.get("symbol", row.get("instrumentId", ""))).strip().upper() == symbol]
    report.update(
        result="OK" if matches else "SYMBOL_NOT_FOUND",
        matched_rows=len(matches),
        payload=[{key: row[key] for key in POSITION_FIELDS if key in row} for row in matches],
        openQuantity_total=_quantity_total(matches, "openQuantity"),
        tradeQuantity_total=_quantity_total(matches, "tradeQuantity"),
    )
    # Several loan packages are shown separately above; total is never a guess.
    return report, 0 if matches else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True, help="Exact DNSE account number; no workspace switching.")
    parser.add_argument("--symbol", default="MSN")
    args = parser.parse_args(argv)
    account, symbol = args.account.strip(), args.symbol.strip().upper()
    if not re.fullmatch(r"[0-9]{1,20}", account) or not re.fullmatch(r"[A-Z0-9]{1,12}", symbol):
        parser.error("Invalid account number or symbol")
    client = PositionReadOnlyClient(account_no=account)
    try:
        report, code = inspect_position(client, symbol)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return code
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
