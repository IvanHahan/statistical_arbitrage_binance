"""Execution engines for order management.

This module provides execution engines for different trading modes:
- ExchangeExecutionEngine: Places orders via exchange API (mainnet/testnet)
- PaperExecutionEngine: Simulates fills locally for backtesting

Example usage:
    # Create engine via factory (recommended, respects config)
    from src.execution import create_execution_engine, ExecutionConfig
    config = ExecutionConfig(execution_mode='paper')
    engine = create_execution_engine(config, position_manager=pm, consumer=consumer, publisher=publisher)

    # For exchange trading (mainnet or testnet)
    from src.execution import ExchangeExecutionEngine, ExecutionConfig
    engine = ExchangeExecutionEngine(client=binance_client, config=config)

    # For paper trading / backtesting
    from src.execution import PaperExecutionEngine, ExecutionConfig
    engine = PaperExecutionEngine(config=config, position_manager=pm)
"""

from typing import TYPE_CHECKING, Optional

from src.execution.base import BaseExecutionEngine, ConfigurationError, ExecutionConfig
from src.execution.exchange import ExchangeExecutionEngine
from src.execution.paper import PaperExecutionEngine

if TYPE_CHECKING:
    from src.infra.exchange import BinanceClient
    from src.position_manager import PositionManager
    from src.streams.consumer import BaseConsumer
    from src.streams.publisher import BasePublisher


def create_execution_engine(
    config: ExecutionConfig,
    client: Optional["BinanceClient"] = None,
    position_manager: Optional["PositionManager"] = None,
    consumer: Optional["BaseConsumer"] = None,
    publisher: Optional["BasePublisher"] = None,
) -> BaseExecutionEngine:
    """Factory function to create an execution engine based on configuration.

    Args:
        config: ExecutionConfig with execution_mode field
        client: BinanceClient instance (required for 'exchange' mode, ignored for 'paper')
        position_manager: Optional PositionManager for syncing positions
        consumer: Optional BaseConsumer for listening to signal streams
        publisher: Optional BasePublisher for publishing execution results

    Returns:
        BaseExecutionEngine: Either PaperExecutionEngine or ExchangeExecutionEngine
                           based on config.execution_mode

    Raises:
        ConfigurationError: If 'exchange' mode is requested but client is None

    Example:
        >>> config = ExecutionConfig(execution_mode='paper')
        >>> engine = create_execution_engine(config, position_manager=pm)
        >>> isinstance(engine, PaperExecutionEngine)
        True
    """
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

__all__ = [
    "BaseExecutionEngine",
    "ConfigurationError",
    "ExecutionConfig",
    "ExchangeExecutionEngine",
    "ExecutionEngine",
    "PaperExecutionEngine",
    "create_execution_engine",
]
