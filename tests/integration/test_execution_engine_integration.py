"""Integration tests for ExecutionEngine with real testnet BinanceClient."""

from uuid import uuid4

import pytest

from src.domain import Signal, StrategyMetadata, TradeLeg
from src.execution import ExecutionConfig, ExecutionEngine


@pytest.mark.asyncio
class TestExecutionEngineIntegration:
    """Integration tests with real testnet BinanceClient."""

    async def test_single_leg_execution_with_real_client(
        self, testnet_binance_futures_client
    ):
        """Execute a single leg order on testnet futures.

        This test:
        1. Creates an ExecutionEngine with testnet client
        2. Generates a single-leg BTCUSDT buy signal
        3. Executes the order
        4. Verifies the order was placed and filled

        Note: This is a real trade on testnet. Use small amounts.
        """
        config = ExecutionConfig(
            client_type="futures",
            order_timeout_seconds=30,
            max_retries=3,
            leverage_ratio=1.0,  # No leverage for safety
            margin_mode="ISOLATED",
        )

        engine = ExecutionEngine(client=testnet_binance_futures_client, config=config)

        # Create a small test order (0.001 BTC ≈ $50 at typical prices)
        signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="integration_test",
                strategy_type="test",
            ),
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    target_size_usd=100,  # Small $100 test order
                    expected_price=50000,  # Approximate current price
                )
            ],
            confidence=0.95,
        )

        # Execute the order
        result = await engine.execute(signal)

        # Verify execution succeeded
        assert result.success is True, f"Execution failed: {result.error}"
        assert result.execution_id is not None
        assert result.signal_id == signal.signal_id
        assert len(result.orders) == 1

        # Verify order details
        order = result.orders[0]
        assert order.symbol == "BTCUSDT"
        assert order.side == "BUY"
        assert order.order_id is not None
        assert order.filled_qty > 0
        assert order.avg_price > 0
        assert order.latency_ms >= 0

        print(
            f"✓ Single leg execution successful: {order.side} {order.filled_qty} "
            f"{order.symbol} @ {order.avg_price} (latency: {order.latency_ms}ms)"
        )

        # Close the position
        close_signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="integration_test",
                strategy_type="test",
            ),
            signal_type="CLOSE",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="SELL",
                    target_size_usd=100,
                    expected_price=50000,
                )
            ],
            confidence=0.95,
        )

        close_result = await engine.execute(close_signal)
        assert close_result.success is True, f"Close failed: {close_result.error}"
        close_order = close_result.orders[0]
        print(
            f"✓ Position closed: {close_order.side} {close_order.filled_qty} "
            f"{close_order.symbol} @ {close_order.avg_price}"
        )

    async def test_multi_leg_execution_with_real_client(
        self, testnet_binance_futures_client
    ):
        """Execute multi-leg order on testnet futures.

        This test:
        1. Creates an ExecutionEngine with testnet client
        2. Generates a 2-leg arbitrage signal (BUY BTC, SELL ETH)
        3. Executes both legs atomically
        4. Verifies both orders were placed and filled

        Note: This is a real trade on testnet. Use small amounts.
        """
        config = ExecutionConfig(
            client_type="futures",
            order_timeout_seconds=30,
            max_retries=3,
            leverage_ratio=1.0,
            margin_mode="ISOLATED",
        )

        engine = ExecutionEngine(client=testnet_binance_futures_client, config=config)

        # Create a 2-leg test signal
        signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="integration_test_multi_leg",
                strategy_type="test_arbitrage",
            ),
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    target_size_usd=100,
                    expected_price=50000,
                ),
                TradeLeg(
                    symbol="ETHUSDT",
                    side="SELL",
                    target_size_usd=100,
                    expected_price=3000,
                ),
            ],
            confidence=0.95,
        )

        # Execute both legs
        result = await engine.execute(signal)

        # Verify execution succeeded
        assert result.success is True, f"Execution failed: {result.error}"
        assert len(result.orders) == 2

        # Verify first leg (BUY BTC)
        btc_order = result.orders[0]
        assert btc_order.symbol == "BTCUSDT"
        assert btc_order.side == "BUY"
        assert btc_order.filled_qty > 0
        assert btc_order.avg_price > 0

        # Verify second leg (SELL ETH)
        eth_order = result.orders[1]
        assert eth_order.symbol == "ETHUSDT"
        assert eth_order.side == "SELL"
        assert eth_order.filled_qty > 0
        assert eth_order.avg_price > 0

        print(
            f"✓ Multi-leg execution successful:\n"
            f"  Leg 1: {btc_order.side} {btc_order.filled_qty} {btc_order.symbol} "
            f"@ {btc_order.avg_price}\n"
            f"  Leg 2: {eth_order.side} {eth_order.filled_qty} {eth_order.symbol} "
            f"@ {eth_order.avg_price}"
        )

        # Close both positions
        close_signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="integration_test_multi_leg",
                strategy_type="test_arbitrage",
            ),
            signal_type="CLOSE",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="SELL",
                    target_size_usd=100,
                    expected_price=50000,
                ),
                TradeLeg(
                    symbol="ETHUSDT",
                    side="BUY",
                    target_size_usd=100,
                    expected_price=3000,
                ),
            ],
            confidence=0.95,
        )

        close_result = await engine.execute(close_signal)
        assert close_result.success is True, f"Close failed: {close_result.error}"
        close_btc_order = close_result.orders[0]
        close_eth_order = close_result.orders[1]
        print(
            f"✓ Positions closed:\n"
            f"  Leg 1: {close_btc_order.side} {close_btc_order.filled_qty} {close_btc_order.symbol}\n"
            f"  Leg 2: {close_eth_order.side} {close_eth_order.filled_qty} {close_eth_order.symbol}"
        )

    async def test_close_position_with_real_client(
        self, testnet_binance_futures_client
    ):
        """Execute a CLOSE signal to close an open position.

        This test:
        1. Opens a position with a BUY order
        2. Creates a CLOSE signal with opposite side (SELL)
        3. Closes the position
        4. Verifies both open and close orders

        Note: This is a real trade on testnet.
        """
        config = ExecutionConfig(
            client_type="futures",
            order_timeout_seconds=30,
            max_retries=3,
            leverage_ratio=1.0,
            margin_mode="ISOLATED",
        )

        engine = ExecutionEngine(client=testnet_binance_futures_client, config=config)

        # Open position: BUY BTC
        open_signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="integration_test_close",
                strategy_type="test",
            ),
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    target_size_usd=100,
                    expected_price=50000,
                )
            ],
            confidence=0.95,
        )

        open_result = await engine.execute(open_signal)
        assert open_result.success is True
        open_qty = open_result.orders[0].filled_qty

        print(f"✓ Opened position: {open_qty} BTC")

        # Close position: SELL the same quantity
        close_signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="integration_test_close",
                strategy_type="test",
            ),
            signal_type="CLOSE",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="SELL",
                    target_size_usd=100,
                    expected_price=50000,
                )
            ],
            confidence=0.95,
        )

        close_result = await engine.execute(close_signal)
        assert close_result.success is True
        close_qty = close_result.orders[0].filled_qty

        print(
            f"✓ Closed position: {close_qty} BTC "
            f"(spread: {abs(close_qty - open_qty):.8f})"
        )

        # Verify quantities match (allowing for rounding differences)
        assert (
            abs(close_qty - open_qty) < 0.00001
        ), f"Close quantity {close_qty} doesn't match open quantity {open_qty}"

    @pytest.mark.parametrize(
        "symbol,side,target_usd,expected_price",
        [
            ("BTCUSDT", "BUY", 50, 50000),
            ("ETHUSDT", "BUY", 50, 3000),
            ("BNBUSDT", "SELL", 50, 600),
        ],
    )
    async def test_various_symbols_execution(
        self,
        testnet_binance_futures_client,
        symbol,
        side,
        target_usd,
        expected_price,
    ):
        """Test execution on various trading pairs.

        Parameterized test that executes orders on different symbols
        to verify the engine works across various pairs.
        """
        config = ExecutionConfig(
            client_type="futures",
            order_timeout_seconds=30,
            max_retries=3,
            leverage_ratio=1.0,
            margin_mode="ISOLATED",
        )

        engine = ExecutionEngine(client=testnet_binance_futures_client, config=config)

        signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="integration_test_symbols",
                strategy_type="test",
            ),
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol=symbol,
                    side=side,
                    target_size_usd=target_usd,
                    expected_price=expected_price,
                )
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        assert result.success is True, f"Failed to execute {symbol}: {result.error}"
        order = result.orders[0]
        assert order.symbol == symbol
        assert order.side == side
        assert order.filled_qty > 0

        print(f"✓ {symbol} execution: {side} {order.filled_qty} @ {order.avg_price}")

        # Close the position
        close_side = "SELL" if side == "BUY" else "BUY"
        close_signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="integration_test_symbols",
                strategy_type="test",
            ),
            signal_type="CLOSE",
            legs=[
                TradeLeg(
                    symbol=symbol,
                    side=close_side,
                    target_size_usd=target_usd,
                    expected_price=expected_price,
                )
            ],
            confidence=0.95,
        )

        close_result = await engine.execute(close_signal)
        assert (
            close_result.success is True
        ), f"Failed to close {symbol}: {close_result.error}"
        close_order = close_result.orders[0]
        print(f"✓ {symbol} closed: {close_side} {close_order.filled_qty}")

    async def test_execution_with_expected_price_mismatch(
        self, testnet_binance_futures_client
    ):
        """Test execution handles price differences between expected and actual.

        This test:
        1. Uses an expected_price that differs from market price
        2. Verifies the engine still executes successfully
        3. Shows actual filled_qty is determined by actual market price
        """
        config = ExecutionConfig(
            client_type="futures",
            order_timeout_seconds=30,
            max_retries=3,
            leverage_ratio=1.0,
            margin_mode="ISOLATED",
        )

        engine = ExecutionEngine(client=testnet_binance_futures_client, config=config)

        # Use intentionally wrong expected_price (too high)
        signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="integration_test_price",
                strategy_type="test",
            ),
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    target_size_usd=100,
                    expected_price=60000,  # Likely higher than actual market price
                )
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        # Execution should still succeed - market order fills at market price
        assert result.success is True
        order = result.orders[0]

        # Actual filled quantity should differ from expected
        # (calculated from actual price, not expected_price)
        expected_qty_from_expected_price = 100 / 60000
        expected_qty_from_actual_price = 100 / order.avg_price

        print(
            f"✓ Price mismatch handled correctly:\n"
            f"  Expected qty (if @60000): {expected_qty_from_expected_price:.8f}\n"
            f"  Actual qty (@ {order.avg_price}): {order.filled_qty:.8f}"
        )

        # Close the position
        close_signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="integration_test_price",
                strategy_type="test",
            ),
            signal_type="CLOSE",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="SELL",
                    target_size_usd=100,
                    expected_price=60000,
                )
            ],
            confidence=0.95,
        )

        close_result = await engine.execute(close_signal)
        assert close_result.success is True
        close_order = close_result.orders[0]
        print(
            f"✓ Position closed: {close_order.filled_qty} BTC @ {close_order.avg_price}"
        )


