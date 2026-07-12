"""Extensive unit tests for :class:`Service` and :class:`ServiceRegistry`."""

from __future__ import annotations

import asyncio
from typing import ClassVar

import pytest

from src.services.registry import ServiceRegistry
from src.services.service import Service, ServiceState, make_service_state


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _ResourceService(Service):
    """Shared infra: tracks open/close and how many times each ran."""

    instances: ClassVar[list["_ResourceService"]] = []

    def __init__(self, service_id: str) -> None:
        super().__init__(service_id, service_id)
        self.open_count = 0
        self.close_count = 0
        _ResourceService.instances.append(self)

    async def on_start(self) -> None:
        self.open_count += 1
        self._mark_running()

    async def on_stop(self) -> None:
        self.close_count += 1


class _ConsumerService(Service):
    """Depends on a resource; tracks start/stop."""

    def __init__(self, service_id: str, *resources: _ResourceService) -> None:
        super().__init__(service_id, service_id)
        for resource in resources:
            self.depends_on(resource)
        self.start_count = 0
        self.stop_count = 0

    async def on_start(self) -> None:
        self.start_count += 1
        self._mark_running()

    async def on_stop(self) -> None:
        self.stop_count += 1


class _FailingOnStartService(Service):
    def __init__(self, service_id: str, resource: _ResourceService) -> None:
        super().__init__(service_id, service_id)
        self.depends_on(resource)

    async def on_start(self) -> None:
        raise RuntimeError("start failed")

    async def on_stop(self) -> None:
        pass


class _ConditionalService(Service):
    """Root service whose :meth:`should_start` is controlled by a flag."""

    def __init__(self, service_id: str, *, enabled: bool = True) -> None:
        super().__init__(service_id, service_id)
        self.enabled = enabled
        self.start_count = 0

    async def should_start(self) -> bool:
        return self.enabled

    async def on_start(self) -> None:
        self.start_count += 1
        self._mark_running()

    async def on_stop(self) -> None:
        pass


class _ManuallyStartedService(Service):
    """Operator-armed service; registry must not auto-start it."""

    def __init__(self, service_id: str) -> None:
        super().__init__(service_id, service_id, manually_started=True)
        self.start_count = 0

    async def on_start(self) -> None:
        self.start_count += 1
        self._mark_running()

    async def on_stop(self) -> None:
        pass


class _LoopOwnerService(Service):
    def __init__(self, service_id: str) -> None:
        super().__init__(service_id, service_id)
        self.serve_entered = asyncio.Event()
        self.serve_exited = asyncio.Event()
        self.running_marked = asyncio.Event()

    async def on_start(self) -> None:
        await self._start_background_task(self._serve())

    async def _serve(self) -> None:
        self.serve_entered.set()
        self._mark_running()
        self.running_marked.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.serve_exited.set()
            raise

    async def on_stop(self) -> None:
        await self._stop_background_task()


@pytest.fixture(autouse=True)
def _clear_resource_instances() -> None:
    _ResourceService.instances.clear()
    yield
    _ResourceService.instances.clear()


# ---------------------------------------------------------------------------
# Core lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_start_transitions_stopped_to_running() -> None:
    svc = _ResourceService("postgres")

    await svc.start()

    assert svc.state == ServiceState.RUNNING
    assert svc.is_running is True
    assert svc.open_count == 1
    assert svc.started_at is not None


@pytest.mark.asyncio
async def test_stop_transitions_running_to_stopped() -> None:
    svc = _ResourceService("postgres")
    await svc.start()

    await svc.stop()

    assert svc.state == ServiceState.STOPPED
    assert svc.is_running is False
    assert svc.close_count == 1
    assert svc.started_at is None


@pytest.mark.asyncio
async def test_start_is_idempotent_when_running() -> None:
    svc = _ResourceService("redis")
    await svc.start()

    await svc.start()

    assert svc.open_count == 1
    assert svc.state == ServiceState.RUNNING


@pytest.mark.asyncio
async def test_start_is_idempotent_when_starting() -> None:
    svc = _ResourceService("redis")
    svc._state = ServiceState.STARTING  # noqa: SLF001

    await svc.start()

    assert svc.open_count == 0
    assert svc.state == ServiceState.STARTING


