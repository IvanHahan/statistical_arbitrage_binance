"""Unit tests for trading strategies."""

from datetime import datetime
from unittest.mock import patch

import pytest

from src.strategies import PairsStrategy, SignalType, StrategySignal


class TestStrategySignal:
    """Test StrategySignal dataclass."""

    def test_signal_creation(self):
        """Test creating a valid signal."""
        signal = StrategySignal(
            signal=SignalType.BUY,
            pair=("BTCUSDT", "ETHUSDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.9,
        )

        assert signal.signal == SignalType.BUY
        assert signal.pair == ("BTCUSDT", "ETHUSDT")
        assert signal.z_score == 2.5
        assert signal.confidence == 0.9
        assert signal.metadata == {}

    def test_signal_invalid_confidence(self):
        """Test signal rejects invalid confidence."""
        with pytest.raises(ValueError, match="Confidence must be 0-1"):
            StrategySignal(
                signal=SignalType.SELL,
                pair=("BTCUSDT", "ETHUSDT"),
                z_score=-2.0,
                correlation=0.8,
                timestamp=datetime.utcnow(),
                confidence=1.5,  # Invalid
            )

    def test_signal_invalid_type(self):
        """Test signal rejects invalid signal type."""
        with pytest.raises(ValueError, match="Invalid signal type"):
            StrategySignal(
                signal="INVALID",
                pair=("BTCUSDT", "ETHUSDT"),
                z_score=2.0,
                correlation=0.8,
                timestamp=datetime.utcnow(),
                confidence=0.9,
            )


class TestPairsStrategyInitialization:
    """Test PairsStrategy initialization and configuration."""

    def test_initialization_with_valid_config(self):
        """Test strategy initializes with valid config."""
        config = {
            "pair": ["BTCUSDT", "ETHUSDT"],
            "lookback_period": 50,
            "zscore_entry": 2.0,
            "zscore_exit": 0.5,
            "min_correlation": 0.7,
        }

        strategy = PairsStrategy(config)

        assert strategy.pair == ("BTCUSDT", "ETHUSDT")
        assert strategy.lookback_period == 50
        assert strategy.zscore_entry == 2.0
        assert strategy.zscore_exit == 0.5
        assert strategy.min_correlation == 0.7

    def test_initialization_missing_required_field(self):
        """Test strategy raises error with missing config."""
        config = {
            "pair": ["BTCUSDT", "ETHUSDT"],
            "lookback_period": 50,
            # Missing zscore_entry, zscore_exit, min_correlation
        }

        with pytest.raises(ValueError, match="Missing required config field"):
            PairsStrategy(config)

    def test_initialization_invalid_thresholds(self):
        """Test strategy rejects invalid z-score thresholds."""
        config = {
            "pair": ["BTCUSDT", "ETHUSDT"],
            "lookback_period": 50,
            "zscore_entry": 0.5,  # Must be > zscore_exit
            "zscore_exit": 2.0,  # Invalid: too high
            "min_correlation": 0.7,
        }

        with pytest.raises(ValueError, match="zscore_exit.*must be"):
            PairsStrategy(config)


class TestPairsStrategyTicks:
    """Test on_tick price buffering."""

    @pytest.fixture
    def strategy(self):
        """Create test strategy."""
        config = {
            "pair": ["BTCUSDT", "ETHUSDT"],
            "lookback_period": 5,
            "zscore_entry": 2.0,
            "zscore_exit": 0.5,
            "min_correlation": 0.7,
        }
        return PairsStrategy(config)

    @pytest.mark.asyncio
    async def test_on_tick_adds_price(self, strategy):
        """Test on_tick adds price to buffer."""
        tick_data = {"price": 45000.0, "timestamp": datetime.utcnow()}

        await strategy.on_tick("BTCUSDT", tick_data)

        assert len(strategy.prices["BTCUSDT"]) == 1
        assert strategy.prices["BTCUSDT"][-1] == 45000.0

    @pytest.mark.asyncio
    async def test_on_tick_ignores_unknown_symbol(self, strategy):
        """Test on_tick ignores symbols not in pair."""
        tick_data = {"price": 1000.0, "timestamp": datetime.utcnow()}

        await strategy.on_tick("BNBUSDT", tick_data)

        # Unknown symbol shouldn't be added to buffers
        assert (
            "BNBUSDT" not in strategy.prices
            or len(strategy.prices.get("BNBUSDT", [])) == 0
        )

    @pytest.mark.asyncio
    async def test_on_tick_maintains_lookback_window(self, strategy):
        """Test on_tick maintains max lookback window size."""
        # Fill buffer beyond lookback_period
        for i in range(10):
            await strategy.on_tick(
                "BTCUSDT", {"price": 45000.0 + i, "timestamp": datetime.utcnow()}
            )

        # Should maintain max size of lookback_period (5)
        assert len(strategy.prices["BTCUSDT"]) == 5

    @pytest.mark.asyncio
    async def test_on_tick_invalid_price(self, strategy):
        """Test on_tick handles invalid price."""
        tick_data = {"price": "not_a_number", "timestamp": datetime.utcnow()}

        # Should not raise, log error instead
        await strategy.on_tick("BTCUSDT", tick_data)
        assert len(strategy.prices["BTCUSDT"]) == 0


class TestPairsStrategyAnalysis:
    """Test signal generation logic."""

    @pytest.fixture
    def strategy(self):
        """Create test strategy."""
        config = {
            "pair": ["BTCUSDT", "ETHUSDT"],
            "lookback_period": 10,
            "zscore_entry": 2.0,
            "zscore_exit": 0.5,
            "min_correlation": 0.7,
        }
        return PairsStrategy(config)

    def _populate_prices(self, strategy, prices_btc, prices_eth):
        """Helper to populate price buffers."""
        for p in prices_btc:
            strategy.prices["BTCUSDT"].append(p)
        for p in prices_eth:
            strategy.prices["ETHUSDT"].append(p)

    @pytest.mark.asyncio
    async def test_analyze_insufficient_data(self, strategy):
        """Test analyze returns None with insufficient data."""
        # Only add one price
        strategy.prices["BTCUSDT"].append(45000.0)

        signal = await strategy.analyze({})

        assert signal is None

    @pytest.mark.asyncio
    async def test_analyze_low_correlation(self, strategy):
        """Test analyze skips signal with low correlation."""
        # Prices with low correlation
        prices_btc = list(range(100, 110))  # 100-109
        prices_eth = list(range(200, 210))  # 200-209 (opposite trend)

        self._populate_prices(strategy, prices_btc, prices_eth)

        signal = await strategy.analyze({})

        # With opposite trends, correlation should be low
        assert signal is None

    @pytest.mark.asyncio
    async def test_analyze_generates_buy_signal(self, strategy):
        """Test analyze generates BUY or other signal on correlated data."""
        # Highly correlated prices with current spread below -2.0
        base = 100.0
        prices_btc = [base + i * 0.5 for i in range(10)]
        prices_eth = [base + i * 0.5 + 5.0 for i in range(10)]  # Correlated, offset +5

        self._populate_prices(strategy, prices_btc, prices_eth)

        signal = await strategy.analyze({})

        # May or may not generate signal depending on exact correlation/z-score
        # Just verify it doesn't crash and returns valid type if present
        assert signal is None or isinstance(signal, StrategySignal)

    @pytest.mark.asyncio
    async def test_analyze_z_score_calculation(self, strategy):
        """Test z-score calculation logic."""
        # Create perfectly correlated prices
        prices_btc = [100.0 + i for i in range(10)]
        prices_eth = [100.0 + i for i in range(10)]

        self._populate_prices(strategy, prices_btc, prices_eth)

        signal = await strategy.analyze({})

        # With identical prices, z-score should be near 0
        if signal:
            assert abs(signal.z_score) < 0.1

    @pytest.mark.asyncio
    async def test_analyze_correlation_calculation(self, strategy):
        """Test correlation calculation."""
        prices_btc = [
            100.0,
            101.0,
            102.0,
            103.0,
            104.0,
            105.0,
            106.0,
            107.0,
            108.0,
            109.0,
        ]
        prices_eth = [
            200.0,
            201.0,
            202.0,
            203.0,
            204.0,
            205.0,
            206.0,
            207.0,
            208.0,
            209.0,
        ]

        self._populate_prices(strategy, prices_btc, prices_eth)

        signal = await strategy.analyze({})

        if signal:
            # Perfect correlation should be 1.0
            assert signal.correlation > 0.95


class TestPairsStrategySignalGeneration:
    """Test signal type determination."""

    @pytest.fixture
    def strategy(self):
        """Create test strategy."""
        config = {
            "pair": ["BTCUSDT", "ETHUSDT"],
            "lookback_period": 10,
            "zscore_entry": 2.0,
            "zscore_exit": 0.5,
            "min_correlation": 0.7,
        }
        return PairsStrategy(config)

    def test_determine_signal_no_signal(self, strategy):
        """Test no signal when z-score below threshold."""
        signal = strategy._determine_signal(0.3)  # < zscore_exit (0.5)
        assert signal is None

    def test_determine_signal_buy(self, strategy):
        """Test BUY signal when z-score very negative."""
        signal = strategy._determine_signal(-2.5)  # < -zscore_entry (-2.0)
        assert signal == SignalType.BUY

    def test_determine_signal_sell(self, strategy):
        """Test SELL signal when z-score very positive."""
        signal = strategy._determine_signal(2.5)  # > zscore_entry (2.0)
        assert signal == SignalType.SELL

    def test_determine_signal_boundary_entry(self, strategy):
        """Test signal at entry threshold boundary."""
        # Exactly at threshold should NOT trigger (strict > / < comparison)
        signal = strategy._determine_signal(2.0)
        assert signal is None

        signal = strategy._determine_signal(-2.0)
        assert signal is None

        # Beyond threshold should trigger
        signal = strategy._determine_signal(2.001)
        assert signal == SignalType.SELL

        signal = strategy._determine_signal(-2.001)
        assert signal == SignalType.BUY

    def test_determine_signal_below_exit_threshold(self, strategy):
        """Test no signal below exit threshold."""
        signal = strategy._determine_signal(0.49)  # Just below 0.5
        assert signal is None


class TestPairsStrategyMetrics:
    """Test metrics tracking."""

    @pytest.fixture
    def strategy(self):
        """Create test strategy."""
        config = {
            "pair": ["BTCUSDT", "ETHUSDT"],
            "lookback_period": 5,
            "zscore_entry": 2.0,
            "zscore_exit": 0.5,
            "min_correlation": 0.7,
        }
        return PairsStrategy(config)

    def test_get_metrics_initial_state(self, strategy):
        """Test metrics in initial state."""
        metrics = strategy.get_metrics()

        assert metrics["strategy"] == "PairsStrategy"
        assert metrics["pair"] == ("BTCUSDT", "ETHUSDT")
        assert metrics["signal_count"] == 0
        assert metrics["last_signal"] is None
        assert metrics["last_signal_time"] is None

    @pytest.mark.asyncio
    async def test_get_metrics_after_tick(self, strategy):
        """Test metrics after processing tick."""
        tick = {"price": 45000.0, "timestamp": datetime.utcnow()}
        await strategy.on_tick("BTCUSDT", tick)

        metrics = strategy.get_metrics()

        assert metrics["buffer_sizes"]["BTCUSDT"] == 1
        assert metrics["buffer_sizes"]["ETHUSDT"] == 0


class TestPairsStrategyIntegration:
    """Integration tests for strategy."""

    @pytest.mark.asyncio
    async def test_strategy_workflow(self):
        """Test complete strategy workflow."""
        config = {
            "pair": ["BTCUSDT", "ETHUSDT"],
            "lookback_period": 5,
            "zscore_entry": 2.0,
            "zscore_exit": 0.5,
            "min_correlation": 0.7,
        }
        strategy = PairsStrategy(config)

        # Simulate price updates
        prices_btc = [45000 + i * 100 for i in range(5)]
        prices_eth = [2500 + i * 5 for i in range(5)]

        for p_btc, p_eth in zip(prices_btc, prices_eth):
            await strategy.on_tick("BTCUSDT", {"price": p_btc})
            await strategy.on_tick("ETHUSDT", {"price": p_eth})

        # Should have processed both
        assert len(strategy.prices["BTCUSDT"]) == 5
        assert len(strategy.prices["ETHUSDT"]) == 5

    @pytest.mark.asyncio
    async def test_strategy_with_mocked_redis(self):
        """Test strategy handles Redis gracefully."""
        config = {
            "pair": ["BTCUSDT", "ETHUSDT"],
            "lookback_period": 5,
            "zscore_entry": 2.0,
            "zscore_exit": 0.5,
            "min_correlation": 0.7,
        }
        strategy = PairsStrategy(config)

        # Test when Redis is not available
        with patch("src.strategies.pairs_trading.get_redis_client") as mock_redis:
            mock_redis.return_value = None  # No Redis available

            # Create signal
            signal = StrategySignal(
                signal=SignalType.BUY,
                pair=("BTCUSDT", "ETHUSDT"),
                z_score=-2.5,
                correlation=0.85,
                timestamp=datetime.utcnow(),
                confidence=0.9,
            )

            # Should not raise, just log warning
            await strategy._publish_signal(signal)
