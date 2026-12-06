from typing import Optional

from src.execution.base import BaseExecutionEngine, ConfigurationError, ExecutionConfig
from src.execution.exchange import ExchangeExecutionEngine
from src.execution.ibkr import IBKRExecutionEngine
from src.execution.paper import PaperExecutionEngine
from src.infra.exchange.base import BaseExchangeClient
from src.infra.exchange.base import FuturesExchangeClient as FuturesExchangeClient


def create_execution_engine(
    config: ExecutionConfig,
    client: Optional["BaseExchangeClient"] = None,
) -> BaseExecutionEngine:
    if config.execution_mode == "paper":
        return PaperExecutionEngine(
            config=config,
        )
    elif config.execution_mode == "exchange":
        if client is None:
            raise ConfigurationError(
                "Exchange client is required for 'exchange' execution mode"
            )
        return ExchangeExecutionEngine(
            client=client,
            config=config,
        )
    else:
        raise ConfigurationError(
            f"Invalid execution_mode: {config.execution_mode}. "
            f"Must be 'paper' or 'exchange'"
        )


# Backwards compatibility alias
ExecutionEngine = ExchangeExecutionEngine

__all__ = [
    "BaseExecutionEngine",
    "ConfigurationError",
    "ExecutionConfig",
    "ExchangeExecutionEngine",
    "ExecutionEngine",
    "PaperExecutionEngine",
    "IBKRExecutionEngine",
    "create_execution_engine",
]
