"""Prometheus metrics collection and instrumentation for trading system.

This module provides:
- Prometheus metric instances (Counter, Gauge, Histogram) for all system components
- Decorators for automatic latency/counter tracking
- Helper functions for metric registration and export
"""

import asyncio
import time
from functools import wraps
from typing import Any, Callable, Dict

from prometheus_client import REGISTRY, Counter, Gauge, Histogram

from src.utils.logging import logger

# =============================================================================
# SECTION 1: Trading Performance Metrics
# =============================================================================

trading_pnl_total = Gauge(
    "trading_pnl_total",
    "Total realized P&L by symbol and side",
    labelnames=["symbol", "side"],
)

trading_pnl_unrealized = Gauge(
    "trading_pnl_unrealized",
    "Unrealized P&L for open positions",
    labelnames=["symbol"],
)

trading_sharpe_ratio = Gauge(
    "trading_sharpe_ratio",
    "Sharpe ratio over period (higher is better)",
    labelnames=["period"],
)

trading_max_drawdown = Gauge(
    "trading_max_drawdown",
    "Maximum drawdown since start of period",
    labelnames=["period"],
)

trading_win_rate = Gauge(
    "trading_win_rate",
    "Win rate (winning trades / total trades)",
    labelnames=["symbol"],
)

trading_total_trades = Counter(
    "trading_total_trades",
    "Cumulative count of executed trades",
    labelnames=["symbol", "side"],
)

trading_signal_count = Counter(
    "trading_signal_count",
    "Total trading signals generated",
    labelnames=["symbol", "signal_type"],
)

trading_portfolio_value = Gauge(
    "trading_portfolio_value",
    "Current portfolio value (balance + unrealized P&L)",
    labelnames=["portfolio"],
)

trading_active_pairs = Gauge(
    "trading_active_pairs",
    "Number of active pair positions",
    labelnames=["strategy"],
)

trading_pairs_pnl_unrealized = Gauge(
    "trading_pairs_pnl_unrealized",
    "Unrealized P&L for all active pairs combined",
    labelnames=["strategy"],
)

# =============================================================================
# SECTION 2: Execution Metrics
# =============================================================================

execution_order_latency_seconds = Histogram(
    "execution_order_latency_seconds",
    "Latency from signal generation to order fill",
    labelnames=["symbol", "order_type"],
    buckets=(0.01, 0.05, 0.1, 0.5, 1.0, 5.0),  # 10ms to 5s
)

execution_orders_placed = Counter(
    "execution_orders_placed",
    "Count of orders placed to exchange",
    labelnames=["symbol", "order_type"],
)

execution_orders_filled = Counter(
    "execution_orders_filled",
    "Count of successfully filled orders",
    labelnames=["symbol"],
)

execution_orders_failed = Counter(
    "execution_orders_failed",
    "Count of failed order attempts",
    labelnames=["symbol", "reason"],
)

execution_order_fill_rate = Gauge(
    "execution_order_fill_rate",
    "Order fill rate (filled / placed)",
    labelnames=["symbol"],
)

execution_pair_reversals_total = Counter(
    "execution_pair_reversals_total",
    "Total pair trade leg reversals (partial failures)",
    labelnames=["symbol", "leg"],
)

execution_pairs_opened = Counter(
    "execution_pairs_opened",
    "Total pair positions opened successfully",
    labelnames=["symbol1", "symbol2"],
)

execution_pairs_closed = Counter(
    "execution_pairs_closed",
    "Total pair positions closed successfully",
    labelnames=["symbol1", "symbol2", "exit_reason"],
)

execution_pairs_failed = Counter(
    "execution_pairs_failed",
    "Total pair position failures (both legs failed)",
    labelnames=["symbol1", "symbol2", "reason"],
)

dry_run_simulated_orders = Counter(
    "dry_run_simulated_orders",
    "Dry-run simulated orders (would-have-been-placed); "
    "non-zero only when EXECUTION__DRY_RUN=true (ADR-015)",
    labelnames=["side", "symbol"],
)

# =============================================================================
# SECTION 3: Signal Consumer Metrics
# =============================================================================

signal_consumer_signals_processed = Counter(
    "signal_consumer_signals_processed",
    "Total signals consumed from Redis stream",
    labelnames=["consumer_name"],
)

signal_consumer_orders_executed = Counter(
    "signal_consumer_orders_executed",
    "Total orders successfully executed by consumer",
    labelnames=["consumer_name", "symbol"],
)

signal_consumer_orders_failed = Counter(
    "signal_consumer_orders_failed",
    "Total orders failed by consumer",
    labelnames=["consumer_name", "reason"],
)

signal_consumer_ack_failures = Counter(
    "signal_consumer_ack_failures",
    "Total Redis ACK failures",
    labelnames=["consumer_name"],
)

# =============================================================================
# SECTION 4: Risk Management Metrics
# =============================================================================

execution_margin_utilization = Gauge(
    "execution_margin_utilization",
    "Current margin utilization (borrowed / available)",
    labelnames=["asset"],
)

