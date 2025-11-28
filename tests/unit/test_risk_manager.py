"""Unit tests for RiskManager.

Tests cover:
- Stop-loss detection for LONG and SHORT positions
- Trailing stop updates
- FORCE_CLOSE signal generation
- Position sync and subscription management
"""

import json
from typing import Dict, List, Optional
from unittest.mock import patch

import pytest
import pytest_asyncio

from src.domain import Position, PositionLeg, TickData
from src.risk_manager import RiskManager, RiskManagerConfig

# =============================================================================
# Fixtures
# =============================================================================


class MockPositionManager:
    """Mock position manager for testing."""

    def __init__(self, positions: Optional[List[Position]] = None):
        self.positions = positions or []

    async def get_all_active_positions(self) -> List[Position]:
        return [p for p in self.positions if p.status == "OPEN"]

    def add_position(self, position: Position):
        self.positions.append(position)

    def close_position(self, position_id: str):
        for p in self.positions:
            if p.id == position_id:
                p.status = "CLOSED"


class MockConsumer:
    """Mock consumer for testing."""

    def __init__(self):
        self.callbacks: Dict[str, callable] = {}
        self.parser = None
        self.started = False

    def register_callback(self, stream_key: str, callback):
        self.callbacks[stream_key] = callback

    def start(self):
        self.started = True

    def stop(self):
        self.started = False


class MockPublisher:
    """Mock publisher for testing."""

    def __init__(self):
        self.published_messages: List[Dict] = []

    async def publish(self, stream: str, data: str) -> str:
        self.published_messages.append(
            {
                "stream": stream,
                "data": json.loads(data) if isinstance(data, str) else data,
            }
        )
        return "mock-entry-id"


@pytest_asyncio.fixture
async def mock_position_manager():
    return MockPositionManager()


@pytest_asyncio.fixture
async def mock_consumer():
    return MockConsumer()


@pytest_asyncio.fixture
async def mock_publisher():
    return MockPublisher()


@pytest_asyncio.fixture
async def risk_config():
    return RiskManagerConfig(
        stop_loss_pct=5.0,
        trailing_stop_pct=3.0,
        sync_interval_ms=100,
        enabled=True,
        stop_loss_mode="fixed",
        stream_prefix="market_data",
        commission_rate=0.0002,  # 0.02% commission
    )


@pytest_asyncio.fixture
async def risk_manager(
    risk_config, mock_position_manager, mock_consumer, mock_publisher
):
    with (
        patch("src.risk_manager.manager.risk_stop_loss_triggered"),
        patch("src.risk_manager.manager.risk_positions_monitored"),
        patch("src.risk_manager.manager.risk_force_close_signals"),
    ):
        return RiskManager(
            config=risk_config,
            position_manager=mock_position_manager,
            consumer=mock_consumer,
            publisher=mock_publisher,
        )


def create_test_position(
    position_id: str = "test-pos-1",
    symbol: str = "BTCUSDT",
    side: str = "LONG",
    entry_price: float = 100.0,
    quantity: float = 1.0,
    strategy_type: str = "pairs_strategy",
) -> Position:
    """Create a test position with one leg."""
    leg = PositionLeg(
        id="leg-1",
        position_id=position_id,
        symbol=symbol,
        side=side,
        entry_price=entry_price,
        expected_entry_price=entry_price,
        quantity=quantity,
    )
    return Position(
        id=position_id,
        strategy_type=strategy_type,
        legs=[leg],
        status="OPEN",
    )


def create_multi_leg_position(
    position_id: str = "test-pos-2",
    symbols: List[str] = None,
    sides: List[str] = None,
    entry_prices: List[float] = None,
    quantities: List[float] = None,
    strategy_type: str = "pairs_strategy",
) -> Position:
    """Create a test position with multiple legs."""
    symbols = symbols or ["BTCUSDT", "ETHUSDT"]
    sides = sides or ["LONG", "SHORT"]
    entry_prices = entry_prices or [100.0, 50.0]
    quantities = quantities or [1.0, 2.0]

    legs = []
    for i, (sym, s, ep, qty) in enumerate(
        zip(symbols, sides, entry_prices, quantities)
    ):
        leg = PositionLeg(
            id=f"leg-{i}",
            position_id=position_id,
            symbol=sym,
            side=s,
            entry_price=ep,
            expected_entry_price=ep,
            quantity=qty,
        )
        legs.append(leg)

    return Position(
        id=position_id,
        strategy_type=strategy_type,
        legs=legs,
        status="OPEN",
    )


