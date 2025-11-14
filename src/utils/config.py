"""Configuration management for the trading system.

Handles loading and validation of configuration from environment variables,
YAML files, and default values.
"""

from pathlib import Path
from typing import Any, Dict, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings as PydanticBaseSettings
from pydantic_settings import SettingsConfigDict


class MarketCollectorConfig(BaseModel):
    """Market data collector configuration settings."""

    symbols: list[str] = Field(
        default=["BTCUSDT", "ETHUSDT"], description="Symbols to collect market data for"
    )
    stream_prefix: str = Field(
        default="market_data", description="Prefix for Redis stream keys"
    )


class PairTradingConfig(BaseModel):
    """Pairs trading strategy configuration settings."""

    pair: tuple[str, str] = Field(
        default=("BTCUSDT", "ETHUSDT"), description="Trading pair symbols"
    )
    lookback_period: int = Field(
        default=50, description="Lookback period for calculating spread statistics"
    )
    zscore_entry: float = Field(
        default=2.0, description="Z-score threshold to enter a pair trade"
    )
    zscore_exit: float = Field(
        default=0.5, description="Z-score threshold to exit a pair trade"
    )
    max_positions: int = Field(
        default=5, description="Maximum number of concurrent pair positions"
    )
    max_holding_period: int = Field(
        default=86400, description="Maximum holding period for a pair trade in seconds"
    )


class DatabaseConfig(PydanticBaseSettings):
    """Database configuration settings."""

    model_config = SettingsConfigDict(env_prefix="database_")

    host: str = Field(default="localhost", description="Database host")
    port: int = Field(default=5432, description="Database port")
    name: str = Field(default="trading_db", description="Database name")
    user: str = Field(default="postgres", description="Database user")
    password: str = Field(default="postgres", description="Database password")

    # Connection pool settings
    min_pool_size: int = Field(default=5, description="Minimum connection pool size")
    max_pool_size: int = Field(default=20, description="Maximum connection pool size")
    pool_timeout: int = Field(default=30, description="Pool timeout in seconds")

    # TimescaleDB specific settings
    timescaledb: Optional[Dict[str, Any]] = Field(
        default=None, description="TimescaleDB specific configuration"
    )

    @property
    def url(self) -> str:
        """Get PostgreSQL connection URL."""
        return f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.name}"

    @property
    def async_url(self) -> str:
        """Get asyncpg connection URL."""
        return f"postgresql+asyncpg://{self.user}:{self.password}@{self.host}:{self.port}/{self.name}"


class RedisConfig(PydanticBaseSettings):
    """Redis configuration settings."""

    model_config = SettingsConfigDict(env_prefix="redis_")

    host: str = Field(default="localhost", description="Redis host")
    port: int = Field(default=6379, description="Redis port")
    db: int = Field(default=0, description="Redis database number")
    password: Optional[str] = Field(default=None, description="Redis password")

    # Connection settings
    socket_timeout: int = Field(default=5, description="Socket timeout in seconds")
    socket_connect_timeout: int = Field(
        default=5, description="Socket connect timeout in seconds"
    )
    retry_on_timeout: bool = Field(default=True, description="Retry on timeout")

    @property
    def url(self) -> str:
        """Get Redis connection URL."""
        auth = f":{self.password}@" if self.password else ""
        return f"redis://{auth}{self.host}:{self.port}/{self.db}"


class BinanceConfig(PydanticBaseSettings):
    """Binance API configuration settings."""

    model_config = SettingsConfigDict(env_prefix="binance_")

    api_key: str = Field(default="", description="Binance API key")
    secret_key: str = Field(default="", description="Binance secret key")
    testnet: bool = Field(default=True, description="Use testnet environment")
    rate_limit: int = Field(default=1200, description="API rate limit per minute")

    # Rate limiting configuration
    rate_limiting: Dict[str, Any] = Field(
        default={
            "limit_per_minute": 1200,
            "window_size_seconds": 60,
            "retry_after_ms": 100,
        },
        description="Rate limiting configuration",
    )

    # Retry configuration
    retry: Dict[str, Any] = Field(
        default={
            "max_retries": 3,
            "base_backoff_ms": 100,
            "max_backoff_ms": 5000,
        },
        description="Retry configuration with exponential backoff",
    )

    # Circuit breaker configuration
    circuit_breaker: Dict[str, Any] = Field(
        default={
            "failure_threshold": 5,
            "recovery_timeout_seconds": 60,
            "success_threshold": 3,
        },
        description="Circuit breaker configuration",
    )

    model_config = ConfigDict(env_prefix="BINANCE_")


class TradingConfig(PydanticBaseSettings):
    """Trading system configuration settings."""

    max_position_size: float = Field(
        default=0.1, description="Maximum position size as fraction of portfolio"
    )
    max_daily_loss: float = Field(
        default=0.02, description="Maximum daily loss as fraction of portfolio"
    )
    stop_loss_threshold: float = Field(default=0.05, description="Stop loss threshold")

    # Trading symbols and pairs
    symbols: list[str] = Field(
        default=["BTCUSDT", "ETHUSDT"], description="Symbols to trade"
    )
    pairs: list[list[str]] = Field(
        default=[["BTCUSDT", "ETHUSDT"]],
        description="Trading pairs for statistical arbitrage",
    )


class SystemConfig(PydanticBaseSettings):
    """System-wide configuration settings."""

    environment: str = Field(
        default="development",
        description="Environment (development/staging/production)",
    )
    log_level: str = Field(default="DEBUG", description="Logging level")
    debug: bool = Field(default=True, description="Enable debug mode")

    # Database and Redis configs
    database: DatabaseConfig = DatabaseConfig()
    redis: RedisConfig = RedisConfig()

    # API configs (from environment variables, not YAML)
    binance: Optional[BinanceConfig] = None

    # Trading configs
    trading: TradingConfig = TradingConfig()

    # Additional config sections (optional, from YAML)
    strategies: Optional[Dict[str, Any]] = Field(
        default=None, description="Strategy configurations"
    )
    data_collection: Optional[Dict[str, Any]] = Field(
        default=None, description="Data collection settings"
    )
    risk_management: Optional[Dict[str, Any]] = Field(
        default=None, description="Risk management settings"
    )

    model_config = ConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",  # Allow extra fields without raising validation errors
    )


def load_config_from_yaml(config_path: Path) -> Dict[str, Any]:
    """Load configuration from YAML file."""
    if not config_path.exists():
        return {}

    with open(config_path, "r") as f:
        return yaml.safe_load(f) or {}


def get_config(config_dir: Optional[Path] = None) -> SystemConfig:
    """Get system configuration from environment and config files."""
    if config_dir is None:
        config_dir = Path(__file__).parent.parent.parent / "config"

    # Load base configuration
    config_data = {}

    # Load YAML configs if they exist
    for config_file in ["trading.yaml", "database.yaml"]:
        config_path = config_dir / config_file
        if config_path.exists():
            yaml_data = load_config_from_yaml(config_path)
            if yaml_data:
                config_data.update(yaml_data)

    # Ensure binance config is present (will be loaded from env vars if not in YAML)
    if "binance" not in config_data:
        config_data["binance"] = {}

    # Ensure trading config is properly nested
    if "trading" not in config_data:
        config_data["trading"] = {}

    # Create configuration with environment variable overrides
    return SystemConfig(**config_data)
