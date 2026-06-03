# tracker.md

**Version:** 1.3
**Last updated:** 2026-06-03
**Status:** Active task tracking — single source of truth for work items

---

## Purpose

This document tracks all tasks for the trading bot, their acceptance criteria, status, owners,
and evidence of completion. It's the primary reference for "what needs to be done" and is updated
continuously throughout implementation.

---

## Status Glyphs (Use These)

⚪ **Not started** — Task defined but not yet begun
🔵 **In progress** — Actively being worked on
✅ **Done** — Completed and meets acceptance criteria
⚠️ **Blocked** — Cannot proceed, needs intervention

---

## Active Tasks

> Per the tracker template: ≤3 in-progress tasks per person.
> Currently no work is in flight — see Backlog for the next pickup.

---

## Backlog (Not Started)

---

## T-014 — [bugfix] Set leverage/margin mode unconditionally on first trade of a symbol
- Owner: Dev
- Status: ⚪ 0% | Dates: planned start TBD
- Scope: docs/SCOPE.md § In Scope (execution engine / atomic multi-leg)
- Design: docs/DESIGN.md § 2.3 Execution Engine
- Root cause: `ExchangeExecutionEngine._execute_leg` at `src/execution/exchange.py:91-100` only
  calls `set_leverage` / `set_margin_type` when `pos_info` is non-`None`. On a fresh symbol
  `get_position_info` returns `None`, so the symbol keeps the testnet default of `1x` and a
  "150 USD" leg needs 150 USD of initial margin. The user-visible failure is
  `APIError(code=-2019): Margin is insufficient.` after 3 retries.
- Acceptance criteria:
  - [ ] `_execute_leg` calls `set_leverage` and `set_margin_type` unconditionally for futures
  - [ ] Idempotency preserved: re-setting the same value is a no-op (Binance `-4046` already
        swallowed by `set_margin_type`; add the same swallow to `set_leverage` if needed)
  - [ ] Unit test: `_execute_leg` against an account with no existing position still applies the
        configured `leverage_ratio` and `margin_mode` for that leg
  - [ ] `scripts/diag_pairs_margin.py` re-run: CHR first-order proceeds at the configured
        leverage (no longer at the account default)
- Evidence: TBD
- Dependencies: none
- Notes: Diagnostic evidence in `scripts/diag_pairs_margin.py` (testnet run 2026-06-03). See
  HANDOFF.md Risks for the testnet-specific per-symbol position cap that may still cap CHR.

## T-015 — [bugfix] Honour `MIN_NOTIONAL` in `_calibrate_order`
- Owner: Dev
- Status: ⚪ 0% | Dates: planned start TBD
- Scope: docs/SCOPE.md § In Scope (execution engine / atomic multi-leg)
- Design: docs/DESIGN.md § 2.3 Execution Engine
- Root cause: `ExchangeExecutionEngine._calibrate_order` at `src/execution/exchange.py:197-247`
  only applies `LOT_SIZE.step_size` and `PRICE_FILTER.tick_size`. It never reads
  `MIN_NOTIONAL` / `NOTIONAL` filters, so a calibrated qty can fall under the exchange's
  5 USDT minimum (CHR ≈ $0.02, ONE ≈ $0.0018). The order is rejected with `-4164`, which is
  not in `_NON_RETRYABLE_CLIENT_CODES`, so it retries 3× before bubbling up as a generic
  "futures_create_order failed" — and the Telegram alert only shows the human message.
- Acceptance criteria:
  - [ ] `SymbolInfo` (or a sibling model) carries `min_notional`, `apply_to_market`,
        `avg_price_mins` parsed from the `MIN_NOTIONAL` / `NOTIONAL` filter
  - [ ] `BinanceClient.get_symbol_info` populates the new fields from exchange info
  - [ ] `_calibrate_order` enforces `qty * price >= min_notional` for market orders by bumping
        `qty` to `ceil(min_notional / price / step_size) * step_size`, re-clamped to `max_qty`
  - [ ] Unit tests: bump respects `step_size`, bump respects `max_qty` (clamp + log warning),
        `MIN_NOTIONAL` missing → no change, limit-order path unaffected, leg-budget sized
        CHR/ONE order no longer returns `-4164`
  - [ ] Diagnostic re-run: production-sized CHR/ONE legs no longer hit `-4164`
- Evidence: TBD
- Dependencies: none
- Notes: For testnet the minimum is 5 USDT; live may differ. Treat `min_notional = 0` as "not
  set" and skip the check.

## T-016 — [bugfix] Surface Binance error code in Telegram open/close failure alert
- Owner: Dev
- Status: ⚪ 0% | Dates: planned start TBD
- Scope: docs/SCOPE.md § In Scope (operator UI via Telegram bot)
- Design: docs/DESIGN.md § 8 Error Handling
- Root cause: `_notify_execution_failure` at `src/trade_manager.py:335-369` puts the raw
  exception string into the Telegram message but drops the numeric `code=` that distinguishes
  `-2019` (margin) from `-4164` (min notional) from `-2027` (per-symbol cap) from `-1111`
  (precision). The current alert is `Error: Margin is insufficient.` — the user has no way
  to tell which family of bug they just hit.
