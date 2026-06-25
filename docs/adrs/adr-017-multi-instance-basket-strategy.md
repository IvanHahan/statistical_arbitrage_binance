# ADR-017: Multi-instance BasketStrategy (one per basket size)

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-06-25 |
| **Author** | Ivan Hahanov |
| **Supersedes** | ADR-016 § D6 (the "`BasketDiscoveryJob` is a singleton with late-bound strategy" statement) — only the singleton constraint. ADR-016 § D1-D5 (model, spread, sizing, rename) and the rest of § D6 (`BaseJob` shape, `discovered_baskets` table, `baskets:*` streams, Johansen pipeline) are preserved unchanged. |
| **Superseded by** | — |

---

## Context

The operator wants to run **multiple `BasketStrategy` instances in one
process, one per basket size** (k = 3, 5, 7, 10), and see each as a distinct
controllable strategy in the Telegram UI (start / pause / resume / pause-level
/ status / per-strategy PnL), each with its own discovery loop, its own
discovered baskets, and its own positions. ADR-016 bound a single
`BasketStrategy` + a single `BasketDiscoveryJob` (`strategy_name =
"basket_strategy"`); this ADR generalizes that to N coexisting instances
distinguished by a unique `strategy_name` per instance.

The decisive finding from the codebase survey is that **almost every isolation
seam in the pipeline already routes by `strategy_name`**, so the work is mostly
making `strategy_name` a per-instance value rather than introducing new tables,
columns, or streams:

- **Signals** — `TradeManager.register_strategies` subscribes to
  `signals:{strategy}` per name (`src/trade_manager.py:115`); each basket
  instance's signals land on its own stream automatically.
- **Positions** — created with `strategy_type = signal.strategy =
  strategy_name`; queried back via
  `get_active_positions(strategy_type=self.strategy_name)`; stored in
  `positions.strategy_type` (migration 001). Per-name isolation for free.
- **Position-close events** — `Runner._register_all_callbacks` registers
  `StreamKey.positions_closed(strategy.strategy_name)` per strategy.
- **Discovery persistence** — the `discovered_baskets.strategy_type` column
  (migration 007, `String(50)`, indexed) already isolates per name; the CRUD
  (`save_baskets` / `get_active_baskets` / `invalidate_basket`) all filter by
  `strategy_type`. No new column, no migration.
- **Discovery streams** — `baskets:updated` / `baskets:invalidate` are shared,
  but every event carries `strategy_name` and every `BasketStrategy` already
  early-returns when `strategy_name != self.strategy_name`
  (`src/strategies/basket_strategy.py:240, 273`). All instances co-exist on the
  shared stream; a publish is a no-op parse for the non-matching instances.
- **Telegram** — the Strategies keyboard, the per-strategy start/pause/resume
  callbacks, the pause submenu, the per-strategy status, and the per-strategy
  PnL chart are all driven by iterating `runner.strategies`. **Zero Telegram
  code changes** for the instances to each appear and be independently
  controllable.

So once `strategy_name` is a unique per-instance value, the whole pipeline
isolates automatically. The actual coupling points that assume a *single*
basket strategy are narrow: the `strategy_name` class attribute on
`BasketStrategy`, the hardcoded `job_id = "basket_discovery"` on
`BasketDiscoveryJob` (would collide in the `Scheduler`, which dedupes by
`job_id`), the single `self.basket_discovery_job` reference on `Runner`, a few
`name == "basket_strategy"` literals in the runner lifecycle hooks,
`get_strategy_class`, and the `Settings` config defaults.

**Prerequisite bug (filled by this work):** while surveying the runner's
callback wiring, the author found that `Runner._register_all_callbacks` never
registers the `BASKETS_UPDATED` / `BASKETS_INVALIDATE` callbacks for
`BasketDiscoveryListener` / `BasketInvalidateListener`. The pair equivalents
(`PAIRS_UPDATED` / `PAIRS_INVALIDATE`) are wired; the basket equivalents are
not. Net effect: even a single `BasketStrategy` only ever sees baskets loaded
from the DB at `start_listening`; fresh `BasketDiscoveryJob` results published
to `baskets:updated` **never reach the strategy** → never persisted, never
traded. This is a latent T-040 bug (the integration tests that would have
caught it are still pending per the tracker). Since the multi-instance feature
depends on discovery updates reaching each instance, wiring these listeners is
the first step and is recorded in this ADR's Consequences.

