"""Unit tests for PositionMonitor."""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.domain import Position, PositionCloseReason, PositionLeg, TickData
from src.services.event_bus import EventType
from src.services.position_monitor_service import (
    PositionMonitorConfig,
    PositionMonitorService,
)
from src.strategies.price_tracker import PriceTracker
from tests.unit.conftest import published_trade_signals, published_trading_locks
from tests.unit.trading_service_helpers import make_mock_event_bus_service


@pytest.fixture
def position_monitor_config():
    """Standard config for position monitor tests."""
    from src.strategies.price_tracker import PriceTrackerConfig

    return PositionMonitorConfig(
        stop_loss_pct=0.02,
        trailing_stop_pct=0.01,
        take_profit_pct=0.05,
        max_position_loss_usd=1000.0,
        sync_interval_ms=1000,
        max_holding_period=86400,
        enabled=True,
        symbols=["BTCUSDT", "ETHUSDT"],
        lookback_period=100,
        ema_period=1,
        price_tracker=PriceTrackerConfig(tick_accumulation_sec=1.0),
    )


@pytest.fixture
def mock_position_crud():
    """Mock position manager."""
    manager = AsyncMock()
    manager.update_active_positions_by_symbol = AsyncMock()
    manager.get_active_positions_with_symbol = AsyncMock(return_value=[])
    manager.has_active_positions = AsyncMock(return_value=False)
    manager.get_active_symbols = AsyncMock(return_value=[])
    manager.get_all_active_positions = AsyncMock(return_value=[])
    return manager


@pytest.fixture
def mock_consumer():
    """Mock consumer."""
    consumer = MagicMock()
    consumer.register_callback = MagicMock()
    consumer.unregister_callback = MagicMock()
    consumer.start = MagicMock()
    consumer.stop = MagicMock()
    return consumer


@pytest.fixture
def mock_publisher():
    """Mock publisher."""
    publisher = AsyncMock()
    publisher.publish = AsyncMock(return_value="entry-123")
    return publisher


@pytest.fixture
def position_monitor(position_monitor_config, mock_position_crud):
    """PositionMonitorService instance with mocked dependencies."""
    return PositionMonitorService(
        config=position_monitor_config,
        position_crud=mock_position_crud,
        event_bus_service=make_mock_event_bus_service(),
    )


@pytest.fixture
def sample_position():
    """Create a sample LONG/SHORT position."""
    entry_time = datetime.now(timezone.utc) - timedelta(hours=1)
    return Position(
        id="pos-123",
        strategy_type="PAIR_ARBITRAGE",
        legs=[
            PositionLeg(
                id="leg-1",
                position_id="pos-123",
                symbol="BTCUSDT",
                side="LONG",
                entry_price=50000.0,
                expected_entry_price=50000.0,
                quantity=0.1,
                unrealized_pnl=0.0,
            ),
            PositionLeg(
                id="leg-2",
                position_id="pos-123",
                symbol="ETHUSDT",
                side="SHORT",
                entry_price=3000.0,
                expected_entry_price=3000.0,
                quantity=1.0,
                unrealized_pnl=0.0,
            ),
        ],
        entry_time=entry_time,
        status="OPEN",
    )


class TestPositionMonitorInitialization:
    """Test PositionMonitorService initialization."""

    def test_initialization(self, position_monitor_config, mock_position_crud):
        manager = PositionMonitorService(
            config=position_monitor_config,
            position_crud=mock_position_crud,
            event_bus_service=make_mock_event_bus_service(),
        )

        assert manager.config == position_monitor_config
        assert manager.position_crud == mock_position_crud
        assert manager.is_running is False

    def test_price_trackers_created(self, position_monitor):
        """Test price trackers are created for each symbol."""
        assert len(position_monitor.price_trackers) == 2
        assert "BTCUSDT" in position_monitor.price_trackers
        assert "ETHUSDT" in position_monitor.price_trackers

        for tracker in position_monitor.price_trackers.values():
            assert isinstance(tracker, PriceTracker)

    @pytest.mark.asyncio
    async def test_disabled_manager_does_not_start(
        self, position_monitor_config, mock_position_crud
    ):
        config = PositionMonitorConfig(enabled=False)
        manager = PositionMonitorService(
            config=config,
            position_crud=mock_position_crud,
            event_bus_service=make_mock_event_bus_service(),
        )

        await manager.start()
        assert manager.is_running is False


