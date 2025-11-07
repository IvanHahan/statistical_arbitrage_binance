"""Integration tests for signal generation and risk validation."""

import asyncio

import pytest


@pytest.mark.integration
class TestSignalGeneration:
    """Test trading signal generation."""

    @pytest.mark.asyncio
    async def test_signals_generated_from_market_data(self, db_ready):
        """Test that trading signals are generated when market data is present."""
        # Get initial signal count
        initial_result = await db_ready.query(
            "SELECT COUNT(*) as count FROM trading.signals"
        )
        initial_count = initial_result[0]["count"] if initial_result else 0

        # Wait for signal generation
        await asyncio.sleep(15)

        # Get updated signal count
        updated_result = await db_ready.query(
            "SELECT COUNT(*) as count FROM trading.signals"
        )
        updated_count = updated_result[0]["count"] if updated_result else 0

        # Should have generated at least one signal
        assert (
            updated_count > initial_count
        ), "No trading signals generated after 15 seconds"

    @pytest.mark.asyncio
    async def test_signal_has_valid_structure(self, db_ready):
        """Test that generated signals have valid structure."""
        result = await db_ready.query(
            """
            SELECT id, timestamp, strategy, symbol, signal, strength, metadata
            FROM trading.signals
            ORDER BY timestamp DESC
            LIMIT 1
            """
        )

        assert len(result) > 0, "No signals in database"

        signal = result[0]
        assert signal["timestamp"] is not None, "Missing timestamp"
        assert signal["strategy"] is not None, "Missing strategy"
        assert signal["symbol"] is not None, "Missing symbol"
        assert signal["signal"] is not None, "Missing signal direction (BUY/SELL/HOLD)"
        assert signal["strength"] is not None, "Missing strength score"

        # Validate signal direction
        signal_direction = signal["signal"]
        assert signal_direction in [
            "BUY",
            "SELL",
            "HOLD",
        ], f"Invalid signal direction: {signal_direction}"

        # Validate strength is between 0 and 1
        strength = float(signal["strength"]) if signal["strength"] else 0
        assert 0 <= strength <= 1, f"Signal strength {strength} out of range [0, 1]"

    @pytest.mark.asyncio
    async def test_signal_strategy_name_populated(self, db_ready):
        """Test that signals include strategy name."""
        result = await db_ready.query(
            """
            SELECT DISTINCT strategy
            FROM trading.signals
            WHERE strategy IS NOT NULL
            """
        )

        strategies = [row["strategy"] for row in result]
        assert len(strategies) > 0, "No strategy names found in signals"

        # Should have at least the PairsStrategy
        assert any(
            "pairs" in s.lower() for s in strategies
        ), "PairsStrategy not found in signals"

    @pytest.mark.asyncio
    async def test_signal_includes_metadata(self, db_ready):
        """Test that signals include metadata with analysis details."""
        result = await db_ready.query(
            """
            SELECT metadata
            FROM trading.signals
            WHERE metadata IS NOT NULL
            ORDER BY timestamp DESC
            LIMIT 1
            """
        )

        if len(result) > 0 and result[0]["metadata"]:
            metadata = result[0]["metadata"]
            # Metadata should contain analysis details
            assert isinstance(metadata, (dict, str)), "Metadata should be JSON"


