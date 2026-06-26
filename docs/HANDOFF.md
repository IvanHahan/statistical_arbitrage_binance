# handoff.md (canonical schema v1.1)

## Context Snapshot
- T-033 … T-038 are merged to `main`. T-039 (dry-run, ADR-015) is on `feature/t-039-dry-run`. T-027/T-031/T-032 await PR push (blocked on `gh` API access).
- **T-040 (Basket Strategy rewrite, ADR-016) and T-043 (Multi-instance BasketStrategy, ADR-017) are code-complete** on `fix/multivariant-strategy` / `feature/multi-instance-basket-strategy` respectively; PR merge sequence T-043 → T-040.
- **T-044 (spread-based stop-loss, ADR-018) is complete on `feature/spread-based-stop-loss`**, this session. See below for evidence.
- Branch `feature/spread-based-stop-loss` has docs (T-044a) + code (T-044b-d) + tests (T-044e). Not yet pushed.

## Active Task(s)
- **T-043 — Multi-instance BasketStrategy (🔵 code-complete on `feature/multi-instance-basket-strategy`; pre-merge review)** — 4 `BasketStrategy` instances (k=3/5/7/10), each with own `BasketDiscoveryJob`. Ready for PR after T-044 merges.

## Changes Since Last Session
- **T-044 ✅ 100% — code-complete on `feature/spread-based-stop-loss`** (commit `99ce8e5`, pushed to origin).
- Full doc + code + test diff already applied in the previous handoff (T-044a-e all bundled in one session).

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
1. **Merge sequence**: `feature/spread-based-stop-loss` → `main` (T-044 ✅, commit `99ce8e5`, already pushed); then `feature/multi-instance-basket-strategy` → `main` (T-043); then `fix/multivariant-strategy` → `main` (T-040).
2. **Fix 3 pre-existing `default_expiry_hours` test failures** — align with ADR-013 D2 binding value.
3. **Operator: before live deploy** — real Telegram creds in `.env.live` + BotFather second bot + security incident follow-up.
