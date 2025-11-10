from pydantic import BaseModel, Field


class ExecutionConfig(BaseModel):
    """Configuration for order execution engine."""

    order_timeout_seconds: int = Field(
        default=50, description="Max time to wait for order fill"
    )
    poll_interval_ms: int = Field(
        default=100, description="Order status poll interval in ms"
    )
    max_order_retries: int = Field(default=3, description="Max retries")
    use_market_orders: bool = Field(
        default=False,
        description="Use market orders (faster, less control)",
    )
    default_order_type: str = Field(default="limit", description="Default order type")
    latency_target_ms: float = Field(
        default=500, description="Target execution latency"
    )
    max_orders_per_second: float = Field(
        default=1, description="Rate limiting for order placement"
    )
    position_size_usd: float = Field(
        default=1000.0, description="Default position size in USD"
    )
    # Futures-specific configuration
    leverage_ratio: float = Field(
        default=3.0,
        description="Leverage multiplier for futures trading (1-20x, conservative 2-5x)",
    )
    margin_mode: str = Field(
        default="ISOLATED", description="Margin mode: ISOLATED or CROSSED"
    )


class BaseExecutionEngine:
    """Base class for execution engines."""

    async def execute_signal(self, signal):
        """Execute a trading signal."""
        raise NotImplementedError("This method should be overridden by subclasses.")