@pytest.mark.asyncio
async def test_stop_is_idempotent_when_stopped() -> None:
    svc = _ResourceService("redis")

    await svc.stop()

    assert svc.close_count == 0
    assert svc.state == ServiceState.STOPPED


@pytest.mark.asyncio
async def test_stop_is_idempotent_when_stopping() -> None:
    svc = _ResourceService("redis")
    await svc.start()
    svc._state = ServiceState.STOPPING  # noqa: SLF001

    await svc.stop()

    assert svc.close_count == 0


@pytest.mark.asyncio
async def test_on_first_start_called_once_across_cycles() -> None:
    calls = 0

    class _Svc(Service):
        async def on_first_start(self) -> None:
            nonlocal calls
            calls += 1

        async def on_start(self) -> None:
            self._mark_running()

        async def on_stop(self) -> None:
            pass

    svc = _Svc("svc", "Svc")
    await svc.start()
    await svc.stop()
    await svc.start()

    assert calls == 1


@pytest.mark.asyncio
async def test_on_start_failure_sets_last_error_and_releases_deps() -> None:
    redis = _ResourceService("redis")
    failing = _FailingOnStartService("event_bus", redis)

    with pytest.raises(RuntimeError, match="start failed"):
        await failing.start()

    assert failing.state == ServiceState.STOPPED
    assert failing.last_error == "start failed"
    assert redis.close_count == 1
    assert redis.state == ServiceState.STOPPED


@pytest.mark.asyncio
async def test_last_error_cleared_on_successful_restart() -> None:
    class _Flaky(Service):
        def __init__(self) -> None:
            super().__init__("flaky", "Flaky")
            self.attempts = 0

        async def on_start(self) -> None:
            self.attempts += 1
            if self.attempts == 1:
                raise RuntimeError("first try")
            self._mark_running()

        async def on_stop(self) -> None:
            pass

    svc = _Flaky()
    with pytest.raises(RuntimeError):
        await svc.start()
    assert svc.last_error == "first try"

    await svc.start()

    assert svc.last_error is None
    assert svc.state == ServiceState.RUNNING


@pytest.mark.asyncio
async def test_snapshot_reflects_live_state() -> None:
    svc = _ResourceService("redis")
    await svc.start()

    snap = svc.snapshot()

    assert snap.service_id == "redis"
    assert snap.name == "redis"
    assert snap.state == "RUNNING"
    assert snap.last_error is None
    assert snap.started_at is not None
    assert snap.manually_started is False


def test_manually_started_service_flag() -> None:
    svc = _ManuallyStartedService("basket_strategy_3")
    assert svc.manually_started is True
    assert svc.snapshot().manually_started is True


@pytest.mark.asyncio
async def test_registry_start_all_skips_manually_started_roots() -> None:
    postgres = _ResourceService("postgres")
    strategy = _ManuallyStartedService("basket_strategy_3")

    registry = ServiceRegistry()
    registry.register(postgres)
    registry.register(strategy)

    await registry.start_all()

    assert postgres.state == ServiceState.RUNNING
    assert strategy.state == ServiceState.STOPPED
    assert strategy.start_count == 0


@pytest.mark.asyncio
async def test_registry_start_starts_manually_started_service() -> None:
    strategy = _ManuallyStartedService("basket_strategy_3")
    registry = ServiceRegistry()
    registry.register(strategy)

    await registry.start("basket_strategy_3")

    assert strategy.state == ServiceState.RUNNING
    assert strategy.start_count == 1


@pytest.mark.asyncio
async def test_manually_started_service_starts_when_called_directly() -> None:
    strategy = _ManuallyStartedService("basket_strategy_3")

    await strategy.start()

    assert strategy.state == ServiceState.RUNNING
    assert strategy.start_count == 1


# ---------------------------------------------------------------------------
# Dependency graph + reference counting
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_depends_on_wires_dependencies_and_dependents() -> None:
    redis = _ResourceService("redis")
    event_bus = _ConsumerService("event_bus", redis)

    assert event_bus.dependencies == frozenset({redis})
    assert redis.dependents == frozenset({event_bus})


