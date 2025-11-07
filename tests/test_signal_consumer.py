"""Integration tests for signal consumer and trading pipeline.

Tests the full flow:
Signal generation → Redis publish → Consumer read → Order execution → Portfolio tracking
"""

from unittest.mock import AsyncMock, Mock

import pytest

from src.execution.execution_engine import ExecutionResult, OrderStatus
from src.strategies.base_strategy import SignalType
from src.trading.signal_consumer import SignalConsumer, SignalConsumerConfig


@pytest.fixture
def mock_binance_client():
    """Mock Binance client."""
    client = AsyncMock()
    client.close = AsyncMock()
    return client


@pytest.fixture
def mock_portfolio_manager():
    """Mock portfolio manager."""
    pm = AsyncMock()
    pm.record_trade = AsyncMock()  # Used by ExecutionEngine
    pm.get_portfolio_metrics = Mock(
        return_value=Mock(
            total_balance=100000.0,
            cash_balance=95000.0,
            equity_value=5000.0,
        )
    )
    return pm


@pytest.fixture
def mock_redis_client():
    """Mock Redis client."""
    redis = AsyncMock()
    redis.client = AsyncMock()
    redis.client.xgroup_create = AsyncMock()
    redis.client.xreadgroup = AsyncMock()
    redis.client.xack = AsyncMock()
    return redis


@pytest.fixture
def signal_consumer(mock_binance_client, mock_portfolio_manager, mock_redis_client):
    """Create signal consumer instance."""
    return SignalConsumer(
        binance_client=mock_binance_client,
        portfolio_manager=mock_portfolio_manager,
        redis_client=mock_redis_client,
        consumer_config=SignalConsumerConfig(
            enable_trading=True,
            position_size_usd=1000.0,
        ),
    )


class TestSignalConsumerBasics:
    """Test basic signal consumer functionality."""

    @pytest.mark.asyncio
    async def test_consumer_initialization(self, signal_consumer):
        """Test signal consumer initializes correctly."""
        assert signal_consumer.running is False
        assert signal_consumer.signals_processed == 0
        assert signal_consumer.orders_executed == 0
        assert signal_consumer.orders_failed == 0

    @pytest.mark.asyncio
    async def test_consumer_metrics(self, signal_consumer):
        """Test signal consumer metrics reporting."""
        signal_consumer.signals_processed = 10
        signal_consumer.orders_executed = 8
        signal_consumer.orders_failed = 2

        metrics = signal_consumer.get_metrics()
        assert metrics["signals_processed"] == 10
        assert metrics["orders_executed"] == 8
        assert metrics["orders_failed"] == 2
        assert metrics["success_rate"] == 0.8


class TestSignalParsing:
    """Test signal parsing from Redis messages."""

    @pytest.mark.asyncio
    async def test_parse_buy_signal(self, signal_consumer):
        """Test parsing BUY signal from Redis."""
        message_data = {
            b"signal": b"BUY",
            b"pair": b"BTCUSDT/ETHUSDT",
            b"z_score": b"2.5",
            b"correlation": b"0.85",
            b"confidence": b"0.92",
            b"timestamp": b"2025-11-07T12:00:00",
            b"metadata": b"{}",
        }

        signal = signal_consumer._parse_signal(message_data)

        assert signal is not None
        assert signal.signal == SignalType.BUY
        assert signal.pair == ("BTCUSDT", "ETHUSDT")
        assert signal.z_score == 2.5
        assert signal.correlation == 0.85
        assert signal.confidence == 0.92

    @pytest.mark.asyncio
    async def test_parse_sell_signal(self, signal_consumer):
        """Test parsing SELL signal from Redis."""
        message_data = {
            b"signal": b"SELL",
            b"pair": b"LTCUSDT/XRPUSDT",
            b"z_score": b"-1.8",
            b"correlation": b"0.75",
            b"confidence": b"0.78",
            b"timestamp": b"2025-11-07T12:00:00",
            b"metadata": b"{}",
        }

        signal = signal_consumer._parse_signal(message_data)

        assert signal is not None
        assert signal.signal == SignalType.SELL
        assert signal.pair == ("LTCUSDT", "XRPUSDT")

    @pytest.mark.asyncio
    async def test_parse_invalid_signal_type(self, signal_consumer):
        """Test parsing invalid signal type."""
        message_data = {
            b"signal": b"INVALID",
            b"pair": b"BTCUSDT/ETHUSDT",
        }

        signal = signal_consumer._parse_signal(message_data)
        assert signal is None

    @pytest.mark.asyncio
    async def test_parse_invalid_pair_format(self, signal_consumer):
        """Test parsing invalid pair format."""
        message_data = {
            b"signal": b"BUY",
            b"pair": b"BTCUSDT",  # Missing second symbol
        }

        signal = signal_consumer._parse_signal(message_data)
        assert signal is None


