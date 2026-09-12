"""Unit tests for exchange factory dispatch."""

from unittest.mock import MagicMock, patch

import pytest

from src.services.exchange_factory import build_exchange_resources
from src.utils.config import Settings


@pytest.mark.unit
@patch("src.services.exchange_factory.BinanceClient")
@patch("src.services.exchange_factory.BinanceWebSocketClient")
@patch("src.services.exchange_factory.create_execution_engine")
def test_build_exchange_resources_binance_default(
    mock_create_engine, mock_ws, mock_client
):
    mock_client.return_value = MagicMock()
    mock_ws.return_value = MagicMock()
    mock_create_engine.return_value = MagicMock()
    settings = Settings(exchange="binance")
    resources = build_exchange_resources(settings)
    assert resources.client is not None
    assert resources.feed is not None
    assert resources.execution_engine is not None


@pytest.mark.unit
def test_build_exchange_resources_ibkr():
    from src.execution.base import ExecutionConfig

    settings = Settings(
        exchange="ibkr",
        execution=ExecutionConfig(
            execution_mode="exchange",
            client_type="futures",
            leverage_ratio=None,
            margin_mode=None,
        ),
    )
    resources = build_exchange_resources(settings)
    from src.infra.exchange.ibkr_client import IBKRClient
    from src.execution.ibkr import IBKRExecutionEngine

    assert isinstance(resources.client, IBKRClient)
    assert isinstance(resources.execution_engine, IBKRExecutionEngine)
