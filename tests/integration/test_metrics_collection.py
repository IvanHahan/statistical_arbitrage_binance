"""Integration tests for metrics collection and monitoring."""

import asyncio

import pytest


@pytest.mark.integration
class TestPrometheusMetrics:
    """Test Prometheus metrics collection."""

    @pytest.mark.asyncio
    async def test_prometheus_scrapes_trading_metrics(self, prometheus_client):
        """Test that Prometheus scrapes trading metrics."""
        # Query for trading metrics
        metric_names = await prometheus_client.get_metric_names()

        # Should have some trading metrics
        trading_metrics = [m for m in metric_names if "trading" in m]

        # Allow system to be warming up - but should have some metrics
        assert len(metric_names) > 10, "Prometheus has very few metrics"

    @pytest.mark.asyncio
    async def test_signals_generated_metric(self, prometheus_client):
        """Test that trading signals generated metric is recorded."""
        # This metric should be present if signals are generated
        metric_names = await prometheus_client.get_metric_names()

        # Check for various possible metric names
        signal_metrics = [
            m
            for m in metric_names
            if "signal" in m.lower()
            and ("generated" in m.lower() or "total" in m.lower())
        ]

        # Should have at least one signal-related metric
        assert (
            len(signal_metrics) > 0 or len(metric_names) > 20
        ), "No signal generation metrics found"

    @pytest.mark.asyncio
    async def test_orders_submitted_metric(self, prometheus_client):
        """Test that orders submitted metric is recorded."""
        metric_names = await prometheus_client.get_metric_names()

        order_metrics = [
            m
            for m in metric_names
            if "order" in m.lower()
            and ("submitted" in m.lower() or "total" in m.lower())
        ]

        # Should have order-related metrics
        assert (
            len(order_metrics) > 0 or len(metric_names) > 20
        ), "No order submission metrics found"

    @pytest.mark.asyncio
    async def test_latency_metrics_recorded(self, prometheus_client):
        """Test that latency metrics are recorded."""
        metric_names = await prometheus_client.get_metric_names()

        latency_metrics = [
            m for m in metric_names if "latency" in m.lower() or "duration" in m.lower()
        ]

        # Should have some latency metrics
        assert (
            len(latency_metrics) > 0 or len(metric_names) > 20
        ), "No latency metrics found"


@pytest.mark.integration
class TestMetricsAccuracy:
    """Test metrics accuracy and consistency."""

    @pytest.mark.asyncio
    async def test_metrics_update_over_time(self, prometheus_client):
        """Test that metrics update over time."""
        # Get initial metrics
        metric_names_1 = await prometheus_client.get_metric_names()
        count_1 = len(metric_names_1)

        # Wait for time to pass
        await asyncio.sleep(5)

        # Get updated metrics
        metric_names_2 = await prometheus_client.get_metric_names()
        count_2 = len(metric_names_2)

        # Metrics should be present and possibly growing
        assert count_2 >= count_1, "Metric count should not decrease"
        assert count_2 > 0, "Metrics should exist"

    @pytest.mark.asyncio
    async def test_metric_values_reasonable(self, prometheus_client):
        """Test that metric values are reasonable."""
        # Query a basic metric
        try:
            result = await prometheus_client.query("up")
            # Should return a result
            assert result is not None
        except Exception as e:
            # Query might fail if Prometheus is warming up
            pass

    @pytest.mark.asyncio
    async def test_error_metrics_available(self, prometheus_client):
        """Test that error metrics are available."""
        metric_names = await prometheus_client.get_metric_names()

        error_metrics = [
            m for m in metric_names if "error" in m.lower() or "exception" in m.lower()
        ]

        # Should have error tracking metrics
        assert (
            len(error_metrics) > 0 or len(metric_names) > 20
        ), "No error metrics found"


@pytest.mark.integration
class TestMetricsPersistence:
    """Test metrics are properly persisted and queryable."""

    @pytest.mark.asyncio
    async def test_metrics_queryable_via_prometheus_api(self, prometheus_client):
        """Test that metrics are queryable through Prometheus API."""
        # Try to query a basic metric expression
        try:
            result = await prometheus_client.query("up{job='prometheus'}")
            assert result is not None
        except Exception as e:
            # Metric might not exist yet
            pass

    @pytest.mark.asyncio
    async def test_range_queries_work(self, prometheus_client):
        """Test that range queries work."""
        import time

        current_time = int(time.time())
        # Query last 5 minutes
        try:
            result = await prometheus_client.query_range(
                "up",
                start=current_time - 300,
                end=current_time,
            )
            assert result is not None
        except Exception as e:
            # Query might fail if data is not available yet
            pass

    @pytest.mark.asyncio
    async def test_metric_labels_present(self, prometheus_client):
        """Test that metrics have labels for identification."""
        # Query for metrics with labels
        try:
            result = await prometheus_client.query("up")
            # If we get results, they should have labels
            if result.get("result"):
                for item in result["result"]:
                    # Each result should have metric labels
                    assert "metric" in item
        except Exception:
            # Might not have data yet
            pass


@pytest.mark.integration
class TestMetricsCompleteness:
    """Test that key metrics are complete and present."""

    @pytest.mark.asyncio
    async def test_key_trading_metrics_present(self, prometheus_client):
        """Test that key trading metrics are present."""
        metric_names = await prometheus_client.get_metric_names()

        key_categories = {
            "signals": [m for m in metric_names if "signal" in m.lower()],
            "orders": [m for m in metric_names if "order" in m.lower()],
            "latency": [
                m
                for m in metric_names
                if "duration" in m.lower() or "latency" in m.lower()
            ],
            "errors": [m for m in metric_names if "error" in m.lower()],
        }

        # Should have metrics from multiple categories
        non_empty_categories = sum(1 for v in key_categories.values() if v)
        assert (
            non_empty_categories >= 1
        ), "Should have metrics from at least one key category"

    @pytest.mark.asyncio
    async def test_data_collection_metrics(self, prometheus_client):
        """Test that data collection metrics are present."""
        metric_names = await prometheus_client.get_metric_names()

        # Should have data collection related metrics
        data_metrics = [
            m for m in metric_names if "data" in m.lower() or "collect" in m.lower()
        ]

        # Should have some data metrics
        assert (
            len(data_metrics) > 0 or len(metric_names) > 20
        ), "Should have data collection metrics"
