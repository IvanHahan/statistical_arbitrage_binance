# tracker.md

**Version:** 1.51
**Last updated:** 2026-07-02
**Status:** Active task tracking — single source of truth for work items

---

## Purpose

Tracks tasks, acceptance criteria, status, owners, and evidence for the trading bot.
Done tasks are kept compact here (one line + evidence); full design lives in the ADR
files (`docs/adrs/`) and the merged-branch git history.

---

## Status Glyphs

⚪ Not started | 🔵 In progress | ✅ Done | ⚠️ Blocked | ❌ Cancelled

---

## Active Tasks

## T-045 — [feature] Multi-exchange support — IBKR backend (ADR-019)
- Status: 🔵 Phase 0 in progress (T-045a: ADR-019 ✅ written this session; config axis + AGENTS anti-pattern pending) | Dates: filed 2026-07-02, started 2026-07-02
- Owner: Dev
- Branch: `feature/ibkr-integration` (cut from `main`).
- Scope: extend the bot to a **second exchange — IBKR (Interactive Brokers)**, reusing the
  existing harness and adding an IBKR exchange client alongside Binance. Per
  [ADR-019](docs/adrs/adr-19-multi-exchange-engine.md) (binding): introduce a
  `BaseExchangeClient` + `MarketDataFeed` abstraction (Phase 1, a pure no-behaviour-change
  refactor with the Binance path as regression anchor), then add `IBKRClient` +
  `IBKRMarketDataFeed` + `IBKRExecutionEngine` (Phase 2). Exchange is selected by a new
  **startup-only** `EXCHANGE=binance|ibkr` env var — a sibling of `MODE` in the one-image-
  N-env-files model (ADR-012 generalised from the *mode* axis to the *exchange × mode* axis).
  **IBKR futures** (v1) — the basket strategy (`BasketStrategy`, ADR-016/017) goes long/short;
  futures are natively long/short and fit the existing basket engine directly. Continuous-contract
  (`ContFuture`) for **discovery**, front-month `Future` for **execution** (the mapping is isolated
  inside `IBKRClient`). **Basket-only on IBKR** — `PairDiscoveryJob` is gated off by strategy
  absence in the IBKR YAML, not by an exchange hard-code; the basket strategy is the focus.
  **Auto-discovery of cointegrated baskets** must work on IBKR; the existing `BasketDiscoveryJob`
  is exchange-agnostic via the client abstraction (only calls `fetch_ohlcv` + volume ranking), so
  it needs **no job/strategy code change**. **IB Gateway** is a pulled third-party sidecar
  (`ghcr.io/gnz-ftw/ib-gateway-docker:stable`), one per mode. **Dry-run** reuses ADR-015 unchanged —
  set `EXECUTION__DRY_RUN=true` in the IBKR env file → "live market data (gateway connected), no
  orders, in-memory positions only". `MODE=testnet` maps to the IBKR **paper account** (every IBKR
  account ships with a mirror paper account); `MODE=live` = real account. **Dedicated per-mode
  DB/Redis** for IBKR (instrument universes must not cross-contaminate the reconciler).
- Design: [ADR-019](docs/adrs/adr-19-multi-exchange-engine.md) (binding; 5-phase plan; Context +
  Decision + Consequences + Alternatives + Compliance + References). Key decisions:
  - **D (Phase 0):** `EXCHANGE: Literal["binance","ibkr"]` startup-only field on `Settings` +
    `_unify_exchange` validator (mirrors `_unify_binance_mode`); `EXCHANGE` env var is SSOT,
    immutable at runtime; no `Runner.switch_exchange` dispatcher, no Telegram toggle; static-guard
    test `tests/unit/test_no_runtime_exchange_switch.py` pins the invariant (mirrors
    `test_runner_no_switch_mode.py` / `test_runner_no_runtime_dry_run.py`). `IBKRClientConfig`
    (prefix `IBKR_`: `host`/`port`/`client_id`/`account`/`password`) added to `Settings`.
  - **D (Phase 1):** `BaseExchangeClient` Protocol + `FuturesExchangeClient` mixin (Binance adopts;
    IBKR does not — no per-order leverage/margin API). `MarketDataFeed` Protocol emitting
    normalised `(symbol, TickData)`; Binance `bookTicker` parsing moves from the collector into the
    Binance feed. Consumers retyped against the contracts. `PairDiscoveryJob` gated on
    `"pairs_strategy" in config.strategies`. Green baseline gate before any IBKR code lands.
  - **D (Phase 2):** `IBKRClient(BaseExchangeClient)` via `ib_async.Ib`; `IBKRMarketDataFeed`;
    `IBKRExecutionEngine(BaseExecutionEngine)` (rejects `leverage_ratio`/`margin_mode`); runner
    dispatch on `config.exchange`.
  - **D (Phase 3):** single `Dockerfile` (just rebuild after `ib-async` added); compose IBKR services
    under `profiles: [ibkr]`; dedicated per-mode DB/Redis + migration; pulled gateway sidecars; env
    templates `.env.ibkr-testnet`/`.env.ibkr-live`.
  - **D (Phase 4):** factor `_execute_leg_dry_run` + banner into `BaseExecutionEngine` so IBKR
    inherits dry-run; static-guard tests; integration test (gated `ibkr` marker); docs.
