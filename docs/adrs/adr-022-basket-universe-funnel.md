# ADR-022: Basket discovery universe funnel (liquidity → sample → cluster → Johansen)

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-09-01 |
| **Author** | Ivan Hahanov |
| **Supersedes** | — |
| **Supersedes by** | — |

---

## Context

Basket discovery (`BasketDiscoveryJob` + `BasketDiscoveryEngine`) runs Johansen
cointegration on a symbol universe. On Binance, `universe: top100` always
selects the same high-volume perps. On IBKR futures v1, the universe is an
explicit YAML list. Johansen does not scale to unconstrained thousands of names;
desks use liquidity screen → cheap grouping → cointegration only within
clusters.

ADR-017 requires **one `BasketDiscoveryJob` per basket strategy instance**.
ADR-019 requires the **same job and engine** for Binance and IBKR. Venue
differences must not introduce `IBKRBasketDiscoveryJob`.

---

## Decision

### D1 — One job, pluggable funnel modules

Keep `BasketDiscoveryJob` as the sole scheduled discovery worker. Universe
construction moves to `src/basket_discovery/universe/`:

1. **Builder** — exchange-specific liquid pool (Binance volume rank, IBKR
   futures roots + liquidity proxy, explicit YAML list).
2. **Sampler** — draw `universe_sample_size` from the pool (`top_n`,
   `weighted`, `stratified`, `epsilon`, `rotate`) with optional `core_symbols`.
3. **Grouper** (optional) — correlation clustering before greedy Johansen seeds.

`BasketDiscoveryJob._resolve_universe()` delegates to
`resolve_discovery_universe(client, config, exchange=..., strategy_name=...)`.

### D2 — Config on `BasketDiscoveryConfig`

New fields: `liquid_pool_size`, `universe_sample_size`, `sample_method`,
`sample_epsilon`, `sample_seed`, `sample_weight_alpha`, `core_symbols`,
`cluster_mode`, `max_cluster_size`, `seed_sample_method`, `min_pair_correlation`.

`universe: top100` remains backward-compatible (pool=100, sample=100, `top_n`).
`universe: auto_liquid` uses `liquid_pool_size` + sampler.

### D3 — Engine extensions (same class)

`_greedy_basket_search` respects `cluster_mode=correlation` (seed pairs only
within clusters) and `seed_sample_method=weighted_corr` (stochastic seeds).

### D4 — IBKR equities out of scope

Equity liquidity scanner + GICS requires a future ADR superseding ADR-019
futures-only scope. This ADR covers Binance crypto and IBKR **futures roots**.

---

## Consequences

- No new `BaseJob` subclass or scheduler registration.
- `BasketDiscoveryJob` accepts optional `exchange` for builder dispatch.
- Unit tests for samplers and cluster-scoped greedy seeds.
- IBKR `fetch_all_tickers` may remain empty; futures pool uses contract map +
  per-symbol book ticker liquidity proxy.

---

## Anti-patterns

- Do not add `IBKRBasketDiscoveryJob` or per-exchange discovery engine classes.
- Do not bypass the funnel with hardcoded universe logic in the job.