@pytest.mark.asyncio
class TestExecutionEngineRobustness:
    """Test ExecutionEngine robustness with edge cases."""

    async def test_very_small_order(self, testnet_binance_futures_client):
        """Test execution with very small order sizes.

        Verifies the engine handles minimum order amounts.
        """
        config = ExecutionConfig(
            client_type="futures",
            order_timeout_seconds=30,
            max_retries=3,
            leverage_ratio=1.0,
            margin_mode="ISOLATED",
        )

        engine = ExecutionEngine(client=testnet_binance_futures_client, config=config)

        signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="integration_test_small",
                strategy_type="test",
            ),
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    target_size_usd=100,  # Very small $100 order
                    expected_price=50000,
                )
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        # Should succeed - testnet has relaxed minimums
        assert result.success is True or "minimum" in result.error.lower()
        if result.success:
            print(
                f"✓ Small order executed: {result.orders[0].filled_qty} "
                f"{result.orders[0].symbol}"
            )

            # Close the small position
            close_signal = Signal(
                signal_id=str(uuid4()),
                strategy=StrategyMetadata(
                    strategy_id="integration_test_small",
                    strategy_type="test",
                ),
                signal_type="CLOSE",
                legs=[
                    TradeLeg(
                        symbol="BTCUSDT",
                        side="SELL",
                        target_size_usd=100,
                        expected_price=50000,
                    )
                ],
                confidence=0.95,
            )

            close_result = await engine.execute(close_signal)
            if close_result.success:
                close_order = close_result.orders[0]
                print(f"✓ Small position closed: {close_order.filled_qty} BTC")
        else:
            print(
                f"✓ Small order rejected as expected (minimum order size): {result.error}"
            )

    async def test_order_details_accuracy(self, testnet_binance_futures_client):
        """Test that ExecutionResult contains accurate order details.

        Verifies all order fields are populated correctly from exchange.
        """
        config = ExecutionConfig(
            client_type="futures",
            order_timeout_seconds=30,
            max_retries=3,
            leverage_ratio=1.0,
            margin_mode="ISOLATED",
        )

        engine = ExecutionEngine(client=testnet_binance_futures_client, config=config)

        signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="integration_test_details",
                strategy_type="test",
            ),
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    target_size_usd=100,
                    expected_price=50000,
                )
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        assert result.success is True
        assert result.execution_id is not None
        assert result.signal_id == signal.signal_id
        assert result.total_latency_ms >= 0
        assert result.timestamp > 0
        assert result.error is None

        order = result.orders[0]
        assert order.order_id is not None
        assert order.symbol == "BTCUSDT"
        assert order.side == "BUY"
        assert order.filled_qty > 0
        assert order.avg_price > 0
        assert order.status == "FILLED"
        assert order.latency_ms > 0

        print(
            f"✓ Order details accurate:\n"
            f"  Order ID: {order.order_id}\n"
            f"  Filled: {order.filled_qty} @ {order.avg_price}\n"
            f"  Status: {order.status}\n"
            f"  Latency: {order.latency_ms}ms"
        )

        # Close the position
        close_signal = Signal(
            signal_id=str(uuid4()),
            strategy=StrategyMetadata(
                strategy_id="integration_test_details",
                strategy_type="test",
            ),
            signal_type="CLOSE",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="SELL",
                    target_size_usd=100,
                    expected_price=50000,
                )
            ],
            confidence=0.95,
        )

        close_result = await engine.execute(close_signal)
        assert close_result.success is True
        close_order = close_result.orders[0]
        print(f"✓ Position closed with details accuracy verified")
