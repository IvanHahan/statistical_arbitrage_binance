"""Simple tests for migrated BinanceClient."""

import pytest
from unittest.mock import MagicMock, patch, AsyncMock
from src.execution.binance_client import BinanceClient, RateLimitConfig, RetryConfig, CircuitBreakerConfig


@pytest.fixture
def binance_client():
    """Create a BinanceClient with mocked Spot."""
    with patch("src.execution.binance_client.Spot") as mock_spot:
        mock_spot_instance = MagicMock()
        mock_spot.return_value = mock_spot_instance
        
        client = BinanceClient(
            api_key="test_key",
            secret_key="test_secret",
            testnet=True,
            rate_limit_config=RateLimitConfig(),
            retry_config=RetryConfig(max_retries=2),
            circuit_breaker_config=CircuitBreakerConfig(),
        )
        yield client


class TestBinanceClientMigration:
    """Test the migrated BinanceClient with binance-connector."""
    
    def test_client_initialization(self, binance_client):
        """Test that client initializes with spot_client."""
        assert binance_client.spot_client is not None
        assert binance_client.rate_limiter is not None
        assert binance_client.circuit_breaker is not None
    
    @pytest.mark.asyncio
    async def test_fetch_ticker_success(self, binance_client):
        """Test ticker fetch with mocked response."""
        mock_response = {"symbol": "BTCUSDT", "lastPrice": "42000.0"}
        binance_client.spot_client.ticker_24hr = MagicMock(return_value=mock_response)
        
        response = await binance_client.fetch_ticker("BTCUSDT")
        
        assert response.success
        assert response.data == mock_response
        assert response.error is None
    
    @pytest.mark.asyncio
    async def test_fetch_order_book_success(self, binance_client):
        """Test order book fetch."""
        mock_response = {"bids": [[42000, 1.0]], "asks": [[42001, 1.0]]}
        binance_client.spot_client.depth = MagicMock(return_value=mock_response)
        
        response = await binance_client.fetch_order_book("BTCUSDT", limit=20)
        
        assert response.success
        assert response.data == mock_response
    
    @pytest.mark.asyncio
    async def test_create_order_success(self, binance_client):
        """Test order creation."""
        mock_response = {"orderId": 123, "status": "NEW"}
        binance_client.spot_client.new_order = MagicMock(return_value=mock_response)
        
        response = await binance_client.create_order(
            symbol="BTCUSDT",
            order_type="LIMIT",
            side="BUY",
            amount=1.0,
            price=42000.0
        )
        
        assert response.success
        assert response.data == mock_response
    
    @pytest.mark.asyncio
    async def test_error_handling(self, binance_client):
        """Test error handling with binance-connector."""
        binance_client.spot_client.ticker_24hr = MagicMock(
            side_effect=Exception("API Error")
        )
        
        response = await binance_client.fetch_ticker("BTCUSDT")
        
        assert not response.success
        assert response.error is not None

