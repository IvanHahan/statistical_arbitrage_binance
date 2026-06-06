"""Unit tests for SymbolRegistry.

Tests cover:
- build() computes correct union of open position + discovery symbols
- build() does NOT publish to Redis
- _recompute_and_emit() publishes only net changes via RedisPublisher
- on_position_opened/closed triggers recompute
- on_discovery_completed triggers recompute
- Redis publish failures are isolated
"""

import json
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.symbol_registry.registry import SymbolRegistry


@pytest.fixture
def mock_db_pool():
    return MagicMock()


@pytest.fixture
def mock_publisher():
    pub = AsyncMock()
    pub.publish = AsyncMock(return_value="test-id")
    return pub


@pytest.fixture
def registry(mock_db_pool, mock_publisher):
    return SymbolRegistry(db_pool=mock_db_pool, publisher=mock_publisher)


@contextmanager
def _patch_queries(open_symbols=None, discovery_symbols=None):
    open_symbols = open_symbols or []
    discovery_symbols = discovery_symbols or []
    with (
        patch(
            "src.symbol_registry.registry.PositionCRUD.get_active_symbols",
            AsyncMock(return_value=open_symbols),
        ),
        patch(
            "src.symbol_registry.registry.DiscoveredPairCRUD.get_active_symbols",
            AsyncMock(return_value=discovery_symbols),
        ),
    ):
        yield


@pytest.mark.asyncio
async def test_build_computes_union_of_sources(registry, mock_publisher):
    with _patch_queries(
        open_symbols=["BTCUSDT"],
        discovery_symbols=["ETHUSDT", "SOLUSDT"],
    ):
        await registry.build()

    assert registry.get_symbols() == {"BTCUSDT", "ETHUSDT", "SOLUSDT"}


@pytest.mark.asyncio
async def test_build_does_not_publish(registry, mock_publisher):
    with _patch_queries(
        open_symbols=["BTCUSDT"],
        discovery_symbols=["ETHUSDT"],
    ):
        await registry.build()

    mock_publisher.publish.assert_not_called()


@pytest.mark.asyncio
async def test_build_empty_set(registry, mock_publisher):
    with _patch_queries(open_symbols=[], discovery_symbols=[]):
        await registry.build()

    mock_publisher.publish.assert_not_called()
    assert registry.get_symbols() == set()


@pytest.mark.asyncio
async def test_build_is_idempotent(registry, mock_publisher):
    with _patch_queries(open_symbols=["BTCUSDT"], discovery_symbols=[]):
        await registry.build()
        await registry.build()

    mock_publisher.publish.assert_not_called()


@pytest.mark.asyncio
async def test_recompute_emits_added_for_net_new(registry, mock_publisher):
    with _patch_queries(open_symbols=["BTCUSDT"], discovery_symbols=[]):
        await registry.build()

    mock_publisher.publish.reset_mock()
    from src.domain import Position, PositionLeg

    position = Position(
        id="pos-1",
        strategy_type="pairs_strategy",
        status="OPEN",
        legs=[
            PositionLeg(
                id="l1",
                symbol="ETHUSDT",
                side="LONG",
                quantity=1.0,
                entry_price=100.0,
                expected_entry_price=100.0,
            )
        ],
    )
    with _patch_queries(open_symbols=["BTCUSDT", "ETHUSDT"], discovery_symbols=[]):
        await registry.on_position_opened(position)

    mock_publisher.publish.assert_called_once()
    stream, data = mock_publisher.publish.call_args[0]
    assert stream == "symbols:added"
    assert json.loads(data["data"])["symbols"] == ["ETHUSDT"]


@pytest.mark.asyncio
async def test_recompute_emits_removed_for_truly_unused(registry, mock_publisher):
    with _patch_queries(open_symbols=["BTCUSDT", "ETHUSDT"], discovery_symbols=[]):
        await registry.build()

    mock_publisher.publish.reset_mock()
    from src.domain import Position, PositionLeg

    position = Position(
        id="pos-1",
        strategy_type="pairs_strategy",
        status="CLOSED",
        legs=[
            PositionLeg(
                id="l1",
                symbol="ETHUSDT",
                side="LONG",
                quantity=1.0,
                entry_price=100.0,
                expected_entry_price=100.0,
            )
        ],
    )
    with _patch_queries(open_symbols=["BTCUSDT"], discovery_symbols=[]):
        await registry.on_position_closed(position)

    mock_publisher.publish.assert_called_once()
    stream, _ = mock_publisher.publish.call_args[0]
    assert stream == "symbols:removed"


@pytest.mark.asyncio
async def test_recompute_no_emit_when_no_net_change(registry, mock_publisher):
    with _patch_queries(open_symbols=["BTCUSDT"], discovery_symbols=["ETHUSDT"]):
        await registry.build()

    mock_publisher.publish.reset_mock()
    with _patch_queries(open_symbols=["BTCUSDT"], discovery_symbols=["ETHUSDT"]):
        await registry.on_discovery_completed({})

    mock_publisher.publish.assert_not_called()


