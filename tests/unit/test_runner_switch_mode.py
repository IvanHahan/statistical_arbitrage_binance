"""Unit tests for ``Runner.switch_mode`` (T-019d) and the ``Mode`` enum.

Covers the contract from ADR-005 § Decision 3:
- Same-value calls are a no-op (no lock taken).
- Different-value calls acquire the lock and flip state.
- Concurrent different-value calls raise ``RunnerBusy``.
- ``Runner.mode`` is kept in sync with ``config.binance.testnet``.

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
            raise RunnerBusy("Runner is already switching mode; current=testnet")


# ---------------------------------------------------------------------------
# Runner.switch_mode — same-value idempotency (no lock taken)
# ---------------------------------------------------------------------------


def _build_runner_for_switch_mode(initial_testnet: bool = True):
    """Build a Runner-shaped object whose switch_mode body is real
    but whose external dependencies are mocked.

    Returns the runner plus the mocks the tests can inspect.
    """
    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        runner = Runner(MagicMock())

    runner.config = MagicMock()
    runner.config.binance = MagicMock()
    runner.config.binance.testnet = initial_testnet
    runner.config.database = MagicMock()
    runner.config.database.name = "trading_db"
    runner.config.redis = MagicMock()
    runner.config.redis.db = 0
    runner._base_db_name = "trading_db"
    runner.mode = Mode.from_testnet(initial_testnet)
    runner._mode_lock = asyncio.Lock()

    # Position manager stub
    runner.position_manager = MagicMock()
    runner.position_manager.get_all_active_positions = AsyncMock(return_value=[])

    # Strategies stub (empty)
    runner.strategies = {}

    # All the heavy lifecycle methods are AsyncMocks the tests
    # can assert on
    runner.stop = AsyncMock()
    runner.start = AsyncMock()
    runner.start_strategy = AsyncMock()

    return runner


class TestSwitchModeSameValue:
    """Same-value calls must be a no-op: no lock, no side effects."""

    def test_same_value_returns_true_immediately(self):
        runner = _build_runner_for_switch_mode(initial_testnet=True)

        result = asyncio.run(runner.switch_mode(True))

        assert result is True
        runner.stop.assert_not_called()
        runner.start.assert_not_called()
        runner.config.binance.testnet = True  # unchanged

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
            with (
                patch("src.runner.init_db", MagicMock()),
                patch("src.runner.init_redis", MagicMock()),
                patch("src.runner.BinanceClient", MagicMock()),
                patch("src.runner.BinanceWebSocketClient", MagicMock()),
            ):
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
        runner = _build_runner_for_switch_mode(initial_testnet=True)
        runner.exchange_client = MagicMock()
        runner.exchange_ws_client = MagicMock()

        async def go():
            with (
                patch("src.runner.init_db", MagicMock()),
                patch("src.runner.init_redis", MagicMock()),
                patch("src.runner.BinanceClient", MagicMock()),
                patch("src.runner.BinanceWebSocketClient", MagicMock()),
            ):
                return await runner.switch_mode(False)

        result = asyncio.run(go())
        assert result is True
        assert runner.mode is Mode.LIVE
        # The runner's config must also be flipped (downstream
        # components read it).
        assert runner.config.binance.testnet is False

    def test_different_value_db_name_uses_mode_suffix(self):
        runner = _build_runner_for_switch_mode(initial_testnet=True)
        runner._base_db_name = "trading"
        runner.exchange_client = MagicMock()
        runner.exchange_ws_client = MagicMock()

        async def go():
            with (
                patch("src.runner.init_db", MagicMock()),
                patch("src.runner.init_redis", MagicMock()),
                patch("src.runner.BinanceClient", MagicMock()),
                patch("src.runner.BinanceWebSocketClient", MagicMock()),
            ):
                return await runner.switch_mode(False)

        asyncio.run(go())
        assert runner.config.database.name == "trading_live"

    def test_different_value_to_testnet_uses_testnet_suffix(self):
        runner = _build_runner_for_switch_mode(initial_testnet=False)
        runner._base_db_name = "trading"
        runner.exchange_client = MagicMock()
        runner.exchange_ws_client = MagicMock()

        async def go():
            with (
                patch("src.runner.init_db", MagicMock()),
                patch("src.runner.init_redis", MagicMock()),
                patch("src.runner.BinanceClient", MagicMock()),
                patch("src.runner.BinanceWebSocketClient", MagicMock()),
            ):
                return await runner.switch_mode(True)

        asyncio.run(go())
        assert runner.config.database.name == "trading_testnet"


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
            with (
                patch("src.runner.init_db", MagicMock()),
                patch("src.runner.init_redis", MagicMock()),
                patch("src.runner.BinanceClient", MagicMock()),
                patch("src.runner.BinanceWebSocketClient", MagicMock()),
            ):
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
            config.binance.testnet = True
            config.binance.rate_limit_config = MagicMock()
            config.binance.retry_config = MagicMock()
            config.binance.circuit_breaker_config = MagicMock()
            config.database.name = "trading"
            config.redis.db = 0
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
            config.binance.testnet = False
            config.binance.rate_limit_config = MagicMock()
            config.binance.retry_config = MagicMock()
            config.binance.circuit_breaker_config = MagicMock()
            config.database.name = "trading"
            config.redis.db = 0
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
            config.binance.testnet = True
            config.binance.rate_limit_config = MagicMock()
            config.binance.retry_config = MagicMock()
            config.binance.circuit_breaker_config = MagicMock()
            config.database.name = "trading"
            config.redis.db = 0
            from src.runner import Runner

            runner = Runner(config)

        assert isinstance(runner._mode_lock, asyncio.Lock)


# ---------------------------------------------------------------------------
# helper
# ---------------------------------------------------------------------------


async def _release_after(runner, delay: float) -> None:
    await asyncio.sleep(delay)
    runner._mode_lock.release()
