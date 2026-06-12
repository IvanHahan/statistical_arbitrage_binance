# ADR-006: Two-Stack Testnet/Live Infrastructure — Separate Docker Containers per Mode

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-06-12 |
| **Author** | Ivan Hahanov |
| **Supersedes** | — |
| **Superseded by** | — |

---

## Context

`Runner.switch_mode` (src/runner.py:485–528) currently flips only the
**database name** (`trading_testnet` ↔ `trading_live`) and the Redis
**db index** (0 ↔ 1), all inside the same Docker container. The 2026-06-12
audit — run while closing out T-019 — surfaced this as a structural
risk that is orthogonal to the config-unification work T-019 just
shipped. Even with the config collapse, the lockstep mutations, the
placeholder guard, and the locked + idempotent `switch_mode`, the
container topology itself is wrong: there is no real boundary between
testnet and live.

### Concrete failure modes that worry us

- **Cluster-level blast radius.** `trading_testnet` and `trading_live`
  are two databases in the same PostgreSQL cluster. They share WAL,
  roles, `pg_hba.conf`, the connection pool's `pg_hba` cache, and the
  autovacuum worker. A misbehaving migration in one can lock the other
  (`LOCK TABLE` on a `discovered_pairs` row in testnet can block
  live-side writers on the same table); a role-grant change in one
  leaks into the other. There is no `FLUSHDB`-equivalent hazard
  specifically, but the cluster is a shared resource.
- **`FLUSHDB` cross-contamination in Redis.** Logical DB 0 and logical
  DB 1 are the **same** `redis-server` process and the same
  `appendonly.aof` file. A `FLUSHDB` typo in a script, an operator
  cleanup run, or a misconfigured migration that runs
  `FLUSHDB` against db=1 will wipe live data. A `redis-server` restart
  loses both modes' data unless AOF replay recovers both, in which
  case the writer of the wrong mode can clobber the right mode's
  streams on replay.
- **Port and host surface is the only real boundary.** Today the only
  thing that differs between modes is the database *name* (a string
  passed to `asyncpg.create_pool(database=...)`) and the Redis *db
  index* (an integer). The host, port, and connection-string shape are
  identical, which means an operator reading `ps aux | grep
  timescaledb` has no way to tell which mode the running app is
  talking to without grepping config.
- **No defence against the "wrong container" foot-gun.** If a future
  refactor accidentally points the live deployment at the testnet
  cluster, the data writes look correct (same table names, same
  schema) — the divergence is invisible until the next reconcile tick
  or the next live run.
- **No clean failure mode for "the other mode is in maintenance".**
  Today, restarting the single Redis container for a `FLUSHDB`-after-
  debug session takes down the other mode's pub/sub too. A two-stack
  topology lets us restart testnet without touching live.

### Why T-019 is not enough

ADR-005 § Decision 4 makes `Runner.switch_mode` same-value-idempotent
and lock-guarded, with `RunnerBusy` on concurrent different-value. That
fixes the *race*; it does not fix the *blast radius*. A race-free
mode switch that still routes both modes to the same container is a
mode switch in name only.

### Why we are not pursuing shared cluster + per-mode schemas

Schemas (`trading_testnet` / `trading_live` inside one `trading` DB)
solve the Redis problem partially but introduce new ones: the
`search_path` has to be set on every connection (and reset between
modes if a connection pool is shared), TimescaleDB hypertables cannot
cross schemas without per-schema chunk placement, and Alembic's
`version_table_schema` setting has to be configured correctly or the
migrations run against the wrong schema. Two schemas in one database
look cheap but they are not.

---

## Decision

### 1. One Docker container per (mode, service) pair

The local `docker-compose.yml` defines four services:

