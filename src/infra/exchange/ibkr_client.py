"""Interactive Brokers client via IB Gateway (ADR-019 Phase 2)."""

from __future__ import annotations

import asyncio
import math
import time
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from ib_async import IB, Future, LimitOrder, MarketOrder, Trade
from ib_async import Order as IBOrder
from ib_async.ib import StartupFetchNONE

from src.domain import (
    AccountInfo,
    Candlestick,
    ExchangeInfo,
    LotSizeFilter,
    Order,
    PositionInfo,
    PriceFilter,
    SymbolInfo,
    Ticker24h,
)
from src.infra.exchange.base import BaseExchangeClient, ExchangeClientError
from src.infra.exchange.ibkr_config import IBKRClientConfig
from src.infra.exchange.ibkr_contract_resolve import pick_front_month_contract
from src.infra.exchange.ibkr_contracts import (
    ContractPurpose,
    bootstrap_ibkr_root_map,
    build_stock_contract,
    ibkr_stock_symbol_variants,
    is_registered_stock,
    lookup_exchange_currency,
    normalize_symbol,
    register_stock_from_scan,
)
from src.infra.exchange.ibkr_scanner import (
    ScannedRoot,
    scan_futures_roots_from_ib,
    scan_stock_symbols_from_ib,
)
from src.infra.exchange.ibkr_ticker import ib_ticker_quote
from src.utils.logging import logger


class IBKRClientError(ExchangeClientError):
    """Base exception for IBKR API errors."""


_TIMEFRAME_TO_BAR: dict[str, str] = {
    "1m": "1 min",
    "3m": "3 mins",
    "5m": "5 mins",
    "15m": "15 mins",
    "30m": "30 mins",
    "1h": "1 hour",
    "2h": "2 hours",
    "4h": "4 hours",
    "1d": "1 day",
}


def _bar_size(timeframe: str) -> str:
    if timeframe not in _TIMEFRAME_TO_BAR:
        raise IBKRClientError(f"Unsupported IBKR timeframe: {timeframe}")
    return _TIMEFRAME_TO_BAR[timeframe]


def _duration_str(start_ms: Optional[int], end_ms: Optional[int], limit: int) -> str:
    if start_ms is not None and end_ms is not None and end_ms > start_ms:
        days = max(1, math.ceil((end_ms - start_ms) / (86400 * 1000)))
        return f"{days} D"
    return f"{max(limit, 1)} D"


