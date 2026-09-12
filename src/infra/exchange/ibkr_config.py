"""IBKR gateway client configuration (ADR-019 Phase 0)."""

from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings


class IBKRClientConfig(BaseSettings):
    """Configuration for ``IBKRClient`` (REST/API via IB Gateway).

    Bound from env vars with prefix ``IBKR_``. ``MODE`` on ``Settings``
    selects paper (testnet) vs live account; ``IBKRClientConfig.mode``
    is kept in sync via ``Settings._unify_exchange``.

    Env-var binding:

    - ``IBKR_HOST`` / ``IBKR_PORT`` — gateway API endpoint
    - ``IBKR_CLIENT_ID`` — unique API client id (one session per gateway)
    - ``IBKR_ACCOUNT`` — trading account id (optional; gateway default)
    """

    host: str = Field(default="127.0.0.1", description="IB Gateway host")
    port: int = Field(default=4002, description="IB Gateway API port")
    client_id: int = Field(default=1, ge=0, description="API client id")
    account: str = Field(default="", description="IB account id")
    mode: Literal["testnet", "live"] = Field(
        default="testnet",
        description="Paper (testnet) vs live; follows Settings.mode",
    )
    default_exchange: str = Field(
        default="SMART",
        description="Default contract exchange for symbol resolution",
    )
    default_currency: str = Field(
        default="USD",
        description="Default contract currency",
    )
    connect_timeout: float = Field(
        default=30.0,
        ge=1.0,
        description="Seconds to wait for IB Gateway TCP/API handshake.",
    )
    connect_max_retries: int = Field(
        default=10,
        ge=1,
        description="Connection attempts before giving up on IB Gateway.",
    )
    market_data_type: int = Field(
        default=3,
        ge=1,
        le=4,
        description=(
            "IB market data mode: 1=live, 2=frozen, 3=delayed, 4=delayed frozen. "
            "Use 3 without CME/CBOT live subscriptions."
        ),
    )

    class Config:
        env_prefix = "IBKR_"


__all__ = ["IBKRClientConfig"]
