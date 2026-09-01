# handoff.md (canonical schema v1.1)

## Context Snapshot
- **T-045 / ADR-019 IBKR backend** implemented: `EXCHANGE=binance|ibkr`, `IBKRClient` + feed + execution, compose profile `ibkr`, `config/simulation_ibkr.yaml`.
- Four-stack model: Binance testnet/live + IBKR testnet/live; one Redis (DB 0–3); four TimescaleDB containers; two IB Gateway sidecars.
- Basket discovery/engine unchanged; IBKR uses explicit futures universe in YAML.

## Active Task(s)
- None blocking — T-045 code complete pending operator gateway credentials + CI run.

## Decisions Made
- Shared Redis extended to four logical DBs (ADR-021 addendum) instead of per-IBKR Redis containers.
- `build_exchange_resources()` in `services/exchange_factory.py` is the composition-root dispatch.
- `IBKRExecutionEngine` subclasses `ExchangeExecutionEngine` with leverage/margin no-ops.

## Changes Since Last Session
- Phase 0: `Settings.exchange`, `IBKRClientConfig`, env templates, static guards.
- Phase 1: `BaseExchangeClient`, `MarketDataFeed`, consumer retypes, Binance WS → `TickData`.
- Phase 2: `IBKRClient`, `IBKRMarketDataFeed`, `IBKRExecutionEngine`, factory dispatch.
- Phase 3: docker-compose `ibkr` profile, Makefile targets, `.env.{binance,ibkr}-*.template`.
- Phase 4: integration test marker `ibkr`, docs/TRACKER/ADR updates.

## Validation & Evidence
- Run: `make lint && make type-check && make test-unit`
- IBKR unit: `pytest tests/unit/test_ibkr_* tests/unit/test_exchange_factory.py tests/unit/test_config_exchange.py`
- Integration (manual): `IBKR_INTEGRATION=1 pytest tests/integration/test_ibkr_integration.py -m "integration and ibkr"`

## Risks & Unknowns
- Continuous vs front-month roll policy — isolated in `IBKRClient`; needs live gateway validation.
- IB Gateway Docker image credentials (`.env.ibkr-*`) operator-specific.

## Next Steps
1. Copy `.env.binance-testnet.template` → `.env.binance-testnet` (or rename legacy `.env.testnet`).
2. Copy `.env.ibkr-testnet.template` → `.env.ibkr-testnet` with IB + Telegram creds.
3. `make docker-up-ibkr-testnet` smoke test with gateway running.
4. Confirm with user before commit/push/PR.

## Status Summary
✅ — T-045 implementation complete locally; gateway smoke + PR pending.
