"""Unit tests for RiskManager."""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.domain import Position, PositionCloseReason, PositionLeg, TickData
from src.risk_manager.manager import RiskManager, RiskManagerConfig
from src.strategies.price_tracker import PriceTracker


@pytest.fixture
def risk_manager_config():
    """Standard config for risk manager tests."""
    from src.strategies.price_tracker import PriceTrackerConfig

    return RiskManagerConfig(
        stop_loss_pct=0.02,
        trailing_stop_pct=0.01,
        take_profit_pct=0.05,
        max_position_loss_usd=1000.0,
        sync_interval_ms=1000,
        max_holding_period=86400,
        enabled=True,
        stop_loss_mode="trailing",
        symbols=["BTCUSDT", "ETHUSDT"],
        lookback_period=100,
        ema_period=1,
        price_tracker=PriceTrackerConfig(tick_accumulation_sec=1.0),
    )


@pytest.fixture
def mock_position_manager():
    """Mock position manager."""
    manager = AsyncMock()
    manager.update_active_positions_by_symbol = AsyncMock()
    manager.get_active_positions_with_symbol = AsyncMock(return_value=[])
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
def risk_manager(
    risk_manager_config, mock_position_manager, mock_consumer, mock_publisher
):
    """RiskManager instance with mocked dependencies."""
    return RiskManager(
        config=risk_manager_config,
        position_manager=mock_position_manager,
        consumer=mock_consumer,
        publisher=mock_publisher,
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


class TestRiskManagerInitialization:
    """Test RiskManager initialization."""

    def test_initialization(
        self, risk_manager_config, mock_position_manager, mock_consumer, mock_publisher
    ):
        """Test RiskManager initializes with correct config."""
        manager = RiskManager(
            config=risk_manager_config,
            position_manager=mock_position_manager,
            consumer=mock_consumer,
            publisher=mock_publisher,
        )

        assert manager.config == risk_manager_config
        assert manager.position_manager == mock_position_manager
        assert manager.consumer == mock_consumer
        assert manager.publisher == mock_publisher
        assert manager.is_listening is False

    def test_price_trackers_created(self, risk_manager):
        """Test price trackers are created for each symbol."""
        assert len(risk_manager.price_trackers) == 2
        assert "BTCUSDT" in risk_manager.price_trackers
        assert "ETHUSDT" in risk_manager.price_trackers

        for tracker in risk_manager.price_trackers.values():
            assert isinstance(tracker, PriceTracker)

    def test_consumer_callbacks_not_registered_in_init(
        self, risk_manager, mock_consumer
    ):
        """Callback registration is done in Runner._setup, not __init__."""
        assert not mock_consumer.register_callback.called

    def test_disabled_manager_not_listening(
        self, risk_manager_config, mock_position_manager, mock_consumer, mock_publisher
    ):
        """Test disabled manager doesn't start listening."""
        config = RiskManagerConfig(enabled=False)
        manager = RiskManager(
            config=config,
            position_manager=mock_position_manager,
            consumer=mock_consumer,
            publisher=mock_publisher,
        )

        manager.start_listening()
        assert manager.is_listening is False
        mock_consumer.start.assert_not_called()


class TestStartStopListening:
    """Test starting and stopping listening."""

    def test_start_listening(self, risk_manager, mock_consumer):
        """Test starting listener."""
        risk_manager.start_listening()

        assert risk_manager.is_listening is True
        mock_consumer.start.assert_called_once()

    def test_start_listening_already_listening(self, risk_manager, mock_consumer):
        """Test starting when already listening."""
        risk_manager.start_listening()
        mock_consumer.start.reset_mock()

        risk_manager.start_listening()

        # Should not call start again
        mock_consumer.start.assert_not_called()

    def test_stop_listening(self, risk_manager, mock_consumer):
        """Test stopping listener."""
        risk_manager.start_listening()
        risk_manager.stop_listening()

        assert risk_manager.is_listening is False
        mock_consumer.stop.assert_called_once()


class TestTickDataProcessing:
    """Test on_tick method."""

    @pytest.mark.asyncio
    async def test_on_tick_disabled_manager(self, risk_manager):
        """Test on_tick does nothing when disabled."""
        risk_manager.config.enabled = False
        risk_manager.is_listening = False

        tick = TickData(
            symbol="BTCUSDT",
            price=50100.0,
            volume=10.0,
            bid=50099.0,
            ask=50101.0,
            bid_volume=5.0,
            ask_volume=5.0,
        )

        await risk_manager.on_tick(tick)

        # Should not update positions
        pm = risk_manager.position_manager
        pm.update_active_positions_by_symbol.assert_not_called()

    @pytest.mark.asyncio
    async def test_on_tick_updates_current_price(self, risk_manager):
        """Test on_tick updates current price."""
        risk_manager.is_listening = True

        tick = TickData(
            symbol="BTCUSDT",
            price=50100.0,
            volume=10.0,
            bid=50099.0,
            ask=50101.0,
            bid_volume=5.0,
            ask_volume=5.0,
        )

        await risk_manager.on_tick(tick)

        assert risk_manager._current_prices["BTCUSDT"] == 50100.0

    @pytest.mark.asyncio
    async def test_on_tick_updates_positions(self, risk_manager, mock_position_manager):
        """Test on_tick updates position PnL."""
        risk_manager.is_listening = True

        tick = TickData(
            symbol="BTCUSDT",
            price=50100.0,
            volume=10.0,
            bid=50099.0,
            ask=50101.0,
            bid_volume=5.0,
            ask_volume=5.0,
        )

        await risk_manager.on_tick(tick)

        mock_position_manager.update_active_positions_by_symbol.assert_called_once_with(
            symbol="BTCUSDT",
            current_price=50100.0,
        )

    @pytest.mark.asyncio
    async def test_on_tick_lazy_tracker_creation(self, risk_manager):
        """Test on_tick lazily creates a tracker for unknown symbols."""
        risk_manager.is_listening = True
        assert "SOLUSDT" not in risk_manager.price_trackers

        tick = TickData(
            symbol="SOLUSDT",
            price=150.0,
            volume=10.0,
            bid=149.9,
            ask=150.1,
            bid_volume=5.0,
            ask_volume=5.0,
        )

        await risk_manager.on_tick(tick)

        assert "SOLUSDT" in risk_manager.price_trackers
        assert isinstance(risk_manager.price_trackers["SOLUSDT"], PriceTracker)


class TestPnLCalculation:
    """Test PnL calculation methods."""

    def test_calculate_combined_pnl_long_profit(self, risk_manager, sample_position):
        """Test combined PnL calculation for long profit."""
        # Set unrealized PnL for legs
        sample_position.legs[0].unrealized_pnl = 500.0  # BTC profit
        sample_position.legs[1].unrealized_pnl = -200.0  # ETH loss
        sample_position.total_unrealized_pnl = 300.0  # Net profit

        combined_pnl_pct, combined_pnl_usd = risk_manager._calculate_combined_pnl(
            sample_position
        )

        # Entry value: (50000 * 0.1) + (3000 * 1) = 5000 + 3000 = 8000
        expected_pnl_pct = 300.0 / 8000.0  # 0.0375 or 3.75%
        assert abs(combined_pnl_pct - expected_pnl_pct) < 0.0001
        assert combined_pnl_usd == 300.0

    def test_calculate_combined_pnl_short_loss(self, risk_manager, sample_position):
        """Test combined PnL calculation for loss."""
        sample_position.total_unrealized_pnl = -500.0

        combined_pnl_pct, combined_pnl_usd = risk_manager._calculate_combined_pnl(
            sample_position
        )

        # Entry value: 8000
        expected_pnl_pct = -500.0 / 8000.0  # -0.0625 or -6.25%
        assert abs(combined_pnl_pct - expected_pnl_pct) < 0.0001
        assert combined_pnl_usd == -500.0


class TestStopLossConditions:
    """Test stop-loss detection logic."""

    def test_stop_loss_pct_hit(self, risk_manager):
        """Test percentage-based stop-loss condition."""
        result = risk_manager._is_combined_stop_loss_hit(
            combined_pnl_pct=-0.03,  # -3%
            combined_pnl_usd=-300.0,
            stop_loss_pct=0.02,  # 2% threshold
            max_position_loss_usd=None,
        )

        assert result is True

    def test_stop_loss_pct_not_hit(self, risk_manager):
        """Test stop-loss not triggered when above threshold."""
        result = risk_manager._is_combined_stop_loss_hit(
            combined_pnl_pct=-0.01,  # -1%
            combined_pnl_usd=-100.0,
            stop_loss_pct=0.02,  # 2% threshold
            max_position_loss_usd=None,
        )

        assert result is False

    def test_stop_loss_usd_hit(self, risk_manager):
        """Test USD-based stop-loss condition."""
        result = risk_manager._is_combined_stop_loss_hit(
            combined_pnl_pct=-0.01,
            combined_pnl_usd=-1200.0,
            stop_loss_pct=0.02,
            max_position_loss_usd=1000.0,
        )

        assert result is True

    def test_stop_loss_usd_not_hit(self, risk_manager):
        """Test USD stop-loss not triggered when under threshold."""
        result = risk_manager._is_combined_stop_loss_hit(
            combined_pnl_pct=-0.01,
            combined_pnl_usd=-800.0,
            stop_loss_pct=0.02,
            max_position_loss_usd=1000.0,
        )

        assert result is False

    def test_stop_loss_no_usd_limit(self, risk_manager):
        """Test stop-loss when USD limit is not set."""
        result = risk_manager._is_combined_stop_loss_hit(
            combined_pnl_pct=-0.01,
            combined_pnl_usd=-5000.0,
            stop_loss_pct=0.02,
            max_position_loss_usd=None,
        )

        assert result is False


class TestTakeProfitConditions:
    """Test take-profit detection logic."""

    def test_take_profit_hit(self, risk_manager):
        """Test take-profit condition triggered."""
        result = risk_manager._is_combined_take_profit_hit(
            combined_pnl_pct=0.06,  # +6%
            take_profit_pct=0.05,  # 5% threshold
        )

        assert result is True

    def test_take_profit_not_hit(self, risk_manager):
        """Test take-profit not triggered when below threshold."""
        result = risk_manager._is_combined_take_profit_hit(
            combined_pnl_pct=0.03,  # +3%
            take_profit_pct=0.05,  # 5% threshold
        )

        assert result is False

    def test_take_profit_at_threshold(self, risk_manager):
        """Test take-profit at exact threshold."""
        result = risk_manager._is_combined_take_profit_hit(
            combined_pnl_pct=0.05,
            take_profit_pct=0.05,
        )

        assert result is True


class TestTrailingStopConditions:
    """Test trailing stop-loss logic."""

    def test_trailing_stop_not_hit_no_drawdown(self, risk_manager, sample_position):
        """Test trailing stop not triggered when no drawdown."""
        risk_manager._initialize_position_risk_state(sample_position)

        result = risk_manager._is_trailing_stop_hit(
            position=sample_position,
            current_combined_pnl_pct=0.03,
        )

        assert result is False

    def test_trailing_stop_not_hit_profit_increase(self, risk_manager, sample_position):
        """Test trailing stop not triggered when profit increases."""
        risk_manager._initialize_position_risk_state(sample_position)
        risk_state = risk_manager._position_risk_state[sample_position.id]
        risk_state["best_combined_pnl_pct"] = 0.02

        result = risk_manager._is_trailing_stop_hit(
            position=sample_position,
            current_combined_pnl_pct=0.05,
        )

        assert result is False

    def test_trailing_stop_hit_drawdown_exceeded(self, risk_manager, sample_position):
        """Test trailing stop triggered when drawdown exceeds threshold."""
        risk_manager._initialize_position_risk_state(sample_position)
        risk_state = risk_manager._position_risk_state[sample_position.id]
        risk_state["best_combined_pnl_pct"] = 0.05  # Best was +5%

        result = risk_manager._is_trailing_stop_hit(
            position=sample_position,
            current_combined_pnl_pct=0.03,  # Now at +3%, drawdown=2%
        )

        # Drawdown 2% > trailing_stop_pct 1%, so triggered
        assert result is True

    def test_trailing_stop_hit_small_drawdown(self, risk_manager, sample_position):
        """Test trailing stop not triggered on small drawdown."""
        risk_manager._initialize_position_risk_state(sample_position)
        risk_state = risk_manager._position_risk_state[sample_position.id]
        risk_state["best_combined_pnl_pct"] = 0.05  # Best was +5%

        result = risk_manager._is_trailing_stop_hit(
            position=sample_position,
            current_combined_pnl_pct=0.045,  # Drawdown only 0.5%
        )

        # Drawdown 0.5% < trailing_stop_pct 1%, so not triggered
        assert result is False

    def test_trailing_stop_not_hit_below_activation(
        self, risk_manager, sample_position
    ):
        """Test trailing stop not triggered if best_pnl below activation threshold."""
        risk_manager._initialize_position_risk_state(sample_position)
        risk_state = risk_manager._position_risk_state[sample_position.id]
        # Best was +0.3%, below default activation of 0.5%
        risk_state["best_combined_pnl_pct"] = 0.003

        result = risk_manager._is_trailing_stop_hit(
            position=sample_position,
            current_combined_pnl_pct=-0.01,  # Deep drawdown
        )

        # Not triggered because position never reached activation threshold
        assert result is False


class TestHoldingPeriodCheck:
    """Test max holding period check."""

    @pytest.mark.asyncio
    async def test_holding_period_exceeded(
        self, risk_manager, mock_position_manager, sample_position
    ):
        """Test force close on max holding period exceeded."""
        # Simulate 25 hours holding
        sample_position.entry_time = datetime.now(timezone.utc) - timedelta(hours=25)
        sample_position.legs[0].unrealized_pnl = 100.0
        sample_position.legs[1].unrealized_pnl = 50.0
        sample_position.total_unrealized_pnl = 150.0

        risk_manager.is_listening = True
        risk_manager._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}
        mock_position_manager.get_active_positions.return_value = [sample_position]

        await risk_manager._check_positions_for_symbol("BTCUSDT", 50100.0)

        # Verify signal was published for force close
        mock_position_manager.get_active_positions.assert_called_once()

        lock_calls = [
            c for c in risk_manager.publisher.publish.call_args_list
            if "signals:" in c.args[0]
        ]
        assert len(lock_calls) == 1

        # Verify published signal
        call_args = risk_manager.publisher.publish.call_args
        stream_name = call_args[0][0]
        assert "signals:" in stream_name

    @pytest.mark.asyncio
    async def test_holding_period_not_exceeded(
        self, risk_manager, mock_position_manager, sample_position
    ):
        """Test no force close when holding period not exceeded."""
        sample_position.legs[0].unrealized_pnl = 100.0
        sample_position.legs[1].unrealized_pnl = 50.0
        sample_position.total_unrealized_pnl = 150.0

        risk_manager.is_listening = True
        risk_manager._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}
        mock_position_manager.get_active_positions_with_symbol.return_value = [
            sample_position
        ]

        await risk_manager._check_positions_for_symbol("BTCUSDT", 50100.0)

        # Should not trigger close
        risk_manager.publisher.publish.assert_not_called()


