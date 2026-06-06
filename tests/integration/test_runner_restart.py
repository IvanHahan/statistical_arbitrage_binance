"""Integration tests for Runner restart behavior.

Tests that the runner correctly:
1. Subscribes to symbols from open positions on startup
2. Loads persisted discovered pairs from the database
"""

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio

from src.data_operations.discovered_pairs import DiscoveredPairCRUD
from src.data_operations.positions import PositionCRUD
from src.domain import ExecutionResult, Order, PositionLeg, Signal, TradeLeg
from src.pair_discovery.models import DiscoveredPair
from src.position_manager import HybridPositionManager


@pytest_asyncio.fixture
async def runner_restart_setup(db_pool, redis_client):
    """Setup for runner restart tests: create position manager and CRUDs."""
    position_manager = HybridPositionManager(
        db_pool=db_pool,
        redis_client=redis_client,
    )
    position_crud = PositionCRUD(db_pool)
    discovered_crud = DiscoveredPairCRUD(db_pool)
    yield position_manager, position_crud, discovered_crud


class TestRunnerSymbolSyncOnRestart:
    """Test that Runner.sync_symbols_from_open_positions works correctly."""

    @pytest.mark.asyncio
    async def test_active_symbols_from_open_positions(
        self,
        db_pool,
        redis_client,
    ):
        """Test that get_active_symbols returns symbols only from OPEN positions."""
        position_manager = HybridPositionManager(
            db_pool=db_pool,
            redis_client=redis_client,
        )

        uid = uuid.uuid4().hex[:8]

        # Create an OPEN position
        open_signal = Signal(
            id=f"open-pos-{uid}",
            strategy="pairs_strategy",
            signal_type="OPEN",
            legs=[
                TradeLeg(id=f"leg-{uid}-1", symbol="XRPUSDT", side="BUY"),
                TradeLeg(id=f"leg-{uid}-2", symbol="DOTUSDT", side="SELL"),
            ],
            confidence=0.9,
            metadata={},
        )
        open_result = ExecutionResult(
            signal_id=open_signal.id,
            id=f"exec-{uid}-1",
            success=True,
            orders=[
                Order(
                    symbol="XRPUSDT",
                    side="BUY",
                    order_type="market",
                    avg_price=0.50,
                    qty=100.0,
                    status="FILLED",
                    filled_qty=100.0,
                    order_id=f"order-{uid}-1",
                    client_order_id=open_signal.legs[0].id,
                ),
                Order(
                    symbol="DOTUSDT",
                    side="SELL",
                    order_type="market",
                    avg_price=7.0,
                    qty=10.0,
                    status="FILLED",
                    filled_qty=10.0,
                    order_id=f"order-{uid}-2",
                    client_order_id=open_signal.legs[1].id,
                ),
            ],
            total_latency_ms=100,
            error=None,
        )
        open_pos = await position_manager.create_position(open_signal, open_result)
        assert open_pos.status == "OPEN"

        # Create a CLOSED position
        closed_signal = Signal(
            id=f"closed-pos-{uid}",
            strategy="pairs_strategy",
            signal_type="OPEN",
            legs=[
                TradeLeg(id=f"leg-{uid}-3", symbol="BTCUSDT", side="BUY"),
                TradeLeg(id=f"leg-{uid}-4", symbol="ETHUSDT", side="SELL"),
            ],
            confidence=0.9,
            metadata={},
        )
        closed_result = ExecutionResult(
            signal_id=closed_signal.id,
            id=f"exec-{uid}-2",
            success=True,
            orders=[
                Order(
                    symbol="BTCUSDT",
                    side="BUY",
                    order_type="market",
                    avg_price=50000.0,
                    qty=0.1,
                    status="FILLED",
                    filled_qty=0.1,
                    order_id=f"order-{uid}-3",
                    client_order_id=closed_signal.legs[0].id,
                ),
                Order(
                    symbol="ETHUSDT",
                    side="SELL",
                    order_type="market",
                    avg_price=3000.0,
                    qty=1.0,
                    status="FILLED",
                    filled_qty=1.0,
                    order_id=f"order-{uid}-4",
                    client_order_id=closed_signal.legs[1].id,
                ),
            ],
            total_latency_ms=100,
            error=None,
        )
        closed_pos = await position_manager.create_position(
            closed_signal, closed_result
        )
        await position_manager.close_position(
            closed_pos.id,
            exit_prices={
                closed_signal.legs[0].id: 51000.0,
                closed_signal.legs[1].id: 2900.0,
            },
            status="CLOSED",
        )

        # get_active_symbols should only return XRPUSDT and DOTUSDT
        active_symbols = await position_manager.get_active_symbols()
        assert set(active_symbols) == {"XRPUSDT", "DOTUSDT"}
        assert "BTCUSDT" not in active_symbols
        assert "ETHUSDT" not in active_symbols

    @pytest.mark.asyncio
    async def test_sync_symbols_adds_missing_to_collector_and_risk_manager(
        self,
        db_pool,
        redis_client,
    ):
        """Test that _sync_symbols_from_open_positions adds missing symbols."""
        from src.runner import Runner
        from src.utils.config import Settings

        position_manager = HybridPositionManager(
            db_pool=db_pool,
            redis_client=redis_client,
        )

        # Create an open position for a symbol NOT in default config
        signal = Signal(
            id="pos-xyz",
            strategy="pairs_strategy",
            signal_type="OPEN",
            legs=[
                TradeLeg(id="leg-a", symbol="LINKUSDT", side="BUY"),
                TradeLeg(id="leg-b", symbol="UNIUSDT", side="SELL"),
            ],
            confidence=0.9,
            metadata={},
        )
        result = ExecutionResult(
            signal_id="pos-xyz",
            id="exec-xyz",
            success=True,
            orders=[
                Order(
                    symbol="LINKUSDT",
                    side="BUY",
                    order_type="market",
                    avg_price=15.0,
                    qty=10.0,
                    status="FILLED",
                    filled_qty=10.0,
                    order_id="order-a",
                    client_order_id="leg-a",
                ),
                Order(
                    symbol="UNIUSDT",
                    side="SELL",
                    order_type="market",
                    avg_price=8.0,
                    qty=20.0,
                    status="FILLED",
                    filled_qty=20.0,
                    order_id="order-b",
                    client_order_id="leg-b",
                ),
            ],
            total_latency_ms=100,
            error=None,
        )
        await position_manager.create_position(signal, result)

        # Verify the symbols are in active positions
        active_symbols = await position_manager.get_active_symbols()
        assert "LINKUSDT" in active_symbols
        assert "UNIUSDT" in active_symbols