- Decision: **One image, N env files** (the `trading-engine` image is reused unchanged; `EXCHANGE`
  selects the backend at startup) — the operator explicitly rejected a per-exchange image. **IBKR
  futures, basket-only** (spot stocks can't be shorted cleanly; the basket engine is long/short).
  **Pure-refactor-first** (Phase 1 must be behaviour-preserving for Binance before any IBKR code
  touches a consumer) — this keeps the change auditable and the Binance regression surface at zero.
  **Dedicated per-mode DB/Redis** (shared DB would make each backend's reconciler flag the other's
  positions as `ORPHAN_ON_EXCHANGE`). **Dry-run reused, not re-implemented** (ADR-015's global flag
  composes with any client).
- Sub-tasks (each ≤1 day per methodology §2/§3):
  - **T-045a (S1 — Phase 0) — ADR-019 + `EXCHANGE` config axis + `IBKRClientConfig` + AGENTS anti-pattern.**
    ✅ ADR-019 written this session (`docs/adrs/adr-19-multi-exchange-engine.md`). `src/utils/config.py`:
    new `exchange: Literal["binance","ibkr"] = Field(default="binance")` on `Settings`; new
    `_unify_exchange` `@model_validator(mode="after")` (mirror of `_unify_binance_mode`) so the
    top-level `EXCHANGE` env var is the single source of truth; new `IBKRClientConfig` (prefix
    `IBKR_`: `host`/`port`/`client_id`/`account`/`password`, binds from `IBKR_GATEWAY_HOST` etc.);
    `settings.ibkr` added to `Settings`. `AGENTS.md` anti-pattern block gains the new rule (no
    per-exchange image / `Dockerfile.ibkr`, no runtime `EXCHANGE` switch / `set_exchange` /
    Telegram `/exchange` toggle, no `self.exchange =` outside `Settings`). **No production code
    beyond `config.py` in T-045a.**
  - **T-045b (S2 — Phase 1) — Abstraction refactor (no behaviour change; Binance path untouched).**
    New `src/infra/exchange/base.py`: `BaseExchangeClient` Protocol — common surface
    (`account_info`, `fetch_ticker`, `fetch_order_book`, `fetch_ohlcv`, `place_order`,
    `cancel_order`, `fetch_order`, `get_symbol_info`, `get_position_info`, `fetch_book_ticker`,
    `fetch_book_tickers`, `fetch_all_tickers`, `get_exchange_info`, `test_connection`, `close`,
    `get_status`) + `FuturesExchangeClient(BaseExchangeClient)` mixin (`set_leverage`,
    `set_margin_type`, `get_funding_rate`); `BinanceClient` adopts the mixin. New
    `src/market_collector/feed.py`: `MarketDataFeed` Protocol (`watch_ticker` → emits
    `(symbol, TickData)`, `close`); refactor `BinanceWebSocketClient` to satisfy it and relocate
    `MarketDataCollector._parse_ticker` Binance-payload parsing into the Binance feed. Retype
    consumers against the abstractions (types only, no logic): `execution/exchange.py`,
    `execution/__init__.py`, `portfolio_manager.py`, `position_reconciler/job.py`,
    `market_collector/collector.py`, `basket_discovery/job.py`, `basket_discovery/engine.py`,
    `runner.py`. Gate `PairDiscoveryJob` construction on `"pairs_strategy" in config.strategies`.
    **Gate:** `make lint && make type-check && make test-unit` green with Binance behaviour
    unchanged (this is the proof the abstraction is behaviour-preserving).
  - **T-045c (S3 — Phase 2.1-2.2) — `ib-async` dependency + `IBKRClient`.** `requirements.txt`: add
    `ib-async` (maintained async-native fork of `ib_insync`; plays with the single asyncio loop).
    New `src/infra/exchange/ibkr_client.py`: `IBKRClient(BaseExchangeClient)` using `ib_async.Ib`
    connected to the gateway at `config.host:config.port` with `config.client_id`. Symbol→`Contract`
    mapper (default `SMART`/`USD`; per-symbol overrides from `IBKRClientConfig`): `ContFuture` for
    discovery, front-month `Future` for execution. Implement: `reqHistoricalData`→`fetch_ohlcv`;
    `reqMktData`/`reqTickers`→`fetch_book_ticker(s)`/`fetch_all_tickers`; `placeOrder`→`place_order`
    (IBKR returns fill + commission directly — no `recover_avg_price`); `reqOpenOrders`/
    `reqAllOpenOrders`→order lifecycle; `accountSummary`/`positions`→`account_info`/
    `get_position_info` (mapped to domain models; IBKR-absent fields default sensibly). `_validate_config`
    rejects `leverage_ratio`/`margin_mode`.
  - **T-045d (S4 — Phase 2.3-2.4) — `IBKRMarketDataFeed` + `IBKRExecutionEngine`.** New
    `src/market_collector/ibkr_feed.py`: `IBKRMarketDataFeed(MarketDataFeed)` — streams via
    `reqMktData` callbacks (bid/ask/last) → normalised `TickData` on the existing `market_data:all`
    stream (strategy sees IBKR ticks exactly as Binance ticks; no strategy code change). New
    `src/execution/ibkr.py`: `IBKRExecutionEngine(BaseExecutionEngine)` implementing `_execute_leg`/
    `_rollback`; `_validate_config` forbids `leverage_ratio`/`margin_mode`; reuses the factored-out
    dry-run stub (T-045g) + the shared atomic multi-leg `execute()`.
  - **T-045e (S5 — Phase 2.5-2.6) — Runner dispatch + execution-engine factory + unit tests.**
    `src/runner.py::_build_core_resources` + `_setup` branch on `config.exchange`: `ibkr` →
    `IBKRClient` + `IBKRMarketDataFeed` + `IBKRExecutionEngine`; `binance` → unchanged.
    `src/execution/__init__.py::create_execution_engine` gains an exchange/engine-type switch.
    Unit tests (mocked `ib_async`): client surface, feed normalisation, the continuous-vs-front-month
    contract mapper, the execution engine's real + dry-run paths. Coverage ≥85% on new code.
  - **T-045f (S6 — Phase 3) — Docker compose + env templates + Makefile + IBKR YAML + static guards.**
    No new Dockerfile (single image rebuild only); add static-guard test asserting no per-exchange
    Dockerfile. `docker-compose.yml`: add `ib-gateway-testnet`/`-live` (pulled
    `ghcr.io/gnz-ftw/ib-gateway-docker:stable`), `timescaledb-ibkr-testnet`/`-live`,
    `redis-ibkr-testnet`/`-live`, `migration-ibkr-testnet`/`-live`, `app-ibkr-testnet` (host `8002`),
    `app-ibkr-live` (host `8003`) — all using the same `trading-engine` image, under
    `profiles: [ibkr]`; each `app-ibkr-*` `depends_on` its gateway (healthy) + DB + Redis + migration.
    New `.env.ibkr-testnet.template`/`.env.ibkr-live.template` (`EXCHANGE=ibkr`, `MODE`, IBKR creds,
    `IBKR_GATEWAY_HOST`, dedicated DB/Redis hosts, separate Telegram bot, `EXECUTION__DRY_RUN=false`);
    existing `.env.testnet.template`/`.env.live.template` gain `EXCHANGE=binance`. Makefile:
    `docker-up-ibkr-testnet`/`-live`/`-both`, `db-migrate-ibkr-*`, `dev-start-ibkr-*`; mirror in
    `docker-compose.prod.yml`. `config/simulation_ibkr.yaml`: only `basket_strategy_<k>` instances +
    per-name `basket_discoveries` (IBKR futures universe); `pairs_strategy` omitted.
  - **T-045g (S7 — Phase 4.1-4.3) — Factor dry-run stub + static-guard tests + integration test.**
    Move `_execute_leg_dry_run` + the startup `DRY-RUN MODE IS ACTIVE` banner from
    `ExchangeExecutionEngine` into `BaseExecutionEngine` (or a `DryRunMixin`); the stub depends only
    on `self.client.fetch_book_ticker(...)` (which `IBKRClient` implements) → IBKR inherits dry-run.
    Verify `EXECUTION__DRY_RUN=true` in `.env.ibkr-*` → live data, no orders, in-memory positions,
    `dry_run_simulated_orders` increments. `tests/unit/test_no_runtime_exchange_switch.py` (mirror
    of `test_runner_no_switch_mode.py`) pins the `EXCHANGE` startup-only invariant + the
    no-per-exchange-Dockerfile assertion. Integration test (gated `integration`+`ibkr`; needs a
    running gateway) for the IBKR order lifecycle + basket discovery + reconciler.
  - **T-045h (S8 — Phase 4.4) — Docs + final pre-flight + HANDOFF refresh.** Update `docs/design.md`
    §11 (file tree: new `ibkr_client.py`/`ibkr_feed.py`/`execution/ibkr.py`/`exchange/base.py`/
    `market_collector/feed.py`) + §14 (multi-exchange now realised, not a future enhancement).
    Update `docs/scope.md` (IBKR futures basket scope). Pre-flight greps: `rg "Dockerfile\." .` →
    only the single `Dockerfile`; `rg "switch_exchange|set_exchange" src/` → 0 matches;
    `rg "self\.exchange\s*=" src/` → only `config.py`. `make test-unit` + `make type-check` + `make
    lint` + `make test-integration` all green. HANDOFF refreshed per methodology §4.
- Acceptance criteria:
  - [x] ADR-019 written at `docs/adrs/adr-19-multi-exchange-engine.md` (binding; 5-phase plan;
    Context + Decision + Consequences + Alternatives + Compliance + References). — T-045a ✅
  - [ ] `Settings.exchange: Literal["binance","ibkr"]` startup-only + `_unify_exchange` validator;
    `IBKRClientConfig` added; `EXCHANGE=binance` added to existing env templates. — T-045a
  - [ ] `AGENTS.md` anti-pattern block gains the multi-exchange rule (no per-exchange image /
    Dockerfile / runtime switch / Telegram toggle).
  - [ ] `BaseExchangeClient` + `FuturesExchangeClient` Protocols; `BinanceClient` adopts the mixin;
    `MarketDataFeed` Protocol; Binance WS client refactored to emit `TickData`; Binance-payload
    parsing relocated out of the collector. — T-045b
  - [ ] All exchange-touching consumers retyped against the abstractions; `PairDiscoveryJob` gated on
    `"pairs_strategy" in config.strategies`. — T-045b
  - [ ] **Phase 1 green baseline:** `make lint && make type-check && make test-unit` pass with the
    Binance path behaviour-identical (the binding gate before Phase 2). — T-045b
  - [ ] `ib-async` in `requirements.txt`; `IBKRClient(BaseExchangeClient)` implements the full common
    surface incl. the `ContFuture`/front-month contract mapper; `_validate_config` rejects
    leverage/margin. — T-045c
  - [ ] `IBKRMarketDataFeed(MarketDataFeed)` emits normalised `TickData` on `market_data:all`;
    `IBKRExecutionEngine(BaseExecutionEngine)` implements `_execute_leg`/`_rollback`, rejects
    leverage/margin, reuses the dry-run stub. — T-045d
  - [ ] Runner dispatches on `config.exchange`; `create_execution_engine` gained the engine-type
    switch; unit tests for client/feed/mapper/engine (mocked `ib_async`) pass at ≥85% coverage. — T-045e
  - [ ] Single `Dockerfile` rebuilt (no `Dockerfile.ibkr`); compose IBKR services under
    `profiles: [ibkr]`; dedicated per-mode DB/Redis + migration; pulled gateway sidecars; env
    templates; Makefile targets; `config/simulation_ibkr.yaml` (basket-only). — T-045f
  - [ ] Dry-run stub factored into `BaseExecutionEngine`; `EXECUTION__DRY_RUN=true` works on IBKR
    (gateway connected, no orders, in-memory positions, counter increments). — T-045g
  - [ ] `tests/unit/test_no_runtime_exchange_switch.py` passes (pins startup-only `EXCHANGE` + no
    per-exchange Dockerfile); integration test (gated `ibkr`) passes for order lifecycle + basket
    discovery + reconciler. — T-045g
  - [ ] `design.md` §11 + §14 + `scope.md` updated; pre-flight greps clean; `make test-unit` + `make
    type-check` + `make lint` + `make test-integration` green; HANDOFF refreshed. — T-045h
- Evidence: T-045a ✅ ADR-019 written this session. Code sub-tasks T-045b-h pending.
- Dependencies: independent of T-039/T-040/T-043/T-044 (different branches; those are pre-merge).
  Phase 1 (T-045b) touches `src/trade_manager.py` + `src/basket_discovery/` consumers →
  `make test-integration` required per AGENTS.md. The new `BaseExchangeClient` is derived from the
  existing `BinanceClient` surface, so any in-flight Binance change should merge first to avoid
  contract drift.
- Notes: the **continuous-vs-front-month futures mapping** is the main design risk — a basket
  discovered on continuous-contract history is executed on a real front-month contract, and a roll
  can shift the spread. Mitigation: the mapping is isolated in `IBKRClient`, discovery uses
  `ContFuture`, and the basket strategy's z-score re-computes on live ticks (a roll drift surfaces
  as a z-score move the strategy already reacts to). Precise roll policy (roll on volume drop vs.
  first-notice) is a `BasketStrategyConfig`/`IBKRClientConfig` knob decided at Phase 2 implementation.
  **IBKR options / spot stocks are deferred** (out of scope for v1 — futures-only). The
  `ib-gateway-docker` image is pinned `:stable`; a specific tag can be pinned in Phase 3 if reproducibility
  demands it.

