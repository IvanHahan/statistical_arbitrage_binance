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

    - `docker-compose.yml` defines a single `app` service.
    - `docker-compose.prod.yml` defines `trading-engine-blue` and
      `trading-engine-green`; both must satisfy the same env-var
      contract since they run the same image under different labels.
    """
    services: dict[str, Any] = compose.get("services", {})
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
