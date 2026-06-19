# ADR-011: Two Independent Trading-Bot Processes (Binance + IBKR) in One Project

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-06-19 |
| **Author** | Ivan Hahanov |
| **Supersedes** | Earlier draft ADR-011 (reverted by operator) |
| **Superseded by** | — |

---

## Context

The project currently runs a single trading-bot process against Binance
futures/spot. The operator wants to add IBKR stock pair-trading without
forking the codebase. The previous plan explored a single process that
could trade both exchanges; the operator rejected that direction and
asked for **two separate processes in the same project**, each with its
own Telegram bot.

The key constraints are:

- The bulk of the code (strategies, position manager, risk manager,
  scheduler, Telegram handlers, streams) is exchange-agnostic and should
  be reused.
- Binance and IBKR have different market models (24/7 crypto with
  leverage vs. exchange-hours stocks, different symbology, different
  API transports).
- The existing project already isolates **testnet vs live** in separate
  Docker containers (ADR-006). Adding a second exchange introduces a
  second dimension (exchange × mode).
- Each bot must be independently startable, stoppable, mode-switchable,
  and Telegram-controllable.

### Concrete failure modes we want to avoid

- **One bad exchange adapter taking down both bots.** A crash in the
  IBKR client should not stop the Binance bot, and vice versa.
- **Shared global state in `src/main.py`, `src/runner.py`, and
  `src/telegram_bot/bot.py`.** The current module-level globals assume
  a single exchange and a single Telegram bot.
- **Cross-exchange data contamination.** Positions, discovered pairs,
  Redis streams, and PnL state for Binance must never leak into IBKR
  state.
- **Two divergent projects.** Forking into a separate repo would
  duplicate fixes, tests, and operational knowledge.

### Why a single multi-exchange process was rejected

A single process running both exchanges would have required either (a)
a coordinator that holds duplicate per-exchange entities (which the
operator explicitly disliked) or (b) a dynamic exchange context inside
one Telegram bot. Either way, a bug or a mode switch in one exchange
would share the same event loop and process memory with the other,
breaking the independence the operator wants. Two processes give true
fault isolation and let each bot have its own simple mental model.

---

## Decision

### D1 — Two separate processes, one codebase

The project runs two independent Python processes from the same
repository:

- `app-binance` – the existing Binance futures/spot trading engine.
- `app-ibkr` – the new IBKR stock trading engine.

Each process is a full trading bot (FastAPI + Runner + Telegram bot +
scheduler + strategies). They share no runtime state; they share only
source code and, in local development, the same Docker network.

### D2 — One `docker-compose.yml` with two app services and per-exchange-mode infrastructure

Local development uses a single `docker-compose.yml` that defines both
app services. Infrastructure isolation follows ADR-006 and is extended
across the exchange dimension:

| Service | Host port | Purpose |
|---|---|---|
| `timescaledb-binance-testnet` | 5432 | Binance testnet DB |
| `timescaledb-binance-live` | 5433 | Binance live DB |
| `timescaledb-ibkr-paper` | 5434 | IBKR paper-trading DB |
| `timescaledb-ibkr-live` | 5435 | IBKR live DB |
| `redis-binance-testnet` | 6379 | Binance testnet streams/state |
| `redis-binance-live` | 6380 | Binance live streams/state |
| `redis-ibkr-paper` | 6381 | IBKR paper streams/state |
| `redis-ibkr-live` | 6382 | IBKR live streams/state |
| `app-binance` | 8000 | Binance bot HTTP / health |
| `app-ibkr` | 8001 | IBKR bot HTTP / health |
| `ibkr-gateway-paper` | 4002 | IBKR paper API gateway (TWS/Gateway) |
| `ibkr-gateway-live` | 4001 | IBKR live API gateway (TWS/Gateway) |
| `migration` | — | Runs Alembic against all 4 DBs once |

The DB-name suffix trick remains forbidden (ADR-006). Each container
uses `POSTGRES_DB=trading_db`; the host:port pair is the identity.

Binance connects directly to Binance REST/WebSocket endpoints, so no
separate gateway container is needed. IBKR's classic API requires a
running **IB Gateway** (or TWS) process; the bot connects to it over a
TCP socket. We therefore run one gateway container per IBKR mode and let
the `app-ibkr` process point at the active mode's gateway host/port.

### D3 — Each process has its own Telegram bot

There are two distinct Telegram bots, one per process. Each service
injects its own `TELEGRAM_BOT_TOKEN`, `TELEGRAM_API_ID`,
`TELEGRAM_API_HASH`, and `TELEGRAM_CHAT_ID`. The two bots never share a
session file, a Pyrogram `Client` name, or Redis consumer group.

The Telegram UI code stays exchange-agnostic; the exchange identity is
implicit in which bot the operator is talking to.

### D4 — `src/main.py` becomes an app factory

The module-level `init_runner(settings)` side effect is removed.
Instead, FastAPI is created by a factory:

```python
def create_app(exchange: str, config_path: str) -> FastAPI:
    settings = Settings.from_yaml(config_path)
    configure_logging(**settings.logging.model_dump())
    app = FastAPI(title=f"{exchange.title()} Trading Engine", ...)
    init_runner(settings, exchange=exchange)
    ...
```

Docker commands:

```bash
uvicorn "src.main:create_app('binance', 'config/binance.yaml')" --host 0.0.0.0 --port 8000
uvicorn "src.main:create_app('ibkr', 'config/ibkr.yaml')" --host 0.0.0.0 --port 8001
```

### D5 — `Runner` is exchange-agnostic; exchange clients are selected by config

`Runner` no longer hard-codes `BinanceClient`. It constructs the
exchange client from the active exchange config. New protocols are
introduced in `src/infra/exchange/`:

