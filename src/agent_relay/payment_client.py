from __future__ import annotations

from typing import Protocol

import httpx

from .models import PaymentReceipt


class PaymentGateway(Protocol):
    async def charge(
        self, idempotency_key: str, order_id: str, amount_cents: int
    ) -> PaymentReceipt: ...

    async def get_charge(self, idempotency_key: str) -> PaymentReceipt | None: ...


class HttpPaymentGateway:
    """Client for the mock payment service.

    A timeout is deliberately ambiguous: the charge may have committed. The
    caller must retry with the same idempotency key rather than invent a new one.
    """

    def __init__(self, base_url: str, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    async def charge(
        self, idempotency_key: str, order_id: str, amount_cents: int
    ) -> PaymentReceipt:
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                f"{self.base_url}/v1/charges",
                json={
                    "idempotency_key": idempotency_key,
                    "order_id": order_id,
                    "amount_cents": amount_cents,
                },
            )
        if response.status_code == 409:
            raise ValueError(response.json().get("detail", "payment conflict"))
        response.raise_for_status()
        data = response.json()
        return PaymentReceipt(
            charge_id=data["charge_id"],
            idempotency_key=data["idempotency_key"],
            amount_cents=data["amount_cents"],
            status=data["status"],
        )

    async def get_charge(self, idempotency_key: str) -> PaymentReceipt | None:
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.get(f"{self.base_url}/v1/charges/{idempotency_key}")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        data = response.json()
        return PaymentReceipt(
            charge_id=data["charge_id"],
            idempotency_key=data["idempotency_key"],
            amount_cents=data["amount_cents"],
            status=data["status"],
        )
