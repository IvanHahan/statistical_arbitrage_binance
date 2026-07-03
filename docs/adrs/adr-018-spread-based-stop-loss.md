# ADR-018: Per-pair/basket stop-loss and max-holding-period from spread variance

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-06-26 |
| **Author** | Dev |
| **Supersedes** | — |
| **Superseded by** | — |

---

## Context

The risk manager (`src/risk_manager/manager.py`) applies a **single global**
`stop_loss_pct` (default 2%) to every position regardless of strategy, pair,
or basket. A fixed threshold is fragile because:

- **High-volatility pairs** (wide spread std) get stopped out on normal
  noise, killing valid mean-reversion trades.
- **Low-volatility pairs** bleed unnecessary drawdown before reaching the
  fixed threshold.
- **Entry z-score varies** — a position entered at |z| = 2.0 has more room
  to move before the spread has structurally broken down than one entered
  at |z| = 2.8, but the global stop loss treats them identically.
- The same issue applies to `max_holding_period` — a pair with a 2-hour
  half-life and one with a 20-hour half-life share the same timeout clock.

Pair and basket discovery already compute the statistics needed for
pair-specific risk (spread std, half-life). The pair strategy already stamps
`std_spread` and `mean_spread` in `Signal.metadata` at position-open time,
and these flow into `Position.metadata`. The infrastructure for per-position
risk is present; the risk manager simply does not read it.

---

## Decision

### D1 — Risk manager reads per-position stop-loss and holding period from metadata

`RiskManager._check_positions_for_symbol` checks
`position.metadata.get("stop_loss_pct")` before falling back to
`self.config.stop_loss_pct`. Same for `max_holding_period`:

```python
# RiskManager._check_positions_for_symbol
stop_loss_pct = position.metadata.get("stop_loss_pct", self.config.stop_loss_pct)
max_holding_period = position.metadata.get(
    "max_holding_period",
    self.config.max_holding_period,
)
```

This is a **2-line change** in the risk manager. No new config fields, no
new component contracts. The trailing stop and take-profit logic remain
global (scoped to a future ADR if needed).

### D2 — Strategies stamp per-position risk thresholds in Signal metadata

Each strategy stamps `stop_loss_pct` (and optionally `max_holding_period`)
in the `metadata` dict when opening a position. The risk manager reads them
independently of which strategy produced them.

### D3 — Pairs: `stop_loss_pct` derived from live spread std

In `PairsStrategy.open_position()`, compute:

```python
# The spread std (from _analyze_spread) is in price units (USDT).
# A stop of k × std_spread maps roughly to this PnL%:
#   PnL% = (Q₁ × k × std_spread) / total_entry_value
# Since the position is sized ratio-wise, the approximation:
avg_entry_price = (price1 + abs(ratio) * price2) / 2
stop_loss_pct = config.stop_loss_spread_multiplier * analysis.std_spread / avg_entry_price
```

Add `stop_loss_spread_multiplier: float = 3.0` to `PairsStrategyConfig`. The
default 3.0 means "exit if the spread moves roughly 3 standard deviations
past entry in the adverse direction" (≈99.7th percentile for a normal
distribution — a regime-shift detector, not a noise filter).

Also stamp `max_holding_period` from the pair's discovery half-life:

```python
max_holding_period = int(pair_state.metadata.half_life_hours * config.half_life_multiplier * 3600)  # seconds
```

Add `half_life_multiplier: float = 5.0` to `PairsStrategyConfig`. Default
5× half-life means an 8h half-life pair gets a 40h timeout instead of the
global 24h; a 2h half-life pair gets 10h.

### D4 — Baskets: `stop_loss_pct` from discovery spread std

For baskets, the spread is `w · log(prices)` (log-price units, dimensionless).
The `stop_loss_pct` is computed at position-open time from the
basket's discovery-time `spread_std` and the entry price levels:

```python
# The basket spread delta maps to PnL via leg quantities.
# Approximate: total_entry_value ≈ Σ (qty_i × price_i)
# spread_delta_in_log_units = k × spread_std
# For small moves, PnL% ≈ spread_delta_in_log_units (in the direction of w).
# Conservative heuristic:
avg_basket_price = sum(price_i for price_i in current_prices) / len(current_prices)
stop_loss_pct = config.stop_loss_spread_multiplier * basket.spread_std / avg_basket_price
```

Add `stop_loss_spread_multiplier: float = 3.0` and
`half_life_multiplier: float = 5.0` to `BasketStrategyConfig`.

### D5 — No new DB columns, no new streams, no new config sections

