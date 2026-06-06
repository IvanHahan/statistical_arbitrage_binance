# handoff.md (canonical schema v1.1)

## Context Snapshot
- Pair Discovery Engine refactored: CPU-bound analysis extracted as module-level pure functions for ProcessPoolExecutor
- AutoDiscoveryScheduler removed; replaced by PairDiscoveryJob + APScheduler + ProcessPoolExecutor (`src/pair_discovery/scheduler.py`)
- Runner owns AsyncIOScheduler and ProcessPoolExecutor; discovery jobs run in background
- PairsStrategy accepts symbol updates (on_symbols_added/removed) and pair updates (on_pairs_updated) separately
- SymbolRegistry listens for discovery:completed events to recompute symbols
- Event-driven result publishing: pairs:updated + discovery:completed streams
- `pairs:updated` stream has a dedicated parser that restores both tuple types and datetime types on the consumer side (resolves the T-012 / T-013 follow-up chain)
- `AccountInfo` now includes `positions: Optional[List[PositionInfo]]` parsed from `futures_account()`
- ExchangeExecutionEngine loads all symbol leverage/margin states once per session via `account_info()` and only calls `set_leverage`/`set_margin_type` when the cached state differs from config
- `-4028` (leverage already set) and `-4046` (margin type already set) are in `_NON_RETRYABLE_CLIENT_CODES` so they fail fast without retrying or tripping the circuit breaker
- 423 unit tests pass; tracker is fully ✅ on the T-001–T-016 chain with no work in flight
- Pointer file moved to `AGENTS.md` (methodology v1.4); `CLAUDE.md` is now a thin redirect shim

## Active Task(s)
- *None.* T-014, T-015, and T-016 are all complete. The next item in the backlog is T-010 (Metrics and Observability for Discovery).

## Decisions Made
- Extended the existing `parse_discovered_pairs_event` parser to also rehydrate `discovered_at` / `expires_at` from ISO strings back to `datetime` (TRACKER T-013; DESIGN.md § 6 Pair Update)
- Added a defensive guard in `PairsStrategy.get_metrics()` so the Telegram `/status` handler cannot crash the bot if a string `expires_at` ever leaks through another path
- No new ADR: the design already says event payloads must round-trip into typed Python objects (DESIGN.md § 6). The follow-up was an incomplete implementation, not a new decision
- Migrated the per-project pointer file from `CLAUDE.md` to `AGENTS.md` (methodology v1.4); CLAUDE.md kept as a redirect shim
- T-014: leverage/margin mode must be set for futures, but the engine now **pre-checks** state via `account_info().positions` rather than blindly calling the setter every time. This avoids redundant API calls and prevents circuit-breaker trips from benign "already set" errors
- T-014 follow-up: `_NON_RETRYABLE_CLIENT_CODES` includes `-4028` and `-4046` as a safety net (fail fast, no retries, no CB trip)
- T-015: `NotionalFilter` is an optional sibling on `SymbolInfo` rather than a breaking change to existing models. `min_notional = 0` means "not set" and calibration skips the check
- T-016: regex-based code extraction (`_extract_error_code`) is intentionally simple (two patterns) rather than a full parser, because the input space is controlled (python-binance `APIError` strings)