@pytest.mark.asyncio
async def test_recompute_handles_simultaneous_add_and_remove(registry, mock_publisher):
    with _patch_queries(open_symbols=["BTCUSDT"], discovery_symbols=[]):
        await registry.build()

    mock_publisher.publish.reset_mock()
    with _patch_queries(open_symbols=["ETHUSDT"], discovery_symbols=[]):
        await registry.on_discovery_completed({})

    calls = mock_publisher.publish.call_args_list
    assert len(calls) == 2
    streams = {calls[0][0][0], calls[1][0][0]}
    assert streams == {"symbols:added", "symbols:removed"}


@pytest.mark.asyncio
async def test_on_position_opened_triggers_recompute(registry, mock_publisher):
    with _patch_queries(open_symbols=[], discovery_symbols=[]):
        await registry.build()

    mock_publisher.publish.reset_mock()
    from src.domain import Position, PositionLeg

    position = Position(
        id="pos-1",
        strategy_type="pairs_strategy",
        status="OPEN",
        legs=[
            PositionLeg(
                id="l1",
                symbol="BTCUSDT",
                side="LONG",
                quantity=1.0,
                entry_price=100.0,
                expected_entry_price=100.0,
            )
        ],
    )
    with _patch_queries(open_symbols=["BTCUSDT"], discovery_symbols=[]):
        await registry.on_position_opened(position)

    mock_publisher.publish.assert_called_once()
    stream, _ = mock_publisher.publish.call_args[0]
    assert stream == "symbols:added"


@pytest.mark.asyncio
async def test_on_position_closed_triggers_recompute(registry, mock_publisher):
    with _patch_queries(open_symbols=["BTCUSDT"], discovery_symbols=[]):
        await registry.build()

    mock_publisher.publish.reset_mock()
    from src.domain import Position, PositionLeg

    position = Position(
        id="pos-1",
        strategy_type="pairs_strategy",
        status="CLOSED",
        legs=[
            PositionLeg(
                id="l1",
                symbol="BTCUSDT",
                side="LONG",
                quantity=1.0,
                entry_price=100.0,
                expected_entry_price=100.0,
            )
        ],
    )
    with _patch_queries(open_symbols=[], discovery_symbols=[]):
        await registry.on_position_closed(position)

    mock_publisher.publish.assert_called_once()
    stream, _ = mock_publisher.publish.call_args[0]
    assert stream == "symbols:removed"


@pytest.mark.asyncio
async def test_on_discovery_completed_triggers_recompute(registry, mock_publisher):
    with _patch_queries(open_symbols=["BTCUSDT"], discovery_symbols=[]):
        await registry.build()

    mock_publisher.publish.reset_mock()
    with _patch_queries(open_symbols=["BTCUSDT"], discovery_symbols=["ETHUSDT"]):
        await registry.on_discovery_completed({})

    mock_publisher.publish.assert_called_once()
    stream, data = mock_publisher.publish.call_args[0]
    assert stream == "symbols:added"
    assert json.loads(data["data"])["symbols"] == ["ETHUSDT"]


@pytest.mark.asyncio
async def test_compute_handles_db_errors_gracefully(registry, mock_publisher):
    with (
        patch(
            "src.symbol_registry.registry.PositionCRUD.get_active_symbols",
            AsyncMock(side_effect=Exception("DB down")),
        ),
        patch(
            "src.symbol_registry.registry.DiscoveredPairCRUD.get_active_symbols",
            AsyncMock(side_effect=Exception("DB down")),
        ),
    ):
        await registry.build()

    assert registry.get_symbols() == set()
    mock_publisher.publish.assert_not_called()


@pytest.mark.asyncio
async def test_publish_failure_isolated(registry, mock_publisher):
    with _patch_queries(open_symbols=["BTCUSDT"], discovery_symbols=[]):
        await registry.build()

    mock_publisher.publish = AsyncMock(side_effect=Exception("Redis disconnected"))

    from src.domain import Position, PositionLeg

    position = Position(
        id="pos-1",
        strategy_type="pairs_strategy",
        status="OPEN",
        legs=[
            PositionLeg(
                id="l1",
                symbol="ETHUSDT",
                side="LONG",
                quantity=1.0,
                entry_price=100.0,
                expected_entry_price=100.0,
            )
        ],
    )
    with _patch_queries(open_symbols=["BTCUSDT", "ETHUSDT"], discovery_symbols=[]):
        await registry.on_position_opened(position)

    assert registry.get_symbols() == {"BTCUSDT", "ETHUSDT"}


def test_get_symbols_returns_copy(registry):
    registry._current_set = {"BTCUSDT", "ETHUSDT"}
    result = registry.get_symbols()
    assert result == {"BTCUSDT", "ETHUSDT"}
    result.add("SOLUSDT")
    assert registry._current_set == {"BTCUSDT", "ETHUSDT"}


@pytest.mark.asyncio
async def test_on_pairs_deleted_triggers_recompute(registry, mock_publisher):
    """pairs:deleted event should trigger _recompute_and_emit()."""
    with _patch_queries(open_symbols=["BTCUSDT"], discovery_symbols=[]):
        await registry.build()

    mock_publisher.publish.reset_mock()
    with _patch_queries(open_symbols=[], discovery_symbols=[]):
        await registry.on_pairs_deleted(
            {
                "strategy_name": "pairs_strategy",
                "deleted_pairs": [["BTCUSDT", "ETHUSDT"]],
            }
        )

    mock_publisher.publish.assert_called_once()
    stream, _ = mock_publisher.publish.call_args[0]
    assert stream == "symbols:removed"
