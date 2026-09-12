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

### D6 — Out-of-sample validation gate

Johansen fits on the early lookback; the frozen hedge must then survive a
held-out tail (default 30d) before it may trade. Gates: extreme excursion
(`max_abs_z`), persistent breach (share of hold-out bars beyond
`breach_z`), mean-crossing count, half-life stability, variance
stability. `max_abs_z` is deliberately loose (5.0) because the max of N
draws grows with N — a stationary spread touches ~3.2 sigma over a
720-bar hold-out, so the *fraction* of time outside the band is the
discriminating statistic, not the single maximum.

### D7 — Every result is read against a null

`control.py` runs random triples with a naive OLS hedge through the same
folds, universe, and gates. A filter must beat chance, not zero. The
summary also reports gross PnL per trade against the round-trip cost
bar, because v1 lost money on a breakeven gross.

---

## Findings (2026-09-12, 26 folds, 2026-03-15 → 2026-09-12)

Run: 90d lookback, H=7d, step 7d, top-40 by lookback volume, k=3, knobs
from `basket_strategy_3`. 182 trades.

**1. No edge above cost.** Net −$61.34, gross −$6.74, commission
−$54.60. Win rate 39%. Mean-reversion exits 12.6%; z-stop 51.1%;
holding-period 30.2%.

**2. In-sample half-life does not predict forward reversion** — the
question this ADR was built to answer. MR hit rate is flat at 10–16%
across every half-life bucket from 1h to 28h.

**3. The z-stop is protective, not harmful.** Replaying the 93 stopped
trades without a stop loses **$415 more**. After the stop those spreads
run to a median 7.6 sigma (max 32). Removing the stop entirely: −$294.

**4. No exit or entry configuration is profitable.** 28 exit
combinations, four stop levels, five max-hold multipliers, five entry
rules — all negative. An intentionally bad entry rule ("enter while
divergence is still expanding", −$62) matched the live rule (−$61) and
the "wait for the turn" rule; rankings flip with a nuisance parameter.
The forward z path carries no exploitable signal.

**5. Johansen beats random, but not fees.** Random OLS triples: gross
−$139 versus Johansen's −$7. The hedge is worth roughly $0.70/trade —
below the $0.30/trade fee once the rest of the edge is gone.

**6. The relationships are spurious.** Under the D6 gate, **0 of 36
baskets** survived a 30-day hold-out (60d fit). Median hold-out max |z|
**19.6** (stationary reference ~3.2), 81% above 10 sigma, 50% above 20
sigma, max 106. Hold-out spread std is a median **6.2x** the fit std, and
a median **72% of hold-out bars sit beyond 3 sigma** — the spread does
not visit its fit mean at all. Raising the half-life floor to 12h and
tightening `max_trace_pvalue` to 0.001 improves the median to 8.9 sigma
and 43% breach but still yields **zero survivors**. Tightening the
p-value from 0.05 to 0.001 changed nothing: the Johansen p-value has no
discriminating power in this universe.

**Verdict:** k=3 Johansen cointegration on hourly Binance USDT-M perps
produces relationships that do not survive out of sample. The premise is
false, so no knob fixes it. The resulting policy decision — including the
root cause and the conditions any future mean-reversion strategy must
meet — is [ADR-029](adr-029-structural-mean-reversion.md).

**7. `zscore_adverse_expansion` was structurally unreachable on every
Binance basket size.** The guard fires at `|z_entry| + expansion`, and
since entry requires `|z| > zscore_entry`, that trigger always exceeds
`zscore_entry + expansion`. All three sizes had
`zscore_entry + expansion == zscore_stop` exactly (2.2+0.8=3.0,
2.5+1.0=3.5, 2.6+0.9=3.5), so the absolute stop always won — confirmed by
all 93 stops being the absolute stop. Set to `null` rather than left as a
guard that cannot fire. To re-enable, it must be strictly less than
`zscore_stop - zscore_entry`. IBKR k=3 (entry 2.0 / stop 3.0 / 0.8) does
have room and keeps its guard; IBKR k=5 raised entry to 2.2 and hit the
same dead arithmetic, so it is disabled too.

**Note on `max_half_life_hours`:** it does filter — the bounds reject a
substantial share of candidates (e.g. 82 of 129 in one fold, and raising
`min_half_life_hours` from 1h to 12h cut candidates from 36 to 12 across
three folds). What the evidence shows is that half-life has no *forward
predictive* value (finding 2), not that the filter is inert. It is left
unchanged.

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
