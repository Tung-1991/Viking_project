from __future__ import annotations

import base64
import hashlib
import hmac
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import quote

import pytest
import requests

from viking_v2.connections.dnse.client import BrokerSnapshotError, DNSEClient
from viking_v2.connections.dnse.signing import generate_signature_header
from viking_v2.connections.dnse.costs import execution_costs, order_costs
from viking_v2.models import OrderIntent
from viking_v2.trading.market import VN_TZ


class Response:
    def __init__(self, status=200, data=None, headers=None, text=""):
        self.status_code = status
        self._data = {} if data is None else data
        self.headers = headers or {}
        self.text = text

    def json(self):
        return self._data


class Session:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        value = self.responses.pop(0) if self.responses else Response()
        if isinstance(value, Exception):
            raise value
        return value

    def close(self):
        pass


def client(session):
    value = DNSEClient(api_key="key", api_secret="secret", account_no="123", session=session)
    value.connect()
    value.trading_token = "token"
    value.trading_token_expires_at = value._now() + 1000
    value.cash_package = lambda _symbol: {"id": 1, "initialRate": 1, "brokerFirmBuyingFeeRate": 0.0015}
    return value


@pytest.mark.parametrize("stage", ["token", "package", "unsupported", "accepted", "rejected", "timeout"])
def test_place_order_reports_whether_it_reached_post(stage):
    response = (requests.Timeout("lost response") if stage == "timeout" else
                Response(400, {"message": "rejected"}) if stage == "rejected" else
                Response(200, {"id": "B-HCM", "status": "New"}))
    session = Session([response])
    broker = client(session)
    broker.get_secdef = lambda _: {"marketId": "UPX" if stage == "unsupported" else "STO"}
    broker.get_orders = lambda **kw: []
    if stage == "token":
        broker.has_trading_token = lambda: False
    elif stage == "package":
        broker.cash_package = lambda _: (_ for _ in ()).throw(ValueError("package unavailable"))
    intent = OrderIntent.create("HCM", "BUY", 100, "MARKET", execution_mode="REAL")
    broker.place_order(intent)
    sent = stage in {"accepted", "rejected", "timeout"}
    assert intent.details["broker_post_attempted"] is sent
    assert len([row for row in session.calls if row[0] == "POST"]) == int(sent)


def cost_order(**changes):
    return dict(id="20261016_88", accountNo="123", symbol="HDB", side="NB", loanPackageId=1,
                transDate="2026-10-16", createdDate="2026-10-16T07:05:00Z", orderStatus="Filled",
                quantity=200, fillQuantity=200, averagePrice=22750, **changes)


def test_history_costs_read_executions_total_fee_includes_exchange_and_rounds_half_up():
    row = cost_order()
    execution = {**row, "id": "88", "feeRate": .00147, "exchangeFeeRate": .00027, "taxRate": 0,
                 "reports": [{**row, "fillQuantity": 100, "feeRate": .01}] * 2}
    session = Session([Response(data={"total": 1, "data": [row]}), Response(data=execution)])
    value = client(session)
    result, = value.get_order_history_with_costs("2026-10-16", "2026-10-16")
    assert (result["fee"], result["dnse_fee"], result["exchange_fee"], result["tax"]) == (6689, 5460, 1229, 0)
    assert result["fee_known"] and result["tax_known"]
    assert result["cost_source"] == "DNSE_ORDER_RATES"
    assert session.calls[-1][1].endswith("/executions/20261016_88")
    assert all(method == "GET" and "trading-token" not in args["headers"] for method, _url, args in session.calls)
    assert "fee" not in row  # The broker observation was not mutated.


def test_explicit_historical_amounts_override_rates_and_zero_is_confirmed():
    costs = order_costs({**cost_order(), "fee": 7000, "exchangeFee": 1229, "tax": 0,
                        "feeRate": .01, "exchangeFeeRate": .002, "taxRate": .001})
    assert (costs["fee"], costs["dnse_fee"], costs["exchange_fee"], costs["tax"]) == (7000, 5771, 1229, 0)
    zero = order_costs({**cost_order(), "feeRate": 0, "exchangeFeeRate": 0, "taxRate": 0})
    assert zero["fee_known"] and zero["tax_known"] and zero["fee"] == zero["tax"] == 0
    unknown = order_costs({**cost_order(), "fee": 0, "fee_known": False, "tax": 0, "tax_known": False})
    assert not unknown["fee_known"] and not unknown["tax_known"]


