# ADR-014: Multi-level pause for `PairsStrategy` (entries / entries+exits / shut)

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-06-22 |
| **Author** | Ivan Hahanov |
| **Supersedes** | — |
| **Superseded by** | — |

---

## Context

`PairsStrategy` today has a single binary on/off knob: `is_listening`. The
operator can call `Runner.pause_strategy(name)` which calls
`PairsStrategy.stop_listening()`, which sets `is_listening = False` and
calls `self.consumer.stop()` — the consumer stops, no new ticks flow,
the price trackers freeze, the spread analysis stops, and the strategy
emits no new signals.

This binary knob does not cover the operator's actual mental model in
2026-06-22 review:

1. **"I want to keep my open positions running, but stop opening new
   ones for an hour."** — exits should still fire (mean reversion /
   full reversion) so an open position is not stuck; entries should be
   blocked. The current binary knob forces a choice between "running
   fully" and "frozen" — there is no "close-only" intermediate.
2. **"I want to take a look at the market before committing to new
   positions, but keep watching it."** — both entries and exits should
   be blocked, but the price trackers (`PriceTracker.candles`
   deques — the "accumulated prices" the operator refers to) should
   keep growing so the strategy resumes into a warm state. The
   current binary knob throws away this warmth: `stop_listening()`
   stops the consumer, and on the next `start_strategy()` the
   operator has to re-preload historical OHLCV from Binance.
3. **"I want to fully shut it."** — the existing `stop_listening()`
   path. This stays unchanged.

The fix is a **typed pause level** on the strategy that gates the
*decision paths* (`_manage_entries` and `_manage_exits`) independently
of the *tick path* (which always feeds the price trackers in all
non-shut states). The existing `is_listening` flag stays as the
"consumer on/off" control; the new `pause_level` is a separate, lighter
gate on the decision logic.

---

## Decision

### D1 — A single `PauseLevel` enum on `PairsStrategy`, not two booleans

`src/strategies/pair_strategy.py` gains:

```python
class PauseLevel(str, Enum):
    """How aggressively the strategy is allowed to act on ticks.

    Orthogonal to ``is_listening``: the consumer keeps running in all
    values; ``is_listening=False`` is the existing "completely shut"
    path handled by ``stop_listening()``.
    """
    NONE = "none"                      # default; full operation
    ENTRIES = "entries"                # block new positions; exits + accumulation
    ENTRIES_AND_EXITS = "entries_and_exits"  # passive; accumulation only
```

`self.pause_level: PauseLevel = PauseLevel.NONE` is the default after
`start_listening()`. The two-bool alternative
(`entries_paused: bool` + `exits_paused: bool`) allows a contradictory
state (`exits_paused=True, entries_paused=False` is semantically
identical to `NONE`); the enum collapses the valid 2-bit space into 3
named values and makes contradictory states unrepresentable. The
`is_listening=False` "completely shut" state stays separate (different
mechanism: it actually stops the consumer; `pause_level` does not).

A derived pair `_entries_paused: bool` / `_exits_paused: bool` is
recomputed inside the single `set_pause_level()` setter, so the
gating code in `process_pair` reads a clean boolean and the enum
appears in only one place (the public API + the `get_metrics()`
output).

