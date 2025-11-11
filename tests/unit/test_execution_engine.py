"""Unit tests for ExecutionEngine."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from src.domain import Order, Signal, StrategyMetadata, TradeLeg
from src.execution import ConfigurationError, ExecutionConfig, ExecutionEngine


@pytest.fixture
def mock_client():
    """Create mock BinanceClient."""
    client = AsyncMock()
    return client


@pytest.fixture
def futures_config():
    """ExecutionConfig for futures trading."""
    return ExecutionConfig(
        client_type="futures",
        order_timeout_seconds=30,
        max_retries=3,
        leverage_ratio=3.0,
        margin_mode="ISOLATED",
    )


@pytest.fixture
def spot_config():
    """ExecutionConfig for spot trading."""
    return ExecutionConfig(
        client_type="spot",
        order_timeout_seconds=30,
        max_retries=3,
    )


@pytest.fixture
def sample_signal():
    """Create sample trading signal with 2 legs."""
    return Signal(
        signal_id=str(uuid4()),
        strategy=StrategyMetadata(
            strategy_id="pair_btc_eth",
            strategy_type="pair_arbitrage",
        ),
        signal_type="OPEN",
        legs=[
            TradeLeg(
                symbol="BTCUSDT",
                side="BUY",
                target_size_usd=10000,
                expected_price=50000,
            ),
            TradeLeg(
                symbol="ETHUSDT",
                side="SELL",
                target_size_usd=10000,
                expected_price=3000,
            ),
        ],
        confidence=0.95,
    )


@pytest.fixture
def filled_order():
    """Create sample filled order."""
    return Order(
        symbol="BTCUSDT",
        side="BUY",
        qty=0.2,
        order_type="market",
        status="FILLED",
        order_id="12345",
        filled_qty=0.2,
        avg_price=50000,
        commission=0.001,
        latency_ms=100,
        market="futures",
    )


class TestExecutionConfigValidation:
    """Test ExecutionConfig validation."""

    def test_futures_config_valid(self, futures_config):
        """Futures config with leverage and margin mode should be valid."""
        engine = ExecutionEngine(mock_client=AsyncMock(), config=futures_config)
        assert engine.config.client_type == "futures"
        assert engine.config.leverage_ratio == 3.0
        assert engine.config.margin_mode == "ISOLATED"

    def test_spot_config_valid(self, spot_config):
        """Spot config without leverage should be valid."""
        engine = ExecutionEngine(mock_client=AsyncMock(), config=spot_config)
        assert engine.config.client_type == "spot"
        assert engine.config.leverage_ratio is None

    def test_futures_config_missing_leverage(self):
        """Futures config without leverage_ratio should raise error."""
        config = ExecutionConfig(
            client_type="futures",
            order_timeout_seconds=30,
            max_retries=3,
            margin_mode="ISOLATED",
        )
        with pytest.raises(ConfigurationError, match="leverage_ratio"):
            ExecutionEngine(mock_client=AsyncMock(), config=config)

    def test_futures_config_missing_margin_mode(self):
        """Futures config without margin_mode should raise error."""
        config = ExecutionConfig(
            client_type="futures",
            order_timeout_seconds=30,
            max_retries=3,
            leverage_ratio=3.0,
        )
        with pytest.raises(ConfigurationError, match="margin_mode"):
            ExecutionEngine(mock_client=AsyncMock(), config=config)

    def test_futures_config_invalid_margin_mode(self):
        """Futures config with invalid margin_mode should raise error."""
        config = ExecutionConfig(
            client_type="futures",
            order_timeout_seconds=30,
            max_retries=3,
            leverage_ratio=3.0,
            margin_mode="INVALID",
        )
        with pytest.raises(ConfigurationError, match="margin_mode"):
            ExecutionEngine(mock_client=AsyncMock(), config=config)

    def test_spot_config_with_leverage_rejected(self):
        """Spot config with leverage_ratio should raise error."""
        config = ExecutionConfig(
            client_type="spot",
            order_timeout_seconds=30,
            max_retries=3,
            leverage_ratio=3.0,
        )
        with pytest.raises(ConfigurationError, match="leverage"):
            ExecutionEngine(mock_client=AsyncMock(), config=config)

    def test_spot_config_with_margin_mode_rejected(self):
        """Spot config with margin_mode should raise error."""
        config = ExecutionConfig(
            client_type="spot",
            order_timeout_seconds=30,
            max_retries=3,
            margin_mode="ISOLATED",
        )
        with pytest.raises(ConfigurationError, match="margin_mode"):
            ExecutionEngine(mock_client=AsyncMock(), config=config)


class TestExecutionEngineSingleLeg:
    """Test single-leg execution."""

    @pytest.mark.asyncio
    async def test_single_leg_execution_success(
        self, mock_client, futures_config, filled_order
    ):
        """Execute single leg successfully."""
        mock_client.place_order.return_value = filled_order

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="test_strategy",
                strategy_type="pair_arbitrage",
            ),
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    target_size_usd=10000,
                    expected_price=50000,
                )
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        assert result.success is True
        assert len(result.orders) == 1
        assert result.orders[0].symbol == "BTCUSDT"
        assert result.orders[0].side == "BUY"
        assert result.orders[0].filled_qty == 0.2
        assert result.total_latency_ms == 100
        mock_client.place_order.assert_called_once()

    @pytest.mark.asyncio
    async def test_single_leg_execution_failure(self, mock_client, futures_config):
        """Single leg execution failure triggers rollback."""
        mock_client.place_order.side_effect = Exception("Order failed")

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="test_strategy",
                strategy_type="pair_arbitrage",
            ),
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    target_size_usd=10000,
                    expected_price=50000,
                )
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        assert result.success is False
        assert "Order failed" in result.error
        assert len(result.orders) == 0


class TestExecutionEngineMultiLeg:
    """Test multi-leg execution."""

    @pytest.mark.asyncio
    async def test_multi_leg_execution_success(
        self, mock_client, futures_config, sample_signal
    ):
        """Execute multi-leg signal successfully."""
        order1 = Order(
            symbol="BTCUSDT",
            side="BUY",
            qty=0.2,
            order_type="market",
            status="FILLED",
            order_id="111",
            filled_qty=0.2,
            avg_price=50000,
            commission=0.001,
            latency_ms=100,
            market="futures",
        )
        order2 = Order(
            symbol="ETHUSDT",
            side="SELL",
            qty=3.33,
            order_type="market",
            status="FILLED",
            order_id="222",
            filled_qty=3.33,
            avg_price=3000,
            commission=0.001,
            latency_ms=120,
            market="futures",
        )

        mock_client.place_order.side_effect = [order1, order2]

        engine = ExecutionEngine(client=mock_client, config=futures_config)
        result = await engine.execute(sample_signal)

        assert result.success is True
        assert len(result.orders) == 2
        assert result.total_latency_ms == 220  # 100 + 120
        assert mock_client.place_order.call_count == 2

    @pytest.mark.asyncio
    async def test_multi_leg_partial_failure_triggers_rollback(
        self, mock_client, futures_config, sample_signal
    ):
        """When second leg fails, first leg should be rolled back."""
        order1 = Order(
            symbol="BTCUSDT",
            side="BUY",
            qty=0.2,
            order_type="market",
            status="FILLED",
            order_id="111",
            filled_qty=0.2,
            avg_price=50000,
            commission=0.001,
            latency_ms=100,
            market="futures",
        )

        # First call succeeds, second fails
        mock_client.place_order.side_effect = [
            order1,
            Exception("Second leg failed"),
        ]

        engine = ExecutionEngine(client=mock_client, config=futures_config)
        result = await engine.execute(sample_signal)

        assert result.success is False
        assert "Second leg failed" in result.error
        assert len(result.orders) == 1  # First order is tracked
        # place_order should be called 3 times: leg1, leg2 (fails), rollback of leg1
        assert mock_client.place_order.call_count == 3

    @pytest.mark.asyncio
    async def test_rollback_reverses_sides(
        self, mock_client, futures_config, sample_signal
    ):
        """Rollback should reverse order sides (BUY -> SELL, SELL -> BUY)."""
        order1 = Order(
            symbol="BTCUSDT",
            side="BUY",
            qty=0.2,
            order_type="market",
            status="FILLED",
            order_id="111",
            filled_qty=0.2,
            avg_price=50000,
            commission=0.001,
            latency_ms=100,
            market="futures",
        )

        mock_client.place_order.side_effect = [
            order1,
            Exception("Second leg failed"),
        ]

        engine = ExecutionEngine(client=mock_client, config=futures_config)
        result = await engine.execute(sample_signal)

        # Check the rollback call (3rd call)
        calls = mock_client.place_order.call_args_list
        rollback_order = calls[2][0][0]  # 3rd call, positional arg

        assert rollback_order.symbol == "BTCUSDT"
        assert rollback_order.side == "SELL"  # Reversed from BUY
        assert rollback_order.qty == 0.2
        assert rollback_order.order_type == "market"


class TestExecutionEngineSpot:
    """Test spot trading execution."""

    @pytest.mark.asyncio
    async def test_spot_execution_success(self, mock_client, spot_config):
        """Spot trading should work without leverage."""
        order = Order(
            symbol="BTCUSDT",
            side="BUY",
            qty=0.2,
            order_type="market",
            status="FILLED",
            order_id="111",
            filled_qty=0.2,
            avg_price=50000,
            commission=0.001,
            latency_ms=100,
            market="spot",
        )

        mock_client.place_order.return_value = order

        engine = ExecutionEngine(client=mock_client, config=spot_config)

        signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="test_strategy",
                strategy_type="pair_arbitrage",
            ),
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    target_size_usd=10000,
                    expected_price=50000,
                )
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        assert result.success is True
        assert result.orders[0].market == "spot"


class TestExecutionEngineQuantityCalculation:
    """Test order quantity calculation from USD target."""

    @pytest.mark.asyncio
    async def test_quantity_calculation_simple(self, mock_client, futures_config):
        """Quantity should be target_size_usd / expected_price."""
        order = Order(
            symbol="BTCUSDT",
            side="BUY",
            qty=0.2,
            order_type="market",
            status="FILLED",
            order_id="111",
            filled_qty=0.2,
            avg_price=50000,
            commission=0.0,
            latency_ms=100,
            market="futures",
        )

        mock_client.place_order.return_value = order

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="test_strategy",
                strategy_type="pair_arbitrage",
            ),
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    target_size_usd=10000,
                    expected_price=50000,  # 10000 / 50000 = 0.2
                )
            ],
            confidence=0.95,
        )

        await engine.execute(signal)

        # Check the order that was placed
        placed_order = mock_client.place_order.call_args[0][0]
        assert placed_order.qty == 0.2

    @pytest.mark.asyncio
    async def test_quantity_calculation_fractional(self, mock_client, futures_config):
        """Quantity should handle fractional results."""
        order = Order(
            symbol="ETHUSDT",
            side="BUY",
            qty=3.33,
            order_type="market",
            status="FILLED",
            order_id="111",
            filled_qty=3.33,
            avg_price=3000,
            commission=0.0,
            latency_ms=100,
            market="futures",
        )

        mock_client.place_order.return_value = order

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="test_strategy",
                strategy_type="pair_arbitrage",
            ),
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="ETHUSDT",
                    side="BUY",
                    target_size_usd=10000,
                    expected_price=3000,  # 10000 / 3000 ≈ 3.33
                )
            ],
            confidence=0.95,
        )

        await engine.execute(signal)

        placed_order = mock_client.place_order.call_args[0][0]
        assert abs(placed_order.qty - 10000 / 3000) < 0.0001
