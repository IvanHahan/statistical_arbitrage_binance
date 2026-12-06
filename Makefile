# Makefile for Statistical Arbitrage Trading System

.PHONY: help install install-dev test test-unit test-integration test-cov lint format type-check clean build docker-up docker-down docker-up-testnet docker-up-live docker-up-both docker-up-all docker-up-ibkr-testnet docker-up-ibkr-live docker-up-ibkr-both docker-down-testnet docker-down-live docker-down-both docker-logs docker-clean setup dev-start dev-stop run pre-commit db-migrate-testnet db-migrate-live db-migrate-ibkr-testnet db-migrate-ibkr-live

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
	@echo "  lint                - Run Ruff lint checks"
	@echo "  format              - Apply safe Ruff fixes and format Python"
	@echo "  type-check          - Run mypy type checking"
	@echo "  check               - Run lint + type-check + test"
	@echo "  clean               - Clean build artifacts and cache"
	@echo ""
	@echo "Build (T-034d / ADR-012 — one image, two env files):"
	@echo "  build               - Build the single trading-engine image"
	@echo ""
	@echo "Docker infrastructure (per-mode stacks; see ADR-006 + ADR-012):"
	@echo "  docker-up           - Bring up the FULL testnet stack (default; safe local default)"
	@echo "  docker-up-testnet   - Bring up timescaledb-binance-testnet + redis + migration-binance-testnet + app-binance-testnet"
	@echo "  docker-up-live      - Bring up timescaledb-binance-live + redis + migration-binance-live + app-binance-live"
	@echo "  docker-up-both      - Bring up both Binance stacks (shared redis DB 0/1; ADR-021)"
	@echo "  docker-up-all       - Bring up ALL stacks (Binance + IBKR; shared redis DB 0-3)"
	@echo "  docker-up-ibkr-testnet - IBKR paper only (ports 8002, 5434, 4001)"
	@echo "  docker-up-ibkr-live    - IBKR live only (ports 8003, 5435, 4003)"
	@echo "  docker-up-ibkr-both    - Both IBKR stacks + shared redis"
	@echo "  docker-down         - Stop whichever stack is up (with log of what was stopped)"
	@echo "  docker-down-testnet - Stop testnet stack only"
	@echo "  docker-down-live    - Stop live stack only"
	@echo "  docker-down-both    - Stop both stacks"
	@echo "  docker-logs         - Tail logs for whichever stack is up"
	@echo "  docker-clean        - Stop everything + remove all volumes + prune"
	@echo ""
	@echo "Database operations (per-mode, per ADR-012):"
	@echo "  db-migrate-testnet  - Run Alembic migrations on the testnet DB only"
	@echo "  db-migrate-live     - Run Alembic migrations on the live DB only"
	@echo "  db-migrate-ibkr-testnet - Run Alembic on IBKR testnet DB"
	@echo "  db-migrate-ibkr-live    - Run Alembic on IBKR live DB"
	@echo "  db-init-testnet     - Initialise the testnet DB with init_db.sql"
	@echo "  db-init-live        - Initialise the live DB with init_db.sql"
	@echo "  db-reset-testnet    - Drop the testnet volume and re-initialise"
	@echo "  db-reset-live       - Drop the live volume and re-initialise"
	@echo ""
	@echo "Development (local Python with docker infra only):"
	@echo "  dev-start-testnet   - Bring up the testnet infra only (no app container) for local Python"
	@echo "  dev-start-live      - Bring up the live infra only (no app container) for local Python"
	@echo "  dev-start-both      - Bring up both infra stacks (no app containers) for local Python"
	@echo "  dev-stop            - Stop whichever stack is up"
	@echo "  run                 - Run the trading system locally (uvicorn --reload)"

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
	ruff check src tests

format:
	ruff check --fix src tests
	ruff format src tests

type-check:
	mypy src

check: lint type-check test

# Build (T-034d / ADR-012)
# One image, two env files. The single `trading-engine:<sha>` image is
# used by both `app-binance-testnet` and `app-binance-live` (each pointing at its own
# `.env.binance-testnet` / `.env.binance-live`). The image is built once.
build:
	docker build -t trading-engine:latest .

# Docker infrastructure
# T-034d (per ADR-012): each `docker-up-*` target brings up the FULL
# per-mode stack (infra + per-mode `migration-*` one-shot + the
# `app-*` service pointing at its env file). `make docker-up`
# defaults to the testnet stack (the safe local default per ADR-006
# § D4, preserved by ADR-012).

