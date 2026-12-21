from __future__ import annotations

from fastapi.testclient import TestClient

from agent_relay.dashboard import create_dashboard_app
from agent_relay.db import PostgresStore
from agent_relay.models import OrderRequest


class FakeResumer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def resume(self, order_id: str, note: str) -> None:
        self.calls.append((order_id, note))


def make_order(order_id: str) -> OrderRequest:
    return OrderRequest(order_id, "customer-1", "SKU-1", 1, 1500)


def test_dashboard_lists_orders_and_resumes_attention(dsn: str) -> None:
    store = PostgresStore(dsn)
    store.create_order(make_order("o-dash"))
    store.mark_error("o-dash", "take_payment", "payment service unavailable")
    resumer = FakeResumer()

    with TestClient(create_dashboard_app(store, resumer)) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "Agent Relay" in page.text
        assert "Resume" in page.text

        orders = client.get("/api/orders").json()
        assert orders[0]["order_id"] == "o-dash"
        assert orders[0]["status"] == "NEEDS_ATTENTION"

        response = client.post(
            "/api/orders/o-dash/resume", json={"note": "retry payment"}
        )
        assert response.status_code == 200
        assert resumer.calls == [("o-dash", "retry payment")]


def test_resume_rejects_order_that_is_not_waiting(dsn: str) -> None:
    store = PostgresStore(dsn)
    store.create_order(make_order("o-running"))
    resumer = FakeResumer()

    with TestClient(create_dashboard_app(store, resumer)) as client:
        response = client.post("/api/orders/o-running/resume", json={"note": ""})
    assert response.status_code == 409
    assert resumer.calls == []


def test_resume_reports_missing_temporal(dsn: str) -> None:
    store = PostgresStore(dsn)
    store.create_order(make_order("o-no-temporal"))
    store.mark_error("o-no-temporal", "ship", "carrier timeout")

    with TestClient(create_dashboard_app(store, None)) as client:
        response = client.post("/api/orders/o-no-temporal/resume", json={"note": ""})
    assert response.status_code == 503
