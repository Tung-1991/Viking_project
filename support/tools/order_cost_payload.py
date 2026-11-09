"""Read DNSE historical order/executions cost fields; GET only, no state writes.

Can also be copied into support/tools of an older checkout for VPS diagnosis.
Prints only whitelisted financial fields, never keys, signatures or tokens.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from viking_v2.connections.dnse.client import DNSEClient


FIELDS = ("id", "orderId", "accountNo", "symbol", "side", "loanPackageId", "marketType",
          "transDate", "createdDate", "modifiedDate", "orderStatus", "quantity", "fillQuantity",
          "filledQuantity", "averagePrice", "fee", "totalFee", "feeRate", "exchangeFee",
          "exchangeFeeRate", "tax", "taxRate", "price_unit")


class CostReadOnlyClient(DNSEClient):
    def _request(self, method, path, **kwargs):
        prefix = f"/accounts/{self.account_no}"
        allowed = path == prefix + "/orders/history" or bool(re.fullmatch(re.escape(prefix) + r"/executions/[A-Za-z0-9_-]+", path))
        if method.upper() != "GET" or not allowed or kwargs.get("require_token") or kwargs.get("payload") is not None:
            raise RuntimeError("COST_PROBE_GET_ONLY")
        return super()._request(method, path, **kwargs)


def whitelist(row):
    return {key: row[key] for key in FIELDS if key in row}


def inspect_costs(client, start, end, symbol=""):
    report = dict(read_only=True, account=client.account_no, start=start, end=end,
                  requested_at=datetime.now().astimezone().isoformat(), orders=[])
    if not client.configured():
        return {**report, "result": "NO_API_CREDENTIALS"}, 1
    try:
        rows = client.get_order_history(start, end)
    except Exception as exc:
        return {**report, "result": "HISTORY_UNAVAILABLE", "http_status": getattr(exc, "status", 0)}, 1
    report["result"] = "OK"
    for row in rows:
        if symbol and str(row.get("symbol", "")).upper() != symbol:
            continue
        item = dict(history=whitelist(row))
        report["orders"].append(item)
        if float(row.get("fillQuantity", row.get("filledQuantity", 0)) or 0) <= 0:
            continue
        identity = str(row.get("orderId") or row.get("id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", identity):
            item["result"] = "INVALID_ORDER_ID"
            continue
        ok, payload, status, _message = client._request(
            "GET", f"/accounts/{client.account_no}/executions/{identity}",
            params={"marketType": "STOCK", "orderCategory": "NORMAL"}, timeout=8,
        )
        item.update(http_status=status)
        if not ok:
            item["result"] = "EXECUTIONS_UNAVAILABLE"
            report["result"] = "PARTIAL"
            if status in {0, 401, 403, 429}:
                break
            continue
        body = payload.get("data", payload) if isinstance(payload, dict) else payload
        item["execution"] = whitelist(body) if isinstance(body, dict) else None
        reports = body.get("reports", []) if isinstance(body, dict) else body if isinstance(body, list) else []
        item["reports"] = [whitelist(part) for part in reports if isinstance(part, dict)]
    return report, 0 if report["result"] == "OK" else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--from", dest="start", required=True)
    parser.add_argument("--to", dest="end", required=True)
    parser.add_argument("--symbol", default="")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"\d{1,20}", args.account) or not re.fullmatch(r"[A-Za-z0-9]{0,12}", args.symbol):
        parser.error("Invalid account/symbol")
    try:
        if date.fromisoformat(args.start) > date.fromisoformat(args.end):
            raise ValueError
    except ValueError:
        parser.error("Dates must be YYYY-MM-DD, from <= to")
    client = CostReadOnlyClient(account_no=args.account)
    try:
        report, code = inspect_costs(client, args.start, args.end, args.symbol.upper())
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return code
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
