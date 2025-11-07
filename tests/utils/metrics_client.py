"""Prometheus metrics utilities for integration tests."""

from typing import Any, Dict, List, Optional

import aiohttp


class PrometheusClient:
    """Client for querying Prometheus metrics."""

    def __init__(self, base_url: str = "http://localhost:9090", timeout: int = 30):
        """Initialize Prometheus client.

        Args:
            base_url: Prometheus base URL
            timeout: Request timeout in seconds
        """
        self.base_url = base_url.rstrip("/")
        self.timeout = aiohttp.ClientTimeout(total=timeout)

    async def query(self, query: str) -> Dict[str, Any]:
        """Execute a Prometheus PromQL query.

        Args:
            query: PromQL query string

        Returns:
            Query result data

        Raises:
            aiohttp.ClientError: If request fails
        """
        url = f"{self.base_url}/api/v1/query"
        async with aiohttp.ClientSession(timeout=self.timeout) as session:
            async with session.get(url, params={"query": query}) as resp:
                resp.raise_for_status()
                data = await resp.json()
                return data.get("data", {})

    async def query_range(
        self, query: str, start: int, end: int, step: int = 15
    ) -> Dict[str, Any]:
        """Execute a Prometheus range query.

        Args:
            query: PromQL query string
            start: Start timestamp (seconds since epoch)
            end: End timestamp
            step: Query step in seconds

        Returns:
            Query result data
        """
        url = f"{self.base_url}/api/v1/query_range"
        async with aiohttp.ClientSession(timeout=self.timeout) as session:
            async with session.get(
                url,
                params={"query": query, "start": start, "end": end, "step": step},
            ) as resp:
                resp.raise_for_status()
                data = await resp.json()
                return data.get("data", {})

    async def get_metric_names(self) -> List[str]:
        """Get all metric names from Prometheus.

        Returns:
            List of metric names
        """
        url = f"{self.base_url}/api/v1/label/__name__/values"
        async with aiohttp.ClientSession(timeout=self.timeout) as session:
            async with session.get(url) as resp:
                resp.raise_for_status()
                data = await resp.json()
                return data.get("data", [])

    async def get_metric_value(self, metric: str) -> Optional[float]:
        """Get current value of a metric.

        Args:
            metric: Metric name or PromQL expression

        Returns:
            Metric value or None if not found
        """
        result = await self.query(metric)
        if result.get("type") == "vector" and result.get("result"):
            # Return the first value from vector result
            value = result["result"][0].get("value", [None, None])[1]
            if value is not None:
                return float(value)
        return None

    async def get_signals_generated_count(self) -> int:
        """Get count of trading signals generated.

        Returns:
            Signal count
        """
        value = await self.get_metric_value("trading_signals_generated_total")
        return int(value) if value is not None else 0

    async def get_orders_submitted_count(self) -> int:
        """Get count of orders submitted.

        Returns:
            Order count
        """
        value = await self.get_metric_value("trading_orders_submitted_total")
        return int(value) if value is not None else 0

    async def get_orders_filled_count(self) -> int:
        """Get count of orders filled.

        Returns:
            Fill count
        """
        value = await self.get_metric_value("trading_orders_filled_total")
        return int(value) if value is not None else 0

    async def get_data_collection_errors(self) -> int:
        """Get count of data collection errors.

        Returns:
            Error count
        """
        value = await self.get_metric_value("data_collection_errors_total")
        return int(value) if value is not None else 0

    async def get_latency_p95(self, operation: str) -> Optional[float]:
        """Get p95 latency for an operation.

        Args:
            operation: Operation name

        Returns:
            Latency in milliseconds
        """
        query = f"histogram_quantile(0.95, {operation}_duration_seconds)"
        value = await self.get_metric_value(query)
        return (value * 1000) if value is not None else None

    async def health_check(self) -> bool:
        """Check if Prometheus is healthy.

        Returns:
            True if Prometheus is responding
        """
        try:
            url = f"{self.base_url}/-/healthy"
            async with aiohttp.ClientSession(timeout=self.timeout) as session:
                async with session.get(url) as resp:
                    return resp.status == 200
        except Exception:
            return False
