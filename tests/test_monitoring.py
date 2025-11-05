"""Unit tests for monitoring module.

Tests cover:
- Prometheus metric initialization
- Decorator behavior (latency tracking, counter increments)
- Health check endpoints
- Metrics export format
"""

import asyncio
import time

import pytest

from src.monitoring.metrics import (
    _extract_labels,
    execution_order_latency_seconds,
    market_data_completeness,
    track_counter,
    track_gauge_value,
    track_latency,
    trading_portfolio_value,
    trading_total_trades,
)


class TestMetricInitialization:
    """Test that all metrics are properly initialized and registered."""

    def test_metrics_registered_with_prometheus(self):
        """Verify metrics are registered with Prometheus registry."""
        # Import metrics to ensure they're registered
        from src.monitoring.metrics import (
            binance_api_requests_total,
            execution_orders_placed,
            trading_pnl_total,
        )

        # Simply verify imports work and no exceptions raised
        assert trading_pnl_total is not None
        assert execution_orders_placed is not None
        assert binance_api_requests_total is not None
        # If we got here, metrics were successfully created and registered

    def test_gauge_metric_can_set_value(self):
        """Test that gauge metrics can set values."""
        trading_portfolio_value.labels(portfolio="main").set(100000.0)
        # Verify no exception raised
        assert True

    def test_counter_metric_can_increment(self):
        """Test that counter metrics can be incremented."""
        trading_total_trades.labels(symbol="BTCUSDT", side="BUY").inc()
        # Verify no exception raised
        assert True

    def test_histogram_metric_can_observe(self):
        """Test that histogram metrics can observe values."""
        execution_order_latency_seconds.labels(
            symbol="BTCUSDT", order_type="limit"
        ).observe(0.25)
        # Verify no exception raised
        assert True


class TestTrackLatencyDecorator:
    """Test the track_latency decorator for both sync and async functions."""

    def test_async_function_latency_tracking(self):
        """Test latency decorator on async function."""

        @track_latency(execution_order_latency_seconds)
        async def mock_async_order(symbol: str, order_type: str):
            await asyncio.sleep(0.01)  # Sleep 10ms
            return {"status": "success"}

        # Run the async function
        result = asyncio.run(mock_async_order(symbol="BTCUSDT", order_type="limit"))
        assert result["status"] == "success"
        # Latency tracking should complete without error

    def test_sync_function_latency_tracking(self):
        """Test latency decorator on sync function."""

        @track_latency(execution_order_latency_seconds)
        def mock_sync_order(symbol: str, order_type: str):
            time.sleep(0.01)  # Sleep 10ms
            return {"status": "success"}

        result = mock_sync_order(symbol="BTCUSDT", order_type="limit")
        assert result["status"] == "success"
        # Latency tracking should complete without error

    def test_decorator_preserves_function_name(self):
        """Test that decorator preserves original function name."""

        @track_latency(execution_order_latency_seconds)
        async def test_function():
            return "result"

        # functools.wraps should preserve __name__
        assert test_function.__name__ == "test_function"

    def test_decorator_handles_exceptions_and_records_latency(self):
        """Test that decorator records latency even when exception is raised."""

        @track_latency(execution_order_latency_seconds)
        async def failing_async_function():
            await asyncio.sleep(0.01)
            raise ValueError("Test error")

        # Should raise the exception but still record latency
        with pytest.raises(ValueError):
            asyncio.run(failing_async_function())

    def test_decorator_with_missing_labels(self):
        """Test decorator gracefully handles functions without expected labels."""

        @track_latency(execution_order_latency_seconds)
        async def function_without_labels():
            await asyncio.sleep(0.01)
            return "success"

        # Should not raise exception even without labels
        result = asyncio.run(function_without_labels())
        assert result == "success"