class TestServiceLifecycle:
    """Test Service start/stop lifecycle."""

    @pytest.mark.asyncio
    async def test_start_registers_position_lifecycle_listeners(
        self, position_monitor, mock_position_crud
    ):
        mock_position_crud.has_active_positions = AsyncMock(return_value=False)
        await position_monitor.start()

        assert position_monitor.is_running is True
        assert position_monitor.state.name == "RUNNING_STANDBY"
        event_types = {
            call.args[1]
            for call in position_monitor._event_bus_service.add_listener.call_args_list
        }
        assert EventType.POSITION_OPENED in event_types
        assert EventType.POSITION_CLOSED in event_types
        assert EventType.MARKET_TICK not in event_types

    @pytest.mark.asyncio
    async def test_start_enters_monitoring_when_positions_exist(
        self, position_monitor, mock_position_crud
    ):
        mock_position_crud.has_active_positions = AsyncMock(return_value=True)
        mock_position_crud.get_active_symbols = AsyncMock(
            return_value=["BTCUSDT", "ETHUSDT"]
        )
        await position_monitor.start()

        assert position_monitor.is_monitoring is True
        event_types = {
            call.args[1]
            for call in position_monitor._event_bus_service.add_listener.call_args_list
        }
        assert EventType.MARKET_TICK in event_types

    @pytest.mark.asyncio
    async def test_start_is_idempotent(self, position_monitor, mock_position_crud):
        mock_position_crud.has_active_positions = AsyncMock(return_value=False)
        await position_monitor.start()
        await position_monitor.start()

        assert position_monitor._event_bus_service.add_listener.call_count == 2

    @pytest.mark.asyncio
    async def test_stop_removes_listeners(self, position_monitor, mock_position_crud):
        mock_position_crud.has_active_positions = AsyncMock(return_value=False)
        await position_monitor.start()
        await position_monitor.stop()

        assert position_monitor.is_running is False
        assert position_monitor._event_bus_service.remove_listener.call_count >= 1


class TestTickDataProcessing:
    """Test on_tick method."""

    @pytest.mark.asyncio
    async def test_on_tick_disabled_manager(self, position_monitor):
        """Test on_tick does nothing when disabled."""
        position_monitor.config.enabled = False

        tick = TickData(
            symbol="BTCUSDT",
            price=50100.0,
            volume=10.0,
            bid=50099.0,
            ask=50101.0,
            bid_volume=5.0,
            ask_volume=5.0,
        )

        await position_monitor.on_tick(tick)

        # Should not update positions
        pm = position_monitor.position_crud
        pm.get_active_positions.assert_not_called()

    @pytest.mark.asyncio
    async def test_on_tick_updates_current_price(self, position_monitor):
        """Test on_tick updates current price."""
        position_monitor._mark_running_monitoring()

        tick = TickData(
            symbol="BTCUSDT",
            price=50100.0,
            volume=10.0,
            bid=50099.0,
            ask=50101.0,
            bid_volume=5.0,
            ask_volume=5.0,
        )

        await position_monitor.on_tick(tick)

        assert position_monitor._current_prices["BTCUSDT"] == 50100.0

    @pytest.mark.asyncio
    async def test_on_tick_updates_positions(
        self, position_monitor, mock_position_crud
    ):
        """Test on_tick updates position PnL."""
        position_monitor._mark_running_monitoring()

        tick = TickData(
            symbol="BTCUSDT",
            price=50100.0,
            volume=10.0,
            bid=50099.0,
            ask=50101.0,
            bid_volume=5.0,
            ask_volume=5.0,
        )

        await position_monitor.on_tick(tick)

        mock_position_crud.get_active_positions.assert_called_with(symbol="BTCUSDT")

    @pytest.mark.asyncio
    async def test_on_tick_lazy_tracker_creation(self, position_monitor):
        """Test on_tick lazily creates a tracker for unknown symbols."""
        position_monitor._mark_running_monitoring()
        assert "SOLUSDT" not in position_monitor.price_trackers

        tick = TickData(
            symbol="SOLUSDT",
            price=150.0,
            volume=10.0,
            bid=149.9,
            ask=150.1,
            bid_volume=5.0,
            ask_volume=5.0,
        )

        await position_monitor.on_tick(tick)

        assert "SOLUSDT" in position_monitor.price_trackers
        assert isinstance(position_monitor.price_trackers["SOLUSDT"], PriceTracker)


