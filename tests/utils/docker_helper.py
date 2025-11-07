"""Docker service management utilities for integration tests."""

import asyncio
import subprocess
from enum import Enum
from pathlib import Path
from typing import List, Optional


class ServiceName(Enum):
    """Docker service names."""

    APP = "app"
    DB = "timescaledb"
    REDIS = "redis"
    PROMETHEUS = "prometheus"
    GRAFANA = "grafana"


class DockerHelper:
    """Helper for managing Docker services in tests."""

    def __init__(self, docker_compose_path: Optional[Path] = None):
        """Initialize Docker helper.

        Args:
            docker_compose_path: Path to docker-compose file. Defaults to project root.
        """
        if docker_compose_path is None:
            docker_compose_path = (
                Path(__file__).parent.parent.parent / "docker-compose.yml"
            )

        self.docker_compose_path = docker_compose_path
        self.project_dir = docker_compose_path.parent

    def _run_command(self, cmd: List[str], check: bool = True) -> str:
        """Run a shell command and return output.

        Args:
            cmd: Command to run
            check: Raise exception on non-zero exit code

        Returns:
            Command output as string
        """
        result = subprocess.run(
            cmd,
            cwd=self.project_dir,
            capture_output=True,
            text=True,
            check=False,
        )

        if check and result.returncode != 0:
            raise RuntimeError(
                f"Command failed: {' '.join(cmd)}\n"
                f"Stdout: {result.stdout}\n"
                f"Stderr: {result.stderr}"
            )

        return result.stdout.strip()

    async def up(self, services: Optional[List[ServiceName]] = None) -> None:
        """Start Docker services.

        Args:
            services: Specific services to start. If None, starts all services.
        """
        cmd = ["docker-compose", "-f", str(self.docker_compose_path), "up", "-d"]

        if services:
            cmd.extend([s.value for s in services])

        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, lambda: self._run_command(cmd))

    async def down(self) -> None:
        """Stop and remove Docker containers."""
        cmd = ["docker-compose", "-f", str(self.docker_compose_path), "down"]
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, lambda: self._run_command(cmd))

    async def restart(self, services: Optional[List[ServiceName]] = None) -> None:
        """Restart Docker services.

        Args:
            services: Specific services to restart. If None, restarts all services.
        """
        cmd = ["docker-compose", "-f", str(self.docker_compose_path), "restart"]

        if services:
            cmd.extend([s.value for s in services])

        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, lambda: self._run_command(cmd))

    async def logs(self, service: ServiceName, tail: int = 100) -> str:
        """Get logs from a service.

        Args:
            service: Service to get logs from
            tail: Number of lines to tail

        Returns:
            Log output
        """
        cmd = [
            "docker-compose",
            "-f",
            str(self.docker_compose_path),
            "logs",
            "--no-color",
            f"--tail={tail}",
            service.value,
        ]
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            None, lambda: self._run_command(cmd, check=False)
        )

    async def is_service_healthy(self, service: ServiceName) -> bool:
        """Check if a service is healthy.

        Args:
            service: Service to check

        Returns:
            True if service is healthy
        """
        cmd = [
            "docker-compose",
            "-f",
            str(self.docker_compose_path),
            "ps",
            service.value,
        ]

        try:
            output = self._run_command(cmd)
            # Output contains service name and status
            # If service is healthy, output will contain "healthy" or "running"
            return "Up" in output or "healthy" in output
        except Exception:
            return False

    async def exec(self, service: ServiceName, command: List[str]) -> str:
        """Execute a command inside a service container.

        Args:
            service: Service to execute command in
            command: Command to execute

        Returns:
            Command output
        """
        cmd = [
            "docker-compose",
            "-f",
            str(self.docker_compose_path),
            "exec",
            "-T",
            service.value,
        ] + command

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            None, lambda: self._run_command(cmd, check=False)
        )

    async def get_service_port(self, service: ServiceName, internal_port: int) -> int:
        """Get the external port for a service's internal port.

        Args:
            service: Service to check
            internal_port: Internal port number

        Returns:
            External port number
        """
        cmd = [
            "docker-compose",
            "-f",
            str(self.docker_compose_path),
            "port",
            service.value,
            str(internal_port),
        ]

        output = self._run_command(cmd, check=False)
        if ":" in output:
            return int(output.split(":")[-1])
        raise RuntimeError(
            f"Could not determine port for {service.value}:{internal_port}"
        )
