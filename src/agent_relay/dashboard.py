from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any, Protocol

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from temporalio.client import Client

from .config import (
    DEFAULT_DATABASE_URL,
    DEFAULT_NAMESPACE,
    DEFAULT_TEMPORAL_ADDRESS,
    env,
)
from .db import PostgresStore
from .models import STEP_TITLES, WORKFLOW_STEPS, order_workflow_id


class ResumeSender(Protocol):
    async def resume(self, order_id: str, note: str) -> None: ...


class TemporalResumeSender:
    def __init__(self, address: str, namespace: str):
        self.address = address
        self.namespace = namespace
        self._client: Client | None = None

    async def _get_client(self) -> Client:
        if self._client is None:
            self._client = await Client.connect(
                self.address, namespace=self.namespace
            )
        return self._client

    async def resume(self, order_id: str, note: str) -> None:
        client = await self._get_client()
        handle = client.get_workflow_handle(order_workflow_id(order_id))
        await handle.signal("resume", note)


class ResumeBody(BaseModel):
    note: str = Field(default="", max_length=500)


def create_dashboard_app(
    store: PostgresStore,
    resumer: ResumeSender | None = None,
    templates_dir: Path | None = None,
) -> FastAPI:
    app = FastAPI(title="Agent Relay dashboard")
    from .access import OperatorAccess
    app.add_middleware(OperatorAccess)
    templates = Jinja2Templates(
        directory=str(templates_dir or Path(__file__).with_name("templates"))
    )
    app.state.store = store
    app.state.resumer = resumer

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context={
                "steps": [
                    {"key": step, "title": STEP_TITLES[step]}
                    for step in WORKFLOW_STEPS
                ]
            },
        )

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/orders")
    def orders() -> list[dict[str, Any]]:
        return store.list_orders()

    @app.get("/api/orders/{order_id}/events")
    def events(order_id: str) -> list[dict[str, Any]]:
        if store.get_order(order_id) is None:
            raise HTTPException(status_code=404, detail="order not found")
        return store.list_events(order_id)

    @app.post("/api/orders/{order_id}/resume")
    async def resume(order_id: str, body: ResumeBody) -> dict[str, str]:
        order = store.get_order(order_id)
        if order is None:
            raise HTTPException(status_code=404, detail="order not found")
        if order["status"] != "NEEDS_ATTENTION":
            raise HTTPException(
                status_code=409,
                detail=f"order is {order['status']}, not NEEDS_ATTENTION",
            )
        if resumer is None:
            raise HTTPException(status_code=503, detail="Temporal is not configured")
        try:
            await resumer.resume(order_id, body.note)
        except Exception as exc:  # Temporal connectivity / workflow-not-found
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"status": "resume requested"}

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Agent Relay dashboard")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    parser.add_argument("--dsn", default=env("DATABASE_URL", DEFAULT_DATABASE_URL))
    parser.add_argument(
        "--temporal-address", default=env("TEMPORAL_ADDRESS", DEFAULT_TEMPORAL_ADDRESS)
    )
    parser.add_argument("--namespace", default=env("TEMPORAL_NAMESPACE", DEFAULT_NAMESPACE))
    args = parser.parse_args()

    store = PostgresStore(args.dsn)
    resumer = TemporalResumeSender(args.temporal_address, args.namespace)
    app = create_dashboard_app(store, resumer)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
