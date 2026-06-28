"""Unit tests for the dry-run mode on ``ExchangeExecutionEngine`` (T-039b).

Covers:
- ``ExecutionConfig.dry_run`` field (default, env binding, YAML binding)
- ``ExchangeExecutionEngine._execute_leg`` short-circuits on ``dry_run=True``
- ``ExchangeExecutionEngine._rollback`` short-circuits on ``dry_run=True``
- Loud startup banner is logged at engine ``__init__`` when ``dry_run=True``
- ``dry_run_simulated_orders`` Prometheus counter increments on each stubbed fill
- ``[DRY-RUN]`` log marker is emitted on each stubbed fill
- Book-ticker (best bid/ask) is used for fill realism; falls back to ``leg.price``
- ``PaperExecutionEngine`` is unaffected by the flag (pre-flight pin)

ADR-015 (binding): the no-runtime-mutation invariant is structural; the
T-039e static-guard test ``tests/unit/test_runner_no_runtime_dry_run.py``
pins that no ``set_dry_run`` setter or runtime ``engine.config.dry_run =``
mutation exists. These tests focus on the engine-level wiring + observability.
"""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml
from prometheus_client import REGISTRY

from src.domain import (
    AccountInfo,
    LotSizeFilter,
    Order,
    PriceFilter,
    SymbolInfo,
    TradeLeg,
)
from src.execution import ExchangeExecutionEngine, ExecutionConfig, PaperExecutionEngine
from src.utils.config import Settings

EXECUTION_DRY_RUN_TOTAL = "dry_run_simulated_orders_total"


def _empty_book_ticker() -> dict:
    return {}


def _sample_symbol_info() -> SymbolInfo:
    return SymbolInfo(
        symbol="BTCUSDT",
        base_asset_precision=8,
        quantity_precision=3,
        quote_precision=2,
        price_precision=2,
        lot_size_filter=LotSizeFilter(min_qty=0.001, max_qty=1000.0, step_size=0.001),
        price_filter=PriceFilter(min_price=0.01, max_price=1000000.0, tick_size=0.01),
    )


def _sample_account_info() -> AccountInfo:
    return AccountInfo(
        total_initial_margin=0.0,
        total_maint_margin=0.0,
        total_wallet_balance=10000.0,
        total_unrealized_profit=0.0,
        total_margin_balance=10000.0,
        total_position_initial_margin=0.0,
        total_open_order_initial_margin=0.0,
        total_cross_wallet_balance=0.0,
        total_cross_un_pnl=0.0,
        available_balance=10000.0,
        max_withdraw_amount=10000.0,
        positions=None,
    )


def _futures_config(dry_run: bool = False) -> ExecutionConfig:
    return ExecutionConfig(
        client_type="futures",
        dry_run=dry_run,
        order_timeout_seconds=30,
        max_retries=3,
        leverage_ratio=3.0,
        margin_mode="ISOLATED",
    )


def _mock_client() -> AsyncMock:
    client = AsyncMock()
    client.get_symbol_info.return_value = _sample_symbol_info()
    client.get_position_info.return_value = None
    client.account_info.return_value = _sample_account_info()
    client.fetch_book_ticker.return_value = _empty_book_ticker()
    return client


def _buy_leg(
    symbol: str = "BTCUSDT", quantity: float = 0.5, price: float = 50000.0
) -> TradeLeg:
    return TradeLeg(
        symbol=symbol,
        side="BUY",
        quantity=quantity,
        price=price,
    )


def _counter_value(side: str, symbol: str) -> float:
    """Read the current value of the dry-run counter (or 0.0 if unset)."""
    value = REGISTRY.get_sample_value(
        EXECUTION_DRY_RUN_TOTAL, {"side": side, "symbol": symbol}
    )
    return float(value) if value is not None else 0.0


# ---------------------------------------------------------------------------
# ExecutionConfig.dry_run field
# ---------------------------------------------------------------------------