| Service             | Image                                   | Host port | Container port | Volume          |
|---------------------|-----------------------------------------|-----------|----------------|-----------------|
| `timescaledb-testnet` | `timescale/timescaledb:2.11.2-pg15`   | `5432`    | `5432`         | `tsdb_testnet`  |
| `timescaledb-live`    | `timescale/timescaledb:2.11.2-pg15`   | `5433`    | `5432`         | `tsdb_live`     |
| `redis-testnet`       | `redis:7.2-alpine`                     | `6379`    | `6379`         | `redis_testnet` |
| `redis-live`          | `redis:7.2-alpine`                     | `6380`    | `6379`         | `redis_live`    |

Both TimescaleDB containers use `POSTGRES_DB=trading_db` and
`POSTGRES_USER=postgres` / `POSTGRES_PASSWORD=postgres`; the host
differs, not the database name. The DB-name suffix trick
(`trading_testnet` / `trading_live`) is **gone** — the topology is
the identity.

### 2. `DatabaseConfig` and `RedisConfig` carry explicit per-mode pairs

```python
class DatabaseConfig(PydanticBaseSettings):
    testnet_host: str = "localhost"
    testnet_port: int = 5432
    testnet_db_name: str = "trading_db"
    live_host:    str = "localhost"
    live_port:    int = 5433
    live_db_name: str = "trading_db"
    testnet: bool = True            # runner flips this on switch_mode

    @property
    def host(self) -> str:  return self.testnet_host if self.testnet else self.live_host
    @property
    def port(self) -> int:  return self.testnet_port if self.testnet else self.live_port
    @property
    def name(self) -> str:  return self.testnet_db_name if self.testnet else self.live_db_name

class RedisConfig(PydanticBaseSettings):
    testnet_host: str = "localhost"
    testnet_port: int = 6379
    live_host:    str = "localhost"
    live_port:    int = 6380
    testnet: bool = True

    @property
    def host(self) -> str:  return self.testnet_host if self.testnet else self.live_host
    @property
    def port(self) -> int:  return self.testnet_port if self.testnet else self.live_port
```

The existing `host` / `port` / `name` / `url` properties are kept
on the public surface as derived views; the underlying state lives
in the per-mode pair + the `testnet` flag. Env-var binding uses
`env_nested_delimiter = "__"` (from ADR-005 § Decision 2):

- `DATABASE__TESTNET_HOST` / `DATABASE__LIVE_HOST` / `DATABASE__TESTNET_PORT` / `DATABASE__LIVE_PORT` / `DATABASE__TESTNET_DB_NAME` / `DATABASE__LIVE_DB_NAME`
- `REDIS__TESTNET_HOST` / `REDIS__LIVE_HOST` / `REDIS__TESTNET_PORT` / `REDIS__LIVE_PORT`

The runner is the only writer of `self.config.database.testnet` and
`self.config.redis.testnet`; other code reads the derived properties
only.

### 3. `Runner.switch_mode` flips host/port, not name/index

The body of `Runner.switch_mode` (src/runner.py:485–528) drops the
two lines that mutate the database name and the Redis db index:

```diff
- env = new_mode.db_suffix
- self.config.database.name = f"{self._base_db_name}_{env}"
- self.config.redis.db = 0 if testnet else 1
+ self.config.database.testnet = testnet
+ self.config.redis.testnet = testnet
  self.config.binance.testnet = testnet
  self.mode = new_mode
```

`Runner._base_db_name` and `Mode.db_suffix` are no longer used by the
runner (the latter remains on the enum for logging only). The post-
switch log line gains the resolved host/port:

```
Switched to live (DB host=localhost port=5433 db=trading_db, Redis host=localhost port=6380)
```

A connect failure against the new container rolls back `self.mode`
to the previous value and surfaces the underlying `asyncpg.PostgresError`
or `redis.exceptions.ConnectionError` so the Telegram `/mode` handler
can report it. (Telegram-side: catch + reply with a clear "live stack
unreachable, kept on testnet" message; do not leave the runner in a
half-switched state.)

### 4. Defaults target testnet (safe local default)