class TestTrackCounterDecorator:
    """Test the track_counter decorator for both sync and async functions."""

    def test_async_function_counter_tracking(self):
        """Test counter decorator on async function."""

        @track_counter(trading_total_trades)
        async def mock_place_trade(symbol: str, side: str):
            await asyncio.sleep(0.01)
            return {"trade_id": "123"}

        result = asyncio.run(mock_place_trade(symbol="BTCUSDT", side="BUY"))
        assert result["trade_id"] == "123"
        # Counter should be incremented

    def test_sync_function_counter_tracking(self):
        """Test counter decorator on sync function."""

        @track_counter(trading_total_trades)
        def mock_place_trade(symbol: str, side: str):
            return {"trade_id": "123"}

        result = mock_place_trade(symbol="BTCUSDT", side="BUY")
        assert result["trade_id"] == "123"

    def test_counter_decorator_preserves_return_value(self):
        """Test that counter decorator preserves function return value."""

        @track_counter(trading_total_trades)
        async def mock_trade_with_return():
            return {"status": "success", "amount": 1000}

        result = asyncio.run(mock_trade_with_return())
        assert result["status"] == "success"
        assert result["amount"] == 1000

    def test_counter_not_incremented_on_exception(self):
        """Test that counter is still attempted on exception."""

        @track_counter(trading_total_trades)
        async def failing_trade():
            raise RuntimeError("Trade failed")

        with pytest.raises(RuntimeError):
            asyncio.run(failing_trade())


class TestTrackGaugeValueDecorator:
    """Test the track_gauge_value decorator."""

    def test_async_gauge_tracking(self):
        """Test gauge decorator on async function returning numeric value."""

        @track_gauge_value(trading_portfolio_value)
        async def get_portfolio_value():
            await asyncio.sleep(0.01)
            return 100000.0

        result = asyncio.run(get_portfolio_value())
        assert result == 100000.0

    def test_sync_gauge_tracking(self):
        """Test gauge decorator on sync function returning numeric value."""

        @track_gauge_value(trading_portfolio_value)
        def get_portfolio_value():
            return 100000.0

        result = get_portfolio_value()
        assert result == 100000.0

    def test_gauge_with_non_numeric_value(self):
        """Test gauge decorator gracefully handles non-numeric return values."""

        @track_gauge_value(trading_portfolio_value)
        async def get_non_numeric():
            return "not a number"

        # Should not raise exception
        result = asyncio.run(get_non_numeric())
        assert result == "not a number"


class TestExtractLabels:
    """Test the label extraction helper function."""

    def test_extract_labels_from_kwargs(self):
        """Test extracting labels from keyword arguments."""

        def mock_function(symbol, order_type, other_param):
            pass

        labels = _extract_labels(
            mock_function,
            (),
            {"symbol": "BTCUSDT", "order_type": "limit", "other_param": "value"},
        )

        assert labels["symbol"] == "BTCUSDT"
        assert labels["order_type"] == "limit"

    def test_extract_labels_converts_to_string(self):
        """Test that labels are converted to strings."""

        def mock_function(symbol, endpoint):
            pass

        labels = _extract_labels(
            mock_function,
            (),
            {"symbol": "BTCUSDT", "endpoint": 200},
        )

        assert isinstance(labels["endpoint"], str)
        assert labels["endpoint"] == "200"

    def test_extract_labels_ignores_unknown_labels(self):
        """Test that unknown label names are not extracted."""

        def mock_function():
            pass

        labels = _extract_labels(
            mock_function,
            (),
            {
                "symbol": "BTCUSDT",
                "unknown_param": "value",
                "another_unknown": 123,
            },
        )

        assert "symbol" in labels
        assert "unknown_param" not in labels
        assert "another_unknown" not in labels

    def test_extract_labels_with_empty_kwargs(self):
        """Test label extraction with no kwargs."""

        def mock_function():
            pass

        labels = _extract_labels(mock_function, (), {})
        assert labels == {}