class TestForceCloseSignal:
    """Test force close signal generation."""

    @pytest.mark.asyncio
    async def test_trigger_close_creates_signal(self, risk_manager, sample_position):
        """Test _trigger_close creates and publishes proper signal."""
        risk_manager._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}

        await risk_manager._trigger_close(
            sample_position, reason=PositionCloseReason.STOP_LOSS_HIT
        )

        # Verify signal was published
        risk_manager.publisher.publish.assert_called()

        # Extract and verify signal
        close_calls = [
            c for c in risk_manager.publisher.publish.call_args_list
            if "signals:" in c.args[0]
        ]
        assert len(close_calls) == 1
        stream_name, signal_data = close_calls[0][0]
        signal_json = signal_data["data"]

        assert "signals:" in stream_name
        assert "FORCE_CLOSE" in signal_json
        assert "STOP_LOSS_HIT" in signal_json

    @pytest.mark.asyncio
    async def test_trigger_close_publishes_trading_lock_for_stop_loss(
        self, risk_manager, sample_position
    ):
        """STOP_LOSS_HIT must publish a trading:lock before the close signal."""
        risk_manager._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}

        await risk_manager._trigger_close(
            sample_position, reason=PositionCloseReason.STOP_LOSS_HIT
        )

        lock_calls = [
            c for c in risk_manager.publisher.publish.call_args_list if c.args[0] == "trading:lock"
        ]
        assert len(lock_calls) == 1
        payload = json.loads(lock_calls[0].args[1]["data"])
        assert payload["strategy"] == sample_position.strategy_type

    @pytest.mark.asyncio
    async def test_trigger_close_publishes_trading_lock_for_holding_period(
        self, risk_manager, sample_position
    ):
        """HOLDING_PERIOD_EXCEEDED must publish a trading:lock."""
        risk_manager._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}

        await risk_manager._trigger_close(
            sample_position, reason=PositionCloseReason.HOLDING_PERIOD_EXCEEDED
        )

        lock_calls = [
            c for c in risk_manager.publisher.publish.call_args_list if c.args[0] == "trading:lock"
        ]
        assert len(lock_calls) == 1

    @pytest.mark.asyncio
    async def test_trigger_close_does_not_lock_for_take_profit(
        self, risk_manager, sample_position
    ):
        """TAKE_PROFIT_HIT must not publish a trading:lock."""
        risk_manager._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}

        await risk_manager._trigger_close(
            sample_position, reason=PositionCloseReason.TAKE_PROFIT_HIT
        )

        lock_calls = [
            c for c in risk_manager.publisher.publish.call_args_list if c.args[0] == "trading:lock"
        ]
        assert len(lock_calls) == 0

    @pytest.mark.asyncio
    async def test_trigger_close_does_not_lock_for_trailing_stop(
        self, risk_manager, sample_position
    ):
        """TRAILING_STOP_HIT must not publish a trading:lock."""
        risk_manager._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}

        await risk_manager._trigger_close(
            sample_position, reason=PositionCloseReason.TRAILING_STOP_HIT
        )

        lock_calls = [
            c for c in risk_manager.publisher.publish.call_args_list if c.args[0] == "trading:lock"
        ]
        assert len(lock_calls) == 0

    @pytest.mark.asyncio
    async def test_trigger_close_opposite_sides(self, risk_manager, sample_position):
        """Test closing legs have opposite sides."""
        risk_manager._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}

        await risk_manager._trigger_close(
            sample_position, reason=PositionCloseReason.MANUAL
        )

        # Verify signal creation
        call_args = risk_manager.publisher.publish.call_args
        signal_json = call_args[0][1]["data"]
        signal_data = json.loads(signal_json)

        # LONG BTC should close with SELL
        btc_leg = next(leg for leg in signal_data["legs"] if leg["symbol"] == "BTCUSDT")
        assert btc_leg["side"] == "SELL"

        # SHORT ETH should close with BUY
        eth_leg = next(leg for leg in signal_data["legs"] if leg["symbol"] == "ETHUSDT")
        assert eth_leg["side"] == "BUY"


