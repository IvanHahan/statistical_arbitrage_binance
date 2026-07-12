"""Service abstraction for long-lived processes owned by the application.

A :class:`Service` is a long-lived, in-process entity started at process boot
and stopped at shutdown. The :class:`~src.services.registry.ServiceRegistry`
calls :meth:`start` / :meth:`stop` on root services; each service pulls its
dependencies up via :meth:`depends_on` before running the lifecycle callbacks.

Default lifecycle states are :class:`ServiceState` (``STOPPED``, ``STARTING``,
``RUNNING``, ``STOPPING``). Subclasses may extend the enum via a ``State``
class attribute when they need extra states.
"""

from __future__ import annotations

import asyncio
import contextlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum, auto
from typing import ClassVar, Coroutine, cast

from loguru import logger


class ServiceState(Enum):
    """Default lifecycle states shared by every service."""

    STOPPED = auto()
    STARTING = auto()
    RUNNING = auto()
    STOPPING = auto()


def make_service_state(
    name: str,
    *extra: str,
    running: str | None = "RUNNING",
) -> type[Enum]:
    """Build a per-service state enum with core lifecycle names plus ``extra``.

    Python's :class:`enum.Enum` cannot be subclassed once members exist, so
    services that need extra states should use this factory::

        class TelegramBotService(Service):
            State = make_service_state("TelegramBotState", "RECONNECTING")

    Pass ``running=None`` to omit the default ``RUNNING`` member when a
    service uses custom running states (e.g. ``RUNNING_FULL``).
    """
    core = ["STOPPED", "STARTING", "STOPPING"]
    members_list = [*core[:1], core[1]]
    if running is not None:
        members_list.append(running)
    members_list.extend(extra)
    members_list.append(core[2])
    members = {state_name: auto() for state_name in members_list}
    return cast(type[Enum], Enum(name, members))


@dataclass
class ServiceSnapshot:
    """Read-only snapshot of a service's registry state."""

    service_id: str
    name: str
    state: str
    last_error: str | None
    started_at: datetime | None
    manually_started: bool = False