@pytest.mark.asyncio
async def test_consumer_starts_dependency_before_itself() -> None:
    redis = _ResourceService("redis")
    event_bus = _ConsumerService("event_bus", redis)

    await event_bus.start()

    assert redis.open_count == 1
    assert event_bus.start_count == 1
    assert redis.state == ServiceState.RUNNING
    assert event_bus.state == ServiceState.RUNNING


@pytest.mark.asyncio
async def test_shared_resource_stays_up_until_last_dependent_releases() -> None:
    redis = _ResourceService("redis")
    event_bus = _ConsumerService("event_bus", redis)
    telegram = _ConsumerService("telegram", redis)

    await event_bus.start()
    await telegram.start()
    assert redis.open_count == 1

    await event_bus.stop()

    assert redis.close_count == 0
    assert redis.state == ServiceState.RUNNING
    assert telegram.state == ServiceState.RUNNING

    await telegram.stop()

    assert redis.close_count == 1
    assert redis.state == ServiceState.STOPPED


@pytest.mark.asyncio
async def test_three_consumers_share_one_resource() -> None:
    redis = _ResourceService("redis")
    a = _ConsumerService("a", redis)
    b = _ConsumerService("b", redis)
    c = _ConsumerService("c", redis)

    await a.start()
    await b.start()
    await c.start()
    assert redis.open_count == 1

    await a.stop()
    await b.stop()
    assert redis.close_count == 0

    await c.stop()
    assert redis.close_count == 1


@pytest.mark.asyncio
async def test_dependency_chain_startup_order() -> None:
    order: list[str] = []

    class _TrackedResource(_ResourceService):
        async def on_start(self) -> None:
            order.append(self.service_id)
            await super().on_start()

    class _TrackedConsumer(_ConsumerService):
        async def on_start(self) -> None:
            order.append(self.service_id)
            await super().on_start()

    postgres = _TrackedResource("postgres")
    redis = _TrackedResource("redis")
    event_bus = _TrackedConsumer("event_bus", redis)
    app = _TrackedConsumer("app", postgres, event_bus)

    await app.start()

    assert order.index("postgres") < order.index("app")
    assert order.index("redis") < order.index("app")
    assert order.index("event_bus") < order.index("app")
    assert app.state == ServiceState.RUNNING


@pytest.mark.asyncio
async def test_direct_resource_start_while_dependents_active_is_noop() -> None:
    redis = _ResourceService("redis")
    event_bus = _ConsumerService("event_bus", redis)

    await event_bus.start()
    await redis.start()

    assert redis.open_count == 1


@pytest.mark.asyncio
async def test_depends_on_rejects_self_dependency() -> None:
    svc = _ResourceService("redis")
    with pytest.raises(ValueError, match="cannot depend on itself"):
        svc.depends_on(svc)


def test_depends_on_rejects_cycle_on_second_edge() -> None:
    a = _ResourceService("a")
    b = _ResourceService("b")
    c = _ResourceService("c")
    a.depends_on(b)
    b.depends_on(c)

    with pytest.raises(ValueError, match="Dependency cycle"):
        c.depends_on(a)


@pytest.mark.asyncio
async def test_duplicate_depends_on_same_resource_is_idempotent() -> None:
    redis = _ResourceService("redis")
    svc = _ConsumerService("svc", redis)
    svc.depends_on(redis)

    assert svc.dependencies == frozenset({redis})
    assert len(redis.dependents) == 1


# ---------------------------------------------------------------------------
# Background task (loop-owner) services
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_loop_owner_marks_running_inside_background_task() -> None:
    svc = _LoopOwnerService("telegram")
    await svc.start()

    await asyncio.wait_for(svc.running_marked.wait(), timeout=1.0)

    assert svc.state == ServiceState.RUNNING
    assert svc.task is not None
    assert not svc.task.done()


