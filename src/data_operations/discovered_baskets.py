"""CRUD operations for discovered baskets (ADR-016).

Mirrors :mod:`src.data_operations.discovered_pairs` but for
cointegration baskets (triples).  The ``assets`` and
``cointegrating_vector`` fields are stored as JSONB for flexibility
(asyncpg handles JSONB via ``json.dumps`` / ``json.loads``; a future
k=4 extension needs no migration).

Asset identity ignores order (``sorted(assets)``) so lookups still hit
when discovery order differs from position metadata order. Stored
``assets`` order is preserved so it stays aligned with
``cointegrating_vector``.
"""

import json
from datetime import datetime, timezone
from typing import List, Optional, Sequence, Tuple

from loguru import logger

from src.basket_discovery.models import DiscoveredBasket
from src.infra.db import DatabasePool


def basket_assets_key(assets: Sequence[str]) -> Tuple[str, ...]:
    """Canonical identity for a basket's asset set (order-independent)."""
    return tuple(sorted(assets))


def assets_match(left: Sequence[str], right: Sequence[str]) -> bool:
    """Return True when both sequences name the same assets."""
    return basket_assets_key(left) == basket_assets_key(right)


def _row_to_basket(row) -> DiscoveredBasket:
    vec = tuple(json.loads(row["cointegrating_vector"]))
    return DiscoveredBasket(
        assets=tuple(json.loads(row["assets"])),
        cointegrating_vector=vec,
        spread_mean=float(row["spread_mean"]),
        spread_std=float(row["spread_std"]),
        half_life_hours=float(row["half_life_hours"]),
        trace_pvalue=float(row["trace_pvalue"]),
        correlation=float(row["correlation"]),
        discovered_at=row["discovered_at"],
        expires_at=row["expires_at"],
        lookback_days=row["lookback_days"],
        auto_selected=row["auto_selected"],
    )


_BASKET_SELECT = """
    SELECT assets, cointegrating_vector, spread_mean, spread_std,
           half_life_hours, trace_pvalue, correlation,
           discovered_at, expires_at, lookback_days, auto_selected
    FROM discovered_baskets
"""


