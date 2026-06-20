"""Configuration for the IBKR adapter (IbkrClient / IbkrWebSocketClient).

This module is the sibling of ``binance_client.BinanceClientConfig`` for
the IBKR exchange. ADR-011 binds the project to two independent
trading-bot processes (Binance + IBKR) sharing one codebase; ADR-005
binds the env-var naming convention. The shape below follows both:

- Env-var naming: ``IBKR_<FIELD>`` for top-level fields and
  ``IBKR_<NESTED>__<FIELD>`` for nested config blocks (e.g.
  ``IBKR_RATE_LIMIT_CONFIG__LIMIT_PER_MINUTE``). Mirrors
  ``BinanceClientConfig`` (see ``binance_client.py``).
- Placeholder guard: ``_is_placeholder_ibkr_credential`` mirrors
  ``BinanceClient._is_placeholder_api_secret`` — empty strings and any
  value whose stripped, lowercased prefix is ``your_`` are rejected at
  process start so that a copy of ``.env.template`` with placeholder
  values fails fast instead of silently connecting to nothing.

The IBKR Gateway is the **gateway container** in ``docker-compose.yml``
(``ibkr-gateway-paper`` / ``ibkr-gateway-live``). This config block
holds the **client-side** settings (where the bot points to reach the
gateway), not the gateway container's own env vars. The gateway's
account credentials (``TWS_USERID`` / ``TWS_PASSWORD`` / ``TWS_MODE``)
live in the compose service block, not here.

See ADR-011 D5 (Runner is exchange-agnostic) + D6 (per-exchange YAML).
The IBKR adapter itself (``IbkrClient`` / ``IbkrWebSocketClient``) is
implemented in T-033f; this module is the config-only half of that
adapter and can land in T-033c without the runtime code.
"""

from pydantic_settings import BaseSettings

from .utils import CircuitBreakerConfig, RateLimitConfig, RetryConfig


def _is_placeholder_ibkr_credential(value: str) -> bool:
    """Return True if ``value`` is an empty string or a ``your_*`` placeholder.

    Mirrors ``BinanceClient._is_placeholder_api_secret`` (ADR-005 § D2 /
    see ``src/infra/exchange/binance_client.py``). The check is
    intentionally narrow: empty string OR case-insensitive ``your_``
    prefix (after ``.strip()``). The shape matches every template that
    ships in ``.env.template``; the helper is the single place to change
    if the placeholder convention ever evolves.

    Whitespace-only is **not** a placeholder — it is a different error
    shape and is left to the gateway / IB API to surface. Documented
    behaviour; mirrors the Binance helper.
    """
    if not value:
        return True
    return value.strip().lower().startswith("your_")


class IbkrClientConfig(BaseSettings):
    """Configuration settings for the IBKR client (REST + WebSocket).

    Single source of truth for the IBKR adapter. Holds the
    paper/live mode flag, gateway connection target (host / port /
    client id), the IB account code (used for some endpoints), and the
    rate-limit / retry / circuit-breaker knobs consumed by the runtime
    client.

    Environment variables (via ``pydantic-settings``):
        IBKR_PAPER_USERNAME: IB account username for paper trading
        IBKR_PAPER_PASSWORD: IB account password for paper trading
        IBKR_LIVE_USERNAME:  IB account username for live trading
        IBKR_LIVE_PASSWORD:  IB account password for live trading
        IBKR_PAPER:          "true" to use paper trading credentials
                              and the paper gateway
        IBKR_GATEWAY_HOST:   Hostname / container name of the running
                              IB Gateway (e.g. ``ibkr-gateway-paper``)
        IBKR_GATEWAY_PORT:   TCP port the IB Gateway listens on
                              (paper=4002, live=4001 by default)
        IBKR_CLIENT_ID:      Unique client id for the IB API session
        IBKR_ACCOUNT:        IB account code (optional; some endpoints
                              require it; e.g. ``DU1234567``)
        IBKR_RATE_LIMIT_CONFIG__LIMIT_PER_MINUTE: nested knob example
            (``rate_limit_config.limit_per_minute`` via
            ``env_nested_delimiter="__"``)

    The IB Gateway **container's** env vars (``TWS_USERID`` /
    ``TWS_PASSWORD`` / ``TWS_MODE``) are set on the
    ``ibkr-gateway-paper`` / ``ibkr-gateway-live`` services in
    ``docker-compose.yml``, not here. This config is the **client
    side** of the connection.

    Placeholder guard: ``_is_placeholder_ibkr_credential`` is applied to
    the paper / live username + password fields at construction time
    (when the field is non-empty). The guard is enforced by
    ``IbkrClient`` / ``IbkrWebSocketClient`` in T-033f; this module
    declares the config shape only.
    """

    paper_username: str = ""
    paper_password: str = ""
    live_username: str = ""
    live_password: str = ""
    paper: bool = True
    gateway_host: str = ""
    gateway_port: int = 4002  # 4002 paper, 4001 live (IB convention)
    client_id: int = 1
    account: str = ""
    rate_limit_config: RateLimitConfig = RateLimitConfig()
    retry_config: RetryConfig = RetryConfig()
    circuit_breaker_config: CircuitBreakerConfig = CircuitBreakerConfig()

    class Config:
        env_prefix = "ibkr_"
        env_nested_delimiter = "__"

    @property
    def username(self) -> str:
        """Return the active IB account username based on paper mode."""
        return self.paper_username if self.paper else self.live_username

    @property
    def password(self) -> str:
        """Return the active IB account password based on paper mode."""
        return self.paper_password if self.paper else self.live_password