@pytest.mark.asyncio
async def test_loop_owner_stop_cancels_background_task() -> None:
    svc = _LoopOwnerService("telegram")
    await svc.start()
    await asyncio.wait_for(svc.serve_entered.wait(), timeout=1.0)

    await svc.stop()

    await asyncio.wait_for(svc.serve_exited.wait(), timeout=1.0)
    assert svc.state == ServiceState.STOPPED
    assert svc.task is None


@pytest.mark.asyncio
async def test_background_task_crash_sets_last_error() -> None:
    class _Crasher(Service):
        async def on_start(self) -> None:
            await self._start_background_task(self._boom())

        async def _boom(self) -> None:
            self._mark_running()
            raise ValueError("task blew up")

        async def on_stop(self) -> None:
            await self._stop_background_task()

    svc = _Crasher("crasher", "Crasher")
    await svc.start()
    await asyncio.sleep(0.05)
    await svc.stop()

    assert svc.last_error == "task blew up"
    assert svc.state == ServiceState.STOPPED


# ---------------------------------------------------------------------------
# Extended per-service states
# ---------------------------------------------------------------------------


def test_make_service_state_includes_core_and_extra_names() -> None:
    BotState = make_service_state("BotState", "RECONNECTING", "DEGRADED")

    assert BotState.STOPPED.name == "STOPPED"
    assert BotState.RUNNING.name == "RUNNING"
    assert BotState.RECONNECTING.name == "RECONNECTING"
    assert BotState.DEGRADED.name == "DEGRADED"


def test_make_service_state_omits_running_when_none() -> None:
    CustomState = make_service_state(
        "CustomState",
        "RUNNING_FULL",
        "RUNNING_EXIT_ONLY",
        running=None,
    )

    assert CustomState.STOPPED.name == "STOPPED"
    assert CustomState.RUNNING_FULL.name == "RUNNING_FULL"
    assert CustomState.RUNNING_EXIT_ONLY.name == "RUNNING_EXIT_ONLY"
    assert not hasattr(CustomState, "RUNNING")


@pytest.mark.asyncio
async def test_extended_state_visible_in_snapshot() -> None:
    BotState = make_service_state("BotState", "RECONNECTING")

    class _Bot(Service):
        State = BotState

        async def on_start(self) -> None:
            self._state = self.State.RECONNECTING
            self._mark_running()

        async def on_stop(self) -> None:
            pass

    bot = _Bot("bot", "Bot")
    await bot.start()
    bot._state = BotState.RECONNECTING  # noqa: SLF001

    assert bot.snapshot().state == "RECONNECTING"


# ---------------------------------------------------------------------------
# ServiceRegistry
# ---------------------------------------------------------------------------


def test_register_duplicate_service_id_raises() -> None:
    registry = ServiceRegistry()
    registry.register(_ResourceService("redis"))

    with pytest.raises(ValueError, match="already registered"):
        registry.register(_ResourceService("redis"))


def test_get_missing_service_raises_key_error() -> None:
    registry = ServiceRegistry()
    with pytest.raises(KeyError):
        registry.get("missing")


def test_unregister_removes_service() -> None:
    registry = ServiceRegistry()
    registry.register(_ResourceService("redis"))

    registry.unregister("redis")

    assert "redis" not in registry
    assert len(registry) == 0


@pytest.mark.asyncio
async def test_start_skips_when_should_start_returns_false() -> None:
    svc = _ConditionalService("collector", enabled=False)

    await svc.start()

    assert svc.state == ServiceState.STOPPED
    assert svc.start_count == 0


@pytest.mark.asyncio
async def test_start_starts_when_should_start_returns_true() -> None:
    svc = _ConditionalService("collector", enabled=True)

    await svc.start()

    assert svc.state == ServiceState.RUNNING
    assert svc.start_count == 1


@pytest.mark.asyncio
async def test_start_retries_after_should_start_becomes_true() -> None:
    svc = _ConditionalService("collector", enabled=False)
    await svc.start()
    assert svc.start_count == 0

    svc.enabled = True
    await svc.start()

    assert svc.state == ServiceState.RUNNING
    assert svc.start_count == 1


