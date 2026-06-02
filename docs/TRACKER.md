# tracker.md

**Version:** 1.0
**Last updated:** 2026-05-24
**Status:** Active task tracking — single source of truth for work items

---

## Purpose

This document tracks all tasks for pair discovery and dynamic pair management. It's the primary reference for "what needs to be done" and is updated continuously throughout implementation.

---

## Status Glyphs (Use These)

⚪ **Not started** — Task defined but not yet begun
🔵 **In progress** — Actively being worked on
✅ **Done** — Completed and meets acceptance criteria
⚠️ **Blocked** — Cannot proceed, needs intervention

---

## Active Tasks

---

## T-012 — [bugfix] `pairs:updated` consumer crash: `unhashable type: 'list'`
- Owner: Dev
- Status: ✅ 100% | Dates: started 2026-06-02, completed 2026-06-02
- Scope: `src/streams/listeners.py`, `src/runner.py`, `tests/unit/test_listeners.py`
- Design: design.md §6 Pair Update (documents `pair` as a JSON array; type must be restored on the consumer side)
- Acceptance criteria:
  - Root cause: `DiscoveredPair.pair` is typed as `tuple[str, str]` but JSON round-trips it as `list`; `update_pairs` then fails at `discovered_set.add(pair)` (src/strategies/pair_strategy.py:505) ✅
  - Add a dedicated parser `parse_discovered_pairs_event` in `src/streams/listeners.py` that converts the `pair` list back to a tuple ✅
  - Wire the new parser in `src/runner.py` for the `pairs:updated` stream ✅
  - Unit tests for the new parser covering: list→tuple conversion, tuple pass-through, multiple pairs, missing `pairs` key, missing `pair` field, non-list value, hashability invariant ✅
- Evidence:
  - `src/streams/listeners.py:64-83` — new parser
  - `src/runner.py:29, 249-256` — wiring
  - `tests/unit/test_listeners.py` — 7/7 tests passing
- Dependencies: None
- Notes:
  - Follow-up (deferred): `expires_at` / `discovered_at` are also serialized as ISO strings via `default=str` in `job.py:201` and not re-parsed on the consumer side. Same parser or a follow-up ADR should restore `datetime` types. Not the cause of this crash.

---

## T-009 — [docs] ADR-003: Auto-Discovery vs Manual Discovery
- Owner: Dev
- Status: ✅ 100% | Dates: started 2026-05-24, completed 2026-05-24
- Scope: docs/adrs/
- Design: N/A
- Acceptance criteria:
  - Document why both modes are supported
  - Document safety guards for auto-discovery (filter thresholds, max pairs)
  - Document notification requirements
- Evidence: ADR file in docs/adrs/adr-003-auto-discovery.md
- Dependencies: None
- Notes: Keep it concise

---

## Backlog (Not Started)

---

## T-010 — [feature] Metrics and Observability for Discovery
- Owner: Dev
- Status: ⚪ 0% | Dates: planned start TBD
- Scope: scope.md § Observability
- Design: design.md § Metrics
- Acceptance criteria:
  - `pair_discovery_scans_total` counter
  - `pair_discovery_pairs_found` gauge
  - `pair_strategy_active_pairs` gauge
  - `pair_strategy_expired_pairs` gauge
  - Strategy metrics endpoint includes discovery metadata
- Evidence: [Will be added when started]
- Dependencies: T-001, T-002
- Notes: Prometheus metrics, can be done in parallel with T-005

---

## T-011 — [feature] Integration Tests for Discovery Flow
- Owner: Dev
- Status: ✅ 100% | Dates: started 2026-05-24, completed 2026-05-24
- Scope: scope.md § Testing
- Design: design.md § Test strategy
- Acceptance criteria:
  - Mock exchange REST with synthetic OHLCV ✅
  - Full flow: trigger discovery → select pairs → verify strategy update ✅
  - Verify expiry blocks entries but allows exits ✅
  - Verify auto-discovery triggers and notifies ✅
- Evidence:
  - `tests/integration/test_pair_discovery_integration.py` — 13/13 tests passing
  - Tests cover: discovery engine, strategy update, expiry blocking, expiry allowing exits, runner orchestration, auto-scheduler trigger, auto-scheduler no-trigger, scheduler no-pairs, end-to-end discovery→update, end-to-end expiry cycle
