# Agent Relay architecture

## One order, one workflow

`OrderWorkflow` is a Temporal workflow keyed by `order-<order_id>`. It executes
five activities in sequence:

| step | stub behaviour | durable side effect |
| --- | --- | --- |
| `validate_order` | checks positive quantity, amount, SKU | event log |
| `reserve_stock` | locks the SKU row and reserves units | `stock`, `stock_reservations` |
| `take_payment` | calls the mock payment service with the order key | `payment_charges` |
| `reconcile_receipt` | reads the charge back and checks amount/status | `orders.receipt_id` |
| `ship` | creates a shipment and completes the order | `shipments`, `orders` |

Temporal persists every activity result. If a worker dies, another worker
replays the workflow history and continues from the last recorded result.

## Failure matrix

| crash point | retry sees | result |
| --- | --- | --- |
| before payment request | no charge | one charge is created |
| payment committed, order not updated | existing charge for the key | same charge returned, then recorded |
| after payment recorded | existing order charge | no-op record, workflow continues |
| during stock reservation | existing reservation | no second reservation |
| after shipment created | existing shipment | same shipment returned |
| while a workflow task is waiting | Temporal history | workflow task is retried |

The payment service's `idempotency_key` primary key is the final arbiter. Two
concurrent retries can both call `charge`, but only one row can exist. The loser
reads the winner's row.

## Attention and resume

When an activity exhausts its retry policy, the workflow catches the
`ActivityError`, runs `report_order_error`, and waits:

```text
NEEDS_ATTENTION ── resume signal ──► retry the same step
```

The dashboard reads `orders.status`, `orders.current_step`, `orders.last_error`
and the event log. The Resume button signals the workflow identified by
`order-<order_id>`. The workflow does not restart from step one.

A deterministic failure (for example, an out-of-stock SKU) will return to
`NEEDS_ATTENTION` after another Resume until the underlying condition is fixed.

## Data model

- `orders` - current projection, one row per order
- `order_events` - append-only audit trail (step started/completed, error,
  resumed, payment recorded, receipt reconciled, completed)
- `stock` / `stock_reservations` - available/reserved counters and one
  reservation per order
- `shipments` - one shipment per order
- `payment_charges` - mock payment ledger, one row per idempotency key

## Chaos test mechanics

The worker reads a JSON control file at checkpoints. A checkpoint heartbeats,
atomically marks itself fired, writes a marker with a timestamp, and sends
`SIGKILL` to its own process. The pytest process waits for the marker, restarts
the worker, and waits for the order workflow to finish.

Each trial uses a fresh order. The first trial is forced to the
`take_payment:after_charge_before_record` checkpoint; the remaining trials pick
one of all instrumented checkpoints with a seeded RNG. Metrics are computed
from the payment ledger, the order projection, and the marker/result
timestamps.
