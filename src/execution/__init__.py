"""Execution engines for order management.

This module provides execution engines for different trading modes:
- ExchangeExecutionEngine: Places orders via exchange API (mainnet/testnet)
- PaperExecutionEngine: Simulates fills locally for backtesting

Example usage:
    # For exchange trading (mainnet or testnet)
    from src.execution import ExchangeExecutionEngine, ExecutionConfig
    engine = ExchangeExecutionEngine(client=binance_client, config=config)

    # For paper trading / backtesting
    from src.execution import PaperExecutionEngine, ExecutionConfig
    engine = PaperExecutionEngine(config=config, position_manager=pm)
"""

from src.execution.base import BaseExecutionEngine, ConfigurationError, ExecutionConfig
from src.execution.exchange import ExchangeExecutionEngine
from src.execution.paper import PaperExecutionEngine

# Backwards compatibility alias
ExecutionEngine = ExchangeExecutionEngine

__all__ = [
    "BaseExecutionEngine",
    "ConfigurationError",
    "ExecutionConfig",
    "ExchangeExecutionEngine",
    "ExecutionEngine",
    "PaperExecutionEngine",
]
