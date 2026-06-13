# ADR-008: Unified Scheduler Abstraction — One `BaseJob` + One `Scheduler` Owns the Shared `AsyncIOScheduler`

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-06-13 |
| **Author** | Ivan Hahanov |
| **Supersedes** | — (deprecates the implicit "per-job `scheduler.py`" pattern that grew around `DiscoveryScheduler` and `PositionReconcilerScheduler`, but neither is an accepted ADR) |
| **Superseded by** | — |

---

## Context

The runner currently owns three independent scheduled concerns and three
independent scheduler wrappers:

1. **Market collector restart** — a bare `scheduler.add_job(self.market_collector.restart, "interval", seconds=...)` call in `src/runner.py:_schedule()` (no wrapper class at all).
2. **Pair discovery** — `src/pair_discovery/scheduler.py::DiscoveryScheduler`, a multi-instance wrapper that holds `Dict[str, PairDiscoveryJob]`, one APScheduler job per auto-select strategy. The wrapper's only "scheduling" logic is `_is_auto_select(strategy)` plus an immediate-trigger-on-start-if-no-active-pairs side effect.
3. **Position reconciler** — `src/position_reconciler/scheduler.py::PositionReconcilerScheduler`, a single-job wrapper whose only logic is `if config.enabled: scheduler.add_job(...) else: log`.

All three write to the same `AsyncIOScheduler` instance that the runner
owns. Adding a fourth scheduled concern would mean picking one of three
patterns (or inventing a fourth) and threading it through `Runner._setup`
+ `Runner._schedule` + `Runner.stop` + `Runner.switch_mode`. The two
wrappers are thin enough that the duplication is more code than the
real work, and the market-collector restart has no wrapper at all, so
its add-job call lives inline in `Runner._schedule` for no
architectural reason.

Three small but real defects fall out of the current shape:

- **No common job contract.** There is nothing to grep for to enumerate
  scheduled work. A new contributor has to read `Runner._schedule` and
  the two `*_scheduler.py` files to find it.
- **Per-strategy `DiscoveryScheduler` machinery is over-engineered for
  the current configuration.** `config/simulation.yaml` sets
  `auto_select: true` for exactly one strategy (`pairs_strategy`); no
  config in the repo sets it for a second one. The `Dict[str, …]`,
  `start(name, strategy)` / `stop(name)` / `stop_all()` API surface is
  speculative generality.
- **`Runner.switch_mode` rebuilds the bare `AsyncIOScheduler` and three
  component attributes (`scheduler`, `process_pool`, etc.) inline.** The
  only thing it does with the scheduler is `scheduler.shutdown(wait=False)`;
  the per-strategy discovery scheduler is a separate object that the
  rebuilt `Runner` has to remember to re-construct. Easy to get wrong.

---

## Decision

### D1 — One `BaseJob` interface, all scheduled work conforms to it

A new `src/scheduler/base.py::BaseJob` is the single contract every
scheduled concern implements. The interface is intentionally minimal:

- Class attributes / `@property` (read by `Scheduler`):
  - `job_id: str` — unique within the runner; used as the APScheduler
    job id.
  - `interval_sec: float` — `> 0`; validated in `__init_subclass__`.
  - `enabled: bool = True` — short-circuits `Scheduler.start()` from
    registering the job.
- `async def run(self) -> None` — abstract; the tick body.
- Optional `async def setup(self)` and `async def teardown(self)` — no-op
  defaults; for jobs that need resource lifecycle beyond the tick.

Validation: a subclass missing `job_id`, `interval_sec`, or `run`
raises `TypeError` at class-definition time (via `__init_subclass__`).
This is the conformance guarantee; the test suite asserts it for the
canonical `BaseJob` example, not for every subclass.

### D2 — One `Scheduler` owns the `AsyncIOScheduler` privately

`src/scheduler/scheduler.py::Scheduler`:

- Owns a single `apscheduler.schedulers.asyncio.AsyncIOScheduler`
  instance as a **private** attribute. No public accessor. Tests that
  need a real APScheduler pass one in via a constructor kwarg
  (`Scheduler(jobs=[...], apscheduler=my_aps)`); the production runner
  passes nothing and gets the default.
- `add_job(job: BaseJob) -> None` — appends to the internal list. The
  caller's first chance to register is at construction
  (`Scheduler(jobs=[...])`); post-construction `add_job` is supported
  for symmetry with the runner's `switch_mode` flow but is rare.