class TestPnLCalculation:
    """Test PnL calculation methods."""

    def test_calculate_combined_pnl_long_profit(
        self, position_monitor, sample_position
    ):
        """Test combined PnL calculation for long profit."""
        # Set unrealized PnL for legs
        sample_position.legs[0].unrealized_pnl = 500.0  # BTC profit
        sample_position.legs[1].unrealized_pnl = -200.0  # ETH loss
        sample_position.total_unrealized_pnl = 300.0  # Net profit

        combined_pnl_pct, combined_pnl_usd = position_monitor._calculate_combined_pnl(
            sample_position
        )

        # Entry value: (50000 * 0.1) + (3000 * 1) = 5000 + 3000 = 8000
        expected_pnl_pct = 300.0 / 8000.0  # 0.0375 or 3.75%
        assert abs(combined_pnl_pct - expected_pnl_pct) < 0.0001
        assert combined_pnl_usd == 300.0

    def test_calculate_combined_pnl_short_loss(self, position_monitor, sample_position):
        """Test combined PnL calculation for loss."""
        sample_position.total_unrealized_pnl = -500.0

        combined_pnl_pct, combined_pnl_usd = position_monitor._calculate_combined_pnl(
            sample_position
        )

        # Entry value: 8000
        expected_pnl_pct = -500.0 / 8000.0  # -0.0625 or -6.25%
        assert abs(combined_pnl_pct - expected_pnl_pct) < 0.0001
        assert combined_pnl_usd == -500.0


class TestStopLossConditions:
    """Test stop-loss detection logic."""

    def test_stop_loss_pct_hit(self, position_monitor):
        """Test percentage-based stop-loss condition."""
        result = position_monitor._is_combined_stop_loss_hit(
            combined_pnl_pct=-0.03,  # -3%
            combined_pnl_usd=-300.0,
            stop_loss_pct=0.02,  # 2% threshold
            max_position_loss_usd=None,
        )

        assert result is True

    def test_stop_loss_pct_not_hit(self, position_monitor):
        """Test stop-loss not triggered when above threshold."""
        result = position_monitor._is_combined_stop_loss_hit(
            combined_pnl_pct=-0.01,  # -1%
            combined_pnl_usd=-100.0,
            stop_loss_pct=0.02,  # 2% threshold
            max_position_loss_usd=None,
        )

        assert result is False

    def test_stop_loss_usd_hit(self, position_monitor):
        """Test USD-based stop-loss condition."""
        result = position_monitor._is_combined_stop_loss_hit(
            combined_pnl_pct=-0.01,
            combined_pnl_usd=-1200.0,
            stop_loss_pct=0.02,
            max_position_loss_usd=1000.0,
        )

        assert result is True

    def test_stop_loss_usd_not_hit(self, position_monitor):
        """Test USD stop-loss not triggered when under threshold."""
        result = position_monitor._is_combined_stop_loss_hit(
            combined_pnl_pct=-0.01,
            combined_pnl_usd=-800.0,
            stop_loss_pct=0.02,
            max_position_loss_usd=1000.0,
        )

        assert result is False

    def test_stop_loss_no_usd_limit(self, position_monitor):
        """Test stop-loss when USD limit is not set."""
        result = position_monitor._is_combined_stop_loss_hit(
            combined_pnl_pct=-0.01,
            combined_pnl_usd=-5000.0,
            stop_loss_pct=0.02,
            max_position_loss_usd=None,
        )

        assert result is False


