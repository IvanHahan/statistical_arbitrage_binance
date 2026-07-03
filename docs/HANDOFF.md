# handoff.md (canonical schema v1.1)

## Context Snapshot
- T-033 … T-038 are merged to `main`. T-027/T-031/T-032 await PR push (blocked on `gh` API access).
- **T-039 (dry-run, ADR-015) is on `feature/t-039-dry-run`** — code slices in progress; T-039a/b/d ✅, T-039c/e/f ⚪.
- **T-040 (Basket Strategy rewrite, ADR-016) is code-complete on `fix/multivariant-strategy`**; pre-merge review pending.
- **T-043 (Multi-instance BasketStrategy, ADR-017) is code-complete on `feature/multi-instance-basket-strategy`**; pre-merge review pending.
- **T-044 (spread-based stop-loss, ADR-018) is code-complete on `feature/spread-based-stop-loss`** (commit `99ce8e5`, pushed to origin).
- **T-045 (risk-manager closes invalidate basket/pair, ADR-018 D7) is code-complete on `feature/t-045-risk-close-invalidates-basket`** — this session. See below for evidence.
- Branch `feature/t-045-risk-close-invalidates-basket` has ADR-018 D7 amendment + code (basket/pair `on_position_closed`) + tests. Not yet pushed.

## Active Task(s)
- **T-045 — Risk-manager closes invalidate basket/pair (✅ code-complete on `feature/t-045-risk-close-invalidates-basket`; pre-merge review)** — `BasketStrategy` and `PairsStrategy` soft-expire the basket/pair when the Risk Manager closes a position due to `STOP_LOSS_HIT` or `HOLDING_PERIOD_EXCEEDED`. Trailing stop, take profit, and strategy-initiated exits do not invalidate. Ready for PR after T-044 merges.

## Changes Since Last Session
- **T-045 ✅ 100% — code-complete on `feature/t-045-risk-close-invalidates-basket`** (this session; not yet pushed).
- **ADR-018 amended with D7** and status updated to `Accepted`: risk-manager `STOP_LOSS_HIT` / `HOLDING_PERIOD_EXCEEDED` soft-expire the basket/pair; `TRAILING_STOP_HIT`, `TAKE_PROFIT_HIT`, and strategy-initiated closes do not.
- **Code changes**:
  - `src/strategies/basket_strategy.py::on_position_closed` — inspects `position.metadata["triggered_by"]` / `["reason"]`; calls `basket_manager.expire_basket(assets)` for SL/timeout; then `cleanup()` + `_sync_symbol_callbacks()`.
  - `src/strategies/pair_strategy.py::on_position_closed` — same risk-manager reason check; uses `pair_manager.find_pair_for_position(position)` to map the position to its tracked pair; calls `pair_manager.expire_pair(pair)`; then `cleanup()` + `_sync_symbol_callbacks()`.
  - `src/strategies/pair_manager.py` — new `find_pair_for_position(position)` helper.
- **Tests**: +14 new unit-test cases across `test_basket_strategy.py`, `test_pair_strategy.py`, and `test_pair_manager.py` covering SL/timeout invalidation, trailing-stop/take-profit/mean-reversion non-invalidation, missing metadata, and untracked pair handling.
- **Docs**: `docs/TRACKER.md` T-045 entry + changelog 1.51; `docs/HANDOFF.md` refreshed.

## Validation & Evidence
- **Unit: 1020/1020 passed** (+14 new tests; 0 pre-existing failures in this run).
- **`make lint`: 0 new errors** in touched files (only pre-existing E501 line-length warnings, unchanged).
- **`make type-check`: 0 new error types** in touched files (62 total = pre-existing baseline; none in the touched files).
- **Pre-flight greps clean**:
  - `rg "expire_basket\(" src/strategies/basket_strategy.py` → used only in `on_position_closed` for the risk-manager reason check.
  - `rg "expire_pair\(" src/strategies/pair_strategy.py` → used only in `on_position_closed` for the risk-manager reason check.
  - `rg "find_pair_for_position" src/` → only in `pair_manager.py` and `pair_strategy.py`.
- **No regressions**: full unit suite green; no new mypy error types in touched files.

## Risks & Unknowns
- **6 pre-existing integration fixture errors** (testnet creds) — environment-only; no code impact.
- **T-044f (persist `spread_std` on `DiscoveredPair`) deferred** — optional; the live std from the strategy is the primary input. The discovery std would help zero-lookahead backtesting but is not required.
- **PR push for `feature/t-045-risk-close-invalidates-basket` blocked** on `gh` API access — same as T-027/T-031/T-032/T-044.
- **Security incident follow-up** (2026-06-14) — iptables mitigation in place; operator must still rotate DB password + Binance testnet keys + remove `ports:` from dev compose.

## Next Steps
1. **Merge sequence**: `feature/spread-based-stop-loss` → `main` (T-044 ✅, commit `99ce8e5`, already pushed); then `feature/t-045-risk-close-invalidates-basket` → `main` (T-045 ✅); then `feature/multi-instance-basket-strategy` → `main` (T-043); then `fix/multivariant-strategy` → `main` (T-040). **Confirm with operator before any merge.**
2. **T-039 dry-run slices** — resume T-039c/e/f on `feature/t-039-dry-run` once the operator is ready.
3. **Operator: before live deploy** — real Telegram creds in `.env.live` + BotFather second bot + security incident follow-up.
