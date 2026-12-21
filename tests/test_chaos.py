from __future__ import annotations

import asyncio
import json
import math
import os
import random
import socket
import statistics
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row
from temporalio.testing import WorkflowEnvironment

from agent_relay.activities import CHAOS_POINTS, CRITICAL_PAYMENT_POINT
from agent_relay.config import DEFAULT_TASK_QUEUE
from agent_relay.db import PostgresStore
from agent_relay.models import OrderRequest
from agent_relay.workflows import OrderWorkflow


TRIALS = int(os.environ.get("AGENT_RELAY_CHAOS_TRIALS", "100"))
RUN_CHAOS = os.environ.get("AGENT_RELAY_CHAOS") == "1"

pytestmark = [
    pytest.mark.chaos,
    pytest.mark.skipif(
        not RUN_CHAOS,
        reason="set AGENT_RELAY_CHAOS=1 to run the worker-kill benchmark",
    ),
]

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC = PROJECT_ROOT / "src"


@dataclass
class Trial:
    index: int
    order_id: str
    kill_point: str
    killed_at: float
    completed_at: float | None
    recovery_seconds: float | None
    duplicate_charges: int
    status: str
    error: str | None = None


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return ordered[rank - 1]


def write_chaos_file(path: Path, order_id: str, kill_at: str, marker: Path) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(
            {
                "order_id": order_id,
                "kill_at": kill_at,
                "marker": str(marker),
                "fired": False,
            }
        )
    )
    os.replace(tmp, path)


def start_worker(
    *,
    temporal_address: str,
    task_queue: str,
    dsn: str,
    payment_url: str,
    chaos_file: Path,
    ready_file: Path,
    log_file: Path,
) -> subprocess.Popen:
    ready_file.unlink(missing_ok=True)
    env = os.environ.copy()
    env.update(
        {
            "PYTHONPATH": str(SRC),
            "TEMPORAL_ADDRESS": temporal_address,
            "TASK_QUEUE": task_queue,
            "DATABASE_URL": dsn,
            "PAYMENT_URL": payment_url,
            "AGENT_RELAY_CHAOS_FILE": str(chaos_file),
            "AGENT_RELAY_READY_FILE": str(ready_file),
        }
    )
    log = log_file.open("ab")
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "agent_relay.worker"],
            cwd=PROJECT_ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    finally:
        log.close()
    return proc


def stop_process(proc: subprocess.Popen | None, timeout: float = 10.0) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=timeout)


def wait_ready(ready_file: Path, proc: subprocess.Popen, log_file: Path, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if ready_file.exists():
            return
        if proc.poll() is not None:
            tail = ""
            if log_file.exists():
                tail = "\n".join(log_file.read_text(errors="replace").splitlines()[-30:])
            raise AssertionError(f"worker exited before ready:\n{tail}")
        time.sleep(0.05)
    raise AssertionError("worker did not become ready")


async def wait_for_marker(
    marker: Path, proc: subprocess.Popen, timeout: float = 60
) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if marker.exists():
            return json.loads(marker.read_text())
        if proc.poll() is not None:
            raise AssertionError("worker exited without writing a kill marker")
        await asyncio.sleep(0.05)
    raise AssertionError("timed out waiting for the worker kill")


async def wait_health(url: str, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    async with httpx.AsyncClient() as client:
        while time.monotonic() < deadline:
            try:
                response = await client.get(url, timeout=1)
                if response.status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.1)
    raise AssertionError(f"service did not become healthy: {url}")


def charge_count(dsn: str, order_id: str) -> int:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT count(*) AS n, count(DISTINCT charge_id) AS distinct_n "
            "FROM payment_charges WHERE order_id = %s",
            (order_id,),
        ).fetchone()
    return max(0, row["n"] - 1) + max(0, row["distinct_n"] - 1)


def render_report(trials: list[Trial], seed: int) -> str:
    recoveries = [t.recovery_seconds for t in trials if t.recovery_seconds is not None]
    median = statistics.median(recoveries) if recoveries else None
    p95 = percentile(recoveries, 95)
    slowest = max(recoveries) if recoveries else None
    duplicates = sum(t.duplicate_charges for t in trials)
    unfinished = [t for t in trials if t.status != "COMPLETED"]
    points: dict[str, list[float]] = {}
    for trial in trials:
        if trial.recovery_seconds is not None:
            points.setdefault(trial.kill_point, []).append(trial.recovery_seconds)

    def fmt(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.2f}s"

    lines = [
        "# Agent Relay chaos report",
        "",
        f"- Trials: **{len(trials)}** (seed `{seed}`)",
        f"- Kill points: **{len(points)}** distinct instrumented checkpoints",
        f"- Forced critical trial: `{CRITICAL_PAYMENT_POINT}` (charge committed, order not yet updated)",
        "",
        "## Required metrics",
        "",
        "| metric | result |",
        "| --- | ---: |",
        f"| Duplicate charges | **{duplicates}** |",
        f"| Unfinished orders | **{len(unfinished)}** |",
        f"| Recovery median | **{fmt(median)}** |",
        f"| Recovery slowest 5% (p95) | **{fmt(p95)}** |",
        f"| Slowest single recovery | {fmt(slowest)} |",
        "",
        "Recovery time is measured from the SIGKILL marker written by the worker "
        "to the client observing the workflow result.",
        "",
        "## Kill points",
        "",
        "| checkpoint | trials | median | max |",
        "| --- | ---: | ---: | ---: |",
    ]
    for point in sorted(points):
        values = points[point]
        lines.append(
            f"| `{point}` | {len(values)} | {fmt(statistics.median(values))} | "
            f"{fmt(max(values))} |"
        )
    if unfinished:
        lines.extend(["", "## Unfinished", ""])
        for trial in unfinished:
            lines.append(f"- `{trial.order_id}` at `{trial.kill_point}`: {trial.error}")
    if not points:
        lines.append("| _no completed trials_ | 0 | n/a | n/a |")
    lines.append("")
    return "\n".join(lines)


