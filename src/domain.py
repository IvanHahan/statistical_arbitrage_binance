import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class Order(BaseModel):
    """Represents a trading order."""

    symbol: str
    side: Literal["BUY", "SELL"]
    qty: Optional[float] = None  # Quantity to trade
    quote_qty: Optional[float] = None  # Quote amount for the trade
    order_type: Literal["limit", "market"]  # 'limit' or 'market'
    price: Optional[float | str] = None  # Required for limit orders
    client_order_id: str = Field(
        default_factory=lambda: str(uuid.uuid4()),
        json_schema_extra={"description": "GUID for idempotency"},
    )
    status: Literal["NEW", "FILLED", "PARTIALLY_FILLED", "CANCELED", "REJECTED"] = "NEW"
    order_id: Optional[str] = None  # Exchange-assigned order ID
    filled_qty: float = 0.0
    avg_price: float = 0.0
    commission: float = 0.0
    latency_ms: int = 0
    market: Literal["spot", "futures"] = "futures"  # Market type


class TradeLeg(BaseModel):
    """Represents a single leg of a multi-leg trade signal.

    Attributes:
        symbol: Trading pair (e.g., 'BTCUSDT')
        side: Order side ('BUY' or 'SELL')
        target_size_usd: Target position size in USD
        expected_price: Expected price for sizing calculation
    """

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    symbol: str
    side: Literal["BUY", "SELL"]
    ratio: float = 1
    quantity: Optional[float] = None
    price: Optional[float] = None
    quote_qty: Optional[float] = None


class Signal(BaseModel):
    """Trading signal with multi-leg support.

    Represents a complete trade opportunity that may require multiple legs
    (e.g., buy one symbol, sell another for pair arbitrage).

    Attributes:
        signal_id: Unique identifier for this signal
        strategy: Metadata about the generating strategy
        signal_type: Type of signal ('OPEN' for entry, 'CLOSE' for exit, etc.)
        legs: List of individual trade legs to execute atomically
        confidence: Confidence score (0.0 to 1.0)
        metadata: Additional signal-specific data
        timestamp: Signal creation time in milliseconds since epoch
    """

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    strategy: str
    signal_type: Literal["OPEN", "CLOSE", "FORCE_CLOSE", "REBALANCE"]
    legs: List[TradeLeg]
    confidence: float = Field(ge=0.0, le=1.0)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    timestamp: int = Field(
        default_factory=lambda: int(datetime.now(timezone.utc).timestamp() * 1000)
    )


class ExecutionResult(BaseModel):
    """Result of executing a signal across all legs.

    Tracks success/failure and all filled orders for audit and position tracking.

    Attributes:
        execution_id: Unique identifier for this execution attempt
        signal_id: Reference to the source signal
        success: Whether execution succeeded (all legs filled)
        orders: List of filled OrderInfo for each leg
        total_latency_ms: Sum of latencies across all orders
        error: Error message if execution failed
        failed_symbols: Symbols of legs that raised exceptions
        timestamp: Execution completion time in milliseconds since epoch
    """

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    signal_id: str
    success: bool
    orders: List[Order]
    total_latency_ms: int
    error: Optional[str] = None
    failed_symbols: Optional[List[str]] = None
    timestamp: int = Field(default_factory=lambda: int(time.time() * 1000))


class SymbolInfo(BaseModel):
    """Information about a trading symbol."""

    symbol: str
    base_asset_precision: int
    quantity_precision: int
    quote_precision: int
    price_precision: int
    lot_size_filter: "LotSizeFilter"
    price_filter: "PriceFilter"
    notional_filter: Optional["NotionalFilter"] = None


class LotSizeFilter(BaseModel):
    """Lot size filter for a trading symbol."""

    min_qty: float
    max_qty: float
    step_size: float


class PriceFilter(BaseModel):
    """Price filter for a trading symbol."""

    min_price: float
    max_price: float
    tick_size: float


class NotionalFilter(BaseModel):
    """Notional (MIN_NOTIONAL / NOTIONAL) filter for a trading symbol.

    Captures the minimum notional value the exchange accepts for an order.
    Testnet default is 5 USDT; live may differ. A value of 0 means the
    filter is not set and the calibration should be skipped.

    Attributes:
        min_notional: Minimum notional in quote currency (e.g. 5.0 USDT).
        apply_to_market: Whether the filter applies to market orders.
        avg_price_mins: Number of minutes over which the average price is
            computed when sizing the notional check.
    """

    min_notional: float = 0.0
    apply_to_market: bool = True
    avg_price_mins: int = 0


class TickData(BaseModel):
    """Represents a single tick of market data."""

    symbol: str
    timestamp: int = Field(
        default_factory=lambda: int(datetime.now(timezone.utc).timestamp() * 1000)
    )
    price: float
    volume: float
    bid: float
    ask: float
    bid_volume: float
    ask_volume: float


class Candlestick(BaseModel):

    open_time: float
    close_time: float
    open: float
    high: float
    low: float
    close: float
    volume: float
    slow_ema: float
    fast_ema: float

    class Config:
        json_schema_extra = {
            "description": "OHLCV candlestick data from Binance futures"
        }

    @property
    def avg(self) -> float:
        return (self.open + self.high + self.low + self.close) / 4


class PositionInfo(BaseModel):
    """Position information for a trading symbol."""

    symbol: str
    break_even_price: float
    entry_price: float
    is_auto_add_margin: bool
    isolated_margin: float
    isolated_wallet: float
    leverage: int
    liquidation_price: float
    margin_type: str
    mark_price: float
    position_amt: float
    position_side: Literal["BOTH", "LONG", "SHORT"]
    un_realized_profit: float
    update_time: int


