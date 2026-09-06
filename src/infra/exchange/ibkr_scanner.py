"""IBKR Market Scanner universe source (ADR-024)."""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

import yaml
from ib_async import IB, ScannerSubscription

from src.infra.exchange.base import BaseExchangeClient
from src.infra.exchange.ibkr_contracts import (
    normalize_symbol,
    register_root_from_scan,
    register_stock_from_scan,
)
from src.utils.logging import logger

_DEFAULT_INSTRUMENT = "FUT.US"
_DEFAULT_STK_INSTRUMENT = "STK"
_DEFAULT_STK_LOCATION = "STK.US.MAJOR"
_DEFAULT_SCAN_CODE = "MOST_ACTIVE"
# Gateways often disable HIGH_OPEN_INTEREST for FUT.US; try these in order.
_FALLBACK_SCAN_CODES: tuple[str, ...] = (
    "MOST_ACTIVE",
    "HOT_BY_VOLUME",
    "TOP_PERC_GAIN",
)
# IB API returns at most 50 rows per scanner subscription.
_IB_MAX_SCANNER_ROWS = 50
# Paper/live gateways often reject FUT.US.CME sub-venues; use broad FUT.US scans.
_BROAD_FUTURES_LOCATION_CODES: tuple[str, ...] = ("", "FUT.US")
# Traditional IB stock locations when location_code is empty / fails.
_STK_LOCATION_FALLBACKS: tuple[str, ...] = (
    "STK.US.MAJOR",
    "STK.US",
    "STK.NASDAQ",
)
# Traditional US futures venues (exclude COINDERIV crypto micros).
_ALLOWED_FUTURES_SCAN_EXCHANGES = frozenset(
    {
        "CME",
        "CBOT",
        "NYMEX",
        "COMEX",
        "NYBOT",
        "ICE",
        "ICEUS",
        "ECBOT",
    }
)
_BLOCKED_FUTURES_SCAN_EXCHANGES = frozenset({"COINDERIV"})
_EXCHANGE_ALIASES: dict[str, str] = {
    "GLOBEX": "CME",
    "ECBOT": "CBOT",
}
_CATALOG_PATH = (
    Path(__file__).resolve().parents[3] / "config" / "ibkr_futures_catalog.yaml"
)


@dataclass(frozen=True)
class ScannedRoot:
    """One futures root from IBKR scanner, deduped per product."""

    symbol: str
    exchange: str
    currency: str
    rank: int
    scanner_weight: float = 1.0


_cache: dict[str, tuple[float, list[ScannedRoot]]] = {}
_cache_lock = asyncio.Lock()


def _cache_key(
    scan_code: str,
    instrument: str,
    location_code: str,
    max_rows: int,
) -> str:
    loc = location_code or "BROAD_FUT_US"
    return f"{instrument}|{loc}|{scan_code}|{max_rows}"


def dedupe_scan_hits_to_roots(hits: Sequence[ScannedRoot]) -> list[ScannedRoot]:
    """Keep best (lowest) scanner rank per root symbol."""
    best: dict[str, ScannedRoot] = {}
    for hit in hits:
        key = hit.symbol.upper()
        prev = best.get(key)
        if prev is None or hit.rank < prev.rank:
            best[key] = hit
    out = sorted(best.values(), key=lambda h: h.rank)
    for hit in out:
        register_root_from_scan(hit.symbol, hit.exchange, hit.currency)
    return out


def dedupe_scan_hits_to_stocks(hits: Sequence[ScannedRoot]) -> list[ScannedRoot]:
    """Keep best scanner rank per STK symbol and register for resolve (ADR-026)."""
    best: dict[str, ScannedRoot] = {}
    for hit in hits:
        key = hit.symbol.upper()
        prev = best.get(key)
        if prev is None or hit.rank < prev.rank:
            best[key] = hit
    out = sorted(best.values(), key=lambda h: h.rank)
    for hit in out:
        register_stock_from_scan(hit.symbol, hit.exchange, hit.currency)
    return out


def _normalize_scan_exchange(contract: Any) -> str:
    raw = (
        getattr(contract, "exchange", "")
        or getattr(contract, "primaryExchange", "")
        or ""
    ).strip().upper()
    return _EXCHANGE_ALIASES.get(raw, raw)


def _is_allowed_scan_exchange(exchange: str) -> bool:
    ex = (exchange or "").strip().upper()
    if not ex or ex in _BLOCKED_FUTURES_SCAN_EXCHANGES:
        return False
    return ex in _ALLOWED_FUTURES_SCAN_EXCHANGES


