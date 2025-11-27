from typing import TYPE_CHECKING, Optional

from src.execution.base import BaseExecutionEngine, ConfigurationError, ExecutionConfig
from src.execution.exchange import ExchangeExecutionEngine
from src.execution.paper import PaperExecutionEngine
from src.infra.exchange import get_binance_rest_client
from src.position_manager import get_position_manager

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

_execution_engine: BaseExecutionEngine = None


def init_execution_engine(
    config: ExecutionConfig = ExecutionConfig(),
    client: Optional["BinanceClient"] = None,
    position_manager: Optional["BasePositionManager"] = None,
    consumer: Optional["BaseConsumer"] = None,
    publisher: Optional["BasePublisher"] = None,
) -> None:
    global _execution_engine
    position_manager = position_manager or get_position_manager()
    assert position_manager is not None, "Position manager must be initialized"
    assert (
        client is not None or config.execution_mode == "paper"
    ), "BinanceClient must be provided for 'exchange' execution mode"
    client = client or get_binance_rest_client()
    assert (
        client is not None or config.execution_mode == "paper"
    ), "Global BinanceClient is not initialized for 'exchange' execution mode"
    _execution_engine = create_execution_engine(
        config,
        client=client,
        position_manager=position_manager,
        consumer=consumer,
        publisher=publisher,
    )


def get_execution_engine() -> BaseExecutionEngine:
    """Get the global execution engine instance.

    Returns:
        BaseExecutionEngine: The initialized execution engine
    """
    return _execution_engine


__all__ = [
    "BaseExecutionEngine",
    "ConfigurationError",
    "ExecutionConfig",
    "ExchangeExecutionEngine",
    "ExecutionEngine",
    "PaperExecutionEngine",
    "create_execution_engine",
]