Per-position thresholds travel in `Position.metadata` (a `dict` field that
already exists and is persisted). No migration is needed. The only config
additions are two optional fields on existing strategy config models
(backward-compatible; default 3.0 / 5.0 means unchanged behaviour for
existing deployments).

### D6 — The live pair spread std, not the discovery spread std, drives pairs

For pairs, the `std_spread` from the strategy's live `_analyze_spread` (EMA
candles) is used, not the discovery-period `spread_std` (which is not
persisted on `DiscoveredPair`). The live std reflects current market
regime, which is the right measure for a stop-loss threshold. For baskets,
the discovery `spread_std` is used (the basket strategy z-scores against
discovery stats, so the stop should be consistent with that same
distribution).

### D7 — Stop-loss and max-holding-period hits invalidate the basket/pair

When the Risk Manager closes a position via `FORCE_CLOSE` because the
stop-loss (`STOP_LOSS_HIT`) or max-holding-period
(`HOLDING_PERIOD_EXCEEDED`) threshold was breached, the mean-reversion
edge is considered broken for that basket/pair. The strategy's
`on_position_closed` handler reads the close reason from
`position.metadata` and soft-expires the corresponding basket/pair by
calling `basket_manager.expire_basket` / `pair_manager.expire_pair`
(`expires_at = now()`). This blocks new entries while allowing any
existing positions to exit normally. The subsequent `cleanup()` pass
hard-deletes the row once the last position is gone.

**Close reasons that do NOT invalidate:**

- `TRAILING_STOP_HIT` — the position was profitable and was closed on a
drawdown; this is a profit-protection exit, not a breakdown of the
cointegration signal.
- `TAKE_PROFIT_HIT` — the trade succeeded; the basket/pair remains valid.
- `MEAN_REVERSION` / `FULL_REVERSION` — the strategy's own normal exit;
  the basket/pair remains valid.
- Manual or any other close whose `triggered_by` is not `risk_manager`.

**Reasoning:** A stop-loss hit means the spread moved roughly
`3 × spread_std` against the position, and a max-holding-period hit means
the spread did not revert within `5 × half_life`. Both are strong
evidence that the statistical relationship has weakened or shifted. The
operator can still re-discover the basket/pair on the next discovery
cycle if it cointegrates again; the expiry is a soft-delete, not a
permanent ban. A trailing stop, by contrast, is triggered after the
position has unrealized profit, so it does not indicate a broken
basket/pair.


- **Z-score stop in the risk manager itself**: The risk manager could
  compute the current z-score from price trackers and check it, avoiding
  the PnL% conversion. Rejected because it would require the risk manager
  to be strategy-aware and maintain per-pair/basket spread state — a
  significant increase in complexity for marginal benefit. The PnL% stop
  with a pair-derived threshold is a good enough approximation.

- **Persist `spread_std` on `DiscoveredPair`**: Would allow zero-lookahead
  backtesting (the discovery-period std, not the live one). Rejected for
  now because the live std is the right measure for stop loss, and the
  added column / migration overhead isn't justified. Can be added in a
  follow-up (proposed T-044f).

- **Spread-unit stop in position metadata (not PnL%)**: Store `stop_loss_k`
  (e.g. 3.0 spread standard deviations) and have the risk manager compute
  PnL at check time. Rejected because it would require the risk manager
  to know the pair's hedge ratio and current spread — it touches exchange
  price data and strategy internals. The metadata-based PnL% approach
  keeps concerns cleanly separated.

- **Per-pair `half_life_multiplier` override in discovery config**: A
  per-pair knob would be too granular to be useful. Strategy-level defaults
  (from `PairsStrategyConfig` / `BasketStrategyConfig`) are the right
  granularity — one tune per strategy, and the formula naturally varies the
  timeout per pair based on each pair's own half-life.

---

## Consequences

**Pros:**
- Every pair and basket gets a stop-loss threshold proportional to its own
  natural volatility — tighter for stable pairs, looser for volatile ones.
- The max holding period is proportional to each pair's mean-reversion
  speed — faster pairs get tighter timeouts, slower pairs get more room.
- Stop-loss and max-holding-period hits automatically invalidate the
  underlying basket/pair (soft-delete), preventing immediate re-entry into
  a broken statistical relationship while allowing existing positions to
  exit normally.
- Trailing-stop and take-profit exits are correctly treated as
  profit-protection or successful exits, so the basket/pair remains
  active and can be re-entered.
- Minimal code changes: ~2 lines in the risk manager, ~20 lines across two
  strategies and two managers, ~6 lines of new config fields.
- No DB migration, no new streams, no new modules. Fully backward-compatible
  (defaults preserve existing behaviour).