# =============================================================================
# Configuration Tests
# =============================================================================


class TestRiskManagerConfig:
    """Tests for RiskManagerConfig."""

    def test_default_config(self):
        """Test default configuration values."""
        config = RiskManagerConfig()
        assert config.stop_loss_pct == 5.0
        assert config.trailing_stop_pct is None
        assert config.enabled is True
        assert config.stop_loss_mode == "fixed"
        assert config.commission_rate == 0.0002

    def test_custom_config(self):
        """Test custom configuration values."""
        config = RiskManagerConfig(
            stop_loss_pct=3.0,
            trailing_stop_pct=2.0,
            max_position_loss_usd=100.0,
            stop_loss_mode="trailing",
        )
        assert config.stop_loss_pct == 3.0
        assert config.trailing_stop_pct == 2.0
        assert config.max_position_loss_usd == 100.0
        assert config.stop_loss_mode == "trailing"


# =============================================================================
# Stop-Loss Calculation Tests
# =============================================================================


class TestStopLossCalculation:
    """Tests for stop-loss price calculation."""

    @pytest.mark.asyncio
    async def test_long_stop_loss_price(self, risk_manager):
        """Test stop-loss price calculation for LONG position with commission."""
        # LONG at 100, 5% stop loss, 0.02% commission x2 = 0.04%
        # Effective stop: 5% - 0.04% = 4.96% below entry
        # Stop price = 100 * (1 - 0.0496) = 95.04
        stop_price = risk_manager._calculate_stop_loss_price(
            entry_price=100.0,
            side="LONG",
            stop_loss_pct=5.0,
        )
        assert stop_price == pytest.approx(95.04, rel=0.001)

    @pytest.mark.asyncio
    async def test_short_stop_loss_price(self, risk_manager):
        """Test stop-loss price calculation for SHORT position with commission."""
        # SHORT at 100, 5% stop loss, 0.02% commission x2 = 0.04%
        # Effective stop: 5% - 0.04% = 4.96% above entry
        # Stop price = 100 * (1 + 0.0496) = 104.96
        stop_price = risk_manager._calculate_stop_loss_price(
            entry_price=100.0,
            side="SHORT",
            stop_loss_pct=5.0,
        )
        assert stop_price == pytest.approx(104.96, rel=0.001)

    @pytest.mark.asyncio
    async def test_trailing_stop_long(self, risk_manager):
        """Test trailing stop calculation for LONG with best price and commission."""
        # LONG entry at 100, best price at 110, 3% trailing, 0.04% commission
        # Effective: 3% - 0.04% = 2.96% below best price
        # Stop price = 110 * (1 - 0.0296) = 106.744
        stop_price = risk_manager._calculate_stop_loss_price(
            entry_price=100.0,
            side="LONG",
            stop_loss_pct=3.0,
            best_price=110.0,
        )
        assert stop_price == pytest.approx(106.744, rel=0.01)

    @pytest.mark.asyncio
    async def test_trailing_stop_short(self, risk_manager):
        """Test trailing stop calculation for SHORT with best price and commission."""
        # SHORT entry at 100, best price at 90, 3% trailing, 0.04% commission
        # Effective: 3% - 0.04% = 2.96% above best price
        # Stop price = 90 * (1 + 0.0296) = 92.664
        stop_price = risk_manager._calculate_stop_loss_price(
            entry_price=100.0,
            side="SHORT",
            stop_loss_pct=3.0,
            best_price=90.0,
        )
        assert stop_price == pytest.approx(92.664, rel=0.01)


# =============================================================================
# Stop-Loss Detection Tests
# =============================================================================


