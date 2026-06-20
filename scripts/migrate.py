#!/usr/bin/env python3
"""Apply Alembic migrations, automatically stamping legacy databases.

This script is used by the `migration` service in docker-compose.yml and
docker-compose.prod.yml. It drives Alembic via the CLI only — no extra DB
driver is required beyond what Alembic itself uses (psycopg2-binary is already
in requirements.txt). It handles three states for each database:

1. Fresh/empty database: ``alembic current`` prints "(empty)"; we run
   ``alembic upgrade head``.
2. Already under Alembic control: ``alembic current`` prints a revision;
   we run ``alembic upgrade head`` (idempotent).
3. Legacy database built by the old ``scripts/init_db.sql`` (tables exist,
   no ``alembic_version`` row): ``alembic current`` errors with
   "Can't locate revision identified by ..."; we run ``alembic stamp head``
   so future migrations apply normally.

Environment variables:
    ALEMBIC_TESTNET_URL: database URL for the testnet database.
    ALEMBIC_LIVE_URL:    database URL for the live database.

Either ``postgresql+asyncpg://`` or ``postgresql+psycopg2://`` URLs are
accepted; they are normalised to the sync ``postgresql+psycopg2://`` driver
when handed to Alembic (Alembic runs synchronously).

Transient connection failures (T-036) — the script retries any
``alembic`` subprocess that exits non-zero with a transient-error message
(see :data:`TRANSIENT_ERROR_HINTS`). The retry is bounded by
:data:`MAX_RETRIES` with exponential backoff starting at
:data:`INITIAL_BACKOFF_S` and capped at :data:`MAX_BACKOFF_S`. The motivation
is the docker-compose race where ``depends_on: service_healthy`` passes on
``pg_isready`` while the database is still mid-recovery
(``FATAL: the database system is starting up``); the migration container
then fails its first connection attempt. The retry is at the script level
because the script is the only place that can distinguish a transient
connection error from a fatal schema/legacy error and decide whether to
keep trying.
"""

import os
import subprocess
import sys
import time

LATEST_REVISION = "head"

LEGACY_HINTS = (
    "Can't locate revision",
    "alembic_version",
    "is not a recognized",
)

# Substrings (case-insensitive) that mark a connection as transient. The
# ``alembic`` subprocess is treated as retriable when its combined stdout +
# stderr contains any of these. Anything else fails fast — that is the path
# that catches real schema/legacy errors and routes them to
# ``alembic stamp head`` (legacy) or a non-zero exit (schema bug).
TRANSIENT_ERROR_HINTS = (
    "the database system is starting up",
    "the database system is shutting down",
    "connection refused",
    "could not connect to server",
    "could not translate host name",
    "server closed the connection unexpectedly",
    "connection reset",
    "connection timed out",
    "operationalerror",
)

# Retry budget. 30 attempts * exponential backoff (1s, 2s, 4s, ..., 10s cap)
# gives ~5 minutes of total wall-clock, which is well above the
# ~100-200 ms observed WAL-replay window in the T-036 regression log and
# well below the 5-10 minute it takes for `docker compose up` to give up.
MAX_RETRIES = 30
INITIAL_BACKOFF_S = 1.0
MAX_BACKOFF_S = 10.0


def to_sync_url(url: str) -> str:
    """Normalise any asyncpg URL to the sync psycopg2 driver for Alembic."""
    if url.startswith("postgresql+asyncpg://"):
        return "postgresql+psycopg2://" + url[len("postgresql+asyncpg://"):]
    return url


def run_alembic(url: str, *args: str) -> subprocess.CompletedProcess:
    """Run an alembic CLI command with the given database URL."""
    env = os.environ.copy()
    env["ALEMBIC_DATABASE_URL"] = to_sync_url(url)
    return subprocess.run(
        ["alembic", *args],
        env=env,
        capture_output=True,
        text=True,
    )


def is_transient_error(combined_output: str) -> bool:
    """Return True if the combined alembic stdout+stderr looks transient."""
    lower = combined_output.lower()
    return any(hint in lower for hint in TRANSIENT_ERROR_HINTS)


def run_alembic_with_retry(url: str, *args: str) -> subprocess.CompletedProcess:
    """Run an alembic CLI command, retrying on transient connection errors.

    Non-transient failures (schema error, missing revision, etc.) are returned
    immediately on the first attempt so that the legacy-detection path in
    :func:`detect_state` still works — ``alembic current`` on a legacy
    database is *supposed* to fail with ``Can't locate revision identified by
    ...``; retrying that would mask the legacy state and treat it as fresh.

    Total budget is :data:`MAX_RETRIES` subprocess invocations
    (default 30) with exponential backoff from
    :data:`INITIAL_BACKOFF_S` capped at :data:`MAX_BACKOFF_S`
    (default 1s → 10s, ~5 min wall-clock). The last attempt is *not*
    followed by a sleep — there is no point sleeping if we have no retry left.
    """
    backoff = INITIAL_BACKOFF_S
    result: subprocess.CompletedProcess
    for attempt in range(1, MAX_RETRIES + 1):
        result = run_alembic(url, *args)
        if result.returncode == 0:
            return result
        if not is_transient_error(result.stdout + result.stderr):
            return result
        if attempt >= MAX_RETRIES:
            return result
        print(
            f"  Transient connection error on attempt {attempt}/{MAX_RETRIES}; "
            f"retrying in {backoff:.1f}s...",
            file=sys.stderr,
        )
        time.sleep(backoff)
        backoff = min(backoff * 2, MAX_BACKOFF_S)
    return result  # pragma: no cover — loop returns on the last iteration


def detect_state(url: str) -> str:
    """Return one of: 'fresh', 'tracked', 'legacy'."""
    result = run_alembic_with_retry(url, "current")
    combined = (result.stdout + result.stderr).lower()
    if result.returncode != 0:
        if any(hint.lower() in combined for hint in LEGACY_HINTS):
            return "legacy"
        result.check_returncode()
    if "(empty)" in combined or result.stdout.strip() == "":
        return "fresh"
    return "tracked"


def migrate_one(label: str, url: str) -> int:
    """Migrate or stamp a single database."""
    if not url:
        print(f"Skipping {label}: no ALEMBIC_{label.upper()}_URL set")
        return 0

    print(f"[{label}] Detecting state at {to_sync_url(url)}...")
    try:
        state = detect_state(url)
    except subprocess.CalledProcessError as exc:
        print(
            f"[{label}] 'alembic current' failed unexpectedly:\n"
            f"  stdout: {exc.stdout}\n  stderr: {exc.stderr}",
            file=sys.stderr,
        )
        return 1

    if state == "legacy":
        print(f"[{label}] Legacy schema detected; stamping {LATEST_REVISION}")
        action = ("stamp", LATEST_REVISION)
    else:
        print(f"[{label}] State={state}; applying migrations...")
        action = ("upgrade", "head")

    result = run_alembic_with_retry(url, *action)
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    return result.returncode


def main() -> int:
    testnet_url = os.environ.get("ALEMBIC_TESTNET_URL", "")
    live_url = os.environ.get("ALEMBIC_LIVE_URL", "")

    if not testnet_url and not live_url:
        print(
            "Error: ALEMBIC_TESTNET_URL and ALEMBIC_LIVE_URL are both unset.",
            file=sys.stderr,
        )
        return 1

    exit_code = 0
    if testnet_url:
        exit_code |= migrate_one("testnet", testnet_url)
    if live_url:
        exit_code |= migrate_one("live", live_url)

    if exit_code == 0:
        print("All database migrations complete.")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