def _parse_scan_data(
    raw: Any,
    rejected_by_exchange: Optional[dict[str, int]] = None,
) -> Optional[ScannedRoot]:
    contract_details = getattr(raw, "contractDetails", None)
    if contract_details is None:
        return None
    contract = getattr(contract_details, "contract", None)
    if contract is None:
        return None
    sec_type = (getattr(contract, "secType", "") or "").upper()
    if sec_type not in {"FUT", "CONTFUT"}:
        return None
    symbol = normalize_symbol(getattr(contract, "symbol", "") or "")
    if not symbol:
        return None
    exchange = _normalize_scan_exchange(contract)
    if not _is_allowed_scan_exchange(exchange):
        if rejected_by_exchange is not None:
            key = exchange or "UNKNOWN"
            rejected_by_exchange[key] = rejected_by_exchange.get(key, 0) + 1
        return None
    currency = (getattr(contract, "currency", "") or "USD").strip()
    rank = int(getattr(raw, "rank", 0) or 0)
    # Lower rank index = higher scanner priority; invert for weight.
    weight = max(1.0, float(1000 - rank))
    return ScannedRoot(
        symbol=symbol,
        exchange=exchange,
        currency=currency,
        rank=rank,
        scanner_weight=weight,
    )


def _parse_stock_scan_data(raw: Any) -> Optional[ScannedRoot]:
    """Parse STK scanner rows; drop FUT/CONTFUT and non-STK (ADR-026)."""
    contract_details = getattr(raw, "contractDetails", None)
    if contract_details is None:
        return None
    contract = getattr(contract_details, "contract", None)
    if contract is None:
        return None
    sec_type = (getattr(contract, "secType", "") or "").upper()
    if sec_type != "STK":
        return None
    symbol = normalize_symbol(getattr(contract, "symbol", "") or "")
    if not symbol:
        return None
    exchange = (
        getattr(contract, "primaryExchange", "")
        or getattr(contract, "exchange", "")
        or "SMART"
    ).strip().upper() or "SMART"
    currency = (getattr(contract, "currency", "") or "USD").strip()
    rank = int(getattr(raw, "rank", 0) or 0)
    weight = max(1.0, float(1000 - rank))
    return ScannedRoot(
        symbol=symbol,
        exchange=exchange,
        currency=currency,
        rank=rank,
        scanner_weight=weight,
    )


async def _fetch_scanner_rows(
    ib: IB,
    *,
    scan_code: str,
    instrument: str,
    location_code: str,
    max_rows: int,
    timeout_sec: float = 45.0,
) -> list[Any]:
    sub = ScannerSubscription(
        instrument=instrument,
        locationCode=location_code,
        scanCode=scan_code,
        numberOfRows=max(1, min(_IB_MAX_SCANNER_ROWS, max_rows)),
    )
    # ib_async cancels the subscription after the snapshot; IB then emits
    # Error 162 "API scanner subscription cancelled" — that is expected noise.
    try:
        rows = await asyncio.wait_for(
            ib.reqScannerDataAsync(sub),
            timeout=timeout_sec,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "IBKR scanner timed out after {}s "
            "(instrument={}, location={}, scan_code={})",
            timeout_sec,
            instrument,
            location_code,
            scan_code,
        )
        return []
    return list(rows or [])


async def scan_futures_roots_from_ib(
    ib: IB,
    *,
    scan_code: str,
    instrument: str,
    location_code: str,
    max_rows: int,
) -> list[ScannedRoot]:
    if location_code:
        locations = [location_code]
    else:
        locations = list(_BROAD_FUTURES_LOCATION_CODES)
    hits: list[ScannedRoot] = []
    rejected_by_exchange: dict[str, int] = {}
    raw_total = 0

    for loc in locations:
        try:
            raw_rows = await _fetch_scanner_rows(
                ib,
                scan_code=scan_code,
                instrument=instrument,
                location_code=loc,
                max_rows=max_rows,
            )
            raw_total += len(raw_rows)
            for row in raw_rows:
                parsed = _parse_scan_data(row, rejected_by_exchange)
                if parsed is not None:
                    hits.append(parsed)
        except Exception as exc:
            logger.warning(
                "IBKR scanner location {} failed (scan_code={}): {}",
                loc,
                scan_code,
                exc,
            )

    roots = dedupe_scan_hits_to_roots(hits)
    if not roots:
        if rejected_by_exchange:
            logger.warning(
                "IBKR scanner filtered all {} row(s); rejected exchanges: {}",
                raw_total,
                rejected_by_exchange,
            )
        elif raw_total == 0:
            logger.warning(
                "IBKR scanner returned no rows (locations={}, scan_code={})",
                locations,
                scan_code,
            )
    return roots