@pytest.mark.asyncio
async def test_registry_start_all_skips_roots_with_should_start_false() -> None:
    postgres = _ResourceService("postgres")
    collector = _ConditionalService("collector", enabled=False)

    registry = ServiceRegistry()
    registry.register(postgres)
    registry.register(collector)

    await registry.start_all()

    assert postgres.state == ServiceState.RUNNING
    assert collector.state == ServiceState.STOPPED
    assert collector.start_count == 0


@pytest.mark.asyncio
async def test_registry_start_skips_when_should_start_false() -> None:
    collector = _ConditionalService("collector", enabled=False)
    registry = ServiceRegistry()
    registry.register(collector)

    await registry.start("collector")

    assert collector.state == ServiceState.STOPPED
    assert collector.start_count == 0


@pytest.mark.asyncio
async def test_registry_start_all_only_starts_roots() -> None:
    redis = _ResourceService("redis")
    event_bus = _ConsumerService("event_bus", redis)
    postgres = _ResourceService("postgres")

    registry = ServiceRegistry()
    registry.register(postgres)
    registry.register(redis)
    registry.register(event_bus)

    await registry.start_all()

    assert postgres.state == ServiceState.RUNNING
    assert redis.state == ServiceState.RUNNING
    assert event_bus.state == ServiceState.RUNNING
    assert redis.open_count == 1


@pytest.mark.asyncio
async def test_registry_stop_all_releases_shared_resources() -> None:
    redis = _ResourceService("redis")
    event_bus = _ConsumerService("event_bus", redis)
    telegram = _ConsumerService("telegram", redis)

    registry = ServiceRegistry()
    registry.register(redis)
    registry.register(event_bus)
    registry.register(telegram)

    await registry.start_all()
    await registry.stop_all()

    assert redis.close_count == 1
    assert event_bus.stop_count == 1
    assert telegram.stop_count == 1
    assert redis.state == ServiceState.STOPPED


@pytest.mark.asyncio
async def test_registry_start_all_skips_already_running_roots() -> None:
    postgres = _ResourceService("postgres")
    registry = ServiceRegistry()
    registry.register(postgres)

    await postgres.start()
    await registry.start_all()

    assert postgres.open_count == 1


@pytest.mark.asyncio
async def test_registry_stop_all_skips_already_stopped_roots() -> None:
    postgres = _ResourceService("postgres")
    registry = ServiceRegistry()
    registry.register(postgres)

    await registry.stop_all()

    assert postgres.close_count == 0


@pytest.mark.asyncio
async def test_registry_start_all_continues_after_one_root_fails() -> None:
    redis = _ResourceService("redis")
    bad = _FailingOnStartService("bad", redis)
    good = _ResourceService("postgres")

    registry = ServiceRegistry()
    registry.register(bad)
    registry.register(good)

    await registry.start_all()

    assert bad.last_error == "start failed"
    assert bad.state == ServiceState.STOPPED
    assert good.state == ServiceState.RUNNING


@pytest.mark.asyncio
async def test_registry_per_service_start_and_stop() -> None:
    redis = _ResourceService("redis")
    event_bus = _ConsumerService("event_bus", redis)

    registry = ServiceRegistry()
    registry.register(redis)
    registry.register(event_bus)

    await registry.start("event_bus")
    assert event_bus.state == ServiceState.RUNNING
    assert redis.state == ServiceState.RUNNING

    await registry.stop("event_bus")
    assert event_bus.state == ServiceState.STOPPED
    assert redis.state == ServiceState.STOPPED


@pytest.mark.asyncio
async def test_registry_has_running() -> None:
    registry = ServiceRegistry()
    postgres = _ResourceService("postgres")
    registry.register(postgres)

    assert registry.has_running() is False

    await registry.start_all()
    assert registry.has_running() is True

    await registry.stop_all()
    assert registry.has_running() is False


def test_registry_get_status_preserves_registration_order() -> None:
    registry = ServiceRegistry()
    registry.register(_ResourceService("postgres"))
    registry.register(_ResourceService("redis"))
    registry.register(_ConsumerService("event_bus", _ResourceService("ignored")))

    ids = [snap.service_id for snap in registry.get_status()]

    assert ids == ["postgres", "redis", "event_bus"]
