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
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.data.operations import ActivePairsCRUD
from src.execution.execution_engine_spot import (
    ExecutionConfig,
    ExecutionEngine,
    ExecutionResult,
)
from src.risk.risk_manager import RiskValidationResult
from src.strategies.base_strategy import PairLeg, SignalType, StrategySignal


@pytest.fixture
def mock_config():
    """Create a mock ExecutionConfig for tests."""
    return ExecutionConfig(
        order_timeout_seconds=10,
        poll_interval_ms=100,
        max_order_retries=3,
        use_market_orders=False,
        margin_enabled=True,
        position_size_usd=1000.0,
    )


@pytest.fixture
def mock_risk_manager():
    """Create a mock RiskManager for tests."""
    risk_manager = MagicMock()

    # Return a proper RiskValidationResult object (synchronous, not async)
    risk_manager.validate_signal.return_value = RiskValidationResult(
        approved=True,
        violations=[],
        required_position_size=1000.0,
        available_capital=10000.0,
        risk_score=0.5,
        reasons=[],
    )
    return risk_manager


class TestPairExecutionSuccess:
    """Test successful pair execution scenarios."""

    @pytest.mark.asyncio
    async def test_successful_pair_entry(self, mock_config, mock_risk_manager):
        """Test successful entry with both legs filling."""
        # Mock binance client
        mock_client = AsyncMock()

        engine = ExecutionEngine(
            binance_client=mock_client,
            risk_manager=mock_risk_manager,
            config=mock_config,
        )

        # Mock the place_order method on the engine
        place_order_calls = []

        async def mock_place_order(order):
            place_order_calls.append(order)
            return ExecutionResult(
                success=True,
                order_id=f"order-{len(place_order_calls)}",
                client_order_id=order.client_order_id,
                status="FILLED",
                filled_amount=order.amount or 1.0,
                average_price=50000.0,
                latency_ms=100.0,
                correlation_id=order.correlation_id,
            )

        engine.place_order = mock_place_order

        signal = StrategySignal(
            signal=SignalType.PAIR_ENTRY,
            pair=("BTCUSDT", "ETHUSDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.9,
            pair_id="test-pair-001",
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

        assert result.success is True
        assert result.correlation_id == "test-pair-001"
        assert len(place_order_calls) == 2  # Both legs placed

    @pytest.mark.asyncio
    async def test_successful_pair_exit(self, mock_config, mock_risk_manager):
        """Test successful exit (close both legs)."""
        # Mock binance client
        mock_client = AsyncMock()

        engine = ExecutionEngine(
            binance_client=mock_client,
            risk_manager=mock_risk_manager,
            config=mock_config,
        )

        # Mock the place_order method
        place_order_calls = []

        async def mock_place_order(order):
            place_order_calls.append(order)
            return ExecutionResult(
                success=True,
                order_id=f"order-{len(place_order_calls)}",
                client_order_id=order.client_order_id,
                status="FILLED",
                filled_amount=order.amount or 1.0,
                average_price=50000.0,
                latency_ms=100.0,
                correlation_id=order.correlation_id,
            )

        engine.place_order = mock_place_order

        signal = StrategySignal(
            signal=SignalType.PAIR_EXIT,
            pair=("BTCUSDT", "ETHUSDT"),
            z_score=0.2,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.9,
            pair_id="test-pair-001",
            leg1=PairLeg(symbol="BTCUSDT", side="SELL", quantity=0.1),  # Closing BUY
            leg2=PairLeg(symbol="ETHUSDT", side="BUY", quantity=3.0),  # Closing SELL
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
        assert len(place_order_calls) == 2  # Both closing legs placed


class TestPairExecutionRollback:
    """Test pair execution rollback scenarios."""

    @pytest.mark.asyncio
    async def test_leg2_fails_triggers_reversal(self, mock_config, mock_risk_manager):
        """Test that leg2 failure triggers immediate leg1 reversal."""
        # Mock binance client
        mock_client = AsyncMock()

        engine = ExecutionEngine(
            binance_client=mock_client,
            risk_manager=mock_risk_manager,
            config=mock_config,
        )

        # Mock place_order to track calls and simulate failure patterns
        order_calls = []

        async def mock_place_order(order):
            order_calls.append(order)
            if len(order_calls) == 1:
                # Leg 1 succeeds
                return ExecutionResult(
                    success=True,
                    order_id="111",
                    client_order_id=order.client_order_id,
                    status="FILLED",
                    filled_amount=0.1,
                    average_price=50000.0,
                    latency_ms=100.0,
                    correlation_id=order.correlation_id,
                )
            elif len(order_calls) == 2:
                # Leg 2 fails
                raise Exception("Insufficient balance for leg2")
            else:
                # Reversal order succeeds
                return ExecutionResult(
                    success=True,
                    order_id="reversal-111",
                    client_order_id=order.client_order_id,
                    status="FILLED",
                    filled_amount=0.1,
                    average_price=50000.0,
                    latency_ms=100.0,
                    correlation_id=order.correlation_id,
                )

        engine.place_order = mock_place_order

        signal = StrategySignal(
            signal=SignalType.PAIR_ENTRY,
            pair=("BTCUSDT", "ETHUSDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.9,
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
        assert order_calls[2].side == "SELL"  # Opposite of BUY
        assert order_calls[2].symbol == "BTCUSDT"

    @pytest.mark.asyncio
    async def test_both_legs_fail_no_reversal(self, mock_config, mock_risk_manager):
        """Test that both legs failing doesn't trigger reversal."""
        # Mock binance client
        mock_client = AsyncMock()

        engine = ExecutionEngine(
            binance_client=mock_client,
            risk_manager=mock_risk_manager,
            config=mock_config,
        )

        # Mock place_order to always fail
        order_calls = []

        async def mock_place_order(order):
            order_calls.append(order)
            raise Exception("Insufficient balance")

        engine.place_order = mock_place_order

        signal = StrategySignal(
            signal=SignalType.PAIR_ENTRY,
            pair=("BTCUSDT", "ETHUSDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.9,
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
        assert len(order_calls) == 1  # Only leg1 attempted, no reversal

    @pytest.mark.asyncio
    async def test_reversal_failure_critical_alert(
        self, mock_config, mock_risk_manager
    ):
        """Test that reversal failure is logged critically."""
        # Mock binance client
        mock_client = AsyncMock()

        engine = ExecutionEngine(
            binance_client=mock_client,
            risk_manager=mock_risk_manager,
            config=mock_config,
        )

        # Mock place_order with failure patterns
        order_calls = []

        async def mock_place_order(order):
            order_calls.append(order)
            if len(order_calls) == 1:
                # Leg 1 succeeds
                return ExecutionResult(
                    success=True,
                    order_id="111",
                    client_order_id=order.client_order_id,
                    status="FILLED",
                    filled_amount=0.1,
                    average_price=50000.0,
                    latency_ms=100.0,
                    correlation_id=order.correlation_id,
                )
            elif len(order_calls) == 2:
                # Leg 2 fails
                raise Exception("Leg2 failed")
            else:
                # Reversal also fails (CRITICAL!)
                raise Exception("Reversal order failed - manual intervention required")

        engine.place_order = mock_place_order

        signal = StrategySignal(
            signal=SignalType.PAIR_ENTRY,
            pair=("BTCUSDT", "ETHUSDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.9,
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

            # Verify critical error was logged (check if critical() was called at all)
            # The reversal attempt should trigger the third place_order call which fails
            # This should log a critical message about reversal failure
            assert len(order_calls) == 3  # leg1 + leg2 + reversal_attempt
            assert (
                mock_logger.critical.called
            ), "Expected logger.critical() to be called"
            # Check the message contains key info about reversal failure
            critical_calls = [str(call) for call in mock_logger.critical.call_args_list]
            assert any(
                "REVERSAL FAILED" in str(call) or "Manual intervention" in str(call)
                for call in critical_calls
            ), f"Critical calls: {critical_calls}"

        assert result.success is False
        assert len(order_calls) == 3  # leg1 + leg2 + reversal_attempt


class TestPairExecutionConcurrency:
    """Test concurrent pair execution scenarios."""

    @pytest.mark.asyncio
    async def test_concurrent_pair_attempts_only_one_succeeds(
        self, mock_config, mock_risk_manager
    ):
        """Test that only one of concurrent pair attempts succeeds."""
        # Mock binance client
        mock_client = AsyncMock()

        engine1 = ExecutionEngine(
            binance_client=mock_client,
            risk_manager=mock_risk_manager,
            config=mock_config,
        )
        engine2 = ExecutionEngine(
            binance_client=mock_client,
            risk_manager=mock_risk_manager,
            config=mock_config,
        )

        # Mock place_order for both engines
        async def mock_place_order(order):
            return ExecutionResult(
                success=True,
                order_id="111",
                client_order_id=order.client_order_id,
                status="FILLED",
                filled_amount=order.amount or 1.0,
                average_price=50000.0,
                latency_ms=100.0,
                correlation_id=order.correlation_id,
            )

        engine1.place_order = mock_place_order
        engine2.place_order = mock_place_order

        signal1 = StrategySignal(
            signal=SignalType.PAIR_ENTRY,
            pair=("BTCUSDT", "ETHUSDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.9,
            pair_id="concurrent-pair-001",
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        signal2 = StrategySignal(
            signal=SignalType.PAIR_ENTRY,
            pair=("BTCUSDT", "ETHUSDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.9,
            pair_id="concurrent-pair-002",
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        # Mock database check: first succeeds, second fails
        check_calls = [False, True]  # First check: no pair, second check: pair exists

        def mock_check(*args, **kwargs):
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
    async def test_partial_fill_quantity_used_for_reversal(
        self, mock_config, mock_risk_manager
    ):
        """Test that reversal uses actual filled quantity, not requested quantity."""
        # Mock binance client
        mock_client = AsyncMock()

        engine = ExecutionEngine(
            binance_client=mock_client,
            risk_manager=mock_risk_manager,
            config=mock_config,
        )

        # Mock place_order with partial fill
        order_calls = []

        async def mock_place_order(order):
            order_calls.append(order)
            if len(order_calls) == 1:
                # Leg 1 partially fills (requested 0.1, got 0.08)
                return ExecutionResult(
                    success=True,
                    order_id="111",
                    client_order_id=order.client_order_id,
                    status="FILLED",
                    filled_amount=0.08,  # Partial fill
                    average_price=50000.0,
                    latency_ms=100.0,
                    correlation_id=order.correlation_id,
                )
            elif len(order_calls) == 2:
                # Leg 2 fails
                raise Exception("Leg2 failed")
            else:
                # Reversal order
                return ExecutionResult(
                    success=True,
                    order_id="reversal-111",
                    client_order_id=order.client_order_id,
                    status="FILLED",
                    filled_amount=0.08,
                    average_price=50000.0,
                    latency_ms=100.0,
                    correlation_id=order.correlation_id,
                )

        engine.place_order = mock_place_order

        signal = StrategySignal(
            signal=SignalType.PAIR_ENTRY,
            pair=("BTCUSDT", "ETHUSDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.9,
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
        assert reversal_order.amount == 0.08

    @pytest.mark.asyncio
    async def test_active_pair_exists_validation(self, mock_config, mock_risk_manager):
        """Test that entry is rejected if active pair already exists."""
        mock_client = AsyncMock()
        engine = ExecutionEngine(
            binance_client=mock_client,
            risk_manager=mock_risk_manager,
            config=mock_config,
        )

        signal = StrategySignal(
            signal=SignalType.PAIR_ENTRY,
            pair=("BTCUSDT", "ETHUSDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.9,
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
        assert "active pair already exists" in result.error.lower()


class TestPortfolioManagerIntegration:
    """Test ExecutionEngine integration with PortfolioManager."""

    @pytest.mark.asyncio
    async def test_portfolio_manager_records_pair_entry(
        self, mock_config, mock_risk_manager
    ):
        """Test portfolio manager is called after successful pair entry."""
        mock_client = AsyncMock()
        mock_portfolio = AsyncMock()

        engine = ExecutionEngine(
            binance_client=mock_client,
            risk_manager=mock_risk_manager,
            config=mock_config,
            portfolio_manager=mock_portfolio,
        )

        # Mock place_order
        async def mock_place_order(order):
            return ExecutionResult(
                success=True,
                order_id=f"order-{order.symbol}",
                client_order_id=order.client_order_id,
                status="FILLED",
                filled_amount=order.amount or 1.0,
                average_price=50000.0,
                latency_ms=100.0,
                correlation_id=order.correlation_id,
            )

        engine.place_order = mock_place_order

        signal = StrategySignal(
            signal=SignalType.PAIR_ENTRY,
            pair=("BTCUSDT", "ETHUSDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.9,
            pair_id="test-pair-portfolio-1",
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        with (
            patch.object(
                ActivePairsCRUD, "check_active_pair_exists", return_value=False
            ),
            patch.object(ActivePairsCRUD, "create_active_pair", return_value=True),
        ):
            result = await engine.execute_pair_signal(signal)

        # Verify execution succeeded
        assert result.success is True

        # Verify portfolio manager was called with correct parameters
        mock_portfolio.record_pair_entry.assert_called_once()
        call_args = mock_portfolio.record_pair_entry.call_args

        assert call_args.kwargs["pair_id"] == "test-pair-portfolio-1"
        assert call_args.kwargs["symbol1"] == "BTCUSDT"
        assert call_args.kwargs["symbol2"] == "ETHUSDT"
        assert call_args.kwargs["leg1_side"] == "BUY"
        assert call_args.kwargs["leg2_side"] == "SELL"
        assert call_args.kwargs["z_score_entry"] == 2.5
        assert call_args.kwargs["correlation_entry"] == 0.85

    @pytest.mark.asyncio
    async def test_portfolio_manager_records_pair_exit(
        self, mock_config, mock_risk_manager
    ):
        """Test portfolio manager is called after successful pair exit."""
        mock_client = AsyncMock()
        mock_portfolio = AsyncMock()

        engine = ExecutionEngine(
            binance_client=mock_client,
            risk_manager=mock_risk_manager,
            config=mock_config,
            portfolio_manager=mock_portfolio,
        )

        # Mock place_order
        async def mock_place_order(order):
            return ExecutionResult(
                success=True,
                order_id=f"order-{order.symbol}",
                client_order_id=order.client_order_id,
                status="FILLED",
                filled_amount=order.amount or 1.0,
                average_price=50500.0,  # Exit at higher price
                latency_ms=100.0,
                correlation_id=order.correlation_id,
            )

        engine.place_order = mock_place_order

        signal = StrategySignal(
            signal=SignalType.PAIR_EXIT,
            pair=("BTCUSDT", "ETHUSDT"),
            z_score=0.3,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.9,
            pair_id="test-pair-portfolio-2",
            leg1=PairLeg(symbol="BTCUSDT", side="SELL", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="BUY", quantity=3.0),
        )

        # Mock active pair data
        mock_pair_data = {
            "pair_id": "test-pair-portfolio-2",
            "symbol1": "BTCUSDT",
            "symbol2": "ETHUSDT",
            "leg1_side": "BUY",
            "leg2_side": "SELL",
            "leg1_quantity": Decimal("0.1"),
            "leg2_quantity": Decimal("3.0"),
            "leg1_price": Decimal("50000.0"),
            "leg2_price": Decimal("3000.0"),
        }

        with (
            patch.object(
                ActivePairsCRUD, "get_active_pair_by_id", return_value=mock_pair_data
            ),
            patch.object(ActivePairsCRUD, "close_pair", return_value=True),
        ):
            result = await engine.execute_pair_signal(signal)

        # Verify execution succeeded
        assert result.success is True

        # Verify portfolio manager was called
        mock_portfolio.record_pair_exit.assert_called_once()
        call_args = mock_portfolio.record_pair_exit.call_args

        assert call_args.kwargs["pair_id"] == "test-pair-portfolio-2"
        assert "leg1_exit_price" in call_args.kwargs
        assert "leg2_exit_price" in call_args.kwargs
        # Verify prices were passed
        assert call_args.kwargs["leg1_exit_price"] == 50500.0
        assert call_args.kwargs["leg2_exit_price"] == 50500.0

    @pytest.mark.asyncio
    async def test_portfolio_manager_not_called_on_entry_failure(
        self, mock_config, mock_risk_manager
    ):
        """Test portfolio manager not called when pair entry fails."""
        mock_client = AsyncMock()
        mock_portfolio = AsyncMock()

        engine = ExecutionEngine(
            binance_client=mock_client,
            risk_manager=mock_risk_manager,
            config=mock_config,
            portfolio_manager=mock_portfolio,
        )

        # Mock place_order - leg1 succeeds, leg2 fails
        order_count = [0]

        async def mock_place_order(order):
            order_count[0] += 1
            if order_count[0] == 1:
                # Leg1 succeeds
                return ExecutionResult(
                    success=True,
                    order_id="order-1",
                    client_order_id=order.client_order_id,
                    status="FILLED",
                    filled_amount=0.1,
                    average_price=50000.0,
                    latency_ms=100.0,
                    correlation_id=order.correlation_id,
                )
            else:
                # Leg2 and reversal fail
                return ExecutionResult(
                    success=False,
                    error="Insufficient balance",
                    correlation_id=order.correlation_id,
                )

        engine.place_order = mock_place_order

        signal = StrategySignal(
            signal=SignalType.PAIR_ENTRY,
            pair=("BTCUSDT", "ETHUSDT"),
            z_score=2.5,
            correlation=0.85,
            timestamp=datetime.utcnow(),
            confidence=0.9,
            pair_id="test-pair-portfolio-3",
            leg1=PairLeg(symbol="BTCUSDT", side="BUY", quantity=0.1),
            leg2=PairLeg(symbol="ETHUSDT", side="SELL", quantity=3.0),
        )

        with patch.object(
            ActivePairsCRUD, "check_active_pair_exists", return_value=False
        ):
            result = await engine.execute_pair_signal(signal)

        # Verify execution failed
        assert result.success is False

        # Verify portfolio manager was NOT called
        mock_portfolio.record_pair_entry.assert_not_called()