## T-039 — [feature] Dry-run mode (ADR-015)
- Status: 🔵 code-complete on `feature/t-039-dry-run` (T-039a-d ✅; T-039e-f pending) | Filed 2026-06-22
- Owner: Dev
- Branch: `feature/t-039-dry-run` (cut from `main` @ `6638f92`).
- Scope: per [ADR-015](docs/adrs/adr-015-dry-run.md) (binding) — a global `dry_run: bool = False` on
  `ExecutionConfig` (binds from `EXECUTION__DRY_RUN`; **startup-only, no runtime mutation**) for
  "live data, no orders, no persistence" mode against Binance Live. Execution engine is the
  order-placement boundary (`_execute_leg`/`_rollback` short-circuit; fabricate a `FILLED` `Order`
  `DRYRUN-<uuid>` + `avg_price` from `leg.price`/`bookTicker`; loud startup banner). Position manager
  is the persistence boundary (`create_position`/`close_position`/`_store_pnl_in_redis`/
  `_cleanup_redis_pnl` short-circuit; in-memory `Position`; lifecycle events still publish). Risk
  manager stays armed. `PositionReconcilerJob` is **not registered at all** in dry-run (T-039d pivot:
  supersedes ADR-015 § D4 "skip-alerts" — zero API weight + zero job bookkeeping). New
  `dry_run_simulated_orders{side,symbol}` Prometheus counter.
