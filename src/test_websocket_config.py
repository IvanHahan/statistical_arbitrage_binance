import os

from binance_common.configuration import ConfigurationRestAPI
from binance_sdk_derivatives_trading_usds_futures.derivatives_trading_usds_futures import (
    DerivativesTradingUsdsFutures,
)

base_url = "https://testnet.binancefuture.com"
binance_config = ConfigurationRestAPI(
    api_key=os.getenv("BINANCE_FUTURES_API_KEY"),
    api_secret=os.getenv("BINANCE_FUTURES_SECRET_KEY"),
    base_path=base_url,
)
client = DerivativesTradingUsdsFutures(
    config_rest_api=binance_config,
)

print("REST API Config:")
print(f"  base_path: {binance_config.base_path}")
print()

ws_config = client._websocket_streams_config
print("WebSocket Streams Config:")
print(f"  stream_url: {ws_config.stream_url if ws_config else 'None'}")
print()

print("Expected testnet WebSocket URL:")
print("  wss://stream.binancefuture.com")
