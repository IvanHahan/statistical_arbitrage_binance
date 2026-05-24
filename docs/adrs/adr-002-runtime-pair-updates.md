# ADR-002: Runtime Pair Updates

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-05-24 |
| **Author** | Ivan Hahanov |

---

## Context

`PairsStrategy` initializes its price trackers and consumer callbacks based on `config.pairs` at startup time. The set of pairs is treated as immutable for the lifetime of the strategy instance. However, the pair discovery pipeline (ADR-001) is designed to run asynchronously -- triggered manually via Telegram bot or on a schedule -- and may produce new candidate pairs while the strategy is actively trading. Requiring a full system restart to adopt newly discovered pairs would disrupt open positions, reset price history, and create unacceptable operational friction. We need a mechanism to update the strategy's pair list at runtime without restarting the strategy or the runner.

## Decision

We will mutate the strategy's pair-related state **in-place** via an `update_pairs(new_pairs)` method rather than restart the strategy or the runner.

The `update_pairs()` method performs the following operations atomically (under the strategy's internal lock):

1. **Compute delta** -- Identify added pairs (new symbols) and removed pairs (symbols no longer in the active set).
2. **Update price trackers** -- Add `PriceTracker` instances for new symbols; retain existing trackers so their rolling history is preserved.
3. **Register new consumer callbacks** -- For each new symbol stream, register a callback with the `RedisStreamConsumer` to feed price updates into the corresponding tracker.
4. **Ensure consumer groups** -- For `RedisStreamConsumer` using consumer groups, call `ensure_consumer_group(stream_key)` for each new stream so the group exists before the consumer starts reading.
5. **Clean up removed pairs** -- Remove trackers and callbacks for pairs that are no longer active. Open positions for removed pairs continue to be managed until natural exit.
6. **Apply expiry timestamps** -- Each newly added pair is stamped with an expiry time of `now + lookback_hours * expiry_factor` (default `expiry_factor = 0.5`).

## Alternatives Considered

| Approach | Why Not Chosen |
|---|---|
| **Restart the entire strategy** | Clean slate, but loses all price tracker history (rolling windows, z-score state), disrupts active position management, and forces re-initialization of all callbacks. Unacceptable for a live trading system. |
| **Restart the runner** | Overkill. Affects all strategies managed by the runner, not just the one receiving new pairs. Would interrupt unrelated trading logic. |
| **Create a new strategy instance** | Same issues as restart: price history is lost, open positions are orphaned (or require complex handoff logic), and consumer callbacks must be re-registered from scratch. |
| **In-place mutation** | **Chosen.** Preserves price history for existing symbols, keeps open positions under management, and minimizes disruption. New symbols are integrated dynamically. |

## Rationale

- **Price history must survive.** The z-score and half-life calculations depend on rolling windows of price data. Losing this history would force a cooldown period before the strategy can generate valid signals for existing pairs.
- **Open positions must not be orphaned.** A pair removal should not force an immediate exit of active positions; the strategy's existing position management logic continues to monitor and exit them normally.
- **Consumer callback registration is dynamic.** The `RedisStreamConsumer` supports adding and removing stream subscriptions at runtime. New streams are integrated without affecting existing subscriptions.
- **The tradeoff is bounded.** The only disruption is a brief WebSocket reconnect in `MarketDataCollector` when the symbol list changes (see below). This is acceptable because pair updates are user-triggered (manual Telegram discovery), not continuous or high-frequency.

## Consumer Group Handling

The `RedisStreamConsumer` uses consumer groups for stream processing. When new streams are added at runtime, the consumer group must exist on each new stream before the consumer can read from it. We add an `ensure_consumer_group(stream_key)` method to `RedisStreamConsumer` that:

1. Checks whether the consumer group already exists on the stream.
2. Creates it with `XGROUP CREATE` if absent (using the stream's earliest ID as the starting point).

This is called for each new stream inside `update_pairs()` before the callback is registered.

## Expiry Model

Discovered pairs are not valid indefinitely. Each pair is assigned an expiry timestamp:

```
expiry = now + lookback_hours * expiry_factor
```

With a default `expiry_factor = 0.5`, a pair discovered using 30 days (`720h`) of historical data is valid for approximately 15 days. After expiry:

- **No new positions** are opened for the expired pair.
- **Existing positions** continue to be managed and exit normally through the strategy's existing logic.
- The pair is eligible for rediscovery by the pipeline, which may re-validate and re-instate it with a fresh expiry.

This model ensures the strategy does not trade on stale relationships while avoiding forced position closures.

## WebSocket Reconnect Tradeoff

`MarketDataCollector` maintains a single WebSocket connection to Binance for all subscribed symbols. When the symbol list changes, the collector must:

1. Close the existing WebSocket connection.
2. Open a new connection with the updated subscription list.

This causes a brief disconnection, typically under 5 seconds. We accept this tradeoff because:

- Pair updates are **user-triggered** (manual discovery via Telegram bot), not automated or continuous.
- The disconnection is brief and does not affect position management or order execution.
- Price trackers tolerate short gaps; the z-score calculation uses rolling windows that are robust to occasional missing ticks.

## Consequences

### Positive

- New pairs are adopted without restarting the strategy or losing price history.
- Open positions remain managed throughout the update.
- The system supports both manual (Telegram bot) and scheduled pair discovery workflows.
- Expiry model prevents trading on stale relationships without forcing position closures.

### Negative / Risks

- **Thread-safety is required.** `update_pairs()` mutates shared state (pair list, trackers, callback registry, timing dicts). All mutations must be serialized under the strategy's lock. Concurrent access by the strategy's main loop and the update path is a risk if locking is incomplete.
- **Per-pair timing dicts need careful handling.** `last_log_time` and `_last_entry_time` are keyed by pair. New pairs must be initialized with sensible defaults (e.g., `time.time()` for `last_log_time`, `0` for `_last_entry_time`). Removed pairs' entries should be cleaned up to prevent memory growth.
- **Consumer callback registration for new streams** must be idempotent. Calling `update_pairs()` with overlapping sets (partial update) should not double-register callbacks or create duplicate consumer groups.
- **WebSocket reconnect** causes a brief data gap. While acceptable for manual updates, high-frequency automated rediscovery could make this problematic.

## References

- ADR-001: Pair Discovery Algorithm
- `PairsStrategy.update_pairs()` -- runtime pair mutation method
- `RedisStreamConsumer.ensure_consumer_group()` -- consumer group creation for new streams
- `MarketDataCollector` -- WebSocket subscription management