class AccountInfo(BaseModel):
    """Account information for a trading account."""

    total_initial_margin: float
    total_maint_margin: float
    total_wallet_balance: float
    total_unrealized_profit: float
    total_margin_balance: float
    total_position_initial_margin: float
    total_open_order_initial_margin: float
    total_cross_wallet_balance: float
    total_cross_un_pnl: float
    available_balance: float
    max_withdraw_amount: float
    positions: Optional[List["PositionInfo"]] = None


class AssetBalance(BaseModel):
    """Balance entry for a single asset in the futures account."""

    asset: str
    balance: float
    available_balance: float
    cross_wallet_balance: float
    cross_un_pnl: float
    max_withdraw_amount: float
    margin_available: bool = True
    update_time: int = 0


class FundingRateEntry(BaseModel):
    """Funding rate history entry for a futures symbol."""

    symbol: str
    funding_rate: float
    funding_time: int
    mark_price: Optional[float] = None


class OrderBook(BaseModel):
    """Order book (depth) for a trading symbol."""

    last_update_id: int
    bids: List[List[str]]
    asks: List[List[str]]
    symbol: Optional[str] = None
    message_output_time: Optional[int] = None
    transaction_time: Optional[int] = None


class LeverageResult(BaseModel):
    """Result of setting leverage for a futures symbol."""

    leverage: int
    max_notional_value: str
    symbol: str


class Position(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    strategy_type: str
    legs: List["PositionLeg"]
    entry_time: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    close_time: Optional[datetime] = None
    status: Literal[
        "OPEN", "PARTIALLY_FILLED", "CLOSED", "FAILED"
    ]  # OPEN, CLOSED, FAILED
    total_realized_pnl: float = 0.0
    total_unrealized_pnl: float = 0.0
    total_expected_pnl: float = 0.0
    metadata: dict = Field(default_factory=dict)

    @property
    def unrealized_pnl_pct(self) -> float:
        """Calculate total PnL percentage based on entry prices."""
        total_entry_value = self.metadata.get("position_budget_usd", 0.0)
        if total_entry_value == 0:
            return 0.0
        return self.total_unrealized_pnl / total_entry_value


class PositionLeg(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    position_id: str = ""
    symbol: str
    side: Literal["LONG", "SHORT"]  # LONG, SHORT
    status: Literal["OPEN", "CLOSED"] = "OPEN"
    entry_price: float
    expected_entry_price: float
    quantity: float
    current_price: float = 0.0
    exit_price: float = 0.0
    expected_exit_price: float = 0.0
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    expected_pnl: float = 0.0


class ZScoreStats(BaseModel):
    mean: float
    std: float


class ResidualStats(BaseModel):
    """Statistics for PCA residuals per asset."""

    mean: float
    std: float
    min: float
    max: float


class PCAComponentStats(BaseModel):

    n_components: int
    variance_explained: List[float]
    cumulative_variance: List[float]
    eigenvectors: List[List[float]]
    eigenvalues: List[float]
    correlation_matrix: List[List[float]]

    class Config:
        json_schema_extra = {
            "description": "PCA decomposition results from historical data"
        }


class PCAStatisticsMetadata(BaseModel):

    assets: List[str]
    computation_date: str
    data_start: str
    data_end: str
    n_samples: int
    n_assets: int
    n_components: int
    lookback_hours: int
    timeframe: str
    uses_returns: bool = (
        True  # Whether PCA was computed from returns (True) or prices (False)
    )


class PCABasketStatistics(BaseModel):

    basket_id: str
    assets: List[str]
    computation_date: str
    data_period: Dict[str, Any]  # {"start": str, "end": str, "days": int}
    pca: PCAComponentStats
    z_score_stats: Dict[str, ZScoreStats]
    residual_stats: Optional[Dict[str, ResidualStats]] = (
        None  # Per-asset residual statistics
    )
    metadata: PCAStatisticsMetadata

    class Config:
        json_schema_extra = {
            "description": "Pre-computed PCA statistics for multivariate arbitrage strategy"
        }


class Ticker24h(BaseModel):
    """24-hour ticker statistics for a trading symbol."""

    symbol: str
    open_time: int
    open_price: float
    high_price: float
    low_price: float
    last_price: float
    volume: float
    close_time: int
    quote_volume: float
    count: int
    taker_buy_volume: float
    taker_buy_quote_volume: float
    price_change: float
    price_change_percent: float
    weighted_avg_price: float
    first_id: int
    last_id: int


class ExchangeSymbol(BaseModel):
    """Symbol information from exchange."""

    symbol: str
    status: str
    base_asset: str
    quote_asset: str
    base_asset_precision: int
    quote_precision: int
    order_types: List[str] = Field(default_factory=list)
    iceberg_allowed: bool = False
    oco_allowed: bool = False
    quote_order_qty_market_allowed: bool = False
    allow_trailing_stop: bool = False
    cancel_replace_allowed: bool = False
    is_spot_trading_allowed: bool = False
    is_margin_trading_allowed: bool = False
    filters: List[Dict[str, Any]] = Field(default_factory=list)


class ExchangeInfo(BaseModel):
    """Exchange information containing all trading symbols."""

    timezone: str
    server_time: int
    symbols: List[ExchangeSymbol]
    rate_limits: List[Dict[str, Any]] = Field(default_factory=list)


class TelegramNotification(BaseModel):
    """Operator-facing alert published on the ``telegram:notify`` stream.

    Carries the rendered alert ``text`` and a ``level`` discriminator
    (``"info"`` / ``"warning"`` / ``"error"``) for future routing
    (e.g. errors to on-call, info to dev chat). The level is metadata
    only; rendering happens in the producer and the bot sends the
    text verbatim. See ADR-007.
    """

    text: str
    level: Literal["info", "warning", "error"] = "info"
