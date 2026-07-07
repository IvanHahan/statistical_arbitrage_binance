# ADR-019: Multi-exchange support — IBKR (Interactive Brokers) backend

| Field | Value |
|---|---|
| **Status** | Proposed |
| **Date** | 2026-07-02 |
| **Author** | Ivan Hahanov |
| **Supersedes** | — (extends ADR-012 to the *exchange* axis; supersedes the "Single exchange (Binance)" limitation recorded in `docs/design.md` §14, which was never an ADR — this is
 the first multi-exchange ADR). |
| **Superseded by** | — |

---

## Context

The project today runs on a **single exchange (Binance Futures)**. Every
exchange-touching consumer (`Runner`, `ExchangeExecutionEngine`,
`PortfolioManager`, `PositionReconcilerJob`, `MarketDataCollector`,
`BasketDiscoveryJob`/`BasketDiscoveryEngine`, `pair_discovery`) is
hard-coupled to the concrete `BinanceClient` (`src/infra/exchange/binance_client.py`)
and to the Binance-shaped `BinanceWebSocketClient`. There is **no abstract
exchange interface** — `BinanceClient` is imported directly by name in every
consumer. `docs/design.md` §14 records this explicitly as a limitation:
*"Single exchange (Binance) — multi-exchange support would require adapter
pattern"*, and lists *"Multi-exchange support (abstracted exchange interface)"*
under Future Enhancements. This ADR is the record for that enhancement.

The operator wants to extend the bot to trade **stocks / futures on IBKR
(Interactive Brokers)**, reusing the existing harness (the Runner, the event
bus, the strategies, the dry-run model, the docker topology) and adding an
**IBKR exchange client** alongside the Binance one. The confirmed
requirements (2026-07-02 design conversation) are:

1. **One image, multiple containers.** The single `trading-engine` image
(per ADR-012) is reused unchanged. A new **startup-only** `EXCHANGE` env
var (`binance | ibkr`) selects which backend a given container runs —
the same "one image, N env files" model ADR-012 uses for `MODE`,
generalised from the *mode* axis to the *exchange × mode* axis. **No
per-exchange Dockerfile, no per-exchange image.**
2. **IBKR futures** (v1). The IBKR backend trades **futures**, not spot
stocks, because the project's primary model is the **basket strategy**
(`BasketStrategy`, ADR-016 / ADR-017), which goes both long and short.
Spot stocks cannot be shorted without locate/borrow; futures are
natively long/short and are the cleanest fit for the existing basket
engine. (IBKR's continuous-contract / `ContFuture` handle is the
mechanism; the front-month vs continuous nuance is the main design risk
and is isolated inside `IBKRClient`.)
3. **Auto-discovery of cointegrated baskets** must work on IBKR. This is
the operator's headline use case. The existing `BasketDiscoveryJob`
(Johansen cointegration, ADR-016) is exchange-agnostic *via the client
abstraction* — it only calls `fetch_ohlcv` + volume ranking. So once
the abstraction is in place, IBKR basket discovery needs **no job or
strategy code change**.
4. **Basket-only on IBKR.** The pair strategy (`PairsStrategy` /
`PairDiscoveryJob`) is out of scope for the IBKR backend. It is gated
off cleanly (by absence from the IBKR YAML `strategies:` map), not by
hard-coding `EXCHANGE == "ibkr"`. The basket strategy is the focus.
5. **IB Gateway is a separate process** and ships as a third-party Docker
image. We **pull** a maintained community image
(`ghcr.io/gnz-ftw/ib-gateway-docker:stable`) as a sidecar — one gateway
per mode (an IB Gateway accepts a single API client session).
6. **Dry-run must be supported.** ADR-015's global `EXECUTION__DRY_RUN`
already composes with any client; the IBKR backend reuses it unchanged
— set `EXECUTION__DRY_RUN=true` in the IBKR env file to get "live market
data (gateway connected), no orders, in-memory positions only".

IBKR **does** provide a paper-trading account — every IBKR account ships
with a mirror **paper account** that shares the live account's market-data
subscriptions. So the IBKR backend has the same testnet/live shape as
Binance: one image, two env files (`.env.ibkr-testnet` / `.env.ibkr-live`),
where `MODE=testnet` means "connect the gateway to the paper account" and
`MODE=live` means "connect to the real account".

