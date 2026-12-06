"""Configuration management for the trading system.

Handles loading and validation of configuration from environment variables,
YAML files, and default values.
"""

import os
from pathlib import Path
from typing import Any, Dict, Literal

import yaml
from pydantic import BaseModel, Field, model_validator
from pydantic_settings import BaseSettings as PydanticBaseSettings

from src.agent_pipeline.pipeline import TradingAgentsPipelineConfig
from src.basket_discovery.models import BasketDiscoveryConfig
from src.execution import ExecutionConfig
from src.infra.db import DatabaseConfig
from src.infra.exchange.binance_client import BinanceClientConfig
from src.infra.exchange.ibkr_config import IBKRClientConfig
from src.infra.redis_client import RedisConfig
from src.jobs.position_reconciler import PositionReconcilerConfig
from src.services.basket_strategy_service import BasketStrategyConfig
from src.services.market_collector_service import MarketCollectorConfig
from src.services.position_monitor_service import PositionMonitorConfig
from src.services.trading_service import TradeManagerConfig
from src.strategies.agent_strategy import AgentStrategyConfig, is_agent_strategy
from src.strategies.llm_strategy import LLMStrategyConfig
from src.strategies.trend_strategy import TrendStrategyConfig
from src.utils.logging import logger
from src.utils.market_hours import TradingSessionConfig


