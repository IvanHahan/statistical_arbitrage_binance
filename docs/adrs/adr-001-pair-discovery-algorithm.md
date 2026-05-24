# ADR-001: Pair Discovery Algorithm

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-05-24 |
| **Author** | Ivan Hahanov |

---

## Context

Statistical arbitrage strategies depend on identifying asset pairs whose price spreads exhibit stable mean-reverting behavior. Hardcoding pairs is fragile: correlations break down as market regimes shift, new instruments list, and delistings occur. Without an automated discovery mechanism, the strategy would trade on stale relationships, leading to unhedged exposure and degraded performance. We need a systematic, repeatable process for finding viable pairs from a configurable universe of tradeable assets.

## Decision

We will use a **3-stage pipeline** for pair discovery:

1. **Correlation screening** — Compute the Pearson correlation of returns over a lookback window for all candidate pairs. Pairs below a threshold are discarded early to reduce the search space.
2. **ADF cointegration test** — For surviving pairs, form the price spread and run the Augmented Dickey-Fuller (ADF) test. Only pairs with a stationary spread (low p-value) proceed.
3. **Half-life ranking** — Estimate the Ornstein-Uhlenbeck half-life of the spread. Pairs are ranked by a composite score that balances relationship strength with mean-reversion speed.

**Ranking formula:**

```
score = correlation * (1 - adf_pvalue) / half_life
```

This balances the strength of the relationship (correlation), the statistical confidence in mean reversion (`1 - adf_pvalue`), and the speed of mean reversion (inverse half-life).

**Filter defaults:**

| Parameter | Default | Rationale |
|---|---|---|
| `min_correlation` | 0.7 | Filters out weakly related pairs early; strong enough to suggest a genuine economic link |
| `max_adf_pvalue` | 0.05 | Standard 5% significance level; rejects non-stationary spreads |
| `max_half_life` | 240h (10 days) | Matches typical strategy holding periods (minutes to hours); slower mean reversion implies capital is tied up too long |

## Alternatives Considered

| Approach | Why Not Chosen |
|---|---|
| **Distance method** (normalized price divergence) | Simpler to implement but less robust. It assumes a fixed hedge ratio and provides no statistical guarantee that the spread is mean-reverting. |
| **PCA-based pair selection** | Excellent for basket trading and dimensionality reduction, but overkill for pairwise strategies. Adds complexity without clear benefit for our use case. |
| **Kalman filter for dynamic hedge ratio** | More accurate hedge ratio estimation over time, but computationally expensive and adds significant implementation complexity. Can be adopted later as an enhancement. |
| **Machine learning pair selection** | Requires labeled training data (which we do not have) and carries a high risk of overfitting to historical regimes. Not justified given the interpretability and reliability of classical statistical tests. |

## Rationale

- **Correlation alone is insufficient.** High correlation can be spurious or driven by a common trending factor. It does not guarantee that the spread between two assets will revert to a mean.
- **ADF validates stationarity.** The ADF test provides a statistical foundation for believing the spread is mean-reverting, not just historically correlated.
- **Half-life predicts turnover.** The estimated half-life directly maps to expected holding period and capital turnover. This aligns with the strategy's target frequency (minutes to hours) and allows us to rank pairs by how quickly they are likely to generate tradeable signals.
- **The composite score is interpretable.** Each component has a clear economic meaning, making it easy to tune thresholds and diagnose why a pair was selected or rejected.

## Consequences

### Positive

- Automated, repeatable pair discovery that adapts to market regime changes.
- Each stage has a clear statistical justification and tunable parameters.
- The ranking score directly encodes strategy-relevant properties (speed + strength of mean reversion).

### Negative / Risks

- **Pairs need periodic rediscovery.** Relationships decay over time; the pipeline must be re-run on a schedule (e.g., weekly) to avoid stale pairs.
- **Computational cost is O(n²)** on the universe size. For large universes (e.g., 500+ assets), the correlation and ADF stages become expensive. This is mitigated by the early correlation filter.
- **Half-life estimation can be noisy** with short lookback windows. A minimum lookback period should be enforced (e.g., 90 days of hourly data) to stabilize the estimate.
- **ADF test assumes linear cointegration.** Non-linear relationships will be missed; this is an accepted limitation of the classical approach.

## References

- Gatev, E., Goetzmann, W. N., & Rouwenhorst, K. G. (2006). Pairs Trading: Performance of a Relative-Value Arbitrage Rule. *Review of Financial Studies*, 19(3), 797–827.
- Vidyamurthy, G. (2004). *Pairs Trading: Quantitative Methods and Analysis*. Wiley.
- Chan, E. P. (2013). *Algorithmic Trading: Winning Strategies and Their Rationale*. Wiley. (Chapter 3: Mean Reversion of Stocks)
