"""Auto-discovery background scheduler.

Monitors pair expiry for strategies with auto_select enabled and
automatically triggers re-discovery when pairs expire.
"""

import asyncio
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

from src.pair_discovery.engine import get_top_symbols_by_volume
from src.pair_discovery.models import DiscoveredPair
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.runner import Runner


class AutoDiscoveryScheduler:
    """Background scheduler for automatic pair re-discovery.

    Wakes up periodically (every 15 minutes) to check if any strategy
    with auto_select=True has expired pairs. If all pairs have expired,
    triggers a new discovery run and updates the strategy automatically.
    """

    def __init__(
        self,
        runner: "Runner",
        check_interval_sec: float = 900.0,  # 15 minutes
    ):
        self.runner = runner
        self.check_interval_sec = check_interval_sec
        self._task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()

    def start(self) -> None:
        """Start the background scheduler task."""
        if self._task is not None:
            logger.warning("AutoDiscoveryScheduler already running")
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop())
        logger.info("AutoDiscoveryScheduler started")

    def stop(self) -> None:
        """Stop the background scheduler."""
        if self._task is None:
            return
        self._stop_event.set()
        self._task.cancel()
        self._task = None
        logger.info("AutoDiscoveryScheduler stopped")

    async def _run_loop(self) -> None:
        """Main scheduler loop."""
        logger.info(
            f"Auto-discovery loop started (check interval: {self.check_interval_sec}s)"
        )
        while not self._stop_event.is_set():
            try:
                await self._check_and_rediscover()
            except Exception as e:
                logger.error(f"Error in auto-discovery check: {e}", exc_info=True)

            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.check_interval_sec,
                )
            except asyncio.TimeoutError:
                pass  # Normal wake-up, continue loop

    async def _check_and_rediscover(self) -> None:
        """Check all strategies for expired pairs and rediscover if needed."""
        for name, strategy in self.runner.strategies.items():
            if not hasattr(strategy, "config"):
                continue
            if not hasattr(strategy.config, "pair_source"):
                continue
            if not strategy.config.pair_source.auto_select:
                continue

            # Check if strategy has pairs and if they've all expired
            if not hasattr(strategy, "pairs") or not strategy.pairs:
                # No pairs at all — should discover immediately
                logger.info(f"Strategy '{name}' has no pairs, triggering auto-discovery")
                await self._run_discovery(name)
                continue

            # Check if any pair is still active
            now = datetime.now(timezone.utc)
            has_active = False
            for pair in strategy.pairs:
                if pair not in strategy.pair_expiry:
                    has_active = True  # Static pairs never expire
                    break
                if now <= strategy.pair_expiry[pair]:
                    has_active = True
                    break

            if not has_active:
                logger.info(f"Strategy '{name}' pairs expired, triggering auto-discovery")
                await self._run_discovery(name)

    async def _run_discovery(self, strategy_name: str) -> None:
        """Run discovery and update strategy for auto-select."""
        strategy = self.runner.strategies.get(strategy_name)
        if not strategy:
            return

        pair_source = strategy.config.pair_source
        lookback_days = pair_source.auto_select_lookback_days
        max_pairs = pair_source.max_auto_pairs

        # Determine universe
        universe = await self._get_universe(strategy)
        if len(universe) < 2:
            logger.warning(f"Strategy '{strategy_name}' universe too small for discovery")
            return

        try:
            # Run discovery
            results = await self.runner.discover_pairs(
                universe=universe,
                lookback_days=lookback_days,
            )

            if not results:
                logger.warning(f"Auto-discovery found no valid pairs for '{strategy_name}'")
                await self._notify(
                    f"🔄 Auto-discovery for '{strategy_name}'\n\n"
                    f"No valid pairs found. Will retry in {self.check_interval_sec // 60} minutes."
                )
                return

            # Auto-select top pairs
            selected = results[:max_pairs]
            for dp in selected:
                dp.auto_selected = True

            # Update strategy
            await self.runner.update_strategy_pairs(strategy_name, selected, notify=False)

            # Send notification
            pairs_lines = "\n".join(
                f"• {dp.pair[0]}/{dp.pair[1]} | corr={dp.correlation:.2f} | hl={dp.half_life_hours:.1f}h"
                for dp in selected
            )
            expiry_hours = (selected[0].expires_at - selected[0].discovered_at).total_seconds() / 3600
            msg = (
                f"🔄 Auto-Discovery Complete\n\n"
                f"Strategy: {strategy_name}\n"
                f"Discovered and auto-selected {len(selected)} pairs:\n"
                f"{pairs_lines}\n\n"
                f"Expires in {expiry_hours:.0f} hours."
            )
            await self._notify(msg)
            logger.info(f"Auto-discovery completed for '{strategy_name}' with {len(selected)} pairs")

        except Exception as e:
            logger.error(f"Auto-discovery failed for '{strategy_name}': {e}", exc_info=True)
            await self._notify(
                f"⚠️ Auto-discovery failed for '{strategy_name}'\n\n"
                f"Error: {str(e)[:200]}"
            )

    async def _get_universe(self, strategy) -> list[str]:
        """Determine the symbol universe for discovery."""
        pair_source = strategy.config.pair_source
        universe_config = pair_source.universe

        if isinstance(universe_config, list):
            return universe_config

        if isinstance(universe_config, str):
            if universe_config.lower().startswith("top"):
                # Extract k from "top20", "top50", etc.; fallback to config
                import re
                match = re.search(r'\d+', universe_config)
                k = int(match.group()) if match else getattr(pair_source, "universe_top_k", 20)
                try:
                    symbols = await get_top_symbols_by_volume(
                        self.runner.exchange_client, k=k
                    )
                    if symbols:
                        return symbols
                except Exception as e:
                    logger.warning(f"Volume-based top-{k} failed: {e}; falling back to config")
            # Fallback: use market collector symbols
            return self.runner.config.market_collector.symbols

        return self.runner.config.market_collector.symbols

    async def _notify(self, message: str) -> None:
        """Send a Telegram notification if the bot is available."""
        try:
            from src.telegram_bot.bot import trading_bot
            await trading_bot.bot.send_message(
                chat_id=trading_bot.config.chat_id,
                text=message,
            )
        except Exception as e:
            logger.warning(f"Failed to send Telegram notification: {e}")