The `app` service in `docker-compose.yml` uses env-var defaults that
point at the testnet stack:

```yaml
environment:
  - DATABASE_HOST=${DATABASE_HOST:-localhost}     # resolved via DATABASE__TESTNET_HOST
  - DATABASE_PORT=${DATABASE_PORT:-5432}
  - REDIS_HOST=${REDIS_HOST:-localhost}
  - REDIS_PORT=${REDIS_PORT:-6379}
```

`DatabaseConfig()` and `RedisConfig()` with no env vars connect to
`localhost:5432` / `localhost:6379`, which is the testnet stack. The
operator opts into live by setting `BINANCE_TESTNET=false` AND
ensuring the live stack is up (`make docker-up-live`); this matches
the local-dev default of the existing `.env.template` (no
`BINANCE_TESTNET` set, default `True`).

### 5. `make` targets are explicit

| Target              | Effect                                                       |
|---------------------|--------------------------------------------------------------|
| `make docker-up`    | Bring up testnet stack only (default; safe local default).   |
| `make docker-up-testnet` | Bring up `timescaledb-testnet` + `redis-testnet`.        |
| `make docker-up-live`    | Bring up `timescaledb-live` + `redis-live`.              |
| `make docker-up-both`    | Bring up all four (full isolation, both modes runnable). |
| `make docker-down`  | Stop whichever stack is up.                                 |
| `make db-reset-testnet` | Drop the testnet volume and re-initialise.               |
| `make db-reset-live`    | Drop the live volume and re-initialise.                  |

---

## Consequences

### Positive

- **Real boundary between modes.** A `FLUSHDB` typo, a misbehaving
  migration, or a restart of the testnet stack can no longer affect
  live data. The blast radius of a single-mode bug is now bounded by
  one container.
- **Mode is now visible at the network layer.** `docker ps` shows which
  container the app is connected to; `pg_isready -h localhost -p 5432`
  vs `-p 5433` answers the testnet-or-live question without config
  grepping.
- **`Runner.switch_mode` becomes a host/port flip, not a name flip.**
  The mutation surface shrinks to one bool per config. The
  `database.name = f"{_base_db_name}_{env}"` trick (which had a latent
  bug: if the operator set a non-default `database.name` in YAML, the
  suffix was applied on top, producing `trading_custom_testnet`) is
  gone.
- **Port discipline is the operator's responsibility, but it is
  cheap.** 5433 and 6380 are the second-most-common dev ports in the
  Postgres / Redis ecosystem; collisions are possible but easy to
  resolve (override via env).
- **Independent lifecycles.** Restarting `redis-testnet` for a debug
  session does not interrupt live's pub/sub.
- **Failure rollback is clean.** A connect failure against the new
  container leaves the runner on the old container with `self.mode`
  intact.

### Negative

- **Two extra volumes and two extra containers in the local dev
  loop.** `docker-compose up` is heavier; the operator has to know
  which target to call.
- **Two extra ports to keep free on the dev machine.** 5433 and 6380
  must not collide with other services; a developer running a
  local-only Postgres for another project on 5433 will hit a port
  conflict. Mitigation: the env-var override path is documented in
  `.env.template` and the README's "Switching Modes" section.
- **No data migration from the old single-container layout.** Existing
  local state in `trading_db` and Redis db=0/db=1 has to be
  re-imported or re-discovered after the upgrade. This is
  acceptable because the local layout is a dev convenience, not
  production data; the production deploy will start with empty
  containers.
- **Two stacks to monitor in production.** Prometheus / Grafana need
  to scrape both containers; the alerting thresholds should be
  per-mode. This is operator work for the first deploy; tracked as
  a follow-up in `docs/HANDOFF.md` Risks.
- **The `testnet: bool` flag on `DatabaseConfig` is mutable runner
  state on a config object.** This is intentional (the flag IS the
  state the runner flips) but it does mean the config object is no
  longer immutable after construction. A reviewer who spots a read
  site that does `cfg.testnet = False` outside the runner is looking
  at a bug; the runner is the only legitimate writer.