@pytest.mark.asyncio
async def test_worker_killed_at_100_random_points(dsn: str, tmp_path: Path) -> None:
    seed = int(os.environ.get("AGENT_RELAY_CHAOS_SEED", "20261222"))
    rng = random.Random(seed)
    trials_requested = TRIALS
    task_queue = f"{DEFAULT_TASK_QUEUE}-chaos-{uuid.uuid4().hex[:8]}"
    temporal = await WorkflowEnvironment.start_local()
    payment_proc: subprocess.Popen | None = None
    worker_proc: subprocess.Popen | None = None
    results: list[Trial] = []

    try:
        temporal_address = temporal.client.service_client.config.target_host
        store = PostgresStore(dsn)
        store.initialize()

        payment_port = free_port()
        payment_url = f"http://127.0.0.1:{payment_port}"
        payment_env = os.environ.copy()
        payment_env.update({"PYTHONPATH": str(SRC), "DATABASE_URL": dsn})
        payment_log = (tmp_path / "payment.log").open("ab")
        try:
            payment_proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "agent_relay.payment_service",
                    "--dsn",
                    dsn,
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(payment_port),
                ],
                cwd=PROJECT_ROOT,
                env=payment_env,
                stdout=payment_log,
                stderr=subprocess.STDOUT,
            )
        finally:
            payment_log.close()
        await wait_health(f"{payment_url}/healthz")

        chaos_file = tmp_path / "chaos.json"
        ready_file = tmp_path / "worker.ready"
        worker_log = tmp_path / "worker.log"
        write_chaos_file(chaos_file, "warmup", "none", tmp_path / "no-marker")

        worker_proc = start_worker(
            temporal_address=temporal_address,
            task_queue=task_queue,
            dsn=dsn,
            payment_url=payment_url,
            chaos_file=chaos_file,
            ready_file=ready_file,
            log_file=worker_log,
        )
        wait_ready(ready_file, worker_proc, worker_log)

        for index in range(trials_requested):
            order_id = f"chaos-{index:03d}-{uuid.uuid4().hex[:6]}"
            kill_point = CRITICAL_PAYMENT_POINT if index == 0 else rng.choice(CHAOS_POINTS)
            marker = tmp_path / f"kill-{index:03d}.json"
            write_chaos_file(chaos_file, order_id, kill_point, marker)

            request = OrderRequest(
                order_id=order_id,
                customer_id=f"customer-{index % 7}",
                sku="CHAOS-SKU",
                quantity=1,
                amount_cents=1000 + index,
            )
            store.seed_stock("CHAOS-SKU", 10_000)
            store.create_order(request)

            handle = await temporal.client.start_workflow(
                OrderWorkflow.run,
                request,
                id=f"order-{order_id}",
                task_queue=task_queue,
            )

            marker_data = await wait_for_marker(marker, worker_proc)
            killed_at = float(marker_data["killed_at"])
            assert marker_data["kill_point"] == kill_point
            worker_proc.wait(timeout=10)

            worker_proc = start_worker(
                temporal_address=temporal_address,
                task_queue=task_queue,
                dsn=dsn,
                payment_url=payment_url,
                chaos_file=chaos_file,
                ready_file=ready_file,
                log_file=worker_log,
            )
            wait_ready(ready_file, worker_proc, worker_log)

            error = None
            recovered_at = None
            try:
                await asyncio.wait_for(handle.result(), timeout=90)
                recovered_at = time.time()
            except Exception as exc:  # recorded as an unfinished order
                error = f"{type(exc).__name__}: {exc}"

            order = store.get_order(order_id) or {}
            results.append(
                Trial(
                    index=index,
                    order_id=order_id,
                    kill_point=kill_point,
                    killed_at=killed_at,
                    completed_at=recovered_at,
                    recovery_seconds=(
                        recovered_at - killed_at if recovered_at is not None else None
                    ),
                    duplicate_charges=charge_count(dsn, order_id),
                    status=order.get("status", "MISSING"),
                    error=error or order.get("last_error"),
                )
            )

        report = render_report(results, seed)
        (PROJECT_ROOT / "docs" / "chaos-report.md").write_text(report)
        (PROJECT_ROOT / "docs" / "chaos-report.json").write_text(
            json.dumps(
                {
                    "seed": seed,
                    "trials": [asdict(trial) for trial in results],
                },
                indent=2,
            )
        )
        print(report)

        assert len(results) == trials_requested
        assert any(trial.kill_point == CRITICAL_PAYMENT_POINT for trial in results)
        assert sum(trial.duplicate_charges for trial in results) == 0
        assert [trial for trial in results if trial.status != "COMPLETED"] == []
    finally:
        stop_process(worker_proc)
        stop_process(payment_proc)
        await temporal.shutdown()