@pytest.mark.parametrize("changes", [dict(transDate="2026-10-15"), dict(id="89"), dict(accountNo="456"),
    dict(symbol="IDC"), dict(side="NS"), dict(loanPackageId=2), dict(fillQuantity=100),
    dict(averagePrice=22700), dict(marketType="DERIVATIVE")])
def test_history_costs_never_borrow_other_date_order_account_or_partial_notional(changes):
    row = cost_order()
    payload = {**row, "id": "88", "feeRate": .00147, "exchangeFeeRate": .00027, "taxRate": 0, **changes}
    assert execution_costs(row, payload, "123") is None


def test_unordered_duplicate_reports_are_not_summed_and_missing_costs_remain_unknown():
    row = cost_order()
    partial = {**row, "fillQuantity": 100, "feeRate": .00147, "taxRate": 0}
    final = {**row, "feeRate": .00147, "exchangeFeeRate": .00027, "taxRate": 0}
    assert execution_costs(row, {**row, "reports": [partial, partial, final, partial]}, "123")["fee"] == 6689
    assert execution_costs(row, {**row, "reports": [partial, partial]}, "123") is None
    assert order_costs({**row, "feeRate": "nan", "taxRate": -1})["fee"] is None


def test_report_cost_corrections_choose_latest_timestamp_or_leave_ambiguous_amounts_unknown():
    row = cost_order()
    old = {**row, "modifiedDate": "2026-10-16T08:00:00Z", "fee": 6600, "tax": 0}
    new = {**old, "modifiedDate": "2026-10-16T08:01:00Z", "fee": 6700}
    assert execution_costs(row, {**row, "reports": [new, old, new]}, "123")["fee"] == 6700
    assert execution_costs(row, {**row, "reports": [old, {**old, "fee": 6700}]}, "123") is None


def test_history_cost_cache_retries_errors_refreshes_corrections_and_invalidates_on_new_fill():
    session = Session()
    value = client(session)
    clock = [1000.]
    value._now = lambda: clock[0]
    row = cost_order()
    session.responses.append(Response(status=403))
    first = value._history_costs(row)
    assert first["cost_issue"] == "API phí DNSE: HTTP 403" and "fee" not in first
    assert value._history_costs(row) == first and len(session.calls) == 1
    clock[0] += 31
    session.responses.append(Response(data={**row, "feeRate": .00147, "exchangeFeeRate": .00027, "taxRate": 0}))
    assert value._history_costs(row)["fee"] == 6689
    assert value._history_costs(row)["fee"] == 6689 and len(session.calls) == 2
    clock[0] += 301
    session.responses.append(Response(data={**row, "fee": 6600, "exchangeFee": 1200, "tax": 0}))
    assert value._history_costs(row)["fee"] == 6600 and len(session.calls) == 3
    updated = {**row, "fillQuantity": 100}
    session.responses.append(Response(data={**updated, "feeRate": .00147, "exchangeFeeRate": .00027, "taxRate": 0}))
    assert value._history_costs(updated)["fee"] == 3344 and len(session.calls) == 4


def test_history_costs_skip_unfilled_orders_and_raw_history_does_not_add_requests_to_execution():
    row = {**cost_order(), "fillQuantity": 0}
    session = Session([Response(data={"data": [row], "total": 1})])
    value = client(session)
    assert value.get_order_history_with_costs("2026-10-16", "2026-10-16")[0]["fillQuantity"] == 0
    assert len(session.calls) == 1
    session.responses.append(Response(data={"data": [cost_order()], "total": 1}))
    assert "fee" not in value.get_order_history("2026-10-16", "2026-10-16")[0]
    assert len(session.calls) == 2


def test_history_cost_api_error_keeps_broker_reason_but_redacts_credentials():
    session = Session([Response(status=403, data={"message": "Permission denied token=secret api_key=key"})])
    value = client(session)
    result = value._history_costs(cost_order())
    assert "HTTP 403" in result["cost_issue"] and "Permission denied" in result["cost_issue"]
    assert "token=secret" not in result["cost_issue"] and "api_key=key" not in result["cost_issue"]
    assert "[REDACTED]" in result["cost_issue"]
    assert "fee" not in result and "tax" not in result


