"""SymbolRegistry — single source of truth for required trading symbols.

Publishes symbol changes to Redis Streams:
- ``symbols:added``   → {"data": '{"symbols": ["BTCUSDT"]}'}
- ``symbols:removed`` → {"data": '{"symbols": ["SOLUSDT"]}'}

Consumes position updates from ``executed_trades`` to keep symbol set in sync.
Components own their own RedisStreamConsumers and subscribe to these streams.
"""

import json
from typing import Optional, Set

from src.data_operations.discovered_pairs import DiscoveredPairCRUD
from src.data_operations.positions import PositionCRUD
from src.domain import Position
from src.infra.db import DatabasePool
from src.streams.consumer import BaseConsumer
from src.streams.publisher import BasePublisher
from src.trade_manager import TRADES_STREAM
from src.utils.logging import logger


class SymbolRegistry:
    """Owns the canonical symbol set and publishes delta events to Redis Streams."""

    def __init__(
        self,
        db_pool: DatabasePool,
        publisher: BasePublisher,
        consumer: Optional[BaseConsumer] = None,
    ):
        self._position_crud = PositionCRUD(db_pool)
        self._discovered_pair_crud = DiscoveredPairCRUD(db_pool)
        self._publisher = publisher
        self._consumer = consumer
        self._current_set: Set[str] = set()
        if self._consumer:
            self._consumer.parser = lambda data: Position(**json.loads(data["data"]))
            self._consumer.register_callback(TRADES_STREAM, self._on_position_update)

    async def build(self) -> None:
        """Compute the initial canonical set. Does NOT publish."""
        self._current_set = await self._compute_required_symbols()
        logger.info(
            f"SymbolRegistry built with {len(self._current_set)} symbol(s): "
            f"{sorted(self._current_set) or 'none'}"
        )

    def get_symbols(self) -> Set[str]:
        return self._current_set.copy()

    async def _on_position_update(self, position: Position) -> None:
        """Handle position updates from TRADES_STREAM.

        Routes to on_position_opened or on_position_closed based on status.
        """
        symbols = [leg.symbol for leg in position.legs]
        if position.status in ("OPEN", "PARTIALLY_FILLED"):
            logger.debug(f"Trade stream: position opened with symbols: {symbols}")
            await self.on_position_opened(symbols)
        elif position.status in ("CLOSED", "FAILED"):
            logger.debug(f"Trade stream: position closed with symbols: {symbols}")
            await self.on_position_closed(symbols)

    async def on_position_opened(self, symbols: list[str]) -> None:
        logger.debug(f"Position opened with symbols: {symbols}")
        await self._recompute_and_emit()

    async def on_position_closed(self, symbols: list[str]) -> None:
        logger.debug(f"Position closed with symbols: {symbols}")
        await self._recompute_and_emit()

    async def on_discovery_run(self) -> None:
        logger.debug("Discovery run completed, recomputing symbols")
        await self._recompute_and_emit()

    def start_listening(self) -> None:
        """Start consuming from TRADES_STREAM."""
        if not self._consumer:
            logger.warning("SymbolRegistry has no consumer; cannot start listening.")
            return
        self._consumer.start()
        logger.info("SymbolRegistry started listening for trade updates.")

    def stop_listening(self) -> None:
        """Stop consuming from TRADES_STREAM."""
        if not self._consumer:
            return
        self._consumer.stop()
        logger.info("SymbolRegistry stopped listening for trade updates.")

    async def _recompute_and_emit(self) -> None:
        new_set = await self._compute_required_symbols()
        added = new_set - self._current_set
        removed = self._current_set - new_set
        self._current_set = new_set

        if added:
            await self._publish("symbols:added", added)
        if removed:
            await self._publish("symbols:removed", removed)

        if added or removed:
            logger.info(
                f"SymbolRegistry updated: +{len(added)} / -{len(removed)}. "
                f"Total: {len(self._current_set)}"
            )

    async def _compute_required_symbols(self) -> Set[str]:
        try:
            open_syms = set(await self._position_crud.get_active_symbols())
        except Exception as e:
            logger.warning(f"Failed to query open position symbols: {e}")
            open_syms = set()
        try:
            discovery_syms = set(await self._discovered_pair_crud.get_active_symbols())
        except Exception as e:
            logger.warning(f"Failed to query discovery symbols: {e}")
            discovery_syms = set()
        return open_syms | discovery_syms

    async def _publish(self, stream: str, symbols: Set[str]) -> None:
        payload = json.dumps({"symbols": sorted(symbols)})
        try:
            await self._publisher.publish(stream, {"data": payload})
        except Exception as e:
            logger.error(f"Failed to publish to {stream}: {e}")