`set_pause_level(level: PauseLevel)` is the single setter. Convenience
helpers `pause_entries()` / `pause_entries_and_exits()` / `resume()`
are thin wrappers. `start_listening()` resets `pause_level = NONE`
("start" means "full operation"; the operator picks a level after
start). `stop_listening()` does not touch `pause_level` (it is not
observable when the consumer is off; resetting it on every stop would
hide the operator's last explicit choice from the next `start`).

### D2 — Consumer keeps running in all `pause_level` values; `on_tick` always feeds the price trackers

In `PairsStrategy.on_tick()` (the hot path on every Binance tick):

- The `tracker.add_tick(tick)` call runs in every state, including
  `PauseLevel.ENTRIES_AND_EXITS`. This is the "accumulated prices"
  property the operator relies on — the `PriceTracker.candles` deque
  grows on every tick regardless of the pause level.
- The periodic `_cleanup_and_sync()` (every `cleanup_interval_sec`,
  default 60s) still runs, so expired pairs are dropped automatically
  even in passive mode.
- The per-pair iteration + `process_pair` call still runs, but
  `process_pair` short-circuits at the top in
  `PauseLevel.ENTRIES_AND_EXITS` (returns immediately, no spread
  analysis, no `position_manager.get_active_positions` DB call).

In `PairsStrategy.process_pair()`:

```python
async def process_pair(self, pair: tuple[str, str]) -> None:
    # Passive mode: skip the expensive spread analysis + position
    # query + both decision paths. on_tick keeps adding to the price
    # trackers so the next resume is warm.
    if self.pause_level == PauseLevel.ENTRIES_AND_EXITS:
        return
    ...
    # Step 4: Manage exits (skipped if exits_paused)
    closed_count = 0
    if not self._exits_paused:
        closed_count = await self._manage_exits(...)

    # Step 5: Manage entries (skipped if entries_paused)
    if not self._entries_paused:
        n_active = len(pair_positions) - closed_count
        if self.pair_manager.seconds_since_entry(pair) >= self.config.backoff_entry_sec:
            await self._manage_entries(...)
```

The "completely shut" path (`is_listening=False`) is unchanged:
`stop_listening()` calls `self.consumer.stop()` and the market
collector drops the symbols for that strategy on its next restart
cycle (see `MarketDataCollector.get_active_symbols`, which filters on
`strategy.is_listening`). This means the price trackers freeze in
memory but no new ticks flow — the operator's
"stop consumer, drop symbols" semantic is preserved.

### D3 — Risk manager stays armed; pair discovery job keeps running

Two components run *outside* the strategy's decision path and are
explicitly preserved across all pause levels:

- **`RiskManager`** subscribes to the unified `market_data:all` stream
  independently of any strategy, tracks PnL per position, and
  publishes `FORCE_CLOSE` signals on stop-loss / take-profit /
  timeout breaches via `src/risk_manager/manager.py::_publish_signal`.
  It is not gated by the new `pause_level`. This protects capital: an
  open position that hits the SL while the strategy is in
  `ENTRIES_AND_EXITS` is still closed by the risk manager. The
  alternative (block the risk manager on `pause_level`) leaves an open
  position running unbounded if the operator forgets to unpause, and
  the operator said "I wont lose the accumulated prices" — losing the
  position to a SL breach would contradict the same intent.
- **`PairDiscoveryJob`** runs on the `Scheduler` independently of any
  strategy's pause level. The operator wants fresh pairs ready in the
  DB on resume, so the job continues publishing `pairs:updated`
  events and the strategy's `on_discovered_pairs` consumer adds them
  to `pair_manager._pairs`. This is a behaviour change from the
  existing `Runner.pause_strategy(name)` path (which DOES pause the
  pair discovery job — `pause_strategy` is the "⏹ Shut" action). The
  new `Runner.set_pause_level(name, level)` for `level` in
  `{ENTRIES, ENTRIES_AND_EXITS}` does NOT touch the scheduler.

`Runner.pause_strategy(name)` keeps its existing full-stop behavior +
`scheduler.pause_job("pair_discovery")` + `pair_discovery_job.enabled
= False` (it IS the "⏹ Shut" path; preserving the existing semantic
avoids breaking muscle-memory operators and existing
`/pause_strategy` slash-command callers). The new
`Runner.set_pause_level(name, level)` method is the dispatcher for the
two partial-pause levels and does not touch the scheduler.

### D4 — Telegram UI: per-pair submenu with 3 explicit pause options; per-strategy button is 3-way

`src/telegram_bot/keyboards.py` gains `get_strategy_pause_submenu(
strategy_name, current_level)` — a 3-button submenu plus a header and
a back row:

```
Current: ▶️ Full
─────────────────
[ ⏸️ Pause new entries      ]
[ ⏸️ Pause entries+exits     ]
[ ⏹  Shut (stop consumer)   ]   ← two-tap confirm
[ 🔙 Back                   ]
```

The header always shows the current state so the operator can see
where they are. There is **no "Full" / "Resume" row in the submenu**;
"Full" is the default after `start_listening` and the per-strategy
"Resume" button in the strategies keyboard is what brings a
partial-pause strategy back to full. The "Shut" row uses the existing
two-tap confirm pattern (matches `_handle_invalidate_confirm_callback`
and `_handle_close_position_callback`).

The per-strategy button in `get_strategies_keyboard` is **3-way**,
driven by both `is_listening` and `pause_level`:

| `is_listening` | `pause_level`        | Button text                       | Callback                         |
|----------------|----------------------|-----------------------------------|----------------------------------|
| `False`        | `NONE`               | `▶️ Start pairs_strategy`         | `start:pairs_strategy` (existing)|
| `True`         | `NONE`               | `⏸ Pause… pairs_strategy`         | `pause_menu:pairs_strategy`      |
| `True`         | `ENTRIES`            | `▶️ Resume` + `🔧 Change pause`   | `resume:` + `pause_menu:`        |
| `True`         | `ENTRIES_AND_EXITS`  | `▶️ Resume` + `🔧 Change pause`   | `resume:` + `pause_menu:`        |

The "Resume" button is the surface for going back to `PauseLevel.NONE`
from a partial-pause state (since the submenu deliberately omits a
"Full" row). The "🔧 Change pause" button reopens the same submenu
so the operator can switch between `ENTRIES` and
`ENTRIES_AND_EXITS` without first resuming to full.

`_strategy_states(runner)` in `handlers.py` (currently
`Dict[str, bool]`) becomes `Dict[str, StrategyState]` carrying both
`is_listening` and `pause_level`. The keyboard builder signature
changes in lockstep; this is internal to the bot — no API break for
the rest of the system.

The existing `/pause_strategy` slash command keeps its full-stop
behavior (it is the "⏹ Shut" path); a new optional
`/pause_level <strategy> <level>` slash command exposes the new
states for power users / scripts (level ∈ `entries | all | shut`).

`handle_status_strategy_button` gains a new line per strategy:
`Pause level: <label>` so the operator sees the current state from
the status menu without opening the strategies submenu.

---

## Consequences

**Pros:**

- The operator can pause the strategy at any of 3 levels and resume
  to a warm state (price trackers kept accumulating throughout).
- The risk manager's `FORCE_CLOSE` keeps capital protected in all
  states — the operator cannot accidentally leave an open position
  running to a SL breach because they paused the strategy.
- The pair discovery job keeps running in partial-pause states, so
  the operator resumes into a fresh pair set (no "stale pairs"
  surprise).
- The enum makes the state machine explicit and testable; the
  derived `_entries_paused` / `_exits_paused` booleans keep the
  hot-path gating code clean.
- `process_pair` short-circuits in `ENTRIES_AND_EXITS`, saving the
  spread analysis + position-manager DB call in the passive mode.
- Backward-compatible: `Runner.pause_strategy` and `/pause_strategy`
  keep their full-stop behavior; existing operator muscle memory and
  scripts continue to work.

**Cons:**

- A new state dimension (4 effective runtime states) means more
  invariants to keep in mind. Mitigated by the
  `tests/unit/test_runner_set_pause_level.py` regression test that
  pins "the dispatcher never touches the scheduler / consumer for
  partial-pause levels".
- The `is_listening` flag and the `pause_level` field are orthogonal.
  The combination matrix (4 states) is in the D4 table; the test
  suite must cover all 4. Mitigated by the
  `tests/unit/test_pair_strategy.py::TestPauseLevel` test class.
- The Telegram submenu is one tap deeper than the existing
  inline button (the operator now has to open a submenu to choose a
  pause level). The 3-way per-strategy button (Pause… / Resume /
  Change pause) keeps the common path (toggle full ↔ partial pause)
  to one tap. Mitigated by the keyboard design in D4.
- A new `pause_level` field is mutable runtime state that is *not*
  persisted across process restarts (consistent with `is_listening`).
  If the operator sets `PauseLevel.ENTRIES` and the process restarts,
  the strategy comes back up in `NONE` (full operation). This matches
  the existing `is_listening` default-after-restart behavior. A
  future ADR can add DB-persistence if needed.

---

## Alternatives Considered

**A1 — Two booleans (`entries_paused: bool`, `exits_paused: bool`).**
Simpler in code but allows contradictory states
(`exits_paused=True, entries_paused=False` is semantically identical to
the default, which is dead state). More state to validate. The enum
collapses the valid 2-bit space into 3 named values and makes
contradictory states unrepresentable. Rejected.

**A2 — Block the risk manager on `pause_level` too.** The operator
might want a "freeze everything, even SL/TP" mode. Rejected: leaves
an open position running unbounded if the operator forgets to
unpause; the operator's "I wont lose the accumulated prices" intent
implies protecting the open position's PnL too (SL breach is a
loss). The risk manager stays armed in all states. A future
"emergency freeze" mode (no SL, no TP, no timeout) is a separate ADR
if the operator wants it.