def _bar_date_to_ms(bar_date: Any) -> int:
    """Convert IB bar.date to epoch ms (supports datetime, date, epoch)."""
    if isinstance(bar_date, datetime):
        dt = bar_date
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    if isinstance(bar_date, date):
        # Daily bars with formatDate=1 return datetime.date (no .timestamp()).
        dt = datetime.combine(bar_date, datetime.min.time(), tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    if isinstance(bar_date, (int, float)):
        return int(float(bar_date) * 1000)
    ts_fn = getattr(bar_date, "timestamp", None)
    if callable(ts_fn):
        return int(ts_fn() * 1000)
    raise IBKRClientError(f"Unsupported IB bar date type: {type(bar_date)!r}")


def _bars_to_candlesticks(bars: Any) -> List[Candlestick]:
    out: List[Candlestick] = []
    for bar in bars or []:
        open_ms = _bar_date_to_ms(bar.date)
        close_ms = open_ms
        out.append(
            Candlestick(
                open_time=float(open_ms),
                close_time=float(close_ms),
                open=float(bar.open),
                high=float(bar.high),
                low=float(bar.low),
                close=float(bar.close),
                volume=float(bar.volume),
                slow_ema=0.0,
                fast_ema=0.0,
            )
        )
    return out


# Account summary tags mapped to AccountInfo numerics (IB sends strings too).
_ACCOUNT_SUMMARY_NUMERIC_TAGS = frozenset(
    {
        "InitMarginReq",
        "MaintMarginReq",
        "NetLiquidation",
        "UnrealizedPnL",
        "FullInitMarginReq",
        "TotalCashValue",
        "AvailableFunds",
    }
)


def _parse_account_summary_row(tag: str, value: Any) -> Optional[float]:
    """Parse IB account summary value; skip non-numeric tags (e.g. AccountType)."""
    if value is None or value == "":
        return None
    if tag not in _ACCOUNT_SUMMARY_NUMERIC_TAGS:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        logger.debug("Skipping non-numeric account summary {}={!r}", tag, value)
        return None


def _account_summary_values(summary: Any) -> dict[str, float]:
    values: dict[str, float] = {}
    for row in summary or []:
        parsed = _parse_account_summary_row(getattr(row, "tag", ""), row.value)
        if parsed is not None:
            values[row.tag] = parsed
    return values


class IBKRClient(BaseExchangeClient):
    """Async IBKR client wrapping ``ib_async.Ib``."""

    def __init__(
        self,
        config: IBKRClientConfig,
        ib: Optional[IB] = None,
    ) -> None:
        self.config = config
        self._ib = ib or IB()
        self._connected = False
        self._execution_contract_cache: dict[str, Any] = {}
        logger.info(
            "IBKRClient initialized (mode={}, host={}:{})",
            config.mode,
            config.host,
            config.port,
        )

    @property
    def ib(self) -> IB:
        return self._ib

    async def _tcp_port_open(self, timeout: float = 5.0) -> bool:
        """True when gateway socat accepts TCP (API may still be logging in)."""
        try:
            _reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.config.host, self.config.port),
                timeout=timeout,
            )
            writer.close()
            await writer.wait_closed()
            return True
        except Exception:
            return False

    async def ensure_connected(self) -> None:
        if self._connected and self._ib.isConnected():
            return
        last_error: Optional[Exception] = None
        for attempt in range(1, self.config.connect_max_retries + 1):
            if self._ib.isConnected():
                self._ib.disconnect()
            tcp_up = await self._tcp_port_open()
            if not tcp_up:
                logger.warning(
                    "IBKR gateway socat {}:{} not reachable yet (attempt {}/{})",
                    self.config.host,
                    self.config.port,
                    attempt,
                    self.config.connect_max_retries,
                )
            try:
                await self._ib.connectAsync(
                    self.config.host,
                    self.config.port,
                    clientId=self.config.client_id,
                    readonly=False,
                    timeout=self.config.connect_timeout,
                    fetchFields=StartupFetchNONE,
                )
                self._connected = True
                bootstrapped = bootstrap_ibkr_root_map()
                if bootstrapped:
                    logger.info(
                        "IBKR root map bootstrapped with {} catalog/default root(s)",
                        bootstrapped,
                    )
                self._ib.reqMarketDataType(self.config.market_data_type)
                if self.config.market_data_type != 1:
                    logger.info(
                        "IBKR market data type={} (3=delayed; live subs need 1)",
                        self.config.market_data_type,
                    )
                logger.info(
                    "IBKRClient connected to gateway (attempt {}/{})",
                    attempt,
                    self.config.connect_max_retries,
                )
                return
            except Exception as exc:
                last_error = exc
                hint = ""
                if (
                    isinstance(exc, TimeoutError)
                    or "TimeoutError" in type(exc).__name__
                ):
                    if tcp_up:
                        hint = (
                            " Socat port is open but IB API login is not complete — "
                            "approve IB Key 2FA on your phone and check "
                            "'docker compose logs ib-gateway-live'."
                        )
                    else:
                        hint = (
                            " Gateway container may still be starting — "
                            "check 'docker compose ps ib-gateway-live'."
                        )
                logger.warning(
                    "IBKR connect attempt {}/{} to {}:{} failed: {}{}",
                    attempt,
                    self.config.connect_max_retries,
                    self.config.host,
                    self.config.port,
                    exc or type(exc).__name__,
                    hint,
                )
                if attempt < self.config.connect_max_retries:
                    await asyncio.sleep(min(2.0 * attempt, 10.0))
        raise IBKRClientError(
            f"IB Gateway connect failed after {self.config.connect_max_retries} "
            f"attempt(s): {last_error}. If TimeoutError, complete IB Key 2FA and "
            f"verify login in 'docker compose logs ib-gateway-live'."
        ) from last_error

    async def close(self) -> None:
        if self._ib.isConnected():
            self._ib.disconnect()
        self._connected = False
        logger.info("IBKRClient disconnected")

    async def test_connection(self) -> bool:
        try:
            await self.ensure_connected()
            return self._ib.isConnected()
        except IBKRClientError:
            return False

    def get_status(self) -> Dict[str, Any]:
        return {
            "exchange": "ibkr",
            "mode": self.config.mode,
            "connected": self._ib.isConnected(),
            "host": self.config.host,
            "port": self.config.port,
            "client_id": self.config.client_id,
        }

    async def _resolve_contract(
        self,
        symbol: str,
        purpose: ContractPurpose = "execution",
    ) -> Any:
        root = normalize_symbol(symbol)
        if purpose == "execution" and root in self._execution_contract_cache:
            return self._execution_contract_cache[root]

        if is_registered_stock(root):
            template = build_stock_contract(root)
            qualified = await self._ib.qualifyContractsAsync(template)
            if not qualified:
                raise IBKRClientError(f"Could not qualify IBKR STK for {root}")
            resolved = qualified[0]
            if purpose == "execution":
                self._execution_contract_cache[root] = resolved
            return resolved

        exchange, currency = lookup_exchange_currency(root)
        template = Future(symbol=root, exchange=exchange, currency=currency)

        # Front-month FUT supports endDateTime on historical requests; ContFuture
        # does not (IB error 10339). Discovery and execution both use front month.
        details = await self._ib.reqContractDetailsAsync(template)
        if not details:
            qualified = await self._ib.qualifyContractsAsync(template)
            if not qualified:
                raise IBKRClientError(f"Could not qualify IBKR contract for {root}")
            resolved = pick_front_month_contract(qualified)
        else:
            resolved = pick_front_month_contract([d.contract for d in details])

        if purpose == "execution":
            self._execution_contract_cache[root] = resolved
        return resolved

    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str = "1m",
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
        limit: int = 100,
        timeout: float = 30,
        max_retries: int = 3,
    ) -> List[Candlestick]:
        await self.ensure_connected()
        contract = await self._resolve_contract(symbol, purpose="discovery")
        bar_size = _bar_size(timeframe)
        duration = _duration_str(start_time, end_time, limit)
        end_dt = ""
        if end_time is not None:
            end_dt = datetime.fromtimestamp(end_time / 1000, tz=timezone.utc)

        last_error: Optional[str] = None
        for attempt in range(1, max_retries + 1):
            try:
                bars = await asyncio.wait_for(
                    self._ib.reqHistoricalDataAsync(
                        contract,
                        endDateTime=end_dt,
                        durationStr=duration,
                        barSizeSetting=bar_size,
                        whatToShow="TRADES",
                        useRTH=False,
                        formatDate=1,
                    ),
                    timeout=timeout,
                )
                candles = _bars_to_candlesticks(bars)
                if start_time is not None:
                    candles = [c for c in candles if c.open_time >= start_time]
                if limit and len(candles) > limit:
                    candles = candles[-limit:]
                return candles
            except Exception as exc:
                last_error = str(exc)
                logger.warning(
                    "IBKR fetch_ohlcv attempt {} failed for {}: {}",
                    attempt,
                    symbol,
                    exc,
                )
                await asyncio.sleep(1.5 * attempt)
        raise IBKRClientError(
            f"Failed to fetch OHLCV for {symbol} after {max_retries} attempts: "
            f"{last_error}"
        )

    async def fetch_book_ticker(self, symbol: str) -> Dict[str, Any]:
        await self.ensure_connected()
        contract = await self._resolve_contract(symbol, purpose="execution")
        tickers = await self._ib.reqTickersAsync(contract)
        if not tickers:
            raise IBKRClientError(f"No ticker for {symbol}")
        t = tickers[0]
        quote = ib_ticker_quote(t)
        if quote is None:
            raise IBKRClientError(f"No usable price for {symbol}")
        price, bid, ask, bid_qty, ask_qty = quote
        return {
            "symbol": normalize_symbol(symbol),
            "bid_price": bid,
            "ask_price": ask,
            "bid_qty": bid_qty,
            "ask_qty": ask_qty,
            "time": int(time.time() * 1000),
        }

    async def fetch_book_tickers(self) -> List[Dict[str, Any]]:
        return []

    async def fetch_all_tickers(self) -> List[Ticker24h]:
        return []

    async def get_exchange_info(self) -> ExchangeInfo:
        return ExchangeInfo(symbols=[])

    async def get_symbol_info(self, symbol: str) -> SymbolInfo:
        return SymbolInfo(
            symbol=normalize_symbol(symbol),
            base_asset_precision=0,
            quantity_precision=0,
            quote_precision=2,
            price_precision=2,
            lot_size_filter=LotSizeFilter(min_qty=1.0, max_qty=1e9, step_size=1.0),
            price_filter=PriceFilter(min_price=0.0, max_price=1e9, tick_size=0.01),
        )

    async def account_info(self) -> AccountInfo:
        await self.ensure_connected()
        summary = await self._ib.accountSummaryAsync()
        values = _account_summary_values(summary)
        positions_raw = await self._ib.reqPositionsAsync()
        positions = [_position_from_ib(p) for p in positions_raw]
        return AccountInfo(
            total_initial_margin=values.get("InitMarginReq", 0.0),
            total_maint_margin=values.get("MaintMarginReq", 0.0),
            total_wallet_balance=values.get("NetLiquidation", 0.0),
            total_unrealized_profit=values.get("UnrealizedPnL", 0.0),
            total_margin_balance=values.get("FullInitMarginReq", 0.0),
            total_position_initial_margin=values.get("InitMarginReq", 0.0),
            total_open_order_initial_margin=0.0,
            total_cross_wallet_balance=values.get("TotalCashValue", 0.0),
            total_cross_un_pnl=values.get("UnrealizedPnL", 0.0),
            available_balance=values.get("AvailableFunds", 0.0),
            max_withdraw_amount=values.get("AvailableFunds", 0.0),
            positions=positions,
        )

    async def get_position_info(
        self, symbol: Optional[str] = None
    ) -> List[PositionInfo]:
        await self.ensure_connected()
        positions = await self._ib.reqPositionsAsync()
        out = [_position_from_ib(p) for p in positions]
        if symbol is not None:
            root = normalize_symbol(symbol)
            out = [p for p in out if normalize_symbol(p.symbol) == root]
        return out

    async def place_order(self, order: Order) -> Order:
        await self.ensure_connected()
        contract = await self._resolve_contract(order.symbol, purpose="execution")
        qty = float(order.qty or 0)
        if qty <= 0:
            raise IBKRClientError(f"Invalid order qty for {order.symbol}: {order.qty}")

        action = order.side.upper()
        ib_order: IBOrder
        if order.order_type == "limit" and order.price is not None:
            ib_order = LimitOrder(action, qty, float(order.price))
        else:
            ib_order = MarketOrder(action, qty)

        trade: Trade = self._ib.placeOrder(contract, ib_order)
        await self._wait_for_fill(trade)

        fill_price = float(trade.orderStatus.avgFillPrice or 0)
        filled_qty = float(trade.orderStatus.filled or 0)
        order.order_id = str(trade.order.orderId)
        order.avg_price = fill_price
        order.filled_qty = filled_qty
        order.status = _map_order_status(trade.orderStatus.status)
        logger.info(
            "IBKR order placed: {} {} {} (avg_price={}, filled={})",
            order.symbol,
            order.side,
            qty,
            fill_price,
            filled_qty,
        )
        return order

    async def _wait_for_fill(self, trade: Trade, timeout: float = 30.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            status = trade.orderStatus.status
            if status in {"Filled", "Cancelled", "Inactive"}:
                return
            await asyncio.sleep(0.2)
        logger.warning(
            "IBKR order {} timed out waiting for fill (status={})",
            trade.order.orderId,
            trade.orderStatus.status,
        )

    async def cancel_order(self, symbol: str, order_id: str) -> bool:
        await self.ensure_connected()
        for trade in self._ib.trades():
            if str(trade.order.orderId) == str(order_id):
                self._ib.cancelOrder(trade.order)
                return True
        return False

    async def fetch_order(
        self,
        symbol: str,
        order_id: Optional[str] = None,
        client_order_id: Optional[str] = None,
    ) -> Order:
        await self.ensure_connected()
        for trade in self._ib.trades():
            if order_id and str(trade.order.orderId) != str(order_id):
                continue
            if client_order_id and trade.order.orderRef != client_order_id:
                continue
            return Order(
                symbol=normalize_symbol(symbol),
                side=str(trade.order.action).upper(),
                qty=float(trade.order.totalQuantity),
                order_type="market"
                if isinstance(trade.order, MarketOrder)
                else "limit",
                order_id=str(trade.order.orderId),
                status=_map_order_status(trade.orderStatus.status),
                filled_qty=float(trade.orderStatus.filled or 0),
                avg_price=float(trade.orderStatus.avgFillPrice or 0),
            )
        raise IBKRClientError(f"Order not found: {order_id or client_order_id}")

    async def scan_futures_roots(
        self,
        *,
        scan_code: str = "MOST_ACTIVE",
        instrument: str = "FUT.US",
        location_code: str = "",
        max_rows: int = 300,
    ) -> List[ScannedRoot]:
        """Run IBKR Market Scanner and return deduped futures roots (ADR-024)."""
        await self.ensure_connected()
        return await scan_futures_roots_from_ib(
            self._ib,
            scan_code=scan_code,
            instrument=instrument,
            location_code=location_code,
            max_rows=max_rows,
        )

    async def scan_stock_symbols(
        self,
        *,
        scan_code: str = "MOST_ACTIVE",
        instrument: str = "STK",
        location_code: str = "STK.US.MAJOR",
        max_rows: int = 200,
    ) -> List[ScannedRoot]:
        """Run IBKR STK Market Scanner and return deduped symbols (ADR-026)."""
        await self.ensure_connected()
        return await scan_stock_symbols_from_ib(
            self._ib,
            scan_code=scan_code,
            instrument=instrument,
            location_code=location_code,
            max_rows=max_rows,
        )

    async def qualify_stock_symbols(
        self,
        symbols: Sequence[str],
        *,
        concurrency: int = 5,
    ) -> Dict[str, str]:
        """Qualify SMART STK contracts; map input ticker → IB execution symbol.

        Finviz share-class spellings (``BRK-B``) are tried as IBKR forms
        (``BRK B``, ``BRK.B``). Only contracts with ``conId > 0`` count.
        """
        await self.ensure_connected()
        sem = asyncio.Semaphore(max(1, concurrency))
        ok: Dict[str, str] = {}
        lock = asyncio.Lock()

        async def _one(raw: str) -> None:
            source = (raw or "").strip().upper()
            if not source:
                return
            async with sem:
                for variant in ibkr_stock_symbol_variants(source):
                    register_stock_from_scan(variant, "SMART", "USD")
                    try:
                        template = build_stock_contract(variant)
                        qualified = await self._ib.qualifyContractsAsync(template)
                    except Exception as exc:
                        logger.debug(
                            "IBKR STK qualify failed for {} (as {}): {}",
                            source,
                            variant,
                            exc,
                        )
                        continue
                    if not qualified:
                        continue
                    contract = qualified[0]
                    con_id = int(getattr(contract, "conId", 0) or 0)
                    if con_id <= 0:
                        logger.debug(
                            "IBKR STK qualify rejected {} (as {}): conId={}",
                            source,
                            variant,
                            con_id,
                        )
                        continue
                    ib_sym = normalize_symbol(
                        getattr(contract, "symbol", "") or variant
                    )
                    register_stock_from_scan(ib_sym, "SMART", "USD")
                    # Also register the Finviz key so sizing lookups work either way.
                    if source != ib_sym:
                        register_stock_from_scan(source, "SMART", "USD")
                    async with lock:
                        ok[source] = ib_sym
                    return
                logger.debug("IBKR STK qualify: no variant worked for {}", source)

        await asyncio.gather(*[_one(s) for s in symbols])
        logger.info(
            "IBKR STK qualify: {}/{} symbols tradable via SMART",
            len(ok),
            len(list(symbols)),
        )
        return ok


def _map_order_status(status: str) -> str:
    mapping = {
        "Filled": "FILLED",
        "Cancelled": "CANCELED",
        "Submitted": "NEW",
        "PreSubmitted": "NEW",
        "Inactive": "REJECTED",
    }
    return mapping.get(status, "NEW")


def _position_from_ib(position: Any) -> PositionInfo:
    contract = position.contract
    symbol = normalize_symbol(getattr(contract, "symbol", "") or "")
    qty = float(position.position)
    side = "LONG" if qty >= 0 else "SHORT"
    return PositionInfo(
        symbol=symbol,
        break_even_price=float(position.avgCost or 0),
        entry_price=float(position.avgCost or 0),
        is_auto_add_margin=False,
        isolated_margin=0.0,
        isolated_wallet=0.0,
        leverage=1,
        liquidation_price=0.0,
        margin_type="CROSS",
        mark_price=float(position.avgCost or 0),
        position_amt=qty,
        position_side=side if side in {"LONG", "SHORT"} else "BOTH",
        un_realized_profit=0.0,
        update_time=int(time.time() * 1000),
    )


__all__ = ["IBKRClient", "IBKRClientError"]