class TestStopLossDetection:
    """Tests for stop-loss condition detection."""

    @pytest.mark.asyncio
    async def test_long_stop_loss_hit(self, risk_manager):
        """Test stop-loss triggered when LONG price drops below stop."""
        # LONG position, stop at 95, current price at 94 -> hit
        is_hit = risk_manager._is_stop_loss_hit(
            current_price=94.0,
            stop_loss_price=95.0,
            side="LONG",
        )
        assert is_hit is True

    @pytest.mark.asyncio
    async def test_long_stop_loss_not_hit(self, risk_manager):
        """Test stop-loss not triggered when LONG price above stop."""
        # LONG position, stop at 95, current price at 96 -> not hit
        is_hit = risk_manager._is_stop_loss_hit(
            current_price=96.0,
            stop_loss_price=95.0,
            side="LONG",
        )
        assert is_hit is False

    @pytest.mark.asyncio
    async def test_short_stop_loss_hit(self, risk_manager):
        """Test stop-loss triggered when SHORT price rises above stop."""
        # SHORT position, stop at 105, current price at 106 -> hit
        is_hit = risk_manager._is_stop_loss_hit(
            current_price=106.0,
            stop_loss_price=105.0,
            side="SHORT",
        )
        assert is_hit is True

    @pytest.mark.asyncio
    async def test_short_stop_loss_not_hit(self, risk_manager):
        """Test stop-loss not triggered when SHORT price below stop."""
        # SHORT position, stop at 105, current price at 104 -> not hit
        is_hit = risk_manager._is_stop_loss_hit(
            current_price=104.0,
            stop_loss_price=105.0,
            side="SHORT",
        )
        assert is_hit is False

    @pytest.mark.asyncio
    async def test_stop_loss_at_exact_price(self, risk_manager):
        """Test stop-loss triggered at exact stop price."""
        # At exactly the stop price, should trigger
        is_hit_long = risk_manager._is_stop_loss_hit(
            current_price=95.0,
            stop_loss_price=95.0,
            side="LONG",
        )
        is_hit_short = risk_manager._is_stop_loss_hit(
            current_price=105.0,
            stop_loss_price=105.0,
            side="SHORT",
        )
        assert is_hit_long is True
        assert is_hit_short is True


# =============================================================================
# Position Tracking Tests
# =============================================================================


class TestPositionTracking:
    """Tests for position tracking and sync."""

    @pytest.mark.asyncio
    async def test_add_position_creates_risk_state(
        self, risk_manager, mock_position_manager
    ):
        """Test adding position creates proper risk state."""
        position = create_test_position(
            position_id="pos-1",
            symbol="BTCUSDT",
            side="LONG",
            entry_price=100.0,
        )

        risk_manager._add_position(position)

        state = risk_manager.get_position_risk_state("pos-1")
        assert state is not None
        assert state.position_id == "pos-1"
        assert state.entry_prices["BTCUSDT"] == 100.0
        assert state.sides["BTCUSDT"] == "LONG"
        # 5% stop loss - 0.04% commission = 4.96% below 100 = 95.04
        assert state.stop_loss_prices["BTCUSDT"] == pytest.approx(95.04, rel=0.001)

    @pytest.mark.asyncio
    async def test_add_multi_leg_position(self, risk_manager):
        """Test adding multi-leg position tracks all legs."""
        position = create_multi_leg_position(
            position_id="pos-2",
            symbols=["BTCUSDT", "ETHUSDT"],
            sides=["LONG", "SHORT"],
            entry_prices=[100.0, 50.0],
        )

        risk_manager._add_position(position)

        state = risk_manager.get_position_risk_state("pos-2")
        assert state is not None
        assert len(state.entry_prices) == 2
        assert state.sides["BTCUSDT"] == "LONG"
        assert state.sides["ETHUSDT"] == "SHORT"
        # LONG: 100 * (1 - 0.0496) = 95.04 (5% - 0.04% commission)
        assert state.stop_loss_prices["BTCUSDT"] == pytest.approx(95.04, rel=0.001)
        # SHORT: 50 * (1 + 0.0496) = 52.48 (5% - 0.04% commission)
        assert state.stop_loss_prices["ETHUSDT"] == pytest.approx(52.48, rel=0.001)

    @pytest.mark.asyncio
    async def test_sync_adds_new_positions(
        self, risk_manager, mock_position_manager, mock_consumer
    ):
        """Test sync picks up new positions and subscribes to streams."""
        position = create_test_position(position_id="sync-pos-1")
        mock_position_manager.add_position(position)

        await risk_manager._sync_positions()

        assert "sync-pos-1" in risk_manager._position_states
        assert "BTCUSDT" in risk_manager._subscribed_symbols
        assert "market_data:BTCUSDT" in mock_consumer.callbacks

    @pytest.mark.asyncio
    async def test_sync_removes_closed_positions(
        self, risk_manager, mock_position_manager
    ):
        """Test sync removes closed positions from tracking."""
        position = create_test_position(position_id="to-close")
        mock_position_manager.add_position(position)

        await risk_manager._sync_positions()
        assert "to-close" in risk_manager._position_states

        # Close the position
        mock_position_manager.close_position("to-close")

        await risk_manager._sync_positions()
        assert "to-close" not in risk_manager._position_states


