# handoff.md (canonical schema v1.1)

## Context Snapshot
- Pair Discovery Engine refactored: CPU-bound analysis extracted as module-level pure functions for ProcessPoolExecutor
- AutoDiscoveryScheduler removed; replaced by PairDiscoveryJob + APScheduler + ProcessPoolExecutor (`src/pair_discovery/scheduler.py`)
- Runner owns AsyncIOScheduler and ProcessPoolExecutor; discovery jobs run in background
- PairsStrategy accepts symbol updates (on_symbols_added/removed) and pair updates (on_pairs_updated) separately
- SymbolRegistry listens for discovery:completed events to recompute symbols
- Event-driven result publishing: pairs:updated + discovery:completed streams
- `pairs:updated` stream has a dedicated parser that restores both tuple types and datetime types on the consumer side (resolves the T-012 / T-013 follow-up chain)
- 363 unit tests pass; tracker is fully ✅ on the T-001–T-013 chain with no work in flight
- Pointer file moved to `AGENTS.md` (methodology v1.4); `CLAUDE.md` is now a thin redirect shim

## Active Task(s)
- *None.* T-012 and T-013 are both complete; the next item in the backlog is T-010 (Metrics and Observability for Discovery).

## Decisions Made
- Extended the existing `parse_discovered_pairs_event` parser to also rehydrate `discovered_at` / `expires_at` from ISO strings back to `datetime` (TRACKER T-013; DESIGN.md § 6 Pair Update)
- Added a defensive guard in `PairsStrategy.get_metrics()` so the Telegram `/status` handler cannot crash the bot if a string `expires_at` ever leaks through another path
- No new ADR: the design already says event payloads must round-trip into typed Python objects (DESIGN.md § 6). The follow-up was an incomplete implementation, not a new decision
- Migrated the per-project pointer file from `CLAUDE.md` to `AGENTS.md` (methodology v1.4); CLAUDE.md kept as a redirect shim

## Changes Since Last Session
- `src/streams/listeners.py` (+30/-10 LOC): added `from datetime import datetime` import, `_DATETIME_FIELDS` constant, `_parse_iso_datetime` helper, extended `parse_discovered_pairs_event` to rehydrate ISO string datetimes
- `src/strategies/pair_strategy.py` (+7/-1 LOC): `get_metrics()` `pair_expiry` now uses a `hasattr(value, "isoformat")` guard with `str()` fallback
- `tests/unit/test_listeners.py` (+70 LOC): 5 new tests for ISO datetime rehydration, pass-through, unparseable-string tolerance, missing-field tolerance
- `docs/TRACKER.md` (v1.2): destructive refresh — moved all ✅ to Completed, cleaned Backlog, added evidence notes for T-006/T-009/T-011, marked T-004/T-006 as superseded by the PairDiscoveryJob refactor
- `docs/SCOPE.md` (v1.1): destructive refresh — milestones M1–M9 all dated in the past, marked ✅, added a "Status snapshot" section
- `docs/DESIGN.md` (v2.3): destructive refresh — fixed stream key names in § 6, refreshed § 11 file structure to match the current tree, removed duplicate § 12 header row, renumbered § 2.5 placement, noted the `pairs:updated` parser convention in § 6
- `AGENTS.md` (new): canonical pointer file per methodology v1.4
- `CLAUDE.md` (v0): reduced to a one-line redirect to `AGENTS.md`

## Validation & Evidence
- Unit: 363/363 passed (includes 12/12 in `tests/unit/test_listeners.py`, 61/61 in `tests/unit/test_pair_strategy.py` + `tests/unit/test_multi_pair.py`)
- Lint: no new errors from changed files (pre-existing E501/F401 in unrelated files remain; not blocking)
- Type-check: no new errors from changed files (pre-existing 350 errors in unrelated files remain; not blocking)
- Coverage: 100% of new branches in the extended parser and the defensive guard are covered by the new tests
- Logs/artifacts: `pytest tests/unit/test_listeners.py -v` → 12 passed

## Risks & Unknowns
- `default=str` in `src/pair_discovery/job.py:201` is still the publisher's serialization strategy; any new datetime field on `DiscoveredPair` must be added to `_DATETIME_FIELDS` in the parser — owner: Dev, review: 2026-06-10
- Other event payloads (`discovery:completed`, `symbols:added/removed`) do not carry datetimes today, but if they start to, the same pattern (parser-side rehydration) should be applied
- `src/event_bus/__init__.py` still imports `from .bus import EventBus`, but `bus.py` no longer exists. The package is dead code; do not bring it back without an ADR (per `AGENTS.md` anti-patterns)
- DESIGN.md § 6.5 and § 6.6 still contain large blocks of multivariate / trend strategy pseudocode that has drifted in details from the live `multivariant_strategy.py` / `trend_strategy.py` implementations. The current intent is captured correctly; specific formulas and thresholds should be re-verified before they are treated as authoritative

## Next Steps
1. Pick up T-010 (Metrics and Observability for Discovery) from the backlog
2. Consider replacing `default=str` + ad-hoc rehydration with a typed encoder/decoder (e.g. pydantic for `DiscoveredPair`) — would catch this class of bug at deserialization time
3. Run `make test-integration` for the discovery flow now that T-012 + T-013 are both done
4. Decide what to do about the `event_bus/` dead-code import (delete the package, or restore `bus.py` per an ADR)

## Status Summary
- ✅ — 100% on the T-012 / T-013 bugfix chain; T-010 is the next backlog item
