"""Service registry: tracks and orchestrates long-lived services.

The :class:`ServiceRegistry` supervises :class:`~src.services.service.Service`
instances. It starts only *root* services (those not depended on by another
registered service) that are not :attr:`~src.services.service.Service.manually_started`;
each root pulls its dependency chain up via :meth:`Service.start`. Shutdown
stops roots in reverse registration order; dependency release propagates via
:meth:`Service._release_dependent`.
"""

from __future__ import annotations

from enum import Enum
from typing import Optional

from loguru import logger

from src.services.service import Service, ServiceSnapshot


def _is_active(state: Enum) -> bool:
    """True when ``state`` is a live lifecycle name (starting or running)."""
    return state.name in (
        "RUNNING",
        "STARTING",
        "RUNNING_FULL",
        "RUNNING_EXIT_ONLY",
    )


class ServiceRegistry:
    """Registry that tracks and orchestrates :class:`Service` instances."""

    def __init__(self) -> None:
        self._services: dict[str, Service] = {}
        self._order: list[str] = []

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    def register(self, service: Service) -> None:
        """Register a service with the registry."""
        if service.service_id in self._services:
            raise ValueError(f"Service {service.service_id} already registered")
        self._services[service.service_id] = service
        self._order.append(service.service_id)
        logger.debug("Service {} registered", service.service_id)

    def unregister(self, service_id: str) -> None:
        """Remove a service from the registry (does not stop it)."""
        self._services.pop(service_id, None)
        if service_id in self._order:
            self._order.remove(service_id)

    def get(self, service_id: str) -> Service:
        """Return a registered service by id."""
        if service_id not in self._services:
            raise KeyError(f"Service {service_id} not registered")
        return self._services[service_id]

    def has_running(self) -> bool:
        """Return ``True`` if at least one service is ``RUNNING`` or ``STARTING``."""
        return any(_is_active(s.state) for s in self._services.values())

    def __contains__(self, service_id: str) -> bool:
        return service_id in self._services

    def __len__(self) -> int:
        return len(self._services)

    def _roots(self) -> list[str]:
        """Service ids that are not dependencies of any other registered service."""
        depended_on = {
            dep.service_id
            for svc in self._services.values()
            for dep in svc.dependencies
        }
        return [sid for sid in self._order if sid not in depended_on]

    # ------------------------------------------------------------------
    # Batch lifecycle
    # ------------------------------------------------------------------

    async def start_all(self) -> None:
        """Start every root service (dependencies are pulled in by each service)."""
        for sid in self._roots():
            svc = self._services[sid]
            if svc.manually_started:
                logger.debug(
                    "Service {} is manually started; skipping registry start",
                    sid,
                )
                continue
            if _is_active(svc.state):
                logger.debug("Service {} already running; skipping", sid)
                continue
            logger.info("Starting service {}", sid)
            try:
                await svc.start()
            except Exception as exc:  # noqa: BLE001
                logger.exception("Service {} raised on start", sid)
                svc._mark_stopped_with_error(str(exc))

    async def stop_all(self) -> None:
        """Stop every root service in reverse registration order."""
        for sid in reversed(self._roots()):
            svc = self._services[sid]
            if svc.state.name == "STOPPED":
                continue
            logger.info("Stopping service {}", sid)
            try:
                await svc.stop()
            except Exception:  # noqa: BLE001
                logger.exception("Service {} raised on stop", sid)

    # ------------------------------------------------------------------
    # Per-service lifecycle
    # ------------------------------------------------------------------

    async def start(self, service_id: str) -> None:
        """Start a single registered service by id."""
        svc = self.get(service_id)
        if _is_active(svc.state):
            return
        await svc.start()

    async def stop(self, service_id: str) -> None:
        """Stop a single registered service by id."""
        svc = self.get(service_id)
        if svc.state.name == "STOPPED":
            return
        await svc.stop()

    # ------------------------------------------------------------------
    # Observability
    # ------------------------------------------------------------------

    def get_status(self) -> list[ServiceSnapshot]:
        """Return a snapshot of every registered service's state."""
        return [self._services[sid].snapshot() for sid in self._order]


_service_registry: Optional[ServiceRegistry] = None


def get_service_registry() -> Optional[ServiceRegistry]:
    """Return the process-global :class:`ServiceRegistry` instance."""
    return _service_registry


def init_service_registry(registry: ServiceRegistry) -> None:
    """Bind the process-global registry singleton."""
    global _service_registry
    _service_registry = registry


def reset_service_registry() -> None:
    """Clear the process-global registry singleton (tests / shutdown)."""
    global _service_registry
    _service_registry = None


__all__ = [
    "ServiceRegistry",
    "get_service_registry",
    "init_service_registry",
    "reset_service_registry",
]
