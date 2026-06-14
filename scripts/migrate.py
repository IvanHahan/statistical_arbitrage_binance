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
"""

import os
import subprocess
import sys

LATEST_REVISION = "head"

LEGACY_HINTS = (
    "Can't locate revision",
    "alembic_version",
    "is not a recognized",
)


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


def detect_state(url: str) -> str:
    """Return one of: 'fresh', 'tracked', 'legacy'."""
    result = run_alembic(url, "current")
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

    result = run_alembic(url, *action)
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
