"""Regression tests for docker-compose configuration.

These tests guard against silent regressions in the compose files that
would only surface at runtime as cryptic asyncpg / aioredis auth
errors. See TRACKER: "T-020a regression: DATABASE_USER/PASSWORD
dropped from app compose block".

The compose blocks are parsed statically — no Docker daemon needed —
so the tests are fast, deterministic, and run in any environment.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILES = [
    REPO_ROOT / "docker-compose.yml",
    REPO_ROOT / "docker-compose.prod.yml",
]


def _load_compose(path: Path) -> dict[str, Any]:
    with path.open() as fh:
        result: dict[str, Any] = yaml.safe_load(fh)
        return result


def _parse_env_block(env_block: Any) -> dict[str, str]:
    """Normalize compose `environment:` (list or mapping) to dict."""
    if isinstance(env_block, dict):
        return {str(k): str(v) for k, v in env_block.items()}
    parsed: dict[str, str] = {}
    for entry in env_block or []:
        if isinstance(entry, str) and "=" in entry:
            k, v = entry.split("=", 1)
            parsed[k] = v
        elif isinstance(entry, dict):
            parsed.update({str(k): str(v) for k, v in entry.items()})
    return parsed


def _app_services(compose: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Find the application service(s) in any compose file.

    - `docker-compose.yml` (T-033b) defines two app services:
      ``app-binance`` and ``app-ibkr``; both must satisfy the same
      env-var contract since they share the codebase.
    - `docker-compose.prod.yml` defines `trading-engine-blue` and
      `trading-engine-green`; both must satisfy the same env-var
      contract since they run the same image under different labels.
    """
    services: dict[str, Any] = compose.get("services", {})
    apps: list[tuple[str, dict[str, Any]]] = []
    if "app-binance" in services:
        apps.append(("app-binance", services["app-binance"]))
    if "app-ibkr" in services:
        apps.append(("app-ibkr", services["app-ibkr"]))
    if apps:
        return apps
    if "app" in services:
        return [("app", services["app"])]
    return [
        (name, svc)
        for name, svc in services.items()
        if name.startswith("trading-engine")
    ]


@pytest.mark.integration
@pytest.mark.parametrize("compose_path", COMPOSE_FILES, ids=lambda p: p.name)
class TestAppServiceEnvironment:
    """The application service(es) must surface DB credentials.

    Regression: T-020a ("two-stack testnet/live infra") reshaped the
    per-mode environment block and inadvertently dropped
    DATABASE_USER / DATABASE_PASSWORD from `docker-compose.yml`. With
    them missing, asyncpg sent an empty user to Postgres and the
    testnet container replied with `password authentication failed
    for user "postgres"` on every strategy tick.

    The same check is applied to `docker-compose.prod.yml`, which
    defines trading-engine-blue / trading-engine-green — both must
    carry DATABASE_USER / DATABASE_PASSWORD, and the password must
    bind to ${DATABASE_PASSWORD} (no hardcoded prod secret).
    """

    def test_database_user_is_exposed(
        self, compose_path: Path
    ) -> None:
        compose = _load_compose(compose_path)
        for name, svc in _app_services(compose):
            env = _parse_env_block(svc.get("environment", {}))
            assert "DATABASE_USER" in env, (
                f"{compose_path.name}::{name} is missing DATABASE_USER. "
                "Without it, asyncpg sends an empty user and Postgres "
                'rejects every connection with `password authentication '
                'failed for user "postgres"`. See T-020a regression.'
            )
            assert env["DATABASE_USER"], (
                f"{compose_path.name}::{name} has empty DATABASE_USER"
            )

    def test_database_password_is_exposed(
        self, compose_path: Path
    ) -> None:
        compose = _load_compose(compose_path)
        for name, svc in _app_services(compose):
            env = _parse_env_block(svc.get("environment", {}))
            assert "DATABASE_PASSWORD" in env, (
                f"{compose_path.name}::{name} is missing DATABASE_PASSWORD. "
                "Without it, asyncpg sends an empty password to Postgres."
            )
            assert env["DATABASE_PASSWORD"], (
                f"{compose_path.name}::{name} has empty DATABASE_PASSWORD"
            )

    def test_per_mode_db_hosts_present(self, compose_path: Path) -> None:
        """Sanity: the per-mode host/port pair (T-020d) must still be wired."""
        compose = _load_compose(compose_path)
        for name, svc in _app_services(compose):
            env = _parse_env_block(svc.get("environment", {}))
            for key in (
                "DATABASE__TESTNET_HOST",
                "DATABASE__TESTNET_PORT",
                "DATABASE__LIVE_HOST",
                "DATABASE__LIVE_PORT",
            ):
                assert key in env, (
                    f"{compose_path.name}::{name} missing {key}"
                )

    def test_no_hardcoded_password_in_prod(
        self, compose_path: Path
    ) -> None:
        """The prod file must bind DATABASE_PASSWORD to ${...}.

        A literal password value committed to the repo would be a
        secret-in-VCS finding. Dev compose is allowed to use a default
        for local convenience.
        """
        if compose_path.name != "docker-compose.prod.yml":
            pytest.skip("dev compose may carry a default password")
        compose = _load_compose(compose_path)
        for name, svc in _app_services(compose):
            env = _parse_env_block(svc.get("environment", {}))
            assert env.get("DATABASE_PASSWORD", "").startswith("${"), (
                f"{compose_path.name}::{name} has a literal "
                "DATABASE_PASSWORD; prod must bind it via "
                "${DATABASE_PASSWORD}"
            )