def test_history_outer_data_envelope_checks_total_before_returning_partial_account():
    value = client(Session([Response(data={"data": [cost_order()], "total": 2})]))
    with pytest.raises(BrokerSnapshotError, match="Invalid/incomplete"):
        value.get_order_history("2026-10-16", "2026-10-16")


def test_read_401_token_invalid_retries_with_new_signature_and_preserves_trading_token(monkeypatch):
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.sleep", lambda _seconds: None)
    session = Session([
        Response(status=401, data={"message": "token invalid"}),
        Response(data={"positions": []}),
    ])
    value = client(session)
    assert value.get_positions(force=True) == []
    assert len(session.calls) == 2
    assert [call[0] for call in session.calls] == ["GET", "GET"]
    assert value.has_trading_token()
    assert all("trading-token" not in call[2]["headers"] for call in session.calls)
    assert session.calls[0][2]["headers"]["X-Signature"] != session.calls[1][2]["headers"]["X-Signature"]
    assert value.api_health()["snapshot_errors"] == {}


def test_read_persistent_401_token_invalid_still_fails_closed(monkeypatch):
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.sleep", lambda _seconds: None)
    session = Session([
        Response(status=401, data={"message": "token invalid"}),
        Response(status=401, data={"message": "token invalid"}),
    ])
    value = client(session)
    with pytest.raises(BrokerSnapshotError, match="HTTP 401"):
        value.get_positions(force=True)
    assert len(session.calls) == 2
    assert value.has_trading_token()
    assert value.api_health()["snapshot_errors"]


def test_write_401_token_invalid_clears_rejected_trading_token():
    session = Session([Response(status=401, data={"message": "token invalid"})])
    value = client(session)
    ok, _body, status, _message = value._request("POST", "/accounts/123/orders", require_token=True)
    assert not ok and status == 401
    assert len(session.calls) == 1
    assert session.calls[0][2]["headers"]["trading-token"] == "token"
    assert not value.has_trading_token()


def test_signature_matches_hmac_contract():
    date = "Thu, 06 Aug 2026 01:00:00 +0000"
    nonce = "abc"
    signature, actual_date = generate_signature_header("key", "secret", "GET", "/accounts", date_value=date, nonce=nonce)
    signing = f"(request-target): get /accounts\nx-aux-date: {date}\nnonce: {nonce}"
    digest = hmac.new(b"secret", signing.encode(), hashlib.sha256).digest()
    expected = quote(base64.b64encode(digest).decode(), safe="")
    assert actual_date == date
    assert f'signature="{expected}"' in signature
    assert 'headers="(request-target) x-aux-date"' in signature
    assert 'nonce="abc"' in signature


@pytest.mark.parametrize("otp_type", ["email_otp", "smart_otp"])
def test_email_and_smart_otp_use_selected_type_and_create_trading_token(otp_type):
    session = Session([Response(data={"tradingToken": "fake-otp-token"})])
    value = client(session)
    value.otp_type = otp_type
    now = value._now()
    result = value.verify_otp("fake-code")
    assert result.ok and result.status == "TOKEN_READY"
    method, url, kwargs = session.calls[-1]
    assert method == "POST" and url.endswith("/registration/trading-token")
    assert kwargs["json"] == {"otpType": otp_type, "passcode": "fake-code"}
    assert value.trading_token == "fake-otp-token"
    assert now + 8 * 60 * 60 <= value.trading_token_expires_at <= value._now() + 8 * 60 * 60


@pytest.mark.parametrize(
    ("method", "expected_path", "expected_params"),
    [
        ("get_positions", "/accounts/123/positions", {"marketType": "STOCK", "pageSize": 1000}),
        ("get_orders", "/accounts/123/orders", {"marketType": "STOCK", "orderCategory": "NORMAL", "pageSize": 1000}),
        ("get_order_detail", "/accounts/123/orders/88", {"marketType": "STOCK", "orderCategory": "NORMAL"}),
        ("get_executions", "/accounts/123/executions/88", {"marketType": "STOCK", "orderCategory": "NORMAL"}),
    ],
)
def test_stock_endpoints_have_required_market_type(method, expected_path, expected_params):
    session = Session([Response(data={"positions": [], "orders": []})])
    value = client(session)
    if method in {"get_order_detail", "get_executions"}:
        getattr(value, method)("88")
    else:
        getattr(value, method)(force=True)
    _, url, kwargs = session.calls[-1]
    assert url.endswith(expected_path)
    assert kwargs["params"] == expected_params


