# ADR-016: Basket Strategy — Johansen Cointegration (replaces PCA-on-returns)

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-06-25 |
| **Author** | Ivan Hahanov |
| **Supersedes** | The multivariant strategy design as implemented in `src/strategies/multivariant_strategy.py` + `scripts/compute_pca_statistics.py` (never governed by a prior ADR; this is the first ADR for the multivariate strategy). |
| **Superseded by** | — |

---

## Context

The project has two statistical-arbitrage strategies. The **pair strategy**
(`PairsStrategy` + `PairDiscoveryJob`) is production-shaped: ADF cointegration
on the OLS spread of 2 assets, half-life ranking, live z-score entry/exit,
hedge ratio from OLS. It discovers few pairs — the operator reports "very few
pairs" in recent runs.

The **multivariant strategy** (`MultivariantStrategy` +
`compute_pca_statistics.py`) is a different model wearing a similar name: PCA
on **log returns** (not prices), z-scoring each principal component, betting
return dispersion mean-reverts. A 2026-06-25 analysis session found it
**silently never trades** — `_get_current_prices` and `_compute_returns` call
`PriceTracker.get_current_price()` / `get_prices()` which do not exist
(`AttributeError` swallowed by `on_tick`), and even after that fix three
coupled economics bugs remain (return-horizon mismatch, hedge-ratio sizing
ignored by `TradeManager`, runner startup ordering). The design doc
(`docs/design.md` § 6.5) is internally inconsistent — it describes PCA on
*prices* while the code uses *returns* (self-flagged stale at line 2053).

The operator's question: *should the multivariate strategy also search for
cointegrated combinations, why PCA, can we use linear regression like the
pair strategy?* The answer surfaces the real decision: **PCA-on-returns and
cointegration are different models**, and the pair strategy's "few pairs"
symptom predicts that baskets (N≥3) will find a class of signals pairs
*cannot* — partially-cointegrated trios where no 2-asset spread is stationary
but a 3-asset combination is. This is the regime Johansen (1988) was invented
for; pairwise ADF is blind to it.

This ADR binds the model choice, the rename, the discovery architecture, the
sizing contract, and the basket size. It supersedes the PCA-on-returns
implementation entirely — the strategy is rewritten from scratch.

---

## Decision

### D1 — Johansen cointegration (Path A), not PCA-on-returns (Path B). Rewrite from scratch.

The multivariate strategy becomes the **N-asset generalization of the pair
strategy**: cointegration baskets, not return-dispersion stat-arb. The model
is Johansen's reduced-rank regression on the log-price matrix of a candidate
basket, which finds cointegrating vector(s) `w` such that `w · log(prices)`
is stationary. The live strategy computes `spread = w · log(current_prices)`,
z-scores it against the rolling mean/std stored at discovery time, and trades
the z-score crossing — identical in shape to the pair strategy's spread
logic, with N legs instead of 2.

**Why cointegration over PCA-on-returns:**

1. **Mean-reversion is guaranteed by construction.** Cointegration *defines*
   a stationary combination. PCA-on-returns gives an empirical hope that
   breaks in regime changes — and crypto is regime-prone. With real money,
   "guaranteed stationary spread" >> "seems to mean-revert in backtest."
2. **The return-horizon bug (the critical economics flaw) is eliminated
   structurally.** Cointegration works on **price levels**. The spread
   `w · log(prices)` is the same whether sampled on 1h candles or per-tick.
   The 1h-vs-0.5s mismatch that made the PCA code's z-scores ~85× too small
   is inherent to returns-based models; it does not exist here.
3. **One mental model across both strategies.** A Johansen basket is "a pair
   with N legs." Entry: `|z| > entry`. Exit: `|z| < exit`. Hedge ratios = the
   cointegrating vector. The operator, risk manager, position manager, and
   Signal/TradeLeg/Position machinery all carry over unchanged.
4. **Discovery reuses the existing architecture.** The pair discovery
   pipeline (correlation screen → ADF → half-life → composite rank) gains a
   sibling: correlation screen → Johansen → half-life on `w·log(prices)` →
   composite rank. The `BaseJob` / `ProcessPoolExecutor` pattern (ADR-008)
   transfers directly.

**What this replaces:** `src/strategies/multivariant_strategy.py`,
`scripts/compute_pca_statistics.py`, the `PCABasketStatistics` /
`PCAComponentStats` / `PCAStatisticsMetadata` / `ZScoreStats` /
`ResidualStats` domain models, and `config/pca_stats.json` are deleted. The
new strategy + discovery engine are greenfield. The `PriceTracker`,
`Signal`/`TradeLeg`/`Position` plumbing, lifecycle, and runner wiring (after
the ordering fix from the old T-041 item 3) are reused.