def _catalog_fallback_enabled() -> bool:
    """True when static catalog may substitute for an empty scanner."""
    fb = os.environ.get("IBKR_SCANNER_FALLBACK", "").lower()
    return fb in ("catalog", "auto", "true", "1", "yes")


def load_catalog_fallback() -> list[ScannedRoot]:
    """Load catalog YAML when ``IBKR_SCANNER_FALLBACK`` is enabled (ADR-024)."""
    if not _CATALOG_PATH.is_file():
        logger.warning("IBKR catalog fallback missing: {}", _CATALOG_PATH)
        return []
    data = yaml.safe_load(_CATALOG_PATH.read_text()) or {}
    roots_raw = data.get("roots") or []
    out: list[ScannedRoot] = []
    for i, item in enumerate(roots_raw):
        if isinstance(item, str):
            sym = normalize_symbol(item)
            exchange, currency = "CME", "USD"
        elif isinstance(item, dict):
            sym = normalize_symbol(str(item.get("symbol", "")))
            exchange = str(item.get("exchange", "CME"))
            currency = str(item.get("currency", "USD"))
        else:
            continue
        if not sym:
            continue
        out.append(
            ScannedRoot(
                symbol=sym,
                exchange=exchange,
                currency=currency,
                rank=i,
                scanner_weight=max(1.0, float(len(roots_raw) - i)),
            )
        )
    return dedupe_scan_hits_to_roots(out)


def _scan_codes_to_try(primary: str) -> list[str]:
    ordered = [primary.strip().upper() or _DEFAULT_SCAN_CODE]
    for code in _FALLBACK_SCAN_CODES:
        if code not in ordered:
            ordered.append(code)
    return ordered


async def resolve_ibkr_futures_roots(
    client: BaseExchangeClient,
    *,
    scan_code: str = _DEFAULT_SCAN_CODE,
    instrument: str = _DEFAULT_INSTRUMENT,
    location_code: str = "",
    max_rows: int = 300,
    cache_ttl_sec: float = 3600.0,
) -> list[ScannedRoot]:
    """Return deduped futures roots from scanner (cached) with catalog fallback."""
    key = _cache_key(scan_code, instrument, location_code, max_rows)
    now = time.time()
    async with _cache_lock:
        cached = _cache.get(key)
        if cached and now - cached[0] < cache_ttl_sec:
            return list(cached[1])

    scan_fn = getattr(client, "scan_futures_roots", None)
    roots: list[ScannedRoot] = []
    gateway_unreachable = False
    if callable(scan_fn):
        for code in _scan_codes_to_try(scan_code):
            try:
                attempt = await scan_fn(
                    scan_code=code,
                    instrument=instrument,
                    location_code=location_code,
                    max_rows=max_rows,
                )
            except Exception as exc:
                msg = str(exc).lower()
                if "connect failed" in msg or "name resolution" in msg:
                    gateway_unreachable = True
                logger.warning("IBKR scanner failed (scan_code={}): {}", code, exc)
                continue
            if attempt:
                roots = attempt
                if code != scan_code:
                    logger.warning(
                        "IBKR scanner scan_code={} unavailable/empty; using {}",
                        scan_code,
                        code,
                    )
                break

    if not roots and _catalog_fallback_enabled():
        logger.warning(
            "IBKR scanner empty/failed; using catalog fallback ({})",
            _CATALOG_PATH.name,
        )
        roots = load_catalog_fallback()

    if not roots:
        if gateway_unreachable:
            logger.error(
                "IBKR gateway unreachable; scanner skipped. "
                "Ensure ib-gateway-live is running on trading_network and "
                "IBKR_HOST resolves inside the app container "
                "(docker compose: IBKR_HOST=ib-gateway-live, IBKR_PORT=4003)."
            )
        else:
            logger.error(
                "IBKR scanner returned no futures roots "
                "(scan_code={}, instrument={}, location_code={}). "
                "Paper gateways often return COINDERIV-only hits; set "
                "IBKR_SCANNER_FALLBACK=catalog in the env file.",
                scan_code,
                instrument,
                location_code or "BROAD_FUT_US",
            )

    async with _cache_lock:
        _cache[key] = (now, roots)
    return list(roots)


def _normalize_stk_scan_params(
    instrument: str,
    location_code: str,
) -> tuple[str, str]:
    """IB expects instrument=STK and locationCode=STK.US.MAJOR (not swapped)."""
    inst = (instrument or "").strip() or _DEFAULT_STK_INSTRUMENT
    loc = (location_code or "").strip()
    # Common misconfig / plan shorthand: put location in instrument field.
    if inst.upper().startswith("STK."):
        if not loc:
            loc = inst
        inst = _DEFAULT_STK_INSTRUMENT
    if not loc:
        loc = _DEFAULT_STK_LOCATION
    return inst, loc