- Acceptance criteria (condensed):
  - [x] ADR-015 + SCOPE/DESIGN §13.7 + AGENTS anti-patterns + env templates (`EXECUTION__DRY_RUN=false`).
  - [x] `ExecutionConfig.dry_run` binds from `EXECUTION__DRY_RUN`; engine `_execute_leg`/`_rollback`
    short-circuit + startup banner + Prometheus counter.
  - [x] `HybridPositionManager`/`InMemoryPositionManager` `dry_run` ctor arg; create/close/persist
    short-circuits; lifecycle events still publish; `init_position_manager` threads kwarg.
  - [x] `Runner._setup` does not construct/register `PositionReconcilerJob` when `dry_run` is True
    (single gate; job unchanged from `main`; supersedes ADR-015 § D4).
  - [ ] `tests/unit/test_runner_no_runtime_dry_run.py` static-guard test (T-039e).
  - [ ] Final pre-flight greps clean + HANDOFF refresh (T-039f).
- Evidence: code-complete; ~22 unit tests; 858 → ~880 pass. PR pending (`gh` API access blocked).
- Notes: design pivoted twice in-session — (1) Telegram-toggle → env-var-only (D1/D5; mirrors `MODE`);
  (2) skip-alerts-only → don't-register-at-all (T-039d). Full detail in ADR-015 + prior tracker versions.