# =============================================================================
# Signal Generation Tests
# =============================================================================


class TestSignalGeneration:
    """Tests for FORCE_CLOSE signal generation."""

    @pytest.mark.asyncio
    async def test_stop_loss_triggers_force_close_signal(
        self, risk_manager, mock_publisher
    ):
        """Test stop-loss trigger generates FORCE_CLOSE signal."""
        position = create_test_position(
            position_id="sl-test",
            symbol="BTCUSDT",
            side="LONG",
            entry_price=100.0,
            quantity=1.0,
            strategy_type="pairs_strategy",
        )
        risk_manager._add_position(position)

        # Trigger stop-loss
        await risk_manager._trigger_stop_loss(
            position_id="sl-test",
            state=risk_manager._position_states["sl-test"],
            trigger_symbol="BTCUSDT",
            trigger_price=94.0,
        )

        # Check signal was published
        assert len(mock_publisher.published_messages) == 1
        msg = mock_publisher.published_messages[0]
        assert msg["stream"] == "signals:pairs_strategy"
        assert msg["data"]["signal_type"] == "FORCE_CLOSE"
        assert msg["data"]["id"] == "sl-test"
        assert len(msg["data"]["legs"]) == 1
        assert msg["data"]["legs"][0]["side"] == "SELL"  # Opposite of LONG
        assert msg["data"]["metadata"]["reason"] == "stop_loss"

    @pytest.mark.asyncio
    async def test_multi_leg_force_close_signal(self, risk_manager, mock_publisher):
        """Test FORCE_CLOSE signal for multi-leg position."""
        position = create_multi_leg_position(
            position_id="multi-sl",
            symbols=["BTCUSDT", "ETHUSDT"],
            sides=["LONG", "SHORT"],
            entry_prices=[100.0, 50.0],
            quantities=[1.0, 2.0],
        )
        risk_manager._add_position(position)
        risk_manager._current_prices["BTCUSDT"] = 94.0
        risk_manager._current_prices["ETHUSDT"] = 48.0

        await risk_manager._trigger_stop_loss(
            position_id="multi-sl",
            state=risk_manager._position_states["multi-sl"],
            trigger_symbol="BTCUSDT",
            trigger_price=94.0,
        )

        msg = mock_publisher.published_messages[0]
        assert len(msg["data"]["legs"]) == 2

        # Check closing sides are opposite of position sides
        legs_by_symbol = {leg["symbol"]: leg for leg in msg["data"]["legs"]}
        assert legs_by_symbol["BTCUSDT"]["side"] == "SELL"  # Close LONG
        assert legs_by_symbol["ETHUSDT"]["side"] == "BUY"  # Close SHORT

    @pytest.mark.asyncio
    async def test_no_duplicate_signals(self, risk_manager, mock_publisher):
        """Test no duplicate FORCE_CLOSE signals for same position.

        Tests the check in _check_positions_for_symbol which guards against
        duplicate signals via state.is_closing and _closing_positions.
        """
        position = create_test_position(
            position_id="dup-test",
            entry_price=100.0,
        )
        risk_manager._add_position(position)

        # First stop-loss check at price below stop (94 < 95)
        await risk_manager._check_positions_for_symbol("BTCUSDT", 94.0)

        # Position should now be marked as closing
        state = risk_manager._position_states["dup-test"]
        assert state.is_closing is True
        assert "dup-test" in risk_manager._closing_positions

        # Try to check again at even lower price
        await risk_manager._check_positions_for_symbol("BTCUSDT", 93.0)

        # Should only have one signal (duplicate prevented)
        assert len(mock_publisher.published_messages) == 1

    @pytest.mark.asyncio
    async def test_timeout_triggers_force_close_direct(
        self, risk_manager, mock_publisher
    ):
        """Test that invoking timeout trigger creates a FORCE_CLOSE with reason 'timeout'."""
        position = create_test_position(position_id="timeout-direct", entry_price=100.0)
        # Directly call the timeout handler
        await risk_manager._trigger_timeout_combined(
            position, trigger_price=100.0, combined_pnl_pct=0.0, combined_pnl_usd=0.0
        )

        assert len(mock_publisher.published_messages) == 1
        msg = mock_publisher.published_messages[0]
        assert msg["stream"] == f"signals:{position.strategy_type}"
        assert msg["data"]["metadata"]["reason"] == "timeout"


