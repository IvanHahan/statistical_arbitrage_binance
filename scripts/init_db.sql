-- Initialize database for statistical arbitrage trading system
--
-- Schema creation is managed by Alembic migrations (see alembic/versions/).
-- This script only performs operations that must happen before migrations run
-- and that Alembic does not (and should not) manage: enabling the TimescaleDB
-- extension and setting basic permissions. Tables, indexes and constraints are
-- created by `alembic upgrade head`, which is run automatically by the
-- `migration` service in docker-compose.yml / docker-compose.prod.yml.

-- Enable TimescaleDB extension
CREATE EXTENSION IF NOT EXISTS timescaledb;