class TestSignalToSideConversion:
    """Test conversion of signal types to order sides."""

    def test_buy_signal_to_buy_side(self, signal_consumer):
        """Test BUY signal converts to BUY side."""
        side = signal_consumer._signal_to_side(SignalType.BUY)
        assert side == "BUY"

    def test_sell_signal_to_sell_side(self, signal_consumer):
        """Test SELL signal converts to SELL side."""
        side = signal_consumer._signal_to_side(SignalType.SELL)
        assert side == "SELL"


class TestQuantityCalculation:
    """Test order quantity calculation."""

    @pytest.mark.asyncio
    async def test_calculate_quantity_default(self, signal_consumer):
        """Test quantity calculation with default position size."""
        # Mock ticker response
        from src.execution.binance_client import APIResponse

        mock_ticker = APIResponse(
            success=True, data={"lastPrice": "50000.00"}, latency_ms=100.0
        )
        signal_consumer.binance_client.fetch_ticker = AsyncMock(
            return_value=mock_ticker
        )

        quantity = await signal_consumer._calculate_quantity("BTCUSDT")
        # Position size $1000 / BTC $50k = 0.02 BTC
        assert quantity is not None
        assert quantity == 0.02

    @pytest.mark.asyncio
    async def test_calculate_quantity_different_symbols(self, signal_consumer):
        """Test quantity calculation with different symbol prices."""
        from src.execution.binance_client import APIResponse

        # Mock different prices for different symbols
        async def mock_fetch_ticker(symbol):
            if symbol == "BTCUSDT":
                return APIResponse(
                    success=True, data={"lastPrice": "50000.00"}, latency_ms=100.0
                )
            elif symbol == "ETHUSDT":
                return APIResponse(
                    success=True, data={"lastPrice": "2500.00"}, latency_ms=100.0
                )

        signal_consumer.binance_client.fetch_ticker = AsyncMock(
            side_effect=mock_fetch_ticker
        )

        qty_btc = await signal_consumer._calculate_quantity("BTCUSDT")
        qty_eth = await signal_consumer._calculate_quantity("ETHUSDT")

        # Quantities should be different based on price
        # $1000 / $50000 = 0.02 BTC
        # $1000 / $2500 = 0.4 ETH
        assert qty_btc == 0.02
        assert qty_eth == 0.4
        assert qty_btc != qty_eth

    @pytest.mark.asyncio
    async def test_calculate_quantity_failed_ticker_fetch(self, signal_consumer):
        """Test quantity calculation handles ticker fetch failure."""
        from src.execution.binance_client import APIResponse

        # Mock failed ticker response
        mock_ticker = APIResponse(
            success=False,
            error={"code": "API_ERROR", "message": "Connection failed"},
            latency_ms=100.0,
        )
        signal_consumer.binance_client.fetch_ticker = AsyncMock(
            return_value=mock_ticker
        )

        quantity = await signal_consumer._calculate_quantity("BTCUSDT")
        assert quantity is None

    @pytest.mark.asyncio
    async def test_calculate_quantity_invalid_price(self, signal_consumer):
        """Test quantity calculation handles invalid price."""
        from src.execution.binance_client import APIResponse

        # Mock ticker with invalid price
        mock_ticker = APIResponse(
            success=True, data={"lastPrice": "0"}, latency_ms=100.0
        )
        signal_consumer.binance_client.fetch_ticker = AsyncMock(
            return_value=mock_ticker
        )

        quantity = await signal_consumer._calculate_quantity("BTCUSDT")
        assert quantity is None


