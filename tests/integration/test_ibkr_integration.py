"""IBKR integration tests (require running IB Gateway).

Run manually::

    pytest tests/integration/test_ibkr_integration.py -m "integration and ibkr"
"""

from __future__ import annotations

import os

import pytest

from src.infra.exchange.ibkr_client import IBKRClient
from src.infra.exchange.ibkr_config import IBKRClientConfig


@pytest.mark.integration
@pytest.mark.ibkr
@pytest.mark.asyncio
async def test_ibkr_gateway_connection():
    host = os.getenv("IBKR_HOST", "127.0.0.1")
    port = int(os.getenv("IBKR_PORT", "4002"))
    if os.getenv("IBKR_INTEGRATION") != "1":
        pytest.skip("Set IBKR_INTEGRATION=1 and a running gateway to run")

    config = IBKRClientConfig(host=host, port=port, client_id=91)
    client = IBKRClient(config)
    try:
        assert await client.test_connection()
    finally:
        await client.close()


@pytest.mark.integration
@pytest.mark.ibkr
@pytest.mark.asyncio
async def test_ibkr_fetch_ohlcv_es():
    if os.getenv("IBKR_INTEGRATION") != "1":
        pytest.skip("Set IBKR_INTEGRATION=1 and a running gateway to run")

    config = IBKRClientConfig(
        host=os.getenv("IBKR_HOST", "127.0.0.1"),
        port=int(os.getenv("IBKR_PORT", "4002")),
        client_id=92,
    )
    client = IBKRClient(config)
    try:
        candles = await client.fetch_ohlcv("ES", timeframe="1h", limit=10)
        assert len(candles) >= 1
    finally:
        await client.close()
