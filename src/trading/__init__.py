"""Trading execution module.

Handles signal consumption, order execution, and portfolio tracking.
"""

from src.trading.signal_consumer import SignalConsumer, SignalConsumerConfig

__all__ = ["SignalConsumer", "SignalConsumerConfig"]