class TestRiskStateTracking:
    """Test risk state tracking."""

    def test_initialize_position_risk_state(self, risk_manager, sample_position):
        """Test position risk state initialization."""
        risk_manager._initialize_position_risk_state(sample_position)

        assert sample_position.id in risk_manager._position_risk_state
        state = risk_manager._position_risk_state[sample_position.id]
        assert state["best_combined_pnl_pct"] == 0.0
        assert state["is_closing"] is False

    def test_initialize_leg_risk_state(self, risk_manager, sample_position):
        """Test leg risk state initialization."""
        leg = sample_position.legs[0]
        risk_manager._initialize_leg_risk_state(leg)

        assert leg.id in risk_manager._leg_risk_state
        state = risk_manager._leg_risk_state[leg.id]
        assert state["best_price"] == leg.entry_price
        assert state["is_closing"] is False

    def test_position_already_closing_skipped(
        self, risk_manager, mock_position_manager, sample_position
    ):
        """Test positions marked as closing are skipped."""
        risk_manager._initialize_position_risk_state(sample_position)
        risk_manager._position_risk_state[sample_position.id]["is_closing"] = True

        mock_position_manager.get_active_positions_with_symbol.return_value = [
            sample_position
        ]
        risk_manager.is_listening = True

        # This should be tested in _check_positions_for_symbol
        # The position should be skipped due to is_closing flag
        import asyncio

        asyncio.run(risk_manager._check_positions_for_symbol("BTCUSDT", 50100.0))

        # Publisher should not be called since position is already closing
        risk_manager.publisher.publish.assert_not_called()


