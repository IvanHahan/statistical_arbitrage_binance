"""IBKR scanner root resolution for basket universe builders (ADR-024)."""

from __future__ import annotations

from typing import TYPE_CHECKING, List

from src.infra.exchange.base import BaseExchangeClient
from src.infra.exchange.ibkr_contracts import normalize_symbol
from src.infra.exchange.ibkr_scanner import ScannedRoot, resolve_ibkr_futures_roots
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.basket_discovery.models import BasketDiscoveryConfig


async def resolve_ibkr_roots_for_config(
    client: BaseExchangeClient,
    config: "BasketDiscoveryConfig",
) -> tuple[list[str], dict[str, float]]:
    """Return root symbols + scanner weights for IBKR pool construction."""
    universe = config.universe
    if isinstance(universe, list):
        roots = [normalize_symbol(s) for s in universe]
        return roots, {r: 1.0 for r in roots}

    if isinstance(universe, str) and universe.lower() in (
        "scanner_liquid",
        "auto_liquid",
    ):
        scanned: List[ScannedRoot] = await resolve_ibkr_futures_roots(
            client,
            scan_code=config.scanner_scan_code,
            instrument=config.scanner_instrument,
            location_code=config.scanner_location_code,
            max_rows=config.scanner_max_rows,
            cache_ttl_sec=float(config.check_interval_sec),
        )
        if not scanned:
            logger.error(
                "IBKR scanner returned no roots for universe={!r}",
                universe,
            )
            return [], {}
        weights = {s.symbol: s.scanner_weight for s in scanned}
        return [s.symbol for s in scanned], weights

    logger.warning("Unknown IBKR universe spec {!r}; empty roots", universe)
    return [], {}


__all__ = ["resolve_ibkr_roots_for_config"]
