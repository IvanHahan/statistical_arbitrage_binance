# ADR-028: Offline walk-forward basket discovery backtest

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-09-12 |
| **Author** | Ivan Hahanov |
| **Supersedes** | — |
| **Superseded by** | — |
| **Extends** | ADR-016 (Johansen baskets), ADR-017 (per-k discovery) |

---

## Context

Live discovery often returns baskets with short in-sample half-life
(&lt;30h), yet stamped hedges frequently never hit `|z| ≤ z_exit` after
entry (z-stop or max-hold instead). Operators need a **no-peek** way to
measure whether discovery filters predict forward mean reversion,
without denylisting symbols by anecdote.

Existing `scripts/run_simulation.py` is a live paper stack (registry,
WS, Redis) — not a historical walk-forward.

---

## Decision

### D1 — Offline walk-forward package

Add `src/basket_backtest/` + `scripts/backtest_basket_walkforward.py`.
No ServiceRegistry, Redis, Telegram, or exchange execution.

### D2 — No-peek discovery at as-of `T`

At each fold `T`, call `analyze_baskets_sync` on closes in
`[T - lookback, T)` only. Freeze `(assets, w, spread_mean, spread_std,
half_life_hours)`. Never re-estimate mean/std on the forward window.

### D3 — Forward sim mirrors live strategy gates

Bar loop uses the same knobs as `BasketStrategyConfig`: `zscore_entry`,
`zscore_exit`, `zscore_stop`, `zscore_stop_min_headroom`,
`zscore_adverse_expansion`, max hold =
`half_life_hours * half_life_multiplier`, round-trip commission.
Notional from `trade_manager.position_budget_usd`. No slippage in v1.

### D4 — Metrics over policy changes

v1 reports MR hit-rate, close-reason mix, PnL, and symbol concentration.
It does **not** auto-write `exclude_symbols` or change live discovery.

### D5 — v1 scope

Binance USDT-M, `1h` bars, k=3, knobs from `config/binance.yaml`
`basket_strategy_3` / `basket_discoveries.basket_strategy_3`. Default
step 7d, horizon 7d. Artifacts under `artifacts/basket_backtest/`
(gitignored).

---

## Consequences

- New offline dependency on historical klines (REST or cached matrix).
- Discovery CPU cost scales with folds × universe; keep step weekly in v1.
- Live trading path unchanged; backtest is diagnostic only.

---

## Run

```bash
python scripts/backtest_basket_walkforward.py \
  --config config/binance.yaml \
  --start 2026-06-01 --end 2026-09-01 \
  --lookback-days 90 --horizon-days 7 --step-days 7 --top-k 40
```
