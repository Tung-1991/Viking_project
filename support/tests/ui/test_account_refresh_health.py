"""Offline account-read cadence, fail-closed cache, and useful safe alerts."""
from concurrent.futures import Future
import json
from types import SimpleNamespace

import pytest
import requests

from viking_v2 import config
from viking_v2.connections.dnse.client import BrokerSnapshotError, DNSEClient
from viking_v2.connections.dnse.snapshot_health import account_poll_interval, safe_detail, snapshot_failure_summary
from viking_v2.connections.telegram import SignalTelegramService
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.dashboard.panels import DashboardPanelsMixin
from viking_v2.rules.state import RuleStateStore

END_OF_DAY = "Hệ thống đã chuyển trạng thái ngừng giao dịch để xử lý các công việc cuối ngày!"


def test_positions_401_alert_distinguishes_account_read_from_order_otp():
    summary = snapshot_failure_summary({
        "error": "BrokerSnapshotError: DNSE positions unavailable · GET /accounts/*/positions · HTTP 401 · token invalid",
        "last_success_at": 0,
    }, 5)
    assert "HTTP 401" in summary
    assert "không dùng OTP trading token" in summary
    assert "không dùng bản cũ để gửi lệnh" in summary


@pytest.fixture
def closed_order_dashboard(dashboard, broker, tmp_path):
    from viking_v2.connections.dnse.paper import PaperBroker
    from viking_v2.models import OrderIntent, TradeCycle
    from viking_v2.storage import DailyFeeTracker, JSONLineJournal
    from viking_v2.trading.execution import ExecutionService
    from viking_v2.trading.orders import OrderQueue
    from viking_v2.trading.state import TradeStateStore

    view, clock = dashboard
    client, session, broker_clock = broker
    from datetime import datetime
    from viking_v2.trading.market import VN_TZ
    clock["now"] = broker_clock["now"] = datetime(2026, 10, 19, 15, 7, tzinfo=VN_TZ).timestamp()
    view.account_id = "FAKEACCOUNT"
    view.real = client
    view.queue = OrderQueue(tmp_path / "orders.json")
    view.trade_state = TradeStateStore(tmp_path / "trades.json")
    cycle = TradeCycle("HDB-REAL", "HDB", execution_mode="REAL", loan_package_id="1", opened_at=900)
    cycle.record_buy_fill(600, 22.65, 0)
    view.trade_state.save(cycle)
    intent = view.queue.add(OrderIntent.create("HDB", "BUY", 600, "MARKET", execution_mode="REAL", trade_id=cycle.id))
    view.queue._update(intent.id, status="FILLED", broker_order_id="236032", filled_quantity=600, remaining_quantity=0)
    view.settings.rule_parameters = {}
    view.daily_fees = DailyFeeTracker(tmp_path / "order_history.csv", tmp_path / "stats.json")
    view.execution = ExecutionService(client, PaperBroker(tmp_path / "paper.json"), view.queue,
                                      JSONLineJournal(tmp_path / "journal.jsonl"), trade_state=view.trade_state)
    view.snapshots = {"REAL": ({}, [], [])}  # Cold restart, as in the reported screenshot.
    view.orders_error = (400, END_OF_DAY)
    view.balance_error = None
    view.balance_nav = 49951941
    view.balance_available = 36391941
    position = {"id": "HDB-deal", "symbol": "HDB", "loanPackageId": "1", "openQuantity": 600,
                "tradeQuantity": 0, "costPrice": 22650, "marketPrice": 22600}
    def request(method, url, **kwargs):
        session.calls.append((method, url))
        assert method == "GET", "Account display must never send an order"
        endpoint = url.rsplit("/", 1)[-1]
        status, message = 200, ""
        if endpoint == "balances":
            payload = {"netAssetValue": view.balance_nav,
                       "stock": {"availableCash": view.balance_available, "totalCash": 36392140, "totalDebt": 0}}
            if view.balance_error:
                status, message = view.balance_error
        elif endpoint == "positions":
            payload = [position]
        elif endpoint == "orders":
            payload = [{"orderId": "236032", "symbol": "HDB", "side": "NB", "quantity": 600,
                        "fillQuantity": 600, "averagePrice": 22650, "orderStatus": "Filled", "loanPackageId": "1"}]
            if view.orders_error:
                status, message = view.orders_error
        elif endpoint == "ohlc":
            payload = {"t": [int(clock["now"])], "c": [23.1]}
        else:
            raise AssertionError(f"Unexpected read endpoint: {endpoint}")
        return SimpleNamespace(status_code=status, headers={}, text=message,
                               json=lambda: {"message": message} if status != 200 else payload)
    session.request = request
    class Label:
        def configure(self, **options):
            self.options = options
    for name in ("equity", "equity_title", "account", "pnl", "cash"):
        setattr(view, f"lbl_{name}", Label())
    return view, clock, broker_clock, session


def test_cold_restart_orders_400_keeps_money_and_holdings_visible_without_reconciling(closed_order_dashboard):
    view, _clock, _broker_clock, session = closed_order_dashboard
    ledger_before = [cycle.to_dict() for cycle in view.trade_state.list_cycles()]
    queue_before = [order.to_dict() for order in view.queue.list_all()]
    view._refresh_snapshots()
    view._paint_account()
    assert view.lbl_equity.options["text"] == "49,951,941 ₫", getattr(view, "_account_snapshot_faults", {})
    assert view.lbl_account.options["text"].endswith("36,391,941")
    assert view._account_display_snapshots["REAL"][1][0]["openQuantity"] == 600
    assert view._account_snapshot_faults["REAL"]["stage"] == "ORDERS_SNAPSHOT"
    # The partial display must never masquerade as a full trading snapshot.
    assert view.snapshots["REAL"] == ({}, [], [])
    assert [cycle.to_dict() for cycle in view.trade_state.list_cycles()] == ledger_before
    assert [order.to_dict() for order in view.queue.list_all()] == queue_before
    assert len(session.calls) == 4 and all(method == "GET" for method, _url in session.calls)
    assert view._account_close_quotes["HDB"]["price"] == 23.1
    with pytest.raises(BrokerSnapshotError, match="HTTP 400"):
        view.real.get_orders(force=True)
    with pytest.raises(BrokerSnapshotError, match="HTTP 400"):
        view.execution.account_snapshot("REAL")


def test_closed_nav_uses_dnse_close_and_refreshes_display_without_polling_orders(closed_order_dashboard):
    view, clock, broker_clock, session = closed_order_dashboard
    view.balance_nav = None
    view.balance_available = 36390023
    view.orders_error = None
    view._refresh_snapshots()
    view._paint_account()
    assert view.lbl_equity.options["text"] == "50,252,140 ₫"
    assert view.lbl_equity_title.options["text"] == "NAV ƯỚC TÍNH · API"
    assert sum(url.endswith("/orders") for _method, url in session.calls) == 1
    view.balance_nav = 50300000
    clock["now"] += 60
    broker_clock["now"] += 60
    view._refresh_snapshots()
    view._paint_account()
    assert view.lbl_equity.options["text"] == "50,300,000 ₫"
    assert view.snapshots["REAL"][0]["netAssetValue"] is None
    assert sum(url.endswith("/balances") for _method, url in session.calls) == 2
    assert sum(url.endswith("/positions") for _method, url in session.calls) == 2
    assert sum(url.endswith("/orders") for _method, url in session.calls) == 1
    assert view.snapshots["REAL"][1] == view._account_display_snapshots["REAL"][1]