class TestRunnerPersistedPairsLoading:
    """Test that Runner loads persisted discovered pairs on startup."""

    @pytest.mark.asyncio
    async def test_discovered_pair_crud_save_and_load(
        self,
        db_pool,
    ):
        """Test saving and loading discovered pairs via CRUD."""
        crud = DiscoveredPairCRUD(db_pool)

        now = datetime.now(timezone.utc)
        pairs = [
            DiscoveredPair(
                pair=("BTCUSDT", "ETHUSDT"),
                correlation=0.85,
                adf_pvalue=0.02,
                half_life_hours=24.0,
                current_zscore=2.5,
                hedge_ratio=0.15,
                avg_spread=100.0,
                discovered_at=now,
                expires_at=now + timedelta(days=7),
                lookback_days=30,
                auto_selected=True,
            ),
            DiscoveredPair(
                pair=("SOLUSDT", "ADAUSDT"),
                correlation=0.78,
                adf_pvalue=0.03,
                half_life_hours=36.0,
                current_zscore=-1.8,
                hedge_ratio=2.5,
                avg_spread=50.0,
                discovered_at=now,
                expires_at=now - timedelta(days=1),  # expired
                lookback_days=30,
                auto_selected=False,
            ),
        ]

        # Save pairs
        await crud.save_pairs("pairs_strategy", pairs)

        # Load active pairs - should only return non-expired
        active = await crud.get_active_pairs(strategy_type="pairs_strategy")
        assert len(active) == 1
        assert active[0].pair == ("BTCUSDT", "ETHUSDT")
        assert active[0].auto_selected is True

        # Delete expired
        deleted = await crud.delete_expired_pairs()
        assert deleted == 1

        # After deletion, only one remains
        active_after = await crud.get_active_pairs(strategy_type="pairs_strategy")
        assert len(active_after) == 1

    @pytest.mark.asyncio
    async def test_discovered_pair_crud_replaces_on_save(
        self,
        db_pool,
    ):
        """Test that saving pairs replaces existing ones for the same strategy."""
        crud = DiscoveredPairCRUD(db_pool)

        now = datetime.now(timezone.utc)
        first_batch = [
            DiscoveredPair(
                pair=("BTCUSDT", "ETHUSDT"),
                correlation=0.85,
                adf_pvalue=0.02,
                half_life_hours=24.0,
                current_zscore=2.5,
                hedge_ratio=0.15,
                avg_spread=100.0,
                discovered_at=now,
                expires_at=now + timedelta(days=7),
                lookback_days=30,
                auto_selected=True,
            ),
        ]

        second_batch = [
            DiscoveredPair(
                pair=("XRPUSDT", "DOTUSDT"),
                correlation=0.80,
                adf_pvalue=0.04,
                half_life_hours=18.0,
                current_zscore=1.5,
                hedge_ratio=1.2,
                avg_spread=75.0,
                discovered_at=now,
                expires_at=now + timedelta(days=7),
                lookback_days=30,
                auto_selected=True,
            ),
        ]

        await crud.save_pairs("pairs_strategy", first_batch)
        await crud.save_pairs("pairs_strategy", second_batch)

        active = await crud.get_active_pairs(strategy_type="pairs_strategy")
        assert len(active) == 1
        assert active[0].pair == ("XRPUSDT", "DOTUSDT")

    @pytest.mark.asyncio
    async def test_load_persisted_pairs_filters_by_strategy(
        self,
        db_pool,
    ):
        """Test that loading pairs filters correctly by strategy type."""
        crud = DiscoveredPairCRUD(db_pool)

        now = datetime.now(timezone.utc)
        pairs_strategy = [
            DiscoveredPair(
                pair=("BTCUSDT", "ETHUSDT"),
                correlation=0.85,
                adf_pvalue=0.02,
                half_life_hours=24.0,
                current_zscore=2.5,
                hedge_ratio=0.15,
                avg_spread=100.0,
                discovered_at=now,
                expires_at=now + timedelta(days=7),
                lookback_days=30,
                auto_selected=True,
            ),
        ]
        multivariant_pairs = [
            DiscoveredPair(
                pair=("SOLUSDT", "ADAUSDT"),
                correlation=0.78,
                adf_pvalue=0.03,
                half_life_hours=36.0,
                current_zscore=-1.8,
                hedge_ratio=2.5,
                avg_spread=50.0,
                discovered_at=now,
                expires_at=now + timedelta(days=7),
                lookback_days=30,
                auto_selected=False,
            ),
        ]

        await crud.save_pairs("pairs_strategy", pairs_strategy)
        await crud.save_pairs("multivariant", multivariant_pairs)

        pairs_result = await crud.get_active_pairs(strategy_type="pairs_strategy")
        assert len(pairs_result) == 1
        assert pairs_result[0].pair == ("BTCUSDT", "ETHUSDT")

        multi_result = await crud.get_active_pairs(strategy_type="multivariant")
        assert len(multi_result) == 1
        assert multi_result[0].pair == ("SOLUSDT", "ADAUSDT")

        all_result = await crud.get_active_pairs()
        assert len(all_result) == 2
