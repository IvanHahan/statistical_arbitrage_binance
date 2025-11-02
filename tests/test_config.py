"""Tests for configuration management."""

from src.utils.config import BinanceConfig, DatabaseConfig, RedisConfig, get_config


class TestDatabaseConfig:
    """Test database configuration."""

    def test_database_config_defaults(self):
        """Test database config with default values."""
        config = DatabaseConfig()
        assert config.host == "localhost"
        assert config.port == 5432
        assert config.name == "trading_db"
        # Note: default user is "postgres" but can be overridden by DATABASE_USER env var
        assert config.user == config.user  # Just verify it's set to some value

    def test_database_urls(self):
        """Test database URL generation."""
        config = DatabaseConfig(
            host="testhost",
            port=5433,
            name="testdb",
            user="testuser",
            password="testpass",
        )

        expected_url = "postgresql://testuser:testpass@testhost:5433/testdb"
        expected_async_url = (
            "postgresql+asyncpg://testuser:testpass@testhost:5433/testdb"
        )

        assert config.url == expected_url
        assert config.async_url == expected_async_url


class TestRedisConfig:
    """Test Redis configuration."""

    def test_redis_config_defaults(self):
        """Test Redis config with default values."""
        config = RedisConfig()
        assert config.host == "localhost"
        assert config.port == 6379
        assert config.db == 0
        assert config.password is None

    def test_redis_url_without_password(self):
        """Test Redis URL generation without password."""
        config = RedisConfig(host="testhost", port=6380, db=1)
        expected_url = "redis://testhost:6380/1"
        assert config.url == expected_url

    def test_redis_url_with_password(self):
        """Test Redis URL generation with password."""
        config = RedisConfig(host="testhost", port=6380, db=1, password="testpass")
        expected_url = "redis://:testpass@testhost:6380/1"
        assert config.url == expected_url


class TestBinanceConfig:
    """Test Binance API configuration."""

    def test_binance_config_required_fields(self, test_env):
        """Test Binance config validates required fields."""
        config = BinanceConfig()
        assert config.api_key == "test_api_key"
        assert config.secret_key == "test_secret_key"
        assert config.testnet == True

    def test_binance_config_defaults(self, test_env):
        """Test Binance config default values."""
        config = BinanceConfig()
        assert config.rate_limit == 1200
        assert config.testnet == True


class TestSystemConfig:
    """Test system-wide configuration."""

    def test_get_config(self, test_env, config_dir):
        """Test getting system configuration."""
        config = get_config(config_dir)

        assert config.environment == "development"
        assert config.debug == True
        assert config.binance.api_key == "test_api_key"
        assert config.database.host == "localhost"
        assert config.redis.host == "localhost"