@pytest.mark.integration
class TestTimescaleServicesCredentials:
    """The TimescaleDB services must define user/pass the app can use.

    If these diverge from what `app` sends, auth fails on the very first
    connection — even though both sides look correct in isolation.
    """

    @pytest.mark.parametrize(
        "compose_path", COMPOSE_FILES, ids=lambda p: p.name
    )
    def test_all_timescaledb_services_set_postgres_user_and_password(
        self, compose_path: Path
    ) -> None:
        compose = _load_compose(compose_path)
        timescale_services = {
            name: svc
            for name, svc in compose["services"].items()
            if name.startswith("timescaledb")
        }
        assert timescale_services, (
            f"{compose_path.name} has no timescaledb-* services"
        )
        for name, svc in timescale_services.items():
            env = _parse_env_block(svc.get("environment", {}))
            assert "POSTGRES_USER" in env, (
                f"{compose_path.name}::{name} missing POSTGRES_USER"
            )
            assert "POSTGRES_PASSWORD" in env, (
                f"{compose_path.name}::{name} missing POSTGRES_PASSWORD"
            )


# T-033b (see ADR-011 D2): the dev compose file (`docker-compose.yml`) must
# define a per-(exchange, mode) TimescaleDB + Redis pair for Binance
# (testnet + live) and IBKR (paper + live), two IB Gateway containers, two
# app services, and a single `migration` service that targets all four DBs.
# The prod compose file is not held to this contract — it carries the
# trading-engine-blue / trading-engine-green pair and is governed by
# `test_no_hardcoded_password_in_prod` above.

T033B_EXPECTED_TIMESCALEDB = {
    "timescaledb-binance-testnet",
    "timescaledb-binance-live",
    "timescaledb-ibkr-paper",
    "timescaledb-ibkr-live",
}

T033B_EXPECTED_REDIS = {
    "redis-binance-testnet",
    "redis-binance-live",
    "redis-ibkr-paper",
    "redis-ibkr-live",
}

T033B_EXPECTED_IBKR_GATEWAYS = {
    "ibkr-gateway-paper",
    "ibkr-gateway-live",
}

T033B_EXPECTED_APPS = {
    "app-binance",
    "app-ibkr",
}


