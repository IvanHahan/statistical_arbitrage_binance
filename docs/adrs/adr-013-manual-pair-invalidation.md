# ADR-013: Manual Pair Invalidation + 48h Default Expiry

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-06-20 |
| **Author** | Ivan Hahanov |
| **Supersedes** | — |
| **Superseded by** | — |

---

## Context

The pair-discovery pipeline (T-026, ADR-009) currently lets pairs
drift through three lifecycle transitions:

1. **Discovery** — `PairDiscoveryJob` runs on a schedule (or via
   `/discover_pairs`), persists rows to `discovered_pairs`, and
   publishes `pairs:updated`.
2. **Expiry** — `expires_at` is set to `discovered_at + lookback_hours
   * expiry_factor`; today that is `60d × 24h × 0.3 = 432h ≈ 18d`
   (`config/simulation.yaml` defaults). Pairs whose `expires_at` has
   passed are marked `OBSOLETE` in the strategy's in-memory
   `PairState`; new entries are blocked; existing positions continue
   to close normally.
3. **Auto-removal** — once the last open position for an obsolete
   pair closes, `PairsStrategy.on_position_closed` physically
   removes the pair from in-memory state and (for the
   `on_symbols_untradeable` path) hard-deletes the row from
   `discovered_pairs`.

Two operator-visible gaps surfaced in 2026-06-20 review:

**(a) No manual invalidation path.** A pair that the operator knows
is broken (regime change, exchange delisting, accounting reason)
can only be removed by waiting for the next discovery cycle to drop
it. There is no operator-driven way to flip a pair to "exit-only"
short of restarting the bot with a hand-edited DB row.

**(b) Expiry is over-claimed.** 18 days is a long time for a
statistically-cointegrated pair on crypto perpetuals; the median
half-life of a discovered pair in the last 7 days of runs is
~12h, so a 48h cap is a much better fit. The `expiry_factor` field
is a multiplier on `lookback_days` (a 60-day lookback implies an
18-day expiry), which makes the expiry silently depend on a knob
the operator is more likely to tune for analysis reasons than for
lifecycle reasons.

The fix is in two parts: (1) add an operator-driven soft-delete
button to the Telegram bot, propagated to the strategy's in-memory
state via a new Redis-stream event; (2) replace the `expiry_factor`
formula with an explicit `default_expiry_hours` field (default 48h).

---

## Decision

### D1 — Telegram UI surface: a `📋 Pairs` submenu under `Status`

The existing `Status` submenu (Collector / Strategy / Risk /
Scheduler) gets a new `📋 Pairs` row. Pressing it lists the
strategy's currently-active pairs each with a `🚫 Invalidate <X>/<Y>`
inline button. Confirmation is a two-tap flow:

1. First tap replaces the row with `✅ Confirm invalidate X/Y |
   ❌ Cancel`.
2. Second tap (Confirm) fires the action; Cancel restores the
   original list.

The submenu mirrors the existing `handle_status_strategy_button`
shape so the operator's mental model is consistent: each `Status`
sub-button shows a *read-only* view plus *inline action buttons*
where the action is safe (one position at a time, never bulk).

The main reply keyboard is unchanged. The new row sits inside
`get_status_keyboard()`, not the persistent keyboard, so the
operator has to opt in to the pairs-management flow.

### D2 — `default_expiry_hours: float = 48.0`; drop `expiry_factor`

`DiscoveryConfig.default_expiry_hours: float = Field(default=48.0,
gt=0, description="...")` is the new explicit field. The
`expiry_factor: float = 0.3` field is removed from the model and
from both simulation YAMLs. The new formula is:

```
expires_at = discovered_at + timedelta(hours=default_expiry_hours)
```

This is an absolute cap, independent of `lookback_days`. The
operator who wants a different window tunes `default_expiry_hours`
explicitly; the `lookback_days` knob stays focused on the analysis
window (how far back the OHLCV fetch goes).

A future ADR can add a per-pair `expires_at` override (e.g. extend
expiry for a pair that just had a winning trade); the model
already supports `expires_at: datetime` as the persisted
timestamp, so the override is a non-breaking change.

### D3 — Propagation: bot → CRUD (`expires_at = now()`) → `pairs:invalidate` → strategy listener