risk_stop_loss_triggered = Counter(
    "risk_stop_loss_triggered",
    "Count of stop-loss events triggered by risk manager",
    labelnames=["symbol", "side"],
)

risk_positions_monitored = Gauge(
    "risk_positions_monitored",
    "Number of positions currently being monitored by risk manager",
)

risk_drawdown_current = Gauge(
    "risk_drawdown_current",
    "Current drawdown percentage for a position",
    labelnames=["position_id", "symbol"],
)

risk_force_close_signals = Counter(
    "risk_force_close_signals",
    "Count of FORCE_CLOSE signals emitted by risk manager",
    labelnames=["reason"],
)

# =============================================================================
# SECTION 3: Binance API Health Metrics
# =============================================================================

binance_api_requests_total = Counter(
    "binance_api_requests_total",
    "Total API requests to Binance",
    labelnames=["endpoint", "method"],
)

binance_api_request_latency_seconds = Histogram(
    "binance_api_request_latency_seconds",
    "Request latency to Binance",
    labelnames=["endpoint"],
    buckets=(0.01, 0.05, 0.1, 0.5, 1.0, 5.0),
)

binance_api_errors_total = Counter(
    "binance_api_errors_total",
    "API errors by error code",
    labelnames=["endpoint", "error_code"],
)

binance_api_rate_limit_hits = Counter(
    "binance_api_rate_limit_hits",
    "Times rate limiter was triggered (429 responses)",
)

binance_circuit_breaker_state = Gauge(
    "binance_circuit_breaker_state",
    "Circuit breaker state (0=CLOSED, 1=OPEN, 2=HALF_OPEN)",
)

websocket_connections_active = Gauge(
    "websocket_connections_active",
    "Active WebSocket connections by symbol",
    labelnames=["symbol"],
)

websocket_reconnections_total = Counter(
    "websocket_reconnections_total",
    "WebSocket reconnection attempts",
    labelnames=["symbol", "reason"],
)

# =============================================================================
# SECTION 4: Data Quality Metrics
# =============================================================================

market_data_ticks_received = Counter(
    "market_data_ticks_received",
    "Total market data ticks received from Binance",
    labelnames=["symbol"],
)

market_data_ticks_stored = Counter(
    "market_data_ticks_stored",
    "Successfully stored market data ticks in database",
    labelnames=["symbol"],
)

market_data_completeness = Gauge(
    "market_data_completeness",
    "Market data completeness as percentage (target: 99.9%)",
    labelnames=["symbol"],
)

market_data_anomalies_detected = Counter(
    "market_data_anomalies_detected",
    "Market data anomalies detected",
    labelnames=["symbol", "anomaly_type"],
)

# =============================================================================
# SECTION 4b: Position Reconciler Metrics
# =============================================================================
#
# Emitted by ``PositionReconcilerJob`` (see DESIGN § 13.5.2 and
# ADR-004). The reconciler is detect + alert only — these metrics are
# the only persistent record of a reconciliation tick.

position_reconciliation_runs_total = Counter(
    "position_reconciliation_runs_total",
    "Total position reconciliation runs, labelled by result "
    "(clean / discrepancies / error).",
    labelnames=["result"],
)

position_reconciliation_last_success_timestamp = Gauge(
    "position_reconciliation_last_success_timestamp",
    "Unix timestamp of the last successful position reconciliation run.",
)

position_reconciliation_discrepancies_total = Counter(
    "position_reconciliation_discrepancies_total",
    "Total position reconciliation discrepancies by type "
    "(mismatch / missing_on_exchange / orphan_on_exchange).",
    labelnames=["type"],
)

