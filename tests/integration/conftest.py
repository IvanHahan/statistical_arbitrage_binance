"""Shared fixtures for integration tests."""

import asyncio

import pytest

from tests.utils import (
    AsyncHTTPClient,
    DatabaseHelper,
    DockerHelper,
    PrometheusClient,
    ServiceName,
)


@pytest.fixture(scope="session")
def event_loop():
    """Create an event loop for the test session."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    yield loop
    loop.close()


@pytest.fixture
def docker_helper():
    """Provide Docker helper for managing services."""
    return DockerHelper()


@pytest.fixture
def database_helper():
    """Provide database helper for querying."""
    return DatabaseHelper()


@pytest.fixture
def http_client():
    """Provide HTTP client for API testing."""
    return AsyncHTTPClient("http://localhost:8000")


@pytest.fixture
def prometheus_client():
    """Provide Prometheus client for metrics queries."""
    return PrometheusClient()


@pytest.fixture(scope="session", autouse=True)
async def setup_services(event_loop):
    """Start Docker services before tests and clean up after.

    This fixture runs once per test session.
    """
    docker = DockerHelper()

    # Start services
    print("\n🚀 Starting Docker services...")
    await docker.up()

    # Wait for all services to be healthy
    print("⏳ Waiting for services to be healthy...")
    services_to_check = [
        ServiceName.DB,
        ServiceName.REDIS,
        ServiceName.PROMETHEUS,
        ServiceName.APP,
    ]

    for service in services_to_check:
        max_attempts = 60
        for attempt in range(max_attempts):
            is_healthy = await docker.is_service_healthy(service)
            if is_healthy:
                print(f"✅ {service.value} is healthy")
                break
            if attempt < max_attempts - 1:
                await asyncio.sleep(1)
        else:
            logs = await docker.logs(service, tail=50)
            raise RuntimeError(
                f"Service {service.value} failed to become healthy. Logs:\n{logs}"
            )

    print("✅ All services are healthy\n")
    yield

    # Clean up
    print("\n🛑 Stopping Docker services...")
    await docker.down()
    print("✅ Services stopped\n")


@pytest.fixture
async def api_ready(http_client, event_loop):
    """Wait for API to be ready.

    This fixture waits for the health check endpoint to respond successfully.
    """
    max_attempts = 60

    async def api_is_ready():
        return await http_client.health_check()

    for attempt in range(max_attempts):
        try:
            async with http_client:
                result = await api_is_ready()
                if result:
                    return
        except Exception:
            pass

        if attempt < max_attempts - 1:
            await asyncio.sleep(1)

    raise RuntimeError("API failed to become ready")


@pytest.fixture
async def db_ready(database_helper):
    """Wait for database to be ready and initialize connection."""
    max_attempts = 60

    for attempt in range(max_attempts):
        try:
            await database_helper.connect()
            # Test the connection
            await database_helper.query("SELECT 1")
            break
        except Exception:
            await database_helper.disconnect()
            if attempt < max_attempts - 1:
                await asyncio.sleep(1)
    else:
        raise RuntimeError("Database failed to become ready")

    yield database_helper

    # Cleanup
    await database_helper.disconnect()


@pytest.fixture
async def prometheus_ready(prometheus_client):
    """Wait for Prometheus to be ready."""
    max_attempts = 60

    for attempt in range(max_attempts):
        if await prometheus_client.health_check():
            return
        if attempt < max_attempts - 1:
            await asyncio.sleep(1)

    raise RuntimeError("Prometheus failed to become ready")


@pytest.fixture
def integration_test_config():
    """Provide integration test configuration."""
    return {
        "api_base_url": "http://localhost:8000",
        "db_host": "localhost",
        "db_port": 5432,
        "db_name": "trading_db",
        "db_user": "postgres",
        "db_password": "postgres",
        "redis_host": "localhost",
        "redis_port": 6379,
        "prometheus_url": "http://localhost:9090",
        "grafana_url": "http://localhost:3000",
        "market_data_wait_timeout": 30.0,
        "signal_generation_timeout": 30.0,
        "order_execution_timeout": 30.0,
        "portfolio_update_timeout": 10.0,
    }