- The infrastructure (metadata flow Signal → Position → RiskManager) is
  already in place and tested.

**Cons:**
- The PnL% → spread conversion is an approximation. For large spread moves
  or extreme hedge ratios, the relationship between spread delta and PnL%
  is non-linear. This is acceptable because (a) the stop is a safety net
  not a precision instrument, and (b) the current global 2% is also an
  arbitrary number.
- The live pair spread std may not match the discovery-period spread std if
  the market regime has shifted. A pair discovered when vol was 1% might
  now have 5% spread std, and the live tracker will correctly widen the
  stop. This is arguably a feature.
- Basket stop-loss conversion is even more approximate (log-space spread).
  The `avg_basket_price` heuristic is coarse, but the approach is still
  better than a single global for pairs with drastically different basket
  compositions.

**Follow-ups:**
- Backtesting the stop-loss formula against historical pairs to tune the
  default `stop_loss_spread_multiplier` from 3.0 to an empirically
  calibrated value.
- Persisting `spread_std` on `DiscoveredPair` for zero-lookahead backtesting.

---

## Compliance

- **AGENTS.md**: New anti-pattern block: "Reaching into `position.metadata` to
  set `stop_loss_pct` outside the strategy is forbidden. The strategy is the
  sole writer; the risk manager is the sole reader."
- **DESIGN.md**: § 13 Risk Manager updated to document per-position metadata
  read path. § 2 Components (PairsStrategy / BasketStrategy) updated to
  document the `stop_loss_spread_multiplier` and `half_life_multiplier`
  config fields and their effect on position metadata.
- **Tests**:
  - New `tests/unit/test_risk_manager_per_position_stop_loss.py`: risk manager
    reads `stop_loss_pct` from metadata; falls back to global config when
    metadata field absent.
  - New `tests/unit/test_pair_strategy_spread_stop_loss.py`: pair strategy
    stamps `stop_loss_pct` and `max_holding_period` on Signal metadata at
    position-open; values match formula with config defaults.
  - New `tests/unit/test_basket_strategy_spread_stop_loss.py`: basket strategy
    stamps `stop_loss_pct` on Signal metadata at position-open.
  - New `tests/unit/test_pair_strategy.py` cases (T-045): `on_position_closed`
    expires the pair on `STOP_LOSS_HIT` and `HOLDING_PERIOD_EXCEEDED`, and
    keeps it on `TRAILING_STOP_HIT`, `TAKE_PROFIT_HIT`, and
    `MEAN_REVERSION`.
  - New `tests/unit/test_basket_strategy.py` cases (T-045): `on_position_closed`
    expires the basket on `STOP_LOSS_HIT` and `HOLDING_PERIOD_EXCEEDED`, and
    keeps it on other close reasons.
  - New `tests/unit/test_pair_manager.py` cases (T-045): `find_pair_for_position`
    returns the tracked pair matching a position's leg symbols.

---

## References

- `src/risk_manager/manager.py` — current global `stop_loss_pct` check at
  `_is_combined_stop_loss_hit` (line 282); publishes `FORCE_CLOSE` with
  `metadata.reason` in `{"STOP_LOSS_HIT", "HOLDING_PERIOD_EXCEEDED",
  "TRAILING_STOP_HIT", "TAKE_PROFIT_HIT"}` and `triggered_by="risk_manager"`.
- `src/strategies/pair_strategy.py` — `_manage_entries` → `open_position`
  stamps metadata dict (lines 727–741); `_analyze_spread` computes
  `std_spread` (line 656). `on_position_closed` now reads
  `position.metadata["triggered_by"]` / `"reason"` and calls
  `pair_manager.expire_pair` for `STOP_LOSS_HIT` /
  `HOLDING_PERIOD_EXCEEDED` (T-045).
- `src/strategies/pair_manager.py` — `expire_pair` soft-deletes a pair
  (`expires_at = now()`); `find_pair_for_position` maps a closed position
  back to its tracked pair (T-045).
- `src/strategies/basket_strategy.py` — `on_position_closed` reads
  `position.metadata["basket_assets"]` and calls
  `basket_manager.expire_basket` for `STOP_LOSS_HIT` /
  `HOLDING_PERIOD_EXCEEDED` (T-045).
- `src/strategies/basket_manager.py` — `expire_basket` soft-deletes a
  basket (`expires_at = now()`) (T-045).
- `src/domain.py::Position.metadata` — already a `dict` field (line 100)
  that flows from Signal metadata through ExecutionResult to Position.
- ADR-013 § D2 — `default_expiry_hours` replaces the `lookback_days ×
  expiry_factor` formula (same pattern: use a discovery-derived value
  instead of a global constant).