**A3 — Pause the pair discovery job on `PauseLevel.ENTRIES` (and
`ENTRIES_AND_EXITS`) too.** Rejected: the operator wants fresh pairs
ready in the DB on resume. The auto-discovery job is cheap (one
query + one publish every `check_interval_sec`, default 900s); the
benefit of running it in partial-pause states outweighs the cost.

**A4 — Persist `pause_level` in the DB across process restarts.**
Rejected for now: the existing `is_listening` flag is not persisted
either (it defaults to `False` on startup, and the runner calls
`start_strategy` which calls `start_listening` — bringing the
strategy back up in `PauseLevel.NONE`). Persisting `pause_level` would
introduce a new state-recovery code path and a new DB column; not
worth the complexity for a feature the operator can re-set in one
tap. A future ADR can add DB-persistence if a real use case emerges
(e.g. a "I want this to survive a restart" operator request).

**A5 — One-button "cycle" pattern (Full → entries → entries+exits →
Full).** Rejected: the operator has to click 1-3 times to reach a
specific state, with no visible feedback other than the keyboard
re-rendering. The 3-button submenu makes the state machine
explicit and the operator can jump directly to the state they want.

**A6 — A "Full" / "Resume" row in the submenu (4-button submenu
instead of 3).** Originally proposed; rejected after the operator's
review ("there's no need in full. full is basically shutting"): the
per-strategy "Resume" button in the strategies keyboard is the
natural "back to Full" surface, and the submenu only needs the 3
explicit pause options. Keeps the submenu clean.

