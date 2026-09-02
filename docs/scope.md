# scope.md

**Version:** 1.5
**Last updated:** 2026-07-15
**Status:** Active — defines project boundaries and success criteria

---

## Purpose

Defines what we're building, why, what success looks like, and what is explicitly out of
scope for the Statistical Arbitrage Trading Bot.

---

## Vision

Run a reliable, operator-controllable statistical-arbitrage bot on Binance Futures
(testnet + live stacks), centered on **Johansen cointegration baskets** (3+ assets), with
optional trend/LLM strategies. The historical bivariate **pair** engine has been removed
from the runtime; ADRs that describe it remain for archaeology. The next major expansion is
a second exchange backend (IBKR futures) under ADR-019 — same harness, startup-only
`EXCHANGE` selection.

---

## Goals (what success looks like)

- **Goal 1:** Basket strategy production-ready — configurable multi-instance baskets
  (ADR-016/017), discovery job per instance, live z-score trading.
- **Goal 2:** Trend (and optional LLM) strategies remain available behind the same
  `Service` / Telegram controls where configured.
- **Goal 3:** Atomic multi-leg execution with rollback; positions persisted via
  `PositionCRUD`; monitor enforces SL/TP/holding-period (ADR-018).
- **Goal 4:** One-image, two-env-files deploy (ADR-012) with dedicated DB/Redis per mode.
- **Goal 5:** Dry-run mode for live data without orders (ADR-015), startup-only.
- **Goal 6:** Operator UI via Telegram (start/stop, status, invalidation flows that still apply to baskets).
- **Goal 7:** Documentation (`scope` / `design` / ADRs / TRACKER / HANDOFF) matches the ServiceRegistry architecture (T-046).
- **Goal 8 (in progress):** Multi-exchange IBKR backend (ADR-019 / T-045) without forking the image.

---

## Success Metrics (SLOs)

- **Strategy signal latency:** ≤ 500ms from tick arrival to signal generation (p99)
- **Position create latency:** ≤ 1s from execution result to `PositionCRUD` persistence (p99)
- **Test coverage on new strategy code:** ≥ 85% (unit + integration)
- **Execution atomicity:** 0 partial fills without rollback
- **Docs accuracy:** AGENTS / design / TRACKER describe the tree that ships on `main`
- **Basket discovery:** scheduled job completes within configured interval for the declared universe (combinatorial cost owned by per-size universe sizing — ADR-017 D4)

---

## In Scope

- Basket cointegration strategy + multi-instance discovery (Johansen)
- Trend / LLM strategies as optional YAML entries
- `ServiceRegistry` lifecycle + Telegram operator control
- Position monitoring (SL / TP / trailing / holding-period)
- Position reconciler (detect + alert)
- Dry-run / paper / exchange execution modes (per ADR-015 + execution config)
- Testnet + live isolated stacks (ADR-012)
- Planned: IBKR futures backend (ADR-019), basket-only

---

## Out of Scope (for now)

- Rebuilding the pair trading / pair discovery stack (would need a new ADR)
- High-frequency / sub-100ms optimisation
- ML regime detection and adaptive thresholds
- Multi-venue beyond Binance + the ADR-019 IBKR plan
- Cross-strategy portfolio optimiser
- Runtime mutation of `MODE`, `dry_run`, or (future) `EXCHANGE`
- Regulatory / tax packages as product features
- Full metrics stack until T-010 lands (`/metrics` not present on current `main`)

---

## Constraints & Assumptions

**Constraints:**
- Async-first hot path; no sync I/O in collectors/strategies/execution.
- Binance Futures rate limits must be respected.
- PostgreSQL is source of truth; Redis for streams + ephemeral live state.
- Single shared `trading-engine` image; identity is the env file (ADR-012).
- Accepted ADRs are immutable; supersede to change.

**Assumptions:**
- Cointegrating relationships remain usable over short trading windows.
- Operator monitors Telegram alerts and can shut strategies.
- IBKR paper account maps to `MODE=testnet` when ADR-019 lands.

---

## Stakeholders

| Stakeholder | Role |
|-------------|------|
| Operator / trader | Config, go-live, manual intervention |
| AI / implementer | Design, code, tests, docs |
| `PositionCRUD` / execution engine | Persistence and atomic fills |
| Exchange (Binance; later IBKR) | Market data + orders |

---

## Risks (current)

- **Regime break** → monitor SL + ADR-018 D7 basket expiry on SL/timeout
- **Silent execution failure** → treat as the top anti-pattern; log and fail closed
- **ADR-019 path drift post-T-046** → remap consumers before Phase 1
- **Continuous vs front-month futures (IBKR)** → isolate mapper in `IBKRClient`
- **Credential / network exposure** → operator security follow-up (rotate keys, tighten compose ports)

---

## Milestones

> Early M1–M9 (pair + PCA era) are complete or superseded. Live capital go-live remains an
> operator gate, not an engineering blocker.

| ID | Milestone | Status |
|----|-----------|--------|
| M-B1 | Basket strategy (ADR-016) on `main` | ✅ |
| M-B2 | Multi-instance baskets (ADR-017) on `main` | ✅ |
| M-B3 | Spread-based risk + D7 invalidate (ADR-018) on `main` | ✅ |
| M-S1 | ServiceRegistry refactor (T-046) on `main` | ✅ |
| M-X1 | IBKR multi-exchange (ADR-019 / T-045) | 🔵 Phase 0 |
| M-O1 | Observability / metrics (T-010) | ⚪ |
| M-L1 | Operator live capital staged rollout | 🟡 gated on operator |

---

## Dependencies

| Dependency | Status |
|------------|--------|
| Binance Futures API | Stable |
| TimescaleDB + Redis per mode | Stable (compose) |
| IB Gateway image (ADR-019) | Planned (`ghcr.io/gnz-ftw/ib-gateway-docker:stable`) |
| Telegram bots (testnet + live) | Operator-provisioned |

---

## Per-mode deployment (binding — ADR-012)

One image, two services (`app-binance-testnet` / `app-binance-live`), separate env files, separate DB/Redis.
No runtime `switch_mode`. See `docs/design.md` §4 and ADR-012.

---

## Success Definition (End-of-Scope Validation)

- Basket instances discover, trade, and risk-manage without silent failures.
- Testnet and live stacks run from the same image with distinct env files.
- Docs (AGENTS / design / TRACKER / HANDOFF) match `main`.
- ADR-019 either Accepted with green Phase 1–4 gates or explicitly deferred.

---

## Changelog

| Date | Version | Changes | Author |
|------|---------|---------|--------|
| 2026-07-15 | 1.5 | Rewrite for ServiceRegistry + basket-primary (pair runtime removed); IBKR as Goal 8; milestones refreshed. | Dev |
| 2026-06-25 | 1.4 | Basket / Johansen scope updates (ADR-016). | Dev |