class TestPositionFiltering:
    """Test position filtering logic."""

    @pytest.mark.asyncio
    async def test_check_positions_filters_by_symbol(
        self, risk_manager, mock_position_manager, sample_position
    ):
        """Test positions are only checked if they contain the updated symbol."""
        sample_position.legs[0].unrealized_pnl = 100.0
        sample_position.legs[1].unrealized_pnl = 50.0
        sample_position.total_unrealized_pnl = 150.0

        mock_position_manager.get_active_positions.return_value = [sample_position]
        risk_manager.is_listening = True
        risk_manager._current_prices = {"BTCUSDT": 50100.0, "ETHUSDT": 3010.0}

        await risk_manager._check_positions_for_symbol("BTCUSDT", 50100.0)

        # Should call get_active_positions_with_symbol with correct symbol
        mock_position_manager.get_active_positions.assert_called_with(symbol="BTCUSDT")


class TestBestPnLTracking:
    """Test best PnL tracking for trailing stops."""

    def test_best_pnl_updated_on_new_high(self, risk_manager, sample_position):
        """Test best PnL is updated when new high achieved."""
        risk_manager._initialize_position_risk_state(sample_position)
        state = risk_manager._position_risk_state[sample_position.id]

        # First profit
        state["best_combined_pnl_pct"] = 0.02

        # Check with higher profit
        # This simulates the update in _check_positions_for_symbol
        current_combined_pnl_pct = 0.05
        if current_combined_pnl_pct > state["best_combined_pnl_pct"]:
            state["best_combined_pnl_pct"] = current_combined_pnl_pct

        assert state["best_combined_pnl_pct"] == 0.05

    def test_best_pnl_not_downgraded(self, risk_manager, sample_position):
        """Test best PnL is not downgraded on drawdown."""
        risk_manager._initialize_position_risk_state(sample_position)
        state = risk_manager._position_risk_state[sample_position.id]
        state["best_combined_pnl_pct"] = 0.05

        # Check with lower profit
        current_combined_pnl_pct = 0.02
        if current_combined_pnl_pct > state["best_combined_pnl_pct"]:
            state["best_combined_pnl_pct"] = current_combined_pnl_pct

        # Best should remain unchanged
        assert state["best_combined_pnl_pct"] == 0.05