---

## Done — Code-Complete (pre-merge)

> Full design in the ADR files; detail is in the merged-branch git history.

| ID | Title | ADR | Branch | Status | Key Evidence |
|----|-------|-----|--------|--------|--------------|
| T-044 | Per-pair/basket stop-loss + max-holding from spread variance | [ADR-018](docs/adrs/adr-018-spread-based-stop-loss.md) | `feature/spread-based-stop-loss` (`99ce8e5`) | ✅ 100% | 960/960 unit (+17); risk manager reads per-position thresholds w/ global fallback; Pairs/BasketStrategy stamp SL/max-holding from live/discovery spread std; 0 new lint/type errors. PR pending (API access blocked). |
| T-043 | Multi-instance BasketStrategy (k=3/5/7/10) | [ADR-017](docs/adrs/adr-017-multi-instance-basket-strategy.md) | `feature/multi-instance-basket-strategy` | ✅ code-complete | 936 unit pass; one `BasketDiscoveryJob` per instance (`job_id=basket_discovery:{name}`); per-name `basket_discoveries` config; listener-wiring fix bundled; 0 new lint/type errors. Pre-merge review. |
| T-040 | Rewrite MultivariantStrategy → BasketStrategy (Johansen) | [ADR-016](docs/adrs/adr-016-basket-strategy-johansen.md) | `fix/multivariant-strategy` (6 commits) | ✅ code-complete | 897 unit pass (+36); `src/basket_discovery/` + `discovered_baskets` migration 007 + `BasketStrategy` (price-level spread, one z); `TradeManager` ratio-weighted sizing (fixes pair dollar-neutrality); old PCA code deleted; 260 mypy (−7). Pre-merge review. |