The decisive force: the codebase is monolithic in its exchange coupling
(no abstraction, direct imports), so the prerequisite for *any* second
backend is introducing the abstraction — and doing it as a **pure refactor**
that leaves the Binance path byte-identical in behaviour. That refactor is
Phase 1; the IBKR client itself is Phase 2. This keeps the change auditable
and keeps the Binance regression surface at zero.

---

## Decision

The work is structured as **five sequential phases** (0–4). Phase 0 is the
ADR + the `EXCHANGE` config axis (the prerequisite); Phase 1 is a
no-behaviour-change abstraction refactor; Phases 2–4 build the IBKR
backend, the docker topology, and the dry-run/integration/docs. Each phase
is independently shippable and reviewable (one PR per phase, or per
sub-task). The phases are binding: a later phase may not pull work from an
earlier one forward, and the abstraction (Phase 1) must land before any
IBKR code (Phase 2) touches the consumers.

### Phase 0 — ADR + config axis (prerequisite)

**0.1** This ADR (`docs/adrs/adr-019-multi-exchange-ibkr.md`) is written.
It supersedes the "Single exchange (Binance)" line in `docs/design.md`
§14 and records the phase plan as the binding implementation contract.

**0.2** `EXCHANGE` becomes a first-class startup-only field, mirroring
`MODE` (ADR-011 § D2 / ADR-012):

```python
# src/utils/config.py — Settings
exchange: Literal["binance", "ibkr"] = Field(
default="binance",
description="Active exchange backend; see ADR-019. Startup-only.",
)
```

A `_unify_exchange` model validator mirrors the existing
`_unify_binance_mode` validator: the top-level `EXCHANGE` env var is the
single source of truth. A new `IBKRClientConfig` (pydantic-settings,
prefix `IBKR_`) is added to `Settings` (`settings.ibkr`) carrying
`host` / `port` / `client_id` / `account` / `password` (bound from
`IBKR_GATEWAY_HOST` etc.). `EXCHANGE=ibkr` selects it at construction;
`EXCHANGE=binance` leaves the existing `settings.binance` path untouched.

`EXCHANGE` is **startup-only and immutable at runtime** — same invariant
as `MODE` (ADR-011/012) and `dry_run` (ADR-015). No `Runner.switch_exchange`
dispatcher, no Telegram toggle, no runtime mutation path. The operator
changes the backend by editing the env file and restarting the container.
A static-guard test `tests/unit/test_no_runtime_exchange_switch.py`
(mirrors `tests/unit/test_runner_no_switch_mode.py` +
`tests/unit/test_runner_no_runtime_dry_run.py`) pins the invariant:
zero matches for `Runner.switch_exchange`, `set_exchange(`, or any
`self.exchange =` assignment outside `Settings`.

**0.3** `AGENTS.md` gains a new anti-pattern rule (see § Compliance).

### Phase 1 — Abstraction refactor (no behaviour change; Binance path untouched)

The goal of Phase 1 is to make every exchange-touching consumer depend on
a **contract**, not on `BinanceClient` by name. `BinanceClient` then
becomes *one implementation* of that contract. No Binance behaviour
changes; the green test baseline must hold at the end of Phase 1.

**1.1 — `BaseExchangeClient` Protocol.** New
`src/infra/exchange/base.py`. Defines the common surface every consumer
currently calls on `BinanceClient`:

`account_info`, `fetch_ticker`, `fetch_order_book`, `fetch_ohlcv`,
`place_order`, `cancel_order`, `fetch_order`, `get_symbol_info`,
`get_position_info`, `fetch_book_ticker`, `fetch_book_tickers`,
`fetch_all_tickers`, `get_exchange_info`, `test_connection`, `close`,
`get_status`.

Futures-only methods (`set_leverage`, `set_margin_type`,
`get_funding_rate`) move to a `FuturesExchangeClient(BaseExchangeClient)`
mixin that `BinanceClient` adopts. `IBKRClient` does **not** adopt it
(IBKR futures have no leverage/margin-setting API — margin is account-level
config in TWS/portal, not per-order). Re-export `BaseExchangeClient` and
`FuturesExchangeClient` from `src/infra/exchange/__init__.py`.

**1.2 — `MarketDataFeed` Protocol.** New `src/market_collector/feed.py`.
Defines `watch_ticker(symbols, callback)` → emits **normalised
`(symbol, TickData)`** pairs, plus `close()`. The Binance WS client is
refactored to satisfy this contract: the Binance `bookTicker` JSON parsing
currently living in `MarketDataCollector._parse_ticker` moves *into* the
Binance client/feed, so the collector receives `TickData` directly and
stops knowing about Binance payload shapes. This is the one structural
move in Phase 1 — it is necessary because `IBKRMarketDataFeed` will emit
`reqMktData` callbacks that have no Binance-shaped payload to parse.

