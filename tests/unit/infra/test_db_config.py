"""Tests for the collapsed DatabaseConfig model (T-034b step 3 + T-034c).

Per ADR-011, the config carries a single direct set of host/port/name
fields bound from DATABASE_HOST / DATABASE_PORT / DATABASE_NAME (or
DATABASE__HOST / DATABASE__PORT / DATABASE__NAME when nested in
Settings). The 6 prior per-mode fields and the testnet: bool flag are
gone; T-034c deleted the testnet: bool shim entirely along with
``Runner.switch_mode``.
"""

import pytest

from src.infra.db import DatabaseConfig


class TestDatabaseConfigDefaults:
    def test_default_host(self):
        assert DatabaseConfig().host == "localhost"

    def test_default_port(self):
        assert DatabaseConfig().port == 5432

    def test_default_name(self):
        assert DatabaseConfig().name == "trading_db"

    def test_default_user(self):
        assert DatabaseConfig().user == "postgres"

    def test_url_uses_direct_fields(self):
        cfg = DatabaseConfig(
            host="db.example.com",
            port=5432,
            name="mydb",
            user="alice",
            password="secret",
        )
        assert cfg.url == "postgresql://alice:secret@db.example.com:5432/mydb"

    def test_async_url_uses_direct_fields(self):
        cfg = DatabaseConfig(
            host="db.example.com",
            port=5432,
            name="mydb",
            user="alice",
            password="secret",
        )
        assert (
            cfg.async_url
            == "postgresql+asyncpg://alice:secret@db.example.com:5432/mydb"
        )


class TestDatabaseConfigConstructor:
    def test_construct_with_kwarg_name(self):
        cfg = DatabaseConfig(name="production_db")
        assert cfg.name == "production_db"

    def test_construct_with_all_kwargs(self):
        cfg = DatabaseConfig(
            host="db.example.com",
            port=5433,
            name="mydb",
            user="alice",
            password="secret",
        )
        assert cfg.host == "db.example.com"
        assert cfg.port == 5433
        assert cfg.name == "mydb"


class TestDatabaseConfigEnvBinding:
    def test_host_binds_from_DATABASE_HOST(self, monkeypatch):
        monkeypatch.setenv("DATABASE_HOST", "env-db.example.com")
        cfg = DatabaseConfig()
        assert cfg.host == "env-db.example.com"

    def test_port_binds_from_DATABASE_PORT(self, monkeypatch):
        monkeypatch.setenv("DATABASE_PORT", "6543")
        cfg = DatabaseConfig()
        assert cfg.port == 6543

    def test_name_binds_from_DATABASE_NAME(self, monkeypatch):
        monkeypatch.setenv("DATABASE_NAME", "env_db")
        cfg = DatabaseConfig()
        assert cfg.name == "env_db"


class TestDatabaseConfigPerModeFieldsGone:
    """Pre-flight regression: the 6 per-mode fields are gone."""

    @pytest.mark.parametrize(
        "field_name",
        [
            "testnet_host",
            "testnet_port",
            "testnet_db_name",
            "live_host",
            "live_port",
            "live_db_name",
        ],
    )
    def test_per_mode_field_does_not_exist(self, field_name):
        cfg = DatabaseConfig()
        assert not hasattr(cfg, field_name), (
            f"DatabaseConfig must not carry the per-mode field "
            f"{field_name!r} (T-034b step 3); it is gone under ADR-011."
        )


class TestDatabaseConfigNoTestnetShim:
    """T-034c deletes the ``testnet: bool`` shim along with
    ``Runner.switch_mode``. The image's mode is set at build time via
    ``Settings.mode``; there is no runtime flag flip on the config.
    See ADR-011 § D3.
    """

    def test_testnet_field_is_gone(self):
        cfg = DatabaseConfig()
        assert not hasattr(cfg, "testnet"), (
            "testnet: bool is gone after T-034c; use Settings.mode instead"
        )
