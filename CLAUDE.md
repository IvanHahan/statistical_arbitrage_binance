# Statistical Arbitrage Trading Bot (Binance)

Event-driven Python service that runs statistical-arbitrage and trend-following strategies on Binance futures/spot. Redis Streams for the event bus, async I/O end to end, stateful Position Manager, Telegram bot as the operator interface.

For the deep architecture see `docs/DESIGN.md`. For what's in/out of scope see `docs/SCOPE.md`. For active work see `docs/TRACKER.md` and `docs/HANDOFF.md`.

## Source layout

`src/` top-level modules:

- `market_collector/`, `streams/` — Binance WS + REST ingestion into Redis Streams.
- `strategies/` — pair, multivariate, and trend strategy implementations.
- `pair_discovery/` — dynamic pair selection (cointegration, correlation, half-life) + APScheduler + ProcessPoolExecutor.
- `execution/` — atomic multi-leg order execution with rollback on partial fill.
- `position_manager/`, `portfolio_manager.py`, `trade_manager.py` — stateful position lifecycle.
- `risk_manager/` — pre-trade and runtime risk checks.
- `event_bus/` — Redis Streams pub/sub wrapper.
- `telegram_bot/` — operator commands (status, pair management, controls).
- `news/`, `llm/` — RSS + tweet ingestion, LLM-assisted signals.
- `monitoring/`, `infra/`, `symbol_registry/`, `data_operations/`, `utils/`.
- Entry points: `main.py`, `runner.py`.

`tests/unit/` and `tests/integration/` mirror the module layout. Integration tests are gated by the `integration` pytest marker.

## Canonical docs (note the casing)

| File                                 | Role                                                  |
| ------------------------------------ | ----------------------------------------------------- |
| `docs/SCOPE.md`                      | What we're building, goals, SLOs, in/out of scope     |
| `docs/DESIGN.md`                     | Architecture, data model, flows, technical decisions  |
| `docs/TRACKER.md`                    | Active tasks with acceptance criteria + evidence      |
| `docs/HANDOFF.md`                    | Session-to-session continuity (canonical schema)      |
| `docs/adrs/adr-NNN-*.md`             | Binding architectural decisions (immutable; supersede with new ADR) |

There is no `todo.md` in this project — the per-session work plan lives inline in `HANDOFF.md`'s Active Task(s) section. Filenames are uppercase here even though the methodology templates use lowercase; honor the project's actual casing.

## Commands (Makefile)

```
make setup            # install-dev + docker-up
make test             # pytest tests/ -v
make test-cov         # pytest with coverage (HTML + terminal)
make test-unit        # pytest -m "not integration"
make test-integration # pytest -m integration
make lint             # flake8 src tests
make format           # black + isort src tests
make type-check       # mypy src
make run              # uvicorn src.main:app --reload (port 8000)
make docker-up        # bring up Redis, Postgres, etc.
make docker-down
```

After any code change: `make lint && make type-check && make test-unit` at minimum. Run `make test-integration` if you touched `streams/`, `execution/`, `market_collector/`, `position_manager/`, `pair_discovery/`, or `trade_manager.py`.

## Conventions

- Python 3.11+. Type hints required for new public functions; `mypy src` must stay green.
- Formatting: `black` (line length 88) + `isort`. Lint: `flake8`. Pre-commit hooks installed by `make install-dev`.
- Async-first. Don't add sync I/O on the hot path.
- Pytest markers in use: `unit`, `integration`, `slow`, `redis`, `asyncio`. Tag new tests appropriately.
- Coverage source is `src/`; new strategy code should land ≥85% per `docs/SCOPE.md` SLO.
- Database migrations via Alembic (`alembic/`). Schema changes require a new migration.
- Secrets in `.env` (gitignored); `.env.example` stays redacted.

## Skills that auto-load

Four skills carry the process knowledge so it doesn't need to live here:

- **`methodology`** — SSOT for process gates (DoD, handoff schema, PR checklist, branching, coverage) AND the canonical templates for SCOPE/DESIGN/TRACKER/HANDOFF/todo. Loads for both applying process rules and authoring these docs.
- **`spec-first-development`** — keeps implementation anchored to SCOPE/DESIGN/TRACKER; surface drift before silently coding around it.
- **`dev-guidelines`** — pre-implementation: classify the work, branch correctly, establish a green test baseline.
- **`git-workflow`** — git mechanics: branches, worktrees, parallel subagent fan-out, commits, rebase/merge, force-push safety, branch cleanup, tags. Always confirm with the user before committing, pushing, or merging.

Don't restate gates from `methodology.md`; cite the section instead (e.g., "per methodology.md §6").

## Session loop

1. Read `docs/HANDOFF.md` for last session's state.
2. Render the Opening Brief (shape defined in methodology.md §12) — context, active task with acceptance criteria, plan, questions/assumptions, success criteria.
3. Do the work in ≤1-day slices. Run commands directly; you have `bash`.
4. Close with the Closing Report (methodology.md §12) and update `docs/HANDOFF.md` using the §4 schema.
5. Update `docs/TRACKER.md` status/evidence as tasks land — incrementally, not in a batch at the end.

## Project-specific anti-patterns

- Adding sync I/O to a strategy or collector hot path.
- Bypassing the event bus to call another component directly — it breaks audit/replay.
- Editing an accepted ADR in `docs/adrs/` instead of superseding it with a new one.
- Modifying position state outside the Position Manager.
- Catching exceptions broadly in execution without logging and re-raising or routing to the risk manager — silent failures lose money here.
- Marking a TRACKER task ✅ without linking the PR + CI run + coverage % per methodology.md §6.
