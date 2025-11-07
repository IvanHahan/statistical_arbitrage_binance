"""Integration tests for atomic pair execution with rollback scenarios.

Test coverage:
- Successful pair entry (both legs fill)
- Successful pair exit (close both legs)
- Partial failure: leg1 succeeds, leg2 fails → immediate reversal
- Both legs fail → no reversal, no active pair
- Reversal failure → error handling and alerting
- Concurrent pair attempts → only one succeeds
"""

import asyncio
from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest

from src.data.operations import ActivePairsCRUD
from src.execution.execution_engine import ExecutionEngine, ExecutionResult
from src.strategies.base_strategy import PairLeg, SignalType, StrategySignal


class TestPairExecutionSuccess:
    """Test successful pair execution scenarios."""

    @pytest.mark.asyncio
    async def test_successful_pair_entry(self):
        """Test successful entry with both legs filling."""
        # Mock binance client
        mock_client = AsyncMock()
        mock_client.place_order = AsyncMock(
            side_effect=[
                # Leg 1 fills successfully
                {
                    "orderId": "111",
                    "clientOrderId": "client-111",
                    "status": "FILLED",
                    "executedQty": "0.1",
                    "cummulativeQuoteQty": "5000.0",
                },
                # Leg 2 fills successfully
                {
                    "orderId": "222",
                    "clientOrderId": "client-222",
                    "status": "FILLED",
                    "executedQty": "3.0",
                    "cummulativeQuoteQty": "9000.0",
                },
            ]
        )

        engine = ExecutionEngine(binance_client=mock_client)

        signal = StrategySignal(
            strategy_name="pairs_trading",
            symbol="BTCUSDT",  # Primary symbol
            signal_type=SignalType.PAIR_ENTRY,
            timestamp=datetime.utcnow(),
            pair_id="test-pair-001",
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
            z_score=2.5,
            correlation=0.85,
        )

        # Mock database operations
        with (
            patch.object(
                ActivePairsCRUD, "check_active_pair_exists", return_value=False
            ),
            patch.object(ActivePairsCRUD, "create_active_pair", return_value=True),
        ):
            result = await engine.execute_pair_signal(signal)

        assert result.success is True
        assert result.correlation_id == "test-pair-001"
        assert mock_client.place_order.call_count == 2

    @pytest.mark.asyncio
    async def test_successful_pair_exit(self):
        """Test successful exit (close both legs)."""
        # Mock binance client
        mock_client = AsyncMock()
        mock_client.place_order = AsyncMock(
            side_effect=[
                # Close leg 1 (BUY → SELL)
                {
                    "orderId": "333",
                    "clientOrderId": "client-333",
                    "status": "FILLED",
                    "executedQty": "0.1",
                    "cummulativeQuoteQty": "5200.0",
                },
                # Close leg 2 (SELL → BUY)
                {
                    "orderId": "444",
                    "clientOrderId": "client-444",
                    "status": "FILLED",
                    "executedQty": "3.0",
                    "cummulativeQuoteQty": "8700.0",
                },
            ]
        )

        engine = ExecutionEngine(binance_client=mock_client)

        signal = StrategySignal(
            strategy_name="pairs_trading",
            symbol="BTCUSDT",
            signal_type=SignalType.PAIR_EXIT,
            timestamp=datetime.utcnow(),
            pair_id="test-pair-001",
            leg1=PairLeg(symbol="BTCUSDT", side="SELL", quantity=0.1),  # Closing BUY
            leg2=PairLeg(symbol="ETHUSDT", side="BUY", quantity=3.0),  # Closing SELL
            z_score=0.2,
        )

        # Mock database operations
        with (
            patch.object(
                ActivePairsCRUD,
                "get_active_pair_by_id",
                return_value={
                    "pair_id": "test-pair-001",
                    "symbol1": "BTCUSDT",
                    "symbol2": "ETHUSDT",
                    "leg1_side": "BUY",
                    "leg1_quantity": Decimal("0.1"),
                    "leg1_price": Decimal("50000"),
                    "leg2_side": "SELL",
                    "leg2_quantity": Decimal("3.0"),
                    "leg2_price": Decimal("3000"),
                    "status": "OPEN",
                },
            ),
            patch.object(ActivePairsCRUD, "close_pair", return_value=True),
        ):
            result = await engine.execute_pair_signal(signal)

        assert result.success is True
        assert mock_client.place_order.call_count == 2