- Dependencies: T-005, T-006
- Notes: Fixed circular import auto_scheduler ↔ runner via TYPE_CHECKING guard

---

## Completed Tasks

---

## T-001 — [feature] Pair Discovery Engine
- Owner: Dev
- Status: ✅ 100% | Dates: started 2026-05-24, completed 2026-05-24
- Scope: scope.md § Dynamic pair discovery
- Design: design.md § Pair Discovery
- Acceptance criteria:
  - `PairDiscoveryEngine.discover()` returns ranked `list[DiscoveredPair]` from a universe of symbols ✅
  - Computes correlation, ADF p-value, half-life, and current z-score per pair ✅
  - Filters by configurable thresholds (min_correlation, max_adf_pvalue, min/max_half_life) ✅
  - Ranks by composite score: `correlation * (1 - adf_pvalue) / half_life` ✅
  - Fetches historical OHLCV via REST in parallel with rate limiting ✅
  - Unit tests with synthetic data: known cointegrated pair passes filters, random pair fails ✅
- Evidence:
  - `src/pair_discovery/engine.py` — discovery implementation
  - `src/pair_discovery/models.py` — DiscoveredPair, DiscoveryConfig
  - `tests/unit/test_pair_discovery.py` — 32/32 tests passing
- Dependencies: None
- Notes: Added `statsmodels` dependency for ADF test

---

## T-002 — [feature] Strategy Runtime Pair Updates + Expiry
- Owner: Dev
- Status: ✅ 100% | Dates: started 2026-05-24, completed 2026-05-24
- Scope: scope.md § Dynamic pair management
- Design: design.md § Strategy pair lifecycle
- Acceptance criteria:
  - `PairsStrategy.update_pairs(discovered_pairs)` replaces active pairs and sets expiry ✅
  - `_should_open_position()` returns `None` for expired pairs ✅
  - Existing positions on expired pairs still process exits normally ✅
  - New symbols get `PriceTracker` and consumer callback registered ✅
  - `get_metrics()` reports active_pairs, expired_pairs, discovery_metadata ✅
- Evidence:
  - `src/strategies/pair_strategy.py` — update_pairs(), pair_expiry, PairSourceConfig
  - 50/50 strategy tests passing
- Dependencies: T-001
- Notes: Consumer group handling for new streams uses duck-typing via `ensure_stream_registered()`

---

## T-003 — [feature] Market Collector Symbol Updates
- Owner: Dev
- Status: ✅ 100% | Dates: started 2026-05-24, completed 2026-05-24
- Scope: scope.md § Market data ingestion
- Design: design.md § Collector reconfiguration
- Acceptance criteria:
  - `MarketDataCollector.add_symbols()` adds new symbols and reconnects WebSocket ✅
  - `MarketDataCollector.update_symbols()` replaces symbol list and reconnects ✅
  - Brief disconnection (< 5s) is acceptable; no data loss for existing symbols ✅
- Evidence:
  - `src/market_collector/collector.py` — add_symbols(), remove_symbols(), update_symbols()
  - Also fixed bug: `self.symbols` → `self.config.symbols` in get_metrics()
- Dependencies: None
- Notes: WebSocket restart is brief; price trackers retain history

---

## T-004 — [feature] Runner Discovery Orchestration
- Owner: Dev
- Status: ✅ 100% | Dates: started 2026-05-24, completed 2026-05-24
- Scope: scope.md § Runner orchestration
- Design: design.md § Discovery lifecycle
- Acceptance criteria:
  - `Runner.discover_pairs()` runs discovery engine and returns ranked pairs ✅
  - `Runner.update_strategy_pairs()` updates strategy + collector + preloads OHLCV ✅
  - Logs confirmation with pair list and expiry times ✅
  - Sends Telegram notification when `notify=True` ✅
- Evidence:
  - `src/runner.py` — discover_pairs(), update_strategy_pairs()
- Dependencies: T-001, T-002, T-003
- Notes: None

---

