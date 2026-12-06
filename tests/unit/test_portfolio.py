"""Unit tests for the portfolio statistics function."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.domain import AccountInfo, Position, PositionLeg
from src.services.portfolio import configure_portfolio, get_portfolio_statistics


@pytest.fixture(autouse=True)
def _reset_portfolio_config():
    """Reset the module-level state before every test."""
    import src.services.portfolio as _portfolio

    _portfolio._client = None
    _portfolio._position_crud = None
    yield
    _portfolio._client = None
    _portfolio._position_crud = None


def _make_position(
    position_id: str,
    strategy_type: str,
    symbol: str,
    side: str,
    unrealized_pnl: float = 0.0,
    realized_pnl: float = 0.0,
    status: str = "OPEN",
) -> Position:
    return Position(
        id=position_id,
        strategy_type=strategy_type,
        status=status,  # type: ignore[arg-type]
        legs=[
            PositionLeg(
                id=f"leg-{position_id}",
                symbol=symbol,
                side=side,  # type: ignore[arg-type]
                expected_entry_price=100.0,
                entry_price=100.0,
                quantity=1.0,
            )
        ],
        total_unrealized_pnl=unrealized_pnl,
        total_realized_pnl=realized_pnl,
        total_expected_pnl=0.0,
    )


@pytest.mark.asyncio
async def test_get_portfolio_statistics_computes_aggregates():
    """The function sums PnL per strategy and symbol."""
    client = MagicMock()
    client.account_info = AsyncMock(
        return_value=AccountInfo(
            total_initial_margin=0.0,
            total_maint_margin=0.0,
            total_wallet_balance=0.0,
            total_unrealized_profit=10.0,
            total_margin_balance=0.0,
            total_position_initial_margin=0.0,
            total_open_order_initial_margin=0.0,
            total_cross_wallet_balance=0.0,
            total_cross_un_pnl=0.0,
            available_balance=0.0,
            max_withdraw_amount=0.0,
            positions=[],
        )
    )

    crud = MagicMock()
    crud.get_all_active_positions = AsyncMock(
        return_value=[
            _make_position("p1", "basket", "BTCUSDT", "LONG", unrealized_pnl=5.0),
            _make_position("p2", "trend", "ETHUSDT", "SHORT", unrealized_pnl=-2.0),
        ]
    )
    crud.get_all_closed_positions = AsyncMock(
        return_value=[
            _make_position(
                "p3", "basket", "BTCUSDT", "LONG", realized_pnl=3.0, status="CLOSED"
            ),
            _make_position(
                "p4", "trend", "SOLUSDT", "LONG", realized_pnl=-4.0, status="CLOSED"
            ),
        ]
    )
    crud.get_strategies = AsyncMock(return_value=["basket", "trend"])
    crud.get_traded_symbols = AsyncMock(return_value=["BTCUSDT", "ETHUSDT", "SOLUSDT"])

    configure_portfolio(client, crud)
    stats = await get_portfolio_statistics()

    assert stats["exchange_unrealized_profit"] == 10.0
    assert stats["total_unrealized_pnl"] == 3.0
    assert stats["total_realized_pnl"] == -1.0
    assert stats["total_realized_profit"] == 3.0
    assert stats["total_realized_loss"] == -4.0

    assert stats["per_strategy"]["basket"]["unrealized_pnl"] == 5.0
    assert stats["per_strategy"]["basket"]["realized_pnl"] == 3.0
    assert stats["per_strategy"]["trend"]["unrealized_pnl"] == -2.0
    assert stats["per_strategy"]["trend"]["realized_pnl"] == -4.0

    assert stats["per_symbol"]["BTCUSDT"]["unrealized_pnl"] == 5.0
    assert stats["per_symbol"]["BTCUSDT"]["realized_pnl"] == 3.0
    assert stats["per_symbol"]["ETHUSDT"]["unrealized_pnl"] == -2.0
    assert stats["per_symbol"]["SOLUSDT"]["realized_pnl"] == -4.0


@pytest.mark.asyncio
async def test_get_portfolio_statistics_without_configuration_raises():
    """Calling the function before configure_portfolio raises RuntimeError."""
    with pytest.raises(RuntimeError, match="Portfolio statistics not configured"):
        await get_portfolio_statistics()