The forces this ADR resolves:

1. **One process, many sizes.** Running four processes (one per size) would
   quadruplicate the market collector, the Redis/DB connections, the risk
   manager, and the Telegram bot — wasteful and operationally heavy. The
   operator wants one process that runs all four basket sizes side by side.
2. **Independent control.** Each size must be start/pause/resumable
   independently (the operator may want to run k=3 live while k=10 is paused),
   with independent discovery and independent position books.
3. **Minimal surface.** The pipeline is *already* name-keyed; the change should
   exploit that rather than introduce per-size tables / streams / columns.
4. **Combinatorial reality for large k.** `BasketDiscoveryEngine` enumerates
   `combinations(universe, basket_size)`. k=5/7/10 against a `top100` universe
   is infeasible (C(100,7) ≈ 1.6×10¹⁰). Each size needs its own (smaller)
   universe, so discovery config must be **per-name**, not a single global
   `BasketDiscoveryConfig`. This drives decision D4.

---

## Decision

### D1 — Names follow the `basket_strategy_<size>` convention; recognized by prefix.

Each basket instance's `strategy_name` is a unique string following the
`basket_strategy_<size>` convention (e.g. `basket_strategy_3`,
`basket_strategy_5`, `basket_strategy_7`, `basket_strategy_10`). The runner and
config recognize a strategy as a basket by **prefix**: `name ==
"basket_strategy" or name.startswith("basket_strategy")`. The exact name is not
parsed for the size (the size lives on the discovery config, D4); the
convention is purely for operator readability. Constraints:

- `strategy_name` must be `≤ 50` characters (the `discovered_baskets.strategy_type`
  and `positions.strategy_type` columns are `String(50)`).
- `strategy_name` must be unique within the process (the `runner.strategies`
  dict key is the SSOT; duplicates would collide in the dict and in the signal
  streams).

The free-form-under-the-hood choice (vs. parsing the size from the name) keeps
the recognizer trivial and lets the operator rename instances (e.g.
`basket_conservative`, `basket_aggressive`) without code changes — the size is
a discovery-config knob, not a name-parse.

### D2 — `strategy_name` is set as an instance attribute; the runner's `strategies` dict key is the SSOT.

`BasketStrategy.strategy_name = "basket_strategy"` stays as the **class-level
default** (so the single-instance path and direct unit tests are unchanged).
The runner, immediately after constructing each strategy, sets the **instance
attribute** `strategy.strategy_name = name` (where `name` is the dict key). This
is done for *all* strategies (not just baskets) so the dict key and the
strategy's self-reported name can never drift. The class attr is the fallback;
the instance attr wins.

This avoids a constructor-signature change on `BasketStrategy` (which would
ripple into every test and every `__init__` call site) and keeps the dict key
as the single source of the name. Every downstream consumer already reads the
instance attribute (`strategy.strategy_name`), so setting it once at
construction propagates everywhere.

### D3 — One `BasketDiscoveryJob` per basket strategy (multi-instance); unique `job_id`. Supersedes ADR-016 § D6 singleton statement.

For each `BasketStrategy` in `runner.strategies`, the runner constructs **its
own** `BasketDiscoveryJob` scoped to that strategy's `strategy_name`. The job's
`job_id` becomes `f"basket_discovery:{strategy_name}"` (e.g.
`basket_discovery:basket_strategy_3`) — unique per instance, so the `Scheduler`
(ADR-008, which dedupes by `job_id`) does not collapse them. The runner now
holds `self.basket_discovery_jobs: Dict[str, BasketDiscoveryJob]` keyed by
strategy name (replacing the single `self.basket_discovery_job` reference).

The lifecycle hooks (`start_strategy` / `start_all_strategies` /
`pause_strategy` / `pause_all_strategies` / `stop`) become per-name: each
basket strategy enables/resumes/pauses its own discovery job, identified by
`isinstance(strategy, BasketStrategy)` (no more `name == "basket_strategy"`
string match). The job logic itself is unchanged — it is already parameterized
by `strategy_name` (it filters its own DB gate + publishes with its
`strategy_name`).

