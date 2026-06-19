# Makefile for Statistical Arbitrage Trading System

.PHONY: help install install-dev test test-unit test-integration test-cov lint format type-check clean docker-up docker-down docker-up-binance docker-up-ibkr docker-up-all docker-up-testnet docker-up-live docker-up-both docker-down-testnet docker-down-live docker-down-both db-reset db-reset-testnet db-reset-live docker-logs docker-clean setup dev-start dev-stop run pre-commit

# Default target
help:
	@echo "Available targets:"
	@echo "  setup               - Complete project setup (install, docker, test)"
	@echo "  install             - Install production dependencies"
	@echo "  install-dev         - Install development dependencies"
	@echo "  test                - Run test suite"
	@echo "  test-unit           - Run unit tests only (excludes integration)"
	@echo "  test-integration    - Run integration tests only"
	@echo "  test-cov            - Run tests with coverage report"
	@echo "  lint                - Run flake8 linting"
	@echo "  format              - Format code with black and isort"
	@echo "  type-check          - Run mypy type checking"
	@echo "  check               - Run lint + type-check + test"
	@echo "  clean               - Remove build artifacts and cache"
	@echo ""
	@echo "Docker infrastructure (T-020a — per-mode stacks; see ADR-006):"
	@echo "  docker-up           - Start the Binance testnet stack only (infra-only; safe local default)"
	@echo "  docker-up-testnet   - Start timescaledb-binance-testnet + redis-binance-testnet"
	@echo "  docker-up-live      - Start timescaledb-binance-live + redis-binance-live"
	@echo "  docker-up-both      - Start both Binance stacks (full isolation)"
	@echo "  docker-down         - Stop whichever stack is up (with log of what was stopped)"
	@echo "  docker-down-testnet - Stop Binance testnet stack only"
	@echo "  docker-down-live    - Stop Binance live stack only"
	@echo "  docker-down-both    - Stop both Binance stacks"
	@echo "  docker-logs         - Tail logs for whichever stack is up"
	@echo "  docker-clean        - Stop everything + remove all volumes + prune"
	@echo ""
	@echo "Multi-exchange (T-033b — per-exchange-mode infra; see ADR-011):"
	@echo "  docker-up-binance   - Start migration + app-binance (Binance testnet + live)"
	@echo "  docker-up-ibkr      - Start migration + app-ibkr (IBKR paper + live; needs IBKR env)"
	@echo "  docker-up-all       - Start everything: both apps + all four stacks + both gateways"
	@echo ""
	@echo "Database operations:"
	@echo "  db-reset-testnet    - Drop the Binance testnet volume and re-initialise"
	@echo "  db-reset-live       - Drop the Binance live volume and re-initialise"

# Installation
install:
	pip install -r requirements.txt

install-dev:
	pip install -r requirements.txt
	pip install -e ".[dev]"
	pre-commit install

# Testing
test:
	pytest tests/unit/ tests/integration/ -v

test-cov:
	pytest tests/unit/ -v --cov=src --cov-report=html --cov-report=term

test-unit:
	pytest tests/unit/ -v

test-integration:
	pytest tests/ -v -m "integration"

# Code quality
lint:
	flake8 src tests

format:
	black src tests
	isort src tests

type-check:
	mypy src

check: lint type-check test

# Docker infrastructure
# T-020a (see ADR-006): two docker containers per (mode, service) pair.
# T-033b (see ADR-011): extended to four stacks (binance-testnet, binance-live,
# ibkr-paper, ibkr-live) plus two IB Gateway containers and two app services.
# `make docker-up` (no args) brings up the BINANCE TESTNET infra stack only —
# the safe local default; no apps. Use the per-app targets below to start an
# app, or `make docker-up-all` for the full multi-exchange stack.

docker-up:
	@echo "[T-020a/T-033b] Bringing up BINANCE TESTNET stack (infra only; safe local default)..."
	docker-compose up -d timescaledb-binance-testnet redis-binance-testnet

docker-up-binance:
	@echo "[T-033b] Starting Binance stack: migration + app-binance (Binance testnet + live)..."
	docker-compose up -d timescaledb-binance-testnet timescaledb-binance-live \
		redis-binance-testnet redis-binance-live \
		migration app-binance