docker-up:
	@echo "[T-034d/ADR-012] Bringing up the FULL testnet stack (default; safe local default)..."
	@make docker-up-testnet

docker-up-testnet:
	@echo "[ADR-012/021] Bringing up testnet stack: timescaledb-binance-testnet + redis + migration-binance-testnet + app-binance-testnet..."
	docker compose up -d timescaledb-binance-testnet redis migration-binance-testnet app-binance-testnet

docker-up-live:
	@echo "[ADR-012/021] Bringing up live stack: timescaledb-binance-live + redis + migration-binance-live + app-binance-live..."
	docker compose up -d timescaledb-binance-live redis migration-binance-live app-binance-live

docker-up-both:
	@echo "[ADR-012/021] Bringing up BOTH Binance stacks (shared redis; ADR-021)..."
	docker compose up -d timescaledb-binance-testnet redis migration-binance-testnet app-binance-testnet timescaledb-binance-live migration-binance-live app-binance-live

docker-up-all:
	@echo "[ADR-012/019/021] Bringing up ALL stacks (Binance + IBKR)..."
	docker compose up -d

docker-up-ibkr-testnet:
	@echo "[ADR-019] Bringing up IBKR testnet stack..."
	docker compose up -d redis timescaledb-ibkr-testnet migration-ibkr-testnet ib-gateway-testnet app-ibkr-testnet

docker-up-ibkr-live:
	@echo "[ADR-019] Bringing up IBKR live stack..."
	docker compose up -d redis timescaledb-ibkr-live migration-ibkr-live ib-gateway-live app-ibkr-live

docker-up-ibkr-both:
	@echo "[ADR-019] Bringing up BOTH IBKR stacks..."
	docker compose up -d timescaledb-ibkr-testnet timescaledb-ibkr-live migration-ibkr-testnet migration-ibkr-live ib-gateway-testnet ib-gateway-live app-ibkr-testnet app-ibkr-live

docker-down:
	@echo "[ADR-012] Stopping whichever stack is up (use docker-down-testnet / docker-down-live / docker-down-both to be explicit)..."
	docker compose down

docker-down-testnet:
	@echo "[ADR-012/021] Stopping testnet app/DB (leaves shared redis running)..."
	docker compose stop timescaledb-binance-testnet migration-binance-testnet app-binance-testnet
	docker compose rm -f timescaledb-binance-testnet migration-binance-testnet app-binance-testnet

docker-down-live:
	@echo "[ADR-012/021] Stopping live app/DB (leaves shared redis running)..."
	docker compose stop timescaledb-binance-live migration-binance-live app-binance-live
	docker compose rm -f timescaledb-binance-live migration-binance-live app-binance-live

docker-down-both:
	@echo "[ADR-012/021] Stopping BOTH stacks including shared redis..."
	docker compose stop timescaledb-binance-testnet migration-binance-testnet app-binance-testnet timescaledb-binance-live migration-binance-live app-binance-live redis
	docker compose rm -f timescaledb-binance-testnet migration-binance-testnet app-binance-testnet timescaledb-binance-live migration-binance-live app-binance-live redis

docker-logs:
	docker compose logs -f

docker-clean:
	docker compose down -v
	docker system prune -f

# Development environment setup
setup: install-dev docker-up
	@echo "Waiting for database to be ready..."
	@sleep 5
	@echo "Running initial tests..."
	make test-unit
	@echo ""
	@echo "Setup complete! Next steps:"
	@echo "1. Copy .env.binance-testnet.template to .env.binance-testnet and configure your API keys"
	@echo "2. Run 'make test' to verify everything works"
	@echo "3. Start developing!"

# Cleanup
clean:
	find . -type f -name "*.pyc" -delete
	find . -type d -name "__pycache__" -delete
	find . -type d -name "*.egg-info" -exec rm -rf {} +
	rm -rf build/ dist/ .coverage htmlcov/ .pytest_cache/ .mypy_cache/

# Database operations
# T-034d (per ADR-012): per-mode `db-migrate-testnet` and `db-migrate-live`
# replace the previous `db-migrate` (which migrated both DBs in one go).
# `scripts/migrate.py` already supports single-URL mode (it skips a DB
# whose ALEMBIC_<MODE>_URL is unset), so each `db-migrate-*` target
# passes the right URL to the right `migration-*` service.

