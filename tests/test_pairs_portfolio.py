"""Unit tests for portfolio manager pair tracking.

Test coverage:
- Pair position tracking (entry, exit)
- Pair P&L calculation (realized, unrealized)
- Pair metrics emission
- Edge cases (duplicate pair_id, missing pair, etc.)
"""

import pytest

from src.portfolio.portfolio_manager import PairPosition, PortfolioManager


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
            z_score_entry=2.5,
            correlation_entry=0.85,
        )

        assert pair.pair_id == "test-pair-1"
        assert pair.symbol1 == "BTCUSDT"
        assert pair.symbol2 == "ETHUSDT"
        assert pair.leg1_quantity == 0.1
        assert pair.leg2_quantity == 3.0

    def test_unrealized_pnl_profit(self):
        """Test unrealized P&L calculation for profitable pair."""
        # BUY BTC at 50000, SELL ETH at 3000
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
        )

        # BTC goes to 51000 (+1000 profit), ETH goes to 2900 (+300 profit)
        pnl = pair.unrealized_pnl_at(51000.0, 2900.0)
        # Leg1: 0.1 * (51000 - 50000) = 100
        # Leg2: 3.0 * (3000 - 2900) = 300
        assert pnl == 400.0

    def test_unrealized_pnl_loss(self):
        """Test unrealized P&L calculation for losing pair."""
        # BUY BTC at 50000, SELL ETH at 3000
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
        )

        # BTC goes to 49000 (-1000 loss), ETH goes to 3100 (-300 loss)
        pnl = pair.unrealized_pnl_at(49000.0, 3100.0)
        # Leg1: 0.1 * (49000 - 50000) = -100
        # Leg2: 3.0 * (3000 - 3100) = -300
        assert pnl == -400.0

    def test_unrealized_pnl_mixed(self):
        """Test unrealized P&L with one leg winning, one losing."""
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
        )

        # BTC goes to 52000 (+2000 profit), ETH goes to 3100 (-300 loss)
        pnl = pair.unrealized_pnl_at(52000.0, 3100.0)
        # Leg1: 0.1 * (52000 - 50000) = 200
        # Leg2: 3.0 * (3000 - 3100) = -300
        assert pnl == -100.0

    def test_total_exposure(self):
        """Test total exposure calculation."""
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
        )

        # Total exposure = (0.1 * 50000) + (3.0 * 3000) = 5000 + 9000 = 14000
        assert pair.total_exposure == 14000.0

    def test_opposite_sides(self):
        """Test pair with opposite leg configuration (SELL BTC, BUY ETH)."""
        pair = PairPosition(
            pair_id="test-pair-2",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_quantity=0.1,
            leg1_entry_price=50000.0,
            leg1_side="SELL",  # Short BTC
            leg2_quantity=3.0,
            leg2_entry_price=3000.0,
            leg2_side="BUY",  # Long ETH
        )

        # BTC goes to 49000 (+1000 profit on short), ETH goes to 3100 (+300 profit on long)
        pnl = pair.unrealized_pnl_at(49000.0, 3100.0)
        # Leg1: 0.1 * (50000 - 49000) = 100
        # Leg2: 3.0 * (3100 - 3000) = 300
        assert pnl == 400.0


