"""A live position probe may read only the selected endpoint and expose no secrets."""
from copy import deepcopy
import json

import pytest

from support.tools import position_payload as tool
from support.tests.execution.test_dnse_client import Response, Session


def probe(body, status=200):
    session = Session([Response(status=status, data=body)])
    client = tool.PositionReadOnlyClient(account_no="0004018061", api_key="OFFLINE_KEY", api_secret="OFFLINE_SECRET", session=session)
    client.trading_token = "NEVER_PRINT_OR_SEND_TOKEN"
    return client, session


def test_exact_payload_200_is_read_from_api_and_other_symbols_and_sensitive_fields_are_omitted():
    body = {"positions": [
        {"symbol": "MSN", "openQuantity": 200, "tradeQuantity": 200, "settleDate": "2026-10-22",
         "loanPackageId": 1, "token": "NEVER_PRINT_TOKEN", "customerName": "PRIVATE_NAME"},
        {"symbol": "CTS", "openQuantity": 300, "tradeQuantity": 300},
    ]}
    before = deepcopy(body)
    client, session = probe(body)
    report, code = tool.inspect_position(client, "MSN")
    assert code == 0 and report["tradeQuantity_total"] == report["openQuantity_total"] == 200
    assert report["payload"] == [{key: body["positions"][0][key] for key in tool.POSITION_FIELDS if key in body["positions"][0]}]
    text = json.dumps(report)
    assert "CTS" not in text and "PRIVATE_NAME" not in text and "NEVER_PRINT" not in text
    assert body == before
    method, url, kwargs = session.calls[0]
    assert method == "GET" and url.endswith("/accounts/0004018061/positions")
    assert kwargs["params"] == {"marketType": "STOCK", "pageSize": 1000}
    assert "trading-token" not in kwargs["headers"] and kwargs["json"] is None
    assert report["received_at"].endswith("+07:00")


@pytest.mark.parametrize("value,total", [(0, 0), (None, None), ("bad", None), (-1, None), (True, None), ("200", 200)])
def test_explicit_zero_and_unknown_trade_quantity_are_not_confused(value, total):
    client, _ = probe({"data": {"positions": [{"symbol": "MSN", "openQuantity": 200, "tradeQuantity": value}]}})
    report, code = tool.inspect_position(client, "MSN")
    assert code == 0 and report["payload"][0]["tradeQuantity"] == value
    assert report["tradeQuantity_total"] == total


def test_missing_trade_quantity_stays_missing_and_multiple_packages_are_separate():
    client, _ = probe({"positions": [
        {"symbol": "MSN", "openQuantity": 100, "tradeQuantity": 100, "loanPackageId": 1},
        {"symbol": "MSN", "openQuantity": 200, "sellableQuantity": 200, "loanPackageId": 2}]})
    report, code = tool.inspect_position(client, "MSN")
    assert code == 0 and report["matched_rows"] == 2 and report["openQuantity_total"] == 300
    assert report["tradeQuantity_total"] is None and "tradeQuantity" not in report["payload"][1]


def test_multiple_packages_sum_only_explicit_trade_quantity():
    client, _ = probe({"positions": [
        {"symbol": "MSN", "openQuantity": 100, "tradeQuantity": 100, "loanPackageId": 1},
        {"symbol": "MSN", "openQuantity": 300, "tradeQuantity": 100, "loanPackageId": 2}]})
    report, code = tool.inspect_position(client, "MSN")
    assert code == 0 and report["matched_rows"] == 2
    assert report["tradeQuantity_total"] == 200 and report["openQuantity_total"] == 400


def test_missing_saved_credentials_does_not_call_transport():
    client, session = probe({})
    client.api_key = ""
    report, code = tool.inspect_position(client, "MSN")
    assert code == 1 and report["result"] == "NO_API_CREDENTIALS"
    assert report["http_status"] is None and not session.calls


@pytest.mark.parametrize("status,result", [(401, "UNAUTHORIZED"), (403, "FORBIDDEN"), (404, "ACCOUNT_NOT_FOUND"), (500, "API_REQUEST_FAILED")])
def test_api_error_is_not_a_zero_quantity_or_raw_error_dump(status, result, monkeypatch):
    monkeypatch.setattr("viking_v2.connections.dnse.client.config.HTTP_RETRIES", 0)
    client, _ = probe({"message": "PRIVATE_ACCOUNT_SECRET", "access_token": "SECRET"}, status)
    report, code = tool.inspect_position(client, "MSN")
    assert code == 1 and report["result"] == result and report["http_status"] == status
    assert "payload" not in report and "tradeQuantity_total" not in report
    assert "PRIVATE_ACCOUNT_SECRET" not in json.dumps(report)


@pytest.mark.parametrize("body,result", [
    ({"positions": []}, "SYMBOL_NOT_FOUND"),
    ({"positions": [{"symbol": "CTS", "tradeQuantity": 200}]}, "SYMBOL_NOT_FOUND"),
    ({"positions": "bad"}, "INVALID_POSITIONS_RESPONSE"),
    ({"positions": [{}], "total": 2}, "INCOMPLETE_POSITIONS_RESPONSE"),
])
def test_no_row_or_bad_response_never_claims_msn_has_zero_shares(body, result):
    client, _ = probe(body)
    report, code = tool.inspect_position(client, "MSN")
    assert code != 0 and report["result"] == result
    assert report.get("tradeQuantity_total") is None


@pytest.mark.parametrize("method,path,extra", [
    ("POST", "/accounts/0004018061/positions", {}),
    ("PUT", "/accounts/0004018061/positions", {}),
    ("DELETE", "/accounts/0004018061/positions", {}),
    ("GET", "/accounts/0004018061/orders", {}),
    ("GET", "/accounts/ANOTHER/positions", {}),
    ("GET", "/accounts/0004018061/positions", {"require_token": True}),
    ("GET", "/accounts/0004018061/positions", {"payload": {}}),
])
def test_endpoint_guard_blocks_every_write_and_other_account_before_transport(method, path, extra):
    client, session = probe({})
    with pytest.raises(RuntimeError, match="GET_ONLY"):
        client._request(method, path, **extra)
    assert not session.calls


def test_cli_uses_exact_account_and_closes_client_without_loading_runtime(monkeypatch, capsys):
    client, _ = probe({"positions": [{"symbol": "MSN", "openQuantity": 200, "tradeQuantity": 200}]})
    closed = []
    def factory(*, account_no):
        assert account_no == "0004018061"
        client.close = lambda: closed.append(True)
        return client
    monkeypatch.setattr(tool, "PositionReadOnlyClient", factory)
    assert tool.main(["--account", "0004018061", "--symbol", "MSN"]) == 0
    assert json.loads(capsys.readouterr().out)["tradeQuantity_total"] == 200 and closed == [True]
