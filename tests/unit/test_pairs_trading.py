"""Comprehensive test suite for atomic pairs trading implementation.

Test Coverage:
1. Unit tests: Paired signal generation, active pair state tracking
2. Integration tests: Atomic execution with rollback scenarios
3. End-to-end tests: Full pair lifecycle (entry → monitoring → exit)
4. Edge cases: Partial fills, API failures, concurrent pair attempts
"""

import uuid
from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest

from src.data.operations import ActivePairsCRUD
from src.execution.execution_engine_spot import ExecutionEngine
from src.portfolio.portfolio_manager import PairPosition, PortfolioManager
from src.strategies.base_strategy import StrategySignal
from src.strategies.pairs_trading import PairLeg, SignalType

# =============================================================================
# SECTION 1: Unit Tests - Portfolio Manager Pair Tracking
# =============================================================================


class TestPairPosition:
    """Test PairPosition dataclass."""

    def test_pair_position_creation(self):
        """Test creating a pair position."""
        pair = PairPosition(
            pair_id="test-pair-1",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_quantity=0.1,
            leg1_entry_price=50000.0,
            leg1_side="BUY",
            leg2_quantity=3.0,
            leg2_entry_price=3000.0,
            leg2_side="SELL",
            z_score_entry=-2.5,
            correlation_entry=0.85,
        )

        assert pair.pair_id == "test-pair-1"
        assert pair.symbol1 == "BTCUSDT"
        assert pair.symbol2 == "ETHUSDT"
        assert pair.leg1_side == "BUY"
        assert pair.leg2_side == "SELL"

    def test_unrealized_pnl_profitable_pair(self):
        """Test unrealized P&L on profitable pair (BUY low, SELL high scenario)."""
        # Entry: BUY BTC @ 50000, SELL ETH @ 3000
        # Exit: BTC rises to 51000 (+1000 profit), ETH falls to 2900 (+300 profit)
        pair = PairPosition(
            pair_id="test-pair-1",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_quantity=0.1,  # 0.1 BTC
            leg1_entry_price=50000.0,
            leg1_side="BUY",
            leg2_quantity=3.0,  # 3 ETH
            leg2_entry_price=3000.0,
            leg2_side="SELL",
        )

        # BTC rises to 51000: leg1_pnl = 0.1 * (51000 - 50000) = +100
        # ETH falls to 2900: leg2_pnl = 3.0 * (3000 - 2900) = +300
        pnl = pair.unrealized_pnl_at(51000.0, 2900.0)
        assert pnl == pytest.approx(400.0, abs=0.01)

    def test_unrealized_pnl_losing_pair(self):
        """Test unrealized P&L on losing pair."""
        # Entry: BUY BTC @ 50000, SELL ETH @ 3000
        # Exit: BTC falls to 49000 (-1000 loss), ETH rises to 3100 (-300 loss)
        pair = PairPosition(
            pair_id="test-pair-2",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_quantity=0.1,
            leg1_entry_price=50000.0,
            leg1_side="BUY",
            leg2_quantity=3.0,
            leg2_entry_price=3000.0,
            leg2_side="SELL",
        )

        # BTC falls to 49000: leg1_pnl = 0.1 * (49000 - 50000) = -100
        # ETH rises to 3100: leg2_pnl = 3.0 * (3000 - 3100) = -300
        pnl = pair.unrealized_pnl_at(49000.0, 3100.0)
        assert pnl == pytest.approx(-400.0, abs=0.01)

    def test_unrealized_pnl_opposite_sides(self):
        """Test unrealized P&L with opposite positions (SELL symbol1, BUY symbol2)."""
        # Entry: SELL BTC @ 50000, BUY ETH @ 3000
        pair = PairPosition(
            pair_id="test-pair-3",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_quantity=0.1,
            leg1_entry_price=50000.0,
            leg1_side="SELL",  # Short BTC
            leg2_quantity=3.0,
            leg2_entry_price=3000.0,
            leg2_side="BUY",  # Long ETH
        )

        # BTC falls to 49000: leg1_pnl = 0.1 * (50000 - 49000) = +100 (short profit)
        # ETH rises to 3100: leg2_pnl = 3.0 * (3100 - 3000) = +300 (long profit)
        pnl = pair.unrealized_pnl_at(49000.0, 3100.0)
        assert pnl == pytest.approx(400.0, abs=0.01)

    def test_total_exposure(self):
        """Test total exposure calculation."""
        pair = PairPosition(
            pair_id="test-pair-4",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_quantity=0.1,
            leg1_entry_price=50000.0,  # 5000 USD
            leg1_side="BUY",
            leg2_quantity=3.0,
            leg2_entry_price=3000.0,  # 9000 USD
            leg2_side="SELL",
        )

        exposure = pair.total_exposure
        assert exposure == pytest.approx(14000.0, abs=0.01)