- `start() -> None` — idempotent. First call starts the inner
  `AsyncIOScheduler` and registers every job whose `enabled` is `True`
  via `apscheduler.add_job(job.run, "interval", seconds=job.interval_sec,
  id=job.job_id, replace_existing=True)`. Subsequent calls are
  no-ops.
- `stop() -> None` — calls `apscheduler.shutdown(wait=False)`. After
  `stop()`, the `Scheduler` is one-shot; re-create it for a fresh
  `start()` (matches the existing `Runner.stop()` → `Runner.start()`
  cycle in `switch_mode`).
- `remove_job(job_id: str) -> None` — idempotent; swallows
  `JobNotFoundError`. Useful for tests; not on the runner's hot path.

The `AsyncIOScheduler` is **never** touched outside `Scheduler`. This
is the single-writer rule; the existing `Runner._schedule` bare
`add_job` call and the two per-job `*_scheduler.py` wrappers are the
counter-examples this ADR deletes.

### D3 — `PairDiscoveryJob` is a singleton; strategy is late-bound

`PairDiscoveryJob` is constructed once at runner setup and registered
with the `Scheduler` exactly like every other job. The per-strategy
machinery (`DiscoveryScheduler._is_auto_select`,
`Dict[str, PairDiscoveryJob]`, `start(name, strategy)`, `stop(name)`,
`stop_all()`) is deleted.

To support strategy lifecycle (`start_strategy` / `pause_strategy` /
`start_all_strategies` / `pause_all_strategies`), the job exposes two
mutators on the instance:

- `set_strategy(strategy: BaseStrategy) -> None` — binds the active
  strategy. Reads `strategy.config.pair_source.lookback_days` and
  `strategy.config.pair_source` immediately, exactly as the
  constructor does today.
- `clear_strategy() -> None` — unsets the active strategy.

`run()` begins with `if self._strategy is None: return`. After that,
the body is the same as today: `lock.locked()` skip, `_should_run()`
check, `_run_discovery()`. No other change to the I/O body.

**Re-introducing per-strategy discovery (one APScheduler job per
auto-select strategy) is a new ADR.** The pre-T-025 code supported
the multi-instance shape speculatively; the config in this repo
exercises exactly one auto-select strategy. If a second one is ever
needed, the multi-instance surface is a new wrapper, not a silent
re-introduction in `PairDiscoveryJob`.

### D4 — `MarketCollectorRestartJob` is the canonical "adding a new
job" example

A new `src/market_collector/jobs.py::MarketCollectorRestartJob(BaseJob)`
replaces the inline `scheduler.add_job(self.market_collector.restart,
...)` in `Runner._schedule`. It holds a reference to the
`MarketDataCollector` injected at construction; `run()` is `await
self._collector.restart()`. The interval is
`config.market_collector.rediscover_interval_sec`. `job_id` is
`"market_collector_restart"`.

This is the example the project's "add a new job" workflow follows:
subclass `BaseJob`, set the three class attrs, implement `run()`,
register with the `Scheduler` in `Runner._setup`. No new `scheduler.py`
file. No new wrapper class.

### D5 — Runner wiring is the single point that knows the job list

`Runner._setup` constructs the three jobs and passes them to a fresh
`Scheduler(jobs=[...])`. `Runner._schedule` calls `scheduler.start()`.
`Runner.stop` calls `scheduler.stop()`. `Runner.switch_mode` rebuilds
the `Scheduler` against the new mode's resources and re-registers the
two jobs that survive the mode switch (the singleton
`PairDiscoveryJob` re-binds the running strategy on `start_strategy`;
the singleton `PositionReconcilerJob` and
`MarketCollectorRestartJob` are constructed fresh).

### D6 — Deletions

- `src/pair_discovery/scheduler.py` (the `DiscoveryScheduler` class
  and `_is_auto_select` helper) — deleted.
- `src/position_reconciler/scheduler.py` (the
  `PositionReconcilerScheduler` class) — deleted.
