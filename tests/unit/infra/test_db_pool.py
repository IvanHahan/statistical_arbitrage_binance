"""Unit tests for the asyncpg connection pool hardening.

Covers T-028: ``DatabasePool.initialize`` must pass a ``setup`` callback
to ``asyncpg.create_pool`` so the pool self-heals when the server kills
an idle connection (auth flood, OOM, ``pg_terminate_backend``). The
``setup`` callback runs ``SELECT 1`` on every acquire; if it raises,
asyncpg's ``PoolConnectionHolder.acquire`` closes the bad connection
and the next acquire re-opens with a fresh auth handshake.
"""

import inspect
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.infra.db import (  # noqa: E501
    DatabaseConfig,
    DatabasePool,
    _validate_connection_setup,
)


class TestValidateConnectionSetup:
    """Tests for the module-level ``_validate_connection_setup`` coroutine.

    The coroutine is the entire recovery mechanism: it must execute a
    ``SELECT 1`` and propagate any exception unchanged so asyncpg's
    ``PoolConnectionHolder.acquire`` can close the bad connection.
    """

    @pytest.mark.asyncio
    async def test_executes_select_1(self):
        """The setup callback must run ``SELECT 1`` on the connection."""
        connection = MagicMock()
        connection.execute = AsyncMock(return_value="SELECT 1")

        await _validate_connection_setup(connection)

        connection.execute.assert_awaited_once_with("SELECT 1")

    @pytest.mark.asyncio
    async def test_propagates_exceptions_unchanged(self):
        """The setup callback must let the original exception bubble.

        asyncpg's ``PoolConnectionHolder.acquire`` catches any exception
        from ``setup`` and calls ``self._con.close()`` on the bad
        connection. If we wrapped the exception (e.g. with extra
        context) asyncpg would still close the connection, but the
        caller would see a misleading error and metrics/logs would
        record the wrong cause. The contract is: the original asyncpg
        exception bubbles.
        """
        connection = MagicMock()
        original = RuntimeError("connection is closed")
        connection.execute = AsyncMock(side_effect=original)

        with pytest.raises(RuntimeError) as exc_info:
            await _validate_connection_setup(connection)

        assert exc_info.value is original

    def test_is_a_coroutine_function(self):
        """The setup callback must be a coroutine function.

        asyncpg's ``PoolConnectionHolder.acquire`` does
        ``await self._setup(proxy)``; passing a sync callable would
        raise ``TypeError: object coroutine is required`` at first
        acquire. A static guard catches that at unit-test time.
        """
        assert inspect.iscoroutinefunction(_validate_connection_setup)


class TestDatabasePoolInitializePassesSetup:
    """Tests that ``DatabasePool.initialize`` wires the setup callback.

    These are the integration point with asyncpg. We mock
    ``asyncpg.create_pool`` and assert the call kwargs.
    """

    @pytest.mark.asyncio
    async def test_initialize_passes_setup_to_create_pool(self):
        """``initialize`` must pass a ``setup`` kwarg to ``create_pool``."""
        config = DatabaseConfig(
            testnet_host="localhost",
            testnet_port=5432,
            testnet_db_name="trading_db",
            live_host="localhost",
            live_port=5433,
            live_db_name="trading_db",
            user="postgres",
            password="postgres",
        )
        pool = DatabasePool(config, min_size=1, max_size=2)

        mock_create = AsyncMock()
        with patch("src.infra.db.asyncpg.create_pool", new=mock_create):
            await pool.initialize()

        assert mock_create.await_count == 1
        kwargs = mock_create.await_args.kwargs
        assert "setup" in kwargs, (
            "DatabasePool.initialize must pass setup= to asyncpg.create_pool "
            "so the pool validates connections on every acquire (T-028)."
        )
        setup_callable = kwargs["setup"]
        assert (
            setup_callable is _validate_connection_setup
        ), "setup must be the module-level _validate_connection_setup"

    @pytest.mark.asyncio
    async def test_initialize_passes_setup_only_once(self):
        """``initialize`` must not re-create the pool on a second call.

        Regression guard: the existing pool is reused. The setup
        callback only needs to be passed once (at create time).
        """
        config = DatabaseConfig(
            user="postgres",
            password="postgres",
        )
        pool = DatabasePool(config, min_size=1, max_size=2)

        mock_create = AsyncMock()
        with patch("src.infra.db.asyncpg.create_pool", new=mock_create):
            await pool.initialize()
            await pool.initialize()

        assert mock_create.await_count == 1
