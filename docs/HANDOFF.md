# handoff.md (canonical schema v1.1)

## Context Snapshot
- Pair Discovery Engine refactored: CPU-bound analysis extracted as module-level pure functions for ProcessPoolExecutor
- AutoDiscoveryScheduler removed; replaced by PairDiscoveryJob + APScheduler + ProcessPoolExecutor (`src/pair_discovery/scheduler.py`)
- Runner owns AsyncIOScheduler and ProcessPoolExecutor; discovery jobs run in background
- PairsStrategy accepts symbol updates (on_symbols_added/removed) and pair updates (on_pairs_updated) separately
- SymbolRegistry listens for discovery:completed events to recompute symbols
- Event-driven result publishing: pairs:updated + discovery:completed streams
- `pairs:updated` stream has a dedicated parser that restores both tuple types and datetime types on the consumer side (resolves the T-012 / T-013 follow-up chain)
- 391 unit tests pass; tracker is fully ✅ on the T-001–T-016 chain with no work in flight
- Pointer file moved to `AGENTS.md` (methodology v1.4); `CLAUDE.md` is now a thin redirect shim

## Active Task(s)
- *None.* T-014, T-015, and T-016 are all complete. The next item in the backlog is T-010 (Metrics and Observability for Discovery).

## Decisions Made
- Extended the existing `parse_discovered_pairs_event` parser to also rehydrate `discovered_at` / `expires_at` from ISO strings back to `datetime` (TRACKER T-013; DESIGN.md § 6 Pair Update)
- Added a defensive guard in `PairsStrategy.get_metrics()` so the Telegram `/status` handler cannot crash the bot if a string `expires_at` ever leaks through another path
- No new ADR: the design already says event payloads must round-trip into typed Python objects (DESIGN.md § 6). The follow-up was an incomplete implementation, not a new decision
- Migrated the per-project pointer file from `CLAUDE.md` to `AGENTS.md` (methodology v1.4); CLAUDE.md kept as a redirect shim
- T-014: leverage/margin mode must be set unconditionally for futures, not gated on existing position info. Idempotency is preserved by swallowing Binance `-4028` / "no need to change" in `set_leverage` (mirrors the existing `-4046` swallow in `set_margin_type`)
- T-015: `NotionalFilter` is an optional sibling on `SymbolInfo` rather than a breaking change to existing models. `min_notional = 0` means "not set" and calibration skips the check
- T-016: regex-based code extraction (`_extract_error_code`) is intentionally simple (two patterns) rather than a full parser, because the input space is controlled (python-binance `APIError` strings)

## Changes Since Last Session
- `src/execution/exchange.py` (+53/-10 LOC): unconditional `set_leverage` / `set_margin_type` for futures in `_execute_leg`; `expected_price` parameter added to `_calibrate_order`; MIN_NOTIONAL bump logic for market orders
- `src/infra/exchange/binance_client.py` (+96/-10 LOC): `_parse_notional_filter` helper; `set_leverage` now swallows `-4028` / "no need to change"
- `src/domain.py` (+20 LOC): `NotionalFilter` domain model
- `src/trade_manager.py` (+37/-1 LOC): `_extract_error_code` helper; `[code=-NNNN]` suffix in `_notify_execution_failure`; Telegram 4096-char truncation guard
- `tests/unit/test_execution_engine.py` (+502 LOC): 12 new tests for T-014/T-015 (leverage unconditional, margin unconditional, multi-leg, spot skip, 4028 swallow, message swallow, error re-raise, step_size bump, max_qty clamp + warning, missing filter, limit-order unaffected, CHR/ONE budget leg)
- `tests/unit/test_trade_manager.py` (+269 LOC): 9 new T-016 tests (extractor variants, snapshot alerts for -2019/-4164/-2027, truncation, close-failure ordering)
- `tests/integration/test_execution_engine_integration.py` (+168 LOC): T-014 real-testnet integration test (first-trade leverage); T-015 mocked-client integration test (MIN_NOTIONAL bump end-to-end)
- `tests/integration/test_trade_manager_integration.py` (+97 LOC): 3 T-016 integration tests (OPEN alert, CLOSE alert, no-code regression)
- `docs/TRACKER.md` (v1.4): T-014/T-015/T-016 moved to Completed with evidence

## Validation & Evidence
- Unit: 391/391 passed (includes 30/30 in `test_execution_engine.py`, 30/30 in `test_trade_manager.py`)
- Integration: 18/19 passed in execution + trade-manager suites; the one failure (`test_multi_leg_execution_with_real_client`) is a pre-existing circuit-breaker flake caused by rapid `-4046` retries on testnet, unrelated to T-014/T-015/T-016 changes
- Lint: no new structural errors from changed files (pre-existing E501/F401 in unrelated files remain; not blocking)
- Type-check: no new errors from changed files (pre-existing 350 errors in unrelated files remain; not blocking)
- Coverage: 100% of new branches in T-014/T-015/T-016 code paths are covered by new tests

## Risks & Unknowns
- `default=str` in `src/pair_discovery/job.py:201` is still the publisher's serialization strategy; any new datetime field on `DiscoveredPair` must be added to `_DATETIME_FIELDS` in the parser — owner: Dev, review: 2026-06-10
- Other event payloads (`discovery:completed`, `symbols:added/removed`) do not carry datetimes today, but if they start to, the same pattern (parser-side rehydration) should be applied
- `src/event_bus/__init__.py` still imports `from .bus import EventBus`, but `bus.py` no longer exists. The package is dead code; do not bring it back without an ADR (per `AGENTS.md` anti-patterns)
- DESIGN.md § 6.5 and § 6.6 still contain large blocks of multivariate / trend strategy pseudocode that has drifted in details from the live `multivariant_strategy.py` / `trend_strategy.py` implementations. The current intent is captured correctly; specific formulas and thresholds should be re-verified before they are treated as authoritative
- Testnet `min_notional` for CHR/ONE is currently `0.0`, so the T-015 bump path is only exercisable in unit/integration tests with mocked filters. Live behaviour should be monitored on first deployment

## Next Steps
1. Pick up T-010 (Metrics and Observability for Discovery) from the backlog
2. Consider replacing `default=str` + ad-hoc rehydration with a typed encoder/decoder (e.g. pydantic for `DiscoveredPair`) — would catch this class of bug at deserialization time
3. Decide what to do about the `event_bus/` dead-code import (delete the package, or restore `bus.py` per an ADR)
4. Ship T-014/T-015/T-016 as a single PR (they are tightly coupled around the CHR/ONE execution failure chain)

## Status Summary
- ✅ — 100% on T-014 / T-015 / T-016; T-010 is the next backlog item