- `ExchangeClient` – REST/account/market-data contract.
- `ExchangeWebSocketClient` – streaming market-data contract.

`BinanceClient` / `BinanceWebSocketClient` become the first
implementations and keep their current behaviour. The IBKR adapter talks
to the running IB Gateway container over a TCP socket, via `ib_insync`
or the native IB API, and becomes the second implementation.

The per-process global runner singleton is preserved because each
process has its own address space; the singleton is no longer assumed to
represent a single exchange globally.

### D6 — Per-exchange YAML configuration

- `config/binance.yaml` – port of the existing `config/simulation.yaml`
  to the new factory model.
- `config/ibkr.yaml` – stock-specific universe, IBKR credentials,
  paper/live flag, and strategy config.

`Settings` keeps a `binance` section and adds an `ibkr` section. An
`EXCHANGE` env var selects which config file the factory loads. Each
app service in `docker-compose.yml` mounts only its own config file.

### D7 — One migration service targets all databases

A single `migration` service runs before either app starts and applies
Alembic to all four DB URLs. No schema `exchange` column is required;
the DB+Redis topology is the isolation boundary.

---

## Consequences

### Positive

- **True fault isolation.** A crash, mode switch, or bug in the IBKR
  bot cannot corrupt or stop the Binance bot.
- **Simple mental model.** Each Telegram bot only knows one exchange;
  there is no exchange-selection UI state to maintain.
- **Code reuse.** Strategies, position manager, risk manager,
  scheduler, and Telegram handlers are shared; only exchange adapters
  and config differ.
- **Preserves ADR-006.** The testnet/live isolation pattern is extended
  cleanly to IBKR paper/live without reintroducing DB-name suffixes.
- **One source of truth for local infrastructure.** A single compose
  file boots everything; no duplicated service definitions to drift.

### Negative

- **Larger local compose file.** 8 infrastructure services + 2 apps +
  migration requires more RAM/CPU than the current single-bot layout.
- **Two Telegram bots to manage.** Two tokens, two chat IDs, two
  bot-father setups.
- **Migration coupling in local dev.** A single migration service blocks
  both apps until all four DBs are migrated. A migration failure in one
  DB prevents either app from starting.
- **Config duplication at the env-var level.** Each compose service
  repeats `DATABASE__TESTNET_HOST`, `REDIS__TESTNET_HOST`, etc., pointing
  at different containers. This is verbose but explicit.
- **IB Gateway credentials and 2FA.** The IBKR gateway container needs
  real account credentials. Paper trading can run with 2FA disabled on
  the paper account; live trading requires a credential-injection/2FA
  solution (e.g., IBC + Docker secrets).

### Neutral

- The two processes share the same Docker network and the same source
  image. They can be deployed independently in production by using
  `docker-compose -p binance ...` / `docker-compose -p ibkr ...` or by
  extracting exchange-specific override files later.
- `DatabaseConfig` keeps its `testnet`/`live` naming internally. For the
  IBKR process, "testnet" maps to the paper-trading container. A future
  ADR can rename the mode abstraction if the mismatch becomes painful.

---

## Alternatives Considered

### A. Single multi-exchange process with a coordinator

Rejected. The operator explicitly disliked one runner holding duplicate
per-exchange entities and one Telegram bot having to multiplex two
exchanges. A single process also loses fault isolation.

### B. Two separate projects (fork)

Rejected. It would duplicate the exchange-agnostic code (strategies,
position manager, risk, scheduler, Telegram handlers) and split the
test/operational knowledge. The operator confirmed the functionality can
be reused.

### C. Two separate `docker-compose.yml` files (one per exchange)

Rejected for local development. Two compose files would duplicate the
infrastructure definitions and make it harder to boot both bots with one
command. Production deployments can still use project-name separation or
override files if independent lifecycles are needed.

### D. Shared Postgres/Redis containers with logical DB separation

One TimescaleDB + one Redis container, with 4 logical databases / DB
indices. Rejected because it conflicts with ADR-006 and the project's
safety-first infra design; a misconfigured connection or accidental
`FLUSHDB` could cross-contaminate exchanges and modes.

### E. Per-exchange containers but logical DBs per mode (2 containers)

Fewer containers than D2 but reintroduces the DB-name suffix for modes
that ADR-006 removed. Rejected because it would require a new ADR to
supersede ADR-006 for the mode dimension.

---

## Cross-references

- **ADR-005** — Binance config unification (`Settings.binance`, env-var
  naming, placeholder guard). The IBKR config section follows the same
  pattern.
- **ADR-006** — Two-stack testnet/live infrastructure. ADR-011 extends
  ADR-006 from one exchange to two exchanges.
- **ADR-007** — Telegram notifications via `telegram:notify` Redis
  Stream. Each bot consumes only its own Redis instance, so the two bots
  never see each other's alerts.
- **ADR-008 / ADR-009** — Scheduler and pair-discovery decoupling. The
  `Runner` exchange abstraction preserves the single `Scheduler` and the
  decoupled `PairDiscoveryJob`.
- **docs/TRACKER.md** — Implementation tasks T-033 and sub-tasks.
- **docs/DESIGN.md** § 0 — Decision Log entry for ADR-011.

---

## Compliance with the methodology

- §6 DoD — this ADR is the binding spec for the implementation tasks in
  `docs/TRACKER.md` (T-033). The tracker entry maps decisions to files
  and acceptance criteria.
- §14 immutability — this ADR is "Accepted" on 2026-06-19. Any change to
  D1–D7 (e.g., collapsing to one process, sharing a Telegram bot,
  switching to two compose files, removing per-exchange-mode
  containers) requires a new ADR that supersedes this one. Editing this
  file in place is a methodology violation.
