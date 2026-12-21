# Agent Relay operations runbook

## An order is stuck in NEEDS_ATTENTION

1. Open the dashboard and read the order's `current_step` and last error.
2. Fix the external cause (restock the SKU, restore the payment service, and so
   on). Resume alone cannot fix a deterministic error.
3. Click **Resume**, or send the signal directly:

   ```bash
   temporal workflow signal \
     --workflow-id "order-<order_id>" \
     --name resume \
     --input '"stock refilled"'
   ```

4. The workflow re-enters the failed step. It does not replay the successful
   steps from the beginning.

## Verify there was no double charge

The payment key is deterministic and unique:

```sql
SELECT order_id, idempotency_key, charge_id, amount_cents, status
FROM payment_charges
WHERE order_id = '<order_id>';
```

There must be at most one row. The payment service's primary key on
`idempotency_key` makes a second insert impossible; a retry returns the same
`charge_id`.

## Inspect an order's event log

```sql
SELECT created_at, step, kind, message
FROM order_events
WHERE order_id = '<order_id>'
ORDER BY event_id;
```

Or call `GET /api/orders/<order_id>/events` on the dashboard.

## Worker died

Temporal owns recovery. Start another worker on the same task queue:

```bash
agent-relay-worker
```

Activities that were in flight are retried. Payment retries reuse the same
order key, so a crash between the charge and the order update is safe. The
chaos benchmark measures this path end to end.

## Reset a local demo

```bash
docker compose down -v
docker compose up --build -d
```