**This supersedes ADR-016 § D6's statement that "`BasketDiscoveryJob` is a
singleton with late-bound strategy (ADR-008 D3 shape)."** The job keeps the
ADR-008 `BaseJob` shape, keeps the ADR-009 D1/D2 mirror (gates on the DB, the
strategy is the sole writer), and keeps the Johansen pipeline — only the
"singleton" constraint is dropped in favour of "one per basket strategy." The
AGENTS.md anti-pattern rule about a *per-strategy `PairDiscoveryJob` surface*
(`Dict[str, PairDiscoveryJob]`) is **pair-specific** (it encodes ADR-009's
single-strategy decoupling for the pair strategy); baskets are new ground and
are governed by this ADR, not that rule.

### D4 — Per-name discovery config: `basket_discoveries: Dict[str, BasketDiscoveryConfig]`.

The single `basket_discovery: BasketDiscoveryConfig` field on `Settings` is
replaced by `basket_discoveries: Dict[str, BasketDiscoveryConfig]` keyed by
strategy name. Each basket instance carries its **own** `BasketDiscoveryConfig`
— crucially its own `basket_size` **and** its own `universe` / `max_baskets` /
`min_correlation` / `lookback_days`. This is mandatory, not cosmetic: the
combinatorial explosion of `combinations(universe, basket_size)` forces a
smaller universe for larger k (see Risks & Unknowns). A single global config
could not express "k=3 scans top100, k=10 scans top20."

The `strategies:` dict keeps per-name `BasketStrategyConfig` (the **runtime**
knobs: z-score entry/exit, `basket_capital_usd`, `max_positions`, commission,
profitability gates). The `basket_size` does **not** live on
`BasketStrategyConfig` (it never did — ADR-016 put it on the discovery config);
each instance's size is read from its matching `basket_discoveries[name]`.

The runner cross-references: for each `BasketStrategy`, it builds that
instance's `BasketDiscoveryJob` from `config.basket_discoveries[name]`. If a
basket strategy has no matching discovery config, the runner falls back to a
`BasketDiscoveryConfig()` default and logs a warning (the default `basket_size=3`
will likely be wrong for a k=5/7/10 instance — the warning makes the
misconfiguration loud).

### D5 — No DB migration, no new stream keys. Isolation is name-keyed end to end.

This ADR introduces **no new database migration, no new column, no new index,
and no new Redis stream**:

- `discovered_baskets.strategy_type` (migration 007, `String(50)`) already
  isolates per name. Each instance's baskets land under its own
  `strategy_type`; `get_active_baskets(strategy_type=name)` returns only that
  instance's baskets.
- `positions.strategy_type` (migration 001) already isolates positions per
  strategy name; per-strategy PnL aggregation already splits by it.
- `baskets:updated` / `baskets:invalidate` (ADR-016 D6) stay **shared**; each
  event carries `strategy_name` and each instance filters by its own name. A
  publish is parsed by all instances but acted on by exactly one (the
  non-matching ones early-return). The cost is negligible (one JSON parse per
  instance per publish).
- The signal stream `signals:{strategy}` (ADR-008-era) is already per-name;
  `TradeManager.register_strategies` subscribes per name.

The alternative (per-name `baskets:updated:{strategy}` streams) is rejected
(A2 below) — it adds churn and new stream keys for a benefit (one fewer
no-op parse per instance) that does not earn its keep.

### D6 — Telegram needs no core code changes; the prerequisite listener wiring is filled.

Because the Strategies keyboard, the per-strategy callbacks, the pause submenu,
the per-strategy status, and the per-strategy PnL chart are all driven by
iterating `runner.strategies`, **four basket instances each appear and are
independently controllable with zero Telegram code changes**. Each gets its own
`▶️ Start / ⏸ Pause… / ▶️ Resume / 🔧 Change pause` row, its own pause submenu,
its own `/start_strategy basket_strategy_5` etc., and its own bar in the
per-strategy PnL chart.

The one cosmetic gap: `handle_status_strategy_button` reads pair-specific
metric keys (`total_pairs`, `pairs`) and renders pair details; basket
instances render with empty pair info under the current branch. This is
cosmetic, not blocking, and is explicitly out of scope (a future task can add a
basket-aware `get_metrics` status branch if the operator wants rich basket
status).