- Acceptance criteria:
  - [ ] `_notify_execution_failure` extracts the `code=-XXXX` token from `result.error` and
        appends it to the message (e.g. `Error: Margin is insufficient. [code=-2019]`)
  - [ ] Regex handles `APIError(code=-2019)`, plain `-2019`, and missing code (no suffix, no
        crash)
  - [ ] Final message length stays under Telegram's 4096 char limit (assert in test)
  - [ ] All existing `_notify_execution_failure` tests still pass
  - [ ] Snapshot test for the full alert body for at least the three codes above
- Evidence: TBD
- Dependencies: none
- Notes: Pure UX/observability; smallest of the three fixes. Safe to ship independently.

---

## T-010 — [feature] Metrics and Observability for Discovery
- Owner: Dev
- Status: ⚪ 0% | Dates: planned start TBD
- Scope: scope.md § Observability
- Design: design.md § 13 Observability
- Acceptance criteria:
  - `pair_discovery_scans_total` counter
  - `pair_discovery_pairs_found` gauge
  - `pair_strategy_active_pairs` gauge
  - `pair_strategy_expired_pairs` gauge
  - Strategy metrics endpoint includes discovery metadata
- Evidence: [Will be added when started]
- Dependencies: T-001 ✅, T-002 ✅
- Notes: Prometheus metrics, can be done in parallel with the discovery refactor

---

## Completed Tasks

> Most recent first. Evidence required per methodology §6 (PR + CI run + coverage %).
> Older completions (T-001 … T-009) are summarised at the bottom of this file.

### T-013 — [bugfix] `pairs:updated` consumer crash: `'str' object has no attribute 'isoformat'` (2026-06-03)
- Status: ✅ 100%
- Scope: `src/streams/listeners.py`, `src/strategies/pair_strategy.py`, `tests/unit/test_listeners.py`
- Design: docs/DESIGN.md § 6 Pair Update
- Root cause: publisher uses `default=str` in `src/pair_discovery/job.py:201`, so `discovered_at` /
  `expires_at` reached the consumer as ISO strings; `DiscoveredPair` is a plain `@dataclass` and
  stored the string verbatim, leaving `PairState.expires_at: str`; `get_metrics()` at
  `src/strategies/pair_strategy.py:1062` then called `.isoformat()` on a `str` and crashed the
  Telegram `/status` handler at `src/telegram_bot/handlers.py:440`.
- Acceptance:
  - [x] Extend `parse_discovered_pairs_event` to rehydrate `discovered_at` and `expires_at` back to `datetime`
  - [x] Defensive fallback in `get_metrics()` so the bot status handler never crashes on a leaked string
  - [x] Unit tests for ISO rehydration, pass-through, unparseable-string tolerance, missing-field tolerance
- Evidence:
  - `src/streams/listeners.py:69-110` — extended parser + `_parse_iso_datetime` helper
  - `src/strategies/pair_strategy.py:1061-1068` — defensive guard in `get_metrics()`
  - `tests/unit/test_listeners.py` — 12/12 parser tests passing
  - Full unit suite: 363/363 passing
- Notes: Resolves the deferred follow-up from T-012. Any new datetime field added to
  `DiscoveredPair` must also be added to `_DATETIME_FIELDS` in the parser (see HANDOFF.md Risks).

### T-012 — [bugfix] `pairs:updated` consumer crash: `unhashable type: 'list'` (2026-06-02)
- Status: ✅ 100%
- Scope: `src/streams/listeners.py`, `src/runner.py`, `tests/unit/test_listeners.py`
- Design: docs/DESIGN.md § 6 Pair Update
- Root cause: `DiscoveredPair.pair` is typed as `tuple[str, str]` but JSON round-trips it as
  `list`; `update_pairs` failed at `discovered_set.add(pair)` (src/strategies/pair_strategy.py:505).
- Acceptance:
  - [x] Add `parse_discovered_pairs_event` parser in `src/streams/listeners.py` to convert the
        `pair` list back to a tuple
  - [x] Wire the new parser in `src/runner.py` for the `pairs:updated` stream
  - [x] Unit tests: list→tuple conversion, tuple pass-through, multiple pairs, missing `pairs`
        key, missing `pair` field, non-list value, hashability invariant
- Evidence:
  - `src/streams/listeners.py:64-83` — new parser
  - `src/runner.py:29, 249-256` — wiring
  - `tests/unit/test_listeners.py` — 7/7 tests passing
- Follow-up: resolved by T-013 (same parser now rehydrates datetime fields too).

### T-011 — [feature] Integration Tests for Discovery Flow (2026-05-24)
- Status: ✅ 100%
- Scope: docs/SCOPE.md § Testing
- Design: docs/DESIGN.md § 6.5 / § 3.5
- Acceptance:
  - [x] Mock exchange REST with synthetic OHLCV
  - [x] Full flow: trigger discovery → select pairs → verify strategy update
  - [x] Verify expiry blocks entries but allows exits
  - [x] Verify auto-discovery triggers and notifies
