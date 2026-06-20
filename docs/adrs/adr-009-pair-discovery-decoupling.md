# ADR-009: Decouple `PairDiscoveryJob` from `PairsStrategy` — Job Gates on the DB, Strategy Owns the Keep/Obsolete Decision

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-06-13 |
| **Author** | Ivan Hahanov |
| **Supersedes** | — (amends the `PairDiscoveryJob` shape captured in [ADR-008 D3](adr-008-unified-scheduler.md); the singleton stays, the late-binding strategy reference goes away) |
| **Superseded by** | — |

---

## Context

ADR-008 § Decision 3 made `PairDiscoveryJob` a **singleton with late-bound
strategy**. The job holds a `BaseStrategy` reference (set via
`set_strategy(strategy)` from `Runner.start_strategy("pairs_strategy")`,
cleared via `clear_strategy()` from `Runner.pause_strategy(...)`). The
job reads three things from the strategy:

1. `strategy.config.pair_source.auto_select` — the per-strategy
   "is this strategy opted into auto-discovery?" flag.
2. `strategy.config.pair_source.lookback_days`,
   `strategy.config.pair_source.universe`,
   `strategy.config.pair_source.universe_top_k` — the universe
   resolution knobs.
3. **`strategy._pairs`** (a `Dict[tuple[str, str], PairState]`,
   private to `PairsStrategy`) and the strategy's
   **`_cleanup_expired_pairs()`** method, both reached into from
   `PairDiscoveryJob._should_run` to decide "do I need to re-run
   discovery?".

The first two reads are normal "configuration the strategy brings to
the job" — uncomfortable but defensible. The third is a structural
problem: the job pokes at the strategy's private state and calls a
private method on it. The two objects are nominally separate (the job
is a `BaseJob` in `src/pair_discovery/`, the strategy is a
`BaseStrategy` in `src/strategies/`) but in practice the job has
read-write access to the strategy's per-pair lifecycle map.

This is a violation of the project's "command the data, don't reach
for the global" convention (the same convention that drove T-022:
`get_strategies_keyboard(strategy_states)` rather than
`get_strategies_keyboard()` reaching into `runner.strategies`).
A scheduler tick on a `PairDiscoveryJob` should not be able to crash
because `PairsStrategy._pairs` is in an unexpected state, and a code
reader of `PairDiscoveryJob` should not have to flip to
`PairsStrategy` to understand what the job does.

The same audit surfaced a related question: **who should decide which
old pairs to keep and which to obsolete when new pair candidates
arrive?** Today the job's `_should_run` gates on the strategy's
internal state, and the strategy's `on_discovered_pairs` makes the
actual keep/obsolete decision when it consumes the `pairs:updated`
event. The two halves of the decision are split between two
components that don't talk to each other except through the event
bus. Once the job no longer needs to reach into the strategy for
gating, the split becomes clean: the job publishes candidates, the
strategy decides what to do with them.

---

## Decision

### D1 — `PairDiscoveryJob._should_run` queries the DB, not the strategy

The job's "should I run?" gate becomes a single async query against
`discovered_pair_crud.get_active_pairs(strategy_name=self.strategy_name)`.
If the result is non-empty → skip. CRUD errors are swallowed and
logged at WARNING (return `False`) so a transient DB blip does not
crash the tick.

```python
async def _should_run(self) -> bool:
    if self.crud is None:
        if self.db_pool is None:
            logger.warning("PairDiscoveryJob: no CRUD/db_pool; cannot gate")
            return False
        self.crud = DiscoveredPairCRUD(self.db_pool)
    try:
        active = await self.crud.get_active_pairs(
            strategy_type=self.strategy_name
        )
    except Exception as exc:
        logger.warning(
            f"PairDiscoveryJob: DB gate failed for "
            f"'{self.strategy_name}': {exc}"
        )
        return False
    return not active
```

The `hasattr(self._strategy, "_pairs")` / `getattr(self._strategy,
"_cleanup_expired_pairs", None)` reach-ins are gone. The job has no
`self._strategy` attribute.

### D2 — `PairsStrategy` is the sole writer to `discovered_pairs`

`PairsStrategy` is the **sole writer** to `discovered_pairs`. On the
`pairs:updated` event, `PairsStrategy.on_discovered_pairs` persists the
incoming candidate pairs via `crud.save_pairs()` and updates its
in-memory `_pairs` map. There is no `update_pairs()` method on the
strategy; lifecycle decisions (activate, expire, drop) are handled by
`_bootstrap_pairs()`, `_expire_pair()`, `_drop_pair()`, and the
single public cleanup method `cleanup_pairs()`.

