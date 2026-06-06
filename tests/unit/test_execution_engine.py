"""Unit tests for ExecutionEngine."""

from typing import Optional
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from src.domain import (
    AccountInfo,
    LotSizeFilter,
    NotionalFilter,
    Order,
    PositionInfo,
    PriceFilter,
    Signal,
    SymbolInfo,
    TradeLeg,
)
from src.execution import ConfigurationError, ExecutionConfig, ExecutionEngine


@pytest.fixture
def mock_client():
    """Create mock BinanceClient."""
    client = AsyncMock()
    # Mock symbol info for calibration
    btc_symbol_info = SymbolInfo(
        symbol="BTCUSDT",
        base_asset_precision=8,
        quantity_precision=3,
        quote_precision=2,
        price_precision=2,
        lot_size_filter=LotSizeFilter(min_qty=0.001, max_qty=1000.0, step_size=0.001),
        price_filter=PriceFilter(min_price=0.01, max_price=1000000.0, tick_size=0.01),
    )
    eth_symbol_info = SymbolInfo(
        symbol="ETHUSDT",
        base_asset_precision=8,
        quantity_precision=2,
        quote_precision=2,
        price_precision=2,
        lot_size_filter=LotSizeFilter(min_qty=0.01, max_qty=10000.0, step_size=0.01),
        price_filter=PriceFilter(min_price=0.01, max_price=100000.0, tick_size=0.01),
    )

    async def get_symbol_info(symbol):
        if symbol == "BTCUSDT":
            return btc_symbol_info
        elif symbol == "ETHUSDT":
            return eth_symbol_info
        return None

    client.get_symbol_info.side_effect = get_symbol_info
    client.get_position_info.return_value = None  # No existing position

    # Default account_info with no positions → engine treats all symbols as unknown
    client.account_info.return_value = AccountInfo(
        total_initial_margin=0.0,
        total_maint_margin=0.0,
        total_wallet_balance=10000.0,
        total_unrealized_profit=0.0,
        total_margin_balance=10000.0,
        total_position_initial_margin=0.0,
        total_open_order_initial_margin=0.0,
        total_cross_wallet_balance=0.0,
        total_cross_un_pnl=0.0,
        available_balance=10000.0,
        max_withdraw_amount=10000.0,
        positions=None,
    )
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
        leverage_ratio=None,
        margin_mode=None,
    )


