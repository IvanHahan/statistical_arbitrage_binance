# ADR-029: Mean reversion requires a structural link, not a screener

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-09-12 |
| **Author** | Ivan Hahanov |
| **Supersedes** | — |
| **Superseded by** | — |
| **Extends** | ADR-028 (walk-forward backtest), ADR-016 (Johansen baskets), ADR-022 (universe funnel) |

---

## Context

ADR-028 built a no-peek walk-forward harness and ran it over 26 weekly
folds of Binance USDT-M perps (2026-03-15 → 2026-09-12, 182 trades). The
result was unambiguous and is recorded in full in that ADR's Findings
section. In summary:

- Net −$61.34 on gross −$6.74 — the entire loss is the −$54.60 commission.
- In-sample half-life has **no** forward predictive power (mean-reversion
  hit rate flat at 10–16% across every bucket from 1h to 28h).
- **0 of 36** discovered baskets survive a 30-day hold-out. Median
  hold-out max |z| is **19.6** against a ~3.2 stationary reference, spread
  std runs **6.2x** the fit, and a median **72% of hold-out bars sit
  beyond 3 sigma** — the spread never returns to its fit mean.
- No exit, stop, max-hold, or entry-timing configuration is profitable,
  and an intentionally bad entry rule scored the same as the live one.

The estimator is not broken: Johansen hedges beat random OLS triples by
a wide margin (gross −$7 vs −$139), and out-of-sample behavior improves
as theory predicts when the half-life floor rises. The failure is
**methodological**. Two causes:

1. **Multiple testing.** Greedy search runs ~780 seeds into tens of
   thousands of Johansen tests per fold and keeps the top scorers. At
   p<0.05 this manufactures false positives in bulk; tightening to
   p<0.001 changed the hold-out statistics *not at all*, so the trace
   p-value has no discriminating power in this universe.
2. **The ranking rewards noise.** The composite score is
   `correlation × (1 − trace_pvalue) / half_life` — it *divides* by
   half-life, so it ranks the shortest half-life highest. Combined with
   `min_half_life_hours: 1.0` on 1h bars, a "winning" basket is one whose
   spread decorrelates within a single bar, which is indistinguishable
   from white noise.

Underneath both: top-40 USDT-M perps share a single factor (BTC beta).
There is no economic mechanism holding ADA/SUI/PEPE together, so any
fitted relationship is an artifact of the window.

---

## Decision

### D1 — Mined Johansen baskets are not a production strategy

`basket_strategy_*` on Binance is diagnostic only and stays in dry-run.
No capital is allocated to a basket discovered by blind search. This is
not a tuning pause — the premise was tested and failed, so re-enabling it
on the strength of a knob change is out of scope.

### D2 — A candidate set needs a named mechanism

Any future mean-reversion candidate must have a documented structural
reason the spread cannot permanently diverge — physical arbitrage,
processing economics, curve/carry relationships, or the same claim on the
same cash flows. A screener or scanner may *filter* such a set for
liquidity; it may not *generate* it. Blind greedy search over a
scanner-derived universe is the specific failure ADR-028 measured, and it
travels across venues unchanged.

### D3 — Gate before capital

Before any mean-reversion strategy takes capital it must, in the
ADR-028 harness:

1. survive the D6 out-of-sample validation gate, and
2. beat the D7 random-basket null on **gross PnL per trade**, and
3. clear the round-trip cost bar on gross per trade.

Net PnL alone is not sufficient evidence — ADR-028 lost money on a
breakeven gross, so cost and null comparisons are the load-bearing
metrics.

### D4 — Candidate shortlist, ranked by mechanism strength

When this work is revisited, in this order:

1. **Treasury curve butterflies** (ZT / ZF / ZN / ZB). Naturally k=3, all
   legs discount one yield curve, deepest CME liquidity, half-life in
   weeks so fee drag is negligible. Test this first: if the gate rejects
   it, the methodology is still wrong and that is cheap to learn.
2. **Physically-enforced commodity spreads.** Soybean crush (ZS vs
   ZM + ZL) and the 3:2:1 crack (CL vs RB + HO). Both k=3, both
   arbitraged by real crushers and refiners. Seasonal, and legs have
   differing contract units.
3. **Share-class / dual-listed pairs** (GOOG/GOOGL, BRK.A/BRK.B). Near
   riskless convergence but very tight; viable only on IBKR-level fees.
4. **Gold/silver ratio** (GC/SI). Weaker — no hard arbitrage — but a long
   mean-reverting history on multi-week horizons. Daily bars only.

Explicitly **not** first: equity sector pairs (KO/PEP, HD/LOW, V/MA).
The link is shared cash-flow drivers, which earnings and idiosyncratic
news break — the same failure mode as the crypto baskets.

### D5 — Engine work required before IBKR testing

These are not config changes:

- **Spread construction.** The engine computes `spread = w · log(prices)`,
  which suits ratio relationships but is wrong for a curve butterfly;
  those need DV01/duration-weighted *price* spreads.
- **Continuous back-adjusted futures series.** Raw front-month data has
  roll jumps that corrupt both the spread and the half-life estimate.
- **Daily bars**, with `min_half_life_hours` raised into the 48–240h
  range. The current 1–2h floor is what selected noise.
- **An IBKR bar source.** `src/basket_backtest/data.py` hardcodes
  `fapi.binance.com`, so the harness cannot test IBKR today.
- **Session handling** if equities are used: `_compute_half_life` assumes
  uniform bar spacing and scales by `timeframe_minutes / 60`, so
  overnight and weekend gaps make hourly equity half-lives wrong, not
  merely noisy.

### D6 — Adverse-expansion config invariant

`zscore_adverse_expansion` must be strictly less than
`zscore_stop - zscore_entry` or it can never fire before the absolute
stop. All three Binance sizes violated this exactly and are now `null`
(see ADR-028 finding 7). Any future value must satisfy the invariant.

---

## Consequences

- Binance basket discovery keeps running in dry-run as a live sanity
  check against the backtest; it costs CPU and nothing else.
- The ADR-028 harness is the durable asset from this work. It is
  venue-agnostic in design but Binance-bound in its data layer.
- Realistic expectation for the D4 candidates: these spreads are well
  known and professionally arbitraged. Expect a thin edge dependent on
  cheap execution and patience, not the returns the mined-basket
  backtest implicitly promised.
- Slippage and bid-ask are modeled nowhere in the harness. For IBKR
  instruments, which are often wider than top USDT-M perps, commission
  alone understates true cost.

---

## Verdict

k=3 Johansen cointegration on hourly Binance USDT-M perps does not
survive out of sample, and the cause is method (multiple testing plus a
score that rewards noise) compounded by asset class (one shared factor,
no structural link). Switching venue without changing method reproduces
the same result. Real cointegration comes from a mechanism, not a search.