`cleanup_pairs()` scans the in-memory `_pairs` map. Pairs whose
`expires_at` has passed and that have **no open positions** are
hard-deleted from the DB (via `crud.delete_pair`) and dropped from
memory. Pairs with active positions are kept in memory as
exit-only until `on_position_closed` calls `cleanup_pairs()` again.

The `pairs:updated` payload shape is unchanged →
`parse_discovered_pairs_event` and the
`PairDiscoveryListener.on_discovered_pairs` consumer need no edits.
The strategy still consumes the same event; the event contract is
identical from the strategy's point of view.

### D3 — `PairDiscoveryJob` loses the `strategy` constructor arg + the `set_strategy` / `clear_strategy` mutators

The new constructor signature:

```python
def __init__(
    self,
    strategy_name: str = "pairs_strategy",
    exchange_client: Optional[BinanceClient] = None,
    publisher: Optional[BasePublisher] = None,
    db_pool: Optional[DatabasePool] = None,
    process_pool: Optional[ProcessPoolExecutor] = None,
    crud: Optional[DiscoveredPairCRUD] = None,
    fallback_symbols: Optional[List[str]] = None,
    discovery_config: Optional[DiscoveryConfig] = None,
):
    ...
```

The `strategy: Optional[BaseStrategy] = None` arg is gone.
`set_strategy(strategy)`, `clear_strategy()`, and the read-only
`strategy` property are gone. The `BaseStrategy` import in
`src/pair_discovery/job.py` is gone.

Constructing the old shape raises `TypeError: __init__() got an
unexpected keyword argument 'strategy'`. The test suite asserts this.

### D4 — Universe config moves from `PairSourceConfig` to `DiscoveryConfig`

The job's universe source of truth moves from the strategy's
`PairSourceConfig` to the job's `DiscoveryConfig` (which is already
injected via `self.discovery_config`). `DiscoveryConfig` gains five
new fields with the same defaults the project has been using:

| Field | Type | Default | Used by |
|---|---|---|---|
| `universe` | `list[str] \| str` | `"top100"` | `PairDiscoveryJob._resolve_universe` |
| `universe_top_k` | `int` | `100` | `PairDiscoveryJob._resolve_universe` |
| `lookback_days` | `int` | `30` | `PairDiscoveryJob._run_discovery` |
| `expiry_factor` | `float` | `0.3` | `engine._filter_and_rank_sync` (persisted `expires_at`) |
| `check_interval_sec` | `int` | `900` | `PairDiscoveryJob.interval_sec` |

`PairSourceConfig` keeps the strategy-side knobs (`type`, `auto_select`,
`expiry_factor` was duplicated → kept on both for now; the strategy
side is decorative after this change but stays for YAML back-compat).
The `universe`, `universe_top_k`, and `lookback_days` fields are
removed from `PairSourceConfig`. The runner's `config/simulation.yaml`
and `config/simulation_multivariant.yaml` move those three lines
from `strategies.pairs_strategy.pair_source` into `discovery_engine`
and add `check_interval_sec: 900`.

