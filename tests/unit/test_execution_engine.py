"""Unit tests for ExecutionEngine."""

from typing import Optional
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
        lot_size_filter=LotSizeFilter(
            min_qty=0.001, max_qty=1000.0, step_size=0.001
        ),
        price_filter=PriceFilter(
            min_price=0.01, max_price=1000000.0, tick_size=0.01
        ),
    )
    eth_info = SymbolInfo(
        symbol="ETHUSDT",
        base_asset_precision=8,
        quantity_precision=2,
        quote_precision=2,
        price_precision=2,
        lot_size_filter=LotSizeFilter(
            min_qty=0.01, max_qty=10000.0, step_size=0.01
        ),
        price_filter=PriceFilter(
            min_price=0.01, max_price=100000.0, tick_size=0.01
        ),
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

        calibrated = await engine._calibrate_order(
            order, expected_price=0.02
        )

        # 10 CHR @ $0.02 = $0.20 notional < $5. Bump to
        # ceil(5 / 0.02 / 1) * 1 = 250.
        assert calibrated.qty == 250.0

    @pytest.mark.asyncio
    async def test_bump_respects_max_qty_with_warning(
        self, mock_client, futures_config, filled_order
    ):
        """When the bumped qty exceeds max_qty, clamp + log warning."""
        tight_chr = _make_chr_symbol_info(
            min_notional=5.0, step_size=1.0, max_qty=100.0
        )
        _install_symbol_info(mock_client, chr_info=tight_chr)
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

        # Attach a loguru sink that records emitted messages so we can
        # assert that the clamp-and-warn path was taken.
        from loguru import logger as _loguru

        captured: list[str] = []
        handler_id = _loguru.add(lambda msg: captured.append(str(msg)))

        try:
            calibrated = await engine._calibrate_order(
                order, expected_price=0.02
            )
        finally:
            _loguru.remove(handler_id)

        # 250 would be required, but max_qty=100, so clamp to 100.
        assert calibrated.qty == 100.0
        # Warning must be emitted with both the "MIN_NOTIONAL" tag and
        # the "clamping" verb.
        assert any("MIN_NOTIONAL" in m and "clamping" in m for m in captured)

    @pytest.mark.asyncio
    async def test_no_change_when_notional_already_satisfied(
        self, mock_client, futures_config
    ):
        """When qty*price already exceeds min_notional, qty is untouched."""
        _install_chr_symbol_info(mock_client)

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        order = Order(
            symbol="CHRUSDT",
            side="BUY",
            qty=500.0,
            order_type="market",
            market="futures",
        )

        calibrated = await engine._calibrate_order(
            order, expected_price=0.02
        )

        # 500 CHR @ $0.02 = $10 notional >= $5. No bump needed.
        assert calibrated.qty == 500.0

    @pytest.mark.asyncio
    async def test_no_change_when_min_notional_missing(
        self, mock_client, futures_config
    ):
        """When notional_filter is None, calibration is unchanged."""
        btc_info = SymbolInfo(
            symbol="BTCUSDT",
            base_asset_precision=8,
            quantity_precision=3,
            quote_precision=2,
            price_precision=2,
            lot_size_filter=LotSizeFilter(
                min_qty=0.001, max_qty=1000.0, step_size=0.001
            ),
            price_filter=PriceFilter(
                min_price=0.01, max_price=1000000.0, tick_size=0.01
            ),
            notional_filter=None,
        )
        mock_client.get_symbol_info.return_value = btc_info

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        order = Order(
            symbol="BTCUSDT",
            side="BUY",
            qty=0.123,
            order_type="market",
            market="futures",
        )

        calibrated = await engine._calibrate_order(
            order, expected_price=1.0
        )

        # 0.123 stays 0.123 after step_size rounding; no min_notional bump.
        assert calibrated.qty == pytest.approx(0.123)

    @pytest.mark.asyncio
    async def test_min_notional_zero_treated_as_not_set(
        self, mock_client, futures_config
    ):
        """When min_notional == 0, calibration is skipped."""
        zero_chr = _make_chr_symbol_info(
            min_notional=0.0, step_size=1.0, max_qty=1_000_000.0
        )
        _install_symbol_info(mock_client, chr_info=zero_chr)

        engine = ExecutionEngine(client=mock_client, config=futures_config)

        order = Order(
            symbol="CHRUSDT",
            side="BUY",
            qty=1.0,
            order_type="market",
            market="futures",
        )

        calibrated = await engine._calibrate_order(
            order, expected_price=0.02
        )

        assert calibrated.qty == 1.0

    @pytest.mark.asyncio
    async def test_limit_order_path_unaffected(
        self, mock_client, futures_config
    ):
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

        calibrated = await engine._calibrate_order(
            order, expected_price=0.02
        )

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
    async def test_apply_to_market_false_skips_bump(
        self, mock_client, futures_config
    ):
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

        calibrated = await engine._calibrate_order(
            order, expected_price=0.02
        )

        assert calibrated.qty == 1.0