def test_closed_nav_verifies_final_close_even_with_saved_session_ws(closed_order_dashboard):
    view, clock, _broker_clock, session = closed_order_dashboard
    view.balance_nav = None
    view.status["last_valid_ticks"] = {"HDB": {
        "symbol": "HDB", "price": 23.15, "timestamp": clock["now"], "source": "WS",
    }}
    view._refresh_snapshots()
    view._paint_account()
    assert view.lbl_equity.options["text"] == "50,252,140 ₫"
    assert any(url.endswith("/ohlc") for _method, url in session.calls)
    assert "giá đóng cửa DNSE" in view._account_money_hint()


@pytest.mark.parametrize("real_read_fails", [False, True])
def test_daily_close_for_paper_does_not_depend_on_real_holdings_or_saved_tick(closed_order_dashboard, real_read_fails):
    view, clock, _broker_clock, session = closed_order_dashboard
    view.balance_error = (503, "UNAVAILABLE") if real_read_fails else None
    view.orders_error = None
    original_snapshot = view.execution.account_snapshot
    position = dict(symbol="MSN", openQuantity=200, costPrice=70.9, marketPrice=72.2,
                    price_unit="BOARD")
    def snapshot(mode):
        if mode == "PAPER":
            return {"equity": 100_000_000}, [position], []
        balance, _positions, orders = original_snapshot(mode)
        return balance, [], orders
    view.execution.account_snapshot = snapshot
    view.execution.reconcile_external_sells = lambda *_: []
    view.status.update(symbol_phases={"MSN": "CLOSED"}, last_valid_ticks={"MSN": {
        "symbol": "MSN", "price": 72.2, "source": "REST", "timestamp": clock["now"]}})
    view._refresh_snapshots()
    assert view.snapshots["PAPER"][1] == [position]
    assert view._account_close_quotes["MSN"]["source"] == "CLOSE"
    calls = sum(url.endswith("/ohlc") for _method, url in session.calls)
    assert calls == 1
    clock["now"] += 1
    view._refresh_snapshots()
    assert sum(url.endswith("/ohlc") for _method, url in session.calls) == calls


def test_nav_button_forces_broker_reads_within_cache_interval(closed_order_dashboard):
    view, _clock, _broker_clock, session = closed_order_dashboard
    view.orders_error = None
    view._refresh_snapshots()
    before = len(view.scheduled)
    view._refresh_account_now()
    assert sum(url.endswith("/balances") for _method, url in session.calls) == 2
    assert sum(url.endswith("/positions") for _method, url in session.calls) == 2
    assert sum(url.endswith("/orders") for _method, url in session.calls) == 2
    assert len(view.scheduled) == before  # The button must not start a second polling loop.


def test_orders_recovery_replaces_partial_display_and_clears_fault(closed_order_dashboard):
    view, clock, broker_clock, _session = closed_order_dashboard
    view._refresh_snapshots()
    view.orders_error = None
    clock["now"] += 300
    broker_clock["now"] += 300
    view._refresh_snapshots()
    assert "REAL" not in view._account_snapshot_faults
    assert view.snapshots["REAL"][2][0]["orderId"] == "236032"
    assert view._account_display_snapshots["REAL"] == view.snapshots["REAL"]
    assert view.trade_state.get("HDB-REAL").open_quantity == 600


def test_bad_balance_does_not_fabricate_money_from_partial_orders(closed_order_dashboard):
    view, _clock, _broker_clock, _session = closed_order_dashboard
    view.balance_error = (503, "UNAVAILABLE")
    view._refresh_snapshots()
    view._paint_account()
    assert view.lbl_equity.options["text"] == "CHỜ TÀI KHOẢN"
    assert view._account_snapshot_faults["REAL"]["stage"] == "ACCOUNT_SNAPSHOT"
    assert not getattr(view, "_account_display_snapshots", {}).get("REAL")


def test_partial_display_keeps_unknown_order_unresolved_and_does_not_send(closed_order_dashboard):
    from viking_v2.models import OrderIntent
    view, _clock, _broker_clock, session = closed_order_dashboard
    intent = view.queue.add(OrderIntent.create("MSN", "BUY", 100, "MARKET", execution_mode="REAL"))
    view.queue._update(intent.id, status="UNKNOWN", handed_off_at=950)
    before = view.queue.get(intent.id).to_dict()
    view._refresh_snapshots()
    assert view.queue.get(intent.id).to_dict() == before
    assert view.real._account_poll_seconds == 5
    assert all(method == "GET" for method, _url in session.calls)
    assert view.snapshots["REAL"] == ({}, [], [])
    assert len(view.messages) == 1


@pytest.mark.parametrize("phase,error,balance_error", [
    ("CLOSED", (400, END_OF_DAY), None),
    ("OPEN", (400, END_OF_DAY), None),
    ("CALENDAR_UNKNOWN", (400, END_OF_DAY), None),
    ("CLOSED", (400, "INVALID_PARAMETER"), None),
    ("CLOSED", (503, END_OF_DAY), None),
    ("CLOSED", (400, END_OF_DAY), (503, "UNAVAILABLE")),
])
def test_end_of_day_telegram_refresh_only_quiets_confirmed_idle_pause(
    closed_order_dashboard, phase, error, balance_error,
):
    view, clock, broker_clock, session = closed_order_dashboard
    view.status["market_status"] = phase
    view.orders_error, view.balance_error = error, balance_error
    queue_before = [order.to_dict() for order in view.queue.list_all()]
    ledger_before = [cycle.to_dict() for cycle in view.trade_state.list_cycles()]
    view._refresh_snapshots()
    for delta in (600, 1800):
        clock["now"] += delta
        broker_clock["now"] += delta
        view._refresh_snapshots()
    quiet = phase == "CLOSED" and error == (400, END_OF_DAY) and balance_error is None
    assert bool(view.messages) is not quiet
    assert view.logs and "REAL" in view._account_snapshot_faults
    assert [order.to_dict() for order in view.queue.list_all()] == queue_before
    assert [cycle.to_dict() for cycle in view.trade_state.list_cycles()] == ledger_before
    assert all(method == "GET" for method, _url in session.calls)
    if quiet:
        assert view._account_display_snapshots["REAL"][1][0]["openQuantity"] == 600
        assert view.snapshots["REAL"] == ({}, [], [])