`max_pairs` is raised from `10` → `30` to match the
`config/simulation.yaml` value that was already in production; the
mismatch was a latent bug (the YAML was the source of truth but the
model default didn't reflect it).

### D5 — `Runner._trigger_discovery_for(name)` stays in the lifecycle hooks

The T-025-amend "fire immediate discovery when the DB has no active
pairs" behaviour stays in `start_strategy("pairs_strategy")` and
`start_all_strategies()`. The helper already queries the DB
directly (no strategy reach-in). The only change is that the
runner no longer needs to call `set_strategy(strategy)` before
triggering — the runner's call sequence becomes:

```python
if name == "pairs_strategy":
    # No set_strategy call (D3).
    await self._trigger_discovery_for(name)
```

Symmetrically, `pause_strategy("pairs_strategy")` and
`pause_all_strategies()` drop the `clear_strategy()` calls.

### D6 — `discovery:completed` stream contract is unchanged

The job continues to publish two events at the end of a successful
discovery run: `pairs:updated` (carries the full new pair set) and
`discovery:completed` (carries the `strategy_names` list). No
in-tree consumer of `discovery:completed` is wired up beyond the
`DiscoveryCompletedListener` mixin; both events are kept for
back-compat with any future dashboard / monitoring consumer.

### D7 — Manual `/discover_pairs` Telegram flow is preserved

`telegram_bot/discovery_handlers.py:253-263` constructs a fresh
`PairDiscoveryJob(strategy=strategy, ...)` and calls
`publish_results`. After D3 the `strategy=` kwarg is gone. The
job's only deps for `publish_results` are `crud` and `publisher`
— both are already passed. The handler's job construction updates
mechanically: drop the `strategy` local var from the constructor
call (the local var is still used to verify the strategy exists,
just not passed into the job).

---

## Consequences

### Wins

- **`PairDiscoveryJob` no longer reaches into strategy internals.**
  A reader of `src/pair_discovery/job.py` no longer has to flip to
  `src/strategies/pair_strategy.py` to understand what the job does.
  The job depends on `DiscoveredPairCRUD` (a thin DB adapter) and
  not on `BaseStrategy`.
- **The pair lifecycle is a strategy concern, not a job concern.**
  The job's only job is "find candidates, publish them, stop here".
  The strategy's only job is "persist candidates, decide which pairs
  to keep, expire, or drop, and clean up lazily once positions close".
  The two halves are no longer split across two components that
  coordinate through private state.
- **`PairDiscoveryJob` never writes to `discovered_pairs`.**
  `save_pairs()` is called only by `PairsStrategy.on_discovered_pairs`.
  This makes write ownership explicit and prevents the job from
  accidentally overwriting operator-invalidated rows.
- **Expiry is the single source of truth.** There is no `PairStatus`
  enum; a pair is active while `expires_at > now()`. The in-memory
  `_pairs` map stores `PairState` (which carries `expires_at`), and
  `_is_pair_active()` is used on the hot entry path without a DB call.
- **The job's tests no longer need a fake `BaseStrategy` to gate.**
  They mock `DiscoveredPairCRUD` directly, which is a 2-line async
  mock instead of a 30-line strategy stub.
- **The async `_should_run` signature lines up with `BaseJob.run`'s
  async contract.** The whole `BaseJob` interface is async (per
  `BaseJob.run`); having `_should_run` be sync was a holdover from
  the pre-`BaseJob` era when the gate was an in-memory attribute
  read.

### Costs

- **Universe config moves from per-strategy to per-job.** Operators
  with hand-rolled YAML configs that override `pair_source.universe`
  need to move the override to `discovery_engine.universe`. Two
  in-repo YAMLs are updated by the implementation slice; the change
  is documented in the TRACKER entry.
- **`_should_run` is now async.** Any future subclass that needs a
  sync gate has to make it async too (the `BaseJob` contract is
  async, so this is not a real cost — but the signature change is
  worth flagging for downstream consumers).
- **The `# type: ignore[unreachable]` workaround in
  `Runner._trigger_discovery_for`** (T-025 bugfix amend, mypy 1.18
  false positive on consecutive `self.optional_field` reads) is no
  longer needed: the runner no longer has two `self.foo is None`
  asserts, just one. The ignore is removed.

### Anti-pattern rule

> **Re-introducing a strategy-instance reference on `PairDiscoveryJob`
> is forbidden.** The job's view of "should I run?" is a DB query
> against `discovered_pair_crud.get_active_pairs`. The strategy's
> keep/obsolete decisions live inside `on_discovered_pairs`,
> `_expire_pair`, `_drop_pair`, and `cleanup_pairs` on the
> `pairs:updated` and `pairs:invalidate` events. Re-introducing
> `set_strategy` / `clear_strategy` / any `self._strategy` reach-in
> requires a new ADR that supersedes ADR-009 D1/D3.
>
> **Re-introducing a `save_pairs` call from `PairDiscoveryJob` is
> also forbidden.** `DiscoveredPairCRUD.save_pairs` must be called
> only by `PairsStrategy.on_discovered_pairs`. Re-introducing a job
> write requires a new ADR that supersedes ADR-009 D2.

---

## Amendment to ADR-008

ADR-008 § Decision 3 stated: "the job exposes two mutators on the
instance: `set_strategy(strategy)` and `clear_strategy()`". This
ADR **replaces that half of D3**. The other half — "the
`PairDiscoveryJob` is a singleton; the per-strategy multi-instance
shape is deleted" — stays. The runner's "holds ONE direct job
reference (`pair_discovery_job`)" rule from ADR-008 D5 is also
preserved: the runner still holds the singleton reference, just
to wire `crud` and trigger immediate discovery, not to mutate the
strategy binding.