**Prerequisite fix (fills the ADR-016 D6 wiring gap):** `Runner._register_all_callbacks`
gains the basket-listener wiring that was missing — it now registers
`StreamKey.BASKETS_UPDATED → on_discovered_baskets` for every
`BasketDiscoveryListener` and `StreamKey.BASKETS_INVALIDATE →
on_baskets_invalidated` for every `BasketInvalidateListener` (mirroring the
existing pair-listener block). This is required for *any* basket strategy —
single or multi — to receive live discovery updates. Without it the
multi-instance feature is moot (no instance would ever trade a freshly
discovered basket).

---

## Consequences

### Positive

- **One process runs all four basket sizes** with full per-instance isolation,
  independent control, and independent position books — the operator's stated
  goal. No quadruplicated infra.
- **Exploits the existing name-keyed isolation** rather than adding tables /
  columns / streams. The change is narrow: a per-instance name, a per-instance
  discovery job, a per-name discovery config. No migration, no new stream keys.
- **Telegram isolation is free.** Each instance appears and is controllable
  with no UI code changes, because the UI was already generic over
  `runner.strategies`.
- **Per-name discovery config (D4) solves the combinatorial explosion** by
  letting each size carry its own universe. k=10 can scan a `top20` universe
  while k=3 scans `top100`.
- **Fills a latent T-040 bug** (the un-wired `baskets:updated` /
  `baskets:invalidate` listeners). Without this ADR's prerequisite fix, a
  single `BasketStrategy` would never trade a freshly discovered basket — it
  only ever sees DB-loaded baskets at startup. The fix lands as part of the
  multi-instance work because the feature depends on it, but it benefits the
  single-instance case too.

### Negative

- **`BasketDiscoveryJob` is no longer a singleton** — supersedes ADR-016 § D6's
  singleton statement. The AGENTS.md anti-pattern list must not be read as
  forbidding this: the "multi-instance `Dict[str, PairDiscoveryJob]`" rule is
  pair-specific (ADR-009). A new ADR-017 note is added to AGENTS.md to record
  that the basket job is multi-instance by design.
- **Combinatorial explosion is *mitigated*, not solved.** Each size's universe
  is a YAML knob; a careless operator who sets `basket_size: 10` with
  `universe: top100` will hang the discovery job (C(100,10) ≈ 1.7×10¹³
  combinations). D4 makes the knob per-name so the operator *can* tune it, and
  the recommended YAML shrinks the universe per size, but there is no engine-
  level cap on candidate count. A proper large-k search (staged greedy /
  shortlist / max-combinations cap) is a **follow-up task** (proposed T-044),
  not bundled here.
- **Runner lifecycle is slightly more complex.** Four string-literal
  `name == "basket_strategy"` checks become `isinstance(strategy,
  BasketStrategy)` + per-name job lookups. The runner holds a dict of jobs
  instead of one. This is the necessary cost of per-instance control.
- **The default `basket_strategy` strategy entry is dropped from `Settings`
  defaults.** With multi-instance, a silent default single instance invites an
  unconfigured k=3 basket with a default discovery config; the operator should
  declare instances explicitly in the YAML/env. The exact-name recognizer
  (`name == "basket_strategy"`) is retained for backward compatibility with
  existing single-instance tests and configs, but it is no longer seeded by
  default.
- **Cosmetic Telegram status gap.** Basket instances render sparsely under the
  pair-specific status branch (out of scope; future task).

### Neutral

- The shared `baskets:updated` stream carries every instance's publish; each
  instance parses every event and early-returns on name mismatch. Negligible
  cost; acceptable.
- `strategy_name` is `≤ 50` chars by convention; no DB change is needed because
  the column is already `String(50)`.

---

## Alternatives Considered

### A1 — One process per basket size (four processes)

Run four independent processes, each with a single `BasketStrategy` at its
size, each connecting to its own Redis/DB/Telegram.

