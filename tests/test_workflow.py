from __future__ import annotations

import asyncio
import uuid

import pytest
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from agent_relay.activities import ALL_ACTIVITIES, configure_runtime
from agent_relay.chaos import ChaosController
from agent_relay.db import PostgresStore
from agent_relay.models import OrderRequest, PaymentReceipt
from agent_relay.payment_service import PaymentService
from agent_relay.workflows import OrderWorkflow


class DirectPaymentGateway:
    """Exercises the real idempotent payment transaction without an HTTP hop."""

    def __init__(self, dsn: str):
        self.service = PaymentService(dsn)

    async def charge(
        self, idempotency_key: str, order_id: str, amount_cents: int
    ) -> PaymentReceipt:
        return self.service.charge(idempotency_key, order_id, amount_cents)

    async def get_charge(self, idempotency_key: str) -> PaymentReceipt | None:
        return self.service.get_charge(idempotency_key)


def request(order_id: str, sku: str = "SKU-1") -> OrderRequest:
    return OrderRequest(
        order_id=order_id,
        customer_id="customer-1",
        sku=sku,
        quantity=2,
        amount_cents=2500,
    )


async def wait_for_status(
    store: PostgresStore, order_id: str, status: str, timeout: float = 15.0
) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        order = store.get_order(order_id)
        if order and order["status"] == status:
            return order
        await asyncio.sleep(0.05)
    raise AssertionError(f"{order_id} did not reach {status}: {store.get_order(order_id)}")


@pytest.mark.asyncio
async def test_workflow_runs_all_five_steps(dsn: str) -> None:
    env = await WorkflowEnvironment.start_time_skipping()
    try:
        store = PostgresStore(dsn)
        store.seed_stock("SKU-1", 10)
        order = request(f"wf-{uuid.uuid4().hex[:8]}")
        store.create_order(order)
        configure_runtime(store, DirectPaymentGateway(dsn), ChaosController(None))

        task_queue = f"test-{uuid.uuid4().hex[:8]}"
        async with Worker(
            env.client,
            task_queue=task_queue,
            workflows=[OrderWorkflow],
            activities=ALL_ACTIVITIES,
        ):
            result = await env.client.execute_workflow(
                OrderWorkflow.run,
                order,
                id=f"order-{order.order_id}",
                task_queue=task_queue,
            )

        assert result.status == "COMPLETED"
        assert result.charge_id
        assert result.shipment_id
        saved = store.get_order(order.order_id)
        assert saved["status"] == "COMPLETED"
        assert saved["current_step"] == "completed"
        assert saved["payment_charge_id"] == result.charge_id
        assert saved["receipt_id"] == result.charge_id
        assert saved["completed_at"] is not None
        steps = [
            event["step"]
            for event in store.list_events(order.order_id)
            if event["kind"] == "step_completed"
        ]
        assert set(steps) == {
            "validate_order",
            "reserve_stock",
            "take_payment",
            "reconcile_receipt",
            "ship",
        }
    finally:
        await env.shutdown()


@pytest.mark.asyncio
async def test_order_waits_for_resume_then_continues(dsn: str) -> None:
    env = await WorkflowEnvironment.start_time_skipping()
    try:
        store = PostgresStore(dsn)
        order = request(f"wf-resume-{uuid.uuid4().hex[:8]}", sku="SKU-OUT")
        store.create_order(order)
        configure_runtime(store, DirectPaymentGateway(dsn), ChaosController(None))

        task_queue = f"test-{uuid.uuid4().hex[:8]}"
        async with Worker(
            env.client,
            task_queue=task_queue,
            workflows=[OrderWorkflow],
            activities=ALL_ACTIVITIES,
        ):
            handle = await env.client.start_workflow(
                OrderWorkflow.run,
                order,
                id=f"order-{order.order_id}",
                task_queue=task_queue,
            )
            attention = await wait_for_status(
                store, order.order_id, "NEEDS_ATTENTION"
            )
            assert attention["current_step"] == "reserve_stock"
            assert "insufficient stock" in attention["last_error"]

            store.add_stock("SKU-OUT", 5)
            await handle.signal("resume", "stock refilled")
            result = await handle.result()

        assert result.status == "COMPLETED"
        assert store.get_order(order.order_id)["status"] == "COMPLETED"
        kinds = [event["kind"] for event in store.list_events(order.order_id)]
        assert "resumed" in kinds
    finally:
        await env.shutdown()
