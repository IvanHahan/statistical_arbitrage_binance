# AGENTS.md

Python 3.11+ async trading engine for Binance and IBKR, with Johansen basket,
trend, and LLM/agent strategies. Redis Streams carries events, PostgreSQL/TimescaleDB
stores positions, and Telegram provides operator controls.

## Commands

| Use | Command |
| --- | --- |
| Set up local development | `make setup` (installs dev tooling and pre-commit hooks, starts testnet) |
| Run the API | `make run` (port 8000) |
| Start or stop the local stack | `make docker-up` (testnet default), `make docker-down` |
| Build the shared image | `make build` |
| Format touched Python files | `ruff check --fix <paths>` then `ruff format <paths>`. `make format` runs both across `src` and `tests`. |
| Validate code changes | `make lint && make type-check && make test-unit` |
| Run broader checks | `make test`, `make test-integration`, `make test-cov` |

Also run `make test-integration` after touching `src/services/event_bus/`,
`src/execution/`, `src/services/market_collector_service.py`,
`src/data_operations/positions.py`, `src/basket_discovery/`, or
`src/services/trading_service.py`. See the [Makefile](Makefile) for explicit
testnet, live, and combined stack commands.

## Conventions

- Keep collectors, strategy ticks, and execution async. Wire long-lived services
  through `build_service_registry()` in [application_builder.py](src/services/application_builder.py).
- Read the [implementation guardrails](docs/design.md#8-implementation-guardrails)
  before changing execution, service wiring, strategy lifecycle, or exchange configuration.
- Add type hints to new public functions and keep mypy clean of new errors.
  Tag new tests with the applicable markers (`unit`, `integration`, `slow`, `redis`, `asyncio`).
  Coverage measures `src/`. See [scope](docs/scope.md) for new strategy coverage targets.
- Add an [Alembic migration](alembic/versions/) for schema changes. Keep env templates redacted.
- Supersede accepted ADRs with a new ADR. Keep `CLAUDE.md` as a redirect to this file.

## Jira

Not used.

## GitHub Issues

- Backlog: `is:issue is:open assignee:@me`

## Branching

- Integration branch: `main`
- Release branch: `main`

## Session workflow

- Use GitHub Issues for task selection and status. On task branches, read the
  PR handoff at startup and update it at session end per methodology §4.
- Follow methodology §6 for the done gate. Cite methodology sections by number.
- Use `git-workflow` for branch operations. Confirm before committing, pushing, or merging.

## Docs

- [Legacy tracker](docs/TRACKER.md) for historical task IDs and evidence.
- [Scope](docs/scope.md) for goals and SLOs.
- [Design](docs/design.md) for architecture and the [repository map](docs/design.md#6-project-structure-current).
- [ADRs](docs/adrs/) for binding decisions and rationale.

## Graphify

- Query `graphify-out/graph.json` first for codebase questions. It indexes Python in `src/`.
- Install `graphifyy==0.9.127` into `.venv` and use `.venv/bin/graphify`.
- Use `graphify-workflow` before committing indexed changes. The pre-commit
  hook refreshes and stages the graph. Activate hooks with `pre-commit install`.
