# Agent Relay chaos report

- Trials: **100** (seed `20261222`)
- Kill points: **11** distinct instrumented checkpoints
- Forced critical trial: `take_payment:after_charge_before_record` (charge committed, order not yet updated)

## Required metrics

| metric | result |
| --- | ---: |
| Duplicate charges | **0** |
| Unfinished orders | **0** |
| Recovery median | **5.43s** |
| Recovery slowest 5% (p95) | **6.90s** |
| Slowest single recovery | 8.95s |

Recovery time is measured from the SIGKILL marker written by the worker to the client observing the workflow result.

## Kill points

| checkpoint | trials | median | max |
| --- | ---: | ---: | ---: |
| `reconcile_receipt:done` | 11 | 6.01s | 6.60s |
| `reconcile_receipt:start` | 11 | 5.15s | 7.10s |
| `reserve_stock:done` | 8 | 5.29s | 5.76s |
| `reserve_stock:start` | 9 | 5.25s | 5.90s |
| `ship:after_complete` | 10 | 4.83s | 5.17s |
| `ship:start` | 7 | 4.96s | 5.25s |
| `take_payment:after_charge_before_record` | 3 | 6.13s | 6.32s |
| `take_payment:after_record` | 10 | 6.29s | 7.24s |
| `take_payment:before_charge` | 2 | 5.06s | 5.18s |
| `validate_order:done` | 16 | 6.02s | 8.95s |
| `validate_order:start` | 13 | 5.52s | 6.23s |