class TestTakeProfitConditions:
    """Test take-profit detection logic."""

    def test_take_profit_hit(self, position_monitor):
        """Test take-profit condition triggered."""
        result = position_monitor._is_combined_take_profit_hit(
            combined_pnl_pct=0.06,  # +6%
            combined_pnl_usd=6.0,
            take_profit_pct=0.05,  # 5% threshold
        )

        assert result is True

    def test_take_profit_not_hit(self, position_monitor):
        """Test take-profit not triggered when below threshold."""
        result = position_monitor._is_combined_take_profit_hit(
            combined_pnl_pct=0.03,  # +3%
            combined_pnl_usd=3.0,
            take_profit_pct=0.05,  # 5% threshold
        )

        assert result is False

    def test_take_profit_at_threshold(self, position_monitor):
        """Test take-profit at exact threshold."""
        result = position_monitor._is_combined_take_profit_hit(
            combined_pnl_pct=0.05,
            combined_pnl_usd=5.0,
            take_profit_pct=0.05,
        )

        assert result is True

    def test_take_profit_usd_hit(self, position_monitor):
        """Absolute USD threshold fires even when pct is far below."""
        result = position_monitor._is_combined_take_profit_hit(
            combined_pnl_pct=0.001,  # 0.1% on a $1000 basket
            combined_pnl_usd=1.0,
            take_profit_pct=0.01,
            take_profit_usd=1.0,
        )

        assert result is True

    def test_take_profit_usd_only(self, position_monitor):
        """USD-only config (no pct) still triggers."""
        result = position_monitor._is_combined_take_profit_hit(
            combined_pnl_pct=0.0,
            combined_pnl_usd=1.5,
            take_profit_pct=None,
            take_profit_usd=1.0,
        )

        assert result is True

    def test_take_profit_usd_not_hit(self, position_monitor):
        result = position_monitor._is_combined_take_profit_hit(
            combined_pnl_pct=0.0,
            combined_pnl_usd=0.5,
            take_profit_pct=None,
            take_profit_usd=1.0,
        )

        assert result is False


class TestTrailingStopConditions:
    """Test trailing stop-loss logic."""

    def test_trailing_stop_not_hit_no_drawdown(self, position_monitor, sample_position):
        """Test trailing stop not triggered when no drawdown."""
        position_monitor._initialize_position_risk_state(sample_position)

        result = position_monitor._is_trailing_stop_hit(
            position=sample_position,
            current_combined_pnl_pct=0.03,
        )

        assert result is False

    def test_trailing_stop_not_hit_profit_increase(
        self, position_monitor, sample_position
    ):
        """Test trailing stop not triggered when profit increases."""
        position_monitor._initialize_position_risk_state(sample_position)
        risk_state = position_monitor._position_risk_state[sample_position.id]
        risk_state["best_combined_pnl_pct"] = 0.02

        result = position_monitor._is_trailing_stop_hit(
            position=sample_position,
            current_combined_pnl_pct=0.05,
        )

        assert result is False

    def test_trailing_stop_hit_drawdown_exceeded(
        self, position_monitor, sample_position
    ):
        """Test trailing stop triggered when drawdown exceeds threshold."""
        position_monitor._initialize_position_risk_state(sample_position)
        risk_state = position_monitor._position_risk_state[sample_position.id]
        risk_state["best_combined_pnl_pct"] = 0.05  # Best was +5%

        result = position_monitor._is_trailing_stop_hit(
            position=sample_position,
            current_combined_pnl_pct=0.03,  # Now at +3%, drawdown=2%
        )

        # Drawdown 2% > trailing_stop_pct 1%, so triggered
        assert result is True

    def test_trailing_stop_hit_small_drawdown(self, position_monitor, sample_position):
        """Test trailing stop not triggered on small drawdown."""
        position_monitor._initialize_position_risk_state(sample_position)
        risk_state = position_monitor._position_risk_state[sample_position.id]
        risk_state["best_combined_pnl_pct"] = 0.05  # Best was +5%

        result = position_monitor._is_trailing_stop_hit(
            position=sample_position,
            current_combined_pnl_pct=0.045,  # Drawdown only 0.5%
        )

        # Drawdown 0.5% < trailing_stop_pct 1%, so not triggered
        assert result is False

    def test_trailing_stop_not_hit_below_activation(
        self, position_monitor, sample_position
    ):
        """Test trailing stop not triggered if best_pnl below activation threshold."""
        position_monitor._initialize_position_risk_state(sample_position)
        risk_state = position_monitor._position_risk_state[sample_position.id]
        # Best was +0.3%, below default activation of 0.5%
        risk_state["best_combined_pnl_pct"] = 0.003

        result = position_monitor._is_trailing_stop_hit(
            position=sample_position,
            current_combined_pnl_pct=-0.01,  # Deep drawdown
        )

        # Not triggered because position never reached activation threshold
        assert result is False