## T-005 — [feature] Telegram Bot Discovery Flow
- Owner: Dev
- Status: ✅ 100% | Dates: started 2026-05-24, completed 2026-05-24
- Scope: scope.md § Telegram bot UX
- Design: design.md § Telegram discovery UI
- Acceptance criteria:
  - "🔍 Discover Pairs" button in main keyboard ✅
  - Multi-step flow: universe selection → lookback selection → scanning → pair selection → confirmation ✅
  - Results show ranked pairs with ☑/☐ toggle buttons ✅
  - "✅ Use Selected" calls `runner.update_strategy_pairs()` ✅
  - "🔄 Rescan" repeats with same params ✅
  - "🤖 Auto: ON/OFF" toggle in results screen ✅
  - Flow state stored per chat_id in `DiscoveryState` ✅
- Evidence:
  - `src/telegram_bot/discovery_state.py` — session state machine
  - `src/telegram_bot/discovery_handlers.py` — full flow handlers
  - `src/telegram_bot/keyboards.py` — discovery keyboards
  - `src/telegram_bot/bot.py` — command/button registration
  - `src/telegram_bot/handlers.py` — callback routing
- Dependencies: T-004
- Notes: Top-K by volume uses placeholder (fetches all USDT pairs, takes first K); proper volume ranking is TODO

---

## T-006 — [feature] Auto-Discovery Background Scheduler
- Owner: Dev
- Status: ✅ 100% | Dates: started 2026-05-24, completed 2026-05-24
- Scope: scope.md § Auto-discovery
- Design: design.md § Auto-discovery scheduler
- Acceptance criteria:
  - `AutoDiscoveryScheduler` runs background task checking expiry every 15 min ✅
  - When all pairs expired, triggers `discover_pairs()` + `update_strategy_pairs()` automatically ✅
  - Auto-selects top `max_auto_pairs` by score without user confirmation ✅
  - Sends Telegram notification with discovered pairs and expiry times ✅
  - Configurable via `pair_source.auto_select`, `max_auto_pairs`, `auto_select_lookback_days` ✅
- Evidence:
  - `src/pair_discovery/auto_scheduler.py` — scheduler implementation
  - `src/runner.py` — auto-scheduler init in start()/stop()
- Dependencies: T-004, T-005
- Notes: Handles case where discovery finds no valid pairs (sends retry notification)

---

## T-007 — [docs] ADR-001: Pair Discovery Algorithm Choice
- Owner: Dev
- Status: ✅ 100% | Dates: started 2026-05-24, completed 2026-05-24
- Scope: docs/adrs/
- Design: N/A
- Acceptance criteria:
  - Document why correlation + ADF + half-life was chosen over alternatives ✅
  - Document ranking formula rationale ✅
  - Document filter threshold defaults and how they were chosen ✅
- Evidence: `docs/adrs/adr-001-pair-discovery-algorithm.md`
- Dependencies: None
- Notes: One page, references Gatev et al. (2006), Vidyamurthy (2004), Chan (2013)

---

## T-008 — [docs] ADR-002: Runtime Pair Update Strategy
- Owner: Dev
- Status: ✅ 100% | Dates: started 2026-05-24, completed 2026-05-24
- Scope: docs/adrs/
- Design: N/A
- Acceptance criteria:
  - Document why strategy mutation was chosen over strategy restart ✅
  - Document WebSocket reconnect tradeoff for market collector ✅
  - Document consumer group handling for new streams ✅
  - Document expiry model (lookback-based vs half-life-based) ✅
- Evidence: `docs/adrs/adr-002-runtime-pair-updates.md`
- Dependencies: None
- Notes: References design.md § Pair Discovery

---

## Task Numbering

**Current highest number:** T-012
**Next task:** T-013

---

## Changelog

| Date       | Changes                          | Author |
|------------|----------------------------------|--------|
| 2026-05-24 | Initial tracker created          | Dev    |
| 2026-05-24 | T-001 through T-009 completed    | Dev    |
| 2026-05-24 | T-011 integration tests passing  | Dev    |
| 2026-06-02 | T-012 pairs:updated unhashable fix | Dev  |
|            |                                  |        |

---

## Relationship to Other Documents

- **scope.md** — Tasks align with pair discovery goals
- **design.md** — Tasks reference design sections for technical context
- **handoff.md** — Active tasks appear in handoff Context Snapshot
- **methodology.md §5** — Task format and acceptance criteria rules
- **PR descriptions** — Link to tracker task numbers for traceability
