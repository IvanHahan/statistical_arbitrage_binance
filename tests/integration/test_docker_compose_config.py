"""Regression tests for docker-compose configuration.

These tests guard against silent regressions in the compose file that
would only surface at runtime as cryptic asyncpg / aioredis auth
errors. See TRACKER: "T-020a regression: DATABASE_USER/PASSWORD
dropped from app compose block".

The compose block is parsed statically — no Docker daemon needed —
so the test is fast, deterministic, and runs in any environment.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"


def _load_compose() -> dict[str, Any]:
    with COMPOSE_PATH.open() as fh:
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


@pytest.mark.integration
class TestAppServiceEnvironment:
    """The `app` service must surface DB credentials to the container.

    Regression: T-020a ("two-stack testnet/live infra") reshaped the
    per-mode environment block and inadvertently dropped
    DATABASE_USER / DATABASE_PASSWORD. With them missing, asyncpg
    sent an empty user to Postgres and the testnet container replied
    with `password authentication failed for user "postgres"` on
    every strategy tick.
    """

    @pytest.fixture
    def app_service(self) -> dict[str, Any]:
        compose: dict[str, Any] = _load_compose()
        services: dict[str, Any] = compose["services"]
        assert "app" in services, "docker-compose.yml is missing `app` service"
        result: dict[str, Any] = services["app"]
        return result

    @pytest.fixture
    def app_env_vars(self, app_service: dict[str, Any]) -> dict[str, str]:
        return _parse_env_block(app_service.get("environment", {}))

    def test_database_user_is_exposed_to_app_container(
        self, app_env_vars: dict[str, str]
    ) -> None:
        assert "DATABASE_USER" in app_env_vars, (
            "DATABASE_USER is not in the `app` service environment block. "
            "Without it, asyncpg sends an empty user and Postgres rejects "
            "every connection with `password authentication failed for "
            'user "postgres"`. See T-020a regression.'
        )
        assert app_env_vars["DATABASE_USER"], "DATABASE_USER is empty"

    def test_database_password_is_exposed_to_app_container(
        self, app_env_vars: dict[str, str]
    ) -> None:
        assert "DATABASE_PASSWORD" in app_env_vars, (
            "DATABASE_PASSWORD is not in the `app` service environment "
            "block. Without it, asyncpg sends an empty password to Postgres."
        )
        assert app_env_vars["DATABASE_PASSWORD"], (
            "DATABASE_PASSWORD is set to an empty string"
        )

    def test_per_mode_db_hosts_present(
        self, app_env_vars: dict[str, str]
    ) -> None:
        """Sanity: the per-mode host/port pair (T-020d) must still be wired."""
        for key in (
            "DATABASE__TESTNET_HOST",
            "DATABASE__TESTNET_PORT",
            "DATABASE__LIVE_HOST",
            "DATABASE__LIVE_PORT",
        ):
            assert key in app_env_vars, (
                f"{key} missing from `app` environment block"
            )

    def test_env_file_is_declared(self, app_service: dict[str, Any]) -> None:
        """The `app` service should load `.env` so non-credential defaults
        (e.g. REDIS_*, ALERT_*) flow into the container without a compose
        edit on every change."""
        env_file = app_service.get("env_file")
        assert env_file, "app service has no `env_file` declared"
        declared = env_file if isinstance(env_file, list) else [env_file]
        assert ".env" in declared, (
            f"app service env_file does not include .env (got {declared})"
        )


@pytest.mark.integration
class TestTimescaleServicesCredentials:
    """The TimescaleDB services must define user/pass the app can use.

    If these diverge from what `app` sends, auth fails on the very first
    connection — even though both sides look correct in isolation.
    """

    @pytest.fixture
    def timescale_services(self) -> dict[str, dict[str, Any]]:
        compose = _load_compose()
        return {
            name: svc
            for name, svc in compose["services"].items()
            if name.startswith("timescaledb")
        }

    def test_all_timescaledb_services_set_postgres_user_and_password(
        self, timescale_services: dict[str, dict[str, Any]]
    ) -> None:
        assert timescale_services, "No timescaledb-* services in compose"
        for name, svc in timescale_services.items():
            env = _parse_env_block(svc.get("environment", {}))
            assert "POSTGRES_USER" in env, f"{name} missing POSTGRES_USER"
            assert "POSTGRES_PASSWORD" in env, (
                f"{name} missing POSTGRES_PASSWORD"
            )