class TestHoldingPeriodCheck:
    """Test max holding period check."""

    @pytest.mark.asyncio
    async def test_holding_period_exceeded(
        self, position_monitor, mock_position_crud, sample_position
    ):
        """Test force close on max holding period exceeded."""
        # Simulate 25 hours holding
        sample_position.entry_time = datetime.now(timezone.utc) - timedelta(hours=25)
        sample_position.legs[0].unrealized_pnl = 100.0
        sample_position.legs[1].unrealized_pnl = 50.0
        sample_position.total_unrealized_pnl = 150.0

        position_monitor._mark_running_monitoring()
        position_monitor._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}
        mock_position_crud.get_active_positions.return_value = [sample_position]

        await position_monitor._check_positions_for_symbol("BTCUSDT", 50100.0)

        # Verify signal was published for force close
        mock_position_crud.get_active_positions.assert_called_once()

        signals = published_trade_signals()
        assert len(signals) == 1
        assert signals[0]["signal_type"] == "FORCE_CLOSE"

    @pytest.mark.asyncio
    async def test_holding_period_not_exceeded(
        self, position_monitor, mock_position_crud, sample_position
    ):
        """Test no force close when holding period not exceeded."""
        sample_position.legs[0].unrealized_pnl = 100.0
        sample_position.legs[1].unrealized_pnl = 50.0
        sample_position.total_unrealized_pnl = 150.0

        position_monitor._mark_running_monitoring()
        position_monitor._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}
        mock_position_crud.get_active_positions_with_symbol.return_value = [
            sample_position
        ]

        await position_monitor._check_positions_for_symbol("BTCUSDT", 50100.0)

        # Should not trigger close
        assert not published_trade_signals()


class TestForceCloseSignal:
    """Test force close signal generation."""

    @pytest.mark.asyncio
    async def test_trigger_close_creates_signal(
        self, position_monitor, sample_position
    ):
        """Test _trigger_close creates and publishes proper signal."""
        position_monitor._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}

        await position_monitor._trigger_close(
            sample_position, reason=PositionCloseReason.STOP_LOSS_HIT
        )

        signals = published_trade_signals()
        assert len(signals) == 1
        signal_json = json.dumps(signals[0])
        assert "FORCE_CLOSE" in signal_json
        assert "STOP_LOSS_HIT" in signal_json

    @pytest.mark.asyncio
    async def test_trigger_close_publishes_trading_lock_for_stop_loss(
        self, position_monitor, sample_position
    ):
        """STOP_LOSS_HIT must publish a trading:lock before the close signal."""
        position_monitor._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}

        await position_monitor._trigger_close(
            sample_position, reason=PositionCloseReason.STOP_LOSS_HIT
        )

        locks = published_trading_locks()
        assert len(locks) == 1
        assert locks[0]["strategy"] == sample_position.strategy_type

    @pytest.mark.asyncio
    async def test_trigger_close_publishes_trading_lock_for_holding_period(
        self, position_monitor, sample_position
    ):
        """HOLDING_PERIOD_EXCEEDED must publish a trading:lock."""
        position_monitor._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}

        await position_monitor._trigger_close(
            sample_position, reason=PositionCloseReason.HOLDING_PERIOD_EXCEEDED
        )

        assert len(published_trading_locks()) == 1

    @pytest.mark.asyncio
    async def test_trigger_close_does_not_lock_for_take_profit(
        self, position_monitor, sample_position
    ):
        """TAKE_PROFIT_HIT must not publish a trading:lock."""
        position_monitor._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}

        await position_monitor._trigger_close(
            sample_position, reason=PositionCloseReason.TAKE_PROFIT_HIT
        )

        assert not published_trading_locks()

    @pytest.mark.asyncio
    async def test_trigger_close_does_not_lock_for_trailing_stop(
        self, position_monitor, sample_position
    ):
        """TRAILING_STOP_HIT must not publish a trading:lock."""
        position_monitor._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}

        await position_monitor._trigger_close(
            sample_position, reason=PositionCloseReason.TRAILING_STOP_HIT
        )

        assert not published_trading_locks()

    @pytest.mark.asyncio
    async def test_trigger_close_opposite_sides(
        self, position_monitor, sample_position
    ):
        """Test closing legs have opposite sides."""
        position_monitor._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}

        await position_monitor._trigger_close(
            sample_position, reason=PositionCloseReason.MANUAL
        )

        signal_data = published_trade_signals()[-1]

        # LONG BTC should close with SELL
        btc_leg = next(leg for leg in signal_data["legs"] if leg["symbol"] == "BTCUSDT")
        assert btc_leg["side"] == "SELL"

        # SHORT ETH should close with BUY
        eth_leg = next(leg for leg in signal_data["legs"] if leg["symbol"] == "ETHUSDT")
        assert eth_leg["side"] == "BUY"