@pytest.mark.parametrize("phase,error,extra", [
    ("CLOSED", (400, END_OF_DAY), None),
    ("OPEN", (400, END_OF_DAY), None),
    ("CLOSED", (400, "INVALID_PARAMETER"), None),
    ("CLOSED", (503, "UNAVAILABLE"), None),
    ("CLOSED", (400, END_OF_DAY), "BALANCE"),
    ("CLOSED", (400, END_OF_DAY), "OTHER_REQUEST"),
    ("CLOSED", (400, END_OF_DAY), "RULE_ERROR"),
])
def test_end_of_day_warning_never_hides_other_faults(closed_order_dashboard, phase, error, extra):
    from copy import deepcopy
    view, clock, _broker_clock, _session = closed_order_dashboard
    view.orders_error = error
    view._refresh_snapshots()
    rest = deepcopy(view.real.api_health())
    status = {"heartbeat_at": clock["now"], "daemon_status": "RUNNING", "market_status": phase}
    failure = rest["snapshot_errors"]["orders"]
    status.update(error=failure["error"], cycle_error_context={"stage": "ACCOUNT_SNAPSHOT", "snapshot_error": failure})
    if extra == "BALANCE":
        rest["snapshot_errors"]["balance"] = {"endpoint": "GET /accounts/*/balances", "status": 503, "error": "UNAVAILABLE"}
    elif extra == "OTHER_REQUEST":
        rest.update(last_endpoint="GET /working-dates", last_status=500, last_error="OTHER_FAILURE")
    elif extra == "RULE_ERROR":
        status.update(error="Rule evaluation failed", cycle_error_context={"stage": "RULE_EVALUATION"})
    subject = DashboardPanelsMixin()
    subject.real = SimpleNamespace(api_health=lambda: rest, configured=lambda: True, has_trading_token=lambda: True)
    subject.mode, subject.symbol = view.mode, SimpleNamespace(get=lambda: "MSN")
    for name in ("title", "daemon", "core", "ws", "rest", "token", "trade"):
        label = SimpleNamespace(options={})
        label.configure = lambda _label=label, **kwargs: _label.options.update(kwargs)
        setattr(subject, f"preview_health_{name}", label)
    subject._refresh_api_health_panel(status)
    warning = phase == "CLOSED" and error == (400, END_OF_DAY) and extra is None
    assert subject.preview_health_title.options["text"] == ("HEALTH CẢNH BÁO" if warning else "HEALTH LỖI")
    if warning:
        assert subject.preview_health_rest.options["text"] == "API CUỐI NGÀY"
        subject._health_hint_status = lambda: status
        subject._quote_health_hint = lambda: "MSN"
        assert "đối soát lệnh chờ API hoạt động lại" in subject._api_health_hint()


def test_failed_later_balance_read_does_not_make_old_display_a_trading_snapshot(closed_order_dashboard):
    view, clock, broker_clock, _session = closed_order_dashboard
    view._refresh_snapshots()
    view.balance_error = (503, "UNAVAILABLE")
    clock["now"] += 300
    broker_clock["now"] += 300
    view._refresh_snapshots()
    view._paint_account()
    assert view.lbl_equity.options["text"] == "49,951,941 ₫"  # Retain the last displayed value.
    assert view._account_snapshot_faults["REAL"]["stage"] == "ACCOUNT_SNAPSHOT"
    assert view.snapshots["REAL"] == ({}, [], [])


@pytest.mark.parametrize("state", ["SENDING", "WORKING", "PARTIAL", "UNKNOWN", "CANCEL_PENDING", "REPLACE_PENDING"])
def test_unresolved_real_orders_keep_fast_closed_account_reads(state):
    assert account_poll_interval("CLOSED", [{"status": state, "execution_mode": "REAL"}]) == 5
    assert account_poll_interval("CLOSED", [SimpleNamespace(status=state, execution_mode="REAL")]) == 5
    assert account_poll_interval("CLOSED", [{"status": state, "execution_mode": "PAPER"}]) == 300


@pytest.mark.parametrize("phase", ["OPEN", "ATO", "ATC", "BREAK", "LUNCH", "UNKNOWN_EXCHANGE", "CALENDAR_LOADING", "CALENDAR_UNKNOWN"])
def test_only_known_closed_markets_can_use_idle_interval(phase):
    assert account_poll_interval(phase, []) == 5


def test_idle_policy_ignores_terminal_and_unsent_future_orders_not_unknown_broker_handoffs():
    for state in ("FILLED", "REJECTED", "FAILED", "CANCELLED", "EXPIRED", "PENDING", "WAITING_SETTLEMENT"):
        assert account_poll_interval("CLOSED", [{"status": state}]) == 300
    assert account_poll_interval("CLOSED", [{"status": "PENDING", "broker_order_id": "broker-1"}]) == 5
    assert account_poll_interval("CLOSED", None) == 5
    assert account_poll_interval("CLOSED", [], symbol_phases={"MSN": "CLOSED", "IDC": "OPEN"}) == 5
    assert account_poll_interval("CLOSED", [], symbol_phases={"MSN": "UNKNOWN_EXCHANGE"}) == 5


class Session:
    def __init__(self):
        self.calls, self.status, self.message = [], 200, ""
        self.payload, self.error = None, None

    def request(self, method, url, **kwargs):
        self.calls.append((method, url))
        if self.error:
            raise self.error
        payload = self.payload
        if payload is None:
            payload = {"stock": {"availableCash": 50_000_000}} if url.endswith("balances") else []
        if self.status != 200:
            payload = {"message": self.message}
        return SimpleNamespace(status_code=self.status, headers={}, text=self.message, json=lambda: payload)


@pytest.fixture
def broker(monkeypatch):
    monkeypatch.setattr(config, "HTTP_RETRIES", 0)
    clock, session = {"now": 1000.0}, Session()
    client = DNSEClient(api_key="FAKEKEY", api_secret="FAKESECRET", account_no="FAKEACCOUNT", session=session,
                        now=lambda: clock["now"])
    client.set_account_poll_interval(300)
    return client, session, clock


@pytest.mark.parametrize("method", ["get_balance", "get_positions", "get_orders"])
def test_idle_snapshot_success_is_cached_but_forced_preflight_always_reads(broker, method):
    client, session, clock = broker
    read = getattr(client, method)
    first = read()
    clock["now"] += 299
    assert read() == first and len(session.calls) == 1
    read(force=True)
    assert len(session.calls) == 2
    clock["now"] += 300
    read()
    assert len(session.calls) == 3


@pytest.mark.parametrize("method", ["get_balance", "get_positions", "get_orders"])
def test_failed_read_backoff_never_returns_previously_cached_success(broker, method):
    client, session, clock = broker
    read = getattr(client, method)
    read()
    session.status, session.message = 503, "SERVICE_UNAVAILABLE"
    clock["now"] += 300
    with pytest.raises(BrokerSnapshotError, match="HTTP 503"):
        read()
    calls = len(session.calls)
    for _ in range(5):
        clock["now"] += 1
        with pytest.raises(BrokerSnapshotError, match="SERVICE_UNAVAILABLE"):
            read()
    assert len(session.calls) == calls
    session.status = 200
    read(force=True)
    assert len(session.calls) == calls + 1
    assert not client.api_health()["snapshot_errors"]