docker-up-ibkr:
	@echo "[T-033b] Starting IBKR stack: migration + app-ibkr (IBKR paper + live)..."
	@echo "[T-033b] Note: requires IBKR_PAPER_USER / IBKR_PAPER_PASSWORD / IBKR_LIVE_USER / IBKR_LIVE_PASSWORD in .env"
	docker-compose up -d timescaledb-ibkr-paper timescaledb-ibkr-live \
		redis-ibkr-paper redis-ibkr-live \
		ibkr-gateway-paper ibkr-gateway-live \
		migration app-ibkr

docker-up-all:
	@echo "[T-033b] Starting full multi-exchange stack: both apps + 4 DBs + 4 Redis + 2 gateways..."
	docker-compose up -d timescaledb-binance-testnet timescaledb-binance-live \
		timescaledb-ibkr-paper timescaledb-ibkr-live \
		redis-binance-testnet redis-binance-live \
		redis-ibkr-paper redis-ibkr-live \
		ibkr-gateway-paper ibkr-gateway-live \
		migration app-binance app-ibkr

docker-up-testnet:
	@echo "[T-020a] Bringing up BINANCE TESTNET stack (timescaledb-binance-testnet + redis-binance-testnet)..."
	docker-compose up -d timescaledb-binance-testnet redis-binance-testnet

docker-up-live:
	@echo "[T-020a] Bringing up BINANCE LIVE stack (timescaledb-binance-live + redis-binance-live)..."
	docker-compose up -d timescaledb-binance-live redis-binance-live

docker-up-both:
	@echo "[T-020a] Bringing up both BINANCE stacks (testnet + live)..."
	docker-compose up -d timescaledb-binance-testnet redis-binance-testnet \
		timescaledb-binance-live redis-binance-live

docker-down:
	@echo "[T-020a/T-033b] Stopping whichever stack is up (use docker-down-testnet / docker-down-live / docker-down-both to be explicit)..."
	docker-compose down

docker-down-testnet:
	@echo "[T-020a] Stopping BINANCE TESTNET stack..."
	docker-compose stop timescaledb-binance-testnet redis-binance-testnet
	docker-compose rm -f timescaledb-binance-testnet redis-binance-testnet

docker-down-live:
	@echo "[T-020a] Stopping BINANCE LIVE stack..."
	docker-compose stop timescaledb-binance-live redis-binance-live
	docker-compose rm -f timescaledb-binance-live redis-binance-live

docker-down-both:
	@echo "[T-020a] Stopping both BINANCE stacks..."
	docker-compose stop timescaledb-binance-testnet redis-binance-testnet \
		timescaledb-binance-live redis-binance-live
	docker-compose rm -f timescaledb-binance-testnet redis-binance-testnet \
		timescaledb-binance-live redis-binance-live

docker-logs:
	docker-compose logs -f

docker-clean:
	docker-compose down -v
	docker system prune -f

# Development environment setup
setup: install-dev docker-up
	@echo "Waiting for database to be ready..."
	@sleep 5
	@echo "Running initial tests..."
	make test-unit
	@echo ""
	@echo "Setup complete! Next steps:"
	@echo "1. Copy .env.template to .env and configure your API keys"
	@echo "2. Run 'make test' to verify everything works"
	@echo "3. Start developing!"

# Cleanup
clean:
	find . -type f -name "*.pyc" -delete
	find . -type d -name "__pycache__" -delete
	find . -type d -name "*.egg-info" -exec rm -rf {} +
	rm -rf build/ dist/ .coverage htmlcov/ .pytest_cache/ .mypy_cache/

# Database operations
# T-020a: db-init and db-reset default to the BINANCE TESTNET stack. Use the
# -testnet / -live suffixed targets explicitly to operate on either mode.

db-init:
	docker-compose exec timescaledb-binance-testnet psql -U postgres -d trading_db -f /docker-entrypoint-initdb.d/init_db.sql