def test_market_data_and_working_date_endpoints():
    session = Session([Response(data={}), Response(data={}), Response(data={}), Response(data={"workingDates": ["2026-08-06"]})])
    value = client(session)
    value.get_latest_trade("fpt")
    value.get_latest_quote("fpt")
    value.get_ohlc("fpt", "15", 1, 2)
    assert value.get_working_dates(force=True) == ["2026-08-06"]
    assert session.calls[0][1].endswith("/price/FPT/trades/latest")
    assert session.calls[2][2]["params"]["type"] == "STOCK"


def test_vnindex_ohlc_uses_index_market_type():
    session = Session([Response(data={"t": [], "o": [], "h": [], "l": [], "c": [], "v": []})])
    value = client(session)
    value.get_ohlc("VNINDEX", "1D", 1, 2)
    assert session.calls[0][2]["params"]["type"] == "INDEX"


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_latest_quote_transient_error_retries_without_stale_data_or_order_token(monkeypatch, status):
    pauses = []
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.sleep", pauses.append)
    quote_row = {"symbol": "IDC", "boardId": "G1", "bid": [{"price": 33.5}], "offer": [{"price": 33.6}]}
    session = Session([Response(status, {"message": "Internal error"}), Response(data=quote_row)])
    value = client(session)
    assert value.get_latest_quote("IDC") == quote_row
    assert len(session.calls) == 2 and pauses == [.25]
    assert all(method == "GET" and url.endswith("/price/IDC/quotes/latest") for method, url, _ in session.calls)
    assert all("trading-token" not in kwargs["headers"] for _, _, kwargs in session.calls)
    assert all(0 < kwargs["timeout"] <= 3 for _, _, kwargs in session.calls)
    assert not value.api_health()["quotes"]["IDC|QUOTE"]["pending"]


def test_latest_quote_failure_is_bounded_and_unrelated_success_does_not_clear_it(monkeypatch):
    pauses = []
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.sleep", pauses.append)
    session = Session([Response(500, {"message": "Internal error"}) for _ in range(3)] + [Response(data={})])
    value = client(session)
    assert value.get_latest_quote("IDC") is None
    assert len(session.calls) == 3 and pauses == [.25, .5]
    value.get_latest_trade("CTS")
    assert value.api_health()["last_status"] == 200
    failure = value.api_health()["quotes"]["IDC|QUOTE"]
    assert failure["pending"] and failure["endpoint"] == "GET /price/IDC/quotes/latest"


def test_latest_quote_slow_failure_never_exceeds_three_second_budget(monkeypatch):
    clock = [100.]
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.monotonic", lambda: clock[0])
    session = Session()
    def slow(method, url, **kwargs):
        session.calls.append((method, url, kwargs))
        clock[0] += kwargs["timeout"]
        return Response(500, {"message": "slow failure"})
    session.request = slow
    value = client(session)
    assert value.get_latest_quote("IDC") is None
    assert len(session.calls) == 1 and clock[0] == 103.


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429])
def test_latest_quote_does_not_retry_nontransient_errors(monkeypatch, status):
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.sleep", lambda *_: pytest.fail("unexpected retry"))
    session = Session([Response(status, {"message": "rejected"})])
    assert client(session).get_latest_quote("IDC") is None
    assert len(session.calls) == 1


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_ohlc_transient_server_error_recovers_on_first_retry(monkeypatch, status):
    pauses = []
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.sleep", pauses.append)
    bars = {"t": [1], "o": [22], "h": [23], "l": [21], "c": [22], "v": [100]}
    session = Session([
        Response(status, {"message": "internal server error, please try again later"}),
        Response(data=bars),
    ])
    value = client(session)
    assert value.get_ohlc("CTS", "1D", 1, 2) == bars
    assert len(session.calls) == 2 and pauses == [1.0]
    assert all(method == "GET" and url.endswith("/price/ohlc") for method, url, _kwargs in session.calls)
    assert session.calls[0][2]["params"] == session.calls[1][2]["params"]
    assert all("trading-token" not in kwargs["headers"] for _method, _url, kwargs in session.calls)
    health = value.api_health()
    assert health["last_status"] == 200 and health["last_error"] == ""
    assert health["total_requests"] == 2 and health["by_endpoint"]["GET /price/ohlc"]["errors"] == 1