def test_opening_market_shortens_idle_failure_backoff_and_clears_error_on_recovery(broker):
    client, session, clock = broker
    session.status, session.message = 401, "INVALID_SIGNATURE"
    with pytest.raises(BrokerSnapshotError):
        client.get_balance()
    failure = client.api_health()["snapshot_errors"]["balance"]
    assert failure["first_error_at"] == 1000 and failure["retry_at"] == 1300
    clock["now"] += 6
    client.set_account_poll_interval(5)
    session.status = 200
    assert client.get_balance()["stock"]["availableCash"] == 50_000_000
    assert len(session.calls) == 2 and not client.api_health()["snapshot_errors"]


def test_active_failure_retries_at_fast_interval_and_force_bypasses_it(broker):
    client, session, clock = broker
    client.set_account_poll_interval(5)
    session.status, session.message = 500, "FAILED"
    for seconds in (0, 1, 3):
        clock["now"] = 1000 + seconds
        with pytest.raises(BrokerSnapshotError):
            client.get_balance()
    assert len(session.calls) == 1
    with pytest.raises(BrokerSnapshotError):
        client.get_balance(force=True)
    assert len(session.calls) == 2
    clock["now"] += 5
    with pytest.raises(BrokerSnapshotError):
        client.get_balance()
    assert len(session.calls) == 3


def test_backoff_does_not_retain_a_new_traceback_on_every_daemon_loop(broker):
    client, session, _clock = broker
    session.status, session.message = 503, "UNAVAILABLE"
    with pytest.raises(BrokerSnapshotError):
        client.get_balance()
    original = client._snapshot_errors["balance"]["exception"]
    traceback = original.__traceback__
    for _ in range(20):
        with pytest.raises(BrokerSnapshotError) as caught:
            client.get_balance()
        assert caught.value is not original and caught.value.endpoint == original.endpoint
    assert original.__traceback__ is traceback and len(session.calls) == 1


@pytest.mark.parametrize("method", ["get_balance", "get_positions", "get_orders", "get_order_history"])
def test_http_failure_preserves_endpoint_cause_without_credentials(broker, method):
    client, session, _clock = broker
    session.status = 403
    session.message = 'INVALID_SIGNATURE FAKEKEY api_secret=FAKESECRET token=TOPSECRET eyJabc.def.ghi'
    args = ("2026-10-09", "2026-10-09") if method == "get_order_history" else ()
    with pytest.raises(BrokerSnapshotError) as caught:
        getattr(client, method)(*args)
    message = str(caught.value)
    assert "GET /accounts/*/" in message and "HTTP 403" in message and "INVALID_SIGNATURE" in message
    serialized = message + json.dumps(client.api_health())
    for value in ("FAKEACCOUNT", "FAKEKEY", "FAKESECRET", "TOPSECRET", "eyJabc.def.ghi"):
        assert value not in serialized


@pytest.mark.parametrize("method,payload", [
    ("get_balance", []), ("get_positions", {"positions": [], "total": 1}),
    ("get_orders", {"orders": "bad"}),
])
def test_malformed_success_is_still_an_account_failure(broker, method, payload):
    client, session, _clock = broker
    session.payload = payload
    with pytest.raises(BrokerSnapshotError, match="INVALID_RESPONSE"):
        getattr(client, method)()
    assert client.api_health()["snapshot_errors"]


def test_timeout_is_identified_and_secrets_and_multiline_payloads_are_safe(broker):
    client, session, _clock = broker
    session.error = requests.Timeout("Read timed out FAKESECRET\n forged log line")
    with pytest.raises(BrokerSnapshotError) as caught:
        client.get_balance()
    assert "MẠNG/TIMEOUT" in str(caught.value) and "timed out" in str(caught.value)
    assert "FAKESECRET" not in str(caught.value) and "\n" not in str(caught.value)
    assert "secret-value" not in safe_detail('Authorization: Bearer secret-value')
    assert "signed-value" not in safe_detail('X-Signature=signed-value')


def test_http_success_message_does_not_become_a_health_error(broker):
    client, session, _clock = broker
    session.payload = {"stock": {"availableCash": 50_000_000}, "message": "Success"}
    assert client.get_balance()["stock"]["availableCash"] == 50_000_000
    health = client.api_health()
    assert health["last_status"] == 200 and health["last_error"] == ""
    assert not health["snapshot_errors"]


@pytest.mark.parametrize("method,args", [
    ("get_stock_loan_packages", ("HDB",)),
    ("get_buying_power", ("HDB", "CASH", 22.4)),
])
def test_capital_read_errors_keep_http_and_reason_without_secrets(broker, method, args):
    client, session, _clock = broker
    session.status, session.message = 403, "INVALID_SIGNATURE FAKESECRET"
    with pytest.raises(BrokerSnapshotError) as caught:
        getattr(client, method)(*args)
    assert "HTTP 403" in str(caught.value) and "INVALID_SIGNATURE" in str(caught.value)
    assert "FAKESECRET" not in str(caught.value) and "FAKEACCOUNT" not in str(caught.value)


def test_failed_order_notice_names_the_broker_cause_not_a_generic_failure():
    view = DashboardActionsMixin()
    view.real = SimpleNamespace(api_key="FAKEKEY", api_secret="FAKESECRET", trading_token="FAKETOKEN")
    intent = SimpleNamespace(side="BUY", symbol="HDB")
    result = SimpleNamespace(status="REJECTED", error="", message="INSUFFICIENT_BUYING_POWER FAKESECRET")
    summary = view._broker_failure_summary("REAL", intent, result)
    assert "REAL BUY HDB" in summary and "REJECTED" in summary and "INSUFFICIENT_BUYING_POWER" in summary
    assert "FAKESECRET" not in summary


@pytest.fixture
def dashboard(monkeypatch, tmp_path):
    clock = {"now": 1000.0}
    monkeypatch.setattr("viking_v2.dashboard.actions.time.time", lambda: clock["now"])

    class ImmediateThread:
        def __init__(self, *, target, kwargs, daemon):
            self.target, self.kwargs = target, kwargs

        def start(self):
            self.target(**self.kwargs)

    monkeypatch.setattr("viking_v2.dashboard.actions.threading.Thread", ImmediateThread)
    view = DashboardActionsMixin()
    view.running, view._snapshot_busy = True, False
    view.settings = SimpleNamespace(rule_parameters={}, telegram_notifications={"system": True}, telegram_cooldown_minutes={"system": 30})
    view.rule_state = RuleStateStore(tmp_path / "rules.json")
    view.mode = SimpleNamespace(get=lambda: "REAL")
    view.status, view.orders, view.messages, view.logs, view.attempts, view.scheduled = {"market_status": "CLOSED"}, [], [], [], [], []
    view.bridge = SimpleNamespace(read_status=lambda: view.status)
    view.queue = SimpleNamespace(list_all=lambda: view.orders)
    view.real = SimpleNamespace(configured=lambda: True, api_key="PRIVATEKEY", api_secret="PRIVATESECRET",
                                set_account_poll_interval=lambda seconds: setattr(view, "interval", seconds))
    view.telegram = SimpleNamespace(notify_system_alert=lambda **kwargs: view.messages.append(kwargs))
    view.snapshots, view.histories = {"REAL": ({"old": True}, [], [])}, {}
    view.logger = SimpleNamespace(warning=lambda *args: view.logs.append(args), info=lambda *args: view.logs.append(args))
    view._log = lambda *args: view.logs.append(args)
    view._refresh_local = lambda: None
    view._post_ui = lambda callback: callback()
    view.after = lambda *args: view.scheduled.append(args)
    view.fail, view.reconcile_fail = True, False

    def snapshot(mode):
        view.attempts.append(mode)
        if mode == "REAL" and view.fail:
            raise BrokerSnapshotError("GET /accounts/*/balances · HTTP 503 · UNAVAILABLE PRIVATEKEY")
        return ({"new": True}, [], [])

    def reconcile(*args):
        if view.reconcile_fail:
            raise ValueError("cannot reconcile PRIVATESECRET")
        return []

    def submit(work):
        future = Future()
        try:
            future.set_result(work())
        except Exception as exc:
            future.set_exception(exc)
        return future

    view.execution = SimpleNamespace(account_snapshot=snapshot, reconcile_external_sells=reconcile)
    view._io_executor = SimpleNamespace(submit=submit)
    return view, clock


