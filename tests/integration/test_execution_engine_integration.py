"""Integration tests for ExecutionEngine with real testnet BinanceClient."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from src.domain import (
    LotSizeFilter,
    NotionalFilter,
    Order,
    PriceFilter,
    Signal,
    SymbolInfo,
    TradeLeg,
)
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
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    price=50000,
                    ratio=1,
                    quantity=0.001,
                )
            ],
            confidence=0.95,
        )

        # Execute the order
        result = await engine.execute(signal)

        # Verify execution succeeded
        assert result.success is True, f"Execution failed: {result.error}"
        assert result.id is not None
        assert result.signal_id == signal.id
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
            id=str(uuid4()),
            strategy="test",
            signal_type="CLOSE",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="SELL",
                    price=50000,
                    ratio=1,
                    quantity=0.001,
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
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    price=50000,
                    ratio=1,
                    quantity=0.001,
                ),
                TradeLeg(
                    symbol="ETHUSDT",
                    side="SELL",
                    price=3000,
                    ratio=1,
                    quantity=0.02,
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
            id=str(uuid4()),
            strategy="test",
            signal_type="CLOSE",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="SELL",
                    price=50000,
                    ratio=1,
                    quantity=0.001,
                ),
                TradeLeg(
                    symbol="ETHUSDT",
                    side="BUY",
                    price=3000,
                    ratio=1,
                    quantity=0.02,
                ),
            ],
            confidence=0.95,
        )

        close_result = await engine.execute(close_signal)
        assert close_result.success is True, f"Close failed: {close_result.error}"
        close_btc_order = close_result.orders[0]
        close_eth_order = close_result.orders[1]
        print(
            "✓ Positions closed:\n"
            f"  Leg 1: {close_btc_order.side} {close_btc_order.filled_qty} "
            f"{close_btc_order.symbol}\n"
            f"  Leg 2: {close_eth_order.side} {close_eth_order.filled_qty} "
            f"{close_eth_order.symbol}"
        )

    @pytest.mark.parametrize(
        "symbol,side,ratio,price,quantity",
        [
            ("BTCUSDT", "BUY", 1, 50000, 0.001),
            ("ETHUSDT", "BUY", 1, 3000, 0.02),
            ("BNBUSDT", "SELL", 1, 600, 0.1),
        ],
    )
    async def test_various_symbols_execution(
        self,
        testnet_binance_futures_client,
        symbol,
        side,
        ratio,
        price,
        quantity,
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
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol=symbol,
                    side=side,
                    price=price,
                    ratio=ratio,
                    quantity=quantity,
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
            id=str(uuid4()),
            strategy="test",
            signal_type="CLOSE",
            legs=[
                TradeLeg(
                    symbol=symbol,
                    side=close_side,
                    ratio=ratio,
                    price=price,
                    quantity=quantity,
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
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    ratio=1,
                    price=50000,
                    quantity=0.001,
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
                id=str(uuid4()),
                strategy="test",
                signal_type="CLOSE",
                legs=[
                    TradeLeg(
                        symbol="BTCUSDT",
                        side="SELL",
                        price=50000,
                        ratio=1,
                        quantity=0.001,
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
                "✓ Small order rejected as expected "
                f"(minimum order size): {result.error}"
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
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    ratio=1,
                    price=50000,
                    quantity=0.001,
                )
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        assert result.success is True
        assert result.id is not None
        assert result.signal_id == signal.id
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
            id=str(uuid4()),
            strategy="test",
            signal_type="CLOSE",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="SELL",
                    ratio=1,
                    price=50000,
                    quantity=0.001,
                )
            ],
            confidence=0.95,
        )

        close_result = await engine.execute(close_signal)
        assert close_result.success is True
        _ = close_result.orders[0]
        print("✓ Position closed with details accuracy verified")


# ============================================================================
# T-014 / T-015 Integration Tests
# ============================================================================


@pytest.mark.asyncio
class TestExecutionEngineLeverageAndMarginUnconditionally:
    """T-014: leverage/margin mode must be set unconditionally on first trade."""

    async def test_first_trade_on_symbol_sets_leverage(
        self, testnet_binance_futures_client
    ):
        """On a symbol with no existing position, the engine must still
        apply the configured leverage and margin mode so the order does
        not fail with -2019.
        """
        config = ExecutionConfig(
            client_type="futures",
            order_timeout_seconds=30,
            max_retries=3,
            leverage_ratio=2,
            margin_mode="ISOLATED",
        )
        engine = ExecutionEngine(client=testnet_binance_futures_client, config=config)

        signal = Signal(
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    price=50000,
                    ratio=1,
                    quantity=0.001,
                )
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        assert result.success is True, f"Execution failed: {result.error}"
        order = result.orders[0]
        assert order.filled_qty > 0
        print(
            f"✓ First-trade leverage set: {order.side} {order.filled_qty} "
            f"{order.symbol} @ {order.avg_price}"
        )

        # Clean up: close the position
        close_signal = Signal(
            id=str(uuid4()),
            strategy="test",
            signal_type="CLOSE",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="SELL",
                    price=50000,
                    ratio=1,
                    quantity=0.001,
                )
            ],
            confidence=0.95,
        )
        close_result = await engine.execute(close_signal)
        assert close_result.success is True


@pytest.mark.asyncio
class TestExecutionEngineMinNotionalCalibration:
    """T-015: _calibrate_order must enforce MIN_NOTIONAL for market orders."""

    async def test_market_order_bumps_qty_to_meet_min_notional(self):
        """End-to-end: a low-price symbol with a synthetic MIN_NOTIONAL
        filter gets its qty bumped so the order clears the floor.
        """
        real_client = AsyncMock()
        real_client.place_order = AsyncMock(
            return_value=Order(
                symbol="CHRUSDT",
                side="BUY",
                qty=250.0,
                order_type="market",
                status="FILLED",
                order_id="1",
                filled_qty=250.0,
                avg_price=0.02,
                market="futures",
            )
        )
        real_client.fetch_order = AsyncMock(
            return_value=Order(
                symbol="CHRUSDT",
                side="BUY",
                qty=250.0,
                order_type="market",
                status="FILLED",
                order_id="1",
                filled_qty=250.0,
                avg_price=0.02,
                market="futures",
            )
        )
        real_client.get_position_info = AsyncMock(return_value=None)
        real_client.set_leverage = AsyncMock()
        real_client.set_margin_type = AsyncMock()

        chr_info = SymbolInfo(
            symbol="CHRUSDT",
            base_asset_precision=0,
            quantity_precision=0,
            quote_precision=8,
            price_precision=5,
            lot_size_filter=LotSizeFilter(
                min_qty=1.0, max_qty=1_000_000.0, step_size=1.0
            ),
            price_filter=PriceFilter(
                min_price=0.00001, max_price=1000.0, tick_size=0.00001
            ),
            notional_filter=NotionalFilter(
                min_notional=5.0, apply_to_market=True, avg_price_mins=0
            ),
        )

        async def get_symbol_info(symbol):
            if symbol == "CHRUSDT":
                return chr_info
            return None

        real_client.get_symbol_info = AsyncMock(side_effect=get_symbol_info)

        config = ExecutionConfig(
            client_type="futures",
            order_timeout_seconds=30,
            max_retries=3,
            leverage_ratio=3,
            margin_mode="ISOLATED",
        )
        engine = ExecutionEngine(client=real_client, config=config)

        signal = Signal(
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="CHRUSDT",
                    side="BUY",
                    price=0.02,
                    ratio=1,
                    quantity=10.0,
                )
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        assert result.success is True, f"Execution failed: {result.error}"
        placed = real_client.place_order.call_args[0][0]
        # 10 CHR @ $0.02 = $0.20 < $5 → bumped to 250.
        assert placed.qty == 250.0
        assert placed.qty * 0.02 >= 5.0
        print(f"✓ MIN_NOTIONAL bump applied: qty {placed.qty}")
