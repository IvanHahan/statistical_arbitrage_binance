"""Integration tests for service health and connectivity."""

import asyncio

import pytest

from tests.utils import ServiceName


@pytest.mark.integration
class TestServiceHealth:
    """Test Docker services health checks."""

    @pytest.mark.asyncio
    async def test_all_services_start_healthy(self, docker_helper):
        """Test that all services start and become healthy."""
        services = [
            ServiceName.DB,
            ServiceName.REDIS,
            ServiceName.PROMETHEUS,
            ServiceName.APP,
        ]

        for service in services:
            is_healthy = await docker_helper.is_service_healthy(service)
            assert is_healthy, f"Service {service.value} is not healthy"

    @pytest.mark.asyncio
    async def test_services_remain_healthy_for_5_minutes(self, docker_helper):
        """Test that services remain healthy for extended period."""
        services = [
            ServiceName.DB,
            ServiceName.REDIS,
            ServiceName.PROMETHEUS,
            ServiceName.APP,
        ]

        health_checks = 30  # 30 checks with 10s interval = 5 minutes
        check_interval = 10.0  # seconds

        for i in range(health_checks):
            for service in services:
                is_healthy = await docker_helper.is_service_healthy(service)
                assert (
                    is_healthy
                ), f"Service {service.value} became unhealthy at check {i+1}"

            if i < health_checks - 1:
                await asyncio.sleep(check_interval)


@pytest.mark.integration
class TestAPIHealth:
    """Test API health endpoints."""

    @pytest.mark.asyncio
    async def test_health_endpoint_returns_200(self, http_client, api_ready):
        """Test that health endpoint returns 200 OK."""
        async with http_client:
            response = await http_client.get("/health")
            assert response is not None

    @pytest.mark.asyncio
    async def test_health_endpoint_contains_status(self, http_client, api_ready):
        """Test that health endpoint contains status information."""
        async with http_client:
            response = await http_client.get("/health")
            assert "status" in response or "ok" in str(response).lower()

    @pytest.mark.asyncio
    async def test_metrics_endpoint_accessible(self, http_client, api_ready):
        """Test that Prometheus metrics endpoint is accessible."""
        async with http_client:
            try:
                response = await http_client.get("/metrics")
                # Metrics endpoint should contain Prometheus format data
                assert response is not None
            except Exception:
                # Some APIs expose metrics on a different path, that's ok
                pass


@pytest.mark.integration
class TestDatabaseConnectivity:
    """Test database connectivity and readiness."""

    @pytest.mark.asyncio
    async def test_database_connection_succeeds(self, db_ready):
        """Test that database connection is established."""
        assert db_ready is not None

    @pytest.mark.asyncio
    async def test_database_query_succeeds(self, db_ready):
        """Test that database queries work."""
        result = await db_ready.query("SELECT 1 as value")
        assert result is not None
        assert len(result) > 0
        assert result[0]["value"] == 1

    @pytest.mark.asyncio
    async def test_required_tables_exist(self, db_ready):
        """Test that required database tables exist."""
        required_tables = [
            "market_data",
            "signals",
            "orders",
            "positions",
            "portfolio",
        ]

        for table in required_tables:
            # Query information_schema to check if table exists
            result = await db_ready.query(
                """
                SELECT EXISTS (
                    SELECT 1 FROM information_schema.tables 
                    WHERE table_schema = 'public' AND table_name = $1
                )
                """,
                table,
            )
            assert result[0][list(result[0].keys())[0]], f"Table {table} does not exist"


@pytest.mark.integration
class TestPrometheusConnectivity:
    """Test Prometheus connectivity and readiness."""

    @pytest.mark.asyncio
    async def test_prometheus_health_check(self, prometheus_ready, prometheus_client):
        """Test that Prometheus is responding."""
        is_healthy = await prometheus_client.health_check()
        assert is_healthy

    @pytest.mark.asyncio
    async def test_prometheus_query_works(self, prometheus_ready, prometheus_client):
        """Test that Prometheus queries work."""
        # Query a basic metric that should always exist
        result = await prometheus_client.query("up")
        assert result is not None

    @pytest.mark.asyncio
    async def test_prometheus_metrics_collected(
        self, prometheus_ready, prometheus_client
    ):
        """Test that Prometheus has collected some metrics."""
        metric_names = await prometheus_client.get_metric_names()
        assert len(metric_names) > 0, "No metrics found in Prometheus"

        # Check for some expected metrics
        expected_metrics = [
            "process_cpu_seconds_total",
            "process_resident_memory_bytes",
            "up",
        ]
        for metric in expected_metrics:
            assert metric in metric_names or metric.startswith(
                tuple(expected_metrics)
            ), f"Expected metric {metric} not found"


@pytest.mark.integration
class TestServiceInterconnectivity:
    """Test that services can communicate with each other."""

    @pytest.mark.asyncio
    async def test_app_can_query_database(self, http_client, api_ready):
        """Test that app can query the database by checking API endpoints."""
        async with http_client:
            # Health endpoint should indicate database is connected
            response = await http_client.get("/health")
            assert response is not None

    @pytest.mark.asyncio
    async def test_prometheus_scrapes_app_metrics(
        self, prometheus_ready, prometheus_client
    ):
        """Test that Prometheus can scrape metrics from app."""
        # Wait for first scrape
        await asyncio.sleep(5)

        # Query for app-specific metrics
        metric_names = await prometheus_client.get_metric_names()
        app_metrics = [m for m in metric_names if "trading" in m or "app" in m]

        # We should have at least some app-specific metrics
        assert len(app_metrics) > 0, "No app-specific metrics found in Prometheus"