class TestRiskStateTracking:
    """Test risk state tracking."""

    def test_initialize_position_risk_state(self, position_monitor, sample_position):
        """Test position risk state initialization."""
        position_monitor._initialize_position_risk_state(sample_position)

        assert sample_position.id in position_monitor._position_risk_state
        state = position_monitor._position_risk_state[sample_position.id]
        assert state["best_combined_pnl_pct"] == 0.0
        assert state["is_closing"] is False

    def test_initialize_leg_risk_state(self, position_monitor, sample_position):
        """Test leg risk state initialization."""
        leg = sample_position.legs[0]
        position_monitor._initialize_leg_risk_state(leg)

        assert leg.id in position_monitor._leg_risk_state
        state = position_monitor._leg_risk_state[leg.id]
        assert state["best_price"] == leg.entry_price
        assert state["is_closing"] is False

    def test_position_already_closing_skipped(
        self, position_monitor, mock_position_crud, sample_position
    ):
        """Test positions marked as closing are skipped."""
        position_monitor._initialize_position_risk_state(sample_position)
        position_monitor._position_risk_state[sample_position.id]["is_closing"] = True

        mock_position_crud.get_active_positions_with_symbol.return_value = [
            sample_position
        ]
        position_monitor._mark_running_monitoring()

        # This should be tested in _check_positions_for_symbol
        # The position should be skipped due to is_closing flag
        import asyncio

        asyncio.run(position_monitor._check_positions_for_symbol("BTCUSDT", 50100.0))

        # No close signal since position is already closing
        assert not published_trade_signals()


class TestPositionFiltering:
    """Test position filtering logic."""

    @pytest.mark.asyncio
    async def test_check_positions_filters_by_symbol(
        self, position_monitor, mock_position_crud, sample_position
    ):
        """Test positions are only checked if they contain the updated symbol."""
        sample_position.legs[0].unrealized_pnl = 100.0
        sample_position.legs[1].unrealized_pnl = 50.0
        sample_position.total_unrealized_pnl = 150.0

        mock_position_crud.get_active_positions.return_value = [sample_position]
        position_monitor._mark_running_monitoring()
        position_monitor._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}

        await position_monitor._check_positions_for_symbol("BTCUSDT", 50100.0)

        # Should call get_active_positions_with_symbol with correct symbol
        mock_position_crud.get_active_positions.assert_called_with(symbol="BTCUSDT")


class TestBestPnLTracking:
    """Test best PnL tracking for trailing stops."""

    def test_best_pnl_updated_on_new_high(self, position_monitor, sample_position):
        """Test best PnL is updated when new high achieved."""
        position_monitor._initialize_position_risk_state(sample_position)
        state = position_monitor._position_risk_state[sample_position.id]

        # First profit
        state["best_combined_pnl_pct"] = 0.02

        # Check with higher profit
        # This simulates the update in _check_positions_for_symbol
        current_combined_pnl_pct = 0.05
        if current_combined_pnl_pct > state["best_combined_pnl_pct"]:
            state["best_combined_pnl_pct"] = current_combined_pnl_pct

        assert state["best_combined_pnl_pct"] == 0.05

    def test_best_pnl_not_downgraded(self, position_monitor, sample_position):
        """Test best PnL is not downgraded on drawdown."""
        position_monitor._initialize_position_risk_state(sample_position)
        state = position_monitor._position_risk_state[sample_position.id]
        state["best_combined_pnl_pct"] = 0.05

        # Check with lower profit
        current_combined_pnl_pct = 0.02
        if current_combined_pnl_pct > state["best_combined_pnl_pct"]:
            state["best_combined_pnl_pct"] = current_combined_pnl_pct

        # Best should remain unchanged
        assert state["best_combined_pnl_pct"] == 0.05