### Neutral

- **The per-mode pair is duplicated in env vars.** A
  `DATABASE__TESTNET_HOST` and `DATABASE__LIVE_HOST` next to each
  other in the env file is verbose. The alternative (a single
  `DATABASE__MODES__TESTNET__HOST` map) trades verbosity for
  pydantic-settings complexity that we do not need yet. If the
  number of modes grows past two, revisit.
- **`Mode.db_suffix` becomes a logging-only field.** It remains on the
  enum for log-line consistency with T-019; the runner no longer
  reads it.

---

## Alternatives Considered

### A. Two databases in one container (status quo, with stronger contract)

Keep one container, ship `trading_testnet` and `trading_live` as
separate databases, and tighten the contract: no cross-database
queries, no shared roles beyond `postgres`, no `DROP DATABASE` from
migrations. Cost: still a single cluster, still a single
`redis-server` process. The Redis cross-contamination hazard remains.
The cluster-level blast radius remains. Rejected because the goal
is a real boundary, not a tighter contract on a shared resource.

### B. Two schemas in one database

One `trading` database, two schemas (`testnet` / `live`), one
container. Cost: `search_path` discipline on every connection,
Alembic `version_table_schema` configuration, TimescaleDB hypertable
chunk placement per schema, and a hard-to-debug failure mode where a
connection forgets to set the search path and writes land in the
default schema. Rejected because the surface area is large for a
saving of one container.

### C. One container, two logical Redis DBs (status quo) + one TimescaleDB

Accept the Redis cross-contamination as a known-hazard, document it,
move on. Cost: the failure mode that worried us in the audit (a
`FLUSHDB` from one mode wiping the other) is still live, and a
restart of the single Redis container still takes down both modes.
Rejected because the Redis blast radius is the more dangerous half
of the audit's findings.

### D. One container per mode, but shared host (different containers, no port split)

Run `timescaledb-testnet` and `timescaledb-live` on the same host
port (5432) with different container IPs on the `trading_network`
bridge. Cost: the host port has to be different anyway for the host
machine to talk to them, and operator debugging via `psql -h
localhost` becomes harder. Rejected; the port split is the operator-
facing contract.

### E. Cloud-managed databases (RDS / ElastiCache) per mode

Use AWS RDS for the database and ElastiCache for Redis, with one
cluster per mode. Cost: pulls the project into a cloud-provider
contract that the local dev loop does not need. Acceptable for
production, premature for the local docker-compose. Deferred — the
production deploy path in `.env.production.tmpl` already supports
`DATABASE_URL` style overrides; that work is orthogonal to this ADR.

---

## Cross-references

- **ADR-005 § Decision 4** — `Runner.switch_mode` lock + idempotency +
  `RunnerBusy` exception. ADR-006 complements ADR-005 by changing
  *what* the switch flips (host/port) rather than *how* it flips.
- **T-019** — Config-unification work. Independent of T-019f (the
  open sub-task); the runner-level T-020c touches the same
  `src/runner.py` body that T-019d rewrote, so T-019 PR should merge
  first to avoid conflicts on `Runner.switch_mode`.
- **T-020** — Implementation task. Sub-tasks a–f in `docs/TRACKER.md`.
- **docs/SCOPE.md** "Switching Modes" section — extended by T-020e to
  document the per-mode container topology.
- **docs/DESIGN.md** § 11 (project tree) — updated by T-020e to
  reference ADR-006.

---

## Decision Log (binding)

This ADR is **Accepted** as of 2026-06-12 and is binding on the
project per methodology §14. Any future change to the testnet/live
topology (consolidating back to one container, adding a third mode,
moving to cloud-managed databases, changing the port assignment)
must be proposed as a new ADR that **supersedes** this one. Editing
this file in place to back-rationalize a code change is a
methodology violation.