@pytest.mark.integration
class TestT033BMultiExchangeTopology:
    """The dev compose must define the full per-(exchange, mode) topology
    per ADR-011 D2: 4 TimescaleDB, 4 Redis, 2 IB Gateway, 2 apps, 1
    migration service that targets all four DBs.

    A regression here means either the compose was edited down to the
    pre-T-033b two-stack shape (a reversal of ADR-011 D2, which is
    methodology §14 immutable) or the IB Gateway containers were dropped
    (which would break `app-ibkr` in T-033f).
    """

    @pytest.mark.parametrize(
        "service_name", sorted(T033B_EXPECTED_TIMESCALEDB)
    )
    def test_timescaledb_per_exchange_mode_present(
        self, service_name: str
    ) -> None:
        compose = _load_compose(REPO_ROOT / "docker-compose.yml")
        assert service_name in compose["services"], (
            f"docker-compose.yml missing {service_name}; ADR-011 D2 "
            "requires a per-(exchange, mode) TimescaleDB service for "
            "binance-testnet, binance-live, ibkr-paper, ibkr-live."
        )

    @pytest.mark.parametrize(
        "service_name", sorted(T033B_EXPECTED_REDIS)
    )
    def test_redis_per_exchange_mode_present(
        self, service_name: str
    ) -> None:
        compose = _load_compose(REPO_ROOT / "docker-compose.yml")
        assert service_name in compose["services"], (
            f"docker-compose.yml missing {service_name}; ADR-011 D2 "
            "requires a per-(exchange, mode) Redis service."
        )

    @pytest.mark.parametrize(
        "service_name", sorted(T033B_EXPECTED_IBKR_GATEWAYS)
    )
    def test_ibkr_gateway_per_mode_present(
        self, service_name: str
    ) -> None:
        compose = _load_compose(REPO_ROOT / "docker-compose.yml")
        assert service_name in compose["services"], (
            f"docker-compose.yml missing {service_name}; ADR-011 D2 "
            "requires one IB Gateway container per IBKR mode."
        )

    @pytest.mark.parametrize("service_name", sorted(T033B_EXPECTED_APPS))
    def test_app_service_present(self, service_name: str) -> None:
        compose = _load_compose(REPO_ROOT / "docker-compose.yml")
        assert service_name in compose["services"], (
            f"docker-compose.yml missing {service_name}; ADR-011 D1 "
            "requires a per-process app service (Binance + IBKR)."
        )

    def test_app_binance_uses_testnet_defaults(self) -> None:
        """app-binance must default to the Binance testnet stack (ADR-006)."""
        compose = _load_compose(REPO_ROOT / "docker-compose.yml")
        env = _parse_env_block(
            compose["services"]["app-binance"].get("environment", {})
        )
        assert env.get("EXCHANGE") == "binance", (
            "app-binance must set EXCHANGE=binance (T-033d will read this)"
        )
        assert env.get("DATABASE__TESTNET_HOST") == (
            "${DATABASE__TESTNET_HOST:-localhost}"
        ), (
            "app-binance must bind DATABASE__TESTNET_HOST to a localhost "
            "default; otherwise a fresh `docker compose up` would try to "
            "connect to a container that does not exist on the host network."
        )
        assert env.get("DATABASE__TESTNET_PORT") == (
            "${DATABASE__TESTNET_PORT:-5432}"
        ), (
            "app-binance must bind DATABASE__TESTNET_PORT to 5432 "
            "(the Binance testnet host port per ADR-006)."
        )

    def test_app_ibkr_uses_paper_defaults(self) -> None:
        """app-ibkr must default to the IBKR paper stack (ADR-011)."""
        compose = _load_compose(REPO_ROOT / "docker-compose.yml")
        env = _parse_env_block(
            compose["services"]["app-ibkr"].get("environment", {})
        )
        assert env.get("EXCHANGE") == "ibkr", (
            "app-ibkr must set EXCHANGE=ibkr (T-033d will read this)"
        )
        assert env.get("DATABASE__TESTNET_HOST") == "timescaledb-ibkr-paper", (
            "app-ibkr must point DATABASE__TESTNET_HOST at the IBKR paper "
            "container; 'testnet' in DatabaseConfig maps to paper-trading "
            "per ADR-011 (Consequence: Neutral)."
        )
        assert env.get("IBKR__PAPER_HOST") == "ibkr-gateway-paper", (
            "app-ibkr must bind IBKR__PAPER_HOST to the IB Gateway paper "
            "container; T-033f will consume this via IbkrClient."
        )

    def test_migration_targets_all_four_dbs(self) -> None:
        """The migration service must set all 4 ALEMBIC_*_URL vars
        (ADR-011 D7).
        """
        compose = _load_compose(REPO_ROOT / "docker-compose.yml")
        env = _parse_env_block(
            compose["services"]["migration"].get("environment", {})
        )
        for label, port in (
            (
                "ALEMBIC_BINANCE_TESTNET_URL",
                "timescaledb-binance-testnet:5432",
            ),
            (
                "ALEMBIC_BINANCE_LIVE_URL",
                "timescaledb-binance-live:5432",
            ),
            (
                "ALEMBIC_IBKR_PAPER_URL",
                "timescaledb-ibkr-paper:5432",
            ),
            (
                "ALEMBIC_IBKR_LIVE_URL",
                "timescaledb-ibkr-live:5432",
            ),
        ):
            assert label in env, (
                f"migration service missing {label}; ADR-011 D7 requires "
                "one migration service targeting all four DBs."
            )
            assert port in env[label], (
                f"migration service {label} must point at {port}; "
                f"got: {env[label]}"
            )

    def test_apps_have_independent_telegram_env(self) -> None:
        """The two app services must accept distinct Telegram env vars
        (ADR-011 D3).
        """
        compose = _load_compose(REPO_ROOT / "docker-compose.yml")
        binance_env = _parse_env_block(
            compose["services"]["app-binance"].get("environment", {})
        )
        ibkr_env = _parse_env_block(
            compose["services"]["app-ibkr"].get("environment", {})
        )
        for key in (
            "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_API_ID",
            "TELEGRAM_API_HASH",
            "TELEGRAM_CHAT_ID",
        ):
            assert key in binance_env, (
                f"app-binance missing {key}; ADR-011 D3 requires "
                "per-service Telegram env wiring."
            )
            assert key in ibkr_env, (
                f"app-ibkr missing {key}; ADR-011 D3 requires "
                "per-service Telegram env wiring."
            )

    def test_apps_bind_independent_host_ports(self) -> None:
        """The two app services must publish on different host ports
        (8000 vs 8001).
        """
        compose = _load_compose(REPO_ROOT / "docker-compose.yml")
        binance_ports = _parse_ports(
            compose["services"]["app-binance"].get("ports", [])
        )
        ibkr_ports = _parse_ports(
            compose["services"]["app-ibkr"].get("ports", [])
        )
        assert 8000 in binance_ports, (
            "app-binance must publish on host port 8000 (ADR-011 D2)"
        )
        assert 8001 in ibkr_ports, (
            "app-ibkr must publish on host port 8001 (ADR-011 D2)"
        )


def _parse_ports(ports_block: Any) -> set[int]:
    """Normalize compose `ports:` (list of short or long form) to a set
    of host ports. Long form: ``"8000:8000"``; short form: ``"8000"``.
    """
    parsed: set[int] = set()
    for entry in ports_block or []:
        if isinstance(entry, int):
            parsed.add(entry)
        elif isinstance(entry, str):
            host_part = entry.split(":", 1)[0]
            try:
                parsed.add(int(host_part))
            except ValueError:
                # Named port mapping (e.g. "127.0.0.1:8000:8000") — last
                # numeric segment.
                for seg in entry.split(":"):
                    try:
                        parsed.add(int(seg))
                    except ValueError:
                        continue
    return parsed