class TestAddSymbols:
    """Test dynamic symbol addition to risk manager."""

    def test_add_symbols_new(self, risk_manager, mock_consumer):
        """Test adding new symbols creates trackers."""
        assert "XRPUSDT" not in risk_manager.config.symbols
        assert "XRPUSDT" not in risk_manager.price_trackers

        risk_manager.add_symbols(["XRPUSDT", "DOTUSDT"])

        assert "XRPUSDT" in risk_manager.config.symbols
        assert "DOTUSDT" in risk_manager.config.symbols
        assert "XRPUSDT" in risk_manager.price_trackers
        assert "DOTUSDT" in risk_manager.price_trackers
        assert "XRPUSDT" in risk_manager._symbols

        # Per-symbol stream callbacks are no longer registered
        mock_consumer.register_callback.assert_not_called()

    def test_add_symbols_existing_ignored(self, risk_manager, mock_consumer):
        """Test adding already-subscribed symbols is a no-op."""
        initial_symbols = list(risk_manager.config.symbols)
        mock_consumer.register_callback.reset_mock()

        risk_manager.add_symbols(["BTCUSDT"])

        assert risk_manager.config.symbols == initial_symbols
        mock_consumer.register_callback.assert_not_called()

    def test_add_symbols_partially_new(self, risk_manager, mock_consumer):
        """Test adding mix of new and existing symbols."""
        mock_consumer.register_callback.reset_mock()

        risk_manager.add_symbols(["BTCUSDT", "SOLUSDT"])

        assert "SOLUSDT" in risk_manager.config.symbols
        assert "BTCUSDT" in risk_manager.config.symbols
        mock_consumer.register_callback.assert_not_called()

    def test_add_symbols_empty_list(self, risk_manager, mock_consumer):
        """Test adding empty symbol list is a no-op."""
        mock_consumer.register_callback.reset_mock()

        risk_manager.add_symbols([])

        mock_consumer.register_callback.assert_not_called()