def _stk_locations_to_try(location_code: str) -> list[str]:
    ordered = [location_code.strip()] if location_code.strip() else []
    for loc in _STK_LOCATION_FALLBACKS:
        if loc not in ordered:
            ordered.append(loc)
    return ordered or list(_STK_LOCATION_FALLBACKS)


async def scan_stock_symbols_from_ib(
    ib: IB,
    *,
    scan_code: str,
    instrument: str,
    location_code: str,
    max_rows: int,
) -> list[ScannedRoot]:
    """Run IBKR STK scanner and return deduped stock symbols (ADR-026)."""
    inst, primary_loc = _normalize_stk_scan_params(instrument, location_code)
    hits: list[ScannedRoot] = []
    raw_total = 0
    last_loc = primary_loc

    for loc in _stk_locations_to_try(primary_loc):
        last_loc = loc
        try:
            raw_rows = await _fetch_scanner_rows(
                ib,
                scan_code=scan_code,
                instrument=inst,
                location_code=loc,
                max_rows=max_rows,
            )
        except Exception as exc:
            logger.warning(
                "IBKR STK scanner failed (instrument={}, location={}, "
                "scan_code={}): {}",
                inst,
                loc,
                scan_code,
                exc,
            )
            continue
        raw_total += len(raw_rows)
        for row in raw_rows:
            parsed = _parse_stock_scan_data(row)
            if parsed is not None:
                hits.append(parsed)
        if hits:
            if loc != primary_loc:
                logger.warning(
                    "IBKR STK location {} empty/failed; using {}",
                    primary_loc,
                    loc,
                )
            break

    stocks = dedupe_scan_hits_to_stocks(hits)
    if not stocks:
        logger.warning(
            "IBKR STK scanner returned no STK rows "
            "(instrument={}, location={}, scan_code={}, raw={})",
            inst,
            last_loc,
            scan_code,
            raw_total,
        )
    else:
        logger.info(
            "IBKR STK scanner returned {} symbol(s) "
            "(instrument={}, location={}, scan_code={}; "
            "ignore Error 162 'scanner subscription cancelled' — normal cleanup)",
            len(stocks),
            inst,
            last_loc,
            scan_code,
        )
    return stocks


async def resolve_ibkr_stock_symbols(
    client: BaseExchangeClient,
    *,
    scan_code: str = _DEFAULT_SCAN_CODE,
    instrument: str = _DEFAULT_STK_INSTRUMENT,
    location_code: str = _DEFAULT_STK_LOCATION,
    max_rows: int = 200,
    cache_ttl_sec: float = 3600.0,
) -> list[ScannedRoot]:
    """Return deduped STK symbols from scanner (cached). No catalog fallback."""
    inst, loc = _normalize_stk_scan_params(instrument, location_code)
    key = _cache_key(f"STK|{scan_code}", inst, loc, max_rows)
    now = time.time()
    async with _cache_lock:
        cached = _cache.get(key)
        if cached and now - cached[0] < cache_ttl_sec:
            return list(cached[1])

    scan_fn = getattr(client, "scan_stock_symbols", None)
    stocks: list[ScannedRoot] = []
    if callable(scan_fn):
        for code in _scan_codes_to_try(scan_code):
            try:
                attempt = await scan_fn(
                    scan_code=code,
                    instrument=inst,
                    location_code=loc,
                    max_rows=max_rows,
                )
            except Exception as exc:
                logger.warning(
                    "IBKR STK scanner failed (scan_code={}): {}", code, exc
                )
                continue
            if attempt:
                stocks = attempt
                if code != scan_code:
                    logger.warning(
                        "IBKR STK scan_code={} empty; using {}",
                        scan_code,
                        code,
                    )
                break

    if not stocks:
        logger.error(
            "IBKR STK scanner returned no symbols "
            "(scan_code={}, instrument={}, location_code={})",
            scan_code,
            inst,
            loc,
        )

    async with _cache_lock:
        _cache[key] = (now, stocks)
    return list(stocks)


def clear_scanner_cache_for_tests() -> None:
    """Clear in-memory scanner cache (unit tests only)."""
    _cache.clear()


__all__ = [
    "ScannedRoot",
    "clear_scanner_cache_for_tests",
    "dedupe_scan_hits_to_roots",
    "dedupe_scan_hits_to_stocks",
    "load_catalog_fallback",
    "resolve_ibkr_futures_roots",
    "resolve_ibkr_stock_symbols",
    "scan_futures_roots_from_ib",
    "scan_stock_symbols_from_ib",
]