def test_ohlc_persistent_server_error_stops_after_retry_and_keeps_failure_visible(monkeypatch):
    pauses = []
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.sleep", pauses.append)
    session = Session([Response(500, {"message": "internal server error"}) for _ in range(5)])
    value = client(session)
    assert value.get_ohlc("CTS", "1D", 1, 2) is None
    assert len(session.calls) == 4 and len(session.responses) == 1 and pauses == [1.0, 2.0, 4.0]
    assert value.api_health()["last_status"] == 500
    assert value.api_health()["last_error"] == "internal server error"


def test_ohlc_third_retry_recovers_and_logs_without_credentials(monkeypatch, caplog):
    caplog.set_level("INFO", logger="VIKING_V2.dnse")
    pauses = []
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.sleep", pauses.append)
    bars = {"t": [1], "c": [22]}
    session = Session([Response(500, {"message": "failure secret token"}) for _ in range(3)] + [Response(data=bars)])
    value = client(session)
    assert value.get_ohlc("CTS", "1D", 1, 2) == bars
    assert len(session.calls) == 4 and pauses == [1, 2, 4]
    assert all(text in caplog.text for text in ("attempt 1/4", "retry 1/3", "retry 2/3", "retry 3/3", "PHỤC HỒI"))
    assert "failure secret token" not in caplog.text
    row = value.api_health()["ohlc"]["CTS|1D"]
    assert not row["pending"] and row["episode"] and row["attempt"] == 4


def test_ohlc_request_budget_limits_timeouts_and_stops_slow_attempts(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))
    session = Session()
    timeouts = []
    def slow(method, url, **kwargs):
        timeouts.append(kwargs["timeout"])
        clock[0] += min(6, kwargs["timeout"])
        return Response(500, {"message": "slow failure"})
    session.request = slow
    value = client(session)
    assert value.get_ohlc("CTS", "1D", 1, 2) is None
    assert timeouts == [15, 8]
    assert clock[0] == 113  # No 4-second retry or request can fit in the remaining two seconds.


def test_ohlc_failure_is_not_cleared_by_other_symbol_resolution_or_account_success(monkeypatch):
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.sleep", lambda _delay: None)
    session = Session([Response(500, {"message": "unavailable"}) for _ in range(4)]
                      + [Response(data={}), Response(data={}), Response(data={}), Response(data={})])
    value = client(session)
    assert value.get_ohlc("CTS", "1D", 1, 2) is None
    original = value.api_health()["ohlc"]["CTS|1D"]["episode"]
    value.get_ohlc("MSN", "1D", 1, 2)
    value.get_ohlc("CTS", "1", 1, 2)
    value.get_accounts()
    assert value.api_health()["last_status"] == 200
    assert value.api_health()["ohlc"]["CTS|1D"]["pending"]
    value.get_ohlc("CTS", "1D", 2, 3)
    assert not value.api_health()["ohlc"]["CTS|1D"]["pending"]
    assert value.api_health()["ohlc"]["CTS|1D"]["episode"] == original


@pytest.mark.parametrize("status", [400, 403, 501])
def test_ohlc_does_not_retry_nontransient_http_errors(monkeypatch, status):
    pauses = []
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.sleep", pauses.append)
    session = Session([Response(status, {"message": "request failed"})])
    value = client(session)
    assert value.get_ohlc("CTS", "1D", 1, 2) is None
    assert len(session.calls) == 1 and pauses == []
    assert value.api_health()["last_status"] == status


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_order_http_500_is_never_retried(monkeypatch, method):
    pauses = []
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.sleep", pauses.append)
    session = Session([Response(500, {"message": "internal server error"}), Response(data={"id": "unexpected"})])
    value = client(session)
    ok, _body, status, _message = value._request(method, "/accounts/123/orders", require_token=True)
    assert not ok and status == 500
    assert len(session.calls) == 1 and pauses == []


