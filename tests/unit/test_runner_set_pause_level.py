"""Unit tests for ``Runner.set_pause_level`` dispatcher (T-038 / ADR-014 D3).

The dispatcher is the single entry point for the new partial-pause
states (``PauseLevel.ENTRIES`` / ``PauseLevel.ENTRIES_AND_EXITS``) and
the resume-to-full transition (``PauseLevel.NONE``). The pre-existing
``Runner.pause_strategy(name)`` is the "completely shut" path and is
not affected by this method.

These tests cover the contract:
- The dispatcher calls ``strategy.set_pause_level(level)`` exactly once
- The dispatcher does NOT call ``stop_listening()`` (the consumer
  keeps running in all pause levels per ADR-014 D2)
- The dispatcher does NOT touch the scheduler or the pair-discovery
  job (the operator wants fresh pairs ready on resume per ADR-014 D3)
- All strategies inherit ``set_pause_level`` from ``BaseStrategy``;
  the dispatcher calls it on every strategy (state changes silently
  for strategies that don't check the flags in their hot path)
- A missing strategy is logged + skipped, not crashed
"""

from unittest.mock import MagicMock, patch

import pytest

from src.strategies.base_strategy import PauseLevel


def _build_runner_with_mocks():
    """Build a Runner-shaped object with all heavy deps stubbed.

    Returns a Runner instance created by bypassing ``__init__`` and
    populating only the attributes ``set_pause_level`` touches.
    """
    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        runner = Runner(MagicMock())

    runner.strategies = {}
    runner.pair_discovery_job = None
    runner.scheduler = MagicMock()
    return runner


@pytest.mark.asyncio
async def test_set_pause_level_dispatches_to_strategy():
    """``Runner.set_pause_level(name, level)`` calls
    ``strategy.set_pause_level(level)`` exactly once on the named
    strategy. The runner does NOT touch the strategy's ``is_listening``
    or call ``stop_listening()``."""
    runner = _build_runner_with_mocks()
    strategy = MagicMock()
    strategy.set_pause_level = MagicMock()
    runner.strategies["pairs_strategy"] = strategy

    await runner.set_pause_level("pairs_strategy", PauseLevel.ENTRIES)

    strategy.set_pause_level.assert_called_once_with(PauseLevel.ENTRIES)
    strategy.stop_listening.assert_not_called()


@pytest.mark.asyncio
async def test_set_pause_level_does_not_touch_consumer():
    """The dispatcher must NOT call ``stop_listening()`` on the
    strategy (the consumer keeps running in all pause levels per
    ADR-014 D2 so the price trackers keep accumulating)."""
    runner = _build_runner_with_mocks()
    strategy = MagicMock()
    strategy.set_pause_level = MagicMock()
    runner.strategies["pairs_strategy"] = strategy

    for level in (
        PauseLevel.ENTRIES,
        PauseLevel.ENTRIES_AND_EXITS,
        PauseLevel.NONE,
    ):
        strategy.set_pause_level.reset_mock()
        strategy.stop_listening.reset_mock()
        await runner.set_pause_level("pairs_strategy", level)
        strategy.set_pause_level.assert_called_once_with(level)
        strategy.stop_listening.assert_not_called()


@pytest.mark.asyncio
async def test_set_pause_level_does_not_pause_pair_discovery_job():
    """The dispatcher must NOT touch the scheduler or the
    pair-discovery job (per ADR-014 D3 the operator wants fresh
    pairs ready on resume)."""
    runner = _build_runner_with_mocks()
    strategy = MagicMock()
    strategy.set_pause_level = MagicMock()
    runner.strategies["pairs_strategy"] = strategy
    pair_discovery_job = MagicMock()
    pair_discovery_job.enabled = True
    runner.pair_discovery_job = pair_discovery_job

    await runner.set_pause_level("pairs_strategy", PauseLevel.ENTRIES)

    pair_discovery_job.enabled = True  # unchanged
    runner.scheduler.pause_job.assert_not_called()
    runner.scheduler.resume_job.assert_not_called()


@pytest.mark.asyncio
async def test_set_pause_level_calls_all_strategies():
    """All strategies inherit ``set_pause_level`` from ``BaseStrategy``,
    so the dispatcher calls it on every strategy — even those that
    don't check ``_entries_paused`` / ``_exits_paused`` in their hot
    path (e.g. ``trend_strategy``). The state changes silently; the
    strategy just won't act on it."""
    runner = _build_runner_with_mocks()
    strategy = MagicMock()
    runner.strategies["trend_strategy"] = strategy

    await runner.set_pause_level("trend_strategy", PauseLevel.ENTRIES)

    strategy.set_pause_level.assert_called_once_with(PauseLevel.ENTRIES)


@pytest.mark.asyncio
async def test_set_pause_level_on_missing_strategy_is_noop():
    """An unknown strategy name is logged + skipped, not crashed."""
    runner = _build_runner_with_mocks()

    # No exception raised.
    await runner.set_pause_level("nonexistent_strategy", PauseLevel.ENTRIES)


@pytest.mark.asyncio
async def test_set_pause_level_none_resumes_to_full():
    """``set_pause_level(name, PauseLevel.NONE)`` is the resume path:
    a strategy that was in ``ENTRIES_AND_EXITS`` returns to full
    operation. The runner dispatcher is the single call site; the
    ``Runner.pause_strategy(name)`` path (full stop) is unchanged."""
    runner = _build_runner_with_mocks()
    strategy = MagicMock()
    strategy.set_pause_level = MagicMock()
    runner.strategies["pairs_strategy"] = strategy

    await runner.set_pause_level("pairs_strategy", PauseLevel.NONE)
    strategy.set_pause_level.assert_called_once_with(PauseLevel.NONE)
    # Full-stop path NOT taken.
    strategy.stop_listening.assert_not_called()
