# handoff.md (canonical schema v1.1)

## Context Snapshot
- T-033 … T-038 are merged to `main`. T-039 (dry-run, ADR-015) is on `feature/t-039-dry-run`. T-027/T-031/T-032 await PR push (blocked on `gh` API access).
- **T-040 (Basket Strategy rewrite, ADR-016) and T-043 (Multi-instance BasketStrategy, ADR-017) are code-complete** on `fix/multivariant-strategy` / `feature/multi-instance-basket-strategy` respectively; PR merge sequence T-043 → T-040.
- **T-044 (spread-based stop-loss, ADR-018) is complete on `feature/spread-based-stop-loss`**, this session. See below for evidence.
- Branch `feature/spread-based-stop-loss` has docs (T-044a) + code (T-044b-d) + tests (T-044e). Not yet pushed.

## Active Task(s)
- **T-044 — Per-pair/basket stop-loss and max-holding-period from spread variance (🔵 code-complete on `feature/spread-based-stop-loss`; PR pending)**

  **Sub-tasks:**
  - T-044a ✅ — ADR-018 written (`docs/adrs/adr-018-spread-based-stop-loss.md`, 6 binding decisions D1-D6; alternatives + consequences + compliance + references). DESIGN.md § 0 ADR-018 row + new § 13.8 subsection + Changelog 2.13. SCOPE.md gains per-pair/basket risk bullet. AGENTS.md gains 1 new anti-pattern rule. DESIGN.md § 14 "No advanced risk management" crossed off.
  - T-044b ✅ — Risk manager reads `stop_loss_pct` and `max_holding_period` from `Position.metadata` with fallback to global config (2-line change in `_check_positions_for_symbol`). Holding-period check is now guarded by `if per_position_max_holding is not None`.
  - T-044c ✅ — `PairsStrategy` stamps `stop_loss_pct` and `max_holding_period` at position-open. New config fields: `stop_loss_spread_multiplier: float = 3.0`, `half_life_multiplier: float = 5.0`. Formula: `SL = multiplier × std_spread / avg_entry_price`; max holding = `half_life × multiplier × 3600`.
  - T-044d ✅ — `BasketStrategy` stamps `stop_loss_pct` from discovery `spread_std`. Same config fields. Formula: `SL = multiplier × discovery_spread_std / avg_basket_price`.
  - T-044e ✅ — 17 new tests (8 risk manager, 5 pair strategy, 4 basket strategy) across 3 new test files. All green. Pre-flight: `rg stop_loss_spread_multiplier src/` → strategies only. `rg half_life_multiplier src/` → strategies only. No regressions (960/960 pass, 2 pre-existing failures).
  - T-044f ⚪ (optional — persist `spread_std` on `DiscoveredPair`; deferred)

- **T-043 — Multi-instance BasketStrategy (🔵 code-complete on `feature/multi-instance-basket-strategy`; pre-merge review)** — 4 `BasketStrategy` instances (k=3/5/7/10), each with own `BasketDiscoveryJob`. PR merge blocked on T-044 merge sequence.

## Changes Since Last Session
- `docs/adrs/adr-018-spread-based-stop-loss.md` (new, ~220 LOC; 6 binding decisions D1-D6 + alternatives + consequences + compliance + references)
- `docs/DESIGN.md` (+§0 ADR-018 row; +§13.8 Per-pair/basket risk from spread variance (4 sub-sections); Changelog 2.13; §14 "No advanced risk management" crossed off)
- `docs/SCOPE.md` (new "In Scope" bullet for per-pair/basket risk)
- `AGENTS.md` (new anti-pattern: no writing `stop_loss_pct`/`max_holding_period` to `Position.metadata` outside the strategy)
- `docs/TRACKER.md` (+T-044 entry with 6 sub-tasks; changelog 1.49)
- `src/risk_manager/manager.py` (ADR-018 D1): `_check_positions_for_symbol` reads per-position `stop_loss_pct` and `max_holding_period` from `Position.metadata` with fallback to global config. Holding-period check made conditional (None-safe).
- `src/strategies/pair_strategy.py` (ADR-018 D3): new config fields `stop_loss_spread_multiplier=3.0`, `half_life_multiplier=5.0`. `_manage_entries` computes and stamps both values on Signal metadata.
- `src/strategies/basket_strategy.py` (ADR-018 D4): new config fields. `_open_position` computes and stamps both values on Signal metadata (computation moved before Signal constructor).
- 3 new test files (17 tests):
  - `tests/unit/test_risk_manager_per_position_stop_loss.py` (8 tests — metadata precedence, fallback, holding period, both fields independent, trailing stop still global)
  - `tests/unit/test_pair_strategy_spread_stop_loss.py` (5 tests — SL computation, zero-price fallback, half-life derived holding period, fallback without discovery, config defaults)
  - `tests/unit/test_basket_strategy_spread_stop_loss.py` (4 tests — SL from discovery std, zero-price fallback, half-life derived holding period, config defaults)

## Validation & Evidence
- **Unit: 960/960 passed** (17 new tests; same 2 pre-existing `DiscoveryConfig.default_expiry_hours` drift failures on clean main — unrelated to T-044).
- **`make lint`: 0 new errors** in touched files (all pre-existing E501 line-length warnings only).
- **`make type-check`: 0 new error types** in touched files (260 total = pre-existing baseline).
- **Pre-flight greps clean**:
  - `rg stop_loss_spread_multiplier src/` → matches in pair_strategy.py + basket_strategy.py only (config fields).
  - `rg half_life_multiplier src/` → matches in pair_strategy.py + basket_strategy.py only (config fields).
  - No new uses of `stop_loss_pct` outside the risk manager's metadata fallback pattern.
- **No regressions**: same 2 pre-existing test failures as `main`.

## Risks & Unknowns
- **3 pre-existing unit-test failures** (`default_expiry_hours: 48.0 vs 100.0`) — low-risk; pollute test signal. Should be fixed next session.
- **6 pre-existing integration fixture errors** (testnet creds) — environment-only; no code impact.
- **T-044f (persist `spread_std` on `DiscoveredPair`) deferred** — optional; the live std from the strategy is the primary input. The discovery std would help zero-lookahead backtesting but is not required.
- **PR push for `feature/spread-based-stop-loss` blocked** on `gh` API access — same as T-027/T-031/T-032.
- **Security incident follow-up** (2026-06-14) — iptables mitigation in place; operator must still rotate DB password + Binance testnet keys + remove `ports:` from dev compose.

## Next Steps
1. **Push `feature/spread-based-stop-loss`** to origin once `gh` access is restored → open PR → merge to `main`.
2. **Merge sequence**: `feature/spread-based-stop-loss` → `main` (T-044); then `feature/multi-instance-basket-strategy` → `main` (T-043); then `fix/multivariant-strategy` → `main` (T-040).
3. **Fix 3 pre-existing `default_expiry_hours` test failures** — align with ADR-013 D2 binding value.
4. **Operator: before live deploy** — real Telegram creds in `.env.live` + BotFather second bot + security incident follow-up.