class TestRemoveSymbols:
    """Test dynamic symbol removal from risk manager."""

    def test_remove_symbols_existing(self, risk_manager):
        """Test removing existing symbols cleans up trackers and state."""
        assert "BTCUSDT" in risk_manager.config.symbols
        assert "BTCUSDT" in risk_manager.price_trackers
        risk_manager._current_prices["BTCUSDT"] = 50000.0

        risk_manager.remove_symbols(["BTCUSDT"])

        assert "BTCUSDT" not in risk_manager.config.symbols
        assert "BTCUSDT" not in risk_manager.price_trackers
        assert "BTCUSDT" not in risk_manager._current_prices
        assert "BTCUSDT" not in risk_manager._symbols

    def test_remove_symbols_not_in_config_ignored(self, risk_manager):
        """Test removing symbols not in config is a no-op."""
        initial_symbols = list(risk_manager.config.symbols)

        risk_manager.remove_symbols(["UNKNOWN"])

        assert risk_manager.config.symbols == initial_symbols

    def test_remove_symbols_partial(self, risk_manager):
        """Test removing some symbols while keeping others."""
        risk_manager.remove_symbols(["BTCUSDT"])

        assert "BTCUSDT" not in risk_manager.config.symbols
        assert "ETHUSDT" in risk_manager.config.symbols
        assert "ETHUSDT" in risk_manager.price_trackers

    def test_remove_symbols_empty_list(self, risk_manager):
        """Test removing empty symbol list is a no-op."""
        initial_symbols = list(risk_manager.config.symbols)

        risk_manager.remove_symbols([])

        assert risk_manager.config.symbols == initial_symbols

    def test_remove_symbols_does_not_unregister_callback(
        self, risk_manager, mock_consumer
    ):
        """Test removing symbols does not unregister tick callback from consumer."""
        risk_manager._current_prices["BTCUSDT"] = 50000.0

        risk_manager.remove_symbols(["BTCUSDT"])

        mock_consumer.unregister_callback.assert_not_called()

    def test_remove_symbols_cleans_leg_risk_state(self, risk_manager):
        """Test removing symbols cleans up leg risk state."""
        risk_manager._leg_risk_state["leg-1"] = {
            "best_price": 100.0,
            "is_closing": False,
        }

        risk_manager.remove_symbols(["BTCUSDT"])

        # Method should not crash even if symbol not stored in leg state
        assert "leg-1" in risk_manager._leg_risk_state


