"""HTTP client utilities for integration tests."""

from typing import Any, Dict, Optional

import aiohttp


class AsyncHTTPClient:
    """Async HTTP client for testing REST APIs."""

    def __init__(self, base_url: str, timeout: int = 30):
        """Initialize HTTP client.

        Args:
            base_url: Base URL for all requests (e.g., http://localhost:8000)
            timeout: Request timeout in seconds
        """
        self.base_url = base_url.rstrip("/")
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self.session: Optional[aiohttp.ClientSession] = None

    async def __aenter__(self):
        """Context manager entry."""
        self.session = aiohttp.ClientSession(timeout=self.timeout)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit."""
        if self.session:
            await self.session.close()

    async def get(
        self, path: str, params: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Make GET request.

        Args:
            path: Request path (relative to base URL)
            params: Query parameters

        Returns:
            Response JSON

        Raises:
            aiohttp.ClientError: If request fails
        """
        if not self.session:
            raise RuntimeError("Use 'async with' context manager")

        url = f"{self.base_url}/{path.lstrip('/')}"
        async with self.session.get(url, params=params) as resp:
            resp.raise_for_status()
            return await resp.json()

    async def post(
        self,
        path: str,
        json: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Make POST request.

        Args:
            path: Request path
            json: Request body
            params: Query parameters

        Returns:
            Response JSON
        """
        if not self.session:
            raise RuntimeError("Use 'async with' context manager")

        url = f"{self.base_url}/{path.lstrip('/')}"
        async with self.session.post(url, json=json, params=params) as resp:
            resp.raise_for_status()
            return await resp.json()

    async def health_check(self) -> bool:
        """Check if API is healthy.

        Args:
            Returns: True if API returns 200 OK from /health

        Raises:
            aiohttp.ClientError: If request fails
        """
        try:
            await self.get("/health")
            return True
        except Exception:
            return False
