from __future__ import annotations

from .config import DEFAULT_DATABASE_URL, env
from .db import PostgresStore


def main() -> None:
    dsn = env("DATABASE_URL", DEFAULT_DATABASE_URL)
    store = PostgresStore(dsn)
    store.initialize()
    for sku, quantity in (("SKU-1", 50), ("SKU-2", 25), ("SKU-3", 10)):
        store.seed_stock(sku, quantity)
    print(f"Agent Relay schema ready at {dsn}")


if __name__ == "__main__":
    main()
