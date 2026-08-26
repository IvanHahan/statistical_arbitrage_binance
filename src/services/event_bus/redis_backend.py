"""Redis Streams-backed event bus — the cross-restart-durable transport.

Drop-in for :class:`src.services.event_bus.in_memory.EventBus` (same
:class:`~src.services.event_bus.in_memory.EventBusProtocol` surface),
installed via :func:`src.services.event_bus.in_memory.set_bus` by
:class:`~src.services.event_bus.service.RedisEventBusService`.
"""

from __future__ import annotations

import asyncio
import re
import socket
import uuid
from datetime import UTC, datetime
from typing import Any, cast

import redis.exceptions
from loguru import logger

from src.infra.redis_client import RedisConfig
from src.models.event_envelope import EventEnvelope
from src.services.event_bus.in_memory import EventHandler, EventType, Listener
from src.services.redis_service import RedisService

# Approximate cap on entries retained per stream (``XADD ... MAXLEN ~``).
_STREAM_MAXLEN = 10_000

# Max entries fetched per XREADGROUP call.
_READ_COUNT = 1_000

# Command streams: process every queued message. Drop-oldest is unsafe —
# each payload is an independent action (e.g. FORCE_CLOSE for one position).
# Agent decisions must not be collapsed (ADR-020 D3).
_RELIABLE_DELIVERY_EVENT_TYPES = frozenset(
    {
        EventType.TRADE_ON_DEMAND,
        EventType.AGENT_DECISIONS,
    }
)

_BLOCK_MARGIN_SECONDS = 1.0
_BLOCK_MS = int(
    (RedisConfig().socket_connect_timeout - _BLOCK_MARGIN_SECONDS) * 1000
)

# ``xreadgroup``'s stub return type with ``decode_responses=True``.
_XReadGroupResponse = list[tuple[str, list[tuple[str, dict[str, str]]]]]

# Explicit yield after an empty read for clients that ignore ``block``.
_EMPTY_POLL_SLEEP_SECONDS = 0.05

# Group used by ``on()``/``off()`` calls that bypass ``add_listener``
# and so carry no subscriber name to derive a group id from. Only the
# no-name low-level API needs this; every production subscriber in
# this codebase uses ``add_listener``.
_ANONYMOUS_GROUP = "_anonymous"


def _stream_key(event_type: str) -> str:
    return f"events:{event_type}"


