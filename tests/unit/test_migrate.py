"""Unit tests for scripts/migrate.py (T-036 — transient-error retry).

The migration script drives Alembic via the CLI and is the only place that
can distinguish a transient connection error (``FATAL: the database system
is starting up``) from a fatal schema/legacy error (``Can't locate revision
identified by ...``). T-036 adds a retry-with-exponential-backoff wrapper
around ``alembic`` subprocess invocations; the tests below pin its
behaviour:

- :func:`is_transient_error` matches the documented transient substrings
  and rejects legacy/schema messages.
- :func:`run_alembic_with_retry` retries on transient errors, returns
  immediately on success, fails fast on non-transient errors, and exhausts
  the budget on persistent transient errors.
- :func:`detect_state` still routes legacy errors to the ``"legacy"``
  state (i.e. the retry does NOT mask the legacy-detection path).
- :func:`migrate_one` retries on transient errors in both the state
  detection and the ``upgrade``/``stamp`` action.

``time.sleep`` is monkeypatched in the retry tests so they run instantly.
``subprocess.run`` is replaced with a fake that returns scripted
``CompletedProcess`` results.

``scripts/migrate.py`` is loaded via :mod:`importlib.util` because
``scripts/`` has no ``__init__.py`` and is not on ``sys.path``.
"""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
MIGRATE_PATH = SCRIPTS_DIR / "migrate.py"