### D2 — Basket size: k=3 (triples) with correlation pre-screen. k=4 deferred.

Discovery searches **triples only** (k=3). A correlation pre-screen keeps
only triples where all 3 pairwise log-return correlations exceed
`min_correlation` (default 0.6, tighter than the pair strategy's 0.5 because
3-asset cointegration needs stronger common-trend structure). This typically
cuts candidates 10–20×, making the Johansen workload feasible.

**Why k=3, not k=4:**
- Combinatorics: N=100 → ~4,950 pairs, ~161,700 triples, ~3.9M quads. Quads
  are a 24× jump over triples and need a separate pre-filter stage.
- k=3 already captures the class pairs cannot find (partially-cointegrated
  trios). k=4 adds marginal stability at 4 legs of transaction cost.
- k=4 is a **future extension** gated on k=3 yield validation + compute
  budget. Re-introducing k=4 without validating k=3 first is out of scope.

**Why a correlation pre-screen:**
- Johansen is heavier than pairwise ADF (VAR eigendecomposition). 161,700
  Johansen tests on raw triples is too slow; the pre-screen brings it back
  toward pair-discovery territory.
- The `ProcessPoolExecutor` + `batch_size` + `semaphore_limit` architecture
  (ADR-008) scales to the pre-screened candidate count.

### D3 — Live spread: price-level `w · log(prices)`, z-scored against discovery-time rolling mean/std.

The live strategy computes:
```
spread_t = w · log(current_prices_t)          # price levels, not returns
z_t       = (spread_t - mean_spread) / std_spread
```
where `w` is the cointegrating vector, and `mean_spread` / `std_spread` are
the rolling statistics of `w · log(prices)` over the discovery lookback
window, stored at discovery time (same shape as the pair strategy's
`avg_spread` + the spread std implied by `hedge_ratio`).

**No returns, no return-horizon coupling.** The spread is sampled at whatever
cadence the live `PriceTracker` delivers (tick / accumulation period); the
z-score is on the same scale as the discovery-time z-score because both use
price levels. This eliminates the old return-horizon mismatch entirely.

**One spread per basket** (the strongest cointegrating relation, `r=1`).
Johansen can find up to `N-1` cointegrating vectors; this ADR binds trading
only the **strongest** (the eigenvector for the largest eigenvalue that
passes the trace test). Multiple-vector trading is a future extension and
needs a new ADR.

**Exit uses the entry spread** (`z` of the same `w`), not a per-component max.
This fixes the old T-042 item 3 (exit ignoring the entry component) for free
— there is one spread, one z-score, one exit condition.

### D4 — Sizing contract: `TradeManager` honors `ratio` as relative leg weight; notional from `basket_capital_usd` / `position_budget_usd`.

`TradeManager.execute` (`src/trade_manager.py:307-314`) currently sizes each
leg as `position_budget_usd / len(legs)` — an equal-dollar split that
**ignores `ratio`**. This is changed: `ratio` becomes the **relative leg
weight**, and leg notional = `|ratio_i| / Σ|ratio_j| × basket_notional`. The
notional is `basket_capital_usd` (from `BasketStrategyConfig`) for the basket
strategy and `position_budget_usd` (from `TradeManagerConfig`) for the pair
strategy — the strategy that emits the signal owns the notional field via
`signal.metadata["position_budget_usd"]` (already set at `trade_manager.py:307`).

**This is a cross-component contract change** — `PairsStrategy` also emits
`ratio` (`src/strategies/pair_strategy.py:1013`). The pair strategy's leg2
`ratio` is the OLS hedge ratio; under the new contract, leg2 notional =
`ratio / (1 + ratio) × position_budget_usd` instead of the current
`position_budget_usd / 2`. This is a **behavior change for the pair
strategy** — the pair strategy's tests must be regression-swept and updated
to assert the ratio-weighted sizing. The change makes the pair strategy
correctly dollar-neutral (currently it is not — both legs get equal
notional, which is only neutral if both assets have the same price, which is
never true for crypto pairs).

Leg side: `BUY` if `direction × w_i > 0`, `SELL` otherwise, where `direction
= -sign(z)` (positive z → spread too high → short the spread → direction
= -1). This mirrors the pair strategy's LONG_PAIR / SHORT_PAIR logic,
generalized to N legs.

