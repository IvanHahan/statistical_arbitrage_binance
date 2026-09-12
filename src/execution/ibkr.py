"""IBKR execution engine (ADR-019 Phase 2, ADR-023 sizing, ADR-026 STK)."""

from __future__ import annotations

import math

from src.agent_pipeline.ibkr_futures_map import futures_notional_per_contract
from src.domain import Order
from src.execution.base import ConfigurationError, ExecutionConfig
from src.execution.exchange import ExchangeExecutionEngine
from src.infra.exchange.base import BaseExchangeClient
from src.infra.exchange.ibkr_contracts import is_registered_stock
from src.utils.logging import logger


class IBKRExecutionEngine(ExchangeExecutionEngine):
    """Execution engine for IBKR futures/stocks — no per-order leverage API."""

    def __init__(
        self,
        client: BaseExchangeClient,
        config: ExecutionConfig,
    ) -> None:
        super().__init__(client=client, config=config)
        logger.info(
            "IBKRExecutionEngine initialized (timeout={}s)",
            config.order_timeout_seconds,
        )

    def _validate_config(self) -> None:
        if self.config.leverage_ratio is not None:
            raise ConfigurationError("IBKR backend does not support leverage_ratio")
        if self.config.margin_mode is not None:
            raise ConfigurationError("IBKR backend does not support margin_mode")

    async def _ensure_leverage_and_margin(self, symbol: str) -> None:
        return

    async def _calibrate_order(
        self,
        order: Order,
        expected_price: float | None = None,
    ) -> Order:
        """Convert USD budget to contract qty (FUT) or share qty (STK)."""
        qty = float(order.qty or 0)
        if qty > 0:
            order.qty = max(1, int(qty))
            return order

        mid = expected_price if expected_price and expected_price > 0 else 0.0
        if mid <= 0:
            try:
                ticker = await self.client.fetch_book_ticker(order.symbol)
                bid = float(ticker.get("bid_price") or 0)
                ask = float(ticker.get("ask_price") or 0)
                mid = (bid + ask) / 2 if bid and ask else max(bid, ask)
            except Exception as exc:
                logger.debug(
                    "IBKR calibrate: book ticker failed for {}: {}",
                    order.symbol,
                    exc,
                )

        if order.quote_qty and order.quote_qty > 0 and mid > 0:
            if is_registered_stock(order.symbol):
                order.qty = max(1, int(math.floor(order.quote_qty / mid)))
            else:
                notional = futures_notional_per_contract(order.symbol, mid)
                if notional > 0:
                    order.qty = max(1, int(math.floor(order.quote_qty / notional)))
                else:
                    order.qty = 1
        elif qty <= 0:
            order.qty = 1

        return order


__all__ = ["IBKRExecutionEngine"]
