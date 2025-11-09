"""Test suite for time-based exit logic in PairsStrategy.

Tests verify that PAIR_EXIT signals are generated when:
1. An active pair exceeds max_holding_period
2. Time-based exit takes priority over mean reversion exit
3. Edge cases: exactly at threshold, just before/after
"""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from src.data.operations import ActivePairsCRUD
from src.strategies.pairs_trading import PairsStrategy, SignalType


@pytest.fixture
def strategy_config():
    """Standard configuration for PairsStrategy with 1-hour max holding period."""
    return {
        "pair": ["BTCUSDT", "ETHUSDT"],
        "lookback_period": 20,
        "zscore_entry": 2.0,
        "zscore_exit": 0.5,
        "min_correlation": 0.7,
        "max_holding_period": 3600,  # 1 hour in seconds
    }


@pytest.fixture
def strategy(strategy_config):
    """Create PairsStrategy instance."""
    return PairsStrategy(strategy_config)


class TestTimeBasedExit:
    """Test time-based exit signal generation."""

    @pytest.mark.asyncio
    async def test_time_based_exit_when_period_exceeded(self, strategy):
        """Test PAIR_EXIT signal generated when holding period exceeded."""
        # Setup: Active pair that opened 2 hours ago
        entry_time = datetime.utcnow() - timedelta(hours=2)

        with (
            patch.object(
                ActivePairsCRUD,
                "check_active_pair_exists",
                return_value=True,
            ),
            patch.object(
                ActivePairsCRUD,
                "get_active_pair_by_symbols",
                return_value={
                    "pair_id": "test-pair-1",
                    "entry_time": entry_time,
                    "symbol1": "BTCUSDT",
                    "symbol2": "ETHUSDT",
                    "beta": 1.5,
                },
            ),
        ):
            # Check active pair (should set entry_time)
            has_active, entry_time_result, existing_beta = (
                await strategy._check_active_pair()
            )
            assert has_active is True
            assert entry_time_result is not None

            # Determine signal with small z-score (wouldn't normally trigger exit)
            result = await strategy._determine_signal(
                z_score=1.0,  # Below entry threshold, above exit threshold
                has_active_pair=True,
                entry_time=entry_time_result,
            )
            signal_type, leg1, leg2 = result[:3]
            # Unpack - could be 3 or 4-tuple
            signal_type, leg1, leg2 = result[:3]

            # Should generate PAIR_EXIT due to time
            assert signal_type == SignalType.PAIR_EXIT
            assert leg1 is not None
            assert leg2 is not None

    @pytest.mark.asyncio
    async def test_no_exit_when_within_holding_period(self, strategy):
        """Test no PAIR_EXIT when holding period not exceeded."""
        # Setup: Active pair that opened 30 minutes ago (within 1-hour limit)
        entry_time = datetime.utcnow() - timedelta(minutes=30)

        with (
            patch.object(
                ActivePairsCRUD,
                "check_active_pair_exists",
                return_value=True,
            ),
            patch.object(
                ActivePairsCRUD,
                "get_active_pair_by_symbols",
                return_value={
                    "pair_id": "test-pair-1",
                    "entry_time": entry_time,
                    "symbol1": "BTCUSDT",
                    "symbol2": "ETHUSDT",
                    "beta": 1.5,
                },
            ),
        ):
            has_active, entry_time_result, existing_beta = (
                await strategy._check_active_pair()
            )

            # Determine signal with z-score that wouldn't trigger any exit
            result = await strategy._determine_signal(
                z_score=1.0,  # Not at exit threshold
                has_active_pair=True,
                entry_time=entry_time_result,
            )
            signal_type, leg1, leg2 = result[:3]

            # Should NOT generate PAIR_EXIT
            assert signal_type is None
            assert leg1 is None
            assert leg2 is None

    @pytest.mark.asyncio
    async def test_time_exit_takes_priority_over_mean_reversion(self, strategy):
        """Test time-based exit triggers even when mean reversion also satisfied."""
        # Setup: Active pair that opened 2 hours ago
        entry_time = datetime.utcnow() - timedelta(hours=2)

        with (
            patch.object(
                ActivePairsCRUD,
                "check_active_pair_exists",
                return_value=True,
            ),
            patch.object(
                ActivePairsCRUD,
                "get_active_pair_by_symbols",
                return_value={
                    "pair_id": "test-pair-1",
                    "entry_time": entry_time,
                    "symbol1": "BTCUSDT",
                    "symbol2": "ETHUSDT",
                    "beta": 1.5,
                },
            ),
        ):
            has_active, entry_time_result, beta = await strategy._check_active_pair()

            # Both conditions satisfied: time exceeded AND z-score at exit threshold
            result = await strategy._determine_signal(
                z_score=0.3,  # Below exit threshold (0.5)
                has_active_pair=True,
                entry_time=entry_time_result,
            )
            signal_type, leg1, leg2 = result[:3]

            # Should generate PAIR_EXIT (time-based triggers first)
            assert signal_type == SignalType.PAIR_EXIT

    @pytest.mark.asyncio
    async def test_exactly_at_threshold(self, strategy):
        """Test behavior when holding period exactly equals max_holding_period."""
        # Setup: Active pair that opened exactly 1 hour ago
        entry_time = datetime.utcnow() - timedelta(seconds=3600)

        with (
            patch.object(
                ActivePairsCRUD,
                "check_active_pair_exists",
                return_value=True,
            ),
            patch.object(
                ActivePairsCRUD,
                "get_active_pair_by_symbols",
                return_value={
                    "pair_id": "test-pair-1",
                    "entry_time": entry_time,
                    "symbol1": "BTCUSDT",
                    "symbol2": "ETHUSDT",
                    "beta": 1.5,
                },
            ),
        ):
            has_active, entry_time_result, beta = await strategy._check_active_pair()

            # At exactly the threshold, should trigger (> not >=)
            result = await strategy._determine_signal(
                z_score=1.0,
                has_active_pair=True,
                entry_time=entry_time_result,
            )
            signal_type, leg1, leg2 = result[:3]

            # Should generate PAIR_EXIT at exactly the threshold
            assert signal_type == SignalType.PAIR_EXIT

    @pytest.mark.asyncio
    async def test_just_before_threshold(self, strategy):
        """Test no exit when holding period just before max_holding_period."""
        # Setup: Active pair opened 59 minutes ago (just under 1 hour)
        entry_time = datetime.utcnow() - timedelta(minutes=59)

        with (
            patch.object(
                ActivePairsCRUD,
                "check_active_pair_exists",
                return_value=True,
            ),
            patch.object(
                ActivePairsCRUD,
                "get_active_pair_by_symbols",
                return_value={
                    "pair_id": "test-pair-1",
                    "entry_time": entry_time,
                    "symbol1": "BTCUSDT",
                    "symbol2": "ETHUSDT",
                    "beta": 1.5,
                },
            ),
        ):
            has_active, entry_time_result, beta = await strategy._check_active_pair()

            result = await strategy._determine_signal(
                z_score=1.0,
                has_active_pair=True,
                entry_time=entry_time_result,
            )
            signal_type, leg1, leg2 = result[:3]

            # Should NOT generate PAIR_EXIT yet
            assert signal_type is None

    @pytest.mark.asyncio
    async def test_no_time_exit_without_active_pair(self, strategy):
        """Test time-based exit doesn't trigger when no active pair exists."""
        # No active pair
        with patch.object(
            ActivePairsCRUD,
            "check_active_pair_exists",
            return_value=False,
        ):
            has_active, entry_time_result, beta = await strategy._check_active_pair()

            # Should not generate any signal (no active pair)
            result = await strategy._determine_signal(
                z_score=1.0,
                has_active_pair=False,
                entry_time=None,
            )
            signal_type, leg1, leg2 = result[:3]

            assert signal_type is None

    @pytest.mark.asyncio
    async def test_time_exit_with_no_entry_time(self, strategy):
        """Test graceful handling when entry_time is None despite active pair."""
        # Edge case: active pair exists but entry_time is None
        with patch.object(
            ActivePairsCRUD,
            "check_active_pair_exists",
            return_value=True,
        ):
            # Determine signal with None entry_time
            result = await strategy._determine_signal(
                z_score=1.0,
                has_active_pair=True,
                entry_time=None,  # Missing entry_time
            )
            signal_type, leg1, leg2 = result[:3]

            # Should not crash, just skip time-based check
            # Might trigger mean reversion or no signal
            assert signal_type in [None, SignalType.PAIR_EXIT]

    @pytest.mark.asyncio
    async def test_config_with_custom_max_holding_period(self):
        """Test strategy respects custom max_holding_period from config."""
        # Create strategy with 10-minute max holding period
        custom_config = {
            "pair": ["BTCUSDT", "ETHUSDT"],
            "lookback_period": 20,
            "zscore_entry": 2.0,
            "zscore_exit": 0.5,
            "min_correlation": 0.7,
            "max_holding_period": 600,  # 10 minutes
        }
        custom_strategy = PairsStrategy(custom_config)

        # Active pair opened 15 minutes ago
        entry_time = datetime.utcnow() - timedelta(minutes=15)

        with (
            patch.object(
                ActivePairsCRUD,
                "check_active_pair_exists",
                return_value=True,
            ),
            patch.object(
                ActivePairsCRUD,
                "get_active_pair_by_symbols",
                return_value={
                    "pair_id": "test-pair-1",
                    "entry_time": entry_time,
                    "symbol1": "BTCUSDT",
                    "symbol2": "ETHUSDT",
                    "beta": 1.5,
                },
            ),
        ):
            has_active, entry_time_result, existing_beta = (
                await custom_strategy._check_active_pair()
            )

            result = await custom_strategy._determine_signal(
                z_score=1.0,
                has_active_pair=True,
                entry_time=entry_time_result,
            )
            signal_type, leg1, leg2 = result[:3]

            # Should trigger exit (15 min > 10 min)
            assert signal_type == SignalType.PAIR_EXIT


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