---

## Done — Pending Merge

| ID | Title | Branch | Status |
|----|-------|--------|--------|
| T-032 | AvgPrice=0 recovery from userTrades + defensive guard | `hotfix/t-032-fill-price-recovery` | ✅ code-complete, PR pending |
| T-031 | Position reconciler nets per-symbol (ADR-010) | `hotfix/t-031-atomic-position-cap` | ✅ code-complete, PR pending |
| T-027 | Scheduler lifecycle controls + pair-discovery follows strategy state | `refactor/t-027-scheduler-lifecycle` | ✅ code-complete, PR pending |
| T-026 | Decouple `PairDiscoveryJob` from `PairsStrategy` (ADR-009) | `refactor/t-026-decouple-pair-discovery` | ✅ code-complete in-tree |
| T-025 | Unified scheduler abstraction (BaseJob + Scheduler, ADR-008) | `refactor/t-025-unified-scheduler` | ✅ code-complete, PR pending |

---

## Done — Merged

> Tasks T-033 … T-038 are merged to `main`. Full design in the ADR files and git history. Highlights only.

| ID | Title | Date | Branch / Commit | Key Evidence |
|----|-------|------|-----------------|--------------|
| T-038 | Multi-level pause for PairsStrategy (ADR-014) | 2026-06-22 | PR #86 / `6638f92` | 858/858 unit; 19/19 integration; 267 mypy (0 new); 0 new F/W lint |
| T-037 | Manual pair invalidation + 48h default expiry + PairManager (ADR-013) | 2026-06-20 | PR #84 / `8b03b6f` | 803/803 unit; 19/19 integration; 258 mypy; 0 new F/W/E9 |
| T-036 | Migration startup race retry (T-034 regression) | 2026-06-20 | `cd6332c` | Retry-with-backoff in `scripts/migrate.py` |
| T-035 | `Settings.mode` ↔ `BinanceClientConfig.mode` unification | 2026-06-20 | `4cc2811` | 742/742 unit; +12 tests |
| T-034 | One image, two env files (ADR-012; supersedes ADR-011 § D1) | 2026-06-20 | PR #83 | 730/730 unit; 281 mypy; 0 new E501s |
| T-033 | Per-position close cooldown (1 failure → 15 min skip) | 2026-06-20 | `3a72aba` | 697/697 unit; 48/48 + 1 skipped integration; 282 mypy (−1) |

## ❌ Cancelled

| ID | Title | Reason |
|----|-------|--------|
| T-041 | MultivariantStrategy hot-path/economics fixes | Superseded by T-040 rewrite (ADR-016 Path A) — bug targets in deleted PCA code; surviving concerns folded into T-040. |
| T-042 | MultivariantStrategy logic/docs fixes | Superseded by T-040 rewrite (ADR-016 Path A) — `n_components` crash + component inconsistency eliminated (one spread, no PCA components); surviving concerns folded into T-040. |

---

## Archived Completions

> Tasks T-001 … T-024 and migration details are in the git history and prior tracker versions.
> Highlights: T-017 dynamic symbol discovery; T-018 position reconciler (ADR-004); T-019/T-020
> live/testnet config + two-stack infra (ADR-005/006); T-021 Telegram notify stream (ADR-007);
> T-022/023/024 cleanup; T-025/026/027 scheduler + pair-discovery refactor (ADR-008/009).

---

## Backlog

