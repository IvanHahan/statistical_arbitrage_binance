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

Environment variables (T-033b, ADR-011 D7):
    ALEMBIC_BINANCE_TESTNET_URL:  database URL for the Binance testnet stack.
    ALEMBIC_BINANCE_LIVE_URL:     database URL for the Binance live stack.
    ALEMBIC_IBKR_PAPER_URL:       database URL for IBKR paper-trading stack.
    ALEMBIC_IBKR_LIVE_URL:        database URL for the IBKR live stack.

The legacy two-variable form (ALEMBIC_TESTNET_URL, ALEMBIC_LIVE_URL) is
still accepted for backward compatibility with operators running the
T-020-era two-stack compose. When both forms are set, the new four-variable
form takes precedence.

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
        print(f"Skipping {label}: no URL set")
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


def _collect_targets() -> list[tuple[str, str]]:
    """Resolve the (label, url) targets to migrate.

    Per ADR-011 D7: the migration service runs against all four
    (exchange, mode) DBs. The new four-variable env-var form takes
    precedence; the legacy two-variable form (ALEMBIC_TESTNET_URL /
    ALEMBIC_LIVE_URL) is still honored for operators running the
    pre-T-033b two-stack compose.
    """
    targets: list[tuple[str, str]] = []

    binance_testnet = os.environ.get("ALEMBIC_BINANCE_TESTNET_URL", "")
    binance_live = os.environ.get("ALEMBIC_BINANCE_LIVE_URL", "")
    ibkr_paper = os.environ.get("ALEMBIC_IBKR_PAPER_URL", "")
    ibkr_live = os.environ.get("ALEMBIC_IBKR_LIVE_URL", "")

    if binance_testnet or binance_live or ibkr_paper or ibkr_live:
        if binance_testnet:
            targets.append(("binance_testnet", binance_testnet))
        if binance_live:
            targets.append(("binance_live", binance_live))
        if ibkr_paper:
            targets.append(("ibkr_paper", ibkr_paper))
        if ibkr_live:
            targets.append(("ibkr_live", ibkr_live))
        return targets

    legacy_testnet = os.environ.get("ALEMBIC_TESTNET_URL", "")
    legacy_live = os.environ.get("ALEMBIC_LIVE_URL", "")
    if legacy_testnet or legacy_live:
        print(
            "Note: using legacy ALEMBIC_TESTNET_URL / ALEMBIC_LIVE_URL "
            "env vars. Migrate to the ALEMBIC_{BINANCE,IBKR}_{...}_URL "
            "form (see ADR-011 D7) for multi-exchange support.",
            file=sys.stderr,
        )
        if legacy_testnet:
            targets.append(("binance_testnet", legacy_testnet))
        if legacy_live:
            targets.append(("binance_live", legacy_live))
    return targets


def main() -> int:
    targets = _collect_targets()

    if not targets:
        print(
            "Error: no ALEMBIC_*_URL env vars set. Expected at least one of "
            "ALEMBIC_BINANCE_TESTNET_URL, ALEMBIC_BINANCE_LIVE_URL, "
            "ALEMBIC_IBKR_PAPER_URL, ALEMBIC_IBKR_LIVE_URL "
            "(or the legacy ALEMBIC_TESTNET_URL / ALEMBIC_LIVE_URL).",
            file=sys.stderr,
        )
        return 1

    exit_code = 0
    for label, url in targets:
        exit_code |= migrate_one(label, url)

    if exit_code == 0:
        print(f"All {len(targets)} database migration(s) complete.")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