class TestPortfolioManagerPairs:
    """Test PortfolioManager pair tracking."""

    @pytest.mark.asyncio
    async def test_record_pair_entry(self):
        """Test recording a new pair entry."""
        pm = PortfolioManager(initial_balance=100000.0)

        result = await pm.record_pair_entry(
            pair_id="pair-001",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_side="BUY",
            leg1_quantity=0.1,
            leg1_price=50000.0,
            leg2_side="SELL",
            leg2_quantity=3.0,
            leg2_price=3000.0,
            z_score_entry=2.5,
            correlation_entry=0.85,
        )

        assert result is True
        assert "pair-001" in pm.active_pairs
        assert len(pm.active_pairs) == 1

        pair = pm.active_pairs["pair-001"]
        assert pair.symbol1 == "BTCUSDT"
        assert pair.symbol2 == "ETHUSDT"
        assert pair.leg1_side == "BUY"
        assert pair.leg2_side == "SELL"

    @pytest.mark.asyncio
    async def test_record_duplicate_pair_entry(self):
        """Test that duplicate pair_id is rejected."""
        pm = PortfolioManager(initial_balance=100000.0)

        # First entry succeeds
        result1 = await pm.record_pair_entry(
            pair_id="pair-001",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_side="BUY",
            leg1_quantity=0.1,
            leg1_price=50000.0,
            leg2_side="SELL",
            leg2_quantity=3.0,
            leg2_price=3000.0,
        )
        assert result1 is True

        # Second entry with same pair_id fails
        result2 = await pm.record_pair_entry(
            pair_id="pair-001",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_side="BUY",
            leg1_quantity=0.1,
            leg1_price=50000.0,
            leg2_side="SELL",
            leg2_quantity=3.0,
            leg2_price=3000.0,
        )
        assert result2 is False
        assert len(pm.active_pairs) == 1  # Still only one pair

    @pytest.mark.asyncio
    async def test_record_pair_exit_profit(self):
        """Test recording a profitable pair exit."""
        pm = PortfolioManager(initial_balance=100000.0)

        # Entry
        await pm.record_pair_entry(
            pair_id="pair-001",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_side="BUY",
            leg1_quantity=0.1,
            leg1_price=50000.0,
            leg2_side="SELL",
            leg2_quantity=3.0,
            leg2_price=3000.0,
        )

        # Exit with profit (BTC +2000, ETH +300)
        result = await pm.record_pair_exit(
            pair_id="pair-001",
            leg1_exit_price=52000.0,  # BTC up
            leg2_exit_price=2900.0,  # ETH down (good for short)
            commission=10.0,
        )

        assert result is True
        assert "pair-001" not in pm.active_pairs  # Pair closed
        assert len(pm.closed_trades) == 1

        # Check realized P&L
        # Leg1: 0.1 * (52000 - 50000) = 200
        # Leg2: 3.0 * (3000 - 2900) = 300
        # Total: 200 + 300 - 10 = 490
        expected_pnl = 490.0
        assert abs(pm.realized_pnl - expected_pnl) < 0.01
        assert abs(pm.current_balance - (100000.0 + expected_pnl)) < 0.01

        # Check closed trade
        trade = pm.closed_trades[0]
        assert trade.symbol == "BTCUSDT/ETHUSDT"
        assert trade.correlation_id == "pair-001"
        assert abs(trade.realized_pnl - expected_pnl) < 0.01

    @pytest.mark.asyncio
    async def test_record_pair_exit_loss(self):
        """Test recording a losing pair exit."""
        pm = PortfolioManager(initial_balance=100000.0)

        # Entry
        await pm.record_pair_entry(
            pair_id="pair-002",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_side="BUY",
            leg1_quantity=0.1,
            leg1_price=50000.0,
            leg2_side="SELL",
            leg2_quantity=3.0,
            leg2_price=3000.0,
        )

        # Exit with loss (BTC -1000, ETH -300)
        result = await pm.record_pair_exit(
            pair_id="pair-002",
            leg1_exit_price=49000.0,  # BTC down
            leg2_exit_price=3100.0,  # ETH up (bad for short)
            commission=10.0,
        )

        assert result is True
        assert "pair-002" not in pm.active_pairs

        # Check realized P&L
        # Leg1: 0.1 * (49000 - 50000) = -100
        # Leg2: 3.0 * (3000 - 3100) = -300
        # Total: -100 - 300 - 10 = -410
        expected_pnl = -410.0
        assert abs(pm.realized_pnl - expected_pnl) < 0.01
        assert abs(pm.current_balance - (100000.0 + expected_pnl)) < 0.01

    @pytest.mark.asyncio
    async def test_record_pair_exit_missing_pair(self):
        """Test that exiting non-existent pair fails gracefully."""
        pm = PortfolioManager(initial_balance=100000.0)

        result = await pm.record_pair_exit(
            pair_id="nonexistent",
            leg1_exit_price=50000.0,
            leg2_exit_price=3000.0,
        )

        assert result is False
        assert len(pm.closed_trades) == 0

    def test_get_pair_unrealized_pnl(self):
        """Test getting unrealized P&L for a specific pair."""
        pm = PortfolioManager(initial_balance=100000.0)

        # No pair yet
        pnl = pm.get_pair_unrealized_pnl("pair-001", 50000.0, 3000.0)
        assert pnl == 0.0

        # Add pair manually
        pm.active_pairs["pair-001"] = PairPosition(
            pair_id="pair-001",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_quantity=0.1,
            leg1_entry_price=50000.0,
            leg1_side="BUY",
            leg2_quantity=3.0,
            leg2_entry_price=3000.0,
            leg2_side="SELL",
        )

        # Calculate P&L with current prices
        pnl = pm.get_pair_unrealized_pnl("pair-001", 51000.0, 2900.0)
        # Leg1: 0.1 * (51000 - 50000) = 100
        # Leg2: 3.0 * (3000 - 2900) = 300
        assert pnl == 400.0

    def test_get_all_pairs_unrealized_pnl(self):
        """Test getting total unrealized P&L for all pairs."""
        pm = PortfolioManager(initial_balance=100000.0)

        # Add two pairs
        pm.active_pairs["pair-001"] = PairPosition(
            pair_id="pair-001",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_quantity=0.1,
            leg1_entry_price=50000.0,
            leg1_side="BUY",
            leg2_quantity=3.0,
            leg2_entry_price=3000.0,
            leg2_side="SELL",
        )

        pm.active_pairs["pair-002"] = PairPosition(
            pair_id="pair-002",
            symbol1="BNBUSDT",
            symbol2="ADAUSDT",
            leg1_quantity=10.0,
            leg1_entry_price=300.0,
            leg1_side="SELL",
            leg2_quantity=1000.0,
            leg2_entry_price=1.0,
            leg2_side="BUY",
        )

        current_prices = {
            "BTCUSDT": 51000.0,  # +1000
            "ETHUSDT": 2900.0,  # -100 (good for short)
            "BNBUSDT": 290.0,  # -10 (good for short)
            "ADAUSDT": 1.1,  # +0.1 (good for long)
        }

        total_pnl = pm.get_all_pairs_unrealized_pnl(current_prices)
        # Pair-001: 0.1*(51000-50000) + 3.0*(3000-2900) = 100 + 300 = 400
        # Pair-002: 10.0*(300-290) + 1000.0*(1.1-1.0) = 100 + 100 = 200
        assert abs(total_pnl - 600.0) < 0.01

    def test_get_pair_summary(self):
        """Test getting summary of all active pairs."""
        pm = PortfolioManager(initial_balance=100000.0)

        pm.active_pairs["pair-001"] = PairPosition(
            pair_id="pair-001",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_quantity=0.1,
            leg1_entry_price=50000.0,
            leg1_side="BUY",
            leg2_quantity=3.0,
            leg2_entry_price=3000.0,
            leg2_side="SELL",
            z_score_entry=2.5,
            correlation_entry=0.85,
        )

        summary = pm.get_pair_summary()
        assert len(summary) == 1
        assert "pair-001" in summary

        pair_info = summary["pair-001"]
        assert pair_info["symbol1"] == "BTCUSDT"
        assert pair_info["symbol2"] == "ETHUSDT"
        assert pair_info["leg1_side"] == "BUY"
        assert pair_info["leg2_side"] == "SELL"
        assert pair_info["z_score_entry"] == 2.5
        assert pair_info["correlation_entry"] == 0.85
        assert pair_info["total_exposure"] == 14000.0  # (0.1*50000 + 3.0*3000)

    @pytest.mark.asyncio
    async def test_multiple_pairs_lifecycle(self):
        """Test full lifecycle with multiple pairs."""
        pm = PortfolioManager(initial_balance=100000.0)

        # Open pair 1
        await pm.record_pair_entry(
            pair_id="pair-001",
            symbol1="BTCUSDT",
            symbol2="ETHUSDT",
            leg1_side="BUY",
            leg1_quantity=0.1,
            leg1_price=50000.0,
            leg2_side="SELL",
            leg2_quantity=3.0,
            leg2_price=3000.0,
        )

        # Open pair 2
        await pm.record_pair_entry(
            pair_id="pair-002",
            symbol1="BNBUSDT",
            symbol2="ADAUSDT",
            leg1_side="SELL",
            leg1_quantity=10.0,
            leg1_price=300.0,
            leg2_side="BUY",
            leg2_quantity=1000.0,
            leg2_price=1.0,
        )

        assert len(pm.active_pairs) == 2

        # Close pair 1 with profit
        await pm.record_pair_exit(
            pair_id="pair-001",
            leg1_exit_price=52000.0,
            leg2_exit_price=2900.0,
            commission=10.0,
        )

        assert len(pm.active_pairs) == 1
        assert "pair-002" in pm.active_pairs
        assert len(pm.closed_trades) == 1

        # Close pair 2 with loss
        await pm.record_pair_exit(
            pair_id="pair-002",
            leg1_exit_price=310.0,
            leg2_exit_price=0.95,
            commission=5.0,
        )

        assert len(pm.active_pairs) == 0
        assert len(pm.closed_trades) == 2

        # Check final P&L
        # Pair 1: 0.1*(52000-50000) + 3.0*(3000-2900) - 10 = 200 + 300 - 10 = 490
        # Pair 2: 10.0*(300-310) + 1000.0*(0.95-1.0) - 5 = -100 - 50 - 5 = -155
        # Total: 490 - 155 = 335
        expected_pnl = 335.0
        assert abs(pm.realized_pnl - expected_pnl) < 0.01
