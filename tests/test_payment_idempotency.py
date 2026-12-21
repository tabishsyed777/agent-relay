from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg.rows import dict_row

from agent_relay.payment_service import PaymentConflict, PaymentService


def charge_rows(dsn: str, key: str) -> list[dict]:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        return conn.execute(
            "SELECT * FROM payment_charges WHERE idempotency_key = %s", (key,)
        ).fetchall()


def test_retry_returns_same_charge_and_never_inserts_twice(dsn: str) -> None:
    service = PaymentService(dsn)
    first = service.charge("order:o-1:payment", "o-1", 1299)
    second = service.charge("order:o-1:payment", "o-1", 1299)
    third = service.charge("order:o-1:payment", "o-1", 1299)

    assert first == second == third
    rows = charge_rows(dsn, "order:o-1:payment")
    assert len(rows) == 1
    assert rows[0]["charge_id"] == first.charge_id


def test_concurrent_retries_still_create_one_charge(dsn: str) -> None:
    service = PaymentService(dsn)

    def charge() -> str:
        return service.charge("order:o-concurrent:payment", "o-concurrent", 5000).charge_id

    with ThreadPoolExecutor(max_workers=12) as pool:
        charge_ids = list(pool.map(lambda _: charge(), range(24)))

    assert len(set(charge_ids)) == 1
    assert len(charge_rows(dsn, "order:o-concurrent:payment")) == 1


def test_same_key_with_different_amount_is_rejected(dsn: str) -> None:
    service = PaymentService(dsn)
    service.charge("order:o-conflict:payment", "o-conflict", 1000)
    with pytest.raises(PaymentConflict):
        service.charge("order:o-conflict:payment", "o-conflict", 2000)
    assert len(charge_rows(dsn, "order:o-conflict:payment")) == 1
