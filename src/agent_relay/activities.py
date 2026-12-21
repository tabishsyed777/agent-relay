from __future__ import annotations

from dataclasses import asdict, dataclass

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .chaos import ChaosController
from .db import PostgresStore
from .models import OrderRequest, ResumeRequest, StepError, payment_idempotency_key
from .payment_client import PaymentGateway


# Every point is instrumented with a heartbeat immediately before the optional
# kill. The chaos test selects one at random per trial.
CHAOS_POINTS: tuple[str, ...] = (
    "validate_order:start",
    "validate_order:done",
    "reserve_stock:start",
    "reserve_stock:done",
    "take_payment:before_charge",
    "take_payment:after_charge_before_record",
    "take_payment:after_record",
    "reconcile_receipt:start",
    "reconcile_receipt:done",
    "ship:start",
    "ship:after_complete",
)
CRITICAL_PAYMENT_POINT = "take_payment:after_charge_before_record"


@dataclass
class ActivityRuntime:
    store: PostgresStore
    payment: PaymentGateway
    chaos: ChaosController


_runtime: ActivityRuntime | None = None


def configure_runtime(
    store: PostgresStore, payment: PaymentGateway, chaos: ChaosController | None = None
) -> None:
    global _runtime
    _runtime = ActivityRuntime(store, payment, chaos or ChaosController(None))


def _rt() -> ActivityRuntime:
    if _runtime is None:
        raise RuntimeError("activity runtime is not configured")
    return _runtime


def _point(name: str, order_id: str) -> None:
    _rt().chaos.checkpoint(name, order_id)


@activity.defn
async def validate_order(order: OrderRequest) -> dict:
    rt = _rt()
    _point("validate_order:start", order.order_id)
    rt.store.mark_step_started(order.order_id, "validate_order")

    if order.quantity <= 0:
        raise ApplicationError(
            "quantity must be positive", type="InvalidOrder", non_retryable=True
        )
    if order.amount_cents <= 0:
        raise ApplicationError(
            "amount must be positive", type="InvalidOrder", non_retryable=True
        )
    if not order.order_id or not order.sku:
        raise ApplicationError(
            "order_id and sku are required", type="InvalidOrder", non_retryable=True
        )

    rt.store.mark_step_completed(order.order_id, "validate_order")
    _point("validate_order:done", order.order_id)
    return {"step": "validate_order", "ok": True}


@activity.defn
async def reserve_stock(order: OrderRequest) -> dict:
    rt = _rt()
    _point("reserve_stock:start", order.order_id)
    rt.store.mark_step_started(order.order_id, "reserve_stock")

    reserved = rt.store.reserve_stock(order.order_id, order.sku, order.quantity)
    if not reserved:
        raise ApplicationError(
            f"insufficient stock for {order.sku}",
            type="OutOfStock",
            non_retryable=True,
        )

    rt.store.mark_step_completed(order.order_id, "reserve_stock")
    _point("reserve_stock:done", order.order_id)
    return {"step": "reserve_stock", "ok": True}


@activity.defn
async def take_payment(order: OrderRequest) -> dict:
    rt = _rt()
    key = payment_idempotency_key(order.order_id)
    _point("take_payment:before_charge", order.order_id)
    rt.store.mark_step_started(order.order_id, "take_payment")

    receipt = await rt.payment.charge(key, order.order_id, order.amount_cents)

    # The charge is committed in the payment service, but nothing about it is
    # recorded on the order yet. A kill here is the dangerous case the design
    # exists for. The retry reuses `key` and gets the same receipt back.
    _point(CRITICAL_PAYMENT_POINT, order.order_id)

    rt.store.record_payment(order.order_id, receipt)
    rt.store.mark_step_completed(
        order.order_id, "take_payment", {"charge_id": receipt.charge_id}
    )
    _point("take_payment:after_record", order.order_id)
    return asdict(receipt)


@activity.defn
async def reconcile_receipt(order: OrderRequest) -> dict:
    rt = _rt()
    _point("reconcile_receipt:start", order.order_id)
    rt.store.mark_step_started(order.order_id, "reconcile_receipt")

    key = payment_idempotency_key(order.order_id)
    receipt = await rt.payment.get_charge(key)
    if receipt is None:
        raise ApplicationError(
            "payment receipt not found", type="ReceiptMismatch", non_retryable=True
        )
    if receipt.amount_cents != order.amount_cents:
        raise ApplicationError(
            "payment amount does not match order",
            type="ReceiptMismatch",
            non_retryable=True,
        )
    if receipt.status != "succeeded":
        raise ApplicationError(
            f"payment status is {receipt.status}",
            type="ReceiptMismatch",
            non_retryable=True,
        )

    rt.store.record_receipt(order.order_id, receipt.charge_id)
    rt.store.mark_step_completed(order.order_id, "reconcile_receipt")
    _point("reconcile_receipt:done", order.order_id)
    return {"step": "reconcile_receipt", "charge_id": receipt.charge_id}


@activity.defn
async def ship(order: OrderRequest) -> dict:
    rt = _rt()
    _point("ship:start", order.order_id)
    rt.store.mark_step_started(order.order_id, "ship")

    shipment = rt.store.create_shipment(order.order_id)
    order_row = rt.store.get_order(order.order_id)
    charge_id = order_row["payment_charge_id"] if order_row else None
    rt.store.mark_step_completed(
        order.order_id, "ship", {"shipment_id": shipment["shipment_id"]}
    )
    rt.store.mark_completed(order.order_id, charge_id, shipment["shipment_id"])
    _point("ship:after_complete", order.order_id)
    return {
        "step": "ship",
        "shipment_id": shipment["shipment_id"],
        "tracking_number": shipment["tracking_number"],
    }


@activity.defn
async def report_order_error(info: StepError) -> None:
    _rt().store.mark_error(info.order_id, info.step, info.error)


@activity.defn
async def mark_order_resumed(request: ResumeRequest) -> None:
    _rt().store.mark_resumed(request.order_id, request.note)


@activity.defn
async def mark_order_failed(info: StepError) -> None:
    _rt().store.mark_failed(info.order_id, info.step, info.error)


ALL_ACTIVITIES = [
    validate_order,
    reserve_stock,
    take_payment,
    reconcile_receipt,
    ship,
    report_order_error,
    mark_order_resumed,
    mark_order_failed,
]