class TestPairExecutionRollback:
    """Test pair execution rollback scenarios."""

    @pytest.mark.asyncio
    async def test_leg2_fails_triggers_reversal(self):
        """Test that leg2 failure triggers immediate leg1 reversal."""
        # Mock binance client
        mock_client = AsyncMock()
        order_calls = []

        async def mock_place_order(**kwargs):
            order_calls.append(kwargs)
            if len(order_calls) == 1:
                # Leg 1 succeeds
                return {
                    "orderId": "111",
                    "clientOrderId": "client-111",
                    "status": "FILLED",
                    "executedQty": "0.1",
                    "cummulativeQuoteQty": "5000.0",
                }
            elif len(order_calls) == 2:
                # Leg 2 fails
                raise Exception("Insufficient balance for leg2")
            else:
                # Reversal order succeeds
                return {
                    "orderId": "reversal-111",
                    "clientOrderId": "reversal-client-111",
                    "status": "FILLED",
                    "executedQty": "0.1",
                    "cummulativeQuoteQty": "5000.0",
                }

        mock_client.place_order = mock_place_order

        engine = ExecutionEngine(binance_client=mock_client)

        signal = StrategySignal(
            strategy_name="pairs_trading",
            symbol="BTCUSDT",
            signal_type=SignalType.PAIR_ENTRY,
            timestamp=datetime.utcnow(),
            pair_id="test-pair-002",
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        # Mock database operations
        with (
            patch.object(
                ActivePairsCRUD, "check_active_pair_exists", return_value=False
            ),
            patch.object(ActivePairsCRUD, "create_active_pair", return_value=True),
        ):
            result = await engine.execute_pair_signal(signal)

        assert result.success is False
        assert len(order_calls) == 3  # leg1 + leg2_attempt + reversal
        # Verify reversal order is opposite of leg1
        assert order_calls[2]["side"] == "SELL"  # Opposite of BUY
        assert order_calls[2]["symbol"] == "BTCUSDT"

    @pytest.mark.asyncio
    async def test_both_legs_fail_no_reversal(self):
        """Test that both legs failing doesn't trigger reversal."""
        # Mock binance client
        mock_client = AsyncMock()
        mock_client.place_order = AsyncMock(
            side_effect=Exception("Insufficient balance")
        )

        engine = ExecutionEngine(binance_client=mock_client)

        signal = StrategySignal(
            strategy_name="pairs_trading",
            symbol="BTCUSDT",
            signal_type=SignalType.PAIR_ENTRY,
            timestamp=datetime.utcnow(),
            pair_id="test-pair-003",
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        # Mock database operations
        with patch.object(
            ActivePairsCRUD, "check_active_pair_exists", return_value=False
        ):
            result = await engine.execute_pair_signal(signal)

        assert result.success is False
        assert (
            mock_client.place_order.call_count == 1
        )  # Only leg1 attempted, no reversal

    @pytest.mark.asyncio
    async def test_reversal_failure_critical_alert(self):
        """Test that reversal failure is logged critically."""
        # Mock binance client
        mock_client = AsyncMock()
        order_calls = []

        async def mock_place_order(**kwargs):
            order_calls.append(kwargs)
            if len(order_calls) == 1:
                # Leg 1 succeeds
                return {
                    "orderId": "111",
                    "clientOrderId": "client-111",
                    "status": "FILLED",
                    "executedQty": "0.1",
                    "cummulativeQuoteQty": "5000.0",
                }
            elif len(order_calls) == 2:
                # Leg 2 fails
                raise Exception("Leg2 failed")
            else:
                # Reversal also fails (CRITICAL!)
                raise Exception("Reversal order failed - manual intervention required")

        mock_client.place_order = mock_place_order

        engine = ExecutionEngine(binance_client=mock_client)

        signal = StrategySignal(
            strategy_name="pairs_trading",
            symbol="BTCUSDT",
            signal_type=SignalType.PAIR_ENTRY,
            timestamp=datetime.utcnow(),
            pair_id="test-pair-004",
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        # Mock database and logger
        with (
            patch.object(
                ActivePairsCRUD, "check_active_pair_exists", return_value=False
            ),
            patch("src.execution.execution_engine.logger") as mock_logger,
        ):
            result = await engine.execute_pair_signal(signal)

            # Verify critical error was logged
            assert any(
                call[0][0].startswith("CRITICAL: Reversal order failed")
                for call in mock_logger.error.call_args_list
            )

        assert result.success is False
        assert len(order_calls) == 3  # leg1 + leg2 + reversal_attempt


class TestPairExecutionConcurrency:
    """Test concurrent pair execution scenarios."""

    @pytest.mark.asyncio
    async def test_concurrent_pair_attempts_only_one_succeeds(self):
        """Test that only one of concurrent pair attempts succeeds."""
        # Mock binance client
        mock_client = AsyncMock()
        mock_client.place_order = AsyncMock(
            return_value={
                "orderId": "111",
                "clientOrderId": "client-111",
                "status": "FILLED",
                "executedQty": "0.1",
                "cummulativeQuoteQty": "5000.0",
            }
        )

        engine1 = ExecutionEngine(binance_client=mock_client)
        engine2 = ExecutionEngine(binance_client=mock_client)

        signal1 = StrategySignal(
            strategy_name="pairs_trading",
            symbol="BTCUSDT",
            signal_type=SignalType.PAIR_ENTRY,
            timestamp=datetime.utcnow(),
            pair_id="concurrent-pair-001",
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        signal2 = StrategySignal(
            strategy_name="pairs_trading",
            symbol="BTCUSDT",
            signal_type=SignalType.PAIR_ENTRY,
            timestamp=datetime.utcnow(),
            pair_id="concurrent-pair-002",
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        # Mock database check: first succeeds, second fails
        check_calls = [False, True]  # First check: no pair, second check: pair exists

        def mock_check():
            return check_calls.pop(0)

        # Launch both concurrently
        with (
            patch.object(
                ActivePairsCRUD, "check_active_pair_exists", side_effect=mock_check
            ),
            patch.object(ActivePairsCRUD, "create_active_pair", return_value=True),
        ):
            results = await asyncio.gather(
                engine1.execute_pair_signal(signal1),
                engine2.execute_pair_signal(signal2),
                return_exceptions=True,
            )

        # One should succeed, one should fail (active pair exists)
        successes = [r.success for r in results if isinstance(r, ExecutionResult)]
        assert successes.count(True) == 1
        assert successes.count(False) >= 1


class TestPairExecutionEdgeCases:
    """Test edge cases in pair execution."""

    @pytest.mark.asyncio
    async def test_partial_fill_quantity_used_for_reversal(self):
        """Test that reversal uses actual filled quantity, not requested quantity."""
        # Mock binance client
        mock_client = AsyncMock()
        order_calls = []

        async def mock_place_order(**kwargs):
            order_calls.append(kwargs)
            if len(order_calls) == 1:
                # Leg 1 partially fills (requested 0.1, got 0.08)
                return {
                    "orderId": "111",
                    "clientOrderId": "client-111",
                    "status": "FILLED",
                    "executedQty": "0.08",  # Partial fill
                    "cummulativeQuoteQty": "4000.0",
                }
            elif len(order_calls) == 2:
                # Leg 2 fails
                raise Exception("Leg2 failed")
            else:
                # Reversal order
                return {
                    "orderId": "reversal-111",
                    "clientOrderId": "reversal-client-111",
                    "status": "FILLED",
                    "executedQty": "0.08",
                    "cummulativeQuoteQty": "4000.0",
                }

        mock_client.place_order = mock_place_order

        engine = ExecutionEngine(binance_client=mock_client)

        signal = StrategySignal(
            strategy_name="pairs_trading",
            symbol="BTCUSDT",
            signal_type=SignalType.PAIR_ENTRY,
            timestamp=datetime.utcnow(),
            pair_id="test-pair-005",
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        # Mock database operations
        with patch.object(
            ActivePairsCRUD, "check_active_pair_exists", return_value=False
        ):
            result = await engine.execute_pair_signal(signal)

        assert result.success is False
        assert len(order_calls) == 3

        # Verify reversal used actual filled quantity (0.08, not 0.1)
        reversal_order = order_calls[2]
        assert float(reversal_order["quantity"]) == 0.08

    @pytest.mark.asyncio
    async def test_active_pair_exists_validation(self):
        """Test that entry is rejected if active pair already exists."""
        mock_client = AsyncMock()
        engine = ExecutionEngine(binance_client=mock_client)

        signal = StrategySignal(
            strategy_name="pairs_trading",
            symbol="BTCUSDT",
            signal_type=SignalType.PAIR_ENTRY,
            timestamp=datetime.utcnow(),
            pair_id="test-pair-006",
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        # Mock database: active pair already exists
        with patch.object(
            ActivePairsCRUD, "check_active_pair_exists", return_value=True
        ):
            result = await engine.execute_pair_signal(signal)

        assert result.success is False
        assert "active pair already exists" in result.error_message.lower()
        assert mock_client.place_order.call_count == 0  # No orders placed