The bot handler does **not** reach into the strategy's internal
`_pairs` dict (that violates the listener-mixin pattern and the
project's "no direct component-to-component calls — use the event
bus" rule). Instead:

1. Bot calls `crud.invalidate_pair(strategy_type, pair)`. This is
   a new method on `DiscoveredPairCRUD`:
   ```
   UPDATE discovered_pairs
   SET expires_at = now()
   WHERE strategy_type = $1
     AND ((symbol_1 = $2 AND symbol_2 = $3)
          OR (symbol_1 = $3 AND symbol_2 = $2))
   ```
   It returns the number of rows affected (0 or 1). The row
   stays in the table until the next auto-discovery `save_pairs`
   wipes it; `get_active_pairs` excludes it immediately because
   `expires_at > now()` is now `False`. **No new column is
   added**: `expires_at` is the existing "active until"
   timestamp, and the manual invalidation simply moves it to
   `now()`. The semantics of `expires_at` are unchanged
   ("a pair is active while `expires_at > now()`").
2. Bot publishes `pairs:invalidate` on the existing
   `pairs:*` stream family (new `StreamKey.PAIRS_INVALIDATE =
   "pairs:invalidate"` constant). Payload:
   ```json
   {
     "strategy_name": "pairs_strategy",
     "invalidated_pairs": [["BTCUSDT", "ETHUSDT"]],
     "invalidated_at": "2026-06-20T12:34:56+00:00"
   }
   ```
3. `PairsStrategy` consumes the event via a new
   `PairInvalidateListener` mixin (registered in
   `Runner._register_all_callbacks` for any strategy that
   subclasses it). `PairsStrategy.on_pairs_invalidated(event)`
   iterates `event["invalidated_pairs"]` and, for each:
   - sets `self._pairs[pair].status = PairStatus.OBSOLETE`
   - sets `self._pairs[pair].expires_at = now`
   - if no open positions exist for the pair, calls
     `crud.delete_pair` (the existing hard-delete path) and
     `_remove_pair` to physically drop the in-memory state; mirrors
     the existing `on_symbols_untradeable` cleanup pattern
   - if open positions exist, leaves the pair in `_pairs` as
     OBSOLETE; the existing `on_position_closed` cleanup will
     remove it once the last position closes
4. The auto-discovery job's `_should_run` DB gate is unchanged
   (it still queries `get_active_pairs` — the operator-invalidated
   row is already excluded by the `expires_at > now()` filter, so
   the job WILL re-run on its next scheduled tick and `save_pairs`
   will wipe the invalidated row as a side effect of the
   `DELETE FROM discovered_pairs WHERE strategy_type = $1`). This
   is the desired behavior: the operator-invalidated row is
   cleaned up by the next discovery cycle, with no separate
   audit-table bookkeeping.

This preserves **ADR-009 D1**: the job never reaches into the
strategy; the strategy never reaches into the job. The
invalidation flows through the same event bus the discovery
result does.

The `get_active_pairs` query is unchanged (still filters on
`expires_at > now()`). The `save_pairs` (auto-discovery) query
is unchanged. **No DB schema change is required**: the
invalidation reuses the existing `expires_at` timestamp.

### D4 — Confirmation is a two-tap pattern (same shape as the close-position flow)

The Invalidate button is destructive in the sense that the
operator cannot get the pair back until the next discovery cycle
(~15 min default). A single-tap pattern is too forgiving of
fat-finger mistakes; the existing position-close flow already
uses a `callback_query.answer` + `edit_message_text` pattern that
the operator is used to, so the new flow mirrors that.

The first tap replaces the keyboard row with `✅ Confirm |
❌ Cancel`; the second tap fires the action and edits the
message text to reflect the result ("✅ Invalidated BTCUSDT/
ETHUSDT — new entries blocked; open positions will continue to
close normally."). Cancel restores the original list.

The two-tap pattern is enforced at the keyboard level
(`get_invalidate_confirm_keyboard` returns the Confirm/Cancel
row). The `parse_callback` router treats `invalidate:` as the
"show confirm" branch and `invalidate_confirm:` as the "do it"
branch; the two are distinct callback-data prefixes.

---

## Consequences

### Positive

- The operator can drop a broken pair in seconds without
  restarting the bot or hand-editing the DB.
- The 48h default is a much better fit for the median pair
  half-life (~12h) than the current 18d default. Pairs that
  actually cointegrate stay; the rest are pruned.
- The `expiry_factor` formula is gone, so a future operator
  who tunes `lookback_days` for analysis reasons cannot
  silently change pair expiry. The two knobs are now decoupled.
- **No new DB column, no new migration.** The invalidation
  reuses the existing `expires_at` timestamp — a pair is active
  while `expires_at > now()`; manual invalidation simply moves
  `expires_at` to `now()`. The auto-discovery `save_pairs`
  cycle cleans up the row on the next tick.
- The two-tap confirm pattern matches the existing close-position
  flow; no new operator-mental-model.

### Negative

- The `expiry_factor` removal is a breaking change for any
  operator who tuned the value in their simulation YAML.
  Both in-repo YAMLs are updated in T-037b; any out-of-repo
  YAML must be updated by the operator or the YAML load will
  silently drop the unknown key. **Acceptable**: the
  `expiry_factor` knob is now an explicit deprecated
  override only honoured if `default_expiry_hours` is unset
  (a future compatibility shim, not in scope for T-037).
- The two-tap confirm is a small UI cost (~1 extra tap) per
  invalidation. Operators are expected to do this at most a
  few times per day, so the cost is bounded.
- The strategy's `on_pairs_invalidated` callback runs on the
  same event loop as the trade loop. A large `invalidated_pairs`
  list (e.g. a bulk-invalidate by a future bulk UI button) would
  block the loop. The current UI is one-pair-at-a-time, so the
  list is bounded at 1 per event; bulk-invalidate is out of
  scope for T-037 and would need a different design (chunked
  publishes + `asyncio.gather`).
- **Audit trail is implicit, not queryable.** Operator-invalidated
  rows have `expires_at = now()` (close to `discovered_at` for a
  recently-discovered pair); auto-expired rows have `expires_at
  = discovered_at + 48h`. The pattern `expires_at < discovered_at
  + 47h` would detect operator-invalidated rows after the fact,
  but the DB does not carry an explicit "this was manually
  invalidated" signal. A future audit-trail need would add an
  `invalidated_at: datetime NULL` column.

### Neutral

- The `pairs:invalidate` stream is a new event in the
  `pairs:*` family; it is a one-publisher / one-consumer
  event (the bot publishes; the strategy consumes) so it does
  not need the same fan-out shape as `pairs:updated`.
- The `get_active_pairs` and `save_pairs` queries are
  unchanged. The existing `idx_discovered_pairs_expiry` index
  is still used; no new index is needed.

---

## Alternatives Considered

### A1 — Hard delete from the bot (no `obsolete` column, no soft-delete)

The bot calls `crud.delete_pair(strategy_type, pair)` directly,
which removes the row from `discovered_pairs` and the strategy
removes the in-memory state. This is the "no audit, no
soft-delete" path.

**Rejected** because: (1) the operator cannot ask "which pairs
did I invalidate last week?" — the row is gone; (2) the
in-memory `OBSOLETE` state is exit-only (not removable), so
the strategy-side cleanup is needed to physically drop the
state — but the bot cannot reach into the strategy (anti-pattern
#2), so the bot needs a soft-delete + an event so the strategy
can do its own cleanup.

### A2 — Add an `obsolete BOOLEAN` column

Same design as A1 but with a soft-delete column. The operator
invalidation sets `obsolete = true, expires_at = now()`; the
`get_active_pairs` query filters `AND obsolete = false`; the
`save_pairs` DELETE filters `AND obsolete = false` so the audit
trail survives the next auto-discovery cycle.

**Rejected** because: (1) the audit trail is not the primary
value (the operator's primary need is to drop a broken pair
fast, not to query "which pairs did I invalidate last week?");
(2) the `expires_at` field is the existing "active until"
semantics, and re-using it for the soft-delete is more
self-consistent than adding a parallel boolean; (3) the next
auto-discovery `save_pairs` cycle will wipe the invalidated
row anyway, so the audit-trail value is bounded to the gap
between invalidation and the next discovery tick (default
~15 min).

The final design (D3) reuses `expires_at = now()` as the
soft-delete marker and lets the next `save_pairs` cycle
reclaim the row.

### A3 — Reach into the strategy from the bot (`runner.invalidate_pair`)

A new `Runner.invalidate_pair(strategy_name, pair)` method
flips the in-memory state directly + writes the DB row. Tighter
coupling but no event bus hop.

**Rejected** because: (1) the project explicitly forbids direct
component-to-component calls outside the event bus (AGENTS.md
anti-pattern #2); (2) `PairsStrategy.on_position_closed` already
demonstrates the listener-mixin pattern, and the same pattern
is what keeps the in-memory state and the DB in sync; (3) the
`pairs:invalidate` event is auditable in Redis Streams (the
existing audit-trail story).

### A4 — DB is the only source of truth (no in-memory obsolete state)

Drop `PairState.status` entirely. The strategy reads
`get_active_pairs()` from the DB on every entry evaluation;
`obsolete` is the only flag.

**Rejected** because: (1) every entry check would cost a DB
round-trip, which the existing in-memory `OBSOLETE` state
avoids; (2) the in-memory state is what `update_pairs` already
manages, so removing it would be a larger refactor than the
audit-trail value justifies; (3) the in-memory state also drives
the `_sync_symbol_callbacks` lifecycle, which the DB-only model
would also have to replicate.

### A5 — Single-tap Invalidate (no confirm)

The first tap immediately invalidates; the operator can recover
by waiting for the next discovery cycle.

**Rejected** because: the cost of a fat-finger misclick is
~15 minutes of lost trading on a pair the operator liked. The
two-tap pattern is a 1-tap cost the operator can afford; the
audit-trail cost (the `obsolete` column is still there) is
already paid.

### A6 — Keep `expiry_factor` and reduce `lookback_days` to 2

`expiry_factor = 1.0` × `lookback_days = 2` = 48h. The formula
is unchanged; only the YAML values change.

**Rejected** because: (1) the operator who later tunes
`lookback_days` for analysis reasons (e.g. 90d for a
lower-volatility regime) silently changes pair expiry to 90d;
(2) the formula is no longer self-documenting — a reader has
to do the math to know the effective expiry; (3) the new
`default_expiry_hours` field is a one-line model change for a
real semantic improvement.

### A7 — Add a bulk "Invalidate all" button

A `🗑 Invalidate all stale` button that flips every pair whose
`expires_at` has passed to obsolete.

**Rejected for T-037** because: the auto-discovery job already
calls `delete_expired_pairs` and the strategy already marks
expired pairs `OBSOLETE` in memory; the manual bulk-invalidate
adds little over the existing scheduled cleanup. Deferred to a
follow-up task if operators ask for it.

---

## Compliance

- **ADR-009 D1** preserved: the job still does not reach into
  the strategy. The new `pairs:invalidate` event is consumed by
  the strategy's listener mixin, not by the job.
- **ADR-008 D2** preserved: the manual invalidation is a
  Telegram button, not a scheduled job. No new `BaseJob`
  subclass is needed.
- **AGENTS.md anti-pattern #2** preserved: the bot → strategy
  flow goes through the event bus (`pairs:invalidate`).
- **Methodology §6 (DoD)** applied: tests + lint + type-check +
  coverage are enforced by the TRACKER T-037 acceptance
  criteria; the pre-flight greps in T-037f catch regressions.

---

## References

- `docs/adrs/adr-009-pair-discovery-decoupling.md` — D1 (job does
  not reach into strategy).
- `docs/adrs/adr-008-unified-scheduler.md` — D2 (no
  `AsyncIOScheduler` writes from outside the Scheduler).
- `src/strategies/pair_strategy.py::on_symbols_untradeable` — the
  existing pattern that `on_pairs_invalidated` mirrors
  (OBSOLETE in memory + CRUD hard-delete when no open
  positions).
- `src/data_operations/discovered_pairs.py::save_pairs` — the
  auto-discovery row-replace path, which gets a
  `WHERE obsolete = false` filter in T-037b.
- `src/streams/listeners.py::StreamKey` — the `PAIRS_UPDATED`
  and `PAIRS_DELETED` constants that `PAIRS_INVALIDATE` joins.
