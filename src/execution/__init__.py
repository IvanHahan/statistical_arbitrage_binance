from typing import TYPE_CHECKING, Optional

from src.execution.base import BaseExecutionEngine, ConfigurationError, ExecutionConfig
from src.execution.exchange import ExchangeExecutionEngine
from src.execution.paper import PaperExecutionEngine

if TYPE_CHECKING:
    from src.infra.exchange import BinanceClient
    from src.position_manager import BasePositionManager
    from src.streams.consumer import BaseConsumer
    from src.streams.publisher import BasePublisher


def create_execution_engine(
    config: ExecutionConfig,
    client: Optional["BinanceClient"] = None,
    position_manager: Optional["BasePositionManager"] = None,
    consumer: Optional["BaseConsumer"] = None,
    publisher: Optional["BasePublisher"] = None,
) -> BaseExecutionEngine:
    if config.execution_mode == "paper":
        return PaperExecutionEngine(
            config=config,
            position_manager=position_manager,
            consumer=consumer,
            publisher=publisher,
        )
    elif config.execution_mode == "exchange":
        if client is None:
            raise ConfigurationError(
                "BinanceClient is required for 'exchange' execution mode"
            )
        return ExchangeExecutionEngine(
            client=client,
            config=config,
            position_manager=position_manager,
            consumer=consumer,
            publisher=publisher,
        )
    else:
        raise ConfigurationError(
            f"Invalid execution_mode: {config.execution_mode}. "
            f"Must be 'paper' or 'exchange'"
        )


# Backwards compatibility alias
ExecutionEngine = ExchangeExecutionEngine

execution_engine_: BaseExecutionEngine = None


def init_execution_engine(
    config: ExecutionConfig,
) -> None:
    global execution_engine_
    execution_engine_ = create_execution_engine(
        config,
    )


__all__ = [
    "BaseExecutionEngine",
    "ConfigurationError",
    "ExecutionConfig",
    "ExchangeExecutionEngine",
    "ExecutionEngine",
    "PaperExecutionEngine",
    "create_execution_engine",
]