def _load_migrate() -> Any:
    """Load ``scripts/migrate.py`` as a module without polluting sys.path.

    ``scripts/`` has no ``__init__.py`` and is not on ``sys.path``; the
    test cannot do ``import migrate`` directly. Loading via
    :func:`importlib.util.spec_from_file_location` keeps the test isolated
    and reload-safe (the module is cached under a unique synthetic name).
    """
    spec = importlib.util.spec_from_file_location(
        "_scripts_migrate_under_test", MIGRATE_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Reload once at collection time so the test functions get a fresh module
# each time the file is edited (the importlib cache would otherwise serve
# the stale bytecode).
MIGRATE = _load_migrate()


def _fake_completed(returncode: int, stdout: str = "", stderr: str = "") -> Any:
    """Build a fake ``subprocess.CompletedProcess`` with the given fields."""
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


class TestIsTransientError:
    """Pin the transient-error allowlist."""

    @pytest.mark.parametrize(
        "message",
        [
            "psycopg2.OperationalError: connection to server at "
            '"timescaledb-binance-testnet" (172.18.0.4), port 5432 failed: '
            "FATAL: the database system is starting up",
            "the database system is shutting down",
            "Connection refused",
            "could not connect to server: Connection refused",
            'could not translate host name "timescaledb-binance-testnet" '
            "to address: Name or service not known",
            "server closed the connection unexpectedly",
            "Connection reset by peer",
            "connection timed out",
            "psycopg2.OperationalError: some other message",
        ],
    )
    def test_transient_messages_match(self, message: str) -> None:
        assert MIGRATE.is_transient_error(message) is True

    @pytest.mark.parametrize(
        "message",
        [
            "Can't locate revision identified by 'abc123'",
            "alembic_version table is missing",
            'psycopg2.errors.UndefinedTable: relation "foo" does not exist',
            "TypeError: expected str, bytes or os.PathLike object",
            "",
        ],
    )
    def test_non_transient_messages_do_not_match(self, message: str) -> None:
        assert MIGRATE.is_transient_error(message) is False


class TestRunAlembicWithRetry:
    """Pin the retry-wrapper behaviour."""

    def test_first_attempt_success_no_retry(self) -> None:
        ok = _fake_completed(0, stdout="abc123 (head)")
        with (
            patch.object(MIGRATE, "run_alembic", return_value=ok) as ra,
            patch.object(MIGRATE.time, "sleep") as sleep,
        ):
            result = MIGRATE.run_alembic_with_retry("postgres://x", "current")
        assert result is ok
        ra.assert_called_once_with("postgres://x", "current")
        sleep.assert_not_called()

    def test_transient_then_success_retries_with_backoff(self) -> None:
        transient = _fake_completed(
            1, stderr="FATAL: the database system is starting up"
        )
        ok = _fake_completed(0, stdout="abc123 (head)")
        with (
            patch.object(MIGRATE, "run_alembic", side_effect=[transient, ok]) as ra,
            patch.object(MIGRATE.time, "sleep") as sleep,
        ):
            result = MIGRATE.run_alembic_with_retry("postgres://x", "current")
        assert result is ok
        assert ra.call_count == 2
        # One sleep between attempt 1 and attempt 2, at INITIAL_BACKOFF_S
        sleep.assert_called_once_with(MIGRATE.INITIAL_BACKOFF_S)

    def test_non_transient_error_fails_fast(self) -> None:
        # "Can't locate revision" is the LEGACY hint, not a transient
        # error — must not retry, must return the failure result.
        legacy = _fake_completed(1, stderr="Can't locate revision identified by 'xyz'")
        with (
            patch.object(MIGRATE, "run_alembic", return_value=legacy) as ra,
            patch.object(MIGRATE.time, "sleep") as sleep,
        ):
            result = MIGRATE.run_alembic_with_retry("postgres://x", "current")
        assert result is legacy
        ra.assert_called_once()
        sleep.assert_not_called()

    def test_budget_exhausted_returns_last_failure(self) -> None:
        # All attempts fail with a transient error. The budget is
        # MAX_RETRIES; sleep is called MAX_RETRIES-1 times (no sleep
        # after the last attempt because there is no retry left).
        transient = _fake_completed(
            1, stderr="FATAL: the database system is starting up"
        )
        with (
            patch.object(MIGRATE, "run_alembic", return_value=transient) as ra,
            patch.object(MIGRATE.time, "sleep") as sleep,
        ):
            result = MIGRATE.run_alembic_with_retry("postgres://x", "current")
        assert result is transient
        assert ra.call_count == MIGRATE.MAX_RETRIES
        assert sleep.call_count == MIGRATE.MAX_RETRIES - 1

    def test_backoff_grows_exponentially_and_caps(self) -> None:
        # Patch MAX_RETRIES to a small number to keep the test fast; we
        # just want to assert the backoff sequence.
        transient = _fake_completed(
            1, stderr="FATAL: the database system is starting up"
        )
        sleeps: list[float] = []

        def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        with (
            patch.object(MIGRATE, "MAX_RETRIES", 5),
            patch.object(MIGRATE, "run_alembic", return_value=transient),
            patch.object(MIGRATE.time, "sleep", side_effect=fake_sleep),
        ):
            MIGRATE.run_alembic_with_retry("postgres://x", "current")
        # 1, 2, 4, 8 (capped at MAX_BACKOFF_S=10) for 5 attempts / 4 sleeps.
        assert sleeps == [1.0, 2.0, 4.0, 8.0]

    def test_backoff_caps_at_max(self) -> None:
        # Verify the cap kicks in: with a longer budget, the sleep grows
        # past 8.0 and clamps at MAX_BACKOFF_S.
        transient = _fake_completed(
            1, stderr="FATAL: the database system is starting up"
        )
        sleeps: list[float] = []

        def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        with (
            patch.object(MIGRATE, "MAX_RETRIES", 6),
            patch.object(MIGRATE, "run_alembic", return_value=transient),
            patch.object(MIGRATE.time, "sleep", side_effect=fake_sleep),
        ):
            MIGRATE.run_alembic_with_retry("postgres://x", "current")
        # 1, 2, 4, 8, 10 (capped) for 6 attempts / 5 sleeps.
        assert sleeps == [1.0, 2.0, 4.0, 8.0, MIGRATE.MAX_BACKOFF_S]

    def test_subprocess_args_passed_through(self) -> None:
        # The retry wrapper must forward extra alembic args (e.g.
        # ("upgrade", "head")) unchanged.
        ok = _fake_completed(0)
        with (
            patch.object(MIGRATE, "run_alembic", return_value=ok) as ra,
            patch.object(MIGRATE.time, "sleep"),
        ):
            MIGRATE.run_alembic_with_retry("postgres://x", "upgrade", "head")
        ra.assert_called_once_with("postgres://x", "upgrade", "head")


class TestDetectStateRetries:
    """``detect_state`` must wrap ``alembic current`` in the retry helper."""

    def test_legacy_path_still_routed_through_retry(self) -> None:
        # The legacy-detection path depends on ``alembic current``
        # returning non-zero with the legacy hint. The retry must NOT
        # swallow that — it must surface the failure so detect_state
        # can route it to ``"legacy"``.
        legacy = _fake_completed(1, stderr="Can't locate revision identified by 'old'")
        with patch.object(MIGRATE, "run_alembic", return_value=legacy) as ra:
            state = MIGRATE.detect_state("postgres://x")
        assert state == "legacy"
        ra.assert_called_once_with("postgres://x", "current")

    def test_transient_then_fresh(self) -> None:
        transient = _fake_completed(
            1, stderr="FATAL: the database system is starting up"
        )
        fresh = _fake_completed(0, stdout="")
        with (
            patch.object(MIGRATE, "run_alembic", side_effect=[transient, fresh]),
            patch.object(MIGRATE.time, "sleep"),
        ):
            state = MIGRATE.detect_state("postgres://x")
        assert state == "fresh"

    def test_tracked_state(self) -> None:
        tracked = _fake_completed(0, stdout="abc123 (head)")
        with (
            patch.object(MIGRATE, "run_alembic", return_value=tracked),
            patch.object(MIGRATE.time, "sleep"),
        ):
            state = MIGRATE.detect_state("postgres://x")
        assert state == "tracked"


class TestMigrateOneRetries:
    """``migrate_one`` must wrap both detection and action in the retry helper."""

    def test_skips_when_url_unset(self, capsys: pytest.CaptureFixture[str]) -> None:
        rc = MIGRATE.migrate_one("testnet", "")
        assert rc == 0
        out = capsys.readouterr().out
        assert "Skipping testnet" in out

    def test_transient_on_upgrade_retries(self) -> None:
        # First the detection runs (transient → retried → tracked). Then
        # the upgrade runs (transient → retried → success).
        transient = _fake_completed(
            1, stderr="FATAL: the database system is starting up"
        )
        tracked = _fake_completed(0, stdout="abc123 (head)")
        ok = _fake_completed(0)
        with (
            patch.object(
                MIGRATE,
                "run_alembic",
                side_effect=[transient, tracked, transient, ok],
            ),
            patch.object(MIGRATE.time, "sleep"),
        ):
            rc = MIGRATE.migrate_one("testnet", "postgres://x")
        assert rc == 0

    def test_legacy_schema_takes_stamp_path(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        legacy = _fake_completed(1, stderr="Can't locate revision identified by 'old'")
        stamp_ok = _fake_completed(0)
        with (
            patch.object(MIGRATE, "run_alembic", side_effect=[legacy, stamp_ok]) as ra,
            patch.object(MIGRATE.time, "sleep"),
        ):
            rc = MIGRATE.migrate_one("testnet", "postgres://x")
        assert rc == 0
        # Detect -> "current" (legacy), then stamp -> ("stamp", "head")
        assert ra.call_args_list[0].args == ("postgres://x", "current")
        assert ra.call_args_list[1].args == ("postgres://x", "stamp", "head")
        out = capsys.readouterr().out
        assert "Legacy schema detected" in out

    def test_non_transient_on_upgrade_fails_fast(self) -> None:
        tracked = _fake_completed(0, stdout="abc123 (head)")
        schema_err = _fake_completed(
            1, stderr='psycopg2.errors.UndefinedColumn: column "foo" does not exist'
        )
        with (
            patch.object(
                MIGRATE, "run_alembic", side_effect=[tracked, schema_err]
            ) as ra,
            patch.object(MIGRATE.time, "sleep") as sleep,
        ):
            rc = MIGRATE.migrate_one("testnet", "postgres://x")
        # Non-transient error on upgrade is returned, not retried.
        assert rc == 1
        assert ra.call_count == 2  # detection + one upgrade attempt
        sleep.assert_not_called()
