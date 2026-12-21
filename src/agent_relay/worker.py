from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import timedelta
from pathlib import Path

from temporalio.client import Client
from temporalio.worker import Worker

from .activities import ALL_ACTIVITIES, configure_runtime
from .chaos import ChaosController
from .config import (
    DEFAULT_DATABASE_URL,
    DEFAULT_PAYMENT_URL,
    DEFAULT_TASK_QUEUE,
    DEFAULT_TEMPORAL_ADDRESS,
    env,
)
from .db import PostgresStore
from .payment_client import HttpPaymentGateway
from .workflows import OrderWorkflow


async def run_worker(args: argparse.Namespace) -> None:
    store = PostgresStore(args.dsn)
    if args.init_db:
        store.initialize()

    configure_runtime(
        store,
        HttpPaymentGateway(args.payment_url),
        ChaosController(args.chaos_file),
    )

    client = await Client.connect(args.temporal_address, namespace=args.namespace)
    worker = Worker(
        client,
        task_queue=args.task_queue,
        workflows=[OrderWorkflow],
        activities=ALL_ACTIVITIES,
        # If a process dies, its sticky workflow task must return to the normal
        # queue quickly. The default is 10s; 2s keeps failover snappy.
        sticky_queue_schedule_to_start_timeout=timedelta(seconds=2),
    )

    if args.ready_file:
        Path(args.ready_file).write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "task_queue": args.task_queue,
                    "temporal": args.temporal_address,
                }
            )
        )

    await worker.run()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the Agent Relay Temporal worker")
    parser.add_argument(
        "--temporal-address", default=env("TEMPORAL_ADDRESS", DEFAULT_TEMPORAL_ADDRESS)
    )
    parser.add_argument("--namespace", default=env("TEMPORAL_NAMESPACE", "default"))
    parser.add_argument("--task-queue", default=env("TASK_QUEUE", DEFAULT_TASK_QUEUE))
    parser.add_argument("--dsn", default=env("DATABASE_URL", DEFAULT_DATABASE_URL))
    parser.add_argument("--payment-url", default=env("PAYMENT_URL", DEFAULT_PAYMENT_URL))
    parser.add_argument("--chaos-file", default=os.environ.get("AGENT_RELAY_CHAOS_FILE"))
    parser.add_argument("--ready-file", default=os.environ.get("AGENT_RELAY_READY_FILE"))
    parser.add_argument("--init-db", action="store_true")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    try:
        asyncio.run(run_worker(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
