"""Configuration management for the trading system.

Handles loading and validation of configuration from environment variables,
YAML files, and default values.
"""

from pathlib import Path
from typing import Any, Dict, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings as PydanticBaseSettings

from src.infra.db import DatabaseConfig
from src.infra.exchange.binance_client import (
    BinanceClientConfig,
    BinanceRestClientConfig,
)
from src.infra.redis_client import RedisConfig
from src.market_collector import MarketCollectorConfig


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


class LoggingConfig(BaseModel):
    """Configuration for logging.

    Attributes:
        verbosity: Logging verbosity level (e.g., "DEBUG", "INFO", "WARNING", "ERROR")
        debug: Whether to enable debug mode
        log_dir: Optional path to a log directory
    """

    verbosity: str = "INFO"
    debug: bool = False
    log_dir: str | None = None


class Settings(PydanticBaseSettings):
    """System-wide configuration settings."""

    environment: str = Field(
        default="development",
        description="Environment (development/staging/production)",
    )
    logging = LoggingConfig()
    database: DatabaseConfig = DatabaseConfig()
    redis: RedisConfig = RedisConfig()
    market_collector: MarketCollectorConfig = MarketCollectorConfig()
    binance: BinanceClientConfig = BinanceClientConfig()
    binance_rest: BinanceRestClientConfig = BinanceRestClientConfig()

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