# =============================================================================
# Tick Processing Tests
# =============================================================================


class TestTickProcessing:
    """Tests for market tick processing."""

    @pytest.mark.asyncio
    async def test_tick_updates_current_price(self, risk_manager):
        """Test tick updates internal price tracking."""
        risk_manager.is_listening = True

        tick = TickData(
            symbol="BTCUSDT",
            price=105.0,
            volume=100.0,
            bid=104.9,
            ask=105.1,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        await risk_manager.on_tick(tick)

        assert risk_manager._current_prices["BTCUSDT"] == 105.0

    @pytest.mark.asyncio
    async def test_tick_triggers_stop_loss_check(self, risk_manager, mock_publisher):
        """Test tick processing checks stop-loss conditions."""
        risk_manager.is_listening = True

        position = create_test_position(
            position_id="tick-sl",
            entry_price=100.0,
        )
        risk_manager._add_position(position)

        # Price drops below stop loss (95)
        tick = TickData(
            symbol="BTCUSDT",
            price=94.0,
            volume=100.0,
            bid=93.9,
            ask=94.1,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        await risk_manager.on_tick(tick)

        # Should have triggered FORCE_CLOSE
        assert len(mock_publisher.published_messages) == 1

    @pytest.mark.asyncio
    async def test_tick_ignored_when_not_listening(self, risk_manager, mock_publisher):
        """Test ticks are ignored when not listening."""
        risk_manager.is_listening = False

        position = create_test_position(position_id="ignored")
        risk_manager._add_position(position)

        tick = TickData(
            symbol="BTCUSDT",
            price=50.0,  # Way below stop loss
            volume=100.0,
            bid=49.9,
            ask=50.1,
            bid_volume=50.0,
            ask_volume=50.0,
        )

        await risk_manager.on_tick(tick)

        # Should not trigger anything
        assert len(mock_publisher.published_messages) == 0


# =============================================================================
# Trailing Stop Tests
# =============================================================================


class TestTrailingStop:
    """Tests for trailing stop functionality."""

    @pytest.mark.asyncio
    async def test_trailing_stop_updates_on_favorable_move_long(
        self, risk_config, mock_position_manager, mock_consumer, mock_publisher
    ):
        """Test trailing stop updates when LONG price moves up.

        Initial stop is calculated using stop_loss_pct (5%).
        Trailing updates use trailing_stop_pct (3%) from best price.
        """
        risk_config.stop_loss_mode = "trailing"
        risk_config.trailing_stop_pct = 3.0
        risk_config.stop_loss_pct = 5.0  # Initial stop uses this

        with (
            patch("src.risk_manager.manager.risk_stop_loss_triggered"),
            patch("src.risk_manager.manager.risk_positions_monitored"),
            patch("src.risk_manager.manager.risk_force_close_signals"),
        ):
            rm = RiskManager(
                config=risk_config,
                position_manager=mock_position_manager,
                consumer=mock_consumer,
                publisher=mock_publisher,
            )

        position = create_test_position(
            position_id="trail-long",
            side="LONG",
            entry_price=100.0,
        )
        rm._add_position(position)
        state = rm._position_states["trail-long"]

        # Initial stop at 95 (5% below 100 using stop_loss_pct)
        initial_stop = state.stop_loss_prices["BTCUSDT"]
        assert initial_stop == pytest.approx(95.0, rel=0.01)

        # Price moves up to 110
        updated = rm._update_trailing_stop(state, "BTCUSDT", 110.0, "LONG")

        assert updated is True
        assert state.best_prices["BTCUSDT"] == 110.0
        # New stop at 106.7 (3% below 110 using trailing_stop_pct)
        assert state.stop_loss_prices["BTCUSDT"] == pytest.approx(106.7, rel=0.01)

    @pytest.mark.asyncio
    async def test_trailing_stop_no_update_on_adverse_move(
        self, risk_config, mock_position_manager, mock_consumer, mock_publisher
    ):
        """Test trailing stop does not update when price moves adversely."""
        risk_config.stop_loss_mode = "trailing"

        with (
            patch("src.risk_manager.manager.risk_stop_loss_triggered"),
            patch("src.risk_manager.manager.risk_positions_monitored"),
            patch("src.risk_manager.manager.risk_force_close_signals"),
        ):
            rm = RiskManager(
                config=risk_config,
                position_manager=mock_position_manager,
                consumer=mock_consumer,
                publisher=mock_publisher,
            )

        position = create_test_position(
            position_id="no-update",
            side="LONG",
            entry_price=100.0,
        )
        rm._add_position(position)
        state = rm._position_states["no-update"]

        initial_stop = state.stop_loss_prices["BTCUSDT"]

        # Price moves down to 98 (adverse for LONG)
        updated = rm._update_trailing_stop(state, "BTCUSDT", 98.0, "LONG")

        assert updated is False
        assert state.stop_loss_prices["BTCUSDT"] == initial_stop


# =============================================================================
# Lifecycle Tests
# =============================================================================


class TestLifecycle:
    """Tests for RiskManager lifecycle."""

    @pytest.mark.asyncio
    async def test_start_listening(self, risk_manager, mock_consumer):
        """Test start_listening initializes consumer and sync task."""
        risk_manager.start_listening()

        assert risk_manager.is_listening is True
        assert mock_consumer.started is True
        assert risk_manager._sync_task is not None

        # Cleanup
        risk_manager.stop_listening()

    @pytest.mark.asyncio
    async def test_stop_listening(self, risk_manager, mock_consumer):
        """Test stop_listening cleans up properly."""
        risk_manager.start_listening()
        risk_manager.stop_listening()

        assert risk_manager.is_listening is False
        assert mock_consumer.started is False

    @pytest.mark.asyncio
    async def test_disabled_config_prevents_start(
        self, mock_position_manager, mock_consumer, mock_publisher
    ):
        """Test disabled config prevents RiskManager from starting."""
        config = RiskManagerConfig(enabled=False)

        with (
            patch("src.risk_manager.manager.risk_stop_loss_triggered"),
            patch("src.risk_manager.manager.risk_positions_monitored"),
            patch("src.risk_manager.manager.risk_force_close_signals"),
        ):
            rm = RiskManager(
                config=config,
                position_manager=mock_position_manager,
                consumer=mock_consumer,
                publisher=mock_publisher,
            )

        rm.start_listening()

        assert rm.is_listening is False
        assert mock_consumer.started is False


# =============================================================================
# Manual Update Tests
# =============================================================================


class TestManualUpdates:
    """Tests for manual stop-loss updates."""

    @pytest.mark.asyncio
    async def test_update_stop_loss(self, risk_manager):
        """Test manually updating stop-loss price."""
        position = create_test_position(position_id="manual-update")
        risk_manager._add_position(position)

        result = risk_manager.update_stop_loss(
            position_id="manual-update",
            symbol="BTCUSDT",
            new_stop_loss_price=90.0,
        )

        assert result is True
        state = risk_manager.get_position_risk_state("manual-update")
        assert state.stop_loss_prices["BTCUSDT"] == 90.0

    @pytest.mark.asyncio
    async def test_update_stop_loss_invalid_position(self, risk_manager):
        """Test updating stop-loss for non-existent position."""
        result = risk_manager.update_stop_loss(
            position_id="non-existent",
            symbol="BTCUSDT",
            new_stop_loss_price=90.0,
        )

        assert result is False

    @pytest.mark.asyncio
    async def test_update_stop_loss_invalid_symbol(self, risk_manager):
        """Test updating stop-loss for non-existent symbol in position."""
        position = create_test_position(position_id="wrong-symbol")
        risk_manager._add_position(position)

        result = risk_manager.update_stop_loss(
            position_id="wrong-symbol",
            symbol="ETHUSDT",  # Not in position
            new_stop_loss_price=90.0,
        )

        assert result is False