def test_secdef_selects_round_lot_board_and_history_is_stock():
    session = Session(
        [
            Response(data=[{"boardId": "G4", "floorPrice": 1}, {"boardId": "G1", "floorPrice": 90}]),
            Response(data={"orders": [{"id": 1}]}),
        ]
    )
    value = client(session)
    assert value.get_secdef("fpt")["floorPrice"] == 90
    assert value.get_order_history("2026-08-01", "2026-08-06") == [{"id": 1, "price_unit": "VND"}]
    assert session.calls[-1][2]["params"]["marketType"] == "STOCK"


def test_secdef_is_cached_per_symbol_and_returns_isolated_copies():
    session = Session([Response(data={"symbol": symbol, "ceilingPrice": 80.4})
                       for symbol in ("MSN", "CTS", "HDB", "IDC")])
    value = client(session)
    for _ in range(100):
        for symbol in ("MSN", "CTS", "HDB", "IDC"):
            definition = value.get_secdef(symbol.lower())
            assert definition["symbol"] == symbol
            assert definition["ceilingPrice"] == 80.4
            definition["ceilingPrice"] = 0
    assert len(session.calls) == 4


def test_secdef_429_pauses_all_symbols_then_recovers(monkeypatch):
    monkeypatch.setattr("viking_v2.config.HTTP_RETRIES", 0)
    session = Session([Response(status=429), Response(data={"ceilingPrice": 80.4})])
    value = client(session)
    clock = [datetime(2026, 10, 8, 14, tzinfo=VN_TZ).timestamp()]
    value._now = lambda: clock[0]
    for _ in range(100):
        for symbol in ("MSN", "CTS", "HDB", "IDC"):
            assert value.get_secdef(symbol) is None
    assert len(session.calls) == 1
    clock[0] += 61
    assert value.get_secdef("MSN")["ceilingPrice"] == 80.4
    assert len(session.calls) == 2


def test_secdef_keeps_recent_same_day_prices_on_error_but_expires_them(monkeypatch):
    monkeypatch.setattr("viking_v2.config.HTTP_RETRIES", 0)
    session = Session([Response(data={"ceilingPrice": 80.4}),
                       Response(status=503), Response(status=503)])
    value = client(session)
    clock = [datetime(2026, 10, 8, 14, tzinfo=VN_TZ).timestamp()]
    value._now = lambda: clock[0]
    assert value.get_secdef("MSN")["ceilingPrice"] == 80.4
    clock[0] += 61
    for _ in range(100):
        assert value.get_secdef("MSN")["ceilingPrice"] == 80.4
    assert len(session.calls) == 2
    clock[0] += 241
    assert value.get_secdef("MSN") is None
    assert len(session.calls) == 3


def test_secdef_never_reuses_yesterdays_bound_even_inside_ttl(monkeypatch):
    monkeypatch.setattr("viking_v2.config.HTTP_RETRIES", 0)
    session = Session([Response(data={"ceilingPrice": 80.4}), Response(status=503)])
    value = client(session)
    clock = [datetime(2026, 10, 8, 23, 59, 50, tzinfo=VN_TZ).timestamp()]
    value._now = lambda: clock[0]
    assert value.get_secdef("MSN")["ceilingPrice"] == 80.4
    clock[0] += 20
    assert value.get_secdef("MSN") is None
    assert len(session.calls) == 2


def test_secdef_empty_response_does_not_replace_valid_data():
    session = Session([Response(data={"ceilingPrice": 80.4}), Response(data={})])
    value = client(session)
    clock = [datetime(2026, 10, 8, 14, tzinfo=VN_TZ).timestamp()]
    value._now = lambda: clock[0]
    assert value.get_secdef("MSN")["ceilingPrice"] == 80.4
    clock[0] += 61
    assert value.get_secdef("MSN")["ceilingPrice"] == 80.4
    assert value.get_secdef("MSN")["ceilingPrice"] == 80.4
    assert len(session.calls) == 2
    assert value.api_health()["secdef"]["MSN"]["pending"]
    assert value.api_health()["secdef"]["MSN"]["error"] == "SECDEF_EMPTY_RESPONSE"


def test_secdef_parallel_consumers_share_one_request():
    session = Session([Response(data={"ceilingPrice": 80.4})])
    value = client(session)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(value.get_secdef, ["MSN"] * 16))
    assert all(row["ceilingPrice"] == 80.4 for row in results)
    assert len(session.calls) == 1


