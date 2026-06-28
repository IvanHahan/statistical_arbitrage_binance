"""Monitoring and observability module for trading system.

Provides Prometheus metrics collection, health checks, and instrumentation.
"""

from src.monitoring.metrics import (  # noqa: E501
    # Trading; Execution; API; Data; Risk; Decorators; Utilities
    binance_api_errors_total,
    binance_api_rate_limit_hits,
    binance_api_request_latency_seconds,
    binance_api_requests_total,
    binance_circuit_breaker_state,
    database_connection_pool_size,
    database_query_duration_seconds,
    execution_margin_utilization,
    execution_order_fill_rate,
    execution_order_latency_seconds,
    execution_orders_failed,
    execution_orders_filled,
    execution_orders_placed,
    get_metrics_summary,
    market_data_anomalies_detected,
    market_data_completeness,
    market_data_ticks_received,
    market_data_ticks_stored,
    risk_circuit_breaker_trips,
    risk_daily_loss_percent,
    risk_portfolio_exposure,
    risk_position_limit_breaches,
    risk_signal_rejections,
    risk_var_95,
    risk_var_breaches,
    track_counter,
    track_gauge_value,
    track_latency,
    trading_max_drawdown,
    trading_pnl_total,
    trading_pnl_unrealized,
    trading_portfolio_value,
    trading_sharpe_ratio,
    trading_signal_count,
    trading_total_trades,
    trading_win_rate,
    websocket_connections_active,
    websocket_reconnections_total,
)

__all__ = [
    # Trading Performance
    "trading_pnl_total",
    "trading_pnl_unrealized",
    "trading_sharpe_ratio",
    "trading_max_drawdown",
    "trading_win_rate",
    "trading_total_trades",
    "trading_signal_count",
    "trading_portfolio_value",
    # Execution
    "execution_order_latency_seconds",
    "execution_orders_placed",
    "execution_orders_filled",
    "execution_orders_failed",
    "execution_order_fill_rate",
    "execution_margin_utilization",
    # API Health
    "binance_api_requests_total",
    "binance_api_request_latency_seconds",
    "binance_api_errors_total",
    "binance_api_rate_limit_hits",
    "binance_circuit_breaker_state",
    "websocket_connections_active",
    "websocket_reconnections_total",
    # Data Quality
    "market_data_ticks_received",
    "market_data_ticks_stored",
    "market_data_completeness",
    "market_data_anomalies_detected",
    "database_query_duration_seconds",
    "database_connection_pool_size",
    # Risk Management
    "risk_daily_loss_percent",
    "risk_portfolio_exposure",
    "risk_var_95",
    "risk_var_breaches",
    "risk_position_limit_breaches",
    "risk_circuit_breaker_trips",
    "risk_signal_rejections",
    # Decorators
    "track_latency",
    "track_counter",
    "track_gauge_value",
    # Utilities
    "get_metrics_summary",
]