def test_idle_refresh_is_quiet_but_persistent_fault_alerts_with_reason_and_recovers(dashboard):
    view, clock = dashboard
    view._refresh_snapshots()
    assert view.interval == 300 and view.messages == [] and view.logs
    assert view.snapshots["REAL"][0] == {"old": True} and view.snapshots["PAPER"][0] == {"new": True}
    log_count = len(view.logs)
    for delta in (5, 300, 600, 900):
        clock["now"] = 1000 + delta
        view._refresh_snapshots()
    assert view.attempts.count("REAL") == 4 and view.attempts.count("PAPER") == 5
    assert len(view.logs) == log_count and len(view.messages) == 1
    message = view.messages[0]
    assert message["severity"] == "WARNING"
    assert "NGOÀI PHIÊN" in message["summary"] and "HTTP 503" in message["summary"] and "5 phút" in message["summary"]
    assert "PRIVATEKEY" not in message["summary"]
    assert all(seconds == 5000 for seconds, _callback in view.scheduled)
    clock["now"], view.fail = 2200, False
    view._refresh_snapshots()
    assert "REAL" not in view._account_snapshot_faults and view.snapshots["REAL"][0] == {"new": True}
    recovered_count = len(view.logs)
    clock["now"] += 300
    view._refresh_snapshots()
    assert len(view.logs) == recovered_count and recovered_count > log_count


def test_external_deal_warning_does_not_repeat_after_a_skipped_poll(dashboard):
    view, clock = dashboard
    view.fail = False
    view.status = {"market_status": "OPEN"}
    warning = {"status": "RECONCILE_REQUIRED", "symbol": "HDB", "trade_id": "HDB-NEW", "reason": "Ambiguous Deal"}
    view.execution.reconcile_external_sells = lambda *_args: [warning]
    view._refresh_snapshots()
    first = len(view.logs)
    clock["now"] += 1  # Throttled UI poll must not clear the warning episode.
    view._refresh_snapshots()
    clock["now"] += 5
    view._refresh_snapshots()
    assert len(view.logs) == first
    view.execution.reconcile_external_sells = lambda *_args: []
    clock["now"] += 5
    view._refresh_snapshots()
    view.execution.reconcile_external_sells = lambda *_args: [warning]
    clock["now"] += 5
    view._refresh_snapshots()
    assert len(view.logs) == first + 1  # A confirmed recovery can begin a new episode.


def test_order_worker_failure_reports_cause_and_schedules_retry_without_leaking_secrets(dashboard):
    view, _clock = dashboard
    view._order_worker_busy = False
    view._current_market_phase = lambda: "CLOSED"
    view.logger.error = lambda *args: view.logs.append(args)
    failed = Future()
    failed.set_exception(ValueError("RECONCILE_FAILED PRIVATESECRET"))
    view._io_executor.submit = lambda _work: failed
    view._process_orders()
    assert not view._order_worker_busy
    assert "RECONCILE_FAILED" in view.messages[0]["summary"]
    assert "PRIVATESECRET" not in str(view.messages) + str(view.logs)
    assert view.scheduled[-1][0] == 1000


@pytest.mark.parametrize("change", ["OPEN", "UNKNOWN"])
def test_opening_or_unresolved_order_wakes_idle_read_within_five_seconds(dashboard, change):
    view, clock = dashboard
    view._refresh_snapshots()
    clock["now"] += 5
    if change == "OPEN":
        view.status["market_status"] = "OPEN"
    else:
        view.orders.append({"status": "UNKNOWN", "execution_mode": "REAL"})
    view._refresh_snapshots()
    assert view.interval == 5 and view.attempts.count("REAL") == 2
    assert len(view.messages) == 1 and view.messages[0].get("severity", "ERROR") == "ERROR"
    assert "5 giây" in view.messages[0]["summary"]


def test_reconciliation_errors_are_not_mislabelled_or_throttled_as_idle_api_errors(dashboard):
    view, clock = dashboard
    view.fail, view.reconcile_fail = False, True
    view._refresh_snapshots()
    assert len(view.messages) == 1
    assert "đối soát giao dịch ngoài app" in view.messages[0]["summary"]
    assert "PRIVATESECRET" not in view.messages[0]["summary"]
    clock["now"] += 5
    view._refresh_snapshots()
    assert view.interval == 5 and view.attempts.count("REAL") == 2


def account_status(first_error_at=1000, *, last_endpoint="GET /accounts/*/balances", last_status=503):
    failure = {"endpoint": "GET /accounts/*/balances", "status": 503,
               "error": "GET /accounts/*/balances · HTTP 503 · SERVICE_UNAVAILABLE", "first_error_at": first_error_at}
    return {"error": "account failed", "cycle_error_context": {
        "stage": "ACCOUNT_SNAPSHOT", "execution_mode": "REAL", "snapshot_error": failure,
    }, "api_health": {"rest": {
        "total_requests": 1, "last_endpoint": last_endpoint, "last_status": last_status,
        "account_poll_seconds": 300, "snapshot_errors": {"balance": failure},
    }}}


@pytest.fixture
def ohlc_dashboard(dashboard):
    view, clock = dashboard
    view.settings = config.AppSettings(telegram_enabled=True, telegram_chat_id="OFFLINE").normalize()
    view.settings.telegram_notifications["system"] = True
    view.telegram = SimpleNamespace(chat_id="OFFLINE", notify_system_alert=lambda **kwargs: view.messages.append(kwargs) or True)
    row = dict(symbol="CTS", resolution="1D", endpoint="GET /price/ohlc", status=500,
               error="internal server error PRIVATEKEY", pending=True, episode="process:1",
               first_error_at=clock["now"], last_error_at=clock["now"])
    rest = dict(total_requests=1, last_status=500, last_endpoint="GET /price/ohlc",
                last_error=row["error"], ohlc={"CTS|1D": row})
    status = {"market_status": "OPEN", "api_health": {"rest": rest}}
    ui_rest = {}
    view.real.api_health = lambda: ui_rest
    view.real.configured = lambda: False
    return view, clock, status, row, ui_rest


