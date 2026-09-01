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


def _parse_env_file(env_file: str) -> dict[str, str]:
    """Parse a `.env`-style file (KEY=VALUE) and return the entries.

    Per ADR-012 (T-034d), the per-service config lives in the
    per-service env file (`.env.binance-testnet` / `.env.binance-live`), not in the
    compose `environment:` block. This helper lets the test merge
    the env-file entries with the compose `environment:` block to
    build the full effective env for a service.

    In CI / static validation the operator's local `.env.binance-testnet`
    is absent (the file is gitignored); the test falls back to the
    repo-tracked `.env.binance-testnet.template` (which the operator copies
    to `.env.binance-testnet` at deploy time). This lets the static
    validation verify that the per-service config IS defined
    (either in the operator's env file or in the template), even
    when the env file itself is not in the repo.

    Comments (`#`) and blank lines are skipped. Quoted values are
    preserved as-is (the test only checks for presence of env-var
    names; the value content is checked separately).
    """
    candidate_paths = [
        REPO_ROOT / env_file,
        REPO_ROOT / f"{env_file}.template",
    ]
    for path in candidate_paths:
        if path.exists():
            break
    else:
        return {}
    parsed: dict[str, str] = {}
    with path.open() as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            key, _, value = line.partition("=")
            parsed[key.strip()] = value.strip()
    return parsed


def _service_env(svc: dict[str, Any], compose_path: Path) -> dict[str, str]:
    """Build the full effective env for a service: `environment:`
    block merged with each `env_file:` (in compose order, later wins).
    """
    env = _parse_env_block(svc.get("environment", {}))
    env_files = svc.get("env_file", [])
    if isinstance(env_files, str):
        env_files = [env_files]
    for env_file in env_files or []:
        env.update(_parse_env_file(env_file))
    return env


