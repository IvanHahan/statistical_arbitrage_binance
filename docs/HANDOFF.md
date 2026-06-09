# handoff.md (canonical schema v1.1)

## Context Snapshot
- MarketDataCollector no longer reads `symbols` from config; symbols are discovered dynamically at runtime
- Collector exposes `get_active_symbols()` which unions symbols from (a) active positions and (b) active strategies' `subscribed_symbols`
- Collector exposes `restart()` which rediscovers symbols and restarts the WS connection only when the set changes
- Runner wires `position_manager` and `strategies` into the collector, and schedules `restart()` via APScheduler on a configurable interval
- RiskManager now consumes a single unified stream `market_data:all` instead of per-symbol streams — subscribes once, never resubscribes/unsubscribes
- RiskManager lazily creates `PriceTracker` instances inside `on_tick` when a new symbol is seen
- `BaseStrategy` now declares `is_listening: bool = False` as a class attribute so mypy and callers can rely on it
- Removed `symbols` property from `BaseStrategy` to avoid shadowing `TrendStrategy.symbols` instance attribute; callers use `subscribed_symbols` instead
- 420+ unit tests pass; all changes are confined to collector, risk manager, runner, and their test suites

## Active Task(s)
- *None.* Architectural refactoring (T-017) is complete. Next backlog item is T-010 (Metrics and Observability for Discovery).

## Decisions Made
- Dropped `symbols` from `MarketCollectorConfig`; the config field was a static bootstrap list that became stale as soon as strategies or positions changed. Dynamic discovery is the single source of truth.
- Collector publishes ticks to both `market_data:{symbol}` (per-symbol, for backward compatibility with strategies) and `market_data:all` (unified, for RiskManager and any future global consumers).
- RiskManager no longer calls `consumer.register_callback` / `unregister_callback` in `add_symbols` / `remove_symbols`. It subscribes once to `market_data:all` in `_setup_handlers`. This eliminates a whole class of race conditions where symbol churn could leave orphan callbacks or miss ticks during re-subscription.
- `MarketDataCollector.restart()` is idempotent: if the symbol set hasn't changed, it does nothing (no WS teardown/reconnect).
- `DiscoveryScheduler` now receives an explicit `fallback_symbols` list instead of reading `self.config.market_collector.symbols` (which no longer exists).
- `BaseStrategy.is_listening` is a class attribute defaulting to `False`. Concrete strategies (Pairs, Multivariant, Trend, LLM) already set it in their `__init__`; the class attribute makes the field visible to mypy and to `MarketDataCollector.get_active_symbols()`.

## Changes Since Last Session
- `src/streams/listeners.py` (+1 LOC): added `MARKET_DATA_ALL = "market_data:all"` to `StreamKey`
- `src/strategies/base_strategy.py` (+1/-5 LOC): added `is_listening: bool = False` class attribute; removed `symbols` property that shadowed `TrendStrategy.symbols`
- `src/market_collector/collector.py` (+40/-15 LOC): dropped `symbols` from config usage; added `get_active_symbols()` and `restart()`; publishes to unified `market_data:all`; `symbols` is now a direct `List[str]` property defaulting to `[]`
- `src/risk_manager/manager.py` (+15/-30 LOC): removed per-symbol callback registration in `add_symbols`/`remove_symbols`; added lazy tracker creation in `on_tick`; metrics iterate over actual trackers; subscribes to `market_data:all` once
- `src/runner.py` (+15/-8 LOC): strategies created before collector so collector can reference them; `_bootstrap` calls `market_collector.restart()` after start; `_schedule` adds APScheduler job for collector restart; `_preload_ohlcv` accepts explicit symbols list; `discover_pairs` passes `fallback_symbols` to `DiscoveryScheduler`
- `tests/unit/test_risk_manager.py` (+20/-40 LOC): updated to use unified stream callback; removed per-symbol add/remove assertions
- `tests/unit/test_runner_market_collector_wiring.py` (+5/-3 LOC): updated mocks to reflect new constructor args
- `tests/unit/test_runner_symbol_cleanup.py` (+2/-2 LOC): updated to expect `restart()` call in bootstrap
- `tests/unit/test_market_collector_rediscovery.py` (+90 LOC): new test file covering `get_active_symbols()`, `restart()` idempotency, symbol set changes, and paused-strategy exclusion

## Validation & Evidence
- Unit: 420/420 passed (confirmed by user run)
- No new mypy errors introduced in changed files (pre-existing 350+ errors in unrelated files remain)
- Lint: user will run flake8 separately
- Coverage: new branches in `restart()`, `get_active_symbols()`, and lazy tracker creation are covered by new tests

## Risks & Unknowns
- `market_data:all` is a new stream key. If downstream consumers other than RiskManager start using it, volume could grow. Currently only RiskManager and tests consume it.
- RiskManager's lazy tracker creation means the first tick for a new symbol will create a tracker with an empty history. This is acceptable because trackers warm up quickly, and the alternative (pre-creating trackers for all possible symbols) would be wasteful.
- `MarketDataCollector.restart()` tears down and rebuilds the WS connection on symbol change. If symbols churn rapidly, this could cause brief gaps in tick ingestion. The rediscover interval should be set conservatively (default: 60s) to avoid thrashing.
- `DiscoveryScheduler` fallback symbols are now passed explicitly from `runner.py`. If `discover_pairs` is called without a universe, it falls back to an empty list. This is a change from the previous behavior where it fell back to `config.market_collector.symbols`. Review whether an empty fallback is the correct default.
- `TrendStrategy` sets `self.symbols = config.symbols` as an instance attribute. Removing the `symbols` property from `BaseStrategy` resolved the mypy/shadowing conflict, but callers must now use `subscribed_symbols` (a `Set[str]`) instead of `symbols` (a `List[str]`). All internal callers have been updated.

## Next Steps
1. Pick up T-010 (Metrics and Observability for Discovery) from the backlog
2. Consider adding a metric for `market_collector_symbol_set_size` so operators can observe symbol churn
3. Consider adding a metric for `risk_manager_price_tracker_count` to monitor lazy tracker growth
4. Ship T-017 as a PR (touches collector, risk manager, runner, and tests)

## Status Summary
- ✅ — T-017 architectural refactoring complete; T-010 is the next backlog item