### T-010 — [feature] Metrics and Observability for Discovery
- **Status:** ⚪ 0%
- **Scope:** Prometheus counters/gauges for pair discovery and pair strategy.
- **Dependencies:** T-001 ✅, T-002 ✅

---

## T-045 — [feature] Risk-manager closes invalidate basket/pair (ADR-018 D7) (2026-07-03)
- **Status:** ✅ 100% code-complete on `feature/t-045-risk-close-invalidates-basket`.
- **Owner:** Dev
- **Branch:** `feature/t-045-risk-close-invalidates-basket` (cut from `main` at `main`).
- **Scope:** When the Risk Manager closes a position because the stop-loss (`STOP_LOSS_HIT`) or max-holding-period (`HOLDING_PERIOD_EXCEEDED`) was breached, the strategy should treat the underlying statistical relationship as broken and soft-expire the corresponding basket/pair. This prevents immediate re-entry into a spread that has just failed its mean-reversion edge. The trailing-stop (`TRAILING_STOP_HIT`) and take-profit (`TAKE_PROFIT_HIT`) exits, plus the strategy's own mean-reversion exits, do **not** invalidate the basket/pair.

  **Implementation:** `BasketStrategy.on_position_closed` and `PairsStrategy.on_position_closed` read `position.metadata.get("triggered_by")` and `position.metadata.get("reason")`. If `triggered_by == "risk_manager"` and `reason` is in `{"STOP_LOSS_HIT", "HOLDING_PERIOD_EXCEEDED"}`, the strategy soft-expires the basket/pair via the existing `basket_manager.expire_basket` / `pair_manager.expire_pair` methods (`expires_at = now()`). The existing `cleanup()` pass then hard-deletes the row once the last position is gone. For pairs, `PairManager.find_pair_for_position` was added to map a closed position back to its tracked pair using the position's leg symbols.

  **Files touched:** `src/strategies/basket_strategy.py`, `src/strategies/pair_strategy.py`, `src/strategies/pair_manager.py`, `tests/unit/test_basket_strategy.py`, `tests/unit/test_pair_strategy.py`, `tests/unit/test_pair_manager.py`, `docs/adrs/adr-018-spread-based-stop-loss.md` (new D7 + status `Accepted`), `docs/HANDOFF.md`, `docs/TRACKER.md`.

  **Sub-tasks (each ≤1 day per methodology §2/§3):**
  - **T-045a (S1) — Decision captured in ADR-018 D7.** Add decision D7 to `docs/adrs/adr-018-spread-based-stop-loss.md`: risk-manager `STOP_LOSS_HIT` / `HOLDING_PERIOD_EXCEEDED` soft-expire the basket/pair; `TRAILING_STOP_HIT`, `TAKE_PROFIT_HIT`, and strategy-initiated closes do not. Mark ADR-018 status `Accepted`. Update compliance/references section with new files and tests. **No code changes in T-045a.**
  - **T-045b (S2) — Basket strategy invalidation.** `src/strategies/basket_strategy.py::on_position_closed`: inspect `position.metadata` for `triggered_by="risk_manager"` and `reason` in `{"STOP_LOSS_HIT", "HOLDING_PERIOD_EXCEEDED"}`; call `self.basket_manager.expire_basket(tuple(position.metadata["basket_assets"]))` when matched; then run `cleanup()` + `_sync_symbol_callbacks()`.
  - **T-045c (S3) — Pair strategy invalidation.** `src/strategies/pair_manager.py`: add `find_pair_for_position(position)` helper. `src/strategies/pair_strategy.py::on_position_closed`: same risk-manager close-reason check; use `pair_manager.find_pair_for_position` to map the position to its tracked pair; call `pair_manager.expire_pair(pair)`; then `cleanup()` + `_sync_symbol_callbacks()`.
  - **T-045d (S4) — Tests + pre-flight + HANDOFF.** New test cases in `tests/unit/test_basket_strategy.py`: expire on `STOP_LOSS_HIT` / `HOLDING_PERIOD_EXCEEDED`; keep on `TRAILING_STOP_HIT` / `TAKE_PROFIT_HIT` / `MEAN_REVERSION`; keep when `basket_assets` missing. New test cases in `tests/unit/test_pair_strategy.py` for the same reasons plus untracked pair. New test cases in `tests/unit/test_pair_manager.py` for `find_pair_for_position`. Pre-flight greps: `rg "expire_basket\(" src/strategies/basket_strategy.py` and `rg "expire_pair\(" src/strategies/pair_strategy.py` → used only in `on_position_closed` for the risk-manager reason check. `make test-unit` green; `make type-check` 0 new error types in touched files; `make lint` 0 new F/W in touched files. HANDOFF refreshed per methodology §4.

