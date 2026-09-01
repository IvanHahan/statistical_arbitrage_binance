# ADR-024: IBKR Market Scanner universe + agent quant screener

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-09-01 |
| **Author** | Ivan Hahanov |
| **Supersedes** | ADR-022 IBKR explicit-root / `FUTURES_ROOTS` universe default |
| **Superseded by** | — |

---

## Context

IBKR basket and agent strategies used a hardcoded 11-root map (`FUTURES_ROOTS`)
for universe construction. That contradicts ADR-022 (large liquid pool → sample →
Johansen) and operator intent: **no fixed symbol lists** in production paths.

IBKR exposes a **Market Scanner** API (`reqScannerSubscription` /
`reqScannerData`) via TWS/Gateway. `ib_async` wraps this as
`reqScannerDataAsync`.

---

## Decision

### D1 — Basket: `universe: scanner_liquid`

1. IBKR Market Scanner → contract hits
2. Dedupe to futures **roots** (one row per product, e.g. ES not ESZ5)
3. Register `(exchange, currency)` from scan metadata
4. Book-ticker liquidity re-rank → `liquid_pool_size`
5. Existing ADR-022 sampler → Johansen

Empty scanner → log error, skip discovery (no silent `FUTURES_ROOTS` fallback).

### D2 — Agent: `quant_style: anomaly`

Same scanner roots as candidates (not basket's liquidity pool). Per root,
cheap OHLCV features:

- Volume z-score vs trailing history
- Gap % and ATR expansion
- Momentum (return, RSI extremity, range breakout)

Composite percentile score → top `quant_pool_size` → existing agent sampling
→ optional LLM rank → TradingAgents.

Event proximity (earnings) skipped for futures v1. Optional news spike off
by default.

### D3 — Shared scanner module

`src/infra/exchange/ibkr_scanner.py` + `IBKRClient.scan_futures_roots()`.
In-memory TTL cache per scan profile. Optional dev fallback
`IBKR_SCANNER_FALLBACK=catalog` reads [`config/ibkr_futures_catalog.yaml`](../config/ibkr_futures_catalog.yaml)
only when scanner fails.

### D4 — Contract map from scan

`register_root_from_scan()` populates runtime exchange/currency map.
Static `_DEFAULT_FUTURES_MAP` is test/bootstrap fallback only, not universe SSOT.

---

## Non-goals (v1)

- IBKR equities scanner (T-051)
- Macro economic calendar for agent event signal
- Redis-backed scanner cache
