"""Configuration management for the trading system.

Handles loading and validation of configuration from environment variables,
YAML files, and default values.
"""

from pathlib import Path

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings as PydanticBaseSettings

from src.execution import ExecutionConfig
from src.infra.db import DatabaseConfig
from src.infra.exchange.binance_client import BinanceClientConfig
from src.infra.exchange.ibkr_client_config import IbkrClientConfig
from src.infra.redis_client import RedisConfig
from src.market_collector import MarketCollectorConfig
from src.position_manager import PositionManagerConfig
from src.position_reconciler.config import PositionReconcilerConfig
from src.risk_manager import RiskManagerConfig
from src.strategies.llm_strategy import LLMStrategyConfig
from src.strategies.multivariant_strategy import MultivariantStrategyConfig
from src.strategies.pair_strategy import PairsStrategyConfig
from src.strategies.trend_strategy import TrendStrategyConfig
from src.pair_discovery.models import DiscoveryConfig
from src.trade_manager import TradeManagerConfig


class TelegramConfig(PydanticBaseSettings):

    bot_token: str = ""
    api_id: str = ""
    api_hash: str = ""
    chat_id: str = ""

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


class GlobalConfig(BaseModel):
    commission_rate: float = 0.0005  # Commission rate per trade
    backoff_entry_sec: float = 10.0  # Seconds to back off between entries


class Settings(PydanticBaseSettings):
    """System-wide configuration settings."""

    environment: str = Field(
        default="development",
        description="Environment (development/staging/production)",
    )
    # Which exchange this process handles. Binds from the top-level
    # ``EXCHANGE`` env var (Pydantic-settings' default case-insensitive
    # lookup of the field name). Validated by the app factory in T-033d
    # (raises on unknown values); T-033c only adds the binding.
    exchange: str = Field(
        default="binance",
        description=(
            "Which exchange this process handles. "
            "``binance`` (default) or ``ibkr``. "
            "Binds from the top-level ``EXCHANGE`` env var."
        ),
    )
    global_config: GlobalConfig = GlobalConfig()
    logging: LoggingConfig = LoggingConfig()
    database: DatabaseConfig = DatabaseConfig()
    redis: RedisConfig = RedisConfig()
    market_collector: MarketCollectorConfig = MarketCollectorConfig()
    binance: BinanceClientConfig = Field(default_factory=BinanceClientConfig)
    ibkr: IbkrClientConfig = Field(default_factory=IbkrClientConfig)
    strategies: dict = {
        "pairs_strategy": PairsStrategyConfig(),
        "multivariant_strategy": MultivariantStrategyConfig(),
        "trend_strategy": TrendStrategyConfig(),
        "llm_strategy": LLMStrategyConfig(),
    }
    execution: ExecutionConfig = ExecutionConfig()
    position_manager: PositionManagerConfig = PositionManagerConfig()
    trade_manager: TradeManagerConfig = TradeManagerConfig()
    risk_manager: RiskManagerConfig = RiskManagerConfig()
    discovery_engine: DiscoveryConfig = DiscoveryConfig()
    position_reconciler: PositionReconcilerConfig = Field(
        default_factory=PositionReconcilerConfig
    )

    class Config:
        env_nested_delimiter = "__"

    def propagate_global_config(self):
        """Copy global_config fields into configs that don't have explicit values.

        Local config values take priority over global defaults. Only propagate
        global values if the local config field is still at its default value.
        """

        global_cfg = self.global_config

        # collect all configs in Settings (including dicts like strategies)
        all_configs = []

        for name, value in self.__dict__.items():
            if name == "global_config":
                continue

            if hasattr(value, "__dict__"):
                all_configs.append(value)
            elif isinstance(value, dict):
                all_configs.extend(value.values())
            elif isinstance(value, list):
                all_configs.extend(value)

        # now sync fields - only if local config is at default value
        for field_name, global_value in global_cfg.__dict__.items():
            for cfg in all_configs:
                if hasattr(cfg, field_name):
                    # Get the default value for this field from the config class
                    field_info = cfg.__class__.model_fields.get(field_name)
                    if field_info and hasattr(field_info, "default"):
                        default_value = field_info.default
                    else:
                        default_value = None

                    current_value = getattr(cfg, field_name)

                    # Only override if current value matches the default
                    # (meaning it wasn't explicitly set in the config)
                    if current_value == default_value:
                        setattr(cfg, field_name, global_value)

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
                elif name == "llm_strategy":
                    strategies[name] = LLMStrategyConfig(**config)
                else:
                    strategies[name] = config  # Keep as dict for unknown strategies
            data["strategies"] = strategies

        obj = cls(**data)
        obj.propagate_global_config()
        return obj