### D5 — Rename: `MultivariantStrategy` → `BasketStrategy`. File / config / test / script renames.

The name "multivariant" is generic and inaccurate (the strategy is a
*cointegration basket* strategy, not a "multivariant" anything). The rename:

| Old | New |
|---|---|
| `src/strategies/multivariant_strategy.py` | `src/strategies/basket_strategy.py` |
| `MultivariantStrategy` | `BasketStrategy` |
| `MultivariantStrategyConfig` | `BasketStrategyConfig` |
| `strategy_name = "multivariant_strategy"` | `strategy_name = "basket_strategy"` |
| `config/simulation_multivariant.yaml` | `config/simulation_basket.yaml` |
| `tests/unit/test_multivariant_strategy.py` | `tests/unit/test_basket_strategy.py` |
| `scripts/compute_pca_statistics.py` | deleted (replaced by `BasketDiscoveryJob`; no offline pre-compute script — discovery is online/scheduled like pair discovery) |
| `config/pca_stats.json` | deleted (replaced by `discovered_baskets` DB table) |
| `PCABasketStatistics` / `PCAComponentStats` / `PCAStatisticsMetadata` / `ZScoreStats` / `ResidualStats` (`src/domain.py`) | deleted (replaced by `DiscoveredBasket` model in `src/basket_discovery/models.py`) |

**The old file is deleted, not renamed-and-edited.** The new
`basket_strategy.py` is greenfield. Re-introducing the PCA-on-returns model
(`MultivariantStrategy`, `compute_pca_statistics.py`,
`PCABasketStatistics`) requires a new ADR that supersedes this one.

### D6 — Discovery: `BasketDiscoveryJob` mirrors `PairDiscoveryJob` (ADR-008 `BaseJob`). New `discovered_baskets` table + CRUD.

A new `src/basket_discovery/` package mirrors `src/pair_discovery/`:

| Pair (existing) | Basket (new) |
|---|---|
| `src/pair_discovery/engine.py` (`PairDiscoveryEngine`) | `src/basket_discovery/engine.py` (`BasketDiscoveryEngine`) |
| `src/pair_discovery/job.py` (`PairDiscoveryJob`) | `src/basket_discovery/job.py` (`BasketDiscoveryJob`) |
| `src/pair_discovery/models.py` (`DiscoveredPair`, `DiscoveryConfig`) | `src/basket_discovery/models.py` (`DiscoveredBasket`, `BasketDiscoveryConfig`) |
| `src/data_operations/discovered_pairs.py` (CRUD) | `src/data_operations/discovered_baskets.py` (CRUD) |
| `discovered_pairs` DB table | `discovered_baskets` DB table (new Alembic migration) |
| `pairs:updated` / `pairs:invalidate` streams | `baskets:updated` / `baskets:invalidate` streams (new `StreamKey` constants) |
| `PairDiscoveryJob` registered in `Runner._setup` | `BasketDiscoveryJob` registered in `Runner._setup` (sibling) |

**`BasketDiscoveryJob` is a singleton with late-bound strategy** (ADR-008 D3
shape). It gates on the DB (`discovered_basket_crud.get_active_baskets(strategy_name)`,
mirroring ADR-009 D1). `BasketStrategy` is the sole writer to
`discovered_baskets` (mirroring ADR-009 D2). The job is read-only and
publishes `baskets:updated`; `BasketStrategy` consumes it and persists via
`crud.save_baskets`.

**Algorithm pipeline (mirrors pair discovery):**
1. Universe selection (top-K by 24h volume, same as pairs).
2. Correlation pre-screen: keep triples where all 3 pairwise log-return
   correlations exceed `min_correlation`.
3. Johansen test (`statsmodels.tsa.vector_ar.vecm.coint_johansen`) on the
   log-price matrix of each triple → keep triples with `r ≥ 1` at the chosen
   significance level (trace test).
4. Extract the cointegrating vector `w` (eigenvector for the strongest
   cointegrating relation).
5. Spread `s = w · log_prices`; compute rolling mean/std + half-life (AR(1)
   on the spread, same `_compute_half_life` as pairs).
6. Rank by composite score: `correlation × (1 − trace_pvalue) / half_life`
   (same shape as the pair composite score).
7. Persist top-`max_baskets` to `discovered_baskets` + publish `baskets:updated`.

