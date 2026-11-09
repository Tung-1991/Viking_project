"""Related regression cases; fixtures and assertions are preserved."""
from __future__ import annotations

import pytest
from viking_v2.models import BrokerOrderResult, OrderIntent
from viking_v2.trading.orders import OrderQueue
from viking_v2.trading.state import TradeStateStore


# order queue
def test_local_zero_fill_result_is_retained_24_hours_from_completion(tmp_path):
    clock = [1000.0]
    queue = OrderQueue(tmp_path / "orders.json", now=lambda: clock[0])
    item = OrderIntent.create("CTS", "BUY", 500, "MARKET", source="BOT")
    item.created_at = clock[0]
    queue.add(item)
    assert queue.cancel_local(item.id)
    clock[0] += 86400 - 1
    queue.expire()
    assert queue.get(item.id)
    clock[0] += 1
    queue.expire()
    assert queue.get(item.id) is None


@pytest.mark.parametrize(
    ("order_type", "eligible", "blocked"),
    [
        ("MARKET", "OPEN", ["CLOSED", "ATO", "LUNCH", "ATC"]),
        ("LO", "OPEN", ["CLOSED", "ATO", "LUNCH", "ATC"]),
        ("ATO", "ATO", ["CLOSED", "OPEN", "LUNCH", "ATC"]),
        ("ATC", "ATC", ["CLOSED", "ATO", "OPEN", "LUNCH"]),
    ],
)
def test_order_types_release_only_in_exact_phase(tmp_path, order_type, eligible, blocked):
    for index, phase in enumerate(blocked):
        queue = OrderQueue(tmp_path / f"{order_type}-{index}.json")
        queue.add(OrderIntent.create("FPT", "BUY", 100, order_type, limit_price=100 if order_type == "LO" else 0))
        assert queue.claim_due(phase=phase, execution_mode="PAPER", token_ready=True) == []
    queue = OrderQueue(tmp_path / f"{order_type}-eligible.json")
    intent = queue.add(OrderIntent.create("FPT", "BUY", 100, order_type, limit_price=100 if order_type == "LO" else 0))
    due = queue.claim_due(phase=eligible, execution_mode="PAPER", token_ready=True)
    assert [row.id for row in due] == [intent.id]


def test_real_order_waits_for_token_without_being_sent(tmp_path):
    queue = OrderQueue(tmp_path / "orders.json")
    intent = queue.add(OrderIntent.create("FPT", "BUY", 100, "MARKET", execution_mode="REAL"))
    assert queue.claim_due(phase="OPEN", execution_mode="REAL", token_ready=False) == []
    assert queue.get(intent.id).status == "WAITING_TOKEN"
    assert queue.claim_due(phase="OPEN", execution_mode="REAL", token_ready=True)[0].status == "SENDING"


def test_claim_is_atomic_and_prevents_duplicate_send(tmp_path):
    queue = OrderQueue(tmp_path / "orders.json")
    queue.add(OrderIntent.create("FPT", "BUY", 100, "MARKET"))
    assert len(queue.claim_due(phase="OPEN", execution_mode="PAPER", token_ready=True)) == 1
    assert queue.claim_due(phase="OPEN", execution_mode="PAPER", token_ready=True) == []


def test_order_expires_after_24_hours(tmp_path):
    now = [1000.0]
    queue = OrderQueue(tmp_path / "orders.json", now=lambda: now[0])
    intent = OrderIntent.create("FPT", "BUY", 100, "LO", limit_price=99)
    intent.created_at = now[0]
    intent.expires_at = now[0] + 86400
    queue.add(intent)
    now[0] += 86401
    assert queue.claim_due(phase="OPEN", execution_mode="PAPER", token_ready=True) == []
    assert queue.get(intent.id).status == "EXPIRED"


def test_sell_waiting_for_t2_does_not_expire_after_24_hours(tmp_path):
    now = [1000.0]
    queue = OrderQueue(tmp_path / "orders-settlement.json", now=lambda: now[0])
    intent = OrderIntent.create("FPT", "SELL", 100, "MARKET")
    intent.created_at = now[0]
    intent.expires_at = now[0] + 86400
    intent.status = "WAITING_SETTLEMENT"
    intent.settlement_waited = True
    queue.add(intent)
    now[0] += 4 * 86400
    assert queue.expire() == []
    assert queue.get(intent.id).status == "WAITING_SETTLEMENT"


def test_outside_session_cache_survives_tet_until_first_eligible_session(tmp_path):
    now = [1000.0]
    queue = OrderQueue(tmp_path / "orders.json", now=lambda: now[0])
    intent = OrderIntent.create("FPT", "BUY", 100, "MARKET", defer_expiry_until_eligible=True)
    intent.created_at = now[0]
    intent.expires_at = now[0] + 86400
    queue.add(intent)
    now[0] += 7 * 86400
    assert queue.claim_due(phase="HOLIDAY", execution_mode="PAPER", token_ready=True) == []
    assert queue.get(intent.id).status == "PENDING"
    assert queue.claim_due(phase="OPEN", execution_mode="PAPER", token_ready=True)[0].id == intent.id