class TestExecutionConfigDryRun:
    def test_dry_run_default_is_false(self):
        """The new field defaults to False (current real-live default)."""
        cfg = ExecutionConfig()
        assert cfg.dry_run is False

    @pytest.mark.parametrize(
        "env_value,expected",
        [
            ("true", True),
            ("false", False),
            ("True", True),
        ],
    )
    def test_dry_run_env_var_binds(self, monkeypatch, env_value, expected):
        """``EXECUTION__DRY_RUN`` binds via ``Settings.env_nested_delimiter``."""
        monkeypatch.setenv("EXECUTION__DRY_RUN", env_value)
        settings = Settings()
        assert settings.execution.dry_run is expected

    def test_dry_run_env_var_unset_defaults_to_false(self, monkeypatch):
        """When ``EXECUTION__DRY_RUN`` is unset, the field is False (default)."""
        monkeypatch.delenv("EXECUTION__DRY_RUN", raising=False)
        settings = Settings()
        assert settings.execution.dry_run is False

    def test_dry_run_yaml_binding(self, tmp_path, monkeypatch):
        """``execution: {dry_run: true}`` in YAML binds to ``Settings.execution.dry_run``."""  # noqa: E501
        monkeypatch.delenv("EXECUTION__DRY_RUN", raising=False)
        yaml_path = tmp_path / "settings.yaml"
        yaml_path.write_text(yaml.safe_dump({"execution": {"dry_run": True}}))
        settings = Settings.from_yaml(yaml_path)
        assert settings.execution.dry_run is True


# ---------------------------------------------------------------------------
# ExchangeExecutionEngine dry-run wiring
# ---------------------------------------------------------------------------