**Significance bar:** stricter than pairs (Bonferroni-corrected for the
larger candidate count, or a tighter `max_trace_pvalue` default). The exact
default is a `BasketDiscoveryConfig` knob; the ADR binds that the default is
stricter than the pair strategy's `max_adf_pvalue = 0.05`.

---

## Consequences

### Positive

- **Mean-reversion is guaranteed by construction** (cointegration defines
  stationarity). The old PCA-on-returns model's empirical-hope mean-reversion
  is gone.
- **The return-horizon mismatch is eliminated structurally** — cointegration
  uses price levels; the spread is horizon-invariant. No resample layer, no
  timeframe coupling between discovery and live.
- **One mental model across both strategies.** The operator, the risk
  manager, the position manager, and the tests all see the same shape:
  spread → z-score → entry/exit. The basket strategy is "a pair with N legs."
- **A new class of signals pairs cannot find.** Partially-cointegrated
  trios (no 2-asset spread stationary, but a 3-asset combination is) are the
  regime where baskets add the most. The operator's "very few pairs"
  symptom predicts this regime is present in the universe.
- **More absolute discoveries from combinatorics.** N=100 → ~161,700 triple
  candidates vs ~4,950 pair candidates. Even at a lower per-candidate pass
  rate, absolute basket count exceeds pair count.
- **Discovery reuses the existing architecture.** `BaseJob` /
  `ProcessPoolExecutor` / correlation pre-screen / half-life / composite
  rank all carry over. No new scheduling abstraction, no new infra.
- **The sizing contract (D4) fixes a latent pair-strategy bug.** The pair
  strategy's current equal-dollar sizing is only dollar-neutral if both
  assets have the same price — never true for crypto. The ratio-weighted
  sizing makes it correctly dollar-neutral.
- **The rename (D5) makes the codebase honest.** "BasketStrategy" describes
  what the strategy is; "MultivariantStrategy" described nothing specific.

### Negative

- **Larger change than fixing the existing code.** The PCA implementation is
  deleted, not patched. The old T-040/T-041/T-02 bug fixes are moot (the
  bugs are in deleted code). This is a rewrite, not a refactor.
- **More compute per discovery run.** 161,700 Johansen tests (pre-screened
  down ~10–20×) vs 4,950 ADF tests. The job runs longer. Mitigation: the
  correlation pre-screen + `ProcessPoolExecutor` parallelism; the job is
  scheduled, not on the hot path.
- **False-positive risk.** More candidates → more false cointegration at any
  fixed p-value. Needs a stricter significance bar (D6) or multiple-test
  correction. The composite-score ranking helps but does not replace it.
- **Each basket trade costs more.** 3 legs of commission + slippage vs 2.
  More things can break (one asset de-lists, one goes parabolic). The
  profitability gate (commission = `2 × rate × Σ|weight|`) matters more for
  baskets than pairs because the cost floor is higher.
- **The sizing-contract change (D4) is a behavior change for the pair
  strategy.** Pair-strategy tests must be regression-swept and updated to
  assert ratio-weighted sizing. This is deliberate (the old equal-dollar
  sizing was a latent bug) but it touches working code.
- **New DB table + migration.** `discovered_baskets` requires an Alembic
  migration. The pair strategy's `discovered_pairs` table is unchanged.
- **`statsmodels.tsa.vector_ar.vecm.coint_johansen` is already a dependency**
  (`statsmodels==0.14.4` in `requirements.txt`), but Johansen is heavier
  than ADF and has more numerical edge cases (singular covariance, near-unit
  roots). The engine must handle these gracefully (return None, not crash).

### Neutral

- The `baskets:updated` / `baskets:invalidate` streams are new events in the
  `baskets:*` family; they mirror the `pairs:*` family shape (one-publisher /
  one-consumer for invalidate; job → strategy for updated).
- The `BasketStrategy` does not implement `set_pause_level` (same as the old
  `MultivariantStrategy`); it is silently skipped by
  `Runner.set_pause_level` per ADR-014 D1/D3. Adding pause-level support to
  the basket strategy is a future extension, not blocked by this ADR.

---

## Alternatives Considered

### A1 — PCA-on-returns (Path B, the existing model): fix the bugs, keep the model

Fix the `AttributeError`s (old T-040), fix the return-horizon mismatch
(resample live ticks to 1h, or change the training timeframe to 0.5s), fix
the sizing contract, fix the logic bugs. Keep PCA-on-returns as the model.

