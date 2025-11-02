"""Integration tests for FastAPI endpoints."""

import pytest
from fastapi.testclient import TestClient

from src.main import app


@pytest.fixture
def client():
    """Create test client."""
    return TestClient(app)


class TestHealthEndpoints:
    """Test health check endpoints."""

    def test_health_basic(self, client):
        """Test basic health endpoint."""
        response = client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_health_db(self, client):
        """Test database health endpoint.

        Note: Requires TimescaleDB running on localhost:5432
        """
        response = client.get("/health/db")
        assert response.status_code in [200, 503]
        data = response.json()

        if response.status_code == 200:
            assert data["status"] == "ok"
            assert "database" in data
            assert data["database"]["status"] == "ok"
            assert "latency_ms" in data["database"]
        else:
            assert data["status"] == "error"