class TestExchangeExecutionEngineDryRun:
    @pytest.mark.asyncio
    async def test_execute_leg_short_circuits_on_dry_run_true(self):
        """``_execute_leg`` short-circuits to ``_execute_leg_dry_run`` when flag is on.

         Verifies no real ``place_order`` / ``set_leverage`` / ``set_margin_type``
         / ``_poll_order_status`` calls fire, and that the fabricated ``Order`` has
         expected shape (``DRYRUN-<uuid>`` prefix, ``FILLED`` status, calibrated
         ``filled_qty`` + ``avg_price``). The bookTicker pull fires but returns
         an empty ticker (no bid/ask) so ``leg.price`` is used as the fill price.
        """
        client = _mock_client()
        engine = ExchangeExecutionEngine(
            client=client, config=_futures_config(dry_run=True)
        )
        leg = _buy_leg(quantity=0.5, price=50000.0)

        before = _counter_value("BUY", "BTCUSDT")
        result = await engine._execute_leg(leg, idx=0)

        client.place_order.assert_not_called()
        client.set_leverage.assert_not_called()
        client.set_margin_type.assert_not_called()
        client.fetch_order.assert_not_called()
        client.fetch_book_ticker.assert_awaited_once_with(symbol="BTCUSDT")

        assert result.status == "FILLED"
        assert result.filled_qty == 0.5
        assert result.avg_price == 50000.0
        assert result.symbol == "BTCUSDT"
        assert result.side == "BUY"
        assert result.order_id is not None
        assert result.order_id.startswith("DRYRUN-")
        assert result.latency_ms >= 1
        assert result.commission > 0.0

        after = _counter_value("BUY", "BTCUSDT")
        assert after - before == pytest.approx(1.0)

    @pytest.mark.asyncio
    async def test_execute_leg_runs_real_path_on_dry_run_false(self):
        """Regression: ``_execute_leg`` runs the real path when ``dry_run=False``."""
        client = _mock_client()
        placed = Order(
            symbol="BTCUSDT",
            side="BUY",
            qty=0.5,
            order_type="market",
            market="futures",
            order_id="REAL-123",
            status="FILLED",
            filled_qty=0.5,
            avg_price=50000.0,
            commission=10.0,
            latency_ms=100,
        )
        client.place_order.return_value = placed
        client.fetch_order.return_value = placed

        engine = ExchangeExecutionEngine(
            client=client, config=_futures_config(dry_run=False)
        )
        leg = _buy_leg(quantity=0.5, price=50000.0)

        result = await engine._execute_leg(leg, idx=0)

        client.place_order.assert_awaited_once()
        client.set_leverage.assert_awaited()
        client.set_margin_type.assert_awaited()
        assert result.status == "FILLED"
        assert result.order_id == "REAL-123"

    @pytest.mark.asyncio
    async def test_rollback_short_circuits_on_dry_run_true(self, mocker):
        """``_rollback`` short-circuits on ``dry_run=True`` (no real orders to reverse)."""  # noqa: E501
        client = _mock_client()
        warning_mock = mocker.patch("src.execution.exchange.logger.warning")
        engine = ExchangeExecutionEngine(
            client=client, config=_futures_config(dry_run=True)
        )
        stub_order = Order(
            symbol="BTCUSDT",
            side="BUY",
            qty=0.5,
            order_type="market",
            market="futures",
            order_id="DRYRUN-abc",
            status="FILLED",
            filled_qty=0.5,
            avg_price=50000.0,
        )

        await engine._rollback([stub_order], execution_id="exec-1")

        client.place_order.assert_not_called()
        client.fetch_order.assert_not_called()
        assert any(
            "[DRY-RUN] Rollback is a no-op" in str(call.args[0])
            for call in warning_mock.call_args_list
        )

    @pytest.mark.asyncio
    async def test_rollback_runs_real_path_on_dry_run_false(self):
        """Regression: ``_rollback`` runs the real path when ``dry_run=False``."""
        client = _mock_client()
        placed = Order(
            symbol="BTCUSDT",
            side="SELL",
            qty=0.5,
            order_type="market",
            market="futures",
            order_id="REVERSE-123",
            status="FILLED",
            filled_qty=0.5,
            avg_price=50000.0,
        )
        client.place_order.return_value = placed
        client.fetch_order.return_value = placed

        engine = ExchangeExecutionEngine(
            client=client, config=_futures_config(dry_run=False)
        )
        original = Order(
            symbol="BTCUSDT",
            side="BUY",
            qty=0.5,
            order_type="market",
            market="futures",
            order_id="ORIG-1",
            status="FILLED",
            filled_qty=0.5,
            avg_price=50000.0,
        )

        await engine._rollback([original], execution_id="exec-1")

        client.place_order.assert_awaited_once()
        reverse_call = client.place_order.await_args.args[0]
        assert reverse_call.side == "SELL"
        assert reverse_call.symbol == "BTCUSDT"

    def test_startup_banner_logged_when_dry_run_true(self, mocker):
        """Loud ``DRY-RUN MODE IS ACTIVE...`` banner logged at engine ``__init__``."""
        warning_mock = mocker.patch("src.execution.exchange.logger.warning")
        client = _mock_client()
        ExchangeExecutionEngine(client=client, config=_futures_config(dry_run=True))
        assert any(
            "DRY-RUN MODE IS ACTIVE" in str(call.args[0])
            and "EXECUTION__DRY_RUN=true" in str(call.args[0])
            for call in warning_mock.call_args_list
        )

    def test_startup_banner_absent_when_dry_run_false(self, mocker):
        """Regression: the banner is NOT logged when ``dry_run=False``."""
        warning_mock = mocker.patch("src.execution.exchange.logger.warning")
        client = _mock_client()
        ExchangeExecutionEngine(client=client, config=_futures_config(dry_run=False))
        assert not any(
            "DRY-RUN MODE IS ACTIVE" in str(call.args[0])
            for call in warning_mock.call_args_list
        )

    @pytest.mark.asyncio
    async def test_prometheus_counter_increments_on_stubbed_fill(self):
        """The counter increments per stubbed fill and is silent on real fills."""
        client = _mock_client()
        engine = ExchangeExecutionEngine(
            client=client, config=_futures_config(dry_run=True)
        )

        before = _counter_value("SELL", "ETHUSDT")
        leg = TradeLeg(symbol="ETHUSDT", side="SELL", quantity=1.0, price=3000.0)
        await engine._execute_leg_dry_run(leg, idx=0)
        after_one = _counter_value("SELL", "ETHUSDT")
        await engine._execute_leg_dry_run(leg, idx=1)
        after_two = _counter_value("SELL", "ETHUSDT")

        assert after_one - before == pytest.approx(1.0)
        assert after_two - after_one == pytest.approx(1.0)

    @pytest.mark.asyncio
    async def test_dry_run_log_marker_emitted(self, mocker):
        """``[DRY-RUN] Would have placed ...`` log line fires on each stubbed fill."""
        info_mock = mocker.patch("src.execution.exchange.logger.info")
        client = _mock_client()
        engine = ExchangeExecutionEngine(
            client=client, config=_futures_config(dry_run=True)
        )
        leg = _buy_leg(quantity=0.5, price=50000.0)

        await engine._execute_leg_dry_run(leg, idx=0)

        assert any(
            "[DRY-RUN] Would have placed" in str(call.args[0])
            and "BUY" in str(call.args[0])
            and "BTCUSDT" in str(call.args[0])
            for call in info_mock.call_args_list
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "side,expected_price",
        [
            ("BUY", 50001.0),
            ("SELL", 49999.0),
        ],
    )
    async def test_dry_run_fill_price_uses_book_ticker(self, side, expected_price):
        """Fill realism: best ask for BUY, best bid for SELL from the bookTicker pull.

        T-039g: uses ``fetch_book_ticker`` (``/fapi/v1/ticker/bookTicker``)
        — the per-symbol endpoint that returns best bid/ask with no
        ``limit`` parameter. The previous implementation called
        ``fetch_order_book(limit=1)`` against ``/fapi/v1/depth`` which
        rejected ``limit=1`` with ``-4021`` and poisoned the circuit
        breaker on every dry-run fill.
        """
        client = _mock_client()
        client.fetch_book_ticker.return_value = {
            "symbol": "BTCUSDT",
            "bid_price": "49999.0",
            "bid_qty": "1.0",
            "ask_price": "50001.0",
            "ask_qty": "1.0",
        }
        engine = ExchangeExecutionEngine(
            client=client, config=_futures_config(dry_run=True)
        )
        leg = TradeLeg(
            symbol="BTCUSDT",
            side=side,
            quantity=0.5,
            price=50000.0,
        )

        result = await engine._execute_leg_dry_run(leg, idx=0)

        client.fetch_book_ticker.assert_awaited_once_with(symbol="BTCUSDT")
        client.fetch_order_book.assert_not_called()
        assert result.avg_price == pytest.approx(expected_price)

    @pytest.mark.asyncio
    async def test_dry_run_falls_back_to_leg_price_on_book_failure(self):
        """If the bookTicker pull raises, fill price falls back to ``leg.price``."""
        client = _mock_client()
        client.fetch_book_ticker.side_effect = RuntimeError("rate limit")
        engine = ExchangeExecutionEngine(
            client=client, config=_futures_config(dry_run=True)
        )
        leg = _buy_leg(quantity=0.5, price=50000.0)

        result = await engine._execute_leg_dry_run(leg, idx=0)

        assert result.avg_price == 50000.0
        assert result.status == "FILLED"


# ---------------------------------------------------------------------------
# Paper engine unaffected by the flag (T-039b pre-flight pin)
# ---------------------------------------------------------------------------


class TestPaperEngineUnaffected:
    """ADR-015 D5: ``PaperExecutionEngine`` is unaffected by ``dry_run``; the
    pre-flight grep ``rg "dry_run" src/execution/paper.py`` must return 0.
    The flag is a no-op for paper (its fills are already simulated).
    """

    def test_paper_engine_source_has_no_dry_run_references(self):
        paper_path = (
            Path(__file__).resolve().parents[2] / "src" / "execution" / "paper.py"
        )
        text = paper_path.read_text()
        assert "dry_run" not in text, (
            "src/execution/paper.py must not reference dry_run (T-039b pre-flight; "
            "ADR-015 D5; the paper engine is unaffected by the flag)."
        )

    def test_paper_engine_constructs_with_dry_run_true(self):
        """``PaperExecutionEngine`` accepts ``ExecutionConfig(dry_run=True)``."""
        config = ExecutionConfig(execution_mode="paper", dry_run=True)
        engine = PaperExecutionEngine(config=config)
        assert engine.config.dry_run is True