**Rejected** because: (1) mean-reversion is empirical, not guaranteed —
breaks in regime changes, which is the primary failure mode for crypto
stat-arb; (2) the return-horizon coupling is inherent to returns-based
models — any fix is a patch (resample layer, or timeframe alignment) that
adds complexity and a new failure surface; (3) it is a *different strategy*
from the pair one (Avellaneda-Lee return-dispersion, not cointegration),
which means two mental models, two failure modes, two test shapes; (4) the
operator's question ("can we use linear regression like the pair strategy?")
signals the desire for one mental model, not two.

### A2 — Engle-Granger N-asset (OLS one asset on the rest)

Extend the pair strategy's OLS to N assets: pick one asset as dependent,
regress on the other N−1, test residuals with ADF. One cointegrating vector.

**Rejected** because: (1) asymmetric — the hedge vector changes depending on
which asset is "dependent," and there is no principled way to pick; (2) OLS
assumes exogenous regressors, violated when all assets are I(1) — the
estimator is biased; (3) finds only **one** cointegrating vector; (4)
Johansen is the principled generalization (symmetric, unbiased, finds all
vectors) and is already a dependency. Engle-Granger N-asset is the weak
version of Johansen.

### A3 — k=4 (quads) from the start

Search quads as well as triples for more stability and more candidates.

**Rejected** because: (1) 3.9M candidates (N=100) is a 24× jump over
triples and needs a separate pre-filter stage that does not exist yet; (2)
k=3 already captures the class pairs cannot find; (3) 4 legs of transaction
cost for marginal stability gain; (4) validate k=3 yield first, then decide
on k=4 with evidence. k=4 is a future extension gated on k=3 results.

### A4 — Multiple cointegrating vectors per basket

Johansen finds up to N−1 vectors; trade all of them as independent signals
within one basket.

**Rejected for this ADR** because: (1) one spread per basket is simpler and
matches the pair strategy's mental model; (2) multiple vectors within one
basket creates cross-vector position-management complexity (which vector
fired the exit? do you close all legs or just the ones for that vector?);
(3) the strongest cointegrating relation is the most reliable; (4)
multi-vector trading is a future extension and needs its own ADR to bind the
position-management semantics.

### A5 — Keep the offline pre-compute script (`compute_pca_statistics.py` → `compute_basket_statistics.py`)

Compute Johansen offline, store to JSON, load at startup (mirroring the old
PCA pre-compute flow).

**Rejected** because: (1) the pair strategy's online/scheduled discovery
(`PairDiscoveryJob`) is the proven pattern in this repo; (2) online
discovery lets baskets expire and refresh on a schedule (the 48h expiry
pattern from ADR-013 transfers directly); (3) an offline script + JSON file
is a manual operator step that the operator's "very few pairs" symptom
suggests is not being run often enough; (4) the `BasketDiscoveryJob` can
reuse the `ProcessPoolExecutor` for the heavy Johansen computation, so there
is no hot-path cost.

### A6 — Don't rename; keep "MultivariantStrategy"

Avoid the rename churn (runner, config, tests, docs all reference the old
name).

**Rejected** because: (1) "multivariant" is generic and inaccurate — the
strategy is a cointegration *basket* strategy; (2) the rewrite is greenfield
anyway (the old file is deleted), so the rename is free — the new file is
`basket_strategy.py` from the start; (3) an honest name reduces onboarding
confusion ("what does multivariant mean?" vs "obviously a basket strategy").

### A7 — Don't change the `TradeManager` sizing contract; keep equal-dollar split

Avoid the cross-component behavior change. Size basket legs with a
strategy-local sizing pass before publishing the signal.

**Rejected** because: (1) the pair strategy *also* emits `ratio` and *also*
suffers from the equal-dollar bug (it is not dollar-neutral); fixing it
strategy-local leaves the pair strategy broken; (2) the sizing contract is a
`TradeManager` responsibility (it owns `position_budget_usd`), not a
strategy responsibility; (3) the regression sweep of pair-strategy tests is
deliberate (the old sizing was a latent bug) and lands in the same PR.

### A8 — Use the existing `discovered_pairs` table with a `basket` strategy_type

Avoid the new table + migration by storing baskets in `discovered_pairs`
with a nullable `asset_3` column.

**Rejected** because: (1) `discovered_pairs.pair` is a `tuple[str, str]` —
extending it to N assets changes the column type and every CRUD query; (2)
the pair CRUD (`get_active_pairs`, `save_pairs`, `invalidate_pair`) is
pair-shaped (2-asset); a basket CRUD is basket-shaped (N-asset + cointegrating
vector + spread stats); (3) mixing the two in one table couples the
strategies' storage contracts; (4) a new table + migration is cheap and
keeps the two strategies' storage decoupled.