def _slugify(name: str) -> str:
    """Turn a human-readable listener name into a Redis-safe group id."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "default"


class RedisEventBus:
    """Event bus backed by Redis Streams.

    Args:
        redis_service: The shared :class:`RedisService` that owns the
            connection pool.
    """

    def __init__(self, redis_service: RedisService) -> None:
        self._redis_service = redis_service
        # (event_type, group) -> handlers registered under that name.
        self._handlers: dict[tuple[str, str], list[EventHandler]] = {}
        # (event_type, group) -> the XREADGROUP consumer task for it.
        self._tasks: dict[tuple[str, str], asyncio.Task[None]] = {}
        # event_type -> Listener metadata, for get_listeners() / status screens.
        self._listeners: dict[str, list[Listener]] = {}
        self._failed_emits = 0
        self._discarded_while_busy = 0
        self._consumer_name = f"{socket.gethostname()}-{id(self)}"

    # ------------------------------------------------------------------
    # Interface parity no-ops
    # ------------------------------------------------------------------

    def set_loop(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """No-op. Each consumer task already runs on its own creator's loop.

        Kept because services may call ``self._bus.set_loop()`` for
        interface parity with the in-memory :class:`EventBus`.
        """
        return

    # ------------------------------------------------------------------
    # Low-level subscribe API (prefer add_listener; see _ANONYMOUS_GROUP)
    # ------------------------------------------------------------------

    def on(self, event_type: str, handler: EventHandler) -> None:
        """Subscribe *handler* under the shared anonymous group.

        Prefer :meth:`add_listener` in production code — it gives the
        subscription a name, which becomes its own consumer group (so
        it fans out correctly alongside other named subscribers) and
        shows up in the operator's listener status screen. ``on()`` is
        kept for interface parity with :class:`EventBus` and for
        tests that don't care about a name.
        """
        self._subscribe(event_type, _ANONYMOUS_GROUP, handler)

    def off(self, event_type: str, handler: EventHandler) -> None:
        """Unsubscribe *handler* from the shared anonymous group."""
        self._unsubscribe(event_type, _ANONYMOUS_GROUP, handler)

    # ------------------------------------------------------------------
    # Named listener API (used by every Service today)
    # ------------------------------------------------------------------

    def add_listener(self, name: str, event_type: str, handler: EventHandler) -> Listener:
        """Register a named listener and subscribe its handler.

        The consumer group id is derived from *name*. Two listeners
        with different names on the same *event_type* each get their
        own group and therefore their own copy of every message
        (fan-out); re-registering the same name (e.g. after a
        restart) rejoins the same group and resumes from wherever
        that group's cursor left off.
        """
        group = _slugify(name)
        listener = Listener(name=name, event_type=event_type, handler=handler)
        self._listeners.setdefault(event_type, []).append(listener)
        self._subscribe(event_type, group, handler)
        return listener

    def remove_listener(self, listener: Listener) -> None:
        """Unsubscribe a previously registered listener. Idempotent."""
        listeners = self._listeners.get(listener.event_type)
        if listeners is not None and listener in listeners:
            listeners.remove(listener)
        self._unsubscribe(listener.event_type, _slugify(listener.name), listener.handler)

    def get_listeners(self) -> list[Listener]:
        """Return a flat snapshot of all registered listeners."""
        result: list[Listener] = []
        for ll in self._listeners.values():
            result.extend(ll)
        return result

    # ------------------------------------------------------------------
    # Publish
    # ------------------------------------------------------------------

    def emit(self, event_type: str, payload: Any) -> None:  # noqa: ANN401
        """Fire-and-forget publish. See module docstring for the trade-off."""
        asyncio.create_task(self.publish(event_type, payload), name=f"redis-bus-emit:{event_type}")

    async def publish(self, event_type: str, payload: Any) -> None:  # noqa: ANN401
        """Publish *payload* to ``events:{event_type}`` and wait for the write.

        A publish failure (Redis unreachable, etc.) is caught, logged,
        and counted in :attr:`failed_emits` — mirroring the in-memory
        bus's "the publisher never sees subscriber/transport errors"
        contract — rather than raised to the caller.
        """
        envelope = EventEnvelope(
            event_id=str(uuid.uuid4()),
            event_type=event_type,
            emitted_at=datetime.now(UTC),
            payload=payload if isinstance(payload, dict) else {"value": payload},
        )
        try:
            entry_id = await self._redis_service.require_client().xadd(
                _stream_key(event_type),
                {"data": envelope.model_dump_json()},
                max_len=_STREAM_MAXLEN,
            )
            if entry_id is None:
                # ``RedisClient.xadd`` already logged the underlying error
                # (pool exhaustion, disconnect, etc.); do not wrap it in a
                # second exception traceback.
                self._failed_emits += 1
                logger.error(
                    "RedisEventBus: publish failed for {!r} "
                    "(xadd returned no entry id)",
                    event_type,
                )
        except Exception:
            self._failed_emits += 1
            logger.exception("RedisEventBus: publish failed for {!r}", event_type)

    # ------------------------------------------------------------------
    # Shutdown / introspection
    # ------------------------------------------------------------------

    async def aclose(self) -> None:
        """Cancel every consumer task and wait for them to finish.

        Call once during process shutdown, before the shared Redis
        client is closed (see ``main.py`` shutdown).
        """
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def clear(self) -> None:
        """Best-effort sync cleanup: cancel tasks (without awaiting) and

        drop all local state. Prefer :meth:`aclose` for a clean async
        shutdown; this exists for interface parity with
        :meth:`EventBus.clear` and emergency/test teardown.
        """
        for task in self._tasks.values():
            task.cancel()
        self._tasks.clear()
        self._handlers.clear()
        self._listeners.clear()

    def subscribers(self, event_type: str) -> list[EventHandler]:
        """Return every handler subscribed to *event_type*, across all groups."""
        result: list[EventHandler] = []
        for (et, _group), handlers in self._handlers.items():
            if et == event_type:
                result.extend(handlers)
        return result

    @property
    def failed_emits(self) -> int:
        """Count of publish failures and handler exceptions since construction."""
        return self._failed_emits

    @property
    def discarded_while_busy(self) -> int:
        """Count of messages dropped because a backlog built up while busy.

        See the "no backlog queue" section of the module docstring.
        Distinct from :attr:`failed_emits`: these are not errors, just
        the deliberate "process the oldest, drop the rest" policy.
        """
        return self._discarded_while_busy

    def __contains__(self, event_type: str) -> bool:
        return event_type in self._listeners or any(
            et == event_type for et, _group in self._handlers
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _subscribe(self, event_type: str, group: str, handler: EventHandler) -> None:
        key = (event_type, group)
        handlers = self._handlers.setdefault(key, [])
        if handler not in handlers:
            handlers.append(handler)
        if key not in self._tasks:
            self._tasks[key] = asyncio.create_task(
                self._consume_loop(event_type, group),
                name=f"redis-bus-consume:{event_type}:{group}",
            )

    def _unsubscribe(self, event_type: str, group: str, handler: EventHandler) -> None:
        key = (event_type, group)
        handlers = self._handlers.get(key)
        if handlers is not None and handler in handlers:
            handlers.remove(handler)
        if handlers is not None and not handlers:
            task = self._tasks.pop(key, None)
            if task is not None:
                task.cancel()

    async def _consume_loop(self, event_type: str, group: str) -> None:
        """Long-lived ``XREADGROUP`` loop for one (event_type, group) pair."""
        stream = _stream_key(event_type)
        try:
            await self._redis_service.require_client().xgroup_create(
                stream, group, id="0", mkstream=True
            )
        except redis.exceptions.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

        while True:
            try:
                response = cast(
                    "_XReadGroupResponse",
                    await self._redis_service.require_client().xreadgroup(
                        group,
                        self._consumer_name,
                        {stream: ">"},
                        count=_READ_COUNT,
                        block=_BLOCK_MS,
                    ),
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "RedisEventBus: XREADGROUP failed for {!r}/{!r}; retrying", event_type, group
                )
                await asyncio.sleep(1.0)
                continue

            if not response:
                # See _EMPTY_POLL_SLEEP_SECONDS: guarantees a real
                # suspension point even against a client that doesn't
                # honour `block`.
                await asyncio.sleep(_EMPTY_POLL_SLEEP_SECONDS)
                continue

            for _stream_name, messages in response:
                if not messages:
                    continue
                if event_type in _RELIABLE_DELIVERY_EVENT_TYPES:
                    # trade_on_demand: every message is a distinct command.
                    to_dispatch = messages
                else:
                    # High-frequency / state streams: keep only the newest;
                    # older entries that piled up while busy are dropped.
                    to_dispatch = messages[-1:]
                    stale = messages[:-1]
                    if stale:
                        self._discarded_while_busy += len(stale)
                        for stale_id, _stale_fields in stale:
                            await self._redis_service.require_client().xack(
                                stream, group, stale_id
                            )
                for message_id, fields in to_dispatch:
                    await self._dispatch(
                        stream, group, event_type, message_id, fields
                    )

    async def _dispatch(
        self,
        stream: str,
        group: str,
        event_type: str,
        message_id: str,
        fields: dict[str, str],
    ) -> None:
        """Decode one Stream entry, run its handlers, then XACK.

        Acked unconditionally (even if a handler raised) — see the
        "At-least-once delivery" section of the module docstring for
        why this does not attempt retry/dead-letter in this pass.
        """
        now = datetime.now(UTC)
        try:
            envelope = EventEnvelope.model_validate_json(fields["data"])
        except Exception:
            logger.exception("RedisEventBus: malformed envelope on {!r}; dropping", stream)
            await self._redis_service.require_client().xack(stream, group, message_id)
            return

        for handler in list(self._handlers.get((event_type, group), ())):
            try:
                if asyncio.iscoroutinefunction(handler):
                    await handler(envelope.payload)
                else:
                    handler(envelope.payload)
            except Exception:
                self._failed_emits += 1
                logger.exception(
                    "RedisEventBus: handler for {!r} (group={!r}) raised", event_type, group
                )

        for listener in self._listeners.get(event_type, ()):
            if _slugify(listener.name) == group:
                listener.last_received_at = now

        await self._redis_service.require_client().xack(stream, group, message_id)


__all__ = ["RedisEventBus"]