class TestConsumerGroupManagement:
    """Test Redis consumer group management."""

    @pytest.mark.asyncio
    async def test_ensure_consumer_group_creates_group(self, signal_consumer):
        """Test consumer group creation."""
        signal_consumer.redis_client.client.xgroup_create = AsyncMock()

        await signal_consumer._ensure_consumer_group()

        signal_consumer.redis_client.client.xgroup_create.assert_called_once()
        call_kwargs = signal_consumer.redis_client.client.xgroup_create.call_args
        assert "market_data:signals" in call_kwargs[0] or "market_data:signals" in str(
            call_kwargs
        )

    @pytest.mark.asyncio
    async def test_ensure_consumer_group_ignores_existing(self, signal_consumer):
        """Test consumer group creation handles existing group."""
        signal_consumer.redis_client.client.xgroup_create = AsyncMock(
            side_effect=Exception("BUSYGROUP Consumer already exists")
        )

        # Should not raise
        await signal_consumer._ensure_consumer_group()


class TestSignalExecution:
    """Test signal processing and order execution."""

    @pytest.mark.asyncio
    async def test_process_signal_with_successful_order(self, signal_consumer):
        """Test signal processing with successful order execution."""
        from src.execution.binance_client import APIResponse

        # Mock execution engine
        mock_result = ExecutionResult(
            success=True,
            order_id="123456",
            client_order_id="client_123",
            status=OrderStatus.FILLED.value,
            filled_amount=0.02,
            average_price=50000.0,
        )
        signal_consumer.execution_engine.place_order = AsyncMock(
            return_value=mock_result
        )

        # Mock risk manager
        signal_consumer.risk_manager.validate_signal = Mock(
            return_value=Mock(approved=True, reason="")
        )

        # Mock ticker response for quantity calculation
        mock_ticker = APIResponse(
            success=True, data={"lastPrice": "50000.00"}, latency_ms=100.0
        )
        signal_consumer.binance_client.fetch_ticker = AsyncMock(
            return_value=mock_ticker
        )

        # Parse signal message
        message_data = {
            b"signal": b"BUY",
            b"pair": b"BTCUSDT/ETHUSDT",
            b"z_score": b"2.5",
            b"correlation": b"0.85",
            b"confidence": b"0.92",
            b"timestamp": b"2025-11-07T12:00:00",
            b"metadata": b"{}",
        }

        # Process signal
        await signal_consumer._process_signal(b"message_id_1", message_data)

        # Verify order was placed
        signal_consumer.execution_engine.place_order.assert_called_once()
        assert signal_consumer.orders_executed == 1
        assert signal_consumer.orders_failed == 0

        # Portfolio is updated by ExecutionEngine.place_order(), not by SignalConsumer
        # (we removed the redundant add_trade call)

    @pytest.mark.asyncio
    async def test_process_signal_risk_rejection(self, signal_consumer):
        """Test signal rejection by risk manager."""
        from src.execution.binance_client import APIResponse

        # Mock risk manager to reject signal
        signal_consumer.risk_manager.validate_signal = Mock(
            return_value=Mock(approved=False, reason="Confidence too low")
        )

        # Mock execution engine place_order to be an AsyncMock so we can check call_count
        signal_consumer.execution_engine.place_order = AsyncMock()

        # Mock ticker response (even though it won't be used due to risk rejection)
        mock_ticker = APIResponse(
            success=True, data={"lastPrice": "50000.00"}, latency_ms=100.0
        )
        signal_consumer.binance_client.fetch_ticker = AsyncMock(
            return_value=mock_ticker
        )

        message_data = {
            b"signal": b"BUY",
            b"pair": b"BTCUSDT/ETHUSDT",
            b"z_score": b"0.1",
            b"correlation": b"0.5",
            b"confidence": b"0.3",
            b"timestamp": b"2025-11-07T12:00:00",
            b"metadata": b"{}",
        }

        await signal_consumer._process_signal(b"message_id_1", message_data)

        # Verify order was NOT placed
        assert signal_consumer.execution_engine.place_order.call_count == 0
        assert signal_consumer.orders_failed == 1
        assert signal_consumer.orders_executed == 0

    @pytest.mark.asyncio
    async def test_process_signal_trading_disabled(self, signal_consumer):
        """Test signal processing when trading is disabled."""
        from src.execution.binance_client import APIResponse

        signal_consumer.consumer_config.enable_trading = False

        # Mock risk manager to approve
        signal_consumer.risk_manager.validate_signal = Mock(
            return_value=Mock(approved=True, reason="")
        )

        # Mock execution engine place_order to be an AsyncMock so we can check call_count
        signal_consumer.execution_engine.place_order = AsyncMock()

        # Mock ticker response (even though it won't be used due to trading disabled)
        mock_ticker = APIResponse(
            success=True, data={"lastPrice": "50000.00"}, latency_ms=100.0
        )
        signal_consumer.binance_client.fetch_ticker = AsyncMock(
            return_value=mock_ticker
        )

        message_data = {
            b"signal": b"BUY",
            b"pair": b"BTCUSDT/ETHUSDT",
            b"z_score": b"2.5",
            b"correlation": b"0.85",
            b"confidence": b"0.92",
            b"timestamp": b"2025-11-07T12:00:00",
            b"metadata": b"{}",
        }

        await signal_consumer._process_signal(b"message_id_1", message_data)

        # Verify order was NOT placed
        assert signal_consumer.execution_engine.place_order.call_count == 0


