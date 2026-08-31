"""Basket discovery delegates CPU work to SchedulerService.run_in_process_pool."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.basket_discovery.models import BasketDiscoveryConfig
from src.jobs.basket_discovery import BasketDiscoveryJob


@pytest.mark.asyncio
async def test_run_discovery_uses_scheduler_process_pool(mocker):
    """Johansen analysis goes through scheduler.run_in_process_pool."""
    scheduler = MagicMock()
    scheduler.run_in_process_pool = AsyncMock(
        return_value=[{"assets": ["BTCUSDT", "ETHUSDT"], "auto_selected": False}]
    )

    job = BasketDiscoveryJob(
        strategy_name="basket_strategy_2",
        exchange_client=MagicMock(),
        db_pool=MagicMock(),
        scheduler=scheduler,
        crud=AsyncMock(),
        discovery_config=BasketDiscoveryConfig(basket_size=2, max_baskets=1),
    )

    prices = MagicMock()
    prices.empty = False
    prices.columns = ["BTCUSDT", "ETHUSDT"]
    prices.__getitem__ = lambda _self, sym: MagicMock(
        dropna=MagicMock(return_value=MagicMock(tolist=MagicMock(return_value=[1.0, 2.0])))
    )

    mocker.patch.object(job, "_resolve_universe", AsyncMock(return_value=["BTCUSDT", "ETHUSDT"]))
    mocker.patch(
        "src.jobs.basket_discovery.BasketDiscoveryEngine._fetch_historical_data",
        AsyncMock(return_value=prices),
    )
    mocker.patch.object(job, "_delete_expired_without_positions", AsyncMock())
    mocker.patch.object(job, "publish_results", AsyncMock())
    mocker.patch(
        "src.jobs.basket_discovery.DiscoveredBasket.from_dict",
        return_value=MagicMock(),
    )

    await job._run_discovery()

    scheduler.run_in_process_pool.assert_awaited_once()
    assert scheduler.run_in_process_pool.await_args.args[0].__name__ == (
        "analyze_baskets_sync"
    )
    job.crud.upsert_baskets.assert_awaited_once()