**1.3 — Retype consumers against the abstractions.** Touch only types, not
logic: `execution/exchange.py` + `execution/__init__.py`
(`client: BaseExchangeClient`), `portfolio_manager.py`,
`position_reconciler/job.py`, `market_collector/collector.py`,
`basket_discovery/job.py` + `basket_discovery/engine.py`, `runner.py`.
The runtime behaviour of the Binance path is identical.

**1.4 — Gate `PairDiscoveryJob` off cleanly.** The runner currently
constructs `PairDiscoveryJob` unconditionally. Phase 1 gates it on
`"pairs_strategy" in config.strategies` — a strategy-presence check, **not**
an exchange check. The IBKR YAML simply omits `pairs_strategy` from its
`strategies:` map, so the pair job is never built on the IBKR path.
(Basket discovery already keys generically off `config.strategies` via
`isinstance(strategy, BasketStrategy)`, so it needs no change.)

**1.5 — Green baseline.** `make lint && make type-check && make test-unit`
must pass with the Binance path unchanged. This is the gate that proves
the abstraction is behaviour-preserving before any IBKR code is added.

### Phase 2 — IBKR client, feed, execution engine

**2.1 — Dependency.** `ib-async` (the maintained fork of `ib_insync`,
async-native, plays well with the single asyncio event loop — no thread
pool on the hot path) is added to `requirements.txt`. The single
`Dockerfile` already does `pip install -r requirements.txt`, so the image
rebuild is the only change. (Optional: the official `ibapi` wheel as a
fallback; `ib-async` is the primary client.)

**2.2 — `IBKRClient(BaseExchangeClient)`.** New
`src/infra/exchange/ibkr_client.py`. Uses `ib_async.Ib`, connected to the
gateway at `config.host`:`config.port` with `config.client_id`. Implements
the full `BaseExchangeClient` surface:

- **symbol → `Contract` mapping** (the main design risk, isolated here).
`ContFuture` (continuous) for **discovery** (so a basket's OHLCV history
is seamless across rolls); the **front-month** `Future` for **execution**
(so the order targets a real, tradeable contract). The mapping reads
per-symbol exchange/currency overrides from `IBKRClientConfig` (default
`SMART` / `USD`). The continuous-vs-front-month split is documented in
this ADR's Consequences and never leaks outside the client.
- `reqHistoricalData` → `fetch_ohlcv` (maps to the existing `Candlestick`
domain model).
- `reqMktData` / `reqTickers` → `fetch_book_ticker` / `fetch_book_tickers`
/ `fetch_all_tickers` (volume ranking for basket universe resolution).
- `placeOrder` → `place_order`. IBKR returns the fill + commission
directly in the order's `fill` events, so there is **no**
`recover_avg_price` equivalent (that was a Binance-testnet-specific
avgPrice=0 quirk).
- `reqOpenOrders` / `reqAllOpenOrders` → order lifecycle (`fetch_order`,
`cancel_order`).
- `accountSummary` / `positions` → `account_info` / `get_position_info`
(mapped to `AccountInfo` / `PositionInfo` domain models; the model
fields IBKR cannot populate default sensibly, e.g. `leverage` = 1 for
futures unless the account is configured otherwise).
- `_validate_config` **rejects** `leverage_ratio` / `margin_mode` (IBKR
has no per-order leverage/margin API; margin is configured at the
account level).

**2.3 — `IBKRMarketDataFeed(MarketDataFeed)`.** New
`src/market_collector/ibkr_feed.py`. Streams market data via `reqMktData`
callbacks (bid/ask/last) → normalised `TickData`, published on the same
`market_data:all` stream the basket strategy already consumes. The
strategy sees IBKR ticks exactly as it sees Binance ticks — no strategy
code change.

**2.4 — `IBKRExecutionEngine(BaseExecutionEngine)`.** New
`src/execution/ibkr.py`. Implements `_execute_leg` / `_rollback`. Reuses
the factored-out dry-run stub (see 4.1). Its `_validate_config` mirrors
the client's: `leverage_ratio` / `margin_mode` are forbidden. The shared
atomic multi-leg `execute()` (open-all-or-rollback) on `BaseExecutionEngine`
is reused unchanged.

