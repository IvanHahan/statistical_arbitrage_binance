"""Unit tests for open-position basket tracking on reload."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.basket_discovery.models import DiscoveredBasket
from src.domain import Position, PositionLeg
from src.services.basket_strategy_service import (
    BasketStrategyConfig,
    BasketStrategyService,
)
from tests.unit.trading_service_helpers import make_mock_event_bus_service


def _basket(
    assets: tuple[str, ...] = ("AMDUSDT", "EWYUSDT"),
    *,
    expired: bool = False,
) -> DiscoveredBasket:
    now = datetime.now(timezone.utc)
    return DiscoveredBasket(
        assets=assets,
        cointegrating_vector=(1.0, -1.0),
        spread_mean=0.1,
        spread_std=0.02,
        half_life_hours=4.0,
        trace_pvalue=0.01,
        correlation=0.9,
        discovered_at=now - timedelta(hours=3),
        expires_at=now - timedelta(hours=1) if expired else now + timedelta(hours=2),
        lookback_days=30,
    )


def _position(
    assets: tuple[str, ...],
    *,
    vector: tuple[float, ...] = (1.0, -1.0),
) -> Position:
    legs = [
        PositionLeg(
            symbol=sym,
            side="LONG" if i == 0 else "SHORT",
            quantity=1.0,
            entry_price=1.0,
            expected_entry_price=1.0,
        )
        for i, sym in enumerate(assets)
    ]
    return Position(
        id="pos-1",
        strategy_type="basket_strategy_2",
        status="OPEN",
        legs=legs,
        metadata={
            "basket_assets": list(assets),
            "cointegrating_vector": list(vector),
            "spread_mean": 0.1,
            "spread_std": 0.02,
        },
    )


def _service(crud: MagicMock, position_crud: MagicMock) -> BasketStrategyService:
    svc = BasketStrategyService(
        "basket_strategy_2",
        BasketStrategyConfig(),
        position_crud=position_crud,
        event_bus_service=make_mock_event_bus_service(),
        db_pool=MagicMock(),
    )
    svc._crud = crud
    return svc


@pytest.mark.asyncio
async def test_reload_keeps_expired_basket_tied_to_open_position():
    expired = _basket(expired=True)
    crud = MagicMock()
    crud.get_active_baskets = AsyncMock(return_value=[])
    crud.get_basket = AsyncMock(return_value=expired)
    position_crud = MagicMock()
    position_crud.get_active_positions = AsyncMock(
        return_value=[_position(expired.assets)]
    )

    svc = _service(crud, position_crud)
    await svc.reload_baskets()

    assert expired.assets in svc._baskets
    assert not svc.is_active(expired.assets)


@pytest.mark.asyncio
async def test_reload_synthesizes_exit_only_when_db_row_missing():
    assets = ("AMDUSDT", "EWYUSDT")
    crud = MagicMock()
    crud.get_active_baskets = AsyncMock(return_value=[])
    crud.get_basket = AsyncMock(return_value=None)
    position_crud = MagicMock()
    position_crud.get_active_positions = AsyncMock(return_value=[_position(assets)])

    svc = _service(crud, position_crud)
    await svc.reload_baskets()

    assert assets in svc._baskets
    basket = svc._baskets[assets]
    assert basket.cointegrating_vector == (1.0, -1.0)
    assert not svc.is_active(assets)
    assert "AMDUSDT" in svc.symbols
    assert "EWYUSDT" in svc.symbols


@pytest.mark.asyncio
async def test_reload_finds_db_row_when_asset_order_differs():
    db_basket = _basket(("AMDUSDT", "EWYUSDT"), expired=True)
    crud = MagicMock()
    crud.get_active_baskets = AsyncMock(return_value=[])
    crud.get_basket = AsyncMock(return_value=db_basket)
    position_crud = MagicMock()
    # Position metadata stores reverse order vs DB row.
    position_crud.get_active_positions = AsyncMock(
        return_value=[_position(("EWYUSDT", "AMDUSDT"), vector=(-1.0, 1.0))]
    )

    svc = _service(crud, position_crud)
    await svc.reload_baskets()

    crud.get_basket.assert_awaited_once()
    assert db_basket.assets in svc._baskets
    assert len(svc._baskets) == 1


@pytest.mark.asyncio
async def test_reload_skips_synthesize_without_vector_metadata():
    assets = ("AMDUSDT", "EWYUSDT")
    pos = _position(assets)
    del pos.metadata["cointegrating_vector"]

    crud = MagicMock()
    crud.get_active_baskets = AsyncMock(return_value=[])
    crud.get_basket = AsyncMock(return_value=None)
    position_crud = MagicMock()
    position_crud.get_active_positions = AsyncMock(return_value=[pos])

    svc = _service(crud, position_crud)
    await svc.reload_baskets()

    assert svc._baskets == {}