def test_quote_health_uses_correct_endpoint_grace_and_one_recovery(ohlc_dashboard):
    view, clock, status, row, _ui = ohlc_dashboard
    row.update(symbol="IDC", resolution="QUOTE", endpoint="GET /price/IDC/quotes/latest")
    rest = status["api_health"]["rest"]
    rest.update(ohlc={}, quotes={"IDC|QUOTE": row}, last_endpoint=row["endpoint"])
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert view.messages == []
    clock["now"] += 15
    # Other account GETs succeeding must not clear IDC's failed read.
    rest.update(last_endpoint="GET /accounts/*/balances", last_status=200, last_error="")
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.messages) == 1 and "GET /price/IDC/quotes/latest" in view.messages[0]["summary"]
    assert "GET /price/ohlc" not in view.messages[0]["summary"]
    row.update(pending=False, status=200, error="", recovered_at=clock["now"])
    for _ in range(3):
        view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.messages) == 2 and view.messages[-1]["severity"] == "RECOVERED"


def test_quote_loss_without_a_fresh_trading_tick_reports_immediately(ohlc_dashboard):
    view, _clock, status, row, _ui = ohlc_dashboard
    row.update(symbol="IDC", resolution="QUOTE", endpoint="GET /price/IDC/quotes/latest")
    status["active_symbols"] = ["IDC"]
    status["api_health"]["rest"].update(ohlc={}, quotes={"IDC|QUOTE": row}, last_endpoint=row["endpoint"])
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.messages) == 1 and "MẤT DỮ LIỆU GIAO DỊCH" in view.messages[0]["summary"]


@pytest.mark.parametrize("seconds", [1, 7, 14.9])
def test_ohlc_quick_recovery_never_sends_failure_or_orphan_recovery(ohlc_dashboard, seconds):
    view, clock, status, row, _ui = ohlc_dashboard
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert view.messages == []
    clock["now"] += seconds
    row.update(pending=False, status=200, error="", recovered_at=clock["now"])
    status["api_health"]["rest"].update(last_status=200, last_error="")
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert view.messages == [] and view.rule_state.pending_telegram_notices() == []


def test_ohlc_alert_at_fifteen_seconds_then_one_recovery_and_new_episode(ohlc_dashboard):
    view, clock, status, row, _ui = ohlc_dashboard
    for seconds in (0, 1, 7, 14.9):
        clock["now"] = 1000 + seconds
        view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
        assert view.messages == []
    clock["now"] = 1015
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.messages) == 1 and view.messages[0]["severity"] == "ERROR"
    assert "CTS" in view.messages[0]["summary"] and "PRIVATEKEY" not in str(view.messages)
    row.update(pending=False, status=200, error="", recovered_at=1016)
    status["api_health"]["rest"].update(last_status=200, last_error="")
    clock["now"] = 1016
    for _ in range(3):
        view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.messages) == 2 and view.messages[1]["severity"] == "RECOVERED"
    # The system's ordinary 30-minute cooldown cannot suppress a fresh outage or its recovery.
    row.update(pending=True, status=500, error="unavailable", first_error_at=1017, episode="process:2")
    clock["now"] = 1032
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.messages) == 3 and view.messages[-1]["severity"] == "ERROR"


@pytest.mark.parametrize("critical", ["MISSING_BARS", "STALE_QUOTE", "AUTH"])
def test_ohlc_critical_data_and_auth_failures_do_not_wait_fifteen_seconds(ohlc_dashboard, critical):
    view, _clock, status, row, _ui = ohlc_dashboard
    if critical == "MISSING_BARS":
        status["api_health"]["ohlc_data_missing"] = ["CTS"]
    elif critical == "STALE_QUOTE":
        status["ticks"] = {"CTS": {"symbol": "CTS", "timestamp": 950, "price": 22, "stale": True}}
    else:
        row["status"] = 403
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.messages) == 1


def test_ohlc_unrelated_success_and_other_stream_recovery_cannot_hide_failure(ohlc_dashboard):
    from copy import deepcopy
    view, clock, status, row, ui = ohlc_dashboard
    other = deepcopy(row)
    other.update(symbol="MSN", pending=False, status=200, error="")
    rest = status["api_health"]["rest"]
    rest["ohlc"]["MSN|1D"] = other
    rest.update(last_endpoint="GET /accounts/*/balances", last_status=200, last_error="")
    clock["now"] = 1015
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.messages) == 1 and "CTS" in view.messages[0]["summary"]
    # UI and daemon have independent clients: daemon success cannot heal a UI failure.
    ui.update(total_requests=1, last_status=200, last_endpoint="GET /accounts/*/positions",
              ohlc={"CTS|1": {**row, "resolution": "1"}})
    row.update(pending=False, status=200, error="")
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.messages) == 3
    assert any("UI" in message["summary"] and message["severity"] == "ERROR" for message in view.messages)
    assert any("DAEMON" in message["summary"] and message["severity"] == "RECOVERED" for message in view.messages)


def test_failed_ohlc_notice_does_not_produce_recovery_and_is_discarded_when_stale(ohlc_dashboard):
    view, clock, status, row, _ui = ohlc_dashboard
    attempts = []
    view.telegram.notify_system_alert = lambda **kwargs: attempts.append(kwargs) and False
    clock["now"] = 1015
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(attempts) == 1 and len(view.rule_state.pending_telegram_notices()) == 1
    row.update(pending=False, status=200, error="")
    status["api_health"]["rest"].update(last_status=200, last_error="")
    clock["now"] = 1016
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(attempts) == 1 and view.rule_state.pending_telegram_notices() == []
    assert view.messages == []


def test_failed_ohlc_delivery_retries_and_recovery_failure_does_not_duplicate(ohlc_dashboard):
    view, clock, status, row, _ui = ohlc_dashboard
    view.telegram.notify_system_alert = lambda **_kwargs: False
    clock["now"] = 1015
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    view.telegram.notify_system_alert = lambda **kwargs: view.messages.append(kwargs) or True
    clock["now"] = 1075
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.messages) == 1
    row.update(pending=False, status=200, error="")
    status["api_health"]["rest"].update(last_status=200, last_error="")
    view.telegram.notify_system_alert = lambda **_kwargs: False
    clock["now"] = 1076
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.rule_state.pending_telegram_notices()) == 1
    view.telegram.notify_system_alert = lambda **kwargs: view.messages.append(kwargs) or True
    clock["now"] = 1136
    for _ in range(3):
        view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.messages) == 2 and view.messages[-1]["severity"] == "RECOVERED"


def test_ohlc_telegram_off_does_not_replay_an_old_outage(ohlc_dashboard):
    view, clock, status, row, _ui = ohlc_dashboard
    view.settings.telegram_enabled = False
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    clock["now"] = 1020
    view.settings.telegram_enabled = True
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert view.messages == []
    row.update(episode="process:2", first_error_at=1021)
    clock["now"] = 1036
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.messages) == 1