- `Runner._schedule`'s inline `self.scheduler.add_job(
  self.market_collector.restart, ...)` block — replaced by registering
  `MarketCollectorRestartJob` in `_setup`.
- `Runner` no longer holds `self.discovery_scheduler` or
  `self.position_reconciler_scheduler`; it holds `self.scheduler` (the
  new `Scheduler`) and the three job instances.

---

## Consequences

### Positive

- **One grep surface for "what runs on a schedule":** `rg
  "BaseJob" src/`. The current answer is "two `*_scheduler.py` files
  and one inline `add_job` call"; the new answer is "the `Scheduler`'s
  job list, set in `Runner._setup`".
- **Adding a new scheduled concern is a 1-class change, not a
  1-class-and-1-wrapper change.** The
  `MarketCollectorRestartJob` shape is the template.
- **`Runner._schedule` shrinks to one line.** The risk that
  `switch_mode` rebuilds the scheduler but forgets the inline
  `add_job` is gone by construction.
- **Per-strategy speculative surface is gone.** If a second auto-select
  strategy ever shows up, it's a new ADR (D3), not a silent
  re-introduction.
- **Tests for the abstraction are small and focused:** ~3
  `BaseJob` conformance tests, ~6 `Scheduler` behaviour tests.

### Negative

- **Late-bound `PairDiscoveryJob` strategy is a behaviour change at the
  I/O boundary.** Today the job's `strategy` is set at construction
  and never changes; with D3, `set_strategy` can be called at any
  time. The job's `asyncio.Lock` and the `_should_run` check both
  still serialize correctly (lock is per-job, `_should_run` reads
  `self._strategy._pairs`), so the change is a net simplification.
  A test asserts the late-binding works.
- **`PairDiscoveryJob` can no longer be called from a non-scheduler
  context with a different strategy.** The only caller was the
  Telegram `/discover_pairs` handler, which constructs its own
  `PairDiscoveryEngine` directly (`Runner.discover_pairs`); that path
  is unchanged. The job is no longer used for one-off manual
  discovery. (Manual discovery never went through the job — see
  `src/pair_discovery/job.py:publish_results` docstring.)
- **The `MarketCollectorRestartJob` is a new file
  (`src/market_collector/jobs.py`)** that the project gains. Cost: one
  small class. Benefit: the project's "add a job" example is the
  discovery → restart job itself.

### Neutral

- `BaseJob` adds a tiny new dependency surface (3 attrs + 1 method);
  no new third-party libs.
- The `AsyncIOScheduler` is still a third-party dep, owned privately
  by `Scheduler`. No version change.

---

## Alternatives Considered

### A. Keep the two `*_scheduler.py` wrappers, add a third for the
market-collector restart

Rejected. The two wrappers are 50% boilerplate (start/stop, add/remove
swallow) and 50% trivial config plumbing (`if config.enabled`,
`getattr(strategy.config.pair_source, "check_interval_sec", 900.0)`).
Picking a "third" pattern means inventing a new file; the cost of
unification is one small `BaseJob` class and is strictly lower.

### B. `JobRegistry` (a separate "register all jobs" object) +
`AsyncIOScheduler` kept in the runner

Rejected in the planning round. The user explicitly asked for
"a single scheduler abstraction"; a registry plus a scheduler is two
abstractions, not one. A single `Scheduler` is enough.

### C. Make `PairDiscoveryJob` per-strategy and accept the multi-instance
machinery

Rejected. The current config exercises exactly one auto-select
strategy. The multi-instance surface is speculative and the
`Dict[str, …]`, `start(name, strategy)`, `stop(name)`, `stop_all()`
API is dead weight today. The "always build the per-instance shape
because we might need it tomorrow" anti-pattern.

### D. Build `PairDiscoveryJob` fresh on every `start_strategy` call

Rejected. With D3, the job is a singleton and the strategy is
late-bound. The job's `process_pool` / `publisher` / `db_pool` /
`fallback_symbols` references are all shared with the runner; rebuilding
the job would force re-acquiring the pool and re-binding the publisher
on every start. Late binding is strictly cheaper and the behaviour is
the same because the runner owns the job's lifetime.

### E. `apscheduler` `add_job` with `misfire_grace_time=None` and
manual `coalesce` flags per job

Rejected. Out of scope. The current code uses APScheduler defaults
for these and the audit found no misfire-related defects. Defer to a
follow-up if production shows a real misfire.

### F. Re-introduce `src/event_bus/` and have jobs publish events for
other components to subscribe to

Explicitly forbidden by AGENTS.md (T-023 anti-pattern rule). The
project's bus is Redis Streams; jobs do their own I/O and publish to
the bus only when they have an outbound event to emit (e.g. the
`pairs:updated` and `discovery:completed` events from
`PairDiscoveryJob.publish_results`).

---

## Compliance with the methodology

- §6 DoD — covered: this ADR is the binding spec for the
  implementation slice (T-025a–e). The TRACKER entry for T-025 cites
  this ADR file and the per-decision references map 1:1.
- §14 immutability — this ADR is "Accepted" on 2026-06-13. Any change
  to D1–D6 is a new ADR that supersedes this one. Editing this file
  in place is a methodology violation.
- No code in this PR is permitted to contradict D3 — if a future
  contributor wants per-strategy discovery, they write ADR-009.
