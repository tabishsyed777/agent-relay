from __future__ import annotations

from agent_relay.db import PostgresStore
from agent_relay.models import OrderRequest, PaymentReceipt


def make_order(order_id: str = "o-store") -> OrderRequest:
    return OrderRequest(
        order_id=order_id,
        customer_id="c-1",
        sku="SKU-1",
        quantity=3,
        amount_cents=4200,
    )


def test_stock_reservation_is_idempotent(dsn: str) -> None:
    store = PostgresStore(dsn)
    store.seed_stock("SKU-1", 10)
    store.create_order(make_order())

    assert store.reserve_stock("o-store", "SKU-1", 3) is True
    assert store.reserve_stock("o-store", "SKU-1", 3) is True

    with store.connect() as conn:
        stock = conn.execute("SELECT * FROM stock WHERE sku = 'SKU-1'").fetchone()
        reservations = conn.execute("SELECT * FROM stock_reservations").fetchall()
    assert stock["available"] == 7
    assert stock["reserved"] == 3
    assert len(reservations) == 1


def test_payment_record_is_idempotent(dsn: str) -> None:
    store = PostgresStore(dsn)
    store.create_order(make_order("o-pay"))
    receipt = PaymentReceipt("ch_1", "order:o-pay:payment", 4200)

    store.record_payment("o-pay", receipt)
    store.record_payment("o-pay", receipt)

    order = store.get_order("o-pay")
    events = [e for e in store.list_events("o-pay") if e["kind"] == "payment_recorded"]
    assert order["payment_charge_id"] == "ch_1"
    assert order["payment_idempotency_key"] == "order:o-pay:payment"
    assert len(events) == 1


def test_attention_and_resume_are_visible_in_events(dsn: str) -> None:
    store = PostgresStore(dsn)
    store.create_order(make_order("o-error"))
    store.mark_error("o-error", "take_payment", "payment service timed out")

    order = store.get_order("o-error")
    assert order["status"] == "NEEDS_ATTENTION"
    assert order["attempts"] == 1
    assert "timed out" in order["last_error"]

    store.mark_resumed("o-error", "operator retried")
    order = store.get_order("o-error")
    assert order["status"] == "RUNNING"
    assert order["last_error"] is None
    kinds = [e["kind"] for e in store.list_events("o-error")]
    assert "resumed" in kinds


def test_shipment_creation_is_idempotent(dsn: str) -> None:
    store = PostgresStore(dsn)
    store.create_order(make_order("o-ship"))
    first = store.create_shipment("o-ship")
    second = store.create_shipment("o-ship")
    assert first["shipment_id"] == second["shipment_id"]


def test_concurrent_reservations(dsn: str) -> None:
    from concurrent.futures import ThreadPoolExecutor

    import pytest

    store = PostgresStore(dsn)
    store.seed_stock("SKU-1", 100)
    store.create_order(make_order("race"))
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(pool.map(lambda _: store.reserve_stock("race", "SKU-1", 3), range(8)))
    with store.connect() as conn:
        row = conn.execute("SELECT available FROM stock WHERE sku = 'SKU-1'").fetchone()
        assert row["available"] == 97
    with pytest.raises(ValueError):
        store.reserve_stock("race", "SKU-1", 2)
