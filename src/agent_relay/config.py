from __future__ import annotations

import os


DEFAULT_DATABASE_URL = "postgresql://postgres:postgres@localhost:5432/agent_relay"
DEFAULT_TEMPORAL_ADDRESS = "localhost:7233"
DEFAULT_TASK_QUEUE = "agent-relay-orders"
DEFAULT_PAYMENT_URL = "http://localhost:8090"
DEFAULT_NAMESPACE = "default"


def env(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value if value else default
