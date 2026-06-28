"""CRUD operations for discovered pairs.

Provides async database operations for persisting and retrieving
pair discovery results.
"""

from datetime import datetime, timezone
from typing import List, Optional

from loguru import logger

from src.infra.db import DatabasePool
from src.pair_discovery.models import DiscoveredPair


class DiscoveredPairCRUD:
    """CRUD operations for discovered pairs."""

    def __init__(self, db_pool: DatabasePool):
        self.db_pool = db_pool

    async def save_pairs(
        self,
        strategy_type: str,
        pairs: List[DiscoveredPair],
    ) -> None:
        """Save discovered pairs for a strategy, replacing existing entries.

        Args:
            strategy_type: Strategy identifier (e.g., 'pairs_strategy')
            pairs: List of DiscoveredPair objects to persist
        """
        async with self.db_pool.acquire() as conn:
            async with conn.transaction():
                # Remove existing pairs for this strategy
                await conn.execute(
                    "DELETE FROM discovered_pairs WHERE strategy_type = $1",
                    strategy_type,
                )

                # Insert new pairs
                for dp in pairs:
                    await conn.execute(
                        """
                        INSERT INTO discovered_pairs (
                            symbol_1, symbol_2, strategy_type, correlation,
                            adf_pvalue, half_life_hours, current_zscore,
                            hedge_ratio, avg_spread, discovered_at, expires_at,
                            lookback_days, auto_selected
                        ) VALUES (
                            $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13
                        )
                        """,
                        dp.pair[0],
                        dp.pair[1],
                        strategy_type,
                        dp.correlation,
                        dp.adf_pvalue,
                        dp.half_life_hours,
                        dp.current_zscore,
                        dp.hedge_ratio,
                        dp.avg_spread,
                        dp.discovered_at,
                        dp.expires_at,
                        dp.lookback_days,
                        dp.auto_selected,
                    )

        logger.info(
            f"Saved {len(pairs)} discovered pair(s) for strategy '{strategy_type}'"
        )

    async def get_active_pairs(
        self,
        strategy_type: Optional[str] = None,
    ) -> List[DiscoveredPair]:
        """Retrieve non-expired discovered pairs.

        Args:
            strategy_type: Optional strategy filter

        Returns:
            List of non-expired DiscoveredPair objects
        """
        now = datetime.now(timezone.utc)

        query = """
            SELECT symbol_1, symbol_2, correlation, adf_pvalue,
                   half_life_hours, current_zscore, hedge_ratio,
                   avg_spread, discovered_at, expires_at,
                   lookback_days, auto_selected
            FROM discovered_pairs
            WHERE expires_at > $1
        """
        params: list = [now]

        if strategy_type:
            query += " AND strategy_type = $2"
            params.append(strategy_type)

        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(query, *params)

        pairs = []
        for row in rows:
            pairs.append(
                DiscoveredPair(
                    pair=(row["symbol_1"], row["symbol_2"]),
                    correlation=float(row["correlation"]),
                    adf_pvalue=float(row["adf_pvalue"]),
                    half_life_hours=float(row["half_life_hours"]),
                    current_zscore=float(row["current_zscore"]),
                    hedge_ratio=float(row["hedge_ratio"]),
                    avg_spread=float(row["avg_spread"]),
                    discovered_at=row["discovered_at"],
                    expires_at=row["expires_at"],
                    lookback_days=row["lookback_days"],
                    auto_selected=row["auto_selected"],
                )
            )

        return pairs

    async def get_active_symbols(self) -> List[str]:
        """Retrieve unique symbols from all active (non-expired) discovered pairs.

        Returns:
            List of unique symbol strings from active discovered pairs.
        """
        active_pairs = await self.get_active_pairs()
        symbols = set()
        for dp in active_pairs:
            symbols.add(dp.pair[0])
            symbols.add(dp.pair[1])
        return sorted(symbols)

    async def delete_pair(self, strategy_type: str, pair: tuple[str, str]) -> int:
        """Delete a single discovered pair for a strategy.

        Matches either symbol ordering so the caller does not need to
        know how the pair was stored.

        **Reserved for the strategy's exit-only cleanup path** (see
        :meth:`PairsStrategy.on_position_closed`,
        :meth:`PairsStrategy.on_pairs_invalidated`,
        :meth:`PairsStrategy.on_symbols_untradeable`). The Telegram
        bot MUST NOT call this directly — operators invalidate via
        the ``pairs:invalidate`` event (T-037; ADR-013 D3), which the
        strategy consumes and then calls :meth:`invalidate_pair` as a
        soft-delete (sets ``expires_at = now()``) so the row falls
        out of :meth:`get_active_pairs` immediately.

        Args:
            strategy_type: Strategy identifier
            pair: Tuple of (symbol_1, symbol_2)

        Returns:
            Number of rows deleted (0 or 1)
        """
        async with self.db_pool.acquire() as conn:
            result = await conn.execute(
                """
                DELETE FROM discovered_pairs
                WHERE strategy_type = $1
                  AND ((symbol_1 = $2 AND symbol_2 = $3)
                       OR (symbol_1 = $3 AND symbol_2 = $2))
                """,
                strategy_type,
                pair[0],
                pair[1],
            )

        count = int(result.split()[-1]) if result else 0
        if count:
            logger.warning(f"Deleted pair {pair[0]}/{pair[1]} for {strategy_type}")
        return count

    async def invalidate_pair(
        self,
        strategy_type: str,
        pair: tuple[str, str],
    ) -> int:
        """Soft-delete a single discovered pair for a strategy.

        Sets ``expires_at = now()`` so the row falls out of
        :meth:`get_active_pairs` immediately (T-037; ADR-013 D3).
        The row stays in the table until the next auto-discovery
        ``save_pairs`` cycle wipes it as a side effect of its
        ``DELETE FROM discovered_pairs WHERE strategy_type = $1``
        query.

        Matches either symbol ordering so the caller does not need
        to know how the pair was stored.

        **This is the strategy-side soft-delete path.** The Telegram
        bot MUST NOT call this method directly; it publishes a
        ``pairs:invalidate`` event, and the strategy consumes it and
        calls ``invalidate_pair`` here. Hard-delete (``delete_pair``)
        is reserved for the strategy's exit-only cleanup once the
        last open position closes — the bot must NOT call
        ``delete_pair`` directly (AGENTS.md anti-pattern block +
        ADR-013 D3).

        Args:
            strategy_type: Strategy identifier
            pair: Tuple of (symbol_1, symbol_2)

        Returns:
            Number of rows updated (0 or 1). 0 means the pair was
            not in the table (already invalidated, or never
            discovered); 1 means the row's expires_at is now in
            the past.
        """
        now = datetime.now(timezone.utc)
        async with self.db_pool.acquire() as conn:
            result = await conn.execute(
                """
                UPDATE discovered_pairs
                SET expires_at = $1
                WHERE strategy_type = $2
                  AND ((symbol_1 = $3 AND symbol_2 = $4)
                       OR (symbol_1 = $4 AND symbol_2 = $3))
                """,
                now,
                strategy_type,
                pair[0],
                pair[1],
            )

        count = int(result.split()[-1]) if result else 0
        if count:
            logger.warning(
                f"Invalidated pair {pair[0]}/{pair[1]} for {strategy_type} "
                f"(expires_at set to {now.isoformat()})"
            )
        return count

    async def delete_expired_pairs(self) -> int:
        """Delete all expired discovered pairs.

        Returns:
            Number of rows deleted
        """
        now = datetime.now(timezone.utc)

        async with self.db_pool.acquire() as conn:
            result = await conn.execute(
                "DELETE FROM discovered_pairs WHERE expires_at <= $1",
                now,
            )

        # asyncpg returns something like "DELETE 5"
        deleted_count = int(result.split()[-1]) if result else 0
        if deleted_count > 0:
            logger.info(f"Deleted {deleted_count} expired discovered pair(s)")
        return deleted_count
