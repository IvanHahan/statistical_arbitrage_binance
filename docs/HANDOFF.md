# handoff.md (canonical schema v1.1)

## Context Snapshot
- `subscribed_symbols` has been renamed to `symbols` everywhere (`TickListener`, all strategies, `RiskManager`). Every component now uses exactly one interface name.
- `SymbolEventListener` removed from `BaseStrategy`. Strategies no longer listen to `symbols:added/removed` from `SymbolRegistry`.
- `PairsStrategy` is fully self-contained: it computes `symbols` from its pairs, and registers/unregisters its own tick callbacks via `_sync_symbol_callbacks()`. No SymbolRegistry coupling.
- `TrendStrategy` registers tick callbacks directly in `start_listening()` and unregisters in `stop_listening()`. No SymbolRegistry coupling.
- `MarketDataCollector` queries strategies for symbols via `get_active_symbols()` which reads `strategy.symbols`.
- `RiskManager` consumes unified `market_data:all` stream; lazy tracker creation in `on_tick`.
- Runner does not register `symbols:added/removed` callbacks for ANY strategy, and does not call `strategy.on_symbols_added()` during bootstrap.
- 420+ unit tests pass.

## Active Task(s)
- *None.* T-017 (architectural refactoring: dynamic symbol discovery + unified stream) and the follow-up strategy decoupling are complete. Next backlog item is T-010 (Metrics and Observability for Discovery).

## Decisions Made
- Unified on `symbols` as the single canonical interface for "what symbols does this component want tick data for". `subscribed_symbols` is deleted everywhere. This resolves the naming confusion where `TrendStrategy` had `self.symbols` (a list attribute) while `PairsStrategy` had `subscribed_symbols` (a property).
- Strategies command the collector, not the other way around. Each strategy is responsible for registering/unregistering its own tick callbacks based on its internal symbol state. `SymbolRegistry` still exists for `MarketCollector` and `RiskManager` immediate updates, but strategies are decoupled from it.
- `PairsStrategy._sync_symbol_callbacks()` is idempotent: it computes the delta between `self.symbols` (from all pairs) and `self.price_trackers.keys()`, then registers new ones and unregisters removed ones. Called after every pair-changing operation (`_load_pairs`, `update_pairs`, `on_position_closed`, `on_symbols_untradeable`).
- `TrendStrategy.start_listening()` registers callbacks for all `self._configured_symbols` before starting the consumer. `stop_listening()` unregisters them before stopping.
- `BaseStrategy` no longer inherits `SymbolEventListener`. The mixin provided no-op defaults that were never needed by strategies themselves; only `MarketCollector` and `RiskManager` actually react to symbol registry changes.

## Changes Since Last Session
- `src/streams/listeners.py` (+0/-3 LOC): `TickListener.subscribed_symbols` → `TickListener.symbols`
- `src/strategies/base_strategy.py` (+0/-10 LOC): removed `SymbolEventListener` from bases; removed `on_symbols_added` / `on_symbols_removed`
- `src/strategies/pair_strategy.py` (+25/-60 LOC): removed `SymbolEventListener` coupling; removed `on_symbols_added` / `on_symbols_removed`; implemented `symbols` property; added `_sync_symbol_callbacks()`, `_unregister_symbol()`; wired sync into `_load_pairs()`, `update_pairs()`, `on_position_closed()`, `on_symbols_untradeable()`
- `src/strategies/trend_strategy.py` (+15/-40 LOC): renamed `self.symbols` → `self._configured_symbols`; removed `on_symbols_added` / `on_symbols_removed`; `start_listening()` now registers callbacks directly; `stop_listening()` unregisters; implemented `symbols` property
- `src/strategies/multivariant_strategy.py` (+2/-4 LOC): removed `subscribed_symbols`; implemented `symbols` property
- `src/risk_manager/manager.py` (+2/-6 LOC): renamed `_subscribed_symbols` → `_symbols`; `subscribed_symbols` property → `symbols`
- `src/market_collector/collector.py` (+0/-1 LOC): `strategy.subscribed_symbols` → `strategy.symbols`
- `src/runner.py` (+0/-15 LOC): removed SymbolRegistry callback registration for all strategies; removed `strategy.on_symbols_added()` bootstrap call; updated `subscribed_symbols` → `symbols`
- `tests/unit/test_risk_manager.py` (+0/-2 LOC): `_subscribed_symbols` → `_symbols`
- `tests/unit/test_market_collector_rediscovery.py` (+0/-4 LOC): `subscribed_symbols` → `symbols`
- `tests/integration/test_pair_discovery_integration.py` (+0/-3 LOC): removed explicit `on_symbols_added` call (now handled by `update_pairs` → `_sync_symbol_callbacks`)

## Validation & Evidence
- Unit: 420/420 passed (confirmed by user run)
- No new mypy errors introduced in changed files (pre-existing 350+ errors in unrelated files remain)
- Lint: user will run flake8 separately

## Risks & Unknowns
- `SymbolRegistry` still publishes `symbols:added/removed` and `MarketCollector` / `RiskManager` still listen. If we want to fully eliminate SymbolRegistry, MarketCollector could rely solely on scheduled `restart()` and RiskManager already listens to `market_data:all`. This would be a follow-up cleanup.
- `PairsStrategy._sync_symbol_callbacks()` is async but called from `_load_pairs()` which is fired as a background task in `start_listening()`. There is a brief window where the consumer is running but callbacks haven't been registered yet. This is acceptable for now but could be tightened by awaiting `_load_pairs()` in `runner.start_strategy()` before calling `start_listening()`.
- `TrendStrategy` now creates ALL price trackers and registers ALL callbacks in `start_listening()`. If a strategy is configured with many symbols, this could be slow. Consider lazy creation (like RiskManager) if this becomes an issue.
- `LLMStrategy` inherits from `TrendStrategy` and gets the new self-managed callback behavior automatically.

## Next Steps
1. Pick up T-010 (Metrics and Observability for Discovery) from the backlog
2. Consider fully removing `SymbolRegistry` if MarketCollector's scheduled `restart()` proves sufficient
3. Ship T-017 as a PR (touches streams, all strategies, risk manager, collector, runner, and tests)

## Status Summary
- ✅ — T-017 complete: dynamic symbol discovery + unified stream + strategy self-management; T-010 is the next backlog item
