from __future__ import annotations

import argparse
import asyncio
import uuid

from temporalio.client import Client

from .config import (
    DEFAULT_DATABASE_URL,
    DEFAULT_PAYMENT_URL,
    DEFAULT_TASK_QUEUE,
    DEFAULT_TEMPORAL_ADDRESS,
    env,
)
from .db import PostgresStore
from .models import OrderRequest, order_workflow_id
from .workflows import OrderWorkflow


async def run(args: argparse.Namespace) -> None:
    store = PostgresStore(args.dsn)
    store.initialize()
    store.seed_stock("SKU-1", 100)
    client = await Client.connect(args.temporal_address)

    for index in range(args.count):
        order_id = f"demo-{uuid.uuid4().hex[:10]}"
        request = OrderRequest(
            order_id=order_id,
            customer_id=f"customer-{index + 1}",
            sku="SKU-1",
            quantity=1,
            amount_cents=1999 + index * 500,
        )
        store.create_order(request)
        await client.start_workflow(
            OrderWorkflow.run,
            request,
            id=order_workflow_id(order_id),
            task_queue=args.task_queue,
        )
        print(f"started {order_id}")
    print(f"Open the dashboard and watch {args.count} order(s) move through the relay.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Start demo Agent Relay orders")
    parser.add_argument("--count", type=int, default=6)
    parser.add_argument("--dsn", default=env("DATABASE_URL", DEFAULT_DATABASE_URL))
    parser.add_argument(
        "--temporal-address", default=env("TEMPORAL_ADDRESS", DEFAULT_TEMPORAL_ADDRESS)
    )
    parser.add_argument("--task-queue", default=env("TASK_QUEUE", DEFAULT_TASK_QUEUE))
    parser.add_argument("--payment-url", default=env("PAYMENT_URL", DEFAULT_PAYMENT_URL))
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