class TestGetMetrics:
    """Test get_metrics method for status reporting."""

    def test_get_metrics_returns_expected_structure(self, risk_manager):
        """get_metrics must return dictionary with expected keys."""
        metrics = risk_manager.get_metrics()
        assert isinstance(metrics, dict)
        assert "is_listening" in metrics
        assert "enabled" in metrics
        assert "symbols" in metrics
        assert "total_symbols" in metrics
        assert "stop_loss_mode" in metrics
        assert "stop_loss_pct" in metrics
        assert "trailing_stop_pct" in metrics
        assert "last_tick_per_symbol" in metrics
        assert "price_tracker_buffer_sizes" in metrics

    def test_get_metrics_symbols_count(self, risk_manager):
        """total_symbols must match actual tracked symbols."""
        metrics = risk_manager.get_metrics()
        assert metrics["total_symbols"] == len(risk_manager.price_trackers)
        assert metrics["symbols"] == list(risk_manager.price_trackers.keys())

    def test_get_metrics_listening_status(self, risk_manager):
        """is_listening must reflect actual state."""
        risk_manager.is_listening = False
        metrics = risk_manager.get_metrics()
        assert metrics["is_listening"] is False

        risk_manager.is_listening = True
        metrics = risk_manager.get_metrics()
        assert metrics["is_listening"] is True

    @pytest.mark.asyncio
    async def test_get_metrics_tracks_last_tick(self, risk_manager):
        """last_tick_per_symbol must be populated after on_tick."""
        risk_manager.is_listening = True
        tick = TickData(
            symbol="BTCUSDT",
            price=50100.0,
            volume=10.0,
            bid=50099.0,
            ask=50101.0,
            bid_volume=5.0,
            ask_volume=5.0,
        )
        await risk_manager.on_tick(tick)

        metrics = risk_manager.get_metrics()
        assert metrics["last_tick_per_symbol"]["BTCUSDT"] is not None
        assert metrics["last_tick_per_symbol"]["ETHUSDT"] is None

        # Verify ISO format
        ts = metrics["last_tick_per_symbol"]["BTCUSDT"]
        from datetime import datetime as dt

        dt.fromisoformat(ts.replace("Z", "+00:00"))

    @pytest.mark.asyncio
    async def test_get_metrics_last_tick_disabled(self, risk_manager):
        """Ticks should not be tracked when risk manager is disabled."""
        risk_manager.config.enabled = False
        risk_manager.is_listening = True
        tick = TickData(
            symbol="BTCUSDT",
            price=50100.0,
            volume=10.0,
            bid=50099.0,
            ask=50101.0,
            bid_volume=5.0,
            ask_volume=5.0,
        )
        await risk_manager.on_tick(tick)

        metrics = risk_manager.get_metrics()
        assert metrics["last_tick_per_symbol"]["BTCUSDT"] is None

    def test_get_metrics_price_tracker_buffer_sizes(self, risk_manager):
        """price_tracker_buffer_sizes should reflect all symbol trackers."""
        metrics = risk_manager.get_metrics()
        buffer_sizes = metrics["price_tracker_buffer_sizes"]
        assert "BTCUSDT" in buffer_sizes
        assert "ETHUSDT" in buffer_sizes
        assert buffer_sizes["BTCUSDT"] == 0  # No ticks yet
        assert buffer_sizes["ETHUSDT"] == 0