db-init-testnet:
	docker-compose exec timescaledb-binance-testnet psql -U postgres -d trading_db -f /docker-entrypoint-initdb.d/init_db.sql

db-init-live:
	docker-compose exec timescaledb-binance-live psql -U postgres -d trading_db -f /docker-entrypoint-initdb.d/init_db.sql

# Run Alembic migrations manually against the active stacks.
# T-033b: the migration service now targets all four DBs (Binance testnet/live
# + IBKR paper/live). Override ALEMBIC_*_URL via the .env or pass them inline.
db-migrate:
	docker-compose run --rm migration python scripts/migrate.py

db-migrate-binance:
	@echo "[T-033b] Running Alembic against the Binance testnet + live stacks only..."
	docker-compose run --rm -e ALEMBIC_IBKR_PAPER_URL= -e ALEMBIC_IBKR_LIVE_URL= \
		migration python scripts/migrate.py

db-migrate-ibkr:
	@echo "[T-033b] Running Alembic against the IBKR paper + live stacks only..."
	docker-compose run --rm -e ALEMBIC_BINANCE_TESTNET_URL= -e ALEMBIC_BINANCE_LIVE_URL= \
		migration python scripts/migrate.py

db-stamp:
	docker-compose run --rm migration /bin/sh -c ' \
		ALEMBIC_DATABASE_URL="$$ALEMBIC_BINANCE_TESTNET_URL" alembic stamp 006 && \
		ALEMBIC_DATABASE_URL="$$ALEMBIC_BINANCE_LIVE_URL" alembic stamp 006'

db-reset:
	@echo "[T-020a] db-reset aliases to db-reset-testnet (safe local default)..."
	@make db-reset-testnet

db-reset-testnet:
	@echo "[T-020a] Resetting BINANCE TESTNET volume (drops all testnet data; use with care)..."
	docker-compose down timescaledb-binance-testnet
	docker volume rm statistical_arbitrage_binance_tsdb_binance_testnet || true
	docker-compose up -d timescaledb-binance-testnet
	@sleep 5
	@make db-init-testnet

db-reset-live:
	@echo "[T-020a] Resetting BINANCE LIVE volume (drops all live data; use with EXTREME care)..."
	docker-compose down timescaledb-binance-live
	docker volume rm statistical_arbitrage_binance_tsdb_binance_live || true
	docker-compose up -d timescaledb-binance-live
	@sleep 5
	@make db-init-live

# Development workflow
# T-020a: dev-start defaults to Binance testnet (safe local default per ADR-006).
# Use `dev-start-both` to bring up both Binance stacks for live-stack experiments.
# Use `dev-start-multi` for the full multi-exchange stack (T-033b).
dev-start: docker-up
	@echo "Infrastructure services started (BINANCE TESTNET stack; infra-only)"
	@echo "TimescaleDB (binance testnet): localhost:5432"
	@echo "Redis (binance testnet):       localhost:6379"
	@echo "TimescaleDB (binance live):    localhost:5433 (only if docker-up-both)"
	@echo "Redis (binance live):          localhost:6380 (only if docker-up-both)"
	@echo "TimescaleDB (ibkr paper):      localhost:5434 (only if docker-up-all)"
	@echo "Redis (ibkr paper):            localhost:6381 (only if docker-up-all)"
	@echo "TimescaleDB (ibkr live):       localhost:5435 (only if docker-up-all)"
	@echo "Redis (ibkr live):             localhost:6382 (only if docker-up-all)"
	@echo "Prometheus: http://localhost:9090"
	@echo "Grafana: http://localhost:3000"

dev-start-both: docker-up-both
	@echo "Infrastructure services started (BOTH BINANCE stacks)"

dev-start-multi: docker-up-all
	@echo "Full multi-exchange stack started (see ADR-011)"
	@echo "app-binance:  http://localhost:8000/health"
	@echo "app-ibkr:     http://localhost:8001/health"

dev-stop: docker-down
	@echo "Infrastructure services stopped"

# Run the trading system (when implemented)
run:
	python -m uvicorn src.main:app --host 0.0.0.0 --port 8000 --reload

# Pre-commit hooks
pre-commit:
	pre-commit run --all-files