def test_secdef_auth_failure_does_not_fall_back_to_cached_prices():
    session = Session([Response(data={"ceilingPrice": 80.4}), Response(status=401)])
    value = client(session)
    clock = [datetime(2026, 10, 8, 14, tzinfo=VN_TZ).timestamp()]
    value._now = lambda: clock[0]
    assert value.get_secdef("MSN")["ceilingPrice"] == 80.4
    clock[0] += 61
    assert value.get_secdef("MSN") is None
    assert value.get_secdef("MSN") is None
    assert len(session.calls) == 2


def test_secdef_failure_survives_cache_and_other_success_until_own_recovery(caplog):
    caplog.set_level("INFO", logger="VIKING_V2.dnse")
    session = Session([Response(data={"ceilingPrice": 35}),
                       Response(500, {"message": "Internal error api_secret=secret"}),
                       Response(data={"ceilingPrice": 80}), Response(data={"ceilingPrice": 35.1})])
    value = client(session)
    clock = [datetime(2026, 11, 9, 9, tzinfo=VN_TZ).timestamp()]
    value._now = lambda: clock[0]
    assert value.get_secdef("IDC")["ceilingPrice"] == 35
    clock[0] += 61
    assert value.get_secdef("IDC")["ceilingPrice"] == 35
    row = value.api_health()["secdef"]["IDC"]
    assert row["pending"] and row["status"] == 500
    assert row["cache_age_seconds"] == 61 and row["retry_at"] == clock[0] + 30
    assert row["last_success_at"] == clock[0] - 61
    assert "secret" not in row["error"]
    for _ in range(100):
        value.get_secdef("IDC")
    assert len(session.calls) == 2
    value.get_secdef("MSN")
    assert value.api_health()["last_status"] == 200
    assert value.api_health()["secdef"]["IDC"]["pending"]
    clock[0] += 31
    assert value.get_secdef("IDC")["ceilingPrice"] == 35.1
    assert not value.api_health()["secdef"]["IDC"]["pending"]
    assert len(session.calls) == 4
    assert caplog.text.count("DNSE SECDEF IDC HTTP 500") == 1
    assert caplog.text.count("DNSE SECDEF IDC PHỤC HỒI") == 1
    assert "api_secret=secret" not in caplog.text


def test_stock_fee_rate_comes_from_dnse_cash_package_and_is_cached():
    session = Session(
        [
            Response(
                data={
                    "symbol": "FPT",
                    "marketType": "STOCK",
                    "loanPackages": [
                        {
                            "id": 1,
                            "type": "M",
                            "initialRate": 0.5,
                            "brokerFirmBuyingFeeRate": 0.00045,
                        },
                        {
                            "id": 2,
                            "type": "N",
                            "initialRate": 1,
                            "brokerFirmBuyingFeeRate": 0.0015,
                            "brokerFirmSellingFeeRate": 0.0018,
                        },
                    ],
                }
            )
        ]
    )
    value = client(session)

    assert value.get_stock_fee_rate("fpt", side="BUY") == pytest.approx(0.0015)
    assert value.get_stock_fee_rate("FPT", side="SELL") == pytest.approx(0.0018)
    assert len(session.calls) == 1
    assert session.calls[0][1].endswith("/accounts/123/loan-packages")
    assert session.calls[0][2]["params"] == {"marketType": "STOCK", "symbol": "FPT"}


def test_stock_fee_rate_is_unknown_when_dnse_omits_the_field():
    session = Session([Response(data={"loanPackages": [{"type": "N"}]})])
    value = client(session)

    assert value.get_stock_fee_rate("FPT", side="BUY") is None


def test_stock_fee_rate_ignores_promotional_zero_when_dnse_returns_a_paid_package():
    session = Session(
        [
            Response(
                data={
                    "loanPackages": [
                        {"type": "N", "brokerFirmBuyingFeeRate": 0},
                        {"type": "M", "brokerFirmBuyingFeeRate": 0.00045},
                    ]
                }
            )
        ]
    )
    value = client(session)

    assert value.get_stock_fee_rate("FPT", side="BUY") == pytest.approx(0.00045)


def test_order_intent_defaults_to_recheck_waiting_sell_condition():
    intent = OrderIntent.create("FPT", "SELL", 100, "MARKET")
    assert intent.sell_wait_policy == "RECHECK"