- Evidence:
  - `tests/integration/test_pair_discovery_integration.py` — 13/13 tests passing
  - Covers: discovery engine, strategy update, expiry blocking, expiry allowing exits, runner
    orchestration, auto-scheduler trigger, auto-scheduler no-trigger, scheduler no-pairs,
    end-to-end discovery→update, end-to-end expiry cycle
- Notes: Fixed circular import `auto_scheduler ↔ runner` via `TYPE_CHECKING` guard.

### T-009 — [docs] ADR-003: Auto-Discovery vs Manual Discovery (2026-05-24)
- Status: ✅ 100%
- Evidence: `docs/adrs/adr-003-auto-discovery-vs-manual.md`
- Notes: One page, documents why both modes are supported, safety guards, notifications.

### T-008 — [docs] ADR-002: Runtime Pair Update Strategy (2026-05-24)
- Status: ✅ 100%
- Evidence: `docs/adrs/adr-002-runtime-pair-updates.md`

### T-007 — [docs] ADR-001: Pair Discovery Algorithm Choice (2026-05-24)
- Status: ✅ 100%
- Evidence: `docs/adrs/adr-001-pair-discovery-algorithm.md`
- Notes: References Gatev et al. (2006), Vidyamurthy (2004), Chan (2013).

### T-006 — [feature] Auto-Discovery Background Scheduler (2026-05-24)
- Status: ✅ 100% *(superseded by the PairDiscoveryJob refactor; see HANDOFF.md)*
- Evidence: `src/pair_discovery/auto_scheduler.py` (deleted), replaced by
  `src/pair_discovery/scheduler.py` + `src/pair_discovery/job.py`.

### T-005 — [feature] Telegram Bot Discovery Flow (2026-05-24)
- Status: ✅ 100%
- Evidence: `src/telegram_bot/discovery_state.py`, `discovery_handlers.py`, `keyboards.py`,
  `bot.py`, `handlers.py`.
- Notes: Top-K by volume is currently a placeholder (fetches all USDT pairs, takes first K).

### T-004 — [feature] Runner Discovery Orchestration (2026-05-24)
- Status: ✅ 100% *(superseded by the PairDiscoveryJob refactor)*
- Evidence: `src/runner.py` — `discover_pairs()`, `update_strategy_pairs()`.

### T-003 — [feature] Market Collector Symbol Updates (2026-05-24)
- Status: ✅ 100%
- Evidence: `src/market_collector/collector.py` — `add_symbols()`, `remove_symbols()`, `update_symbols()`.
- Notes: Also fixed bug: `self.symbols` → `self.config.symbols` in `get_metrics()`.

### T-002 — [feature] Strategy Runtime Pair Updates + Expiry (2026-05-24)
- Status: ✅ 100%
- Evidence: `src/strategies/pair_strategy.py` — `update_pairs()`, `pair_expiry`, `PairSourceConfig`.
- Notes: 50/50 strategy tests passing at the time. Consumer group handling for new streams uses
  duck-typing via `ensure_stream_registered()`.

### T-001 — [feature] Pair Discovery Engine (2026-05-24)
- Status: ✅ 100%
- Evidence: `src/pair_discovery/engine.py`, `src/pair_discovery/models.py`,
  `tests/unit/test_pair_discovery.py` (32/32 tests passing at the time).
- Notes: Added `statsmodels` dependency for the ADF test.

---

## Task Numbering

**Current highest number:** T-016
**Next task:** T-017

---

## Changelog

| Date       | Version | Changes                                                              | Author |
|------------|---------|----------------------------------------------------------------------|--------|
| 2026-05-24 | 1.0     | Initial tracker created                                              | Dev    |
| 2026-05-24 | 1.0     | T-001 through T-009 completed                                        | Dev    |
| 2026-05-24 | 1.0     | T-011 integration tests passing                                      | Dev    |
| 2026-06-02 | 1.0     | T-012 pairs:updated unhashable fix                                   | Dev    |
| 2026-06-03 | 1.1     | T-013 pairs:updated isoformat crash fix (T-012 follow-up)            | Dev    |
| 2026-06-03 | 1.2     | Destructive refresh: restructured Active/Backlog/Completed sections, added T-006/T-009/T-011 evidence notes, marked T-004/T-006 as superseded by the PairDiscoveryJob refactor | Dev |
| 2026-06-03 | 1.3     | Added T-014/T-015/T-016 from the CHR/ONE pairs-strategy margin diagnostic; backlog only, none started | Dev |

---

## Relationship to Other Documents

- **SCOPE.md** — Tasks align with project goals and SLOs.
- **DESIGN.md** — Tasks reference design sections for technical context.
- **HANDOFF.md** — Active tasks appear in handoff `## Active Task(s)`.
- **methodology §5** — Task format and acceptance-criteria rules.
- **PR descriptions** — Link to tracker task numbers for traceability.