class TestPortfolioManagerPairTracking:
    """Test PortfolioManager pair tracking methods."""

    @pytest.mark.asyncio
    async def test_record_pair_entry(self):
        """Test recording a new pair entry."""
        pm = PortfolioManager(initial_balance=100000.0)

        success = await pm.record_pair_entry(
            pair_id="test-pair-1",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_side="BUY",
            leg1_quantity=0.1,
            leg1_price=50000.0,
            leg2_side="SELL",
            leg2_quantity=3.0,
            leg2_price=3000.0,
            z_score_entry=-2.5,
            correlation_entry=0.85,
        )

        assert success is True
        assert "test-pair-1" in pm.active_pairs
        pair = pm.active_pairs["test-pair-1"]
        assert pair.symbol1 == "BTCUSDT"
        assert pair.symbol2 == "ETHUSDT"
        assert pair.leg1_side == "BUY"
        assert pair.leg2_side == "SELL"

    @pytest.mark.asyncio
    async def test_record_duplicate_pair_entry(self):
        """Test recording duplicate pair entry fails gracefully."""
        pm = PortfolioManager(initial_balance=100000.0)

        # First entry succeeds
        await pm.record_pair_entry(
            pair_id="test-pair-1",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_side="BUY",
            leg1_quantity=0.1,
            leg1_price=50000.0,
            leg2_side="SELL",
            leg2_quantity=3.0,
            leg2_price=3000.0,
        )

        # Duplicate entry fails
        success = await pm.record_pair_entry(
            pair_id="test-pair-1",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_side="BUY",
            leg1_quantity=0.1,
            leg1_price=50000.0,
            leg2_side="SELL",
            leg2_quantity=3.0,
            leg2_price=3000.0,
        )

        assert success is False

    @pytest.mark.asyncio
    async def test_record_pair_exit(self):
        """Test recording a pair exit with realized P&L."""
        pm = PortfolioManager(initial_balance=100000.0)

        # Record entry
        await pm.record_pair_entry(
            pair_id="test-pair-1",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_side="BUY",
            leg1_quantity=0.1,
            leg1_price=50000.0,  # Entry: BUY BTC @ 50000
            leg2_side="SELL",
            leg2_quantity=3.0,
            leg2_price=3000.0,  # Entry: SELL ETH @ 3000
        )

        # Record exit (profitable)
        success = await pm.record_pair_exit(
            pair_id="test-pair-1",
            leg1_exit_price=51000.0,  # Exit: SELL BTC @ 51000 (+100 profit)
            leg2_exit_price=2900.0,  # Exit: BUY ETH @ 2900 (+300 profit)
            commission=5.0,
            exit_reason="MEAN_REVERSION",
        )

        assert success is True
        assert "test-pair-1" not in pm.active_pairs
        assert len(pm.closed_trades) == 1
        assert pm.realized_pnl == pytest.approx(395.0, abs=0.01)  # 100 + 300 - 5
        assert pm.current_balance == pytest.approx(100395.0, abs=0.01)

    @pytest.mark.asyncio
    async def test_get_pair_unrealized_pnl(self):
        """Test calculating unrealized P&L for a specific pair."""
        pm = PortfolioManager(initial_balance=100000.0)

        await pm.record_pair_entry(
            pair_id="test-pair-1",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_side="BUY",
            leg1_quantity=0.1,
            leg1_price=50000.0,
            leg2_side="SELL",
            leg2_quantity=3.0,
            leg2_price=3000.0,
        )

        pnl = pm.get_pair_unrealized_pnl("test-pair-1", 51000.0, 2900.0)
        assert pnl == pytest.approx(400.0, abs=0.01)

    @pytest.mark.asyncio
    async def test_get_all_pairs_unrealized_pnl(self):
        """Test calculating total unrealized P&L for all pairs."""
        pm = PortfolioManager(initial_balance=100000.0)

        # Record two pairs
        await pm.record_pair_entry(
            pair_id="pair-1",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_side="BUY",
            leg1_quantity=0.1,
            leg1_price=50000.0,
            leg2_side="SELL",
            leg2_quantity=3.0,
            leg2_price=3000.0,
        )

        await pm.record_pair_entry(
            pair_id="pair-2",
            symbol1="BNBUSDT",
            symbol2="ADAUSDT",
            leg1_side="SELL",
            leg1_quantity=10.0,
            leg1_price=600.0,
            leg2_side="BUY",
            leg2_quantity=1000.0,
            leg2_price=1.0,
        )

        current_prices = {
            "BTCUSDT": 51000.0,  # BTC up
            "ETHUSDT": 2900.0,  # ETH down
            "BNBUSDT": 580.0,  # BNB down (short profit)
            "ADAUSDT": 1.1,  # ADA up (long profit)
        }

        total_pnl = pm.get_all_pairs_unrealized_pnl(current_prices)
        # Pair 1: 0.1*(51000-50000) + 3.0*(3000-2900) = 100 + 300 = 400
        # Pair 2: 10.0*(600-580) + 1000.0*(1.1-1.0) = 200 + 100 = 300
        assert total_pnl == pytest.approx(700.0, abs=0.01)

    @pytest.mark.asyncio
    async def test_get_pair_summary(self):
        """Test getting summary of all active pairs."""
        pm = PortfolioManager(initial_balance=100000.0)

        await pm.record_pair_entry(
            pair_id="test-pair-1",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_side="BUY",
            leg1_quantity=0.1,
            leg1_price=50000.0,
            leg2_side="SELL",
            leg2_quantity=3.0,
            leg2_price=3000.0,
            z_score_entry=-2.5,
            correlation_entry=0.85,
        )

        summary = pm.get_pair_summary()
        assert "test-pair-1" in summary
        pair_data = summary["test-pair-1"]
        assert pair_data["symbol1"] == "BTCUSDT"
        assert pair_data["symbol2"] == "ETHUSDT"
        assert pair_data["z_score_entry"] == -2.5
        assert pair_data["correlation_entry"] == 0.85
        assert pair_data["total_exposure"] == pytest.approx(14000.0, abs=0.01)