class DiscoveredBasketCRUD:
    """CRUD operations for discovered baskets."""

    def __init__(self, db_pool: DatabasePool):
        self.db_pool = db_pool

    async def upsert_baskets(
        self,
        strategy_type: str,
        baskets: List[DiscoveredBasket],
    ) -> None:
        """Insert or replace discovered baskets without wiping unrelated rows."""
        if not baskets:
            return

        async with self.db_pool.acquire() as conn:
            async with conn.transaction():
                for db in baskets:
                    await self._delete_by_assets(conn, strategy_type, db.assets)
                    await conn.execute(
                        """
                        INSERT INTO discovered_baskets (
                            strategy_type, assets, cointegrating_vector,
                            spread_mean, spread_std, half_life_hours,
                            trace_pvalue, correlation, discovered_at,
                            expires_at, lookback_days, auto_selected
                        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                        """,
                        strategy_type,
                        json.dumps(list(db.assets)),
                        json.dumps(list(db.cointegrating_vector)),
                        db.spread_mean,
                        db.spread_std,
                        db.half_life_hours,
                        db.trace_pvalue,
                        db.correlation,
                        db.discovered_at,
                        db.expires_at,
                        db.lookback_days,
                        db.auto_selected,
                    )

        logger.info(
            f"Upserted {len(baskets)} discovered basket(s) "
            f"for strategy '{strategy_type}'"
        )

    async def get_basket(
        self,
        strategy_type: str,
        assets: Tuple[str, ...],
    ) -> Optional[DiscoveredBasket]:
        """Return a single basket row, including soft-expired entries.

        Matches by asset *set* (order-independent). Returned
        ``assets`` keep the DB order so they stay aligned with the
        cointegrating vector.
        """
        target = basket_assets_key(assets)
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(
                _BASKET_SELECT + " WHERE strategy_type = $1",
                strategy_type,
            )

        for row in rows:
            row_assets = tuple(json.loads(row["assets"]))
            if basket_assets_key(row_assets) == target:
                return _row_to_basket(row)
        return None

    async def get_expired_baskets(
        self,
        strategy_type: Optional[str] = None,
    ) -> List[DiscoveredBasket]:
        """Return baskets whose ``expires_at`` is in the past."""
        now = datetime.now(timezone.utc)

        query = _BASKET_SELECT + " WHERE expires_at <= $1"
        params: list = [now]

        if strategy_type:
            query += " AND strategy_type = $2"
            params.append(strategy_type)

        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(query, *params)

        return [_row_to_basket(row) for row in rows]

    async def save_baskets(
        self,
        strategy_type: str,
        baskets: List[DiscoveredBasket],
    ) -> None:
        """Save discovered baskets for a strategy, replacing existing entries.

        Args:
            strategy_type: Strategy identifier (e.g., 'basket_strategy')
            baskets: List of DiscoveredBasket objects to persist
        """
        async with self.db_pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "DELETE FROM discovered_baskets WHERE strategy_type = $1",
                    strategy_type,
                )

                for db in baskets:
                    await conn.execute(
                        """
                        INSERT INTO discovered_baskets (
                            strategy_type, assets, cointegrating_vector,
                            spread_mean, spread_std, half_life_hours,
                            trace_pvalue, correlation, discovered_at,
                            expires_at, lookback_days, auto_selected
                        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                        """,
                        strategy_type,
                        json.dumps(list(db.assets)),
                        json.dumps(list(db.cointegrating_vector)),
                        db.spread_mean,
                        db.spread_std,
                        db.half_life_hours,
                        db.trace_pvalue,
                        db.correlation,
                        db.discovered_at,
                        db.expires_at,
                        db.lookback_days,
                        db.auto_selected,
                    )

        logger.info(
            f"Saved {len(baskets)} discovered basket(s) for strategy '{strategy_type}'"
        )

    async def get_basket_count(
        self,
        strategy_type: str,
    ) -> int:
        """Return total number of discovered baskets for a strategy (incl. expired).

        Args:
            strategy_type: Strategy identifier

        Returns:
            Total row count for the strategy.
        """
        async with self.db_pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT COUNT(*) as cnt FROM discovered_baskets "
                "WHERE strategy_type = $1",
                strategy_type,
            )
        return row["cnt"] if row else 0

    async def get_active_baskets(
        self,
        strategy_type: Optional[str] = None,
    ) -> List[DiscoveredBasket]:
        """Retrieve non-expired discovered baskets.

        Args:
            strategy_type: Optional strategy filter

        Returns:
            List of non-expired DiscoveredBasket objects
        """
        now = datetime.now(timezone.utc)

        query = _BASKET_SELECT + " WHERE expires_at > $1"
        params: list = [now]

        if strategy_type:
            query += " AND strategy_type = $2"
            params.append(strategy_type)

        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(query, *params)

        return [_row_to_basket(row) for row in rows]

    async def invalidate_basket(
        self,
        strategy_type: str,
        assets: Tuple[str, ...],
    ) -> int:
        """Soft-delete a single discovered basket (sets expires_at = now()).

        Mirrors :meth:`DiscoveredPairCRUD.invalidate_pair` (ADR-013 D3
        for baskets).  The strategy calls this after consuming a
        ``baskets:invalidate`` event.

        Args:
            strategy_type: Strategy identifier
            assets: Tuple of asset symbols in the basket

        Returns:
            Number of rows updated (0 or 1)
        """
        now = datetime.now(timezone.utc)
        basket = await self.get_basket(strategy_type, assets)
        if basket is None:
            return 0

        assets_json = json.dumps(list(basket.assets))
        async with self.db_pool.acquire() as conn:
            result = await conn.execute(
                """
                UPDATE discovered_baskets
                SET expires_at = $1
                WHERE strategy_type = $2
                  AND assets::text = $3
                """,
                now,
                strategy_type,
                assets_json,
            )

        count = int(result.split()[-1]) if result else 0
        if count:
            logger.warning(
                f"Invalidated basket {assets} for {strategy_type} "
                f"(expires_at set to {now.isoformat()})"
            )
        return count

    async def delete_basket(
        self,
        strategy_type: str,
        assets: Tuple[str, ...],
    ) -> int:
        """Hard-delete a single discovered basket.

        Reserved for the strategy's exit-only cleanup path (mirrors
        :meth:`DiscoveredPairCRUD.delete_pair`).  The Telegram bot
        MUST NOT call this directly.
        """
        async with self.db_pool.acquire() as conn:
            return await self._delete_by_assets(conn, strategy_type, assets)

    async def _delete_by_assets(
        self,
        conn,
        strategy_type: str,
        assets: Sequence[str],
    ) -> int:
        """Delete rows whose asset *set* matches ``assets`` (any order)."""
        target = basket_assets_key(assets)
        rows = await conn.fetch(
            "SELECT assets FROM discovered_baskets WHERE strategy_type = $1",
            strategy_type,
        )
        deleted = 0
        for row in rows:
            row_assets = tuple(json.loads(row["assets"]))
            if basket_assets_key(row_assets) != target:
                continue
            result = await conn.execute(
                """
                DELETE FROM discovered_baskets
                WHERE strategy_type = $1 AND assets::text = $2
                """,
                strategy_type,
                json.dumps(list(row_assets)),
            )
            deleted += int(result.split()[-1]) if result else 0
        if deleted:
            logger.warning(f"Deleted basket {tuple(assets)} for {strategy_type}")
        return deleted

    async def delete_expired_baskets(self) -> int:
        """Delete all expired discovered baskets."""
        now = datetime.now(timezone.utc)

        async with self.db_pool.acquire() as conn:
            result = await conn.execute(
                "DELETE FROM discovered_baskets WHERE expires_at <= $1",
                now,
            )

        deleted_count = int(result.split()[-1]) if result else 0
        if deleted_count > 0:
            logger.info(f"Deleted {deleted_count} expired discovered basket(s)")
        return deleted_count
