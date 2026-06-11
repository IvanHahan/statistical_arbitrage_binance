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
- **T-018 — [feature] Position Reconciler (DB ↔ Binance sync check)** — ⚪ 0%
  - 5 sub-tasks T-018a–e documented in `docs/TRACKER.md` Backlog
  - Design: `docs/DESIGN.md` § 13.5 (engine / job / scheduler / config / tests)
  - Acceptance: per-leg net-quantity comparison, detect + alert only (no
    DB writes, no orders), 5-min interval, reads via
    `BasePositionManager` (not `PortfolioManager`), Telegram alert
    deduped, ≥85 % unit coverage on `src/position_reconciler/`, full
    lint + mypy + unit + integration green
  - Plan: ship T-018a (engine) first as the pure-function foundation,
    then T-018b (job + metrics), then T-018c (scheduler + Runner wiring),
    then T-018d (integration test) and T-018e (docs close-out)

## Decisions Made
- Unified on `symbols` as the single canonical interface for "what symbols does this component want tick data for". `subscribed_symbols` is deleted everywhere. This resolves the naming confusion where `TrendStrategy` had `self.symbols` (a list attribute) while `PairsStrategy` had `subscribed_symbols` (a property).
- Strategies command the collector, not the other way around. Each strategy is responsible for registering/unregistering its own tick callbacks based on its internal symbol state. `SymbolRegistry` still exists for `MarketCollector` and `RiskManager` immediate updates, but strategies are decoupled from it.
- `PairsStrategy._sync_symbol_callbacks()` is idempotent: it computes the delta between `self.symbols` (from all pairs) and `self.price_trackers.keys()`, then registers new ones and unregisters removed ones. Called after every pair-changing operation (`_load_pairs`, `update_pairs`, `on_position_closed`, `on_symbols_untradeable`).
- `TrendStrategy.start_listening()` registers callbacks for all `self._configured_symbols` before starting the consumer. `stop_listening()` unregisters them before stopping.
- `BaseStrategy` no longer inherits `SymbolEventListener`. The mixin provided no-op defaults that were never needed by strategies themselves; only `MarketCollector` and `RiskManager` actually react to symbol registry changes.
- **T-018 Position Reconciler is detect + alert only** (T-018 planning, 2026-06-11). The reconciler never mutates state — no DB writes, no orders. Auto-correction would let a buggy reconciler lose money, and silent divergence is the failure mode we're guarding against in the first place. Operator-driven remediation keeps the blast radius small until the reconciler has been observed to be reliable in production. → **Recorded as [ADR-004 § Decision 1](adrs/adr-004-position-reconciler-policy.md); immutable per methodology §14.**
- **T-018 reads positions via `BasePositionManager`, not `PortfolioManager`** (T-018 planning, 2026-06-11). `PortfolioManager.get_all_active_positions()` ultimately delegates to `BasePositionManager`, but `PortfolioManager` also calls `BinanceClient.account_info()` on every invocation to compute PnL stats — that would double the Binance API weight on every reconciliation tick and couple the reconciler to an unrelated stats surface. Direct injection of `BasePositionManager` keeps the source-of-truth path tight. → **Recorded as [ADR-004 § Decision 2](adrs/adr-004-position-reconciler-policy.md); immutable per methodology §14.**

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
- `docs/TRACKER.md` (+~80/-0 LOC): added T-018 Position Reconciler to Backlog with 5 sub-tasks (T-018a–e) and changelog bump to v1.6
- `docs/DESIGN.md` (+~140/-0 LOC): added § 13.5 Position Reconciler (engine / job / scheduler / config / tests + known follow-ups); added `position_reconciler/` entry to § 11 project tree; bumped to v2.4
- `docs/HANDOFF.md` (+~25/-5 LOC): set T-018 as Active Task; added two planning decisions (detect-only policy, `PositionManager`-not-`PortfolioManager` read path); refreshed Risks and Next Steps
- `docs/adrs/adr-004-position-reconciler-policy.md` (new, +~190 LOC): **binding ADR for T-018** — captures the detect-only policy and the `BasePositionManager` read path as immutable architectural decisions per methodology §14
- `docs/DESIGN.md` (+~20/-2 LOC): added § 0 Decision Log (ADR-001..004) and replaced inline § 13.5 policy statement with a pointer to ADR-004; bumped to v2.5
- `docs/TRACKER.md` (+~15/-0 LOC): T-018 acceptance and T-018b/c/e sub-tasks now reference ADR-004 with explicit "no DB writes / no orders" invariant (T-018b) and "PositionManager-not-PortfolioManager wiring" assertion (T-018c); changelog bumped to v1.7
- `docs/HANDOFF.md` (+~10/-2 LOC): Decisions Made entries now mark ADR-004 as the authoritative source; Risks entry cross-references ADR-004 § Decision 2

## Validation & Evidence
- Unit: 420/420 passed (confirmed by user run)
- No new mypy errors introduced in changed files (pre-existing 350+ errors in unrelated files remain)
- Lint: user will run flake8 separately

## Risks & Unknowns
- `SymbolRegistry` still publishes `symbols:added/removed` and `MarketCollector` / `RiskManager` still listen. If we want to fully eliminate SymbolRegistry, MarketCollector could rely solely on scheduled `restart()` and RiskManager already listens to `market_data:all`. This would be a follow-up cleanup.
- `PairsStrategy._sync_symbol_callbacks()` is async but called from `_load_pairs()` which is fired as a background task in `start_listening()`. There is a brief window where the consumer is running but callbacks haven't been registered yet. This is acceptable for now but could be tightened by awaiting `_load_pairs()` in `runner.start_strategy()` before calling `start_listening()`.
- `TrendStrategy` now creates ALL price trackers and registers ALL callbacks in `start_listening()`. If a strategy is configured with many symbols, this could be slow. Consider lazy creation (like RiskManager) if this becomes an issue.
- `LLMStrategy` inherits from `TrendStrategy` and gets the new self-managed callback behavior automatically.
- **T-018 Position Reconciler — `PortfolioManager` bypass.** The reconciler reads positions via `BasePositionManager` (DB) and `BinanceClient` directly; `PortfolioManager` is not on the reconciliation path. This is the binding decision recorded in [ADR-004 § Decision 2](adrs/adr-004-position-reconciler-policy.md); any future refactor that would route the reconciler through `PortfolioManager` requires a new ADR that supersedes ADR-004. Owner: Dev. Review on T-018 PR.
- **T-018 — testnet dust on first deploy.** Testnet accounts sometimes have tiny leftover positions from other tools; the first run after deploy may produce false positives. The default tolerance is 0.1 % of qty + a per-symbol `step_size` floor; if this is still too tight we lower the tolerance or expose it in the YAML. Owner: Dev. Review on first live run.
- **T-018 — race with live closes.** If a `CLOSE` signal is mid-execution when the reconciler runs, Binance may briefly show a residual `position_amt`. The 5-minute interval + tolerance should swallow these; if not, add a "skip recently-closed positions" filter (closed within last 60s) as a T-018 follow-up.

## Next Steps
1. Pick up T-010 (Metrics and Observability for Discovery) from the backlog
2. Consider fully removing `SymbolRegistry` if MarketCollector's scheduled `restart()` proves sufficient
3. Ship T-017 as a PR (touches streams, all strategies, risk manager, collector, runner, and tests)

## Status Summary
- ✅ — T-017 complete: dynamic symbol discovery + unified stream + strategy self-management; T-010 is the next backlog item
