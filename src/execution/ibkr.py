"""IBKR execution engine (ADR-019 Phase 2)."""

from __future__ import annotations

from src.execution.base import ConfigurationError, ExecutionConfig
from src.execution.exchange import ExchangeExecutionEngine
from src.infra.exchange.base import BaseExchangeClient
from src.utils.logging import logger


class IBKRExecutionEngine(ExchangeExecutionEngine):
    """Execution engine for IBKR futures — no per-order leverage API."""

    def __init__(
        self,
        client: BaseExchangeClient,
        config: ExecutionConfig,
    ) -> None:
        super().__init__(client=client, config=config)
        logger.info("IBKRExecutionEngine initialized (timeout={}s)", config.order_timeout_seconds)

    def _validate_config(self) -> None:
        if self.config.leverage_ratio is not None:
            raise ConfigurationError("IBKR backend does not support leverage_ratio")
        if self.config.margin_mode is not None:
            raise ConfigurationError("IBKR backend does not support margin_mode")

    async def _ensure_leverage_and_margin(self, symbol: str) -> None:
        return


__all__ = ["IBKRExecutionEngine"]