- **Acceptance criteria:**
  - [x] ADR-018 amended with D7 decision; status updated to `Accepted`; references/compliance list updated.
  - [x] `BasketStrategy.on_position_closed` soft-expires the basket on `STOP_LOSS_HIT` and `HOLDING_PERIOD_EXCEEDED`, and does not expire on other close reasons.
  - [x] `PairsStrategy.on_position_closed` soft-expires the tracked pair on `STOP_LOSS_HIT` and `HOLDING_PERIOD_EXCEEDED`, and does not expire on other close reasons.
  - [x] `PairManager.find_pair_for_position` maps a `Position` to its tracked pair by leg symbols; returns `None` when untracked.
  - [x] No new DB migration, no new streams, no new columns — uses existing `expire_basket` / `expire_pair` soft-delete paths (`expires_at = now()`).
  - [x] `make test-unit` green (1020/1020 pass; +14 new tests across basket/pair strategy + pair manager).
  - [x] `make type-check` 0 new error types in touched files (62 total errors, all pre-existing).
  - [x] `make lint` 0 new F/W in touched files.
  - [x] HANDOFF refreshed per methodology §4.
- **Design:** [ADR-018 § D7](docs/adrs/adr-018-spread-based-stop-loss.md).
- **Dependencies:** builds on T-044 (spread-based stop-loss; ADR-018 D1-D6) and T-040 (basket strategy). Independent of T-039 (dry-run) and T-043 (multi-instance baskets).
- **Notes:** The close-reason check is intentionally gated on `triggered_by == "risk_manager"` so that manual closes and the strategy's own exits cannot accidentally invalidate a basket/pair. A trailing-stop exit is a profit-protection event, not a breakdown, so the basket/pair stays active. The expiry is a soft-delete, so the next discovery cycle can re-discover the basket/pair if it cointegrates again.

---

## Task Numbering

**Current highest number:** T-045
**Next task:** T-046

---

## Changelog

| Date | Version | Changes | Author |
|------|---------|---------|--------|
| 2026-07-02 | 1.51 | **T-045 filed** — multi-exchange IBKR backend ([ADR-019](docs/adrs/adr-19-multi-exchange-engine.md)). T-045a ✅ ADR-019 written (5-phase plan; one-image-N-env-files via startup-only `EXCHANGE=binance\|ibkr`; `BaseExchangeClient`/`MarketDataFeed` abstraction Phase 1; `IBKRClient`/`IBKRMarketDataFeed`/`IBKRExecutionEngine` Phase 2; pulled IB-Gateway sidecars + dedicated per-mode DB/Redis Phase 3; dry-run stub factored out Phase 4). IBKR futures v1, basket-only (`PairDiscoveryJob` gated off by strategy absence); auto-discovery of cointegrated baskets works unchanged via the client abstraction. Dry-run reuses ADR-015. **Tracker shrunk:** done tasks (T-040/T-043/T-044 + cancelled T-041/T-042) collapsed to compact tables; verbose sub-task narratives removed (full detail in ADRs + git history). | Dev |
| 2026-06-26 | 1.50 | T-044 ✅ 100% code-complete (`feature/spread-based-stop-loss`, `99ce8e5`): ADR-018 + risk manager per-position thresholds + Pairs/BasketStrategy SL/max-holding stamping; 960/960 unit (+17). | Dev |
| 2026-06-25 | 1.48 | T-043 filed (multi-instance BasketStrategy, ADR-017). T-040 code-complete (BasketStrategy rewrite, ADR-016). | Dev |
| 2026-06-22 | 1.44 | Shrunk tracker: T-033…T-038 archived to "Done — Merged" table; HANDOFF to canonical schema. | Dev |
| 2026-06-20 | 1.42 | T-037 ✅ code-complete (PairManager composition + lifecycle refactor). | Dev |
| 2026-06-20 | 1.37 | T-034 ✅ 100% (one image, two env files, ADR-012). | Dev |

> Earlier changelog entries (v1.18–1.43, 2026-06-13 → 2026-06-22) are in git history.

---

## Relationship to Other Documents

- **SCOPE.md** — Tasks align with project goals and SLOs.
- **DESIGN.md** — Tasks reference design sections for technical context.
- **HANDOFF.md** — Active tasks appear in handoff `## Active Task(s)`.