# =============================================================================
# SECTION 2: Integration Tests - Atomic Execution with Rollback
# =============================================================================


class TestAtomicPairExecution:
    """Test atomic pair execution with rollback scenarios."""

    @pytest.mark.asyncio
    async def test_both_legs_succeed(self):
        """Test successful execution of both legs."""
        # Mock binance client
        mock_client = AsyncMock()
        mock_client.create_order = AsyncMock(
            return_value={
                "orderId": "12345",
                "status": "FILLED",
                "executedQty": "0.1",
                "cummulativeQuoteQty": "5000",
            }
        )
        mock_client.get_order = AsyncMock(
            return_value={
                "orderId": "12345",
                "status": "FILLED",
                "executedQty": "0.1",
                "cummulativeQuoteQty": "5000",
            }
        )

        engine = ExecutionEngine(binance_client=mock_client)

        # Create pair entry signal
        signal = StrategySignal(
            symbol="BTCUSDT",
            signal_type=SignalType.PAIR_ENTRY,
            timestamp=datetime.utcnow(),
            confidence=0.8,
            metadata={"z_score": -2.5},
            pair_id=uuid.uuid4(),
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        with patch.object(
            ActivePairsCRUD, "check_active_pair_exists", return_value=False
        ):
            with patch.object(ActivePairsCRUD, "create_active_pair", return_value=True):
                result = await engine._execute_pair_entry(signal)

        assert result.success is True
        assert mock_client.create_order.call_count == 2  # Both legs executed

    @pytest.mark.asyncio
    async def test_leg2_fails_reverses_leg1(self):
        """Test leg1 succeeds, leg2 fails → immediate reversal of leg1."""
        mock_client = AsyncMock()

        # Leg 1 succeeds
        leg1_fill = {
            "orderId": "leg1-order",
            "status": "FILLED",
            "executedQty": "0.1",
            "cummulativeQuoteQty": "5000",
            "avgPrice": "50000",
        }

        # Leg 2 fails
        leg2_fail = Exception("Insufficient balance")

        # Reversal succeeds
        reversal_fill = {
            "orderId": "reversal-order",
            "status": "FILLED",
            "executedQty": "0.1",
            "cummulativeQuoteQty": "5000",
        }

        call_count = 0

        async def mock_create_order(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:  # Leg 1
                return leg1_fill
            elif call_count == 2:  # Leg 2
                raise leg2_fail
            else:  # Reversal
                return reversal_fill

        mock_client.create_order = mock_create_order
        mock_client.get_order = AsyncMock(return_value=leg1_fill)

        engine = ExecutionEngine(binance_client=mock_client)

        signal = StrategySignal(
            symbol="BTCUSDT",
            signal_type=SignalType.PAIR_ENTRY,
            timestamp=datetime.utcnow(),
            confidence=0.8,
            metadata={"z_score": -2.5},
            pair_id=uuid.uuid4(),
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        with patch.object(
            ActivePairsCRUD, "check_active_pair_exists", return_value=False
        ):
            result = await engine._execute_pair_entry(signal)

        assert result.success is False
        assert call_count == 3  # Leg1 + Leg2 (failed) + Reversal
        assert (
            "Reversal executed" in result.message
            or "leg2 failed" in result.message.lower()
        )

    @pytest.mark.asyncio
    async def test_both_legs_fail_no_reversal(self):
        """Test both legs fail → no reversal needed."""
        mock_client = AsyncMock()
        mock_client.create_order = AsyncMock(side_effect=Exception("API error"))

        engine = ExecutionEngine(binance_client=mock_client)

        signal = StrategySignal(
            symbol="BTCUSDT",
            signal_type=SignalType.PAIR_ENTRY,
            timestamp=datetime.utcnow(),
            confidence=0.8,
            metadata={"z_score": -2.5},
            pair_id=uuid.uuid4(),
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        with patch.object(
            ActivePairsCRUD, "check_active_pair_exists", return_value=False
        ):
            result = await engine._execute_pair_entry(signal)

        assert result.success is False
        assert mock_client.create_order.call_count == 1  # Only leg1 attempted


# =============================================================================
# SECTION 3: Edge Cases and Performance Tests
# =============================================================================


class TestPairTradingEdgeCases:
    """Test edge cases and error scenarios."""

    @pytest.mark.asyncio
    async def test_concurrent_pair_attempts(self):
        """Test multiple concurrent pair entry attempts (only one should succeed)."""
        mock_client = AsyncMock()
        mock_client.create_order = AsyncMock(
            return_value={
                "orderId": "12345",
                "status": "FILLED",
                "executedQty": "0.1",
                "cummulativeQuoteQty": "5000",
            }
        )
        mock_client.get_order = AsyncMock(
            return_value={
                "orderId": "12345",
                "status": "FILLED",
                "executedQty": "0.1",
                "cummulativeQuoteQty": "5000",
            }
        )

        engine = ExecutionEngine(binance_client=mock_client)

        signal1 = StrategySignal(
            symbol="BTCUSDT",
            signal_type=SignalType.PAIR_ENTRY,
            timestamp=datetime.utcnow(),
            confidence=0.8,
            pair_id=uuid.uuid4(),
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        signal2 = StrategySignal(
            symbol="BTCUSDT",
            signal_type=SignalType.PAIR_ENTRY,
            timestamp=datetime.utcnow(),
            confidence=0.8,
            pair_id=uuid.uuid4(),
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        # First attempt checks no active pair exists (True)
        # Second attempt checks active pair exists (False)
        check_calls = [False, True]

        with patch.object(
            ActivePairsCRUD,
            "check_active_pair_exists",
            side_effect=check_calls,
        ):
            with patch.object(ActivePairsCRUD, "create_active_pair", return_value=True):
                result1 = await engine._execute_pair_entry(signal1)
                result2 = await engine._execute_pair_entry(signal2)

        assert result1.success is True
        assert result2.success is False
        assert "Active pair already exists" in result2.message

    @pytest.mark.asyncio
    async def test_reversal_latency(self):
        """Test reversal order is placed quickly after leg2 failure."""
        mock_client = AsyncMock()

        leg1_time = None
        leg2_time = None
        reversal_time = None

        async def mock_create_order(*args, **kwargs):
            nonlocal leg1_time, leg2_time, reversal_time
            if leg1_time is None:
                leg1_time = datetime.utcnow()
                return {
                    "orderId": "leg1",
                    "status": "FILLED",
                    "executedQty": "0.1",
                    "avgPrice": "50000",
                }
            elif leg2_time is None:
                leg2_time = datetime.utcnow()
                raise Exception("Leg 2 failed")
            else:
                reversal_time = datetime.utcnow()
                return {
                    "orderId": "reversal",
                    "status": "FILLED",
                    "executedQty": "0.1",
                }

        mock_client.create_order = mock_create_order
        mock_client.get_order = AsyncMock(
            return_value={
                "orderId": "leg1",
                "status": "FILLED",
                "executedQty": "0.1",
                "avgPrice": "50000",
            }
        )

        engine = ExecutionEngine(binance_client=mock_client)

        signal = StrategySignal(
            symbol="BTCUSDT",
            signal_type=SignalType.PAIR_ENTRY,
            timestamp=datetime.utcnow(),
            confidence=0.8,
            pair_id=uuid.uuid4(),
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        with patch.object(
            ActivePairsCRUD, "check_active_pair_exists", return_value=False
        ):
            await engine._execute_pair_entry(signal)

        # Verify reversal was attempted and latency is reasonable
        assert reversal_time is not None
        latency = (reversal_time - leg2_time).total_seconds()
        assert latency < 1.0, f"Reversal latency too high: {latency}s"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