class Service(ABC):
    """Base class for long-lived services managed by the registry.

    The base class owns the full lifecycle loop (:meth:`start` /
    :meth:`stop`). Subclasses implement :meth:`on_start` and :meth:`on_stop`.
    Do not override :meth:`start` or :meth:`stop`.

    Start order inside :meth:`start`:

    1. Start declared dependencies (:meth:`depends_on`).
    2. :meth:`should_start` — if ``False``, release dependencies and return.
    3. Optional :meth:`on_first_start` (once per instance).
    4. :meth:`on_start`.

    Stop order inside :meth:`stop`:

    1. :meth:`on_stop`.
    2. Release dependency references (shared resources stop when unused).

    Point-in-time services (pools, buses) do their work in :meth:`on_start`
    / :meth:`on_stop` and call :meth:`_mark_running` when ready.

    Services with ``manually_started=True`` (e.g. strategies) are started by
    an operator or orchestrator — :class:`~src.services.registry.ServiceRegistry`
    skips them in :meth:`~src.services.registry.ServiceRegistry.start_all`.

    Loop-owners pass a coroutine to :meth:`_start_background_task` from
    :meth:`on_start`, cancel it via :meth:`_stop_background_task` in
    :meth:`on_stop`, and call :meth:`_mark_running` once work has begun.
    """

    State: ClassVar[type[ServiceState]] = ServiceState
    _running_states: ClassVar[frozenset[Enum]] = frozenset()

    def __init__(
        self,
        service_id: str,
        name: str,
        *,
        manually_started: bool = False,
    ) -> None:
        self.service_id = service_id
        self.name = name
        self.manually_started = manually_started
        self._state: ServiceState = self.State.STOPPED
        self._last_error: str | None = None
        self._started_at: datetime | None = None
        self._task: asyncio.Task[None] | None = None
        self._dependencies: set[Service] = set()
        self._dependents: set[Service] = set()
        self._lifecycle_lock = asyncio.Lock()
        self._first_start_done = False

    # ------------------------------------------------------------------
    # Dependency graph
    # ------------------------------------------------------------------

    def depends_on(self, resource: Service) -> None:
        """Declare that this service needs ``resource`` running first."""
        if resource is self:
            raise ValueError(f"Service {self.service_id} cannot depend on itself")
        if self._would_create_cycle(resource):
            raise ValueError(
                f"Dependency cycle: {self.service_id} -> {resource.service_id}"
            )
        self._dependencies.add(resource)
        resource._dependents.add(self)

    @property
    def dependencies(self) -> frozenset[Service]:
        """Services this instance depends on (read-only)."""
        return frozenset(self._dependencies)

    @property
    def dependents(self) -> frozenset[Service]:
        """Services that depend on this instance (read-only)."""
        return frozenset(self._dependents)

    def _would_create_cycle(self, resource: Service) -> bool:
        seen: set[int] = set()
        stack = [resource]
        while stack:
            node = stack.pop()
            if node is self:
                return True
            node_id = id(node)
            if node_id in seen:
                continue
            seen.add(node_id)
            stack.extend(node._dependencies)
        return False

    async def _release_dependent(self, consumer: Service) -> None:
        self._dependents.discard(consumer)
        if not self._dependents:
            await self.stop()

    # ------------------------------------------------------------------
    # Read-only properties (registry + status screen)
    # ------------------------------------------------------------------

    @property
    def state(self) -> ServiceState:
        """Current lifecycle state."""
        return self._state

    @property
    def last_error(self) -> str | None:
        """Error message from the last failed start/run, or ``None``."""
        return self._last_error

    @property
    def started_at(self) -> datetime | None:
        """UTC datetime the service last transitioned to ``RUNNING``."""
        return self._started_at

    @property
    def task(self) -> asyncio.Task[None] | None:
        """The asyncio task backing this service, or ``None`` if not started."""
        return self._task

    @classmethod
    def _active_running_states(cls) -> frozenset[Enum]:
        """Lifecycle states that mean the service has finished starting."""
        if cls._running_states:
            return cls._running_states
        return frozenset({cls.State.RUNNING})

    @property
    def is_running(self) -> bool:
        """``True`` when the service is in an active running state."""
        return self._state in self._active_running_states()

    def snapshot(self) -> ServiceSnapshot:
        """Return a read-only snapshot of the service's state."""
        return ServiceSnapshot(
            service_id=self.service_id,
            name=self.name,
            state=self._state.name,
            last_error=self._last_error,
            started_at=self._started_at,
            manually_started=self.manually_started,
        )

    # ------------------------------------------------------------------
    # Lifecycle callbacks (subclasses implement)
    # ------------------------------------------------------------------

    async def on_first_start(self) -> None:
        """Optional hook called once before the first :meth:`on_start`."""

    async def should_start(self) -> bool:
        """Return whether :meth:`start` should run this service now.

        Override for demand-driven services (e.g. market collector only
        when there are active positions). Defaults to ``True``.
        """
        return True

    @abstractmethod
    async def on_start(self) -> None:
        """Start service-specific work."""

    @abstractmethod
    async def on_stop(self) -> None:
        """Stop service-specific work."""

    # ------------------------------------------------------------------
    # Lifecycle loop (registry entry points — do not override)
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Start this service and its dependencies."""
        async with self._lifecycle_lock:
            if self._state in (*self._active_running_states(), self.State.STARTING):
                return
            self._mark_starting()
            try:
                await asyncio.gather(*(dep.start() for dep in self._dependencies))
            except Exception:
                self._mark_stopped()
                raise

        if not await self.should_start():
            logger.debug(
                "Service {} skipped (should_start returned False)",
                self.service_id,
            )
            async with self._lifecycle_lock:
                self._mark_stopped()
            await self._release_all_dependencies()
            return

        try:
            if not self._first_start_done:
                await self.on_first_start()
                self._first_start_done = True
            await self.on_start()
        except Exception as exc:
            logger.exception("Service {} failed to start", self.service_id)
            self._mark_stopped_with_error(str(exc))
            await self._release_all_dependencies()
            raise

    async def stop(self) -> None:
        """Stop this service and release dependency references."""
        async with self._lifecycle_lock:
            if self._state in (self.State.STOPPED, self.State.STOPPING):
                return
            self._mark_stopping()

        try:
            await self.on_stop()
        finally:
            async with self._lifecycle_lock:
                self._mark_stopped()
                await asyncio.gather(
                    *(
                        dep._release_dependent(self)
                        for dep in self._dependencies
                    )
                )

    async def _release_all_dependencies(self) -> None:
        await asyncio.gather(
            *(dep._release_dependent(self) for dep in self._dependencies)
        )

    async def _start_background_task(
        self, coro: Coroutine[None, None, None]
    ) -> None:
        """Run ``coro`` as a background task (for loop-owner services)."""
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(coro, name=self.service_id)
        self._task.add_done_callback(self._on_task_done)

    async def _stop_background_task(self) -> None:
        """Cancel and await the background task started by :meth:`_start_background_task`."""
        if self._task is None:
            return
        task, self._task = self._task, None
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    def _on_task_done(self, task: asyncio.Task[None]) -> None:
        if task is not self._task:
            return
        self._task = None
        if task.cancelled():
            self._mark_stopped()
            return
        exc = task.exception()
        if exc is not None:
            logger.exception("Service {} crashed", self.service_id, exc_info=exc)
            self._mark_stopped_with_error(str(exc))
        else:
            self._mark_stopped()

    # ------------------------------------------------------------------
    # State transitions
    # ------------------------------------------------------------------

    def _mark_starting(self) -> None:
        self._state = self.State.STARTING
        self._last_error = None

    def _mark_running(self) -> None:
        self._state = self.State.RUNNING
        self._started_at = datetime.now(UTC)

    def _mark_stopping(self) -> None:
        self._state = self.State.STOPPING

    def _mark_stopped(self) -> None:
        self._state = self.State.STOPPED
        self._started_at = None

    def _mark_stopped_with_error(self, error: str) -> None:
        self._state = self.State.STOPPED
        self._last_error = error
        self._started_at = None


__all__ = ["Service", "ServiceSnapshot", "ServiceState", "make_service_state"]