def test_unknown_transport_status_is_never_retried(tmp_path):
    queue = OrderQueue(tmp_path / "orders.json")
    intent = queue.add(OrderIntent.create("FPT", "BUY", 100, "MARKET"))
    claimed = queue.claim_due(phase="OPEN", execution_mode="PAPER", token_ready=True)[0]
    queue.finish(claimed, BrokerOrderResult(False, "UNKNOWN", error="ORDER_STATUS_UNKNOWN"))
    assert queue.get(intent.id).status == "UNKNOWN"
    assert queue.claim_due(phase="OPEN", execution_mode="PAPER", token_ready=True) == []


def test_unknown_buy_still_blocks_duplicate_until_reconciled(tmp_path):
    queue = OrderQueue(tmp_path / "orders.json")
    original = queue.add(OrderIntent.create("FPT", "BUY", 100, "MARKET"))
    queue._update(original.id, status="UNKNOWN", request_tag="V2:UNKNOWN:1")

    duplicate = OrderIntent.create("FPT", "BUY", 200, "MARKET")
    assert queue.add_unique(duplicate).id == original.id
    assert len(queue.list_all()) == 1


def test_real_and_paper_queue_state_are_separate(tmp_path):
    queue = OrderQueue(tmp_path / "orders.json")
    real = queue.add(OrderIntent.create("FPT", "BUY", 100, "MARKET", execution_mode="REAL"))
    paper = queue.add(OrderIntent.create("FPT", "BUY", 100, "MARKET", execution_mode="PAPER"))
    due = queue.claim_due(phase="OPEN", execution_mode="PAPER", token_ready=True)
    assert [row.id for row in due] == [paper.id]
    assert queue.get(real.id).status == "PENDING"


def test_queue_forgets_finished_orders_after_a_day_but_never_live_ones(tmp_path):
    """Every add rewrites the whole file, so the working set has to stay small.

    A finished order sticks around long enough for the dashboard to show it,
    then goes; order_history.csv and the journal keep the permanent record.
    """
    import time as _time
    from viking_v2.models import OrderIntent
    from viking_v2.trading.orders import OrderQueue

    clock = [_time.time()]
    queue = OrderQueue(tmp_path / "queue.json", now=lambda: clock[0])

    def put(order_id: str, status: str, hours_ago: float) -> None:
        intent = OrderIntent(
            id=order_id, symbol="HSG", side="BUY", quantity=100, order_type="MARKET",
        )
        intent.created_at = clock[0] - hours_ago * 3600
        intent.expires_at = clock[0] + 9999
        intent.status = status
        queue.add(intent)

    put("live-30h", "PENDING", 30)      # chưa xong, giữ bất kể tuổi
    put("done-1h", "FILLED", 1)         # vừa xong, dashboard còn cần
    put("done-20h", "CANCELLED", 20)
    put("done-30h", "FILLED", 30)       # quá một ngày, quên được
    put("done-70h", "EXPIRED", 70)

    queue.expire()
    kept = {order.id for order in queue.list_all()}
    assert kept == {"live-30h", "done-1h", "done-20h"}


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("status,filled", [("FILLED", 100), ("CANCELLED", 50), ("EXPIRED", 50)])
def test_completed_sell_survives_days_and_restart_until_its_trade_closes_without_resending(tmp_path, mode, status, filled):
    from copy import deepcopy
    import time
    clock = [time.time()]
    trades = TradeStateStore(tmp_path / "trades.json")
    trades.create("CTS", mode, trade_id="CTS-T", loan_package_id="1")
    trades.record_buy_fill("CTS-T", 300, 21.15)
    trades.record_sell_fill("CTS-T", filled, 21.55)
    queue = OrderQueue(tmp_path / "queue.json", now=lambda: clock[0], trade_state=trades)
    intent = OrderIntent("CTS-S1", "CTS", "SELL", 100, "MARKET", source="EM", execution_mode=mode,
        status=status, filled_quantity=filled, remaining_quantity=100-filled, trade_id="CTS-T", loan_package_id="1",
        details={"finished_at": clock[0] - 3 * 86400})
    queue.add(intent)
    before = deepcopy(intent.to_dict()), deepcopy(trades.get("CTS-T").to_dict())
    for _ in range(3):
        clock[0] += 86400
        queue = OrderQueue(tmp_path / "queue.json", now=lambda: clock[0],
                           trade_state=TradeStateStore(tmp_path / "trades.json"))
        assert queue.expire() == [] and queue.get(intent.id).to_dict() == before[0]
        assert queue.claim_due(phase="OPEN", execution_mode=mode, token_ready=True) == []
        assert queue.find_active("CTS", side="SELL", execution_mode=mode) == []
        assert queue.reserved_sell_quantity(OrderIntent("NEW", "CTS", "SELL", 100, "MARKET",
            trade_id="CTS-T", execution_mode=mode)) == 0
        assert trades.get("CTS-T").to_dict() == before[1]
    trades.record_sell_fill("CTS-T", trades.get("CTS-T").open_quantity, 21.6)
    assert trades.get("CTS-T").status == "CLOSED"
    assert queue.expire() == [] and queue.get(intent.id) is None
    assert trades.get("CTS-T").sold_quantity == 300


