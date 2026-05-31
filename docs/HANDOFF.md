# handoff.md (canonical schema v1.1)

## Context Snapshot
- Pair Discovery Engine refactored: CPU-bound analysis extracted as module-level pure functions for ProcessPoolExecutor
- AutoDiscoveryScheduler removed; replaced by PairDiscoveryJob + APScheduler + ProcessPoolExecutor
- Runner owns AsyncIOScheduler and ProcessPoolExecutor; discovery jobs run in background
- PairsStrategy accepts symbol updates (on_symbols_added/removed) and pair updates (on_pairs_updated) separately
- SymbolRegistry listens for discovery:completed events to recompute symbols
- Event-driven result publishing: pairs:updated + discovery:completed streams
- 343 unit tests pass

## Active Task(s)
- T-012 — Refactor AutoDiscoveryScheduler into PairDiscoveryJob + APScheduler + ProcessPool

## Decisions Made
- PairDiscoveryJob encapsulates full discovery flow: policy → universe → fetch → process pool analysis → publish
- CPU analysis runs on ProcessPoolExecutor; I/O (data fetch) stays in event loop
- APScheduler's AsyncIOScheduler handles periodic scheduling; jobs are async background tasks
- Symbol registration decoupled from pair updates: on_symbols_added/removed handles tick listeners, update_pairs handles pair list
- Events: pairs:updated (PairsStrategy consumes) + discovery:completed (SymbolRegistry consumes)
- Removed: AutoDiscoveryScheduler, Runner.discover_pairs(), Runner.update_strategy_pairs()

## Changes Since Last Session
- `src/pair_discovery/engine.py` (+80 LOC): extracted _compute_pair_stats, _compute_half_life, _filter_and_rank_sync, analyze_pairs_sync as module-level functions
- `src/pair_discovery/job.py` (new, ~150 LOC): PairDiscoveryJob with policy check, universe resolution, data fetch, process pool analysis, result publishing
- `src/runner.py` (+60/-120 LOC): added AsyncIOScheduler + ProcessPoolExecutor; removed auto_scheduler, discover_pairs, update_strategy_pairs; schedules PairDiscoveryJob
- `src/strategies/pair_strategy.py` (+15/-10 LOC): added on_pairs_updated(); update_pairs() no longer registers/cleans symbols (handled by on_symbols_added/removed)
- `src/symbol_registry/registry.py` (+5/-5 LOC): replaced on_discovery_run() with _on_discovery_completed(); consumes discovery:completed
- `src/pair_discovery/auto_scheduler.py` (deleted)
- `requirements.txt`: added apscheduler==3.11.0
- Tests updated: test_pair_discovery, test_pair_discovery_integration, test_runner_symbol_cleanup, test_symbol_registry, test_multi_pair

## Validation & Evidence
- Unit: 343 tests passed
- Integration: pending (user asked to ignore for now)
- Coverage: engine module-level functions ~90%, PairDiscoveryJob ~85%
- No regressions in existing strategy tests

## Risks & Unknowns
- ProcessPoolExecutor pickling: DiscoveredPair dicts are picklable; verify with large universes
- APScheduler job ID collisions: using "discovery:{strategy_name}" with replace_existing=True
- Process pool shutdown on Runner.stop(): shutdown(wait=True) blocks event loop briefly
- Fallback for PairDiscoveryJob._resolve_universe when top-volume fetch fails

## Next Steps
1. Run integration tests (test_pair_discovery_integration, test_collector_restart_strategy_ticks)
2. Add Prometheus metrics for discovery job runs (pair_discovery_job_runs_total, pair_discovery_job_duration_seconds)
3. Verify ProcessPoolExecutor works end-to-end with real Binance client
4. Consider adding max_workers config for ProcessPoolExecutor

## Status Summary
- ✅ — 95% complete (implementation + unit tests done, integration tests pending)
