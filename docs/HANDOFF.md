# handoff.md (canonical schema v1.1)

## Context Snapshot
- Pair Discovery Engine implemented with correlation + ADF + half-life pipeline
- PairsStrategy supports runtime pair updates and expiry-based entry blocking
- Telegram bot has multi-step discovery flow: universe → lookback → scanning → selection → confirmation
- Auto-discovery scheduler monitors pair expiry and triggers re-discovery automatically
- MarketCollector supports runtime symbol updates via WebSocket reconnect
- 82 unit tests pass (32 discovery + 50 strategy)

## Active Task(s)
- T-009 — ADR-003: Auto-Discovery vs Manual Discovery (docs)
- T-010 — Metrics and Observability for Discovery (Prometheus gauges)
- T-011 — Integration tests for full discovery flow (mock exchange)

## Decisions Made
- Pair discovery uses 3-stage pipeline: correlation screening → ADF cointegration test → half-life ranking (adr-001)
- Strategy state mutated in-place via `update_pairs()` rather than restart (adr-002)
- Expiry model: `expires_at = discovered_at + lookback_hours * expiry_factor` (default factor=0.5)
- WebSocket reconnect on symbol updates is acceptable (<5s gap, user-triggered)
- Auto-discovery and manual discovery both supported; auto is opt-in per strategy

## Changes Since Last Session
- `src/pair_discovery/` (new, ~400 LOC): engine, models, auto_scheduler
- `src/strategies/pair_strategy.py` (+80/-5 LOC): `update_pairs()`, `pair_expiry`, `PairSourceConfig`, expiry check
- `src/market_collector/collector.py` (+35 LOC): `add_symbols()`, `remove_symbols()`, `update_symbols()`
- `src/runner.py` (+80 LOC): `discover_pairs()`, `update_strategy_pairs()`, auto-scheduler init
- `src/streams/consumer.py` (+8 LOC): `ensure_stream_registered()`
- `src/telegram_bot/discovery_state.py` (new, ~50 LOC): session state machine
- `src/telegram_bot/discovery_handlers.py` (new, ~250 LOC): full discovery flow
- `src/telegram_bot/keyboards.py` (+60 LOC): discovery keyboards
- `src/telegram_bot/bot.py` (+5 LOC): register discovery command/button
- `src/telegram_bot/handlers.py` (+5 LOC): route `discover:*` callbacks
- `tests/unit/test_pair_discovery.py` (new, ~600 LOC): 32 tests
- `docs/adrs/adr-001-pair-discovery-algorithm.md` (new)
- `docs/adrs/adr-002-runtime-pair-updates.md` (new)
- `docs/tracker.md` (new)

## Validation & Evidence
- Unit: 32/32 discovery tests passed, 50/50 strategy tests passed
- Integration: pending (T-011)
- Coverage: pair_discovery engine ~90%, strategy update_pairs ~85%
- No regressions in existing pair strategy tests

## Risks & Unknowns
- WebSocket reconnect drops ticks briefly during symbol updates — owner: Dev — review: next session
- Consumer group creation for new streams not fully tested with Redis — owner: Dev — review: T-011
- Auto-discovery could select bad pairs during market stress — mitigated by filter thresholds, user can disable
- `statsmodels` dependency added — ensure it's in production requirements

## Next Steps
1. Write ADR-003 (auto-discovery vs manual) — 30 min
2. Add Prometheus metrics for discovery (pair_discovery_scans_total, etc.) — 1 hr
3. Integration test: mock exchange → discovery → strategy update — 2 hr
4. Update design.md and scope.md with pair discovery sections — 30 min
5. End-to-end test via Telegram bot in simulation mode — 1 hr

## Status Summary
- ✅ — 85% complete (core implementation done, testing + docs remaining)
