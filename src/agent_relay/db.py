from __future__ import annotations

import hashlib
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .models import OrderRequest, PaymentReceipt


SCHEMA_PATH = Path(__file__).with_name("schema.sql")


class PostgresStore:
    """Small, explicit PostgreSQL repository used by activities and the dashboard.

    Every mutating method is idempotent. Temporal may retry an activity after a
    worker dies, so "at least once" execution must collapse to "exactly once"
    at the database boundary.
    """

    def __init__(self, dsn: str):
        self.dsn = dsn

    @contextmanager
    def connect(self) -> Iterator[psycopg.Connection]:
        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            yield conn

    def initialize(self) -> None:
        sql = SCHEMA_PATH.read_text()
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql)

    def seed_stock(self, sku: str, available: int) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO stock (sku, available)
                VALUES (%s, %s)
                ON CONFLICT (sku) DO NOTHING
                """,
                (sku, available),
            )

    def add_stock(self, sku: str, quantity: int) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO stock (sku, available)
                VALUES (%s, %s)
                ON CONFLICT (sku) DO UPDATE
                SET available = stock.available + EXCLUDED.available,
                    updated_at = now()
                """,
                (sku, quantity),
            )

    def create_order(self, request: OrderRequest) -> dict[str, Any]:
        with self.connect() as conn:
            with conn.transaction():
                inserted = conn.execute(
                    """
                    INSERT INTO orders
                        (order_id, customer_id, sku, quantity, amount_cents,
                         status, current_step)
                    VALUES (%s, %s, %s, %s, %s, 'PENDING', 'validate_order')
                    ON CONFLICT (order_id) DO NOTHING
                    RETURNING order_id
                    """,
                    (
                        request.order_id,
                        request.customer_id,
                        request.sku,
                        request.quantity,
                        request.amount_cents,
                    ),
                ).fetchone()
                if inserted:
                    conn.execute(
                        """
                        INSERT INTO order_events (order_id, step, kind, message, detail)
                        VALUES (%s, NULL, 'order_created', 'Order accepted', %s)
                        """,
                        (
                            request.order_id,
                            Jsonb(
                                {
                                    "customer_id": request.customer_id,
                                    "sku": request.sku,
                                    "quantity": request.quantity,
                                    "amount_cents": request.amount_cents,
                                }
                            ),
                        ),
                    )
        return self.get_order(request.order_id)

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM orders WHERE order_id = %s", (order_id,)
            ).fetchone()

    def list_orders(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return conn.execute(
                """
                SELECT * FROM orders
                ORDER BY
                    CASE status WHEN 'NEEDS_ATTENTION' THEN 0
                                WHEN 'RUNNING' THEN 1
                                WHEN 'PENDING' THEN 2
                                WHEN 'FAILED' THEN 3
                                ELSE 4 END,
                    updated_at DESC
                LIMIT %s
                """,
                (limit,),
            ).fetchall()

    def list_events(self, order_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return conn.execute(
                """
                SELECT * FROM order_events
                WHERE order_id = %s
                ORDER BY event_id DESC
                LIMIT %s
                """,
                (order_id, limit),
            ).fetchall()

    def _event(
        self,
        conn: psycopg.Connection,
        order_id: str,
        step: str | None,
        kind: str,
        message: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO order_events (order_id, step, kind, message, detail)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (order_id, step, kind, message, Jsonb(detail or {})),
        )

    def mark_step_started(self, order_id: str, step: str) -> None:
        with self.connect() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE orders
                    SET current_step = %s, status = 'RUNNING', updated_at = now()
                    WHERE order_id = %s AND status <> 'COMPLETED'
                    """,
                    (step, order_id),
                )
                self._event(conn, order_id, step, "step_started", f"{step} started")

    def mark_step_completed(
        self, order_id: str, step: str, detail: dict[str, Any] | None = None
    ) -> None:
        with self.connect() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE orders
                    SET current_step = %s, status = 'RUNNING', updated_at = now()
                    WHERE order_id = %s AND status <> 'COMPLETED'
                    """,
                    (step, order_id),
                )
                self._event(
                    conn,
                    order_id,
                    step,
                    "step_completed",
                    f"{step} completed",
                    detail,
                )

    def mark_error(self, order_id: str, step: str, error: str) -> None:
        with self.connect() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE orders
                    SET status = 'NEEDS_ATTENTION',
                        current_step = %s,
                        attempts = attempts + 1,
                        last_error = %s,
                        updated_at = now()
                    WHERE order_id = %s
                    """,
                    (step, error, order_id),
                )
                self._event(
                    conn,
                    order_id,
                    step,
                    "error",
                    error,
                    {"status": "NEEDS_ATTENTION"},
                )

    def mark_resumed(self, order_id: str, note: str = "") -> None:
        with self.connect() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE orders
                    SET status = 'RUNNING', last_error = NULL, updated_at = now()
                    WHERE order_id = %s AND status <> 'COMPLETED'
                    """,
                    (order_id,),
                )
                self._event(
                    conn,
                    order_id,
                    None,
                    "resumed",
                    note or "Operator resumed the order",
                )

    def record_payment(self, order_id: str, receipt: PaymentReceipt) -> None:
        with self.connect() as conn:
            with conn.transaction():
                row = conn.execute(
                    "SELECT payment_charge_id FROM orders WHERE order_id = %s FOR UPDATE",
                    (order_id,),
                ).fetchone()
                if row is None:
                    raise KeyError(f"unknown order {order_id}")
                existing = row["payment_charge_id"]
                if existing and existing != receipt.charge_id:
                    raise ValueError(
                        f"order {order_id} already has charge {existing}, "
                        f"refusing {receipt.charge_id}"
                    )
                if not existing:
                    conn.execute(
                        """
                        UPDATE orders
                        SET payment_idempotency_key = %s,
                            payment_charge_id = %s,
                            updated_at = now()
                        WHERE order_id = %s
                        """,
                        (receipt.idempotency_key, receipt.charge_id, order_id),
                    )
                    self._event(
                        conn,
                        order_id,
                        "take_payment",
                        "payment_recorded",
                        f"Charge {receipt.charge_id} recorded",
                        {
                            "charge_id": receipt.charge_id,
                            "amount_cents": receipt.amount_cents,
                        },
                    )

    def record_receipt(self, order_id: str, charge_id: str) -> None:
        with self.connect() as conn:
            with conn.transaction():
                row = conn.execute(
                    "SELECT receipt_id FROM orders WHERE order_id = %s FOR UPDATE",
                    (order_id,),
                ).fetchone()
                if row is None:
                    raise KeyError(f"unknown order {order_id}")
                if row["receipt_id"]:
                    return
                conn.execute(
                    """
                    UPDATE orders
                    SET receipt_id = %s, updated_at = now()
                    WHERE order_id = %s
                    """,
                    (charge_id, order_id),
                )
                self._event(
                    conn,
                    order_id,
                    "reconcile_receipt",
                    "receipt_reconciled",
                    f"Receipt matched charge {charge_id}",
                    {"charge_id": charge_id},
                )

    def reserve_stock(self, order_id: str, sku: str, quantity: int) -> bool:
        with self.connect() as conn:
            with conn.transaction():
                # Serialize retries before checking the reservation, including the first insert.
                order = conn.execute(
                    "SELECT sku, quantity FROM orders WHERE order_id = %s FOR UPDATE",
                    (order_id,),
                ).fetchone()
                if not order or quantity <= 0 or (order["sku"], order["quantity"]) != (sku, quantity):
                    raise ValueError("Reservation must match an existing order")
                existing = conn.execute(
                    "SELECT status FROM stock_reservations WHERE order_id = %s",
                    (order_id,),
                ).fetchone()
                if existing:
                    return existing["status"] in {"RESERVED", "SHIPPED"}

                stock = conn.execute(
                    "SELECT available FROM stock WHERE sku = %s FOR UPDATE",
                    (sku,),
                ).fetchone()
                if stock is None or stock["available"] < quantity:
                    return False

                conn.execute(
                    """
                    UPDATE stock
                    SET available = available - %s,
                        reserved = reserved + %s,
                        updated_at = now()
                    WHERE sku = %s
                    """,
                    (quantity, quantity, sku),
                )
                conn.execute(
                    """
                    INSERT INTO stock_reservations (order_id, sku, quantity)
                    VALUES (%s, %s, %s)
                    """,
                    (order_id, sku, quantity),
                )
                return True

    def create_shipment(self, order_id: str) -> dict[str, Any]:
        digest = hashlib.sha256(order_id.encode()).hexdigest()
        shipment_id = f"shp_{digest[:16]}"
        tracking = f"1Z{digest[:16].upper()}"
        with self.connect() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO shipments
                        (shipment_id, order_id, carrier, tracking_number)
                    VALUES (%s, %s, 'Agent Relay Express', %s)
                    ON CONFLICT (order_id) DO NOTHING
                    """,
                    (shipment_id, order_id, tracking),
                )
                row = conn.execute(
                    "SELECT * FROM shipments WHERE order_id = %s", (order_id,)
                ).fetchone()
                conn.execute(
                    """
                    UPDATE stock_reservations
                    SET status = 'SHIPPED', updated_at = now()
                    WHERE order_id = %s AND status = 'RESERVED'
                    """,
                    (order_id,),
                )
                return row

    def mark_completed(self, order_id: str, charge_id: str | None, shipment_id: str) -> None:
        with self.connect() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE orders
                    SET status = 'COMPLETED',
                        current_step = 'completed',
                        last_error = NULL,
                        payment_charge_id = COALESCE(payment_charge_id, %s),
                        shipment_id = %s,
                        completed_at = COALESCE(completed_at, now()),
                        updated_at = now()
                    WHERE order_id = %s
                    """,
                    (charge_id, shipment_id, order_id),
                )
                self._event(
                    conn,
                    order_id,
                    "ship",
                    "order_completed",
                    "Order shipped",
                    {"shipment_id": shipment_id, "charge_id": charge_id},
                )

    def mark_failed(self, order_id: str, step: str, error: str) -> None:
        with self.connect() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE orders
                    SET status = 'FAILED', current_step = %s, last_error = %s,
                        updated_at = now()
                    WHERE order_id = %s
                    """,
                    (step, error, order_id),
                )
                self._event(conn, order_id, step, "workflow_failed", error)
