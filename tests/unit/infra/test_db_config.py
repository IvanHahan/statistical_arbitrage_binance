"""Tests for the collapsed DatabaseConfig model (T-034b step 3).

Per ADR-011, the config carries a single direct set of host/port/name
fields bound from DATABASE_HOST / DATABASE_PORT / DATABASE_NAME (or
DATABASE__HOST / DATABASE__PORT / DATABASE__NAME when nested in
Settings). The 6 prior per-mode fields and the testnet: bool flag are
gone; testnet: bool is kept as a transient no-op shim and is deleted
in T-034c.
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

    def test_default_testnet_shim_is_true(self):
        assert DatabaseConfig().testnet is True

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


class TestDatabaseConfigShimSemantics:
    """The testnet: bool shim is a no-op: host/port/name are direct
    and do not read the flag. This is the T-034b behaviour-preserving
    invariant; T-034c deletes the shim."""

    def test_flipping_testnet_does_not_change_host(self):
        cfg = DatabaseConfig(host="a.example.com", port=1111, name="a")
        cfg.testnet = False
        assert cfg.host == "a.example.com"

    def test_flipping_testnet_does_not_change_port(self):
        cfg = DatabaseConfig(host="a.example.com", port=1111, name="a")
        cfg.testnet = False
        assert cfg.port == 1111

    def test_flipping_testnet_does_not_change_name(self):
        cfg = DatabaseConfig(host="a.example.com", port=1111, name="a")
        cfg.testnet = False
        assert cfg.name == "a"

    def test_flipping_testnet_does_not_change_url(self):
        cfg = DatabaseConfig(
            host="a.example.com", port=1111, name="a", user="u", password="p"
        )
        before = cfg.url
        cfg.testnet = False
        assert cfg.url == before
