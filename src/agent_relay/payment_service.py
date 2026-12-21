from __future__ import annotations

import argparse
import hashlib
import os
from dataclasses import asdict
from typing import Any

import psycopg
import uvicorn
from fastapi import FastAPI, HTTPException
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from .config import DEFAULT_DATABASE_URL, env
from .models import PaymentReceipt


class PaymentConflict(Exception):
    pass


class ChargeRequest(BaseModel):
    idempotency_key: str = Field(min_length=1)
    order_id: str = Field(min_length=1)
    amount_cents: int = Field(gt=0)


class PaymentService:
    """Mock payment processor with a database-enforced idempotency boundary."""

    def __init__(self, dsn: str):
        self.dsn = dsn

    def _connect(self) -> psycopg.Connection:
        return psycopg.connect(self.dsn, row_factory=dict_row)

    def charge(self, idempotency_key: str, order_id: str, amount_cents: int) -> PaymentReceipt:
        charge_id = "ch_" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:24]
        with self._connect() as conn:
            with conn.transaction():
                # The insert is the serialization point. A concurrent or
                # post-crash retry with the same key waits and then no-ops.
                conn.execute(
                    """
                    INSERT INTO payment_charges
                        (idempotency_key, order_id, amount_cents, charge_id, status)
                    VALUES (%s, %s, %s, %s, 'succeeded')
                    ON CONFLICT DO NOTHING
                    """,
                    (idempotency_key, order_id, amount_cents, charge_id),
                )
                row = conn.execute(
                    "SELECT * FROM payment_charges WHERE idempotency_key = %s",
                    (idempotency_key,),
                ).fetchone()
                if row is None:
                    raise RuntimeError("charge insert was not visible")
                if row["order_id"] != order_id or row["amount_cents"] != amount_cents:
                    raise PaymentConflict(
                        "idempotency key reused with a different order or amount"
                    )
                return PaymentReceipt(
                    charge_id=row["charge_id"],
                    idempotency_key=row["idempotency_key"],
                    amount_cents=row["amount_cents"],
                    status=row["status"],
                )

    def get_charge(self, idempotency_key: str) -> PaymentReceipt | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM payment_charges WHERE idempotency_key = %s",
                (idempotency_key,),
            ).fetchone()
        if row is None:
            return None
        return PaymentReceipt(
            charge_id=row["charge_id"],
            idempotency_key=row["idempotency_key"],
            amount_cents=row["amount_cents"],
            status=row["status"],
        )


def create_payment_app(dsn: str) -> FastAPI:
    app = FastAPI(title="Agent Relay mock payment service")
    service = PaymentService(dsn)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        with service._connect() as conn:
            conn.execute("SELECT 1")
        return {"status": "ok"}

    @app.post("/v1/charges")
    def charge(body: ChargeRequest) -> dict[str, Any]:
        try:
            receipt = service.charge(
                body.idempotency_key, body.order_id, body.amount_cents
            )
        except PaymentConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return asdict(receipt)

    @app.get("/v1/charges/{idempotency_key}")
    def get_charge(idempotency_key: str) -> dict[str, Any]:
        receipt = service.get_charge(idempotency_key)
        if receipt is None:
            raise HTTPException(status_code=404, detail="charge not found")
        return asdict(receipt)

    return app


app = create_payment_app(env("DATABASE_URL", DEFAULT_DATABASE_URL))


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the mock payment service")
    parser.add_argument("--dsn", default=env("DATABASE_URL", DEFAULT_DATABASE_URL))
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8090")))
    args = parser.parse_args()
    uvicorn.run(create_payment_app(args.dsn), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
