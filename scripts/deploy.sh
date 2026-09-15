#!/usr/bin/env bash
# Pull main, rebuild the compose stack, and prune unused Docker data.
#
# Usage:
#   ./scripts/deploy.sh                  # live, keep volumes (default)
#   ./scripts/deploy.sh --wipe           # live, wipe DB/Redis volumes
#   ./scripts/deploy.sh --testnet        # testnet, keep volumes
#   ./scripts/deploy.sh --both --wipe    # both stacks, wipe volumes
#   ./scripts/deploy.sh --keep-data      # explicit keep (same as default)
#
# Run from repo root, or any cwd (script cds to repo root).

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

STACK="live"   # live | testnet | both
WIPE=0
BRANCH="main"
ORIG_ARGS=("$@")

usage() {
  cat <<'EOF'
Pull main and rebuild the docker compose stack.

Usage: ./scripts/deploy.sh [options]

Options:
  --keep-data   Rebuild/restart without deleting volumes (default)
  --wipe        docker compose down -v — deletes TimescaleDB + Redis data
  --live        Target app-binance-live stack (default)
  --testnet     Target app-binance-testnet stack
  --both        Target both stacks
  --branch NAME Git branch to pull (default: main)
  -h, --help    Show this help

Examples:
  ./scripts/deploy.sh                 # pull main, rebuild live, keep data
  ./scripts/deploy.sh --wipe          # pull main, wipe volumes, rebuild live
  ./scripts/deploy.sh --both --wipe   # both stacks, fresh volumes
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --keep-data) WIPE=0 ;;
    --wipe) WIPE=1 ;;
    --live) STACK="live" ;;
    --testnet) STACK="testnet" ;;
    --both) STACK="both" ;;
    --branch)
      BRANCH="${2:?--branch requires a name}"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
  shift
done

services_for_stack() {
  case "$STACK" in
    live)
      echo "timescaledb-binance-live redis migration-binance-live app-binance-live"
      ;;
    testnet)
      echo "timescaledb-binance-testnet redis migration-binance-testnet app-binance-testnet"
      ;;
    both)
      echo "timescaledb-binance-testnet redis migration-binance-testnet app-binance-testnet timescaledb-binance-live migration-binance-live app-binance-live"
      ;;
  esac
}

echo "==> Repo: $ROOT"
echo "==> Branch: $BRANCH | stack: $STACK | wipe volumes: $WIPE"

# Stash local dirty tracked files so pull can fast-forward (common on servers
# after prior scp edits). Stash is left for the operator to drop/apply.
if ! git diff --quiet || ! git diff --cached --quiet; then
  echo "==> Local tracked changes detected — stashing before pull"
  git stash push -u -m "deploy.sh auto-stash $(date -u +%Y-%m-%dT%H:%MZ)" || true
fi

echo "==> Fetch + pull origin/$BRANCH"
git fetch origin "$BRANCH"
git checkout "$BRANCH"
git pull --ff-only origin "$BRANCH"
echo "==> HEAD: $(git log -1 --oneline)"

# Re-exec after pull so edits to this script (service names, etc.) apply.
# Must replay original argv — the parse loop above shifts "$@" empty.
if [[ "${DEPLOY_REEXECED:-}" != 1 ]]; then
  export DEPLOY_REEXECED=1
  exec "$0" "${ORIG_ARGS[@]}"
fi

SERVICES="$(services_for_stack)"
echo "==> Services: $SERVICES"

if [[ "$WIPE" -eq 1 ]]; then
  echo "==> Stopping stack and DELETING volumes (-v)"
  # shellcheck disable=SC2086
  docker compose down -v --remove-orphans
else
  echo "==> Stopping app containers (volumes kept)"
  # Keep DB/Redis running so volumes stay warm; only recreate the app image path.
  case "$STACK" in
    live) docker compose stop app-binance-live migration-binance-live 2>/dev/null || true ;;
    testnet) docker compose stop app-binance-testnet migration-binance-testnet 2>/dev/null || true ;;
    both)
      docker compose stop app-binance-live migration-binance-live app-binance-testnet migration-binance-testnet 2>/dev/null || true
      ;;
  esac
fi

echo "==> Building image"
# shellcheck disable=SC2086
docker compose build $SERVICES

echo "==> Starting: $SERVICES"
# shellcheck disable=SC2086
docker compose up -d $SERVICES

echo "==> Pruning unused Docker data (dangling images, stopped containers, …)"
docker system prune -f

echo "==> Waiting for health..."
sleep 8
case "$STACK" in
  live|both)
    curl -fsS http://127.0.0.1:8001/health && echo || echo "WARN: live /health failed"
    ;;
esac
case "$STACK" in
  testnet|both)
    curl -fsS http://127.0.0.1:8000/health && echo || echo "WARN: testnet /health failed"
    ;;
esac

echo "==> Done. Strategies are NOT auto-started — arm via Telegram if needed."
