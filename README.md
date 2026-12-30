# Agent Relay

<!-- LIVE_SITE_OVERVIEW:START -->
## Live Demo & Web Showcase

> **Live Site:** [https://tabishsyed777.github.io/agent-relay/](https://tabishsyed777.github.io/agent-relay/)  
> *When systems fail, your business keeps moving.*

This repository includes a self-contained, zero-build static web showcase published automatically to **GitHub Pages** from [`site/`](site/) via [`.github/workflows/pages.yml`](.github/workflows/pages.yml).

### What's Inside the Live Page
- **Interactive Experience:** 5-step order pipeline simulator with forced `SIGKILL` payment-window replay, operator resume console, and real `docs/chaos-report.md` recovery latencies across 11 checkpoints (100 failures, 0 duplicate charges, 5.43s median recovery).
- **Architecture & Capabilities:** Animated end-to-end SVG pipeline diagram, core engineering guarantees, and intended buyer/user personas.
- **Transparent Readiness & Quickstart:** Clear separation between verified local/benchmark evidence and remaining production milestones, plus copyable CLI setup commands.
- **Production Frontend Standards:** Responsive desktop/tablet/mobile layout, `prefers-reduced-motion` support, light/dark readability, OpenGraph & Twitter Card metadata, canonical URL, inline SVG favicon, `robots.txt`, and optimized portrait loading (`loading="lazy"`, `decoding="async"`).
- **Important Disclosure:** The GitHub Pages site runs entirely client-side as an interactive browser demo backed by real repository artifacts and rule models. Run the Python stack locally (see below) for full backend execution.

### Deployment & Verification
- **Source:** `site/index.html`, `site/assets/tabish-syed.jpg`, `site/robots.txt`, `site/.nojekyll`
- **CI/CD:** `.github/workflows/pages.yml` deploys automatically on pushes to `main` touching `site/**` or the workflow file (`workflow_dispatch` supported).
- **Manual Redeploy:** `gh workflow run pages.yml -R tabishsyed777/agent-relay --ref main`

### About the Founder
**Tabish Syed** — AI Agent Architect · Founder of Agent Relay  
- **Phone:** [+91 78750 12501](tel:+917875012501)  
- **Email:** [tabishsyed05@gmail.com](mailto:tabishsyed05@gmail.com?subject=Inquiry%20%E2%80%94%20Agent%20Relay)  
- **LinkedIn:** [linkedin.com/in/tabish-syed-52970325b](https://www.linkedin.com/in/tabish-syed-52970325b/)

---
<!-- LIVE_SITE_OVERVIEW:END -->


An order worker dies after a payment clears but before the order record changes. Should the next worker charge again? Agent Relay looks up the original receipt and resumes the order.

**Python  ·  temporal  ·  postgresql**   |   Local prototype   |   [Tests](tests/)

### What to try

Start with the [crash report](docs/chaos-report.md). In a recorded run of 100 worker failures, all orders finished with zero duplicate charges and a median recovery time of 5.43 seconds.

> **Before using real data**  
> Payment and inventory have different guarantees. Concurrent retries can still reserve stock twice. Keep the unauthenticated operator console on localhost. Docker startup was not verified in the release checks.

## Stack

- **Temporal + Python** for durable workflow execution, activity retries and
  operator resume signals
- **PostgreSQL** for order state, an append-only event log, stock reservations,
  shipments, and the mock payment ledger
- **FastAPI** for the mock payment service and the operations dashboard
- **pytest + pgserver + Temporal test server** for tests, including a real
  worker-kill chaos benchmark

## How the mock ledger handles a retried payment

Every order has exactly one payment idempotency key:

```python
payment_idempotency_key(order_id) == f"order:{order_id}:payment"
```

The mock payment service stores it as the **primary key** of
`payment_charges`. `take_payment` always sends that same key. A retry after a
crash therefore enters the payment service with the key already committed and
gets the original charge back; it never creates a second one.

The dangerous window is handled explicitly:

1. payment service commits the charge;
2. worker is killed **after the charge, before the order row records it**;
3. Temporal retries the activity;
4. the retry reuses the key, receives the same receipt, and only then records it.

The chaos test forces a kill at exactly that checkpoint, in addition to 99
randomly selected checkpoints across the pipeline.

The same "at least once becomes exactly once" rule is applied to the other
side effects: stock reservation is keyed by order, shipment creation is unique
per order, and payment/receipt recording only updates when the value changes.

## Architecture

```
                        ┌──────────────── Temporal ────────────────┐
 order request ───────► │ OrderWorkflow (one per order)             │
                        │                                           │
                        │  validate → stock → payment → receipt →   │
                        │                  ship                     │
                        │        │ on exhausted retries             │
                        │        ▼                                  │
                        │  NEEDS_ATTENTION ── resume signal ──┐      │
                        └───────────────┬────────────────────┘      │
                                        │                           │
 dashboard (FastAPI) ── Resume button ──┘                           │
                                                                    ▼
 worker activities ──► PostgreSQL (orders, events, stock, shipments)
                    └─► mock payment service ──► payment_charges
```

A step that exhausts its Temporal retry policy does not fail the whole order.
The workflow records the error, sets `NEEDS_ATTENTION`, and waits on a signal.
The dashboard's **Resume** button sends `resume`; the workflow re-enters the
same step. Earlier successful steps are not replayed from the beginning.

## Get the source

```bash
git clone https://github.com/tabishsyed777/agent-relay.git
cd agent-relay
```

## Quick start (Docker Compose)

Requires Docker with Compose v2.

```bash
docker compose up --build -d
```

Then open:

- Dashboard: <http://localhost:8080>
- Temporal UI: <http://localhost:8081>
- Mock payment API: <http://localhost:8090/docs>

Start a few demo orders:

```bash
# use the Python environment where the package is installed
python -m agent_relay.demo --count 6
```

The compose stack starts PostgreSQL, Temporal, the mock payment service, the
worker and the dashboard. The one-shot `bootstrap` service applies the schema.

## Local development

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'

# start PostgreSQL and Temporal yourself, or use the compose services
export DATABASE_URL=postgresql://postgres:postgres@localhost:5432/agent_relay
export TEMPORAL_ADDRESS=localhost:7233
export PAYMENT_URL=http://localhost:8090

python -m agent_relay.bootstrap
python -m agent_relay.payment_service
python -m agent_relay.worker
python -m agent_relay.dashboard
```

## Dashboard

`http://localhost:8080` shows one row per order with:

- the current step in the five-step pipeline;
- status (`RUNNING`, `NEEDS_ATTENTION`, `COMPLETED`, `FAILED`);
- the last error, attempt count and update time;
- a **Resume** button, enabled only when an order is waiting for an operator.

The page polls `/api/orders` every three seconds. Resume calls
`POST /api/orders/{order_id}/resume`, which signals the Temporal workflow. The
event log is available at `/api/orders/{order_id}/events`.

## Tests

The fast suite uses a real embedded PostgreSQL (`pgserver`) and Temporal's
time-skipping test server:

```bash
make test
# or
pytest -m 'not chaos'
```

It covers payment idempotency (including concurrent retries), stock and
shipment idempotency, workflow completion, the attention → Resume path, and the
dashboard API.

## Chaos benchmark

`tests/test_chaos.py` runs the real system: embedded PostgreSQL, a real Temporal
dev server, the mock payment HTTP service, and a **separate worker process**.
For each trial it SIGKILLs that worker at an instrumented checkpoint, restarts
it, and lets Temporal recover the order.

```bash
AGENT_RELAY_CHAOS=1 pytest tests/test_chaos.py -m chaos -s
# or
make chaos
```

Defaults: 100 trials, deterministic seed `20261222`, one forced kill at
`take_payment:after_charge_before_record`, and 99 random checkpoints among all
instrumented points. Useful overrides:

```bash
AGENT_RELAY_CHAOS_TRIALS=20 AGENT_RELAY_CHAOS_SEED=7 \
  AGENT_RELAY_CHAOS=1 pytest tests/test_chaos.py -m chaos -s
```

The test writes `docs/chaos-report.md` and `docs/chaos-report.json` and asserts:

- zero duplicate charges;
- zero unfinished orders;
- the forced post-payment/pre-record kill is present.

Recovery time is measured from the SIGKILL marker to the client observing the
workflow result. "Slowest 5%" is the 95th percentile (nearest-rank).

### Result of the checked-in run

100 trials, seed `20261222`, 11 distinct checkpoints:

| metric | result |
| --- | ---: |
| Duplicate charges | **0** |
| Unfinished orders | **0** |
| Recovery median | **5.43s** |
| Recovery slowest 5% (p95) | **6.90s** |
| Slowest single recovery | 8.95s |

The critical post-payment/pre-record point was hit three times (once forced,
twice by the seeded random selection), with zero duplicate charges. The full
breakdown by checkpoint is in [`docs/chaos-report.md`](docs/chaos-report.md);
raw trial data is in [`docs/chaos-report.json`](docs/chaos-report.json).

## Project layout

```text
agent-relay/
├── docker-compose.yml
├── src/agent_relay/
│   ├── activities.py       five agents + error/resume activities
│   ├── chaos.py            test-only SIGKILL checkpoints
│   ├── dashboard.py        FastAPI dashboard and Resume endpoint
│   ├── db.py               idempotent PostgreSQL repository
│   ├── models.py           workflow payloads and the payment key
│   ├── payment_client.py   HTTP client for the mock payment service
│   ├── payment_service.py  idempotent mock charge API
│   ├── schema.sql          PostgreSQL schema
│   ├── worker.py           Temporal worker entrypoint
│   └── workflows.py        OrderWorkflow + resume signal
└── tests/
    ├── test_chaos.py       worker-kill benchmark (opt-in)
    ├── test_dashboard.py
    ├── test_payment_idempotency.py
    ├── test_store.py
    └── test_workflow.py
```

## Further reading

- [`docs/architecture.md`](docs/architecture.md) - failure matrix and chaos mechanics
- [`docs/operations.md`](docs/operations.md) - operator runbook
- [`docs/chaos-report.md`](docs/chaos-report.md) - full benchmark breakdown

## Design notes and limits

- The payment service is a mock, but its idempotency boundary is a real
  PostgreSQL primary key and a real transaction. A production gateway should
  receive the same key and provide the same guarantee.
- Order steps are stubs. They demonstrate orchestration, not real carrier,
  inventory or fraud integrations.
- If an order keeps failing for a deterministic reason, Resume retries it and
  it returns to `NEEDS_ATTENTION`. The operator must fix the underlying cause
  (for example, restock the SKU) first.
- The chaos benchmark kills a worker process, not the Temporal server or
  PostgreSQL. Those have their own durability and are outside the scope of this
  worker-recovery test.