def test_ohlc_recovery_is_not_sent_to_a_new_destination(ohlc_dashboard):
    view, clock, status, row, _ui = ohlc_dashboard
    clock["now"] = 1015
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.messages) == 1
    view.telegram.chat_id = "DIFFERENT_CHAT"
    row.update(pending=False, status=200, error="", recovered_at=1016)
    status["api_health"]["rest"].update(last_status=200, last_error="")
    clock["now"] = 1016
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.messages) == 1


def test_ohlc_health_panel_keeps_stream_failure_after_unrelated_success(ohlc_dashboard):
    view, clock, status, row, _ui = ohlc_dashboard
    rest = status["api_health"]["rest"]
    rest.update(last_status=200, last_endpoint="GET /accounts/*/balances", last_error="")
    subject = DashboardPanelsMixin()
    subject.real = SimpleNamespace(api_health=lambda: {}, configured=lambda: True, has_trading_token=lambda: True)
    subject.mode, subject.symbol = view.mode, SimpleNamespace(get=lambda: "CTS")
    for name in ("title", "daemon", "core", "ws", "rest", "token", "trade"):
        label = SimpleNamespace(options={})
        label.configure = lambda _label=label, **kwargs: _label.options.update(kwargs)
        setattr(subject, f"preview_health_{name}", label)
    status.update(heartbeat_at=clock["now"], daemon_status="RUNNING")
    subject._refresh_api_health_panel(status)
    assert subject.preview_health_rest.options["text"] == "API LỖI"
    subject._health_hint_status = lambda: status
    subject._quote_health_hint = lambda: "CTS"
    assert "CTS 1D" in subject._api_health_hint()
    row.update(pending=False, status=200, error="")
    subject._refresh_api_health_panel(status)
    assert subject.preview_health_rest.options["text"] == "API OK"


def test_ohlc_real_client_retry_health_and_delivery_flow_offline(ohlc_dashboard, broker, monkeypatch):
    view, clock, status, _row, _ui = ohlc_dashboard
    client, session, _broker_clock = broker
    client._now = lambda: clock["now"]
    view.real = client
    status["api_health"] = {"rest": {}, "websocket": {"running": True}}
    session.status, session.message = 500, "internal server error FAKESECRET"
    def pause(delay):
        clock["now"] += delay
        view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    monkeypatch.setattr("viking_v2.connections.dnse.client.time.sleep", pause)
    assert client.get_ohlc("CTS", "1D", 1, 2) is None
    assert clock["now"] == 1007 and len(session.calls) == 4 and view.messages == []
    clock["now"] = 1015
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.messages) == 1 and "FAKESECRET" not in str(view.messages)
    clock["now"] = 1016
    session.status, session.payload = 200, {"t": [1], "c": [22]}
    assert client.get_ohlc("CTS", "1D", 1, 2) == session.payload
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert len(view.messages) == 2 and view.messages[-1]["severity"] == "RECOVERED"
    assert all(method == "GET" for method, _url in session.calls)


def test_ohlc_first_http_record_cannot_bypass_grace_before_stream_record_is_published(ohlc_dashboard):
    view, _clock, status, _row, _ui = ohlc_dashboard
    status["api_health"]["rest"]["ohlc"] = {}
    view._notify_system_health(status, "RUNNING", "OPEN", "REAL")
    assert view.messages == []


def test_general_health_does_not_bypass_idle_account_alert_delay(dashboard):
    view, clock = dashboard
    status = account_status()
    view._notify_system_health(status, "RUNNING", "CLOSED", "REAL")
    assert view.messages == []
    clock["now"] += 600
    view._notify_system_health(status, "RUNNING", "CLOSED", "REAL")
    assert len(view.messages) == 1 and view.messages[0]["severity"] == "WARNING"
    assert "HTTP 503" in view.messages[0]["summary"] and "SERVICE_UNAVAILABLE" in view.messages[0]["summary"]


@pytest.mark.parametrize("fault", [
    None, "OPEN", "UNKNOWN", "WORKING", "BALANCE", "OTHER_ENDPOINT", "SECDEF", "RULE_ERROR", "STALE", "SYMBOL_OPEN",
])
def test_end_of_day_telegram_health_keeps_genuine_faults_and_unresolved_orders(dashboard, fault):
    view, _clock = dashboard
    status = account_status(first_error_at=1, last_endpoint="GET /accounts/*/orders", last_status=400)
    rest = status["api_health"]["rest"]
    failure = status["cycle_error_context"]["snapshot_error"]
    failure.update(endpoint="GET /accounts/*/orders", status=400, error=END_OF_DAY)
    rest.update(last_error=END_OF_DAY, snapshot_errors={"orders": failure})
    daemon, phase = "RUNNING", "CLOSED"
    if fault == "OPEN":
        phase = "OPEN"
    elif fault in {"UNKNOWN", "WORKING"}:
        view.orders.append({"status": fault, "execution_mode": "REAL"})
    elif fault == "BALANCE":
        rest["snapshot_errors"]["balance"] = account_status(first_error_at=1)["cycle_error_context"]["snapshot_error"]
    elif fault == "OTHER_ENDPOINT":
        rest.update(last_endpoint="GET /working-dates", last_status=500, last_error="CALENDAR_FAILED")
    elif fault == "SECDEF":
        rest["secdef"] = {"IDC": dict(endpoint="GET /price/IDC/secdef", pending=True, status=500, error="Internal error")}
    elif fault == "RULE_ERROR":
        status.update(error="Rule evaluation failed", cycle_error_context={"stage": "RULE_EVALUATION"})
    elif fault == "STALE":
        daemon = "STALE"
    elif fault == "SYMBOL_OPEN":
        status["symbol_phases"] = {"MSN": "OPEN"}
    view._notify_system_health(status, daemon, phase, "REAL")
    assert bool(view.messages) is (fault is not None)
    if fault is None:
        # An unrelated successful quote read must not revive the closed-session alert.
        rest.update(last_endpoint="GET /price", last_status=200, last_error="")
        view._notify_system_health(status, daemon, phase, "REAL")
        assert view.messages == []


@pytest.mark.parametrize("fault", ["OPEN", "WORKING", "STALE", "CALENDAR", "OTHER_ENDPOINT"])
def test_idle_account_delay_cannot_hide_other_real_health_faults(dashboard, fault):
    view, _clock = dashboard
    status, daemon, phase = account_status(), "RUNNING", "CLOSED"
    if fault == "OPEN":
        phase = "OPEN"
    elif fault == "WORKING":
        view.orders.append({"status": "WORKING"})
    elif fault == "STALE":
        daemon = "STALE"
    elif fault == "CALENDAR":
        phase = "CALENDAR_UNKNOWN"
    else:
        status["api_health"]["rest"].update(last_endpoint="GET /working-dates", last_status=500)
    view._notify_system_health(status, daemon, phase, "REAL")
    assert len(view.messages) == 1 and view.messages[0].get("severity", "ERROR") == "ERROR"


def test_account_fault_in_health_is_not_overwritten_by_unrelated_success(dashboard):
    view, _clock = dashboard
    status = account_status(first_error_at=1, last_endpoint="GET /price", last_status=200)
    view._notify_system_health(status, "RUNNING", "CLOSED", "REAL")
    assert len(view.messages) == 1 and "HTTP 503" in view.messages[0]["summary"]