class TelegramConfig(PydanticBaseSettings):
    """Telegram bot configuration.

    Per ADR-011: the two-image deployment model means there is one bot
    per image, with its own single credential set. The fields are
    direct (not per-mode) and bound from the image's env vars at build
    time. There is no ``mode`` flag and no ``active()`` helper — each
    image carries only the creds it needs.

    Env-var binding (per field, prefix ``TELEGRAM_``):

    - ``TELEGRAM_BOT_TOKEN`` / ``TELEGRAM_API_ID`` /
      ``TELEGRAM_API_HASH`` / ``TELEGRAM_CHAT_ID``

    Placeholders like ``your_*`` and empty strings are rejected at
    startup by ``BinanceClient.__init__`` (T-019 § D3) for the API
    secret; the bot surfaces a clearer error if the token is missing
    when ``pyrogram.Client`` is built.
    """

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

    exchange: Literal["binance", "ibkr"] = Field(
        default="binance",
        description="Active exchange backend; startup-only (ADR-019).",
    )
    mode: Literal["testnet", "live"] = Field(
        default="testnet",
        description="Active exchange mode (testnet/live); see ADR-011.",
    )
    environment: str = Field(
        default="development",
        description="Environment (development/staging/production)",
    )
    global_config: GlobalConfig = GlobalConfig()
    logging: LoggingConfig = LoggingConfig()
    database: DatabaseConfig = DatabaseConfig()
    redis: RedisConfig = RedisConfig()
    market_collector: MarketCollectorConfig = MarketCollectorConfig()
    binance: BinanceClientConfig = BinanceClientConfig()
    ibkr: IBKRClientConfig = Field(default_factory=IBKRClientConfig)
    strategies: Dict[str, Any] = {
        "trend_strategy": TrendStrategyConfig(),
        "llm_strategy": LLMStrategyConfig(),
    }
    execution: ExecutionConfig = ExecutionConfig()
    trade_manager: TradeManagerConfig = TradeManagerConfig()
    position_monitor: PositionMonitorConfig = PositionMonitorConfig()
    # ADR-017 D4: per-name basket discovery config (one entry per
    # ``BasketStrategy`` instance — one per basket size). Replaces the
    # single ``basket_discovery`` field; each entry carries its own
    # ``basket_size`` + ``universe`` + thresholds (larger k needs a
    # smaller universe because ``combinations(universe, basket_size)``
    # explodes). Supersedes ADR-016 § D6's single-config assumption.
    basket_discoveries: Dict[str, Any] = {}
    position_reconciler: PositionReconcilerConfig = Field(
        default_factory=PositionReconcilerConfig
    )
    agent: TradingAgentsPipelineConfig = Field(
        default_factory=TradingAgentsPipelineConfig
    )
    trading_session: TradingSessionConfig = Field(
        default_factory=TradingSessionConfig,
        description=(
            "Optional US equity RTH gate for IBKR strategies / jobs. "
            "Disabled by default; enable in config/ibkr.yaml."
        ),
    )

    class Config:
        env_nested_delimiter = "__"

    @model_validator(mode="after")
    def _unify_exchange_modes(self) -> "Settings":
        """Unify per-backend mode fields with ``Settings.mode`` (T-035 / ADR-019).

        ``Settings.mode`` (top-level, bound from the ``MODE`` env var)
        is the source of truth for the per-image mode (testnet / live).
        ``Settings.binance.mode`` is a separate field on
        ``BinanceClientConfig`` (bound from the ``BINANCE_MODE`` env
        var, or a stray ``binance.mode`` field in the simulation YAML,
        or the pydantic default ``"testnet"``). The two can drift,
        which is a bug: the binance client connects to whichever
        endpoint ``BinanceClientConfig.mode == "testnet"`` selects,
        regardless of the per-image ``MODE`` env var.

        ADR-012 § D1 binds the image's mode to the env file
        (``.env.binance-testnet`` / ``.env.binance-live``); the per-mode ``MODE`` env
        var is the source of truth. This validator makes
        ``Settings.binance.mode`` follow ``Settings.mode`` so the
        two can never disagree, regardless of whether the
        discrepancy came from the YAML, the ``BINANCE_MODE`` env
        var, or the pydantic default.

        The validator runs after pydantic's env-var binding + the
        YAML merge, so it overrides any of those sources. The
        ``binance: {mode: testnet}`` block in the simulation YAML
        (and the ``BINANCE_MODE`` env var) is now dead config — the
        runner reads ``Settings.mode`` (which is the per-image
        ``MODE`` env var) and the validator propagates it to
        ``Settings.binance.mode``.
        """
        if self.binance.mode != self.mode:
            self.binance.mode = self.mode
        if self.ibkr.mode != self.mode:
            self.ibkr.mode = self.mode
        return self

    def propagate_global_config(self) -> None:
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
    def from_yaml(cls, path: Path | str) -> "Settings":
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(
                f"Config file not found: {path}. "
                "Set CONFIG_PATH to a valid YAML (e.g. config/ibkr.yaml for IBKR)."
            )
        data = yaml.safe_load(path.read_text()) or {}

        # Convert strategy dicts to proper config objects
        if "strategies" in data:
            strategies: Dict[str, Any] = {}
            for name, config in data["strategies"].items():
                if name == "basket_strategy" or name.startswith("basket_strategy"):
                    # ADR-017 D1: recognize basket strategies by prefix
                    # (``basket_strategy`` exact + ``basket_strategy_<size>``).
                    strategies[name] = BasketStrategyConfig(**config)
                elif name == "trend_strategy":
                    strategies[name] = TrendStrategyConfig(**config)
                elif name == "llm_strategy":
                    strategies[name] = LLMStrategyConfig(**config)
                elif is_agent_strategy(name):
                    strategies[name] = AgentStrategyConfig(**config)
                else:
                    strategies[name] = config  # Keep as dict for unknown strategies
            data["strategies"] = strategies

        # ADR-017 D4: per-name basket discovery configs.
        if "basket_discoveries" in data:
            raw = data["basket_discoveries"] or {}
            data["basket_discoveries"] = {
                name: (
                    cfg
                    if isinstance(cfg, BasketDiscoveryConfig)
                    else BasketDiscoveryConfig(**cfg)
                )
                for name, cfg in raw.items()
            }

        obj = cls(**data)
        obj.propagate_global_config()
        # ADR-015 D1: ``EXECUTION__DRY_RUN`` in the per-service env file
        # must win over ``execution.dry_run`` in YAML (operator sets via
        # env + container restart; YAML stays a dev default).
        if "EXECUTION__DRY_RUN" in os.environ:
            obj.execution.dry_run = cls().execution.dry_run
        return obj


def validate_exchange_config(exchange: str, config_path: Path | str) -> None:
    """Fail fast when ``EXCHANGE`` and ``CONFIG_PATH`` disagree (ADR-019)."""
    name = Path(config_path).name.lower()
    if exchange == "ibkr" and "ibkr" not in name:
        raise ValueError(
            f"EXCHANGE=ibkr but CONFIG_PATH={config_path!r} is not an IBKR "
            "config (expected config/ibkr.yaml). IBKR stacks would otherwise "
            "load Binance strategies from the wrong YAML."
        )
    if exchange == "binance" and "ibkr" in name:
        raise ValueError(
            f"EXCHANGE=binance but CONFIG_PATH={config_path!r} is an IBKR "
            "config (expected config/binance.yaml)."
        )


def load_settings() -> Settings:
    """Load settings from ``CONFIG_PATH`` with exchange/config guardrails."""
    config_path = os.getenv("CONFIG_PATH", "config/binance.yaml")
    settings = Settings.from_yaml(config_path)
    validate_exchange_config(settings.exchange, config_path)
    strategy_names = sorted(settings.strategies.keys())
    logger.info(
        "Config loaded: path={} exchange={} mode={} strategies={}",
        config_path,
        settings.exchange,
        settings.mode,
        strategy_names,
    )
    return settings