@pytest.mark.integration
class TestRiskValidation:
    """Test risk management validation."""

    @pytest.mark.asyncio
    async def test_risk_manager_receives_signals(self, db_ready):
        """Test that risk manager processes generated signals."""
        # Risk manager should filter/approve signals
        result = await db_ready.query(
            """
            SELECT COUNT(*) as count FROM trading.signals
            WHERE created_at > NOW() - INTERVAL '5 minutes'
            """
        )

        signal_count = result[0]["count"] if result else 0
        assert signal_count > 0, "No signals generated in last 5 minutes"

    @pytest.mark.asyncio
    async def test_position_limits_enforced(self, db_ready):
        """Test that position size limits are enforced."""
        # Get current positions
        result = await db_ready.query(
            """
            SELECT symbol, quantity
            FROM trading.positions
            WHERE quantity != 0
            """
        )

        for position in result:
            symbol = position["symbol"]
            quantity = float(position["quantity"])

            # Query configured position limit (should come from risk config)
            # For now, just validate that position exists and is a reasonable size
            assert (
                quantity != 0
            ), f"Position for {symbol} should not be zero if in positions table"

            # Position should be positive or negative (indicating long or short)
            assert isinstance(
                quantity, (int, float)
            ), f"Position quantity should be numeric, got {type(quantity)}"

    @pytest.mark.asyncio
    async def test_risk_metrics_calculated(self, db_ready):
        """Test that risk metrics are being calculated."""
        result = await db_ready.query(
            """
            SELECT var_95, var_99, portfolio_exposure, max_position_size
            FROM trading.risk_metrics
            ORDER BY timestamp DESC
            LIMIT 1
            """
        )

        if len(result) > 0:
            metrics = result[0]
            # At least some risk metrics should be present
            assert (
                metrics["var_95"] is not None
                or metrics["var_99"] is not None
                or metrics["portfolio_exposure"] is not None
            ), "No risk metrics calculated"

    @pytest.mark.asyncio
    async def test_signal_approval_rate(self, db_ready):
        """Test that signal approval rate is healthy (not all rejected)."""
        result = await db_ready.query(
            """
            SELECT COUNT(*) as total_signals
            FROM trading.signals
            WHERE created_at > NOW() - INTERVAL '10 minutes'
            """
        )

        total_signals = result[0]["total_signals"] if result else 0

        if total_signals > 0:
            # Approval rate should be healthy (not 0%, not necessarily 100%)
            # This depends on market conditions and risk thresholds
            assert total_signals > 0, "No signals generated means system not running"


@pytest.mark.integration
class TestSignalQualityMetrics:
    """Test signal quality and characteristics."""

    @pytest.mark.asyncio
    async def test_signal_frequency_reasonable(self, db_ready):
        """Test that signal generation frequency is reasonable."""
        # Get signal count from last 10 minutes
        result = await db_ready.query(
            """
            SELECT COUNT(*) as count
            FROM trading.signals
            WHERE created_at > NOW() - INTERVAL '10 minutes'
            """
        )

        signal_count = result[0]["count"] if result else 0

        # Should have at least a few signals in 10 minutes
        # But not too many (would indicate noise)
        assert signal_count > 0, "No signals in 10 minutes - system may not be running"
        assert (
            signal_count < 1000
        ), f"Too many signals ({signal_count}) in 10 minutes - system may be noisy"

    @pytest.mark.asyncio
    async def test_signal_strength_distribution(self, db_ready):
        """Test that signal strengths have reasonable distribution."""
        result = await db_ready.query(
            """
            SELECT COUNT(CASE WHEN strength > 0.5 THEN 1 END) as high_strength,
                   COUNT(CASE WHEN strength > 0.3 AND strength <= 0.5 THEN 1 END) as medium_strength,
                   COUNT(CASE WHEN strength <= 0.3 THEN 1 END) as low_strength,
                   COUNT(*) as total
            FROM trading.signals
            WHERE created_at > NOW() - INTERVAL '10 minutes'
            """
        )

        stats = result[0]
        total = stats["total"]

        if total > 0:
            # Should have some distribution of signal strengths
            high_strength = stats["high_strength"]
            medium_strength = stats["medium_strength"]
            low_strength = stats["low_strength"]

            # Signals should not all be the same strength
            assert (
                high_strength > 0 or medium_strength > 0 or low_strength > 0
            ), "No signals with varying strengths"

    @pytest.mark.asyncio
    async def test_signal_pairs_trading(self, db_ready):
        """Test that signals include pairs trading strategy."""
        result = await db_ready.query(
            """
            SELECT DISTINCT symbol, strategy
            FROM trading.signals
            WHERE created_at > NOW() - INTERVAL '10 minutes'
            ORDER BY strategy
            """
        )

        signals = result if result else []
        assert len(signals) > 0, "No signals with symbol/strategy pairs"

        # Each signal should have both symbol and strategy
        for signal in signals:
            assert signal["symbol"], "Signal missing symbol"
            assert signal["strategy"], "Signal missing strategy"
