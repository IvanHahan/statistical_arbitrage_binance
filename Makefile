# Makefile for Statistical Arbitrage Trading System

.PHONY: help install install-dev test test-unit test-integration test-cov lint format type-check clean docker-up docker-down docker-up-testnet docker-up-live docker-up-both docker-down-testnet docker-down-live docker-down-both db-reset db-reset-testnet db-reset-live docker-logs docker-clean setup dev-start dev-stop run pre-commit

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
	@echo "  clean               - Clean build artifacts and cache"
	@echo ""
	@echo "Docker infrastructure (T-020a — per-mode stacks; see ADR-006):"
	@echo "  docker-up           - Start TESTNET stack only (default; safe local default)"
	@echo "  docker-up-testnet   - Start timescaledb-testnet + redis-testnet"
	@echo "  docker-up-live      - Start timescaledb-live + redis-live"
	@echo "  docker-up-both      - Start all four (full isolation)"
	@echo "  docker-down         - Stop whichever stack is up (with log of what was stopped)"
	@echo "  docker-down-testnet - Stop testnet stack only"
	@echo "  docker-down-live    - Stop live stack only"
	@echo "  docker-down-both    - Stop all four"
	@echo "  docker-logs         - Tail logs for whichever stack is up"
	@echo "  docker-clean        - Stop everything + remove all volumes + prune"
	@echo ""
	@echo "Database operations:"
	@echo "  db-reset-testnet    - Drop the testnet volume and re-initialise"
	@echo "  db-reset-live       - Drop the live volume and re-initialise"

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
# `make docker-up` (no args) brings up the TESTNET stack only — the safe
# local default. Use `make docker-up-live` or `make docker-up-both` to
# bring up the live stack or both.

docker-up:
	@echo "[T-020a] Bringing up TESTNET stack (default; safe local default per ADR-006 § Decision 4)..."
	docker-compose up -d timescaledb-testnet redis-testnet

docker-up-testnet:
	@echo "[T-020a] Bringing up TESTNET stack (timescaledb-testnet + redis-testnet)..."
	docker-compose up -d timescaledb-testnet redis-testnet

docker-up-live:
	@echo "[T-020a] Bringing up LIVE stack (timescaledb-live + redis-live)..."
	docker-compose up -d timescaledb-live redis-live

docker-up-both:
	@echo "[T-020a] Bringing up BOTH stacks (testnet + live)..."
	docker-compose up -d timescaledb-testnet redis-testnet timescaledb-live redis-live

docker-down:
	@echo "[T-020a] Stopping whichever stack is up (use docker-down-testnet / docker-down-live / docker-down-both to be explicit)..."
	docker-compose down

docker-down-testnet:
	@echo "[T-020a] Stopping TESTNET stack..."
	docker-compose stop timescaledb-testnet redis-testnet
	docker-compose rm -f timescaledb-testnet redis-testnet

docker-down-live:
	@echo "[T-020a] Stopping LIVE stack..."
	docker-compose stop timescaledb-live redis-live
	docker-compose rm -f timescaledb-live redis-live

docker-down-both:
	@echo "[T-020a] Stopping BOTH stacks..."
	docker-compose stop timescaledb-testnet redis-testnet timescaledb-live redis-live
	docker-compose rm -f timescaledb-testnet redis-testnet timescaledb-live redis-live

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
# T-020a: db-init and db-reset default to the TESTNET stack. Use the
# -testnet / -live suffixed targets explicitly to operate on either mode.

db-init:
	docker-compose exec timescaledb-testnet psql -U postgres -d trading_db -f /docker-entrypoint-initdb.d/init_db.sql

db-init-testnet:
	docker-compose exec timescaledb-testnet psql -U postgres -d trading_db -f /docker-entrypoint-initdb.d/init_db.sql

db-init-live:
	docker-compose exec timescaledb-live psql -U postgres -d trading_db -f /docker-entrypoint-initdb.d/init_db.sql

# Run Alembic migrations manually against both testnet and live databases.
# In normal docker-compose flows this is handled by the `migration` service.
db-migrate:
	docker-compose run --rm migration python scripts/migrate.py

db-stamp:
	docker-compose run --rm migration /bin/sh -c ' \
		ALEMBIC_DATABASE_URL="$$ALEMBIC_TESTNET_URL" alembic stamp 006 && \
		ALEMBIC_DATABASE_URL="$$ALEMBIC_LIVE_URL" alembic stamp 006'

db-reset:
	@echo "[T-020a] db-reset aliases to db-reset-testnet (safe local default)..."
	@make db-reset-testnet

db-reset-testnet:
	@echo "[T-020a] Resetting TESTNET volume (drops all testnet data; use with care)..."
	docker-compose down timescaledb-testnet
	docker volume rm statistical_arbitrage_binance_tsdb_testnet || true
	docker-compose up -d timescaledb-testnet
	@sleep 5
	@make db-init-testnet

db-reset-live:
	@echo "[T-020a] Resetting LIVE volume (drops all live data; use with EXTREME care)..."
	docker-compose down timescaledb-live
	docker volume rm statistical_arbitrage_binance_tsdb_live || true
	docker-compose up -d timescaledb-live
	@sleep 5
	@make db-init-live

# Development workflow
# T-020a: dev-start defaults to testnet (safe local default per ADR-006).
# Use `dev-start-both` to bring up both stacks for live-stack experiments.
dev-start: docker-up
	@echo "Infrastructure services started (TESTNET stack)"
	@echo "TimescaleDB (testnet): localhost:5432"
	@echo "Redis (testnet):       localhost:6379"
	@echo "TimescaleDB (live):    localhost:5433 (only if docker-up-both)"
	@echo "Redis (live):          localhost:6380 (only if docker-up-both)"
	@echo "Prometheus: http://localhost:9090"
	@echo "Grafana: http://localhost:3000"

dev-start-both: docker-up-both
	@echo "Infrastructure services started (BOTH stacks)"

dev-stop: docker-down
	@echo "Infrastructure services stopped"

# Run the trading system (when implemented)
run:
	python -m uvicorn src.main:app --host 0.0.0.0 --port 8000 --reload

# Pre-commit hooks
pre-commit:
	pre-commit run --all-files