class TestBatchConsumption:
    """Test batch signal consumption from Redis."""

    @pytest.mark.asyncio
    async def test_consume_batch_no_signals(self, signal_consumer):
        """Test batch consumption with no new signals."""
        signal_consumer.redis_client.client.xreadgroup = AsyncMock(return_value=None)

        await signal_consumer._consume_batch()

        # Should complete without error
        assert signal_consumer.signals_processed == 0

    @pytest.mark.asyncio
    async def test_consume_batch_with_signals(self, signal_consumer):
        """Test batch consumption with multiple signals."""
        # Mock Redis stream messages
        messages = [
            (
                b"message_1",
                {
                    b"signal": b"BUY",
                    b"pair": b"BTCUSDT/ETHUSDT",
                    b"z_score": b"2.5",
                    b"correlation": b"0.85",
                    b"confidence": b"0.92",
                    b"timestamp": b"2025-11-07T12:00:00",
                    b"metadata": b"{}",
                },
            ),
        ]

        signal_consumer.redis_client.client.xreadgroup = AsyncMock(
            return_value=[(b"market_data:signals", messages)]
        )

        # Mock successful order execution
        mock_result = ExecutionResult(
            success=True,
            order_id="123456",
            client_order_id="client_123",
            status=OrderStatus.FILLED.value,
            filled_amount=0.01,
            average_price=50000.0,
        )
        signal_consumer.execution_engine.place_order = AsyncMock(
            return_value=mock_result
        )

        # Mock risk manager
        signal_consumer.risk_manager.validate_signal = Mock(
            return_value=Mock(approved=True, reason="")
        )

        await signal_consumer._consume_batch()

        # Verify batch was processed
        assert signal_consumer.signals_processed == 1
        signal_consumer.redis_client.client.xack.assert_called()


class TestConsumerStartStop:
    """Test consumer lifecycle."""

    @pytest.mark.asyncio
    async def test_consumer_stop(self, signal_consumer):
        """Test consumer stop signal."""
        signal_consumer.running = True

        await signal_consumer.stop()

        assert signal_consumer.running is False