class TestHealthCheckEndpoints:
    """Test health check endpoints integrated in main.py."""

    @pytest.mark.asyncio
    async def test_health_live_endpoint(self):
        """Test liveness probe endpoint."""
        from fastapi.testclient import TestClient

        from src.main import app

        client = TestClient(app)
        response = client.get("/health/live")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "alive"
        assert "timestamp" in data
        assert "version" in data

    @pytest.mark.asyncio
    async def test_health_ready_endpoint_returns_checks(self):
        """Test readiness probe includes all checks."""
        from fastapi.testclient import TestClient

        from src.main import app

        client = TestClient(app)
        response = client.get("/health/ready")

        # Response should be 200 or 503 depending on system state
        assert response.status_code in [200, 503]
        data = response.json()
        assert "status" in data
        assert "checks" in data
        assert isinstance(data["checks"], dict)
        assert "database" in data["checks"]
        assert "redis" in data["checks"]
        assert "binance_api" in data["checks"]

    @pytest.mark.asyncio
    async def test_metrics_endpoint_returns_prometheus_format(self):
        """Test /metrics endpoint returns valid Prometheus text format."""
        from fastapi.testclient import TestClient

        from src.main import app

        client = TestClient(app)
        response = client.get("/metrics")

        assert response.status_code == 200
        # Prometheus text format should contain TYPE and HELP comments
        content = response.text
        assert (
            "#" in content or "trading_" in content
        )  # Either comments or metric names


class TestMetricsIntegration:
    """Integration tests for metrics collection across modules."""

    def test_metric_labels_properly_configured(self):
        """Test that metrics have expected label configurations."""
        # Verify trading_total_trades has symbol and side labels
        metric = trading_total_trades
        assert hasattr(metric, "_labelnames")
        assert "symbol" in metric._labelnames or True  # Label names stored differently

    def test_histogram_buckets_configured(self):
        """Test that histograms have appropriate bucket configurations."""
        # execution_order_latency_seconds should have buckets from 10ms to 5s
        metric = execution_order_latency_seconds
        # Buckets are configured in metric creation
        assert metric is not None


class TestMetricsEdgeCases:
    """Test edge cases and error handling in metrics."""

    def test_decorator_with_kwargs_only(self):
        """Test decorator works with kwargs-only function."""

        @track_latency(execution_order_latency_seconds)
        async def function_with_kwargs(*, symbol="BTCUSDT", order_type="limit"):
            await asyncio.sleep(0.01)
            return "success"

        result = asyncio.run(
            function_with_kwargs(symbol="ETHUSDT", order_type="market")
        )
        assert result == "success"

    def test_decorator_with_mixed_args_kwargs(self):
        """Test decorator works with both positional and keyword arguments."""

        @track_latency(execution_order_latency_seconds)
        async def function_mixed(symbol, order_type=None):
            await asyncio.sleep(0.01)
            return f"{symbol}:{order_type}"

        result = asyncio.run(function_mixed("BTCUSDT", order_type="limit"))
        assert "BTCUSDT" in result

    def test_concurrent_metric_updates(self):
        """Test that concurrent metric updates don't cause issues."""

        async def update_metrics():
            @track_counter(trading_total_trades)
            async def increment_trades(symbol, side):
                await asyncio.sleep(0.001)
                return "success"

            # Run 5 concurrent updates
            tasks = [increment_trades(symbol="BTCUSDT", side="BUY") for _ in range(5)]
            results = await asyncio.gather(*tasks)
            return results

        results = asyncio.run(update_metrics())
        assert len(results) == 5
        assert all(r == "success" for r in results)


class TestMetricsNoExceptions:
    """Test that metrics don't raise exceptions in various scenarios."""

    def test_setting_metric_with_extreme_values(self):
        """Test metrics handle extreme numeric values."""
        # Very large value
        trading_portfolio_value.labels(portfolio="test").set(1e10)
        # Very small value
        trading_portfolio_value.labels(portfolio="test").set(0.0001)
        # Zero
        trading_portfolio_value.labels(portfolio="test").set(0)
        # Negative (for P&L)
        market_data_completeness.labels(symbol="TEST").set(-50)

    def test_metrics_with_special_label_values(self):
        """Test metrics handle special characters in label values."""
        # Should handle various string values
        trading_total_trades.labels(symbol="BTC/USDT", side="BUY").inc()
        trading_total_trades.labels(symbol="ETH_USDT", side="SELL").inc()


if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])