def test_place_replace_cancel_are_stock_normal(monkeypatch):
    session = Session(
        [
            Response(data={"id": "1", "orderStatus": "New"}),
            Response(data={"id": "1", "symbol": "FPT"}),
            Response(data={"id": "1"}),
            Response(data={"id": "1"}),
        ]
    )
    value = client(session)
    monkeypatch.setattr(value, "get_secdef", lambda _symbol: {"floorPrice": 90_000, "ceilingPrice": 110_000})
    result = value.place_order(OrderIntent.create("FPT", "BUY", 100, "LO", limit_price=100, execution_mode="REAL"))
    assert result.ok and result.order_id == "1"
    value.replace_order("1", price=101, quantity=100)
    value.cancel_order("1")
    assert [call[0] for call in session.calls] == ["POST", "GET", "PUT", "DELETE"]
    for _, _, kwargs in (session.calls[0], session.calls[2], session.calls[3]):
        assert kwargs["params"] == {"marketType": "STOCK", "orderCategory": "NORMAL"}
        assert kwargs["headers"]["trading-token"] == "token"
    assert session.calls[0][2]["json"]["orderType"] == "LO"
    assert session.calls[0][2]["json"]["price"] == 100_000.0
    assert session.calls[2][2]["json"]["price"] == 101_000.0
    assert session.calls[0][2]["json"]["remark"].startswith("V2:")


def test_market_intent_uses_exchange_supported_mtl(monkeypatch):
    session = Session([Response(data={"id": "1", "orderStatus": "New"})])
    value = client(session)
    monkeypatch.setattr(value, "get_secdef", lambda _symbol: {"marketId": "STO"})
    value.place_order(OrderIntent.create("FPT", "BUY", 100, "MARKET", execution_mode="REAL"))
    assert session.calls[0][2]["json"]["orderType"] == "MTL"
    assert session.calls[0][2]["json"]["price"] == 0.0


def test_upcom_market_order_fails_closed_before_submission(monkeypatch):
    session = Session()
    value = client(session)
    monkeypatch.setattr(value, "get_secdef", lambda _symbol: {"marketId": "UPX"})
    result = value.place_order(
        OrderIntent.create("ABC", "BUY", 100, "MARKET", execution_mode="REAL")
    )
    assert not result.ok and result.error == "UNSUPPORTED_MARKET_ORDER"
    assert session.calls == []


def test_rate_limit_retries_once(monkeypatch):
    session = Session([Response(429, {"message": "slow"}, {"Retry-After": "0.01"}), Response(200, {"ok": True})])
    value = client(session)
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.sleep", lambda _delay: None)
    assert value.get_accounts() == {"ok": True}
    assert len(session.calls) == 2
    assert value.api_health()["total_requests"] == 2


def test_transport_timeout_reconciles_by_remark_without_resend(monkeypatch):
    session = Session([requests.Timeout("lost"), requests.Timeout("lost")])
    value = client(session)
    monkeypatch.setattr(value, "get_orders", lambda force=False: [])
    monkeypatch.setattr(value, "get_secdef", lambda _symbol: {"marketId": "STO"})
    result = value.place_order(OrderIntent.create("FPT", "BUY", 100, "MARKET", execution_mode="REAL"))
    assert not result.ok
    assert result.error == "ORDER_STATUS_UNKNOWN"
    assert len(session.calls) == 1


def test_expired_token_stops_before_network():
    session = Session()
    value = client(session)
    value.trading_token_expires_at = 0
    result = value.place_order(OrderIntent.create("FPT", "BUY", 100, "MARKET", execution_mode="REAL"))
    assert not result.ok
    assert result.error == "TRADING_TOKEN_REQUIRED"
    assert session.calls == []


def test_saved_trading_token_is_restored_only_before_expiry(monkeypatch):
    monkeypatch.setenv("DNSE_TRADING_TOKEN", "saved-token")
    monkeypatch.setenv("DNSE_TRADING_TOKEN_EXPIRES_AT", "2000")
    active = DNSEClient(
        api_key="key", api_secret="secret", account_no="123",
        session=Session(), now=lambda: 1000.0,
    )
    assert active.has_trading_token()
    assert active.trading_token == "saved-token"
    assert active.trading_token_seconds_left() == 1000.0

    expired = DNSEClient(
        api_key="key", api_secret="secret", account_no="123",
        session=Session(), now=lambda: 2000.0,
    )
    assert not expired.has_trading_token()
    assert expired.trading_token == ""
