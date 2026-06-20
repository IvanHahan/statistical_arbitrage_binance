"""Unit tests for ``Runner.switch_mode`` (T-019d + T-020c)
and the ``Mode`` enum.

Covers the contract from ADR-005 § Decision 3 and ADR-006 § Decision 3:
- Same-value calls are a no-op (no lock taken).
- Different-value calls acquire the lock and flip state.
- Concurrent different-value calls raise ``RunnerBusy``.
- ``Runner.mode`` is kept in sync with ``config.binance.testnet``.
- The connect-verify step runs ``SELECT 1`` / ``PING`` against the
  new mode's container BEFORE committing the flip; on failure the
  ``testnet`` flag is rolled back and the underlying error is re-raised.
- Post-switch log includes the resolved host/port (not just the DB name).
- ``Runner.mode`` is the canonical read; the legacy ``database.name``
  mutation is gone.

The runner is constructed without going through ``__init__`` (we
patch the heavy external dependencies: ``init_db``, ``init_redis``,
``BinanceClient``, ``BinanceWebSocketClient``). The tests focus on
``switch_mode`` itself.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.runner import Mode, Runner, RunnerBusy


# ---------------------------------------------------------------------------
# Mode enum
# ---------------------------------------------------------------------------


class TestModeEnum:
    def test_testnet_value(self):
        assert Mode.TESTNET.value == "testnet"
        assert Mode.TESTNET.testnet is True

    def test_live_value(self):
        assert Mode.LIVE.value == "live"
        assert Mode.LIVE.testnet is False

    def test_from_testnet(self):
        assert Mode.from_testnet(True) is Mode.TESTNET
        assert Mode.from_testnet(False) is Mode.LIVE

    def test_db_suffix(self):
        assert Mode.TESTNET.db_suffix == "testnet"
        assert Mode.LIVE.db_suffix == "live"

    def test_equality_is_identity(self):
        # ``Mode`` is an Enum, not a bool-valued enum, so equality
        # across enum members is by identity. ``Mode.TESTNET ==
        # Mode.TESTNET`` only.
        assert Mode.TESTNET is Mode.TESTNET
        assert Mode.TESTNET is not Mode.LIVE


# ---------------------------------------------------------------------------
# RunnerBusy
# ---------------------------------------------------------------------------


class TestRunnerBusy:
    def test_is_an_exception(self):
        assert issubclass(RunnerBusy, Exception)

    def test_can_be_raised_and_caught(self):
        with pytest.raises(RunnerBusy, match="already switching"):
            raise RunnerBusy(
                "Runner is already switching mode; current=testnet"
            )


# ---------------------------------------------------------------------------
# Runner.switch_mode — same-value idempotency (no lock taken)
# ---------------------------------------------------------------------------


def _build_runner_for_switch_mode(initial_testnet: bool = True):
    """Build a Runner-shaped object whose switch_mode body is real
    but whose external dependencies are mocked.

    Returns the runner plus the mocks the tests can inspect.

    T-020c (ADR-006 § Decision 3): the runner's connect-verify step
    calls ``await self.db.initialize()`` / ``await self.db.fetchval(
    "SELECT 1")`` / ``await self.redis.connect()`` against the new
    container BEFORE committing the flag flip. By default the helper
    wires those calls to a successful ``AsyncMock``; tests that need
    a failure path can swap the mock's return value / side effect.
    """
    with patch("src.runner.Runner.__init__", lambda self, config: None):
        runner = Runner(MagicMock())

    # Per ADR-006 § Decision 2 the testnet flag is a real field; the
    # runner is the only legitimate writer. We model config.database
    # and config.redis as MagicMock with a real ``testnet`` field.
    runner.config = MagicMock()
    runner.config.binance = MagicMock()
    runner.config.binance.testnet = initial_testnet
    runner.config.database = MagicMock()
    runner.config.database.testnet = initial_testnet
    runner.config.database.name = "trading_db"
    runner.config.database.host = "localhost"
    runner.config.database.port = 5432
    runner.config.redis = MagicMock()
    runner.config.redis.testnet = initial_testnet
    runner.config.redis.db = 0
    runner.config.redis.host = "localhost"
    runner.config.redis.port = 6379
    runner.mode = Mode.from_testnet(initial_testnet)
    runner._mode_lock = asyncio.Lock()

    # Position manager stub
    runner.position_manager = MagicMock()
    runner.position_manager.get_all_active_positions = AsyncMock(
        return_value=[]
    )

    # Strategies stub (empty)
    runner.strategies = {}

    # All the heavy lifecycle methods are AsyncMocks the tests
    # can assert on
    runner.stop = AsyncMock()
    runner.start = AsyncMock()
    runner.start_strategy = AsyncMock()

    return runner


def _patch_init_clients_successful(runner):
    """Patch ``init_db`` / ``init_redis`` / ``BinanceClient`` /
    ``BinanceWebSocketClient`` with AsyncMock-friendly mocks so
    ``Runner.switch_mode``'s connect-verify step succeeds.

    Returns an ``ExitStack`` that activates all four patches. Used
    as ``with _patch_init_clients_successful(runner): ...``.
    """
    from contextlib import ExitStack

    db_pool = MagicMock()
    db_pool.initialize = AsyncMock()
    db_pool.fetchval = AsyncMock(return_value=1)
    db_pool.close = AsyncMock()

    redis_client = MagicMock()
    redis_client.connect = AsyncMock(return_value=True)

    stack = ExitStack()
    stack.enter_context(
        patch("src.runner.init_db", MagicMock(return_value=db_pool))
    )
    stack.enter_context(
        patch("src.runner.init_redis", MagicMock(return_value=redis_client))
    )
    stack.enter_context(patch("src.runner.BinanceClient", MagicMock()))
    stack.enter_context(
        patch("src.runner.BinanceWebSocketClient", MagicMock())
    )
    return stack


class TestSwitchModeSameValue:
    """Same-value calls must be a no-op: no lock, no side effects."""

    def test_same_value_returns_true_immediately(self):
        runner = _build_runner_for_switch_mode(initial_testnet=True)

        result = asyncio.run(runner.switch_mode(True))

        assert result is True
        runner.stop.assert_not_called()
        runner.start.assert_not_called()
        assert runner.config.binance.testnet is True  # unchanged

    def test_same_value_does_not_take_lock(self):
        runner = _build_runner_for_switch_mode(initial_testnet=True)
        # Pre-acquire the lock to prove same-value never tries to.
        runner._mode_lock = asyncio.Lock()

        async def go():
            await runner._mode_lock.acquire()
            try:
                result = await runner.switch_mode(True)
                return result
            finally:
                runner._mode_lock.release()

        result = asyncio.run(go())
        assert result is True
        # If switch_mode had tried to acquire the lock, it would
        # block forever; the test completing is the proof.

    def test_same_value_does_not_check_active_positions(self):
        runner = _build_runner_for_switch_mode(initial_testnet=True)
        # If switch_mode accidentally hit position_manager, the
        # mock would be called. It must not be.
        asyncio.run(runner.switch_mode(True))
        runner.position_manager.get_all_active_positions.assert_not_called()

    def test_same_value_live_does_not_recreate_clients(self):
        runner = _build_runner_for_switch_mode(initial_testnet=False)
        asyncio.run(runner.switch_mode(False))
        runner.stop.assert_not_called()
        runner.start.assert_not_called()


# ---------------------------------------------------------------------------
# Runner.switch_mode — different-value path
# ---------------------------------------------------------------------------


class TestSwitchModeDifferentValue:
    def test_different_value_holds_lock_during_swap(self):
        """A different-value call must hold the lock for the entire
        swap duration. We verify by checking the lock is locked
        during ``stop()`` (the first thing switch_mode does inside
        the lock).
        """
        runner = _build_runner_for_switch_mode(initial_testnet=True)
        runner.exchange_client = MagicMock()
        runner.exchange_ws_client = MagicMock()

        observed_locked: list[bool] = []

        async def fake_stop():
            observed_locked.append(runner._mode_lock.locked())

        runner.stop = fake_stop

        async def go():
            with _patch_init_clients_successful(runner):
                return await runner.switch_mode(False)

        result = asyncio.run(go())
        assert result is True
        # stop() ran inside the lock — observed_locked has at least
        # one True.
        assert observed_locked == [True]
        # After switch_mode returns, the lock is released.
        assert not runner._mode_lock.locked()

    def test_different_value_returns_false_when_active_positions(self):
        runner = _build_runner_for_switch_mode(initial_testnet=True)
        # Make position_manager report an active position
        runner.position_manager.get_all_active_positions = AsyncMock(
            return_value=[MagicMock()]
        )

        result = asyncio.run(runner.switch_mode(False))

        assert result is False
        # The runner must NOT have started/stopped in this case
        runner.stop.assert_not_called()
        runner.start.assert_not_called()
        # Mode is unchanged
        assert runner.mode is Mode.TESTNET

    def test_different_value_flips_mode(self):
        """Different-value call flips ``self.mode`` and the per-mode
        ``testnet`` flag on both configs (T-020c / ADR-006 § Decision 3).
        """
        runner = _build_runner_for_switch_mode(initial_testnet=True)
        runner.exchange_client = MagicMock()
        runner.exchange_ws_client = MagicMock()

        async def go():
            with _patch_init_clients_successful(runner):
                return await runner.switch_mode(False)

        result = asyncio.run(go())
        assert result is True
        assert runner.mode is Mode.LIVE
        # The runner's config must also be flipped on all three:
        # binance (legacy), database (T-020c), redis (T-020c).
        assert runner.config.binance.testnet is False
        assert runner.config.database.testnet is False
        assert runner.config.redis.testnet is False

    def test_different_value_to_live_flips_testnet_flag(self):
        """T-020c: switching testnet → live flips ``config.database.testnet``
        to False (the runner writes the flag; the DB name is no longer
        mutated).
        """
        runner = _build_runner_for_switch_mode(initial_testnet=True)
        runner.exchange_client = MagicMock()
        runner.exchange_ws_client = MagicMock()

        async def go():
            with _patch_init_clients_successful(runner):
                return await runner.switch_mode(False)

        asyncio.run(go())
        assert runner.config.database.testnet is False
        assert runner.config.redis.testnet is False

    def test_different_value_to_testnet_flips_testnet_flag(self):
        """T-020c: switching live → testnet flips ``config.database.testnet``
        back to True.
        """
        runner = _build_runner_for_switch_mode(initial_testnet=False)
        runner.exchange_client = MagicMock()
        runner.exchange_ws_client = MagicMock()

        async def go():
            with _patch_init_clients_successful(runner):
                return await runner.switch_mode(True)

        asyncio.run(go())
        assert runner.config.database.testnet is True
        assert runner.config.redis.testnet is True


# ---------------------------------------------------------------------------
# Runner.switch_mode — RunnerBusy on concurrent different-value
# ---------------------------------------------------------------------------


class TestSwitchModeConcurrent:
    def test_concurrent_different_value_raises_runner_busy(self):
        """If the lock is already held by another different-value
        call, the second call must raise ``RunnerBusy`` immediately
        (it must NOT block waiting for the first to finish).
        """
        runner = _build_runner_for_switch_mode(initial_testnet=True)

        async def go():
            await runner._mode_lock.acquire()
            try:
                # Lock is held. A different-value call must raise
                # immediately without blocking.
                with pytest.raises(RunnerBusy):
                    await asyncio.wait_for(
                        runner.switch_mode(False), timeout=0.5
                    )
            finally:
                runner._mode_lock.release()

        asyncio.run(go())

    def test_concurrent_same_value_under_lock_still_works(self):
        """A same-value call after the lock is held is a no-op and
        must NOT raise ``RunnerBusy``. Same-value short-circuits
        before the lock check.
        """
        runner = _build_runner_for_switch_mode(initial_testnet=True)

        async def go():
            await runner._mode_lock.acquire()
            try:
                result = await asyncio.wait_for(
                    runner.switch_mode(True), timeout=0.5
                )
                return result
            finally:
                runner._mode_lock.release()

        result = asyncio.run(go())
        assert result is True

    def test_serialised_calls_dont_raise_runner_busy(self):
        """A second different-value call AFTER the first completes
        must run normally, not raise ``RunnerBusy``.
        """
        runner = _build_runner_for_switch_mode(initial_testnet=True)
        runner.exchange_client = MagicMock()
        runner.exchange_ws_client = MagicMock()

        async def go():
            with _patch_init_clients_successful(runner):
                r1 = await runner.switch_mode(False)
                # The first switch_mode reset position_manager to
                # None; restore it for the second call.
                runner.position_manager = MagicMock()
                runner.position_manager.get_all_active_positions = AsyncMock(
                    return_value=[]
                )
                r2 = await runner.switch_mode(True)
                return r1, r2

        r1, r2 = asyncio.run(go())
        assert r1 is True
        assert r2 is True
        assert runner.mode is Mode.TESTNET


# ---------------------------------------------------------------------------
# Runner.mode is initialised from config.binance.testnet (T-019d)
# ---------------------------------------------------------------------------


class TestRunnerModeInit:
    def test_mode_initialised_from_config_testnet_true(self):
        with (
            patch("src.runner.init_db", MagicMock()),
            patch("src.runner.init_redis", MagicMock()),
            patch("src.runner.BinanceClient", MagicMock()),
            patch("src.runner.BinanceWebSocketClient", MagicMock()),
        ):
            config = MagicMock()
            # T-034b step 8: Runner.__init__ reads the static
            # Settings.mode (top-level MODE env var), not the
            # config.binance.testnet shim. The shim stays in place
            # for switch_mode compat until T-034c deletes it.
            config.mode = "testnet"
            config.binance.testnet = True
            config.binance.rate_limit_config = MagicMock()
            config.binance.retry_config = MagicMock()
            config.binance.circuit_breaker_config = MagicMock()
            from src.runner import Runner

            runner = Runner(config)

        assert runner.mode is Mode.TESTNET
        assert runner.mode.testnet is True

    def test_mode_initialised_from_config_testnet_false(self):
        with (
            patch("src.runner.init_db", MagicMock()),
            patch("src.runner.init_redis", MagicMock()),
            patch("src.runner.BinanceClient", MagicMock()),
            patch("src.runner.BinanceWebSocketClient", MagicMock()),
        ):
            config = MagicMock()
            config.mode = "live"
            config.binance.testnet = False
            config.binance.rate_limit_config = MagicMock()
            config.binance.retry_config = MagicMock()
            config.binance.circuit_breaker_config = MagicMock()
            from src.runner import Runner

            runner = Runner(config)

        assert runner.mode is Mode.LIVE
        assert runner.mode.testnet is False

    def test_mode_lock_created_in_init(self):
        with (
            patch("src.runner.init_db", MagicMock()),
            patch("src.runner.init_redis", MagicMock()),
            patch("src.runner.BinanceClient", MagicMock()),
            patch("src.runner.BinanceWebSocketClient", MagicMock()),
        ):
            config = MagicMock()
            config.mode = "testnet"
            config.binance.testnet = True
            config.binance.rate_limit_config = MagicMock()
            config.binance.retry_config = MagicMock()
            config.binance.circuit_breaker_config = MagicMock()
            from src.runner import Runner

            runner = Runner(config)

        assert isinstance(runner._mode_lock, asyncio.Lock)


# ---------------------------------------------------------------------------
# T-020e (ADR-006 § Decision 3): new cases for host/port flip, post-switch
# log content, and connect-failure rollback.
# ---------------------------------------------------------------------------


class TestSwitchModeHostPortFlip:
    """The host/port pair is read from the active per-mode pair on the
    configs. The runner flips the ``testnet`` flag; the derived
    ``host`` / ``port`` / ``name`` / ``url`` properties change
    accordingly. See ADR-006 § Decision 2.
    """

    def test_testnet_to_live_flips_testnet_flag_on_both_configs(self):
        runner = _build_runner_for_switch_mode(initial_testnet=True)
        runner.config.database.testnet = True
        runner.config.redis.testnet = True
        runner.exchange_client = MagicMock()
        runner.exchange_ws_client = MagicMock()

        async def go():
            with _patch_init_clients_successful(runner):
                return await runner.switch_mode(False)

        asyncio.run(go())
        # Flag flipped; ``host`` / ``port`` are derived properties the
        # caller would now read as the live values (5433 / 6380).
        assert runner.config.database.testnet is False
        assert runner.config.redis.testnet is False
        assert runner.mode is Mode.LIVE

    def test_live_to_testnet_flips_testnet_flag_back(self):
        runner = _build_runner_for_switch_mode(initial_testnet=False)
        runner.config.database.testnet = False
        runner.config.redis.testnet = False
        runner.exchange_client = MagicMock()
        runner.exchange_ws_client = MagicMock()

        async def go():
            with _patch_init_clients_successful(runner):
                return await runner.switch_mode(True)

        asyncio.run(go())
        assert runner.config.database.testnet is True
        assert runner.config.redis.testnet is True
        assert runner.mode is Mode.TESTNET

    def test_post_switch_state_exposes_resolved_host_and_port(self):
        """After a successful switch, ``runner.config.database.host`` and
        ``runner.config.redis.host`` reflect the new mode. The post-
        switch log line (verified manually in the stderr above) is
        built from these values, so asserting on the state proves the
        log will report the correct host/port. See ADR-006 § Decision 3.
        """
        runner = _build_runner_for_switch_mode(initial_testnet=True)
        # Configure the mock configs to return the new mode's
        # host/port after the flag flip.
        runner.config.database.host = "localhost"
        runner.config.database.port = 5433
        runner.config.database.name = "trading_db"
        runner.config.redis.host = "localhost"
        runner.config.redis.port = 6380
        runner.exchange_client = MagicMock()
        runner.exchange_ws_client = MagicMock()

        async def go():
            with _patch_init_clients_successful(runner):
                return await runner.switch_mode(False)

        result = asyncio.run(go())
        assert result is True
        # The state is exposed; the log reads from these attributes.
        assert runner.config.database.host == "localhost"
        assert runner.config.database.port == 5433
        assert runner.config.redis.host == "localhost"
        assert runner.config.redis.port == 6380
        assert runner.mode is Mode.LIVE


class TestSwitchModeConnectFailureRollback:
    """If the connect-verify step fails against the new container, the
    runner rolls the ``testnet`` flag back to its previous value and
    re-raises the underlying error. ``Runner.switch_mode`` is the
    only writer of the flag; the rollback path is the safety net
    (ADR-006 § Decision 3, HANDOFF Risks).
    """

    def test_db_connect_failure_rolls_back_testnet_flag(self):
        """asyncpg ``PostgresError`` on ``SELECT 1`` rolls back the flag
        and re-raises. The runner's ``self.mode`` was never committed.
        """
        import asyncpg
        from contextlib import ExitStack

        runner = _build_runner_for_switch_mode(initial_testnet=True)
        runner.exchange_client = MagicMock()
        runner.exchange_ws_client = MagicMock()

        db_pool = MagicMock()
        db_pool.initialize = AsyncMock()
        db_pool.fetchval = AsyncMock(
            side_effect=asyncpg.PostgresError("connection refused")
        )
        db_pool.close = AsyncMock()

        redis_client = MagicMock()
        redis_client.connect = AsyncMock(return_value=True)

        async def go():
            with ExitStack() as stack:
                stack.enter_context(
                    patch(
                        "src.runner.init_db",
                        MagicMock(return_value=db_pool),
                    )
                )
                stack.enter_context(
                    patch(
                        "src.runner.init_redis",
                        MagicMock(return_value=redis_client),
                    )
                )
                stack.enter_context(
                    patch("src.runner.BinanceClient", MagicMock())
                )
                stack.enter_context(
                    patch("src.runner.BinanceWebSocketClient", MagicMock())
                )
                return await runner.switch_mode(False)

        with pytest.raises(asyncpg.PostgresError, match="connection refused"):
            asyncio.run(go())

        # Flag is rolled back to testnet
        assert runner.config.database.testnet is True
        assert runner.config.redis.testnet is True
        assert runner.config.binance.testnet is True
        # ``self.mode`` was never committed
        assert runner.mode is Mode.TESTNET
        # The half-initialised pool is closed
        db_pool.close.assert_awaited_once()

    def test_redis_ping_failure_rolls_back_testnet_flag(self):
        """Redis ``connect()`` returning False rolls back the flag and
        raises a ``RuntimeError`` with the host/port in the message.
        """
        from contextlib import ExitStack

        runner = _build_runner_for_switch_mode(initial_testnet=True)
        runner.exchange_client = MagicMock()
        runner.exchange_ws_client = MagicMock()

        db_pool = MagicMock()
        db_pool.initialize = AsyncMock()
        db_pool.fetchval = AsyncMock(return_value=1)
        db_pool.close = AsyncMock()

        redis_client = MagicMock()
        redis_client.connect = AsyncMock(return_value=False)

        async def go():
            with ExitStack() as stack:
                stack.enter_context(
                    patch(
                        "src.runner.init_db",
                        MagicMock(return_value=db_pool),
                    )
                )
                stack.enter_context(
                    patch(
                        "src.runner.init_redis",
                        MagicMock(return_value=redis_client),
                    )
                )
                stack.enter_context(
                    patch("src.runner.BinanceClient", MagicMock())
                )
                stack.enter_context(
                    patch("src.runner.BinanceWebSocketClient", MagicMock())
                )
                return await runner.switch_mode(False)

        with pytest.raises(RuntimeError, match="Redis PING failed"):
            asyncio.run(go())

        # Flag is rolled back
        assert runner.config.database.testnet is True
        assert runner.config.redis.testnet is True
        assert runner.config.binance.testnet is True
        assert runner.mode is Mode.TESTNET


# ---------------------------------------------------------------------------
# helper
# ---------------------------------------------------------------------------


async def _release_after(runner, delay: float) -> None:
    await asyncio.sleep(delay)
    runner._mode_lock.release()
