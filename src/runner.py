"""FastAPI application entry point with health check endpoint."""

import asyncio
from typing import Any, Dict, Optional

from src.data_operations.discovered_pairs import DiscoveredPairCRUD
from src.execution import create_execution_engine
from src.infra.db import init_db
from src.infra.exchange import BinanceClient, BinanceWebSocketClientOff
from src.infra.redis_client import init_redis
from src.market_collector import MarketDataCollector
from src.pair_discovery import DiscoveryConfig, PairDiscoveryEngine
from src.pair_discovery.auto_scheduler import AutoDiscoveryScheduler
from src.pair_discovery.models import DiscoveredPair
from src.portfolio_manager import PortfolioManager
from src.position_manager import init_position_manager
from src.risk_manager import RiskManager
from src.strategies import get_strategy_class
from src.strategies.base_strategy import BaseStrategy
from src.strategies.multivariant_strategy import MultivariantStrategy
from src.streams.consumer import RedisStreamConsumer
from src.streams.publisher import RedisPublisher
from src.trade_manager import init_trade_manager
from src.utils.config import Settings
from src.utils.logging import logger


class Runner:
    def __init__(self, config: Settings):
        self.config = config
        self._base_db_name = config.database.name

        # Core resources
        self.db = init_db(config.database)
        self.redis = init_redis(config.redis)
        self.exchange_client = BinanceClient(config.binance_rest)
        self.exchange_ws_client = BinanceWebSocketClientOff(config.binance)

        # Managers
        self.position_manager = init_position_manager(
            config.position_manager, db_pool=self.db, redis_client=self.redis
        )
        self.market_collector = self._create_market_collector()
        self.strategies = self._create_strategies()
        self.trade_manager = self._create_trade_manager()
        self.risk_manager = self._create_risk_manager()
        self.portfolio_manager = self._create_portfolio_manager()
        self.auto_scheduler: Optional[AutoDiscoveryScheduler] = None
        self.discovered_pair_crud = DiscoveredPairCRUD(self.db)

    # ------------------------------------------------------------------
    # Initialization
    # ------------------------------------------------------------------

    async def initialize(self):
        await self.db.initialize()
        await self.redis.connect()

    # ------------------------------------------------------------------
    # Construction helpers
    # ------------------------------------------------------------------

    def _create_portfolio_manager(self) -> PortfolioManager:
        return PortfolioManager(
            client=self.exchange_client,
            position_manager=self.position_manager,
        )

    def _create_market_collector(self):
        return MarketDataCollector(
            self.config.market_collector,
            self.exchange_ws_client,
            RedisPublisher(self.redis),
        )

    def _create_strategies(self) -> Dict[str, BaseStrategy]:
        """Do NOT start them here — only construct instances."""
        return {
            name: get_strategy_class(name)(
                config=str_cfg,
                consumer=RedisStreamConsumer(self.redis),
                publisher=RedisPublisher(self.redis),
                position_manager=self.position_manager,
            )
            for name, str_cfg in self.config.strategies.items()
        }

    def _create_trade_manager(self):
        engine = create_execution_engine(
            config=self.config.execution,
            client=self.exchange_client,
        )

        tm = init_trade_manager(
            config=self.config.trade_manager,
            consumer=RedisStreamConsumer(self.redis, process_latest_only=False),
            publisher=RedisPublisher(self.redis),
            position_manager=self.position_manager,
            execution_engine=engine,
        )

        tm.register_strategies(list(self.strategies.keys()))
        return tm

    def _create_risk_manager(self):
        self.config.risk_manager.symbols = self.config.market_collector.symbols
        return RiskManager(
            config=self.config.risk_manager,
            position_manager=self.position_manager,
            consumer=RedisStreamConsumer(self.redis),
            publisher=RedisPublisher(self.redis),
        )

    # ------------------------------------------------------------------
    # Services (without strategies)
    # ------------------------------------------------------------------

    async def start(self):
        """
        Start everything EXCEPT strategies.
        Runner startup should NOT auto-start strategies.
        """
        await self.initialize()

        # Ensure we subscribe to symbols from open positions
        await self._sync_symbols_from_open_positions()

        await self.market_collector.start()

        # Load persisted discovered pairs for strategies in discovery mode
        await self._load_persisted_pairs()

        self.trade_manager.start_listening()
        self.risk_manager.start_listening()

        # Start auto-discovery scheduler if needed
        for name, strategy in self.strategies.items():
            if (
                hasattr(strategy, "config")
                and hasattr(strategy.config, "pair_source")
                and strategy.config.pair_source.auto_select
            ):
                if self.auto_scheduler is None:
                    self.auto_scheduler = AutoDiscoveryScheduler(self)
                logger.info(f"Auto-discovery enabled for strategy '{name}'")

        if self.auto_scheduler:
            self.auto_scheduler.start()

        logger.info("Core services started (no strategies).")

    async def _sync_symbols_from_open_positions(self) -> None:
        """Subscribe market collector and risk manager to symbols with open positions.

        On restart, open positions from previously-discovered pairs must still
        receive price ticks. This queries the database for all OPEN position
        legs and ensures their symbols are in the subscription list.

        Also reconstructs pair strategy pairs from open positions so exit logic
        continues to run for orphaned positions.
        """
        try:
            active_symbols = await self.position_manager.get_active_symbols()
            if not active_symbols:
                return

            config_symbols = set(self.config.market_collector.symbols)
            missing_symbols = [s for s in active_symbols if s not in config_symbols]

            if missing_symbols:
                logger.info(
                    f"Adding {len(missing_symbols)} symbol(s) from open positions: {missing_symbols}"
                )
                self.market_collector.add_symbols(missing_symbols)
                self.config.market_collector.symbols = list(
                    config_symbols | set(missing_symbols)
                )
                self.risk_manager.add_symbols(missing_symbols)

            # Reconstruct pairs from open positions for pair strategies
            active_positions = await self.position_manager.get_all_active_positions()
            for strategy_name, strategy in self.strategies.items():
                if not hasattr(strategy, "pairs") or not hasattr(strategy, "price_trackers"):
                    continue

                strategy_positions = [
                    pos for pos in active_positions
                    if pos.strategy_type == strategy_name
                ]

                added_pairs = []
                for position in strategy_positions:
                    if len(position.legs) != 2:
                        continue  # Only pair positions have 2 legs
                    pair = (position.legs[0].symbol, position.legs[1].symbol)
                    reverse_pair = (position.legs[1].symbol, position.legs[0].symbol)

                    if pair not in strategy.pairs and reverse_pair not in strategy.pairs:
                        strategy.pairs.append(pair)
                        added_pairs.append(pair)
                        logger.info(
                            f"Restored pair {pair[0]}/{pair[1]} to {strategy_name} "
                            f"from open position {position.id}"
                        )

                # Ensure price trackers exist for all symbols in restored pairs
                for pair in added_pairs:
                    for symbol in pair:
                        if symbol not in strategy.price_trackers:
                            from src.strategies.price_tracker import PriceTracker
                            strategy.price_trackers[symbol] = PriceTracker(
                                strategy.config.price_tracker
                            )
                            if hasattr(strategy, "consumer") and strategy.consumer:
                                stream_key = f"{strategy.config.stream_prefix}:{symbol}"
                                strategy.consumer.register_callback(
                                    stream_key, strategy.on_tick
                                )

                # Initialize timing state for restored pairs
                if added_pairs and hasattr(strategy, "_last_entry_time"):
                    import time
                    for pair in added_pairs:
                        strategy._last_entry_time[pair] = 0.0
                        strategy.last_log_time[pair] = {
                            "market": 0,
                            "insufficient_data": 0,
                            "exit_eval": 0,
                            "entry_eval": 0,
                        }

                if added_pairs:
                    logger.info(
                        f"{strategy_name}: restored {len(added_pairs)} pair(s) from open positions"
                    )
        except Exception as e:
            logger.warning(f"Failed to sync symbols from open positions: {e}")

    async def _remove_obsolete_symbols(self) -> None:
        """Remove symbols no longer needed by any strategy pair or open position.

        Collects all symbols required by:
        1. All strategies' current pairs (including retained pairs with open positions)
        2. All open positions across all strategies

        Any symbol in the market collector not in this set is removed from
        both the market collector and the risk manager.
        """
        # Collect symbols needed by all strategies
        needed_symbols = set()
        for strategy in self.strategies.values():
            if hasattr(strategy, "pairs"):
                for pair in strategy.pairs:
                    needed_symbols.add(pair[0])
                    needed_symbols.add(pair[1])

        # Collect symbols from all open positions
        try:
            active_positions = await self.position_manager.get_all_active_positions()
            for position in active_positions:
                for leg in position.legs:
                    needed_symbols.add(leg.symbol)
        except Exception as e:
            logger.warning(f"Failed to query active positions for symbol cleanup: {e}")
            return  # Don't remove anything if we can't verify open positions

        # Compute obsolete symbols
        current_symbols = set(self.config.market_collector.symbols)
        obsolete = list(current_symbols - needed_symbols)

        if not obsolete:
            return

        logger.info(
            f"Removing obsolete symbols: {obsolete}. "
            f"Needed: {sorted(needed_symbols)}"
        )

        self.market_collector.remove_symbols(obsolete)
        self.risk_manager.remove_symbols(obsolete)
        self.config.market_collector.symbols = list(current_symbols - set(obsolete))

    async def _load_persisted_pairs(self) -> None:
        """Load non-expired discovered pairs from DB for discovery-mode strategies.

        On restart, strategies configured with pair_source.type='discovered'
        need their pairs restored so they can continue monitoring for entry
        signals. Open positions are handled separately via symbol sync.
        """
        for name, strategy in self.strategies.items():
            if not (
                hasattr(strategy, "config")
                and hasattr(strategy.config, "pair_source")
                and strategy.config.pair_source.type == "discovered"
            ):
                continue

            if not hasattr(strategy, "update_pairs"):
                continue

            try:
                persisted = await self.discovered_pair_crud.get_active_pairs(
                    strategy_type=name
                )
                if not persisted:
                    continue

                logger.info(
                    f"Loading {len(persisted)} persisted pair(s) for strategy '{name}'"
                )
                await self.update_strategy_pairs(name, persisted)
            except Exception as e:
                logger.warning(f"Failed to load persisted pairs for '{name}': {e}")

    async def stop_services(self):
        """Stop the non-strategy parts of the system."""
        self.market_collector.stop()
        self.risk_manager.stop_listening()
        self.trade_manager.stop_listening()
        logger.info("Core services stopped.")

    # ------------------------------------------------------------------
    # Strategy lifecycle
    # ------------------------------------------------------------------

    async def _preload_ohlcv(
        self, tick_accumulation_sec: float = 60, lookback: int = 50
    ) -> Dict[str, list]:
        timeframe = "1m"
        if tick_accumulation_sec >= 60 * 60:
            timeframe = "1h"
        elif tick_accumulation_sec >= 60 * 30:
            timeframe = "30m"
        elif tick_accumulation_sec >= 15 * 60:
            timeframe = "15m"
        elif tick_accumulation_sec >= 5 * 60:
            timeframe = "5m"
        else:
            timeframe = "1m"

        ticks = {}
        for symbol in self.config.market_collector.symbols:
            ticks[symbol] = await self.exchange_client.fetch_ohlcv(
                symbol, timeframe=timeframe, limit=lookback
            )
            await asyncio.sleep(0.1)
        return ticks

    async def start_strategy(self, name: str):
        strategy = self.strategies.get(name)
        if not strategy:
            logger.error(f"Strategy '{name}' not found.")
            return

        ticks = await self._preload_ohlcv(
            self.config.strategies[name].price_tracker.tick_accumulation_sec,
            self.config.strategies[name].price_tracker.lookback_period,
        )
        strategy.load_historical_data(ticks)
        strategy.start_listening()

        if isinstance(strategy, MultivariantStrategy):
            await strategy.load_pca_statistics()

        logger.info(f"Strategy '{name}' started.")

    async def start_all_strategies(self):
        for name, strategy in self.strategies.items():
            if strategy.is_listening:
                continue
            ticks = await self._preload_ohlcv(
                self.config.strategies[name].price_tracker.tick_accumulation_sec,
                self.config.strategies[name].price_tracker.lookback_period,
            )
            strategy.load_historical_data(ticks)
            strategy.start_listening()

            if isinstance(strategy, MultivariantStrategy):
                await strategy.load_pca_statistics()

            logger.info(f"Strategy '{name}' started.")

    async def pause_strategy(self, name: str):
        strategy = self.strategies.get(name)
        if strategy:
            strategy.stop_listening()

    async def pause_all_strategies(self):
        for s in self.strategies.values():
            s.stop_listening()

    # ------------------------------------------------------------------
    # Pair discovery
    # ------------------------------------------------------------------

    async def discover_pairs(
        self,
        universe: list[str],
        lookback_days: int,
        **filters: Any,
    ) -> list[DiscoveredPair]:
        """Run pair discovery on a universe of symbols.

        Creates a PairDiscoveryEngine with the runner's exchange_client,
        runs discovery, and returns ranked DiscoveredPair list.
        """
        config = DiscoveryConfig()
        engine = PairDiscoveryEngine(client=self.exchange_client, config=config)
        results = await engine.discover(
            universe=universe,
            lookback_days=lookback_days,
            **filters,
        )
        return results

    async def update_strategy_pairs(
        self,
        strategy_name: str,
        discovered_pairs: list[DiscoveredPair],
        notify: bool = False,
    ) -> None:
        """Update a strategy with discovered pairs.

        Extracts all symbols from discovered pairs, adds any new symbols
        to the market collector, preloads OHLCV for new symbols, then
        updates the strategy's pairs. After update, removes obsolete
        symbols that are no longer needed by any strategy or open position.
        """
        strategy = self.strategies.get(strategy_name)
        if not strategy:
            logger.error(f"Strategy '{strategy_name}' not found")
            return

        if not hasattr(strategy, 'update_pairs'):
            logger.error(f"Strategy '{strategy_name}' does not support pair updates")
            return

        # Extract all symbols from discovered pairs
        all_symbols = set()
        for dp in discovered_pairs:
            all_symbols.add(dp.pair[0])
            all_symbols.add(dp.pair[1])

        # Add new symbols to market collector and risk manager
        existing_symbols = set(self.config.market_collector.symbols)
        new_symbols = list(all_symbols - existing_symbols)
        if new_symbols:
            logger.info(f"Adding new symbols to market collector: {new_symbols}")
            self.market_collector.add_symbols(new_symbols)
            self.risk_manager.add_symbols(new_symbols)
            # Update config so symbols persist
            self.config.market_collector.symbols = list(existing_symbols | all_symbols)

        # Preload OHLCV for all symbols
        ticks = await self._preload_ohlcv(
            self.config.strategies[strategy_name].price_tracker.tick_accumulation_sec,
            self.config.strategies[strategy_name].price_tracker.lookback_period,
        )

        # Update strategy pairs
        await strategy.update_pairs(discovered_pairs)

        # Load historical data for new symbols
        strategy.load_historical_data(ticks)

        # Remove obsolete symbols no longer needed by any strategy or open position
        await self._remove_obsolete_symbols()

        # Persist discovered pairs to database
        try:
            await self.discovered_pair_crud.save_pairs(
                strategy_name, discovered_pairs
            )
        except Exception as e:
            logger.warning(f"Failed to persist discovered pairs: {e}")

        # Log confirmation
        pairs_str = ", ".join([f"{dp.pair[0]}/{dp.pair[1]}" for dp in discovered_pairs])
        logger.info(f"Strategy '{strategy_name}' updated with pairs: {pairs_str}")

        # Send Telegram notification if requested
        if notify and hasattr(self, '_telegram_bot'):
            from src.telegram_bot.bot import trading_bot
            msg = f"Strategy '{strategy_name}' updated with {len(discovered_pairs)} pairs: {pairs_str}"
            await trading_bot.bot.send_message(
                chat_id=trading_bot.config.chat_id,
                text=msg,
            )

    # ------------------------------------------------------------------
    # Full system control
    # ------------------------------------------------------------------

    async def stop(self):
        if self.auto_scheduler:
            self.auto_scheduler.stop()
        await self.pause_all_strategies()
        await self.stop_services()

        await self.db.close()
        await self.redis.disconnect()
        logger.info("Runner fully stopped.")

    async def switch_mode(self, testnet: bool) -> bool:
        """Switch between testnet and live trading modes.

        Performs a full system restart with separate database and Redis
        connections for complete data isolation between environments.

        Args:
            testnet: True for testnet mode, False for live mode.

        Returns:
            True if switch succeeded, False if blocked by open positions.
        """
        if self.config.binance.testnet == testnet:
            return True

        active = await self.position_manager.get_all_active_positions()
        if active:
            logger.warning(
                f"Refusing mode switch: {len(active)} active position(s) open"
            )
            return False

        running = [name for name, s in self.strategies.items() if s.is_listening]

        await self.stop()

        env = "testnet" if testnet else "live"
        self.config.database.name = f"{self._base_db_name}_{env}"
        self.config.redis.db = 0 if testnet else 1
        self.config.binance.testnet = testnet
        self.config.binance_rest.testnet = testnet

        self.db = init_db(self.config.database)
        self.redis = init_redis(self.config.redis)
        self.exchange_client = BinanceClient(self.config.binance_rest)
        self.exchange_ws_client = BinanceWebSocketClientOff(self.config.binance)
        self.position_manager = init_position_manager(
            self.config.position_manager, db_pool=self.db, redis_client=self.redis
        )
        self.market_collector = self._create_market_collector()
        self.strategies = self._create_strategies()
        self.trade_manager = self._create_trade_manager()
        self.risk_manager = self._create_risk_manager()
        self.portfolio_manager = self._create_portfolio_manager()
        self.discovered_pair_crud = DiscoveredPairCRUD(self.db)
        self.auto_scheduler = None

        await self.start()

        for name in running:
            await self.start_strategy(name)

        logger.info(f"Switched to {env} mode (DB={self.config.database.name}, Redis DB={self.config.redis.db})")
        return True


_runner: Optional[Runner] = None


def get_runner() -> Optional[Runner]:
    """Get the global Runner instance.

    Returns:
        Runner instance if initialized, None otherwise
    """
    return _runner


def init_runner(config: Settings) -> None:
    """Initialize the global Runner instance.

    Args:
        config: Application settings
    """
    global _runner
    if _runner is None:
        _runner = Runner(config)
