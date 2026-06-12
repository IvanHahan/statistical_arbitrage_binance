# ADR-007: Outbound Notifications Travel via Redis Stream (`telegram:notify`), Not Direct Calls

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-06-12 |
| **Author** | Ivan Hahanov |
| **Supersedes** | — |
| **Superseded by** | — |

---

## Context

A 2026-06-12 audit (run while closing out T-020) surfaced a structural
coupling that contradicts the project's stated event-bus convention.
The bot already uses Redis Streams for inbound traffic (Telegram →
`trade_on_demand` → `TradeManager`); for outbound notifications the
project instead reaches **back** into the Telegram bot from three
unrelated modules via duplicated direct function calls.

### What we have today

Three modules each implement the same five-line helper:

```python
# src/trade_manager.py:423-433
# src/pair_discovery/job.py:256-266
# src/position_reconciler/job.py:246-263
async def _notify_telegram(self, msg: str) -> None:
    try:
        from src.telegram_bot.bot import trading_bot
        await trading_bot.bot.send_message(
            chat_id=trading_bot.config.chat_id,
            text=msg,
        )
    except Exception:
        logger.debug("Failed to send Telegram notification")
```

The lazy `from src.telegram_bot.bot import trading_bot` inside the
function body is a deliberate service-locator pattern. It defers the
import to call time so that the module-level import graph stays a DAG
(Tarjan's SCC on `src/` reports zero real import cycles), but it is
still a **logical** cycle:

```
src.telegram_bot.bot ──imports──> src.runner (and src.trade_manager, src.position_manager)
src.trade_manager   ──(lazy)─────> src.telegram_bot.bot
src.pair_discovery.job ──(lazy)──> src.telegram_bot.bot
src.position_reconciler.job ──(lazy)──> src.telegram_bot.bot
```

For unit tests, every test that exercises a code path with a Telegram
alert has to mock `trading_bot.bot.send_message` directly. For
operators, "what messages did the bot send in the last hour" is not
answerable from a single replay because the messages never went
through a stream. For a future refactor that wants to load
`trade_manager.py` standalone (a worker process, a notebook, a separate
service) the lazy import still drags in `src.telegram_bot`, which
imports `src.runner`, which imports essentially the world.

### Why this contradicts the project's own values

`AGENTS.md` lists the anti-pattern explicitly:

> Bypassing the event bus to call another component directly — breaks
> audit/replay.

The duplicated `_notify_telegram` helpers are the only place in
`src/` that does this. Every other component-to-component hop — ticks,
signals, lifecycle events, position opens/closes, discovery updates —
goes through a named Redis Stream with a registered callback. The
project chose streams as the bus; outbound notifications are the
inconsistency.

### The 2026-06-12 audit's full findings (not just this issue)

The audit was scoped to the cyclic-dependency smell. It surfaced four
findings; ADR-007 binds the fix for the first one and the others are
tracked as separate tasks:

1. **Three modules reach into `src.telegram_bot.bot.trading_bot` via
   duplicated lazy imports** — bound by this ADR (T-021).
2. **`src/telegram_bot/keyboards.py` imports `get_runner` only
   because `get_strategies_keyboard` reads `runner.strategies` to
   build per-strategy buttons** — fix is to pass the strategy list
   in as an argument (T-022). The `telegram_bot → runner` edge
   becomes a single function-level call instead of a module-level
   import, but the edge still exists; this is a smaller win.
3. **`src/event_bus/__init__.py` does `from .bus import EventBus` and
   `bus.py` is missing** — `ImportError` on touch. Either delete the
   `__init__.py` or mark it intentionally dead. Per AGENTS.md the
   package is a documented anti-pattern; we will mark it as such (T-023).
4. **`src/symbol_registry/` is referenced in AGENTS.md, design.md § 6,
   and the stream-key table but the directory does not exist on
   disk.** `runner.py:311-320` registers callbacks for
   `SYMBOLS_ADDED` / `SYMBOLS_REMOVED` that nothing will ever fire
   (the `SymbolEventListener` mixin exists; the producer does not).
   `RiskManager`'s `symbols:added` listener is the only consumer, and
   it has a fallback to bootstrap. We will resolve the gap as T-024.

Findings 2–4 are scoped out of this ADR; they are cleanup tasks, not
binding architectural decisions. Finding 1 is the binding one.

### Why we are not pursuing constructor injection of a `Notifier` protocol

A `Notifier` protocol injected by the composition root
(`Runner._setup()`) would decouple the three modules from
`telegram_bot.bot` cleanly. The cost is real, though:

- Constructor signature changes in three modules (`TradeManager`,
  `PairDiscoveryJob`, `PositionReconcilerJob`) and every test for them.
- Bypasses the audit/replay path that streams give us: every alert
  that ever happened is in the stream, even if Telegram was down at
  the moment. With direct injection, a Telegram outage drops the alert
  on the floor.
- Is inconsistent with the project's other 49 component-to-component
  edges, which all go through streams.

The project already chose streams as the bus. Stay consistent.

### Why we are not extracting a shared `notify_telegram()` helper

A `src/utils/telegram_notify.py::notify_telegram(msg)` helper that
wraps the three duplicated `_notify_telegram` methods would dedupe
the boilerplate but not decouple. `trade_manager`,
`pair_discovery.job`, and `position_reconciler.job` would still
import (lazily) from `src.telegram_bot.bot`. The import graph would
still show the same edge. This is "extract method" not "decouple" —
useful only if the team explicitly chooses to keep the coupling. We
are choosing to remove the coupling, not just the duplication.

---

## Decision

### 1. Add a new Redis Stream: `telegram:notify`

A new stream key, `telegram:notify`, becomes the canonical transport
for outbound operator alerts. Stream-key constant and Pydantic model:

```python
# src/streams/listeners.py
class StreamKey:
    # ... existing keys ...
    TELEGRAM_NOTIFY = "telegram:notify"

# src/domain.py
class TelegramNotification(BaseModel):
    text: str
    level: Literal["info", "warning", "error"] = "info"
```

Payload shape on the stream (one field, JSON-encoded under the
Redis-Streams `data` convention already used by every other payload):

```json
{"text": "❌ Position Open Failed ...", "level": "error"}
```

### 2. Producers: TradeManager, PairDiscoveryJob, PositionReconcilerJob

Each of the three modules gains a one-line `publish_alert` call in
place of the duplicated `_notify_telegram`. The published payload is
`TelegramNotification` JSON-encoded. A tiny helper in
`src/utils/alerts.py` keeps the call site to one line and the three
modules drift-proof:

```python
# src/utils/alerts.py
async def publish_alert(
    publisher: BasePublisher,
    text: str,
    level: Literal["info", "warning", "error"] = "info",
) -> None:
    await publisher.publish(
        StreamKey.TELEGRAM_NOTIFY,
        {"data": TelegramNotification(text=text, level=level).model_dump_json()},
    )
```

Call-site shape (one line each):

```python
# before
await self._notify_telegram(msg)
# after
await publish_alert(self.publisher, msg, level="error")
```

The three existing `_notify_telegram` methods and their lazy
`from src.telegram_bot.bot import trading_bot` imports are deleted.
Best-effort failure semantics (the existing
`try/except: logger.debug(...)` swallow) move to the **consumer**
(see §3 below), not the producer. The producer's contract is "the
publish always succeeds or the bus is down" — a publish to Redis
Streams is a single `XADD` and never blocks the trade loop.

### 3. Consumer: the Telegram bot, and only the Telegram bot

`src/telegram_bot/bot.py::_setup_consumer` registers a second
callback on the new stream:

```python
# src/telegram_bot/bot.py
def _setup_consumer(self) -> None:
    self.consumer = RedisStreamConsumer(redis_client=get_redis_client())
    self.consumer.register_callback(
        TRADES_STREAM,
        self.on_position_update,
        parser=lambda data: Position(**json.loads(data["data"])),
    )
    self.consumer.register_callback(
        StreamKey.TELEGRAM_NOTIFY,
        self.on_telegram_notification,
        parser=lambda data: TelegramNotification(**json.loads(data["data"])),
    )

async def on_telegram_notification(self, n: TelegramNotification) -> None:
    try:
        await self.bot.send_message(chat_id=self.config.chat_id, text=n.text)
    except Exception:
        logger.debug("Failed to send Telegram notification")
```

The bot is the **sole** consumer. This is the contract that makes the
swallow live in one place: when the Telegram transport is down, the
trade loop is unaffected (the publish already succeeded), the alert
sits in the stream for replay, and the bot can choose to drop / retry
/ rate-limit without coordinating with three different producers.

### 4. New `TelegramNotificationListener` mixin

`src/streams/listeners.py` gains a new mixin for the consumer-side
contract, mirroring the existing `TradeSignalListener` /
`ExecutedTradesListener` style:

```python
class TelegramNotificationListener(ABC):
    """Mixin for components that consume parsed TelegramNotification."""

    async def on_telegram_notification(
        self, notification: TelegramNotification
    ) -> None:
        """Override to handle inbound notifications."""
        pass
```

The Telegram bot gains this mixin for documentation/intent
consistency. Functionally it is the same as the inline parser above.

### 5. What this changes for the import graph

Before:

```
src.telegram_bot.bot ──────imports──────> src.runner, src.trade_manager, src.position_manager
src.trade_manager  ──(lazy in body)───> src.telegram_bot.bot
src.pair_discovery.job ──(lazy in body)───> src.telegram_bot.bot
src.position_reconciler.job ──(lazy in body)───> src.telegram_bot.bot
```

After:

```
src.telegram_bot.bot ────imports────> src.streams (for StreamKey + TelegramNotification + listener mixin)
src.trade_manager    ────imports────> src.streams (publishes only; no longer imports telegram_bot)
src.pair_discovery.job ──imports───> src.streams (publishes only; no longer imports telegram_bot)
src.position_reconciler.job ──imports───> src.streams (publishes only; no longer imports telegram_bot)
src.main ────imports────> src.telegram_bot (legitimate lifecycle wiring; the only remaining edge)
```

`src/main.py` keeps its existing `from src.telegram_bot.bot import
trading_bot` import — that one is the legitimate composition-root
wiring. After T-021, **no** component other than `main.py` imports
`telegram_bot`. T-022 (keyboards cleanup) removes even more of the
`telegram_bot → runner` edge but is not in scope for this ADR.

### 6. Test strategy

Three categories of tests, mirroring the existing `test_runner_register_callbacks`
style:

1. **Producer tests.** A test that exercises a code path that
   previously called `_notify_telegram` now subscribes a
   `MockConsumer` to `StreamKey.TELEGRAM_NOTIFY` (or captures the
   `publisher.publish` calls) and asserts on the
   `TelegramNotification` payload. No Telegram transport is needed.
2. **Consumer test.** A test that exercises `on_telegram_notification`
   directly with a captured `TelegramNotification`, asserting the
   transport invocation (mocked at the `bot.send_message` boundary).
3. **Wiring test.** A test that asserts the bot's
   `_setup_consumer` registers a callback on `StreamKey.TELEGRAM_NOTIFY`
   with the right parser, and that the parser round-trips
   `TelegramNotification` correctly.

The three existing test files that mock `trading_bot.bot.send_message`
(`test_trade_manager.py`, `test_pair_discovery.py`,
`test_position_reconciler_integration.py`) are updated to the
publisher-capture style. Coverage on the three changed lines
(`_notify_execution_failure`, the two discovery/reconciler
notification call sites) is ≥80% per SCOPE SLO.

### 7. Documentation

`docs/DESIGN.md` § 6 Redis Streams table gains one new row
(`telegram:notify`, producer = "any component wanting to alert the
operator", consumer = "Telegram bot"). The note in `docs/DESIGN.md`
§ 6 about consumer-side payload restoration is unchanged. A short
cross-reference from the § 6 table to this ADR.

`docs/HANDOFF.md` Decisions Made gets one entry per binding change in
this ADR. `docs/TRACKER.md` T-021 closes out with the same evidence
chain as the other T-### tasks (PR + CI run + coverage %).

---

## Consequences

### Positive

- **The project actually follows its own event-bus convention.**
  Every component-to-component edge is now a Redis Stream. The lone
  exception (the duplicated `_notify_telegram` pattern) is gone.
- **Audit / replay.** Every alert the bot ever sent is in the
  `telegram:notify` stream. An operator can answer "what did the
  bot tell me in the last hour" with a single `XRANGE` call. This
  is impossible today.
- **Testability.** Tests that exercise alert paths no longer need to
  mock `trading_bot.bot.send_message`; they assert on a captured
  `TelegramNotification` payload. The same shape as the existing
  `test_runner_register_callbacks` style.
- **Trade loop isolation.** A Telegram outage no longer blocks a
  trade. Today, the `try/except` in `_notify_telegram` swallows the
  failure but each call still pays the network round-trip cost. After
  T-021, a Telegram outage is a `XADD` round-trip and the consumer's
  swallow — a clean separation.
- **Single source of truth for the swallow.** Three call sites have
  one shared failure mode (Telegram transport down); the swallow
  lives in one place (`on_telegram_notification`), and a future
  change to rate-limit / retry / drop is a one-line edit.
- **No new singletons.** The fix uses the existing `publisher` /
  `consumer` infrastructure; no new `_notifier` global, no new DI
  container.
- **No constructor signature changes.** `TradeManager.__init__` etc.
  are unchanged. The three call sites change one line each.

### Negative

- **One new stream to maintain.** `StreamKey.TELEGRAM_NOTIFY` is
  added to `src/streams/listeners.py`; the parser and the listener
  mixin are added; one new Pydantic model in `src/domain.py`. Small
  ongoing surface, but it is real.
- **Reordering risk between `telegram:notify` and `executed_trades`.**
  The bot subscribes to both, and they are on **different** streams,
  so a position-update Telegram message and an "execution failed"
  Telegram message could arrive out of order on the consumer side.
  Mitigation: position-update messages are idempotent (the format
  renders the current position state; a stale render is just an
  out-of-date notification, not a duplicate); alert messages are
  one-shot facts and an out-of-order pair is a UX paper-cut at worst.
  The existing `process_latest_only=True` on the position-update
  consumer (which already discards stale messages) does not apply
  to the alert stream because alerts are inherently one-shot. If
  reordering becomes a real problem in production, the fix is a
  single stream + a `kind` discriminator field; the architecture
  supports it.
- **The `publish_alert` helper couples three modules to one shared
  utility file.** `src/utils/alerts.py` is small (a single function)
  and stateless. The risk of drift is low because the helper's
  signature is the contract. If a future producer wants to add a
  field (e.g. `correlation_id`), the helper is the one place to
  change it; the three call sites update mechanically.
- **The Telegram bot becomes responsible for the alert-rendering
  policy.** Today the producers format the message (emoji prefixes,
  `[code=-NNNN]` suffix, etc.) and the bot is a dumb transport.
  After T-021, the producers still format — the helper takes a
  `text` and a `level`, the bot sends the text verbatim. The bot
  is not learning to render. The `level` field is metadata for
  future routing (e.g. "send `error` alerts to the on-call chat,
  `info` to the dev chat"); no rendering happens in the bot today.

### Neutral

- **`src/telegram_bot/keyboards.py` still imports `get_runner`.**
  This is T-022's scope and is not changed by T-021.
- **The `main.py` import of `telegram_bot` stays.** That is the
  legitimate composition-root wiring (lifecycle: `startup()` /
  `stop()` on the bot instance). Removing it would require
  constructor-injecting the bot into `main.py`, which is its own
  refactor and is not in T-021's scope.
- **The `event_bus/` dead package and the `symbol_registry/` gap are
  still open.** T-023 and T-024 close them. This ADR does not touch
  them.

---

## Alternatives Considered

### A. Constructor-inject a `Notifier` protocol

Define `Notifier(ABC)` with `async def notify(self, text, level)`.
Inject `TelegramNotifier` from `Runner._setup()`. Drop the three
`_notify_telegram` methods. Pros: clean DI, easier to mock
(`NullNotifier` / `RecordingNotifier`), no new stream key. Cons:
constructor signature changes in three modules and their tests;
bypasses the audit/replay path; is inconsistent with the existing 49
component-to-component edges; loses the "alert sits in the stream
even if Telegram is down" property. Rejected because the project
already chose streams as the bus; the consistency win matters more
than the testability win.

### B. Extract a shared `notify_telegram()` helper

A `src/utils/telegram_notify.py::notify_telegram(msg)` that the three
modules import. Pros: 5-minute change; dedupes the boilerplate that
`docs/HANDOFF.md:46` already calls out. Cons: the three modules
still import (lazily) from `src.telegram_bot.bot`; the import graph
is unchanged. This is "extract method" not "decouple", and violates
the AGENTS.md anti-pattern. Rejected.

### C. Send alerts to a raw Redis pub/sub channel

Use `RedisClient.publish("telegram:notify", payload)` (the
infrastructure already exists in `src/infra/redis_client.py:276` but
is unused). Pros: even simpler than a stream. Cons: pub/sub is
fire-and-forget — no replay, no consumer-group semantics, no audit
trail, and the bot must be online at publish time or the alert is
lost. The whole point of the audit's recommendation is to keep the
audit/replay property; pub/sub throws it away. Rejected.

### D. Reuse the existing `executed_trades` stream with a `kind` discriminator

Add a `kind` field to the existing position-update payload so the
bot can route `kind=alert` events to the alert path and
`kind=position_update` to the existing render path. Pros: one
stream to maintain; ordering is guaranteed within the stream;
reordering is not a concern. Cons: mixes two semantically different
event types on one stream (lifecycle vs. alert); requires updating
the existing parser and all the existing tests; the `kind`
discriminator is a small surface for the cost of mixing concerns.
Rejected because keeping the streams focused is worth the
reordering-risk mitigation cost; the reordering risk is small
(idempotent renders, one-shot facts).

### E. In-process queue between producers and the bot

`AsyncQueuePublisher` / `AsyncQueueConsumer` already exist in
`src/streams/publisher.py` / `consumer.py` as the in-process
fallback. Pros: no Redis hop. Cons: only works in single-process
deployments; the operator runs `app` in one container; if the
process restarts mid-alert, the queue is gone. Rejected because
Redis is already in the hot path; the extra hop is microseconds.

---

## Cross-references

- **AGENTS.md** — anti-pattern: *"Bypassing the event bus to call
  another component directly — breaks audit/replay."* This ADR
  closes the one remaining violation.
- **docs/SCOPE.md** — Operator-alert delivery is mentioned in §
  Observability. The new stream is consistent with the project's
  stated audit-trail requirements.
- **docs/DESIGN.md** § 6 (Redis Streams table) — gains one new
  row (`telegram:notify`). The producer-side and consumer-side
  conventions are unchanged.
- **T-021** — Implementation task. Sub-tasks in `docs/TRACKER.md`.
- **T-022** — `keyboards.py` cleanup. Removes a different
  `telegram_bot → runner` edge. Not in scope for this ADR.
- **T-023** — `event_bus` dead-package marker. Not in scope for
  this ADR.
- **T-024** — `symbol_registry` gap. Not in scope for this ADR.
- **docs/HANDOFF.md** Risks — gains entries for the three new
  cleanup tasks (T-022 / T-023 / T-024) and one risk for the
  `telegram:notify` / `executed_trades` reordering question.
- **methodology §14** — this ADR is binding on the project; to
  change the decision (revert to direct calls, switch to
  `Notifier` injection, switch to pub/sub) a new ADR that
  supersedes ADR-007 must be written.

---

## Decision Log (binding)

This ADR is **Accepted** as of 2026-06-12 and is binding on the
project per methodology §14. Any future change to the outbound
notification transport (revert to direct calls, switch to a
`Notifier` protocol, switch to raw pub/sub, consolidate the alert
stream with `executed_trades`) must be proposed as a new ADR that
**supersedes** this one. Editing this file in place to back-
rationalize a code change is a methodology violation.
