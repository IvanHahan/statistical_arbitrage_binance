"""Configuration management for the trading system.

Handles loading and validation of configuration from environment variables,
YAML files, and default values.
"""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings as PydanticBaseSettings

from src.execution import ExecutionConfig
from src.infra.db import DatabaseConfig
from src.infra.exchange.binance_client import (
    BinanceClientConfig,
    BinanceRestClientConfig,
)
from src.infra.redis_client import RedisConfig
from src.market_collector import MarketCollectorConfig
from src.risk_manager import RiskManagerConfig
from src.strategies.multivariant_strategy import MultivariantStrategyConfig
from src.strategies.pair_strategy import PairsStrategyConfig
from src.strategies.trend_strategy import TrendStrategyConfig


class TelegramConfig(PydanticBaseSettings):

    bot_token: str = ""
    api_id: str = ""
    api_hash: str = ""

    class Config:
        env_prefix = "TELEGRAM_"


class LoggingConfig(BaseModel):
    """Configuration for logging.

    Attributes:
        verbosity: Logging verbosity level (e.g., "DEBUG", "INFO", "WARNING", "ERROR")
        debug: Whether to enable debug mode
        log_dir: Optional path to a log directory
    """

    verbosity: str = "INFO"
    debug: bool = False
    log_dir: str = "./logs/"


class PositionManagerConfig(BaseModel):
    """Configuration for the PositionManager.

    Controls position tracking behavior:
    - in_memory: For backtesting and simulations, stores positions in RAM
    - persistent: For production, persists positions to PostgreSQL database

    Attributes:
        mode: Position manager mode ('in_memory' or 'persistent')
        commission_rate: Trading commission rate (default: 0.02%)
    """

    mode: Literal["in_memory", "persistent"] = "persistent"
    commission_rate: float = 0.0002


class Settings(PydanticBaseSettings):
    """System-wide configuration settings."""

    environment: str = Field(
        default="development",
        description="Environment (development/staging/production)",
    )
    logging: LoggingConfig = LoggingConfig()
    database: DatabaseConfig = DatabaseConfig()
    redis: RedisConfig = RedisConfig()
    market_collector: MarketCollectorConfig = MarketCollectorConfig()
    binance: BinanceClientConfig = BinanceClientConfig()
    binance_rest: BinanceRestClientConfig = BinanceRestClientConfig()
    strategies: dict = {
        "pairs_strategy": PairsStrategyConfig(),
        "multivariant_strategy": MultivariantStrategyConfig(),
        "trend_strategy": TrendStrategyConfig(),
    }
    execution: ExecutionConfig = ExecutionConfig()
    position_manager: PositionManagerConfig = PositionManagerConfig()
    risk_manager: RiskManagerConfig = RiskManagerConfig()

    @classmethod
    def from_yaml(cls, path: Path | str):
        path = Path(path)
        if not path.exists():
            return cls()  # just load from env / defaults
        data = yaml.safe_load(path.read_text()) or {}

        # Convert strategy dicts to proper config objects
        if "strategies" in data:
            strategies = {}
            for name, config in data["strategies"].items():
                if name == "pairs_strategy":
                    strategies[name] = PairsStrategyConfig(**config)
                elif name == "multivariant_strategy":
                    strategies[name] = MultivariantStrategyConfig(**config)
                elif name == "trend_strategy":
                    strategies[name] = TrendStrategyConfig(**config)
                else:
                    strategies[name] = config  # Keep as dict for unknown strategies
            data["strategies"] = strategies

        return cls(**data)