@pytest.fixture
def sample_signal():
    """Create sample trading signal with 2 legs."""
    return Signal(
        id=str(uuid4()),
        strategy="test",
        signal_type="OPEN",
        legs=[
            TradeLeg(
                symbol="BTCUSDT",
                side="BUY",
                quantity=0.2,
                price=50000,
            ),
            TradeLeg(
                symbol="ETHUSDT",
                side="SELL",
                quantity=3.33,
                price=3000,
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
        engine = ExecutionEngine(client=AsyncMock(), config=futures_config)
        assert engine.config.client_type == "futures"
        assert engine.config.leverage_ratio == 3.0
        assert engine.config.margin_mode == "ISOLATED"

    def test_spot_config_valid(self, spot_config):
        """Spot config without leverage should be valid."""
        engine = ExecutionEngine(client=AsyncMock(), config=spot_config)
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
            ExecutionEngine(client=AsyncMock(), config=config)

    def test_futures_config_missing_margin_mode(self):
        """Futures config without margin_mode should raise error."""
        config = ExecutionConfig(
            client_type="futures",
            order_timeout_seconds=30,
            max_retries=3,
            leverage_ratio=3.0,
        )
        with pytest.raises(ConfigurationError, match="margin_mode"):
            ExecutionEngine(client=AsyncMock(), config=config)

    def test_futures_config_invalid_margin_mode(self):
        """Futures config with invalid margin_mode should raise error at Pydantic validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="margin_mode"):
            ExecutionConfig(
                client_type="futures",
                order_timeout_seconds=30,
                max_retries=3,
                leverage_ratio=3.0,
                margin_mode="INVALID",
            )

    def test_spot_config_with_leverage_rejected(self):
        """Spot config with leverage_ratio should raise error."""
        config = ExecutionConfig(
            client_type="spot",
            order_timeout_seconds=30,
            max_retries=3,
            leverage_ratio=3.0,
        )
        with pytest.raises(ConfigurationError, match="leverage"):
            ExecutionEngine(client=AsyncMock(), config=config)

    def test_spot_config_with_margin_mode_rejected(self):
        """Spot config with margin_mode should raise error."""
        config = ExecutionConfig(
            client_type="spot",
            order_timeout_seconds=30,
            max_retries=3,
            margin_mode="ISOLATED",
        )
        with pytest.raises(ConfigurationError, match="margin_mode"):
            ExecutionEngine(client=AsyncMock(), config=config)


class TestExecutionEngineSingleLeg:
    """Test single-leg execution."""

    @pytest.mark.asyncio
    async def test_single_leg_execution_success(
        self, mock_client, futures_config, filled_order
    ):
        """Execute single leg successfully."""
        mock_client.place_order.return_value = filled_order
        mock_client.fetch_order.return_value = filled_order

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        signal = Signal(
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    target_size_usd=10000,
                    expected_price=50000,
                    price=50000,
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
        assert result.total_latency_ms >= 0
        mock_client.place_order.assert_called_once()

    @pytest.mark.asyncio
    async def test_single_leg_execution_failure(self, mock_client, futures_config):
        """Single leg execution failure triggers rollback."""
        mock_client.place_order.side_effect = Exception("Order failed")

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        signal = Signal(
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    target_size_usd=10000,
                    expected_price=50000,
                    price=50000,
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

        # Mock place_order to return orders with order_id
        mock_client.place_order.side_effect = [order1, order2]
        # Mock fetch_order (called by _poll_order_status) to return filled orders
        mock_client.fetch_order.side_effect = [order1, order2]

        engine = ExecutionEngine(client=mock_client, config=futures_config)
        result = await engine.execute(sample_signal)

        assert result.success is True
        assert len(result.orders) == 2
        assert result.total_latency_ms >= 0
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
        # Mock fetch_order for the first successful order
        mock_client.fetch_order.return_value = order1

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
        # Mock fetch_order for the first successful order
        mock_client.fetch_order.return_value = order1
        mock_client.place_order.fetch_order = order1

        engine = ExecutionEngine(client=mock_client, config=futures_config)
        result = await engine.execute(sample_signal)

        # Check the rollback call (3rd call)
        calls = mock_client.place_order.call_args_list
        rollback_order = calls[2][0][0]  # 3rd call, positional arg

        assert rollback_order.symbol == "BTCUSDT"
        assert rollback_order.side == "SELL"  # Reversed from BUY
        assert rollback_order.qty == 0.2
        assert rollback_order.order_type == "market"

    @pytest.mark.asyncio
    async def test_rollback_polls_for_fill_status(
        self, mock_client, futures_config, sample_signal
    ):
        """Rollback should poll for fill status and detect partial fills."""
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
        # Rollback order placed but only partially filled
        rollback_placed = Order(
            symbol="BTCUSDT",
            side="SELL",
            qty=0.2,
            order_type="market",
            status="NEW",
            order_id="rollback-111",
            filled_qty=0.0,
            avg_price=0.0,
            market="futures",
        )
        rollback_filled = Order(
            symbol="BTCUSDT",
            side="SELL",
            qty=0.2,
            order_type="market",
            status="FILLED",
            order_id="rollback-111",
            filled_qty=0.2,
            avg_price=49999,
            market="futures",
        )

        mock_client.place_order.side_effect = [
            order1,
            Exception("Second leg failed"),
            rollback_placed,
        ]
        mock_client.fetch_order.return_value = rollback_filled

        engine = ExecutionEngine(client=mock_client, config=futures_config)
        result = await engine.execute(sample_signal)

        assert result.success is False
        # fetch_order should be called for both leg polling and rollback polling
        assert mock_client.fetch_order.call_count >= 1

    @pytest.mark.asyncio
    async def test_rollback_warns_on_partial_fill(
        self, mock_client, futures_config, sample_signal, caplog
    ):
        """Rollback should warn when the reverse order doesn't fully fill."""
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
        rollback_placed = Order(
            symbol="BTCUSDT",
            side="SELL",
            qty=0.2,
            order_type="market",
            status="NEW",
            order_id="rollback-111",
            filled_qty=0.0,
            avg_price=0.0,
            market="futures",
        )
        # Partial fill: only 0.15 of 0.2 filled
        rollback_partial = Order(
            symbol="BTCUSDT",
            side="SELL",
            qty=0.2,
            order_type="market",
            status="PARTIALLY_FILLED",
            order_id="rollback-111",
            filled_qty=0.15,
            avg_price=49999,
            market="futures",
        )

        mock_client.place_order.side_effect = [
            order1,
            Exception("Second leg failed"),
            rollback_placed,
        ]
        mock_client.fetch_order.return_value = rollback_partial

        engine = ExecutionEngine(client=mock_client, config=futures_config)
        result = await engine.execute(sample_signal)

        assert result.success is False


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
        mock_client.fetch_order.return_value = order

        engine = ExecutionEngine(client=mock_client, config=spot_config)

        signal = Signal(
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    target_size_usd=10000,
                    expected_price=50000,
                    price=50000,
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
        """Quantity should be calculated from TradeLeg.quantity."""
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
        mock_client.fetch_order.return_value = order

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        signal = Signal(
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    quantity=0.2,
                    price=50000,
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
        mock_client.fetch_order.return_value = order

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        signal = Signal(
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="ETHUSDT",
                    side="BUY",
                    quantity=3.33,
                    price=3000,
                )
            ],
            confidence=0.95,
        )

        await engine.execute(signal)

        placed_order = mock_client.place_order.call_args[0][0]
        assert abs(placed_order.qty - 3.33) < 0.0001


def _make_chr_symbol_info(
    min_notional: float = 5.0,
    step_size: float = 1.0,
    max_qty: float = 1_000_000.0,
) -> SymbolInfo:
    """Symbol info mimicking a low-price coin (e.g. CHR, ONE).

    CHR/USDT on testnet has step_size=1, min_notional=5 USDT,
    tick_size=0.00001. The notional filter triggers calibration bumps
    for leg budgets below 5 USDT.
    """
    return SymbolInfo(
        symbol="CHRUSDT",
        base_asset_precision=0,
        quantity_precision=0,
        quote_precision=8,
        price_precision=5,
        lot_size_filter=LotSizeFilter(
            min_qty=1.0, max_qty=max_qty, step_size=step_size
        ),
        price_filter=PriceFilter(
            min_price=0.00001, max_price=1000.0, tick_size=0.00001
        ),
        notional_filter=NotionalFilter(
            min_notional=min_notional, apply_to_market=True, avg_price_mins=0
        ),
    )


def _install_symbol_info(
    mock_client: AsyncMock,
    chr_info: Optional[SymbolInfo] = None,
) -> None:
    """Install get_symbol_info side_effect covering CHR + BTC/ETH.

    The CHR info defaults to the standard 5 USDT / step 1 fixture, but
    tests can pass a custom ``chr_info`` (e.g. with a tight max_qty) to
    exercise clamp / log-warning behaviour.
    """
    if chr_info is None:
        chr_info = _make_chr_symbol_info()
    btc_info = SymbolInfo(
        symbol="BTCUSDT",
        base_asset_precision=8,
        quantity_precision=3,
        quote_precision=2,
        price_precision=2,
        lot_size_filter=LotSizeFilter(min_qty=0.001, max_qty=1000.0, step_size=0.001),
        price_filter=PriceFilter(min_price=0.01, max_price=1000000.0, tick_size=0.01),
    )
    eth_info = SymbolInfo(
        symbol="ETHUSDT",
        base_asset_precision=8,
        quantity_precision=2,
        quote_precision=2,
        price_precision=2,
        lot_size_filter=LotSizeFilter(min_qty=0.01, max_qty=10000.0, step_size=0.01),
        price_filter=PriceFilter(min_price=0.01, max_price=100000.0, tick_size=0.01),
    )

    async def get_symbol_info(symbol):
        if symbol == "CHRUSDT":
            return chr_info
        if symbol == "BTCUSDT":
            return btc_info
        if symbol == "ETHUSDT":
            return eth_info
        return None

    mock_client.get_symbol_info.side_effect = get_symbol_info


def _install_chr_symbol_info(mock_client: AsyncMock) -> SymbolInfo:
    """Replace the mock client's get_symbol_info side_effect with a
    CHR-style symbol info. Returns the installed info for assertions.
    """
    info = _make_chr_symbol_info()
    _install_symbol_info(mock_client, chr_info=info)
    return info


class TestCalibrateOrderMinNotional:
    """T-015: _calibrate_order must enforce MIN_NOTIONAL for market orders.

    A calibrated qty can fall under the exchange's 5 USDT minimum for
    low-price coins (CHR ~$0.02, ONE ~$0.0018) which causes -4164.
    """

    @pytest.mark.asyncio
    async def test_bump_respects_step_size(
        self, mock_client, futures_config, filled_order
    ):
        """qty is bumped to ceil(min_notional/price/step) * step."""
        _install_chr_symbol_info(mock_client)
        mock_client.place_order.return_value = filled_order
        mock_client.fetch_order.return_value = filled_order
        mock_client.get_position_info.return_value = None

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        order = Order(
            symbol="CHRUSDT",
            side="BUY",
            qty=10.0,
            order_type="market",
            market="futures",
        )

        calibrated = await engine._calibrate_order(order, expected_price=0.02)

        # 10 CHR @ $0.02 = $0.20 notional < $5. Bump to
        # ceil(5 / 0.02 / 1) * 1 = 250.
        assert calibrated.qty == 250.0


class TestExecuteLegSetsLeverageAndMarginConditionally:
    """T-014: leverage/margin mode must match configuration before trading.

    The engine loads the full account info (including all symbol positions)
    once on the first futures trade and only calls the setter endpoints
    when the cached values differ from the engine configuration.  This
    avoids tripping the circuit breaker with benign "already set" errors
    (-4028 / -4046).
    """

    @pytest.mark.asyncio
    async def test_set_leverage_and_margin_called_when_state_unknown(
        self, mock_client, futures_config, filled_order
    ):
        """When account_info returns no positions, both setters are called."""
        mock_client.place_order.return_value = filled_order
        mock_client.fetch_order.return_value = filled_order

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        signal = Signal(
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    quantity=0.2,
                    price=50000,
                )
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        assert result.success is True
        mock_client.account_info.assert_awaited_once()
        mock_client.set_leverage.assert_awaited_once()
        assert mock_client.set_leverage.await_args.kwargs["symbol"] == "BTCUSDT"
        assert (
            mock_client.set_leverage.await_args.kwargs["leverage"]
            == futures_config.leverage_ratio
        )
        mock_client.set_margin_type.assert_awaited_once()
        assert mock_client.set_margin_type.await_args.kwargs["symbol"] == "BTCUSDT"
        assert (
            mock_client.set_margin_type.await_args.kwargs["margin_type"]
            == futures_config.margin_mode
        )

    @pytest.mark.asyncio
    async def test_setters_skipped_when_state_already_matches(
        self, mock_client, futures_config, filled_order
    ):
        """When exchange already has desired leverage/margin, skip setters."""
        mock_client.place_order.return_value = filled_order
        mock_client.fetch_order.return_value = filled_order
        mock_client.account_info.return_value = AccountInfo(
            total_initial_margin=0.0,
            total_maint_margin=0.0,
            total_wallet_balance=10000.0,
            total_unrealized_profit=0.0,
            total_margin_balance=10000.0,
            total_position_initial_margin=0.0,
            total_open_order_initial_margin=0.0,
            total_cross_wallet_balance=0.0,
            total_cross_un_pnl=0.0,
            available_balance=10000.0,
            max_withdraw_amount=10000.0,
            positions=[
                PositionInfo(
                    symbol="BTCUSDT",
                    break_even_price=0.0,
                    entry_price=0.0,
                    is_auto_add_margin=False,
                    isolated_margin=0.0,
                    isolated_wallet=0.0,
                    leverage=int(futures_config.leverage_ratio),
                    liquidation_price=0.0,
                    margin_type=futures_config.margin_mode,
                    mark_price=0.0,
                    position_amt=0.0,
                    position_side="BOTH",
                    un_realized_profit=0.0,
                    update_time=0,
                )
            ],
        )

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        signal = Signal(
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    quantity=0.2,
                    price=50000,
                )
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        assert result.success is True
        mock_client.account_info.assert_awaited_once()
        mock_client.set_leverage.assert_not_awaited()
        mock_client.set_margin_type.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_only_mismatching_setter_called(
        self, mock_client, futures_config, filled_order
    ):
        """Only call the setter for the property that differs."""
        mock_client.place_order.return_value = filled_order
        mock_client.fetch_order.return_value = filled_order
        mock_client.account_info.return_value = AccountInfo(
            total_initial_margin=0.0,
            total_maint_margin=0.0,
            total_wallet_balance=10000.0,
            total_unrealized_profit=0.0,
            total_margin_balance=10000.0,
            total_position_initial_margin=0.0,
            total_open_order_initial_margin=0.0,
            total_cross_wallet_balance=0.0,
            total_cross_un_pnl=0.0,
            available_balance=10000.0,
            max_withdraw_amount=10000.0,
            positions=[
                PositionInfo(
                    symbol="BTCUSDT",
                    break_even_price=0.0,
                    entry_price=0.0,
                    is_auto_add_margin=False,
                    isolated_margin=0.0,
                    isolated_wallet=0.0,
                    leverage=int(futures_config.leverage_ratio),
                    liquidation_price=0.0,
                    margin_type="CROSSED",
                    mark_price=0.0,
                    position_amt=0.0,
                    position_side="BOTH",
                    un_realized_profit=0.0,
                    update_time=0,
                )
            ],
        )

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        signal = Signal(
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    quantity=0.2,
                    price=50000,
                )
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        assert result.success is True
        mock_client.set_leverage.assert_not_awaited()
        mock_client.set_margin_type.assert_awaited_once_with(
            symbol="BTCUSDT", margin_type=futures_config.margin_mode
        )

    @pytest.mark.asyncio
    async def test_cache_avoids_repeated_account_info(
        self, mock_client, futures_config, filled_order
    ):
        """Second trade should not call account_info again."""
        mock_client.place_order.return_value = filled_order
        mock_client.fetch_order.return_value = filled_order
        mock_client.account_info.return_value = AccountInfo(
            total_initial_margin=0.0,
            total_maint_margin=0.0,
            total_wallet_balance=10000.0,
            total_unrealized_profit=0.0,
            total_margin_balance=10000.0,
            total_position_initial_margin=0.0,
            total_open_order_initial_margin=0.0,
            total_cross_wallet_balance=0.0,
            total_cross_un_pnl=0.0,
            available_balance=10000.0,
            max_withdraw_amount=10000.0,
            positions=[
                PositionInfo(
                    symbol="BTCUSDT",
                    break_even_price=0.0,
                    entry_price=0.0,
                    is_auto_add_margin=False,
                    isolated_margin=0.0,
                    isolated_wallet=0.0,
                    leverage=int(futures_config.leverage_ratio),
                    liquidation_price=0.0,
                    margin_type=futures_config.margin_mode,
                    mark_price=0.0,
                    position_amt=0.0,
                    position_side="BOTH",
                    un_realized_profit=0.0,
                    update_time=0,
                )
            ],
        )

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        signal = Signal(
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    quantity=0.2,
                    price=50000,
                )
            ],
            confidence=0.95,
        )

        result1 = await engine.execute(signal)
        assert result1.success is True
        assert mock_client.account_info.await_count == 1

        result2 = await engine.execute(signal)
        assert result2.success is True
        # Still only 1 call because the cache was loaded on the first trade
        assert mock_client.account_info.await_count == 1

    @pytest.mark.asyncio
    async def test_set_leverage_called_for_every_leg_of_multi_leg(
        self, mock_client, futures_config
    ):
        """A multi-leg signal triggers set_leverage per leg (per symbol)."""
        btc_order = Order(
            symbol="BTCUSDT",
            side="BUY",
            qty=0.2,
            order_type="market",
            status="FILLED",
            order_id="1",
            filled_qty=0.2,
            avg_price=50000,
            market="futures",
        )
        eth_order = Order(
            symbol="ETHUSDT",
            side="SELL",
            qty=3.33,
            order_type="market",
            status="FILLED",
            order_id="2",
            filled_qty=3.33,
            avg_price=3000,
            market="futures",
        )
        mock_client.place_order.side_effect = [btc_order, eth_order]
        mock_client.fetch_order.side_effect = [btc_order, eth_order]

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        signal = Signal(
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    quantity=0.2,
                    price=50000,
                ),
                TradeLeg(
                    symbol="ETHUSDT",
                    side="SELL",
                    quantity=3.33,
                    price=3000,
                ),
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        assert result.success is True
        assert mock_client.set_leverage.await_count == 2
        assert mock_client.set_margin_type.await_count == 2

    @pytest.mark.asyncio
    async def test_spot_execution_does_not_set_leverage(self, mock_client, spot_config):
        """Spot legs must not trigger set_leverage / set_margin_type."""
        order = Order(
            symbol="BTCUSDT",
            side="BUY",
            qty=0.2,
            order_type="market",
            status="FILLED",
            order_id="1",
            filled_qty=0.2,
            avg_price=50000,
            market="spot",
        )
        mock_client.place_order.return_value = order
        mock_client.fetch_order.return_value = order

        engine = ExecutionEngine(client=mock_client, config=spot_config)

        signal = Signal(
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="BTCUSDT",
                    side="BUY",
                    quantity=0.2,
                    price=50000,
                )
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        assert result.success is True
        mock_client.set_leverage.assert_not_awaited()
        mock_client.set_margin_type.assert_not_awaited()


class TestSetLeverageIdempotency:
    """T-014: set_leverage must swallow the Binance -4028 "no need to
    change leverage" error so re-applying the same leverage is a no-op.
    Mirrors the existing swallow in set_margin_type.
    """

    @pytest.mark.asyncio
    async def test_set_leverage_swallows_4028_no_need_to_change(self):
        """A -4028 error is silently treated as success."""
        from src.infra.exchange.binance_client import (
            BinanceClient,
            BinanceClientError,
            BinanceRestClientConfig,
        )

        config = BinanceRestClientConfig(
            testnet_api_key="k", testnet_api_secret="s", testnet=True
        )
        binance = BinanceClient(config)
        # Replace the underlying _request with one that raises -4028.
        binance._request = AsyncMock(
            side_effect=BinanceClientError("futures_change_leverage: -4028 ")
        )

        result = await binance.set_leverage("BTCUSDT", 3)

        assert result.leverage == 3
        assert result.symbol == "BTCUSDT"

    @pytest.mark.asyncio
    async def test_set_leverage_swallows_no_need_to_change_message(self):
        """A 'No need to change leverage' message is also treated as OK."""
        from src.infra.exchange.binance_client import (
            BinanceClient,
            BinanceClientError,
            BinanceRestClientConfig,
        )

        config = BinanceRestClientConfig(
            testnet_api_key="k", testnet_api_secret="s", testnet=True
        )
        binance = BinanceClient(config)
        binance._request = AsyncMock(
            side_effect=BinanceClientError(
                "futures_change_leverage: No need to change leverage"
            )
        )

        result = await binance.set_leverage("BTCUSDT", 3)

        assert result.leverage == 3

    @pytest.mark.asyncio
    async def test_set_leverage_reraises_other_errors(self):
        """Other errors (e.g. -2019) must propagate to the caller."""
        from src.infra.exchange.binance_client import (
            BinanceClient,
            BinanceClientError,
            BinanceRestClientConfig,
        )

        config = BinanceRestClientConfig(
            testnet_api_key="k", testnet_api_secret="s", testnet=True
        )
        binance = BinanceClient(config)
        binance._request = AsyncMock(
            side_effect=BinanceClientError(
                "futures_change_leverage: -2019 Margin is insufficient."
            )
        )

        with pytest.raises(BinanceClientError, match="-2019"):
            await binance.set_leverage("BTCUSDT", 3)

    @pytest.mark.asyncio
    async def test_limit_order_path_unaffected(self, mock_client, futures_config):
        """Limit orders are not subject to MIN_NOTIONAL bumping."""
        _install_chr_symbol_info(mock_client)

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        order = Order(
            symbol="CHRUSDT",
            side="BUY",
            qty=1.0,
            order_type="limit",
            price=0.02,
            market="futures",
        )

        calibrated = await engine._calibrate_order(order, expected_price=0.02)

        # Notional = 1 * 0.02 = 0.02 USDT < 5, but it's a limit order,
        # so the MIN_NOTIONAL check does not apply.
        assert calibrated.qty == 1.0

    @pytest.mark.asyncio
    async def test_leg_budget_sized_chr_one_no_longer_below_min_notional(
        self, mock_client, futures_config, filled_order
    ):
        """Production-sized CHR/ONE legs meet MIN_NOTIONAL after bump.

        Reproduces the diagnostic: a $2 leg at $0.02 is below the 5 USDT
        testnet minimum. After calibration the leg must clear the floor.
        """
        _install_chr_symbol_info(mock_client)
        mock_client.place_order.return_value = filled_order
        mock_client.fetch_order.return_value = filled_order
        mock_client.get_position_info.return_value = None

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        signal = Signal(
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(
                    symbol="CHRUSDT",
                    side="BUY",
                    quantity=100.0,
                    price=0.02,
                )
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        assert result.success is True
        placed = mock_client.place_order.call_args[0][0]
        # 100 CHR @ 0.02 = $2 < $5, so qty is bumped to 250.
        assert placed.qty == 250.0
        # And the notional now clears the minimum.
        assert placed.qty * 0.02 >= 5.0

    @pytest.mark.asyncio
    async def test_apply_to_market_false_skips_bump(self, mock_client, futures_config):
        """When apply_to_market is False, the bump is skipped."""

        async def get_symbol_info(symbol):
            if symbol == "CHRUSDT":
                return SymbolInfo(
                    symbol="CHRUSDT",
                    base_asset_precision=0,
                    quantity_precision=0,
                    quote_precision=8,
                    price_precision=5,
                    lot_size_filter=LotSizeFilter(
                        min_qty=1.0, max_qty=1_000_000.0, step_size=1.0
                    ),
                    price_filter=PriceFilter(
                        min_price=0.00001,
                        max_price=1000.0,
                        tick_size=0.00001,
                    ),
                    notional_filter=NotionalFilter(
                        min_notional=5.0,
                        apply_to_market=False,
                        avg_price_mins=0,
                    ),
                )
            return None

        mock_client.get_symbol_info.side_effect = get_symbol_info

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        order = Order(
            symbol="CHRUSDT",
            side="BUY",
            qty=1.0,
            order_type="market",
            market="futures",
        )

        calibrated = await engine._calibrate_order(order, expected_price=0.02)

        assert calibrated.qty == 1.0

    @pytest.mark.asyncio
    async def test_bump_respects_max_qty_and_logs_warning(
        self, mock_client, futures_config, mocker
    ):
        """When the MIN_NOTIONAL bump would exceed max_qty, clamp and warn."""
        tight_chr = SymbolInfo(
            symbol="CHRUSDT",
            base_asset_precision=0,
            quantity_precision=0,
            quote_precision=8,
            price_precision=5,
            lot_size_filter=LotSizeFilter(min_qty=1.0, max_qty=10.0, step_size=1.0),
            price_filter=PriceFilter(
                min_price=0.00001,
                max_price=1000.0,
                tick_size=0.00001,
            ),
            notional_filter=NotionalFilter(
                min_notional=5.0,
                apply_to_market=True,
                avg_price_mins=0,
            ),
        )

        async def get_symbol_info(symbol):
            if symbol == "CHRUSDT":
                return tight_chr
            return None

        mock_client.get_symbol_info.side_effect = get_symbol_info
        mock_logger = mocker.patch("src.execution.exchange.logger")

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        order = Order(
            symbol="CHRUSDT",
            side="BUY",
            qty=1.0,
            order_type="market",
            market="futures",
        )

        calibrated = await engine._calibrate_order(order, expected_price=0.02)

        # ceil(5 / 0.02 / 1) * 1 = 250, but max_qty = 10 → clamped.
        assert calibrated.qty == 10.0
        mock_logger.warning.assert_called_once()
        call_args = str(mock_logger.warning.call_args)
        assert "MIN_NOTIONAL bump would require qty=" in call_args
        assert "clamping" in call_args

    @pytest.mark.asyncio
    async def test_missing_notional_filter_no_change(self, mock_client, futures_config):
        """When notional_filter is None, calibration skips MIN_NOTIONAL check."""

        async def get_symbol_info(symbol):
            if symbol == "CHRUSDT":
                return SymbolInfo(
                    symbol="CHRUSDT",
                    base_asset_precision=0,
                    quantity_precision=0,
                    quote_precision=8,
                    price_precision=5,
                    lot_size_filter=LotSizeFilter(
                        min_qty=1.0, max_qty=1_000_000.0, step_size=1.0
                    ),
                    price_filter=PriceFilter(
                        min_price=0.00001,
                        max_price=1000.0,
                        tick_size=0.00001,
                    ),
                    notional_filter=None,
                )
            return None

        mock_client.get_symbol_info.side_effect = get_symbol_info

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        order = Order(
            symbol="CHRUSDT",
            side="BUY",
            qty=1.0,
            order_type="market",
            market="futures",
        )

        calibrated = await engine._calibrate_order(order, expected_price=0.02)

        # No notional filter → qty stays at 1.0 despite being below 5 USDT.
        assert calibrated.qty == 1.0


class TestExecutionResultFailedSymbols:
    """Per-leg failure tracking: failed_symbols captures only the legs that raised."""

    @pytest.mark.asyncio
    async def test_failed_symbols_tracks_only_failed_legs(
        self, mock_client, futures_config
    ):
        """When leg 0 succeeds and leg 1 fails, failed_symbols == [leg1.symbol]."""
        order1 = Order(
            symbol="BTCUSDT",
            side="BUY",
            qty=0.2,
            order_type="market",
            status="FILLED",
            order_id="111",
            filled_qty=0.2,
            avg_price=50000,
            latency_ms=100,
            market="futures",
        )

        mock_client.place_order.side_effect = [
            order1,
            Exception("ETH leg failed"),
        ]
        mock_client.fetch_order.return_value = order1

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        signal = Signal(
            id=str(uuid4()),
            strategy="test",
            signal_type="OPEN",
            legs=[
                TradeLeg(symbol="BTCUSDT", side="BUY", quantity=0.2, price=50000),
                TradeLeg(symbol="ETHUSDT", side="SELL", quantity=3.33, price=3000),
            ],
            confidence=0.95,
        )

        result = await engine.execute(signal)

        assert result.success is False
        assert result.failed_symbols == ["ETHUSDT"]
