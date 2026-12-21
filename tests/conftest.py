from __future__ import annotations

import uuid

import psycopg
import pytest
from pgserver import get_server

from agent_relay.db import PostgresStore


@pytest.fixture(scope="session")
def pg_server(tmp_path_factory: pytest.TempPathFactory):
    path = tmp_path_factory.mktemp("pgdata") / "cluster"
    return get_server(path, cleanup_mode="delete")


@pytest.fixture
def dsn(pg_server) -> str:
    database = f"agent_relay_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(pg_server.get_uri(), autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{database}"')
    url = pg_server.get_uri(database)
    PostgresStore(url).initialize()
    yield url
    with psycopg.connect(pg_server.get_uri(), autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