**2.5 — Runner dispatch.** `_build_core_resources` + `_setup` branch on
`config.exchange`: `ibkr` → `IBKRClient` + `IBKRMarketDataFeed` +
`IBKRExecutionEngine`; `binance` → unchanged (BinanceClient +
BinanceWebSocketClient + ExchangeExecutionEngine). The
`create_execution_engine` factory gains an exchange/engine-type switch.

**2.6 — Unit tests** (mocked `ib_async`): client surface, feed
normalisation, the continuous-vs-front-month contract mapper, the
execution engine's real + dry-run paths. Coverage ≥85% on new
infra/strategy code (per `docs/scope.md` SLO).

### Phase 3 — Docker compose, env templates, Makefile (single image)

**3.1 — No new Dockerfile.** The single existing `Dockerfile` is
rebuilt after `requirements.txt` gains `ib-async`. A static-guard test
asserts no `Dockerfile.*` per-exchange variants are (re)introduced —
the per-exchange image is forbidden by the same shape of invariant that
forbids per-mode Dockerfiles under ADR-012.

**3.2 — Compose services.** Extend `docker-compose.yml` with IBKR
services, **all using the same `trading-engine` image**, under
`profiles: [ibkr]` so `make docker-up` (Binance testnet, the safe local
default) is untouched:

- `ib-gateway-testnet` (host `4001:4002`) + `ib-gateway-live`
(`4003:4002`) — pulled `ghcr.io/gnz-ftw/ib-gateway-docker:stable`,
`TRADING_MODE=paper|live`, `IB_ACCOUNT` / `IB_PASSWORD` from the env
file.
- Dedicated infra per mode: `timescaledb-ibkr-testnet` /
`-ibkr-live`, `redis-ibkr-testnet` / `-ibkr-live`,
`migration-ibkr-testnet` / `-ibkr-live` (one-shot, per ADR-012 D5).
**Dedicated** because IBKR positions are a different instrument universe
than crypto futures; a shared DB would make the Binance reconciler flag
IBKR futures as `ORPHAN_ON_EXCHANGE` and vice-versa. The two position
books never interleave.
- `app-ibkr-testnet` (host port `8002`) + `app-ibkr-live` (`8003`),
each `depends_on` its gateway (healthy) + its DB + Redis + migration,
`env_file: .env.ibkr-testnet` / `.env.ibkr-live`.

**3.3 — Env templates.** New `.env.ibkr-testnet.template` /
`.env.ibkr-live.template`: `EXCHANGE=ibkr`, `MODE=testnet|live`, IBKR
creds, `IBKR_GATEWAY_HOST=ib-gateway-testnet|live` + port +
`IBKR_CLIENT_ID`, dedicated `DATABASE_HOST` / `REDIS_HOST`, a separate
Telegram bot, `EXECUTION__DRY_RUN=false`. Existing `.env.testnet.template`
/ `.env.live.template` gain `EXCHANGE=binance` (so the Binance identity is
explicit, not implicit).

**3.4 — Makefile.** `docker-up-ibkr-testnet`, `docker-up-ibkr-live`,
`docker-up-ibkr-both`, `db-migrate-ibkr-testnet` /
`-ibkr-live`, `dev-start-ibkr-*`, plus a help-block update. Mirrored in
`docker-compose.prod.yml`.

**3.5 — IBKR strategy YAML.** `config/simulation_ibkr.yaml` (or a
per-strategy YAML) defines only `basket_strategy_<k>` instances + per-name
`basket_discoveries` (the IBKR futures universe — a configurable contract
list, e.g. index/energy/metals futures). `pairs_strategy` is omitted,
which is what gates the pair job off (Phase 1.4).

### Phase 4 — Dry-run wiring, integration, docs

**4.1 — Factor out the dry-run stub.** `_execute_leg_dry_run` + the
startup `DRY-RUN MODE IS ACTIVE` banner move from `ExchangeExecutionEngine`
into `BaseExecutionEngine` (or a `DryRunMixin`). The stub already depends
only on `self.client.fetch_book_ticker(...)`, which `IBKRClient`
implements — so the IBKR engine inherits dry-run for free. Verified:
`EXECUTION__DRY_RUN=true` in `.env.ibkr-*` → live data (gateway connected),
no orders placed, positions held in-memory only, `dry_run_simulated_orders`
counter increments. ADR-015's "live data, no orders" mode now works
identically on both backends.