@pytest.mark.parametrize("mismatch", ["missing", "book", "symbol", "package", "unfilled"])
def test_old_sell_result_without_verified_open_parent_is_still_trimmed(tmp_path, mismatch):
    import time
    now = time.time()
    trades = TradeStateStore(tmp_path / "trades.json")
    trades.create("CTS", "REAL", trade_id="T", loan_package_id="1")
    trades.record_buy_fill("T", 300, 21.15)
    intent = OrderIntent("S", "CTS", "SELL", 100, "MARKET", status="FILLED", execution_mode="REAL",
        trade_id="T", filled_quantity=100, loan_package_id="1", details={"finished_at": now - 3*86400})
    if mismatch == "missing":
        intent.trade_id = "OLD-TRADE"
    elif mismatch == "book":
        intent.execution_mode = "PAPER"
    elif mismatch == "symbol":
        intent.symbol = "MSN"
    elif mismatch == "package":
        intent.loan_package_id = "2"
    else:
        intent.status, intent.filled_quantity = "CANCELLED", 0
    queue = OrderQueue(tmp_path / "queue.json", now=lambda: now, trade_state=trades)
    queue.add(intent)
    assert queue.expire() == [] and queue.get("S") is None


def test_execution_binds_queue_retention_to_its_same_durable_trade_store(tmp_path):
    from support.tests.execution.test_live_safety import service
    _engine, _broker, queue, trades, _rules = service(tmp_path)
    assert queue.trade_state is trades


def test_bot_off_blocks_cached_bot_buy_but_not_manual_buy_or_sell(tmp_path):
    queue = OrderQueue(tmp_path / "bot-off.json")
    bot_buy = queue.add(OrderIntent.create(
        "FPT", "BUY", 100, "MARKET", source="BOT",
    ))
    manual_buy = queue.add(OrderIntent.create(
        "MBB", "BUY", 100, "MARKET", source="MANUAL",
    ))
    sell = queue.add(OrderIntent.create(
        "VCB", "SELL", 100, "MARKET", source="EM", action="CLOSE",
    ))

    due = queue.claim_due(
        phase="OPEN", execution_mode="PAPER", token_ready=True,
        allow_bot_buys=False,
    )

    assert {item.id for item in due} == {manual_buy.id, sell.id}
    assert queue.get(bot_buy.id).status == "CANCELLED"


def test_cached_order_can_be_paused_resumed_edited_and_cancelled(tmp_path):
    queue = OrderQueue(tmp_path / "pause.json")
    intent = queue.add(OrderIntent.create("FPT", "BUY", 100, "LO", limit_price=10))

    assert queue.pause_local(intent.id).status == "PAUSED"
    assert queue.claim_due(
        phase="OPEN", execution_mode="PAPER", token_ready=True,
    ) == []
    edited = queue.replace_local(
        intent.id, quantity=200, limit_price=10.5,
        em_modes=["TP", "NORMAL"], sl_enabled=False,
        sl_mode="PERCENT", sl_value=3.5,
        tp_mode="PERCENT", tp_value=7.0,
    )
    assert edited.quantity == 200
    assert edited.em_modes == ["TP", "NORMAL"]
    assert edited.sl_enabled is False
    assert (edited.sl_mode, edited.sl_value) == ("PERCENT", 3.5)
    assert (edited.tp_mode, edited.tp_value) == ("PERCENT", 7.0)
    assert queue.resume_local(intent.id).status == "PENDING"
    assert queue.pause_local(intent.id).status == "PAUSED"
    assert queue.cancel_local(intent.id).status == "CANCELLED"


# queue cancel
def test_broker_cancel_is_distinct_from_local_cancel(tmp_path):
    queue = OrderQueue(tmp_path / "orders.json")
    intent = queue.add(OrderIntent.create("FPT", "BUY", 100, "MARKET", execution_mode="REAL"))
    queue._update(intent.id, status="WORKING", broker_order_id="88")
    assert queue.cancel_local(intent.id) is None
    cancelled = queue.mark_broker_cancelled(intent.id, "USER_CANCELLED_DNSE")
    assert cancelled.status == "CANCEL_PENDING"
    assert cancelled.result == "USER_CANCELLED_DNSE"


def test_cached_lo_can_be_replaced_before_submission(tmp_path):
    queue = OrderQueue(tmp_path / "orders.json")
    intent = queue.add(OrderIntent.create("FPT", "BUY", 100, "LO", limit_price=99))
    updated = queue.replace_local(intent.id, quantity=200, limit_price=101)
    assert updated is not None
    assert updated.quantity == 200
    assert updated.remaining_quantity == 200
    assert updated.limit_price == 101


def test_working_order_cannot_be_replaced_as_local_cache(tmp_path):
    queue = OrderQueue(tmp_path / "orders.json")
    intent = queue.add(OrderIntent.create("FPT", "BUY", 100, "LO", limit_price=99))
    queue._update(intent.id, status="WORKING", broker_order_id="88")
    assert queue.replace_local(intent.id, quantity=200, limit_price=101) is None
