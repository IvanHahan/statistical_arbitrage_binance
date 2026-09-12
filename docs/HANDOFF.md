# handoff.md (canonical schema v1.1)

## Context Snapshot
- **ADR-028** walk-forward basket backtest is implemented **and has
  returned a verdict**: k=3 Johansen on hourly Binance USDT-M perps is
  not cointegrated out of sample.
- Live `basket_strategy_3` is untouched and running in dry-run, so no
  capital is at risk while this is decided.
- Prior: ADR-027 Finviz equity universe still local / pending commit.

## Active Task(s)
- T-059 / ADR-028 complete through findings. Open decision: whether to
  disarm `basket_strategy_3`.

## Decisions Made
- Reuse `analyze_baskets_sync`; freeze `(w, mean, std)` at as-of `T`.
- OOS gate (ADR-028 D6) splits the lookback into fit + hold-out; gates on
  the *fraction* of hold-out bars outside the band, not the single max,
  because max-of-N grows with N.
- Every result reads against a random-OLS-triple null (D7), and against
  gross-per-trade vs the round-trip cost bar.

## Changes Since Last Session
- `8afcbef` — `src/basket_backtest/` harness + CLI + ADR-028 + T-059.
- `e6854d7` — `validation.py` (OOS gate), `control.py` (random null),
  cost-bar metrics, CLI flags, 18 unit tests.
- ADR-028 gained a Findings section; TRACKER T-059 carries the evidence.

## Validation & Evidence
- `pytest tests/unit/test_basket_backtest.py -q` → 18 passed
- `flake8` + `mypy src/basket_backtest --follow-imports=skip` clean
- Server run (26 folds, 90d lookback, H=7d, top-40): 182 trades, net
  −$61.34, gross −$6.74, commission −$54.60, MR 12.6%, z-stop 51.1%
- Counterfactual: holding the 93 stopped trades loses $415 more; they run
  to a median 7.6 sigma after the stop
- OOS gate: 0/36 survive; median hold-out max |z| 19.6, std 6.2x fit,
  72% of bars beyond 3 sigma. Zero survivors at min_half_life 8h/12h and
  p<0.001 too
- Null: random OLS triples gross −$139 vs Johansen −$7

## Risks & Unknowns
- Findings are Binance USDT-M / 1h / k=3 specific; k=2 and k=5 were not
  re-tested under the OOS gate.
- Daily-bar or longer-horizon variants would cut fee drag per unit of
  edge but were not tested.
- Artifacts (`artifacts/`) are gitignored; the server copies under
  `/root/projects/statistical_arbitrage_binance/artifacts/basket_backtest/`
  are the raw evidence.

## Next Steps
Decided this session: `basket_strategy_3` stays in **dry-run** (not
disarmed) as a live sanity check, the basket-edge search is **closed**,
and the verdict plus forward conditions are written up in
[ADR-029](docs/adrs/adr-029-structural-mean-reversion.md).

If mean reversion is revisited, ADR-029 D4/D5 are the entry point:
Treasury curve butterflies first, and the engine work listed in D5
(DV01-weighted spreads, back-adjusted futures, daily bars, an IBKR bar
source) is required before the harness can test any of it. Do **not**
retune exits — that space is exhausted (ADR-028 finding 4).

Also on the branch: three **pre-existing** unit failures unrelated to
this work (`test_basket_mean_reversion_bug.py` ×2,
`test_config_exchange_guard.py` ×1), verified failing before these
changes.

## Status Summary
✅ — T-059 / ADR-028 delivered with a negative result; ADR-029 records
the decision. The harness works and the mined-basket premise does not
hold out of sample. Binance basket stays dry-run; `zscore_adverse_expansion`
disabled where it was structurally unreachable.