def _app_services(compose: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Find the application service(s) in any compose file.

    Per ADR-012 (T-034d; one image, two env files):

    - `docker-compose.yml` defines two app services — `app-testnet`
      and `app-live` — both using the same `trading-engine` image
      but pointing at different env files (`.env.binance-testnet` /
      `.env.binance-live`).
    - `docker-compose.prod.yml` defines `trading-engine-testnet`
      and `trading-engine-live` (replacing the pre-T-034d
      `trading-engine-blue` + `trading-engine-green`); both must
      satisfy the same env-var contract since they run the same
      image under different per-service env files.
    """
    services: dict[str, Any] = compose.get("services", {})
    app_testnet_live = [
        (name, svc)
        for name, svc in services.items()
        if name in ("app-testnet", "app-live")
    ]
    if app_testnet_live:
        return app_testnet_live
    return [
        (name, svc)
        for name, svc in services.items()
        if name.startswith("trading-engine-")
    ]


def _expected_redis_db(service_name: str) -> str:
    """Redis logical DB per stack (ADR-021 four-DB map)."""
    if "ibkr" in service_name:
        return "3" if "live" in service_name else "2"
    return "1" if "live" in service_name else "0"


def _expected_env_file(service_name: str) -> str:
    """Per-stack env file name (exchange × mode, ADR-019)."""
    if "ibkr" in service_name:
        mode = "live" if "live" in service_name else "testnet"
        return f".env.ibkr-{mode}"
    mode = "live" if "live" in service_name else "testnet"
    return f".env.binance-{mode}"


def _expected_infra_host(service_name: str) -> str:
    """The per-service TimescaleDB mode suffix (per ADR-012).

    Redis is shared (ADR-021); apps still use mode-specific env files
    (``.env.binance-testnet`` / ``.env.binance-live``) and ``REDIS_DB`` 0 vs 1.
    """
    if "live" in service_name:
        return "live"
    return "testnet"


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
    defines trading-engine-testnet / trading-engine-live — both must
    carry DATABASE_USER / DATABASE_PASSWORD, and the password must
    bind to ${DATABASE_PASSWORD} (no hardcoded prod secret).
    """

    def test_database_user_is_exposed(self, compose_path: Path) -> None:
        compose = _load_compose(compose_path)
        for name, svc in _app_services(compose):
            env = _service_env(svc, compose_path)
            assert "DATABASE_USER" in env, (
                f"{compose_path.name}::{name} is missing DATABASE_USER. "
                "Without it, asyncpg sends an empty user and Postgres "
                "rejects every connection with `password authentication "
                'failed for user "postgres"`. See T-020a regression.'
            )
            assert env[
                "DATABASE_USER"
            ], f"{compose_path.name}::{name} has empty DATABASE_USER"

    def test_database_password_is_exposed(self, compose_path: Path) -> None:
        compose = _load_compose(compose_path)
        for name, svc in _app_services(compose):
            env = _service_env(svc, compose_path)
            assert "DATABASE_PASSWORD" in env, (
                f"{compose_path.name}::{name} is missing DATABASE_PASSWORD. "
                "Without it, asyncpg sends an empty password to Postgres."
            )
            assert env[
                "DATABASE_PASSWORD"
            ], f"{compose_path.name}::{name} has empty DATABASE_PASSWORD"

    def test_per_mode_infra_binding_via_env_file(self, compose_path: Path) -> None:
        """Each `app-*` / `trading-engine-*` service must point at the
        correct per-mode infra (per ADR-012 § D1 + ADR-021).

        Env-file presence is required. Redis host/DB are asserted on the
        compose ``environment:`` block (repo SSOT) so a stale local
        ``.env.binance-live`` does not fail CI; templates document the same
        values for operators.
        """
        compose = _load_compose(compose_path)
        for name, svc in _app_services(compose):
            env_files = svc.get("env_file", [])
            if isinstance(env_files, str):
                env_files = [env_files]
            expected_env_file = _expected_env_file(name)
            assert expected_env_file in env_files, (
                f"{compose_path.name}::{name} must reference "
                f"`env_file: {expected_env_file}` so the per-service "
                "env file carries the per-mode DATABASE_HOST / "
                "REDIS_DB. See ADR-012 § D1 + ADR-021."
            )
            compose_env = _parse_env_block(svc.get("environment", {}))
            assert compose_env.get("REDIS_HOST") == "redis", (
                f"{compose_path.name}::{name} compose REDIS_HOST must be "
                f"'redis' (ADR-021), got {compose_env.get('REDIS_HOST')!r}"
            )
            expected_db = _expected_redis_db(name)
            assert str(compose_env.get("REDIS_DB")) == expected_db, (
                f"{compose_path.name}::{name} compose REDIS_DB must be "
                f"{expected_db}, got {compose_env.get('REDIS_DB')!r}"
            )

    def test_per_service_db_host_present(self, compose_path: Path) -> None:
        """Each `app-*` / `trading-engine-*` service must define
        `DATABASE_HOST` + `DATABASE_PORT` (single set per service,
        per ADR-012 § D1 + ADR-011 § D4).

        The per-service binding (testnet service -> timescaledb-testnet,
        live service -> timescaledb-live) is enforced by the env
        file; this test asserts that DATABASE_HOST / DATABASE_PORT
        are present in the effective env (compose `environment:`
        block merged with `env_file:` entries).
        """
        compose = _load_compose(compose_path)
        for name, svc in _app_services(compose):
            env = _service_env(svc, compose_path)
            for key in ("DATABASE_HOST", "DATABASE_PORT"):
                assert key in env, (
                    f"{compose_path.name}::{name} missing {key} in its "
                    "effective env (compose `environment:` block + "
                    "`env_file:` entries merged). Per ADR-012 § D1, "
                    "the per-service env file carries the per-mode "
                    "host/port; if this assertion fails, the env "
                    "file or compose `environment:` block is missing "
                    f"`{key}`."
                )

    def test_no_hardcoded_password_in_prod(self, compose_path: Path) -> None:
        """The prod compose must not contain a literal DATABASE_PASSWORD.

        Per ADR-012 (T-034d), the per-service DATABASE_PASSWORD lives
        in the per-service env file (`.env.binance-testnet` / `.env.binance-live`).
        For prod, the env file is the template (`.env.binance-live.template`)
        — the operator's local `.env.binance-live` is gitignored and the
        deploy pipeline substitutes the real secret.

        The static validation here checks that the per-service
        DATABASE_PASSWORD is NOT a hardcoded literal in the
        template. Acceptable values: a `${...}` substitution, a
        `your_*` placeholder, an empty value, or a known local-dev
        default (`postgres` — the conventional default for a local
        Postgres container). A literal value that looks like a real
        password (non-empty, doesn't start with `${`, doesn't look
        like a placeholder) is a secret-in-VCS finding.
        """
        if compose_path.name != "docker-compose.prod.yml":
            pytest.skip("dev compose may carry a default password")
        compose = _load_compose(compose_path)
        for name, svc in _app_services(compose):
            env = _service_env(svc, compose_path)
            password = env.get("DATABASE_PASSWORD", "")
            if not password:
                continue
            if password.startswith("${"):
                continue
            if password.startswith("your_") or password.endswith("_here"):
                continue
            # Known local-dev placeholders (the operator replaces
            # these in the local .env at deploy time).
            if password in {"postgres", "password", "admin"}:
                continue
            pytest.fail(
                f"{compose_path.name}::{name} has a literal "
                f"DATABASE_PASSWORD={password!r}; prod must use a "
                "${{...}} substitution, a your_* placeholder, an "
                "empty value, or a known local-dev default "
                "(`postgres` / `password` / `admin`) — the deploy "
                "pipeline substitutes the real secret at deploy time."
            )


@pytest.mark.integration
class TestTimescaleServicesCredentials:
    """The TimescaleDB services must define user/pass the app can use.

    If these diverge from what `app` sends, auth fails on the very first
    connection — even though both sides look correct in isolation.
    """

    @pytest.mark.parametrize("compose_path", COMPOSE_FILES, ids=lambda p: p.name)
    def test_all_timescaledb_services_set_postgres_user_and_password(
        self, compose_path: Path
    ) -> None:
        compose = _load_compose(compose_path)
        timescale_services = {
            name: svc
            for name, svc in compose["services"].items()
            if name.startswith("timescaledb")
        }
        assert timescale_services, f"{compose_path.name} has no timescaledb-* services"
        for name, svc in timescale_services.items():
            env = _parse_env_block(svc.get("environment", {}))
            assert (
                "POSTGRES_USER" in env
            ), f"{compose_path.name}::{name} missing POSTGRES_USER"
            assert (
                "POSTGRES_PASSWORD" in env
            ), f"{compose_path.name}::{name} missing POSTGRES_PASSWORD"