**A7 — Drop the `is_listening` flag entirely and have
`pause_level == "shut"` as a fourth enum value.** Rejected: the
`is_listening` flag has *consumers* outside the strategy
(`MarketDataCollector.get_active_symbols` filters on
`strategy.is_listening`). The "shut" semantic needs to actually
stop the consumer and drop the WS subscription; the enum alone
cannot do that without dragging the consumer lifecycle into the
strategy. Keeping `is_listening` and `pause_level` as orthogonal
states is the cleaner separation.

---

## Compliance

- **AGENTS.md anti-pattern block** gains a new rule: "Don't reach
  into `strategy.pause_level` from the bot, the runner, or any
  non-strategy caller; use `Runner.set_pause_level(name, level)` as
  the single dispatcher." Symmetric with the existing
  `crud.invalidate_pair`-from-bot and `crud.save_pairs`-from-job
  rules. Re-introducing direct strategy-state reach-in requires a
  new ADR that supersedes this one.
- **ADR-008 D2** preserved: no new scheduled work; the
  `Scheduler.pause_job` / `Scheduler.resume_job` are unchanged.
- **ADR-009 D1/D2/D3** preserved: `PairDiscoveryJob` is not
  modified, the strategy remains the sole writer to `discovered_pairs`,
  the bot is a pure publisher (for pair invalidation).
- **ADR-013 D3** preserved: the new pause-level submenu and the
  existing pair-invalidation submenu are independent; both use the
  two-tap confirm pattern for destructive actions.
- **AGENTS.md repo layout**: `src/strategies/pair_strategy.py` is
  the strategy file (not a new package); the new
  `PauseLevel` enum and the new `set_pause_level` / `pause_entries`
  / `pause_entries_and_exits` / `resume` methods live in the same
  module. No new files under `src/strategies/`. The new dispatcher
  `Runner.set_pause_level` is one method on `Runner`, not a new
  module.

---

## References

- `docs/adrs/adr-008-unified-scheduler.md` — Scheduler
  pause/resume (D2; no new scheduled work in T-038).
- `docs/adrs/adr-009-pair-discovery-decoupling.md` — Job is
  read-only; strategy is the sole writer to `discovered_pairs`
  (D1/D2/D3 preserved by T-038).
- `docs/adrs/adr-013-manual-pair-invalidation.md` — Bot is a pure
  publisher; two-tap confirm pattern (D3 + D4 pattern reused by
  T-038's "⏹ Shut" submenu row).
- `docs/design.md` § 2 (Pair Discovery) + § 6 (event shapes) +
  § 13 (Strategy Lifecycle) — updated to document the new
  `PauseLevel` field, the gating in `process_pair`, the
  `Runner.set_pause_level` dispatcher, and the Telegram submenu.
- `docs/scope.md` § "In Scope" — gains a "Strategy pause levels"
  bullet.
- `docs/TRACKER.md` — new T-038 task entry.
- `docs/HANDOFF.md` — T-038 in Active Task; decisions in Decisions
  Made; sub-task ledger in Changes Since Last Session.