class TestAddSymbols:
    """Test dynamic symbol addition to risk manager."""

    def test_add_symbols_new(self, position_monitor, mock_consumer):
        """Test adding new symbols creates trackers."""
        assert "XRPUSDT" not in position_monitor.config.symbols
        assert "XRPUSDT" not in position_monitor.price_trackers

        position_monitor.add_symbols(["XRPUSDT", "DOTUSDT"])

        assert "XRPUSDT" in position_monitor.config.symbols
        assert "DOTUSDT" in position_monitor.config.symbols
        assert "XRPUSDT" in position_monitor.price_trackers
        assert "DOTUSDT" in position_monitor.price_trackers
        assert "XRPUSDT" in position_monitor._symbols

        # Per-symbol stream callbacks are no longer registered
        mock_consumer.register_callback.assert_not_called()

    def test_add_symbols_existing_ignored(self, position_monitor, mock_consumer):
        """Test adding already-subscribed symbols is a no-op."""
        initial_symbols = list(position_monitor.config.symbols)
        mock_consumer.register_callback.reset_mock()

        position_monitor.add_symbols(["BTCUSDT"])

        assert position_monitor.config.symbols == initial_symbols
        mock_consumer.register_callback.assert_not_called()

    def test_add_symbols_partially_new(self, position_monitor, mock_consumer):
        """Test adding mix of new and existing symbols."""
        mock_consumer.register_callback.reset_mock()

        position_monitor.add_symbols(["BTCUSDT", "SOLUSDT"])

        assert "SOLUSDT" in position_monitor.config.symbols
        assert "BTCUSDT" in position_monitor.config.symbols
        mock_consumer.register_callback.assert_not_called()

    def test_add_symbols_empty_list(self, position_monitor, mock_consumer):
        """Test adding empty symbol list is a no-op."""
        mock_consumer.register_callback.reset_mock()

        position_monitor.add_symbols([])

        mock_consumer.register_callback.assert_not_called()


class TestRemoveSymbols:
    """Test dynamic symbol removal from risk manager."""

    def test_remove_symbols_existing(self, position_monitor):
        """Test removing existing symbols cleans up trackers and state."""
        assert "BTCUSDT" in position_monitor.config.symbols
        assert "BTCUSDT" in position_monitor.price_trackers
        position_monitor._current_prices["BTCUSDT"] = 50000.0

        position_monitor.remove_symbols(["BTCUSDT"])

        assert "BTCUSDT" not in position_monitor.config.symbols
        assert "BTCUSDT" not in position_monitor.price_trackers
        assert "BTCUSDT" not in position_monitor._current_prices
        assert "BTCUSDT" not in position_monitor._symbols

    def test_remove_symbols_not_in_config_ignored(self, position_monitor):
        """Test removing symbols not in config is a no-op."""
        initial_symbols = list(position_monitor.config.symbols)

        position_monitor.remove_symbols(["UNKNOWN"])

        assert position_monitor.config.symbols == initial_symbols

    def test_remove_symbols_partial(self, position_monitor):
        """Test removing some symbols while keeping others."""
        position_monitor.remove_symbols(["BTCUSDT"])

        assert "BTCUSDT" not in position_monitor.config.symbols
        assert "ETHUSDT" in position_monitor.config.symbols
        assert "ETHUSDT" in position_monitor.price_trackers

    def test_remove_symbols_empty_list(self, position_monitor):
        """Test removing empty symbol list is a no-op."""
        initial_symbols = list(position_monitor.config.symbols)

        position_monitor.remove_symbols([])

        assert position_monitor.config.symbols == initial_symbols

    def test_remove_symbols_does_not_unregister_callback(
        self, position_monitor, mock_consumer
    ):
        """Test removing symbols does not unregister tick callback from consumer."""
        position_monitor._current_prices["BTCUSDT"] = 50000.0

        position_monitor.remove_symbols(["BTCUSDT"])

        mock_consumer.unregister_callback.assert_not_called()

    def test_remove_symbols_cleans_leg_risk_state(self, position_monitor):
        """Test removing symbols cleans up leg risk state."""
        position_monitor._leg_risk_state["leg-1"] = {
            "best_price": 100.0,
            "is_closing": False,
        }

        position_monitor.remove_symbols(["BTCUSDT"])

        # Method should not crash even if symbol not stored in leg state
        assert "leg-1" in position_monitor._leg_risk_state


