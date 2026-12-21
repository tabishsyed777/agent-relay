from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

from .models import (
    WORKFLOW_STEPS,
    OrderRequest,
    OrderResult,
    ResumeRequest,
    StepError,
)


STEP_RETRY = RetryPolicy(
    initial_interval=timedelta(milliseconds=250),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=2),
    maximum_attempts=6,
    non_retryable_error_types=["InvalidOrder", "OutOfStock", "ReceiptMismatch"],
)


def _error_text(err: ActivityError) -> str:
    cause = err.cause
    if cause is None:
        return str(err)
    return f"{type(cause).__name__}: {cause}"


@workflow.defn
class OrderWorkflow:
    """One durable workflow per order.

    A step that exhausts its retries parks the workflow in
    ``NEEDS_ATTENTION`` instead of losing the order. An operator's Resume
    signal re-enters the same step; prior successful steps are never redone
    from the beginning, and payment always reuses the order's one key.
    """

    def __init__(self) -> None:
        self._resume_requested = False
        self._resume_note = ""
        self._awaiting_resume = False

    @workflow.signal
    def resume(self, note: str = "") -> None:
        self._resume_note = note
        self._resume_requested = True

    @workflow.query
    def awaiting_resume(self) -> bool:
        return self._awaiting_resume

    @workflow.run
    async def run(self, order: OrderRequest) -> OrderResult:
        charge_id: str | None = None
        shipment_id: str | None = None

        for step in WORKFLOW_STEPS:
            while True:
                try:
                    result = await workflow.execute_activity(
                        step,
                        order,
                        start_to_close_timeout=timedelta(seconds=30),
                        schedule_to_close_timeout=timedelta(minutes=2),
                        heartbeat_timeout=timedelta(seconds=2),
                        retry_policy=STEP_RETRY,
                        result_type=dict,
                    )
                    if step == "take_payment":
                        charge_id = result.get("charge_id")
                    if step == "ship":
                        shipment_id = result.get("shipment_id")
                    break
                except ActivityError as err:
                    self._awaiting_resume = True
                    error_text = _error_text(err)
                    await workflow.execute_activity(
                        "report_order_error",
                        StepError(order.order_id, step, error_text),
                        start_to_close_timeout=timedelta(seconds=10),
                        retry_policy=RetryPolicy(maximum_attempts=5),
                    )

                    await workflow.wait_condition(lambda: self._resume_requested)

                    self._resume_requested = False
                    self._awaiting_resume = False
                    note = self._resume_note
                    self._resume_note = ""
                    await workflow.execute_activity(
                        "mark_order_resumed",
                        ResumeRequest(order.order_id, note),
                        start_to_close_timeout=timedelta(seconds=10),
                        retry_policy=RetryPolicy(maximum_attempts=5),
                    )

        return OrderResult(
            order_id=order.order_id,
            status="COMPLETED",
            charge_id=charge_id,
            shipment_id=shipment_id,
        )