### A9 — Scale the pair strategy instead (more pairs, tighter discovery)

Abandon baskets; instead run more pairs with tighter discovery thresholds.

**Rejected as a replacement for baskets** (valid as a parallel strategy):
(1) pairs cannot find partially-cointegrated trios by construction — this is
the class of signals the operator's "few pairs" symptom points to; (2)
baskets and pairs are complementary, not substitutes — the repo can run both;
(3) the operator asked for baskets specifically. **Scaling pairs is a valid
parallel optimization** but does not address the class of signals baskets
add.

### A10 — PCA on prices (not returns), as the design doc originally described

Fix the design-doc/code drift by doing PCA on price levels, matching the
doc's pseudocode.

**Rejected** because: (1) PCA on non-stationary price levels is
statistically invalid (eigenvectors of a non-stationary covariance matrix
are not meaningful); (2) the design doc was wrong, not the code — the code's
use of returns was the correct call for PCA, but PCA-on-returns is the wrong
model for this strategy (see D1); (3) this would replace one broken model
with a more broken one.

---

## Compliance

- **ADR-008 D2/D3** preserved: `BasketDiscoveryJob` subclasses `BaseJob` and
  registers via `Scheduler`. It is a singleton with late-bound strategy
  (same shape as `PairDiscoveryJob` post-ADR-009). No direct
  `AsyncIOScheduler` writes.
- **ADR-009 D1/D2** preserved (mirrored for baskets): the job gates on the
  DB (`get_active_baskets`), not the strategy; `BasketStrategy` is the sole
  writer to `discovered_baskets`. The job never calls `save_baskets`.
- **ADR-013 D2** preserved (mirrored for baskets): `BasketDiscoveryConfig.default_expiry_hours`
  is the absolute expiry cap; no `expiry_factor` formula. Baskets expire on
  the same 48h default as pairs.
- **ADR-014 D1/D3** preserved: `BasketStrategy` does not implement
  `set_pause_level` and is silently skipped by `Runner.set_pause_level`.
  Reaching into `strategy.pause_level` from the bot is forbidden (same
  anti-pattern as for `MultivariantStrategy` / `trend_strategy`).
- **AGENTS.md anti-patterns** preserved: no sync I/O on the hot path
  (`BasketStrategy.on_tick` is async; Johansen is in the discovery job on
  `ProcessPoolExecutor`, not on the hot path); no bypassing the event bus
  (discovery publishes `baskets:updated`; the strategy consumes it); no
  modifying position state outside the Position Manager.
- **Methodology §6 (DoD)** applied: tests + lint + type-check + coverage are
  enforced by the TRACKER T-040 acceptance criteria; the hot-path test (the
  gap that let the old `AttributeError`s ship) is a binding acceptance
  criterion; `make test-integration` is required because `src/trade_manager.py`
  is touched (the sizing contract).

---

## References

- `docs/adrs/adr-008-unified-scheduler.md` — D2 (no `AsyncIOScheduler` writes
  from outside `Scheduler`); D3 (`BaseJob` singleton with late-bound strategy).
- `docs/adrs/adr-009-pair-discovery-decoupling.md` — D1 (job gates on DB, not
  strategy); D2 (strategy is sole writer to the discovery table). Mirrored
  for baskets.
- `docs/adrs/adr-013-manual-pair-invalidation.md` — D2 (`default_expiry_hours`
  absolute cap, no `expiry_factor`). Mirrored for baskets.
- `docs/adrs/adr-014-pause-levels.md` — D1/D3 (`Runner.set_pause_level` is
  the single dispatcher; strategies that don't implement it are skipped).
- `src/pair_discovery/engine.py` — the pattern `BasketDiscoveryEngine`
  mirrors (`_compute_half_life`, `_filter_and_rank_sync`, `analyze_pairs_sync`
  → `analyze_baskets_sync`, `_fetch_historical_data`).
- `src/pair_discovery/models.py` — the pattern `DiscoveredBasket` +
  `BasketDiscoveryConfig` mirror.
- `src/strategies/pair_strategy.py` — the live strategy pattern
  `BasketStrategy` mirrors (spread → z-score → entry/exit → Signal with
  `ratio`-weighted legs).
- `src/trade_manager.py:307-314` — the sizing-contract site D4 changes.
- `statsmodels.tsa.vector_ar.vecm.coint_johansen` — the Johansen test
  implementation (already in `requirements.txt`).
