"""Tests for the collapsed RedisConfig model (T-034b step 4 + T-034c).

Per ADR-011, the config carries a single direct set of host/port fields
bound from REDIS_HOST / REDIS_PORT (or REDIS__HOST / REDIS__PORT when
nested in Settings). The 4 prior per-mode fields and the testnet: bool
flag are gone; T-034c deleted the testnet: bool shim entirely along
with ``Runner.switch_mode``.
"""

import pytest

from src.infra.redis_client import RedisConfig


class TestRedisConfigDefaults:
    def test_default_host(self):
        assert RedisConfig().host == "localhost"

    def test_default_port(self):
        assert RedisConfig().port == 6379

    def test_default_db(self):
        assert RedisConfig().db == 0

    def test_default_max_pool_size(self):
        assert RedisConfig().max_pool_size == 50

    def test_default_pool_timeout(self):
        assert RedisConfig().pool_timeout == 20.0

    def test_url_uses_direct_fields(self):
        cfg = RedisConfig(host="redis.example.com", port=6379, db=2)
        assert cfg.url == "redis://redis.example.com:6379/2"

    def test_url_includes_password_when_set(self):
        cfg = RedisConfig(host="redis.example.com", port=6379, db=2, password="s3cret")
        assert cfg.url == "redis://:s3cret@redis.example.com:6379/2"


class TestRedisConfigConstructor:
    def test_construct_with_kwargs(self):
        cfg = RedisConfig(host="h", port=1234, db=1, password="p")
        assert cfg.host == "h"
        assert cfg.port == 1234
        assert cfg.db == 1
        assert cfg.password == "p"


class TestRedisConfigEnvBinding:
    def test_host_binds_from_REDIS_HOST(self, monkeypatch):
        monkeypatch.setenv("REDIS_HOST", "env-redis.example.com")
        cfg = RedisConfig()
        assert cfg.host == "env-redis.example.com"

    def test_port_binds_from_REDIS_PORT(self, monkeypatch):
        monkeypatch.setenv("REDIS_PORT", "6390")
        cfg = RedisConfig()
        assert cfg.port == 6390


class TestRedisConfigPerModeFieldsGone:
    """Pre-flight regression: the 4 per-mode fields are gone."""

    @pytest.mark.parametrize(
        "field_name",
        [
            "testnet_host",
            "testnet_port",
            "live_host",
            "live_port",
        ],
    )
    def test_per_mode_field_does_not_exist(self, field_name):
        cfg = RedisConfig()
        assert not hasattr(cfg, field_name), (
            f"RedisConfig must not carry the per-mode field "
            f"{field_name!r} (T-034b step 4); it is gone under ADR-011."
        )


class TestRedisConfigNoTestnetShim:
    """T-034c deletes the ``testnet: bool`` shim along with
    ``Runner.switch_mode``. The image's mode is set at build time via
    ``Settings.mode``; there is no runtime flag flip on the config.
    See ADR-011 § D3.
    """

    def test_testnet_field_is_gone(self):
        cfg = RedisConfig()
        assert not hasattr(
            cfg, "testnet"
        ), "testnet: bool is gone after T-034c; use Settings.mode instead"
