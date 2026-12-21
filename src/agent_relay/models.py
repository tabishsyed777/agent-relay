from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


WORKFLOW_STEPS: tuple[str, ...] = (
    "validate_order",
    "reserve_stock",
    "take_payment",
    "reconcile_receipt",
    "ship",
)

STEP_TITLES: dict[str, str] = {
    "validate_order": "Validate order",
    "reserve_stock": "Reserve stock",
    "take_payment": "Take payment",
    "reconcile_receipt": "Reconcile receipt",
    "ship": "Ship",
    "completed": "Completed",
}


def payment_idempotency_key(order_id: str) -> str:
    """One stable idempotency key for the lifetime of an order's payment."""
    return f"order:{order_id}:payment"


def order_workflow_id(order_id: str) -> str:
    return f"order-{order_id}"


@dataclass
class OrderRequest:
    order_id: str
    customer_id: str
    sku: str
    quantity: int
    amount_cents: int


@dataclass
class PaymentReceipt:
    charge_id: str
    idempotency_key: str
    amount_cents: int
    status: str = "succeeded"


@dataclass
class OrderResult:
    order_id: str
    status: str
    charge_id: str | None = None
    shipment_id: str | None = None


@dataclass
class StepError:
    order_id: str
    step: str
    error: str
    attempts: int = 1


@dataclass
class ResumeRequest:
    order_id: str
    note: str = ""


@dataclass
class StepResult:
    step: str
    ok: bool = True
    detail: dict[str, Any] = field(default_factory=dict)