**Rejected** because: (1) quadruplicates the market collector, Redis/DB pools,
risk manager, and Telegram bot — heavy and wasteful; (2) four Telegram bots
(or four chats) for what is conceptually one operator view; (3) the operator
explicitly wants "not one basket strategy, but multiple basket strategies" in
the **same** Telegram UI; (4) the pipeline is already name-keyed, so one
process is the cheaper design.

### A2 — Per-name discovery streams (`baskets:updated:{strategy}`)

Instead of the shared `baskets:updated` stream with name filtering, give each
instance its own stream so a publish is parsed only by its target.

**Rejected** because: (1) adds new `StreamKey` constants + publisher/consumer
plumbing for a benefit (one fewer no-op JSON parse per instance per publish)
that does not earn its keep; (2) the shared stream already carries
`strategy_name` and every consumer already filters by it — the filtering is a
one-line early-return; (3) per-name streams would complicate the
`BasketDiscoveryJob.publish_results` path (it would have to publish to the
right per-name stream) for no isolation gain (the `strategy_type` DB column
already isolates persistence).

### A3 — Free-form names with an explicit class hint in config

Instead of a `basket_strategy_` prefix recognizer, add a `class:` or `type:`
field to each strategy config entry so the operator can name instances
arbitrarily (e.g. `conservative: {class: basket_strategy, ...}`).

**Rejected for this ADR** because: (1) the prefix recognizer is trivial and
the convention is readable; (2) a class-hint field is a bigger config-schema
change (every strategy type, not just baskets) and is out of scope for "run
four basket sizes"; (3) free-form names can still be used — the recognizer is
prefix-based, so `basket_conservative` also matches; the only hard constraint
is uniqueness + length. If the operator later wants non-`basket_` names, a
class-hint field is the path; it is a follow-up, not a blocker.

### A4 — A single `basket_size` knob on `BasketStrategyConfig`, not per-name discovery config

Keep one global `BasketDiscoveryConfig` and put `basket_size` on the strategy
config, so the operator writes four `BasketStrategyConfig` entries each with a
different `basket_size` but shares one discovery config.

**Rejected** because: (1) it does not solve the combinatorial explosion — all
four sizes would scan the same universe, and k=10 against `top100` is
infeasible; (2) larger k needs a *tighter* correlation pre-screen and a smaller
universe, which are discovery-config knobs, not strategy-config knobs; (3) the
discovery loop *is* per-instance (D3), so its config should be per-instance
too. Per-name discovery config (D4) is the consistent design.

### A5 — One `BasketDiscoveryJob` that discovers *all* sizes in one pass

Keep the job a singleton but have it discover k=3, 5, 7, 10 in a single run and
publish baskets tagged with their size; each `BasketStrategy` instance filters
by size.

**Rejected** because: (1) one run doing four Johansen passes at four sizes
against the union of universes is the worst-case compute (it can't shrink the
universe per size); (2) the per-instance start/pause/resume contract (the
operator's stated control need) breaks — pausing k=10 would have to pause "the
k=10 portion" of a shared job, which is not how `BaseJob` scheduling works;
(3) per-name jobs (D3) give independent scheduling for free, which is what the
operator asked for. The singleton-all-sizes design optimizes for compute the
operator did not ask to optimize, at the cost of the control the operator did
ask for.

### A6 — DB migration: a `basket_size` column on `discovered_baskets` + filter by it

Add a `basket_size` column and isolate by `(strategy_type, basket_size)` or by
`basket_size` alone, keeping a single `strategy_name = "basket_strategy"`.

**Rejected** because: (1) `strategy_type` *already* isolates per name with no
new column — adding `basket_size` duplicates an isolation dimension the name
already encodes; (2) the name-keyed isolation also covers signals and
positions, which `basket_size` would not; (3) a migration is avoidable cost.
No migration is the cheaper design (D5).

### A7 — Keep the single `basket_strategy` default; run sizes as a config loop

Generate the four instances programmatically from a `basket_sizes: [3, 5, 7, 10]`
list at config-load time, rather than declaring each explicitly.

**Rejected** because: (1) the four sizes need *different* discovery configs
(universe, thresholds — D4), which a flat `basket_sizes` list cannot express;
(2) explicit declaration in the YAML/env is more transparent and matches how
every other strategy is configured; (3) programmatic generation hides the
per-instance config from the operator. Explicit per-name declaration wins.

### A8 — Defer the prerequisite listener-wiring fix to a separate task

Ship multi-instance without fixing the `baskets:updated` /
`baskets:invalidate` listener gap; file a separate bug task.

**Rejected** because: (1) the multi-instance feature *depends* on discovery
updates reaching each instance — without the fix, no instance (single or multi)
ever trades a freshly discovered basket, so the feature is non-functional; (2)
the fix is a 6-line addition to one method that the multi-instance work edits
anyway; (3) bundling it keeps the T-040 integration-test gap closed in the same
PR. The fix is recorded in this ADR's Consequences, not hidden.

---

## Compliance

- **ADR-008 D2/D5** preserved: every `BasketDiscoveryJob` subclasses `BaseJob`
  and registers via `Scheduler.add_job`. The runner is still the only point
  that knows the job list. No direct `AsyncIOScheduler` writes.
- **ADR-008 D3 / ADR-009 D1/D2** preserved (mirrored for baskets): each job
  gates on the DB (`get_active_baskets(strategy_type=name)`), not the strategy;
  each `BasketStrategy` is the sole writer to its `strategy_type` rows in
  `discovered_baskets`. The job never calls `save_baskets`. The "singleton"
  wording in ADR-016 § D6 is superseded by this ADR's D3 (one job per basket
  strategy); the decoupling contract (gate on DB, strategy owns writes) is
  unchanged.
