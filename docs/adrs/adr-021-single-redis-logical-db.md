# ADR-021: Single Redis container — isolate modes by logical DB

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-08-26 |
| **Author** | Ivan Hahanov |
| **Supersedes** | ADR-006 § D1 **Redis** dual-container topology only (`redis-testnet` + `redis-live` as separate services / host ports 6379+6380). TimescaleDB two-stack topology from ADR-006 § D1 is **unchanged**. ADR-011 / ADR-012 wording that assumes two Redis services is superseded for Redis only. |
| **Superseded by** | — |

---

## Context

ADR-006 isolated testnet and live with **four** infra containers: two
TimescaleDB + two Redis. Dual Postgres remains necessary (different
schemas / reconciler surfaces). Dual Redis containers mainly duplicate
process + ports; mode isolation for streams/keys is already available via
Redis logical databases (`SELECT` / URL path `/0`, `/1`).

TradingAgents workers (ADR-020) attach to the same Redis as each app. Two
Redis hosts forced two worker hostnames without adding exchange-mode
semantics (TradingAgents has no testnet/live).

---

## Decision

### D1 — One Redis service

Compose exposes a single service named `redis` (host port **6379** only).
Volume: `redis_data`. Drop `redis-testnet`, `redis-live`, host port 6380.

### D2 — Mode isolation via `REDIS_DB`

| Mode | `REDIS_HOST` | `REDIS_DB` |
|---|---|---|
| testnet | `redis` | `0` |
| live | `redis` | `1` |
| ibkr-testnet | `redis` | `2` |
| ibkr-live | `redis` | `3` |

Apps and optional `tradingagents-worker-*` services set `REDIS_DB`
accordingly (`REDIS_URL=redis://redis:6379/0` or `/1`).

### D3 — TimescaleDB unchanged

`timescaledb-testnet` / `timescaledb-live` remain separate (ADR-006 DB
half preserved).

---

## Consequences

- Shared Redis failure domain across modes (accepted trade-off).
- Makefile / compose / prod compose updated to depend on `redis`.
- Operators migrating from two Redis containers must not assume port 6380;
  flush or migrate keys if reusing volumes (logical DBs are empty on a
  fresh single-volume deploy).
