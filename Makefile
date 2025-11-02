# Makefile for Statistical Arbitrage Trading System

.PHONY: help install install-dev test lint format type-check clean docker-up docker-down setup

# Default target
help:
	@echo "Available targets:"
	@echo "  setup       - Complete project setup (install, docker, test)"
	@echo "  install     - Install production dependencies"
	@echo "  install-dev - Install development dependencies"
	@echo "  test        - Run test suite"
	@echo "  test-cov    - Run tests with coverage report"
	@echo "  lint        - Run flake8 linting"
	@echo "  format      - Format code with black and isort"
	@echo "  type-check  - Run mypy type checking"
	@echo "  clean       - Clean build artifacts and cache"
	@echo "  docker-up   - Start infrastructure services"
	@echo "  docker-down - Stop infrastructure services"
	@echo "  docker-logs - Show infrastructure logs"

# Installation
install:
	pip install -r requirements.txt

install-dev:
	pip install -r requirements.txt
	pip install -e ".[dev]"
	pre-commit install

# Testing
test:
	pytest tests/ -v

test-cov:
	pytest tests/ -v --cov=src --cov-report=html --cov-report=term

test-unit:
	pytest tests/ -v -m "not integration"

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
docker-up:
	docker-compose up -d timescaledb redis

docker-down:
	docker-compose down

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
db-init:
	docker-compose exec timescaledb psql -U postgres -d trading_db -f /docker-entrypoint-initdb.d/init_db.sql

db-reset:
	docker-compose down timescaledb
	docker volume rm statistical_arbitrage_binance_timescale_data
	docker-compose up -d timescaledb
	@sleep 5
	make db-init

# Development workflow
dev-start: docker-up
	@echo "Infrastructure services started"
	@echo "TimescaleDB: localhost:5432"
	@echo "Redis: localhost:6379"
	@echo "Prometheus: http://localhost:9090"
	@echo "Grafana: http://localhost:3000"

dev-stop: docker-down
	@echo "Infrastructure services stopped"

# Run the trading system (when implemented)
run:
	python -m uvicorn src.main:app --host 0.0.0.0 --port 8000 --reload

# Pre-commit hooks
pre-commit:
	pre-commit run --all-files