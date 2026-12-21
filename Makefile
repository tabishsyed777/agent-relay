PYTHON ?= python3

.PHONY: help install test chaos lint compose-up compose-down demo

help:
	@echo "make install    install the project and dev dependencies"
	@echo "make test       run the fast test suite (no chaos benchmark)"
	@echo "make chaos      run 100 worker-kill trials and write docs/chaos-report.md"
	@echo "make compose-up start PostgreSQL, Temporal, payment, worker and dashboard"
	@echo "make demo       start a few demo orders against a running stack"

install:
	$(PYTHON) -m pip install -e '.[dev]'

test:
	$(PYTHON) -m pytest -m 'not chaos'

chaos:
	AGENT_RELAY_CHAOS=1 $(PYTHON) -m pytest tests/test_chaos.py -m chaos -s

lint:
	$(PYTHON) -m ruff check src tests

compose-up:
	docker compose up --build -d

compose-down:
	docker compose down

demo:
	$(PYTHON) -m agent_relay.demo --count 6