db-init:
	docker compose exec timescaledb-binance-testnet psql -U postgres -d trading_db -f /docker-entrypoint-initdb.d/init_db.sql

db-init-testnet:
	docker compose exec timescaledb-binance-testnet psql -U postgres -d trading_db -f /docker-entrypoint-initdb.d/init_db.sql

db-init-live:
	docker compose exec timescaledb-binance-live psql -U postgres -d trading_db -f /docker-entrypoint-initdb.d/init_db.sql

# Run Alembic migrations against a single per-mode database.
# The `migration-*` service in docker-compose.yml is one-shot (restarts no,
# command: ["python", "scripts/migrate.py"]) and uses
# service_completed_successfully to block its `app-*` service.
# These targets re-run migration against a running stack (e.g. after a
# schema change), without needing to bring the stack down.
db-migrate-testnet:
	@echo "[T-034d/ADR-012] Running Alembic migrations on the testnet DB only..."
	docker compose run --rm migration-binance-testnet python scripts/migrate.py

db-migrate-live:
	@echo "[T-034d/ADR-012] Running Alembic migrations on the live DB only..."
	docker compose run --rm migration-binance-live python scripts/migrate.py

db-migrate-ibkr-testnet:
	@echo "[ADR-019] Running Alembic migrations on IBKR testnet DB..."
	docker compose run --rm migration-ibkr-testnet python scripts/migrate.py

db-migrate-ibkr-live:
	@echo "[ADR-019] Running Alembic migrations on IBKR live DB..."
	docker compose run --rm migration-ibkr-live python scripts/migrate.py

db-stamp:
	@echo "[T-034d/ADR-012] db-stamp is per-mode — use db-migrate-testnet or db-migrate-live"

db-reset:
	@echo "[T-034d/ADR-012] db-reset aliases to db-reset-testnet (safe local default)..."
	@make db-reset-testnet

db-reset-testnet:
	@echo "[T-034d/ADR-012] Resetting TESTNET volume (drops all testnet data; use with care)..."
	docker compose down timescaledb-binance-testnet
	docker volume rm statistical_arbitrage_binance_tsdb_testnet || true
	docker compose up -d timescaledb-binance-testnet
	@sleep 5
	@make db-init-testnet

db-reset-live:
	@echo "[T-034d/ADR-012] Resetting LIVE volume (drops all live data; use with EXTREME care)..."
	docker compose down timescaledb-binance-live
	docker volume rm statistical_arbitrage_binance_tsdb_live || true
	docker compose up -d timescaledb-binance-live
	@sleep 5
	@make db-init-live

# Development workflow (local Python with docker infra only)
# T-034d (per ADR-012): `dev-start-*` brings up the per-mode INFRA
# (timescaledb + redis) only — no migration, no app container. The
# operator runs the app via `make run` (local Python, uvicorn --reload).
# For the full stack in docker, use `make docker-up-<mode>` instead.
dev-start-testnet: docker-up
	@echo "Testnet infrastructure services started (no app container)"
	@echo "TimescaleDB (testnet): localhost:5432"
	@echo "Redis (shared):       localhost:6379  (REDIS_DB=0 for testnet)"
	@echo "Prometheus: http://localhost:9090"
	@echo "Grafana: http://localhost:3000"
	@echo ""
	@echo "Run the app locally: make run"

dev-start-live:
	@echo "[ADR-012/021] Bringing up LIVE infra (no app container)..."
	docker compose up -d timescaledb-binance-live redis
	@echo "Live infrastructure services started (no app container)"
	@echo "TimescaleDB (live): localhost:5433"
	@echo "Redis (shared):     localhost:6379  (use REDIS_DB=1 for live)"
	@echo ""
	@echo "Run the app locally: make run (with MODE=live + .env.binance-live)"

dev-start-both:
	docker compose up -d timescaledb-binance-testnet timescaledb-binance-live redis
	@echo "BOTH infra stacks started (no app containers; shared redis ADR-021)"
	@echo "Testnet: localhost:5432 (TSDB) + Redis DB 0 on :6379"
	@echo "Live:    localhost:5433 (TSDB) + Redis DB 1 on :6379"

dev-stop: docker-down
	@echo "Infrastructure services stopped"

# Run the trading system (when implemented)
run:
	python -m uvicorn src.main:app --host 0.0.0.0 --port 8000 --reload

# Pre-commit hooks
pre-commit:
	pre-commit run --all-files