**4.2 — Static-guard tests.** `tests/unit/test_no_runtime_exchange_switch.py`
(Phase 0.2) + the no-per-exchange-Dockerfile assertion (Phase 3.1). These
mirror the existing `test_runner_no_switch_mode.py` /
`test_runner_no_runtime_dry_run.py` shape.

**4.3 — Integration test** (gated by `integration` + `ibkr` markers;
requires a running gateway) for the IBKR order lifecycle + basket
discovery + the reconciler against IBKR positions.

**4.4 — Docs.** Update `docs/design.md` §11 (file tree — new
`ibkr_client.py` / `ibkr_feed.py` / `execution/ibkr.py` /
`exchange/base.py` / `market_collector/feed.py`) and §14 (multi-exchange
now realised, not a future enhancement). Update `docs/scope.md` (IBKR
futures basket scope). Add task T-045 a–h to `docs/tracker.md` (one
sub-task per phase step). Update `docs/handoff.md` per methodology §4.

---

## Consequences

**Pros**

- **Second backend with a reused harness.** The Runner, the event bus
(Redis Streams), the basket strategy, the basket discovery engine, the
position manager, the risk manager, the reconciler, the Telegram bot,
the dry-run model, and the docker topology are all reused unchanged.
The only new code is the IBKR client + feed + execution engine + the
abstraction the Binance client now satisfies.
- **Abstraction pays down the §14 limitation honestly.** The
"single-exchange coupling" tech debt recorded in `design.md` §14 is
repaid by a behaviour-preserving refactor (Phase 1), with the Binance
path as the regression anchor.
- **Same deploy model operators already know.** `EXCHANGE` is a sibling
of `MODE` in the one-image-N-env-files model (ADR-012 generalised).
The operator edits one env file per (exchange, mode) container and
restarts. No new runtime switch, no new image.
- **Basket discovery is free.** `BasketDiscoveryJob` is exchange-agnostic
via the client abstraction, so IBKR cointegrated-basket auto-discovery
needs no job/strategy change — only an IBKR client that implements
`fetch_ohlcv` + volume ranking.
- **Dry-run is free.** ADR-015's global `EXECUTION__DRY_RUN` composes with
any client; the factored-out stub works on IBKR unchanged.

**Cons / risks**

- **Continuous-vs-front-month futures** is the main design risk. A basket
discovered on continuous-contract history must be executed on a real,
front-month contract; a roll can shift the spread. Mitigation: the
mapping is isolated in `IBKRClient`, discovery uses `ContFuture`, and
the basket strategy's z-score re-computes on live ticks (so a roll
drift shows up as a z-score move the strategy already reacts to). The
precise roll policy (roll on volume drop vs. first-notice) is a
`BasketStrategyConfig` / `IBKRClientConfig` knob, decided at
Phase 2 implementation time and documented there.
- **IB Gateway session limits.** A gateway accepts one API client session;
the `app-ibkr-testnet` and `app-ibkr-live` containers each get their own
gateway sidecar. No sharing, no contention.
- **Larger image.** `ib-async` (+ optional `ibapi`) is bundled into the
single image even on Binance containers. Accepted cost (the operator
explicitly chose one image over a per-exchange image); the extra
footprint is small and the simplicity wins.
- **Phase 1 churn.** The abstraction refactor touches every
exchange-touching consumer's types. The mitigation is the Phase 1.5
green-baseline gate: the Binance path must be behaviour-identical
before any IBKR code lands.
- **Dedicated per-mode DB/Redis for IBKR** adds 4 more infra services.
Accepted: instrument-universe isolation prevents reconciler
false-positives, and mirrors the existing per-mode two-stack topology
(ADR-006 § D1).

---

## Alternatives considered