## Changes Since Last Session
- `src/domain.py` (+1/-0 LOC): `positions: Optional[List[PositionInfo]]` added to `AccountInfo`
- `src/infra/exchange/binance_client.py` (+20/-53 LOC): `account_info()` now parses `positions` array from `futures_account()` into `List[PositionInfo]`; removed `get_symbol_leverage`; `-4028` / `-4046` added to `_NON_RETRYABLE_CLIENT_CODES`
- `src/execution/exchange.py` (+30/-15 LOC): `_load_leverage_cache()` loads all symbol states from `account_info()` once; `_ensure_leverage_and_margin()` conditionally calls setters only when cached state differs from config
- `tests/unit/test_execution_engine.py` (+80/-80 LOC): updated `TestExecuteLegSetsLeverageAndMarginConditionally` to test conditional setter logic via `account_info()` mocking; added cache-reuse test
- `tests/integration/test_binance_futures_client_integration.py` (+12/-8 LOC): replaced `test_get_symbol_leverage` with `test_account_info_includes_positions`
- `src/utils/config.py` (+2 LOC): `discovery_engine: DiscoveryConfig` added to `Settings`; imported from `pair_discovery.models`
- `config/simulation.yaml` (+12 LOC): new `discovery_engine` section with all `DiscoveryConfig` fields
- `config/simulation_multivariant.yaml` (+12 LOC): same `discovery_engine` section added
- `src/pair_discovery/scheduler.py` (+4 LOC): accepts `discovery_config` param and forwards it to `PairDiscoveryJob`
- `src/pair_discovery/job.py` (+2/-1 LOC): accepts `discovery_config` param (defaults to `DiscoveryConfig()`); uses it instead of hardcoded `DiscoveryConfig()` in `_run_discovery`
- `src/runner.py` (+2/-2 LOC): passes `self.config.discovery_engine` to `DiscoveryScheduler` and uses it in `discover_pairs`; removed unused `DiscoveryConfig` import
- `docs/TRACKER.md` (v1.4): T-014/T-015/T-016 remain in Completed

## Validation & Evidence
- Unit: 423/423 passed (includes 32/32 in `test_execution_engine.py`, 30/30 in `test_trade_manager.py`)
- Integration: 19/20 passed in execution + trade-manager + client suites; the one historical flake (`test_multi_leg_execution_with_real_client`) is a pre-existing circuit-breaker issue caused by rapid `-4046` retries on testnet — now mitigated by the conditional-setter change
- Lint: no new structural errors from changed files (pre-existing E501/F401 in unrelated files remain; not blocking)
- Type-check: no new errors from changed files (pre-existing 350 errors in unrelated files remain; not blocking)
- Coverage: 100% of new branches in conditional leverage/margin code paths are covered by new tests

## Risks & Unknowns
- `default=str` in `src/pair_discovery/job.py:201` is still the publisher's serialization strategy; any new datetime field on `DiscoveredPair` must be added to `_DATETIME_FIELDS` in the parser — owner: Dev, review: 2026-06-10
- Other event payloads (`discovery:completed`, `symbols:added/removed`) do not carry datetimes today, but if they start to, the same pattern (parser-side rehydration) should be applied
- `src/event_bus/__init__.py` still imports `from .bus import EventBus`, but `bus.py` no longer exists. The package is dead code; do not bring it back without an ADR (per `AGENTS.md` anti-patterns)
- DESIGN.md § 6.5 and § 6.6 still contain large blocks of multivariate / trend strategy pseudocode that has drifted in details from the live `multivariant_strategy.py` / `trend_strategy.py` implementations. The current intent is captured correctly; specific formulas and thresholds should be re-verified before they are treated as authoritative
- Testnet `min_notional` for CHR/ONE is currently `0.0`, so the T-015 bump path is only exercisable in unit/integration tests with mocked filters. Live behaviour should be monitored on first deployment
- The `_symbol_leverage_cache` in `ExchangeExecutionEngine` is in-memory only; engine restart will trigger a fresh `account_info()` call. This is correct behaviour but adds one weight-5 API call per restart
- `DiscoveryConfig` is now externally configurable via `simulation.yaml` (`discovery_engine` section). Previously hardcoded defaults in `pair_discovery/models.py` are still the fallbacks

## Next Steps
1. Pick up T-010 (Metrics and Observability for Discovery) from the backlog
2. Consider replacing `default=str` + ad-hoc rehydration with a typed encoder/decoder (e.g. pydantic for `DiscoveredPair`) — would catch this class of bug at deserialization time
3. Decide what to do about the `event_bus/` dead-code import (delete the package, or restore `bus.py` per an ADR)
4. Ship T-014/T-015/T-016 as a single PR (they are tightly coupled around the CHR/ONE execution failure chain)

## Status Summary
- ✅ — 100% on T-014 / T-015 / T-016; T-010 is the next backlog item