def test_health_hint_includes_actual_failure_and_retry_schedule_without_raw_secrets():
    subject = DashboardPanelsMixin()
    subject._quote_health_hint = lambda: "MSN · nguồn WS"
    subject._health_hint_status = lambda: account_status()
    subject.real = SimpleNamespace(api_health=lambda: {}, api_key="PRIVATEKEY")
    hint = subject._api_health_hint()
    assert "HTTP 503" in hint and "SERVICE_UNAVAILABLE" in hint and "5 phút" in hint
    assert "OTP: cần khi gửi/sửa/hủy" in hint


def test_health_copy_includes_ui_and_daemon_non_snapshot_errors_without_credentials():
    subject = DashboardPanelsMixin()
    subject._quote_health_hint = lambda: "MSN · ngoài phiên"
    subject._health_hint_status = lambda: {"market_status": "CLOSED", "api_health": {"rest": {
        "total_requests": 5, "last_status": 403, "last_endpoint": "GET /accounts/*/loan-packages",
        "last_error": "FORBIDDEN PRIVATEKEY",
    }}}
    ui = {"total_requests": 1, "last_status": 400, "last_endpoint": "GET /accounts/*/orders/history",
          "last_error": "HISTORY_UNAVAILABLE PRIVATESECRET"}
    subject.real = SimpleNamespace(api_health=lambda: ui, api_key="PRIVATEKEY", api_secret="PRIVATESECRET")
    captured, scheduled = [], []
    subject.clipboard_clear = lambda: captured.clear()
    subject.clipboard_append = captured.append
    subject.preview_health_hint = SimpleNamespace(configure=lambda **_options: None)
    subject.after = lambda delay, callback: scheduled.append((delay, callback))
    subject._copy_api_health_hint()
    text = captured[0]
    assert "UI · Lần REST gần nhất:" in text and "orders/history · HTTP 400" in text
    assert "DAEMON · Lần REST gần nhất:" in text and "loan-packages · HTTP 403" in text
    assert "PRIVATEKEY" not in text and "PRIVATESECRET" not in text
    assert len(scheduled) == 1
    # A recovered last request must not leave yesterday's failure in copied diagnostics.
    ui.update(last_status=200, last_error="")
    assert "UI · Lần REST gần nhất:" not in subject._api_health_hint()


def test_health_badge_remains_failed_after_unrelated_rest_success_until_account_recovers(dashboard):
    view, clock = dashboard
    subject = DashboardPanelsMixin()
    rest = account_status(last_endpoint="GET /price", last_status=200)["api_health"]["rest"]
    subject.real = SimpleNamespace(api_health=lambda: rest, configured=lambda: True, has_trading_token=lambda: True)
    subject.mode, subject.symbol = view.mode, SimpleNamespace(get=lambda: "MSN")
    for name in ("title", "daemon", "core", "ws", "rest", "token", "trade"):
        label = SimpleNamespace(options={})
        label.configure = lambda _label=label, **kwargs: _label.options.update(kwargs)
        setattr(subject, f"preview_health_{name}", label)
    status = {"heartbeat_at": clock["now"], "daemon_status": "RUNNING", "market_status": "CLOSED"}
    subject._refresh_api_health_panel(status)
    assert subject.preview_health_rest.options["text"] == "API LỖI"
    assert subject.preview_health_title.options["text"] == "HEALTH LỖI"
    rest["snapshot_errors"].clear()
    subject._refresh_api_health_panel(status)
    assert subject.preview_health_rest.options["text"] == "API OK"
    assert subject.preview_health_title.options["text"] == "HEALTH OK"


@pytest.mark.parametrize("origin", ["UI", "DAEMON"])
@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_secdef_health_survives_other_success_and_clears_only_on_own_recovery(ohlc_dashboard, origin, mode):
    view, clock, status, _row, ui_rest = ohlc_dashboard
    rest = status["api_health"]["rest"]
    rest.clear()
    source = ui_rest if origin == "UI" else rest
    row = dict(symbol="IDC", endpoint="GET /price/IDC/secdef", pending=True, status=500,
               error="Internal error PRIVATEKEY", last_request_at=clock["now"],
               last_latency_ms=123, cache_age_seconds=61)
    source.update(total_requests=2, last_status=200, last_endpoint="GET /accounts/*/balances",
                  last_error="", secdef={"IDC": row})
    view.mode.get = lambda: mode
    status.update(market_status="CLOSED", heartbeat_at=clock["now"], daemon_status="RUNNING")
    view._notify_system_health(status, "RUNNING", "CLOSED", mode)
    assert len(view.messages) == 1 and "IDC/secdef" in view.messages[0]["summary"]
    assert "PRIVATEKEY" not in view.messages[0]["summary"]
    row.update(last_latency_ms=456, cache_age_seconds=92)
    view._notify_system_health(status, "RUNNING", "CLOSED", mode)
    assert len(view.messages) == 1  # Diagnostic values must not create another alert.

    subject = DashboardPanelsMixin()
    subject.real = view.real
    subject.mode, subject.symbol = view.mode, SimpleNamespace(get=lambda: "IDC")
    subject._health_hint_status = lambda: status
    subject._quote_health_hint = lambda: "IDC"
    for name in ("title", "daemon", "core", "ws", "rest", "token", "trade"):
        label = SimpleNamespace(options={})
        label.configure = lambda _label=label, **kwargs: _label.options.update(kwargs)
        setattr(subject, f"preview_health_{name}", label)
    subject.real.configured = lambda: True
    subject.real.has_trading_token = lambda: True
    subject._refresh_api_health_panel(status)
    assert subject.preview_health_rest.options["text"] == "API LỖI"
    hint = subject._api_health_hint()
    assert f"{origin} · GET /price/IDC/secdef" in hint and "456ms" in hint
    assert "92s tại lần đọc" in hint and "PRIVATEKEY" not in hint
    row.update(pending=False, status=200, error="")
    subject._refresh_api_health_panel(status)
    assert subject.preview_health_rest.options["text"] == "API OK"
    assert "IDC/secdef" not in subject._api_health_hint()
    view._notify_system_health(status, "RUNNING", "CLOSED", mode)
    assert len(view.messages) == 1


def test_persistent_idle_warning_is_distinct_from_active_system_error():
    sent = []
    telegram = SimpleNamespace(send_message=lambda chat, message: sent.append(message) or True)
    service = SignalTelegramService(telegram, chat_id="OFFLINE")
    assert service.notify_system_alert(summary="HTTP 503", execution_mode="REAL", severity="WARNING")
    assert service.notify_system_alert(summary="HTTP 500", execution_mode="REAL")
    assert service.notify_system_alert(summary="HTTP 200", execution_mode="REAL", severity="RECOVERED")
    assert sent[0].startswith("🟡") and "CẢNH BÁO" in sent[0]
    assert sent[1].startswith("🔴") and "LỖI" in sent[1]
    assert sent[2].startswith("🟢") and "ĐÃ PHỤC HỒI" in sent[2] and len(sent[2].splitlines()) == 2
