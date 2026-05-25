-- Initialize database for statistical arbitrage trading system
-- This script sets up the positions tracking schema (final state after all alembic migrations)

-- Enable TimescaleDB extension
CREATE EXTENSION IF NOT EXISTS timescaledb;

-- Positions table for multi-leg position tracking
-- Migration 004 removes strategy_id; 003 adds total_expected_pnl
CREATE TABLE IF NOT EXISTS positions (
    position_id VARCHAR(36) PRIMARY KEY,
    strategy_type VARCHAR(50) NOT NULL,
    entry_time TIMESTAMPTZ NOT NULL,
    close_time TIMESTAMPTZ,
    status VARCHAR(20) NOT NULL CHECK (status IN ('OPEN', 'CLOSED', 'FAILED')),
    total_realized_pnl NUMERIC(20, 8) NOT NULL DEFAULT 0.0,
    total_unrealized_pnl NUMERIC(20, 8) NOT NULL DEFAULT 0.0,
    total_expected_pnl NUMERIC(20, 8) NOT NULL DEFAULT 0.0,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb
);

-- Position legs table for individual legs of a position
-- Migration 002 adds status; 003 adds expected_entry_price, expected_exit_price, expected_pnl
CREATE TABLE IF NOT EXISTS position_legs (
    leg_id VARCHAR(36) PRIMARY KEY,
    position_id VARCHAR(36) NOT NULL,
    symbol VARCHAR(20) NOT NULL,
    side VARCHAR(10) NOT NULL CHECK (side IN ('LONG', 'SHORT')),
    status VARCHAR(20) NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'CLOSED')),
    entry_price NUMERIC(20, 8) NOT NULL,
    expected_entry_price NUMERIC(20, 8) NOT NULL DEFAULT 0.0,
    quantity NUMERIC(20, 8) NOT NULL,
    exit_price NUMERIC(20, 8) NOT NULL DEFAULT 0.0,
    expected_exit_price NUMERIC(20, 8) NOT NULL DEFAULT 0.0,
    realized_pnl NUMERIC(20, 8) NOT NULL DEFAULT 0.0,
    unrealized_pnl NUMERIC(20, 8) NOT NULL DEFAULT 0.0,
    expected_pnl NUMERIC(20, 8) NOT NULL DEFAULT 0.0,
    CONSTRAINT fk_position FOREIGN KEY (position_id) REFERENCES positions(position_id) ON DELETE CASCADE
);

-- Indexes for positions tables
-- Migration 004 drops idx_positions_strategy_id and idx_positions_strategy_status
CREATE INDEX IF NOT EXISTS idx_positions_status ON positions (status);
CREATE INDEX IF NOT EXISTS idx_positions_entry_time ON positions (entry_time);
CREATE INDEX IF NOT EXISTS idx_positions_status_entry ON positions (status, entry_time);
CREATE INDEX IF NOT EXISTS idx_position_legs_position ON position_legs (position_id);
CREATE INDEX IF NOT EXISTS idx_position_legs_symbol ON position_legs (symbol);

-- Comments
COMMENT ON TABLE positions IS 'Multi-leg positions tracking for pair trading and arbitrage strategies';
COMMENT ON TABLE position_legs IS 'Individual legs of positions (LONG/SHORT) with entry/exit prices and PnL';
