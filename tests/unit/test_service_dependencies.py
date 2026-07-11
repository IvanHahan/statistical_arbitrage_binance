"""Unit tests for :class:`Service` dependency graph and :class:`ServiceRegistry`."""

import pytest

from src.services.registry import ServiceRegistry
from src.services.service import Service, ServiceState, make_service_state


class _ResourceService(Service):
    def __init__(self, service_id: str) -> None:
        super().__init__(service_id, service_id)
        self.opened = False
        self.closed = False

    async def on_start(self) -> None:
        self.opened = True
        self._mark_running()

    async def on_stop(self) -> None:
        self.closed = True


class _ConsumerService(Service):
    def __init__(self, service_id: str, resource: _ResourceService) -> None:
        super().__init__(service_id, service_id)
        self.depends_on(resource)
        self.started = False
        self.stopped = False

    async def on_start(self) -> None:
        self.started = True
        self._mark_running()

    async def on_stop(self) -> None:
        self.stopped = True


@pytest.mark.asyncio
async def test_on_first_start_called_once() -> None:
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
    await svc.begin()
    await svc.end()
    await svc.begin()

    assert calls == 1


@pytest.mark.asyncio
async def test_depends_on_starts_resource_before_consumer() -> None:
    redis = _ResourceService("redis")
    event_bus = _ConsumerService("event_bus", redis)

    await event_bus.begin()

    assert redis.opened is True
    assert event_bus.started is True
    assert redis.state == ServiceState.RUNNING


@pytest.mark.asyncio
async def test_shared_resource_stays_up_until_last_consumer_stops() -> None:
    redis = _ResourceService("redis")
    event_bus = _ConsumerService("event_bus", redis)
    telegram = _ConsumerService("telegram", redis)

    await event_bus.begin()
    await telegram.begin()

    await event_bus.end()

    assert redis.closed is False
    assert redis.state == ServiceState.RUNNING

    await telegram.end()

    assert redis.closed is True
    assert redis.state == ServiceState.STOPPED


@pytest.mark.asyncio
async def test_depends_on_rejects_self_dependency() -> None:
    svc = _ResourceService("redis")

    with pytest.raises(ValueError, match="cannot depend on itself"):
        svc.depends_on(svc)


@pytest.mark.asyncio
async def test_depends_on_rejects_cycle() -> None:
    a = _ResourceService("a")
    b = _ResourceService("b")
    a.depends_on(b)

    with pytest.raises(ValueError, match="Dependency cycle"):
        b.depends_on(a)


def test_depends_on_rejects_cycle_on_second_edge() -> None:
    a = _ResourceService("a")
    b = _ResourceService("b")
    c = _ResourceService("c")
    a.depends_on(b)
    b.depends_on(c)

    with pytest.raises(ValueError, match="Dependency cycle"):
        c.depends_on(a)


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
    assert postgres.opened is True
    assert redis.opened is True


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

    assert event_bus.stopped is True
    assert telegram.stopped is True
    assert redis.closed is True
    assert redis.state == ServiceState.STOPPED


def test_service_state_extension_via_factory() -> None:
    BotState = make_service_state("BotState", "RECONNECTING")

    class BotService(Service):
        State = BotState

        async def on_start(self) -> None:
            self._mark_running()

        async def on_stop(self) -> None:
            pass

    bot = BotService("bot", "Bot")
    bot._state = BotState.RECONNECTING  # noqa: SLF001

    assert bot.state == BotState.RECONNECTING
    assert bot.state.name == "RECONNECTING"
    assert BotState.STOPPED.name == "STOPPED"