position_reconciliation_duration_seconds = Histogram(
    "position_reconciliation_duration_seconds",
    "Wall-clock duration of a single position reconciliation run.",
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

database_query_duration_seconds = Histogram(
    "database_query_duration_seconds",
    "Database query latency",
    labelnames=["query_type"],
    buckets=(0.001, 0.01, 0.1, 1.0),
)

database_connection_pool_size = Gauge(
    "database_connection_pool_size",
    "Database connection pool utilization",
    labelnames=["pool_name"],
)

# =============================================================================
# SECTION 5: Risk Management Metrics
# =============================================================================

risk_daily_loss_percent = Gauge(
    "risk_daily_loss_percent",
    "Daily loss as percentage of portfolio (limit: 2%)",
)

risk_portfolio_exposure = Gauge(
    "risk_portfolio_exposure",
    "Total portfolio exposure (sum of position sizes)",
)

risk_var_95 = Gauge(
    "risk_var_95",
    "Value at Risk at 95% confidence level",
)

risk_var_breaches = Counter(
    "risk_var_breaches",
    "Times Value at Risk limit exceeded",
)

risk_position_limit_breaches = Counter(
    "risk_position_limit_breaches",
    "Times position size limit exceeded",
    labelnames=["symbol"],
)

risk_circuit_breaker_trips = Counter(
    "risk_circuit_breaker_trips",
    "Times risk management circuit breaker was triggered",
)

risk_signal_rejections = Counter(
    "risk_signal_rejections",
    "Trading signals rejected by risk management",
    labelnames=["reason"],
)

# =============================================================================
# SECTION 6: Decorators for Automatic Instrumentation
# =============================================================================


def track_latency(metric: Histogram) -> Callable:
    """
    Decorator to automatically track function execution latency.

    Args:
        metric: Histogram metric to record latency to

    Returns:
        Decorator function that wraps sync/async functions

    Example:
        @track_latency(binance_api_request_latency_seconds)
        async def fetch_ticker(self, symbol: str):
            ...
    """

    def decorator(func: Callable) -> Callable:
        @wraps(func)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            start_time = time.perf_counter()
            try:
                return await func(*args, **kwargs)
            finally:
                duration = time.perf_counter() - start_time
                labels = _extract_labels(func, args, kwargs)
                try:
                    metric.labels(**labels).observe(duration)
                except Exception as e:
                    logger.warning(f"Failed to record latency metric: {e}")

        @wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            start_time = time.perf_counter()
            try:
                return func(*args, **kwargs)
            finally:
                duration = time.perf_counter() - start_time
                labels = _extract_labels(func, args, kwargs)
                try:
                    metric.labels(**labels).observe(duration)
                except Exception as e:
                    logger.warning(f"Failed to record latency metric: {e}")

        # Return appropriate wrapper based on function type
        if asyncio.iscoroutinefunction(func):
            return async_wrapper
        else:
            return sync_wrapper

    return decorator


def track_counter(metric: Counter) -> Callable:
    """
    Decorator to automatically increment counter on function success.

    Args:
        metric: Counter metric to increment

    Returns:
        Decorator function that wraps sync/async functions

    Example:
        @track_counter(trading_total_trades)
        async def record_trade(self, trade: Trade):
            ...
    """

    def decorator(func: Callable) -> Callable:
        @wraps(func)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            result = await func(*args, **kwargs)
            labels = _extract_labels(func, args, kwargs)
            try:
                metric.labels(**labels).inc()
            except Exception as e:
                logger.warning(f"Failed to increment counter metric: {e}")
            return result

        @wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            result = func(*args, **kwargs)
            labels = _extract_labels(func, args, kwargs)
            try:
                metric.labels(**labels).inc()
            except Exception as e:
                logger.warning(f"Failed to increment counter metric: {e}")
            return result

        if asyncio.iscoroutinefunction(func):
            return async_wrapper
        else:
            return sync_wrapper

    return decorator


def track_gauge_value(metric: Gauge) -> Callable:
    """
    Decorator to set gauge value from function return value.

    Args:
        metric: Gauge metric to set

    Returns:
        Decorator function that wraps sync/async functions

    Example:
        @track_gauge_value(trading_portfolio_value)
        async def get_portfolio_value(self):
            return self.calculate_total_value()
    """

    def decorator(func: Callable) -> Callable:
        @wraps(func)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            result = await func(*args, **kwargs)
            if isinstance(result, (int, float)):
                try:
                    metric.set(result)
                except Exception as e:
                    logger.warning(f"Failed to set gauge metric: {e}")
            return result

        @wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            result = func(*args, **kwargs)
            if isinstance(result, (int, float)):
                try:
                    metric.set(result)
                except Exception as e:
                    logger.warning(f"Failed to set gauge metric: {e}")
            return result

        if asyncio.iscoroutinefunction(func):
            return async_wrapper
        else:
            return sync_wrapper

    return decorator


# =============================================================================
# SECTION 7: Helper Functions
# =============================================================================


def _extract_labels(func: Callable, args: tuple, kwargs: dict) -> Dict[str, str]:
    """
    Extract metric labels from function arguments.

    This function attempts to intelligently extract labels from common
    parameter names (symbol, endpoint, order_type, etc.)

    Args:
        func: The decorated function
        args: Positional arguments passed to function
        kwargs: Keyword arguments passed to function

    Returns:
        Dictionary of label_name: label_value pairs
    """
    labels = {}

    # Check kwargs first (most reliable)
    common_label_names = [
        "symbol",
        "endpoint",
        "order_type",
        "method",
        "side",
        "signal_type",
        "reason",
        "error_code",
        "anomaly_type",
        "query_type",
        "asset",
        "pool_name",
        "portfolio",
        "period",
    ]

    for label_name in common_label_names:
        if label_name in kwargs:
            labels[label_name] = str(kwargs[label_name])

    return labels


def get_metrics_summary() -> Dict[str, Any]:
    """
    Get a summary of all registered metrics.

    Returns:
        Dictionary with metric names and their current values

    Note: This is a snapshot and doesn't include all metric types
    """
    metrics: Dict[str, Dict[str, Any]] = {}
    summary: Dict[str, Any] = {
        "timestamp": time.time(),
        "metrics": metrics,
    }

    # Collect all metrics from REGISTRY
    for collector in REGISTRY._collector_to_names:
        if hasattr(collector, "_metrics"):
            for metric_name, metric in collector._metrics.items():
                if hasattr(metric, "_value"):
                    metrics[metric_name] = {
                        "type": type(metric).__name__,
                        "value": metric._value.get(),
                    }

    return summary