- **ADR-013 D2** preserved (mirrored for baskets): each instance's
  `BasketDiscoveryConfig.default_expiry_hours` is the absolute expiry cap; no
  `expiry_factor` formula.
- **ADR-014 D1/D3** preserved: each `BasketStrategy` does not implement
  `set_pause_level` and is silently skipped by `Runner.set_pause_level`.
  Reaching into `strategy.pause_level` from the bot is forbidden.
- **ADR-016 D1-D5** preserved unchanged: the model (Johansen), the spread
  (`w · log(prices)` z-scored), the sizing contract (`ratio`-weighted), and the
  rename are untouched. Only ADR-016 § D6's "singleton" statement is
  superseded (D3 here).
- **AGENTS.md anti-patterns** preserved: no sync I/O on the hot path
  (`BasketStrategy.on_tick` is async; Johansen is in the discovery jobs on
  `ProcessPoolExecutor`); no bypassing the event bus (discovery publishes
  `baskets:updated`; each strategy consumes it and filters by name); no
  modifying position state outside the Position Manager. A new note is added
  that the *basket* discovery job is multi-instance by design (the
  pair-specific `Dict[str, PairDiscoveryJob]` anti-pattern rule does not apply
  to baskets).
- **Methodology §6 (DoD)** applied: tests + lint + type-check + coverage are
  enforced by the TRACKER T-043 acceptance criteria; `make test-integration`
  is required because `src/runner.py` + `src/basket_discovery/` are touched
  (per AGENTS.md Commands).

---

## References

- `docs/adrs/adr-016-basket-strategy-johansen.md` — § D6 is the superseded
  statement (singleton); § D1-D5 are preserved.
- `docs/adrs/adr-008-unified-scheduler.md` — D2/D5 (`Scheduler` owns the job
  list; runner is the only writer); D3 (`BaseJob` shape).
- `docs/adrs/adr-009-pair-discovery-decoupling.md` — D1/D2 (job gates on DB;
  strategy owns the discovery-table writes), mirrored for baskets.
- `docs/adrs/adr-013-manual-pair-invalidation.md` — D2 (`default_expiry_hours`
  absolute cap), mirrored for baskets.
- `src/runner.py` — `_setup` (job construction), `_register_all_callbacks`
  (listener wiring), `start_strategy` / `pause_strategy` / lifecycle hooks.
- `src/strategies/basket_strategy.py` — `strategy_name` class attr (default);
  the listener mixins that consume `baskets:*`.
- `src/basket_discovery/job.py` — `job_id` (becomes per-name); the
  `strategy_name` parameterization.
- `src/utils/config.py` — `Settings.strategies` + the new `basket_discoveries`
  dict.
- `src/telegram_bot/{handlers,keyboards}.py` — the generic
  `runner.strategies` iteration that needs no changes.