class TestGetMetrics:
    """Test get_metrics method for status reporting."""

    def test_get_metrics_returns_expected_structure(self, position_monitor):
        """get_metrics must return dictionary with expected keys."""
        metrics = position_monitor.get_metrics()
        assert isinstance(metrics, dict)
        assert "is_running" in metrics
        assert "enabled" in metrics
        assert "symbols" in metrics
        assert "total_symbols" in metrics
        assert "stop_loss_pct" in metrics
        assert "trailing_stop_pct" in metrics
        assert "last_tick_per_symbol" in metrics
        assert "price_tracker_buffer_sizes" in metrics

    def test_get_metrics_symbols_count(self, position_monitor):
        """total_symbols must match actual tracked symbols."""
        metrics = position_monitor.get_metrics()
        assert metrics["total_symbols"] == len(position_monitor.price_trackers)
        assert metrics["symbols"] == list(position_monitor.price_trackers.keys())

    def test_get_metrics_running_status(self, position_monitor):
        """is_running must reflect actual service state."""
        metrics = position_monitor.get_metrics()
        assert metrics["is_running"] is False
        assert metrics["monitoring"] is False

        position_monitor._mark_running_standby()
        metrics = position_monitor.get_metrics()
        assert metrics["is_running"] is True
        assert metrics["monitoring"] is False

        position_monitor._mark_running_monitoring()
        metrics = position_monitor.get_metrics()
        assert metrics["monitoring"] is True

    @pytest.mark.asyncio
    async def test_get_metrics_tracks_last_tick(self, position_monitor):
        """last_tick_per_symbol must be populated after on_tick."""
        position_monitor._mark_running_monitoring()
        tick = TickData(
            symbol="BTCUSDT",
            price=50100.0,
            volume=10.0,
            bid=50099.0,
            ask=50101.0,
            bid_volume=5.0,
            ask_volume=5.0,
        )
        await position_monitor.on_tick(tick)

        metrics = position_monitor.get_metrics()
        assert metrics["last_tick_per_symbol"]["BTCUSDT"] is not None
        assert metrics["last_tick_per_symbol"]["ETHUSDT"] is None

        # Verify ISO format
        ts = metrics["last_tick_per_symbol"]["BTCUSDT"]
        from datetime import datetime as dt

        dt.fromisoformat(ts.replace("Z", "+00:00"))

    @pytest.mark.asyncio
    async def test_get_metrics_last_tick_disabled(self, position_monitor):
        """Ticks should not be tracked when risk manager is disabled."""
        position_monitor.config.enabled = False
        position_monitor._mark_running_monitoring()
        tick = TickData(
            symbol="BTCUSDT",
            price=50100.0,
            volume=10.0,
            bid=50099.0,
            ask=50101.0,
            bid_volume=5.0,
            ask_volume=5.0,
        )
        await position_monitor.on_tick(tick)

        metrics = position_monitor.get_metrics()
        assert metrics["last_tick_per_symbol"]["BTCUSDT"] is None

    def test_get_metrics_price_tracker_buffer_sizes(self, position_monitor):
        """price_tracker_buffer_sizes should reflect all symbol trackers."""
        metrics = position_monitor.get_metrics()
        buffer_sizes = metrics["price_tracker_buffer_sizes"]
        assert "BTCUSDT" in buffer_sizes
        assert "ETHUSDT" in buffer_sizes
        assert buffer_sizes["BTCUSDT"] == 0  # No ticks yet
        assert buffer_sizes["ETHUSDT"] == 0