- **A per-exchange image / `Dockerfile.ibkr`.** Rejected by the operator
(2026-07-02): the image must be the same — multiple containers of the
one `trading-engine` image, configured differently via the `EXCHANGE`
env var. A per-exchange image would re-introduce the per-mode-image
complexity ADR-012 retired.
- **Spot stocks on IBKR.** Rejected: the basket strategy goes long and
short; shorting spot stocks requires locate/borrow and is operationally
heavier. Futures are natively long/short and fit the existing basket
engine directly.
- **Pair strategy on IBKR.** Out of scope per the operator: focus on the
basket strategy. The pair job is gated off cleanly by strategy absence
in the IBKR YAML, not by an exchange hard-code.
- **A shared DB/Redis across Binance + IBKR** (with an `exchange` column
everywhere). Rejected: far larger refactor (every CRUD, every
position/basket row, the reconciler's per-symbol netting) for no real
benefit, and it would make each backend's reconciler see the other's
positions as orphans. Dedicated per-mode stacks keep the books isolated.
- **Runtime `EXCHANGE` switch (a `Runner.switch_exchange` dispatcher +
Telegram toggle).** Rejected, mirroring ADR-011 § D2 / ADR-012: same
no-runtime-switch invariant as `MODE` and `dry_run`. Startup-only,
env-var-bound, container-restart to change.
- **`MODE` overloaded to encode the exchange** (e.g. `MODE=ibkr-testnet`).
Rejected: conflates two orthogonal axes (which exchange vs. which
account mode) and breaks ADR-012's `MODE` contract. `EXCHANGE` and
`MODE` are independent startup-only fields.

---

## Compliance

- **ADR-012 (one image, two env files)** is **extended**, not superseded:
the one-image-N-env-files model generalises from the `MODE` axis to the
`exchange × mode` axis. The per-mode env-file identity, the single
`Dockerfile`, and the no-runtime-switch invariant are all preserved.
- **ADR-015 (dry-run)** is **reused unchanged**: `EXECUTION__DRY_RUN` is
global and client-agnostic; the factored-out stub works on IBKR. No
per-backend dry-run path.
- **ADR-016 / ADR-017 (basket strategy / multi-instance)** are
**preserved**: the basket strategy and `BasketDiscoveryJob` are
exchange-agnostic via the client abstraction; the per-name discovery
config + multi-instance contract are untouched.
- **ADR-008 (unified scheduler) / ADR-009 (discovery decoupling)** are
preserved: no new scheduled work; `BasketDiscoveryJob` stays read-only
and strategy-decoupled.
- **ADR-006 (two-stack topology)** is preserved and extended: each
IBKR mode gets its own dedicated DB + Redis stack (instrument-universe
isolation), mirroring the per-mode two-stack topology.
- **AGENTS.md anti-pattern block** gains a new rule (Phase 0.3):
> Re-introducing a per-exchange image / `Dockerfile.ibkr`, a runtime
> `EXCHANGE` switch (`Runner.switch_exchange`, a `set_exchange` setter,
> a Telegram `/exchange` toggle), or any `self.exchange =` assignment
> outside `Settings` is forbidden. The one-image-N-env-files model is
> binding under ADR-019: `EXCHANGE=binance|ibkr` is a sibling of `MODE`,
> startup-only, env-var-bound. The static-guard test
> `tests/unit/test_no_runtime_exchange_switch.py` pins the invariant.
> Re-introducing the runtime exchange switch, a per-exchange Dockerfile,
> or a per-exchange image requires a new ADR that supersedes ADR-019.
- **Methodology §7 (ADR immutability):** this ADR is `Proposed` until the
phase plan is executed and the DoD (methodology §6) is met; it flips to
`Accepted` on merge of Phase 4. The phase plan above is the binding
contract; a phase's scope may not be silently widened without a
superseding ADR.

---

## References

- `docs/adrs/adr-012-one-image-two-env-files.md` — extended by this ADR
to the exchange axis.
- `docs/adrs/adr-015-dry-run.md` — reused unchanged (`EXECUTION__DRY_RUN`
is client-agnostic).
- `docs/adrs/adr-016-basket-strategy-johansen.md` /
`adr-017-multi-instance-basket-strategy.md` — the basket strategy the
IBKR backend targets; preserved unchanged.
- `docs/adrs/adr-006-two-stack-testnet-live.md` — the per-mode two-stack
topology, extended with dedicated IBKR stacks.
- `docs/design.md` §14 — the "Single exchange (Binance)" limitation this
ADR supersedes.
- `src/infra/exchange/binance_client.py` — the concrete client the new
`BaseExchangeClient` contract is derived from.
- `src/market_collector/collector.py` — the Binance-specific `_parse_ticker`
that Phase 1.2 relocates into the Binance feed.
- `src/execution/exchange.py` — `_execute_leg_dry_run` that Phase 4.1
factors into the base engine.
- `ghcr.io/gnz-ftw/ib-gateway-docker` — the pulled IB Gateway sidecar
image (one per mode).
