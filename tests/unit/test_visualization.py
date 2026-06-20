import io

import pytest

from src.utils.visualization import draw_bar_chart, draw_pie_chart


class TestDrawPieChart:
    def test_returns_buffer_with_valid_data(self):
        buf = draw_pie_chart({"Profit": 10.0, "Loss": 5.0}, title="PnL")
        assert isinstance(buf, io.BytesIO)
        assert buf.read(8) == b"\x89PNG\r\n\x1a\n"

    def test_returns_none_on_empty_data(self):
        assert draw_pie_chart({}, title="Empty") is None

    def test_returns_none_when_all_values_zero(self):
        assert (
            draw_pie_chart({"Profit": 0.0, "Loss": 0.0}, title="Zero")
            is None
        )


class TestDrawBarChart:
    def test_returns_buffer_with_valid_data(self):
        buf = draw_bar_chart(
            {"strategy_a": 1.5, "strategy_b": -0.5},
            title="PnL",
            xlabel="PnL",
            ylabel="Strategy",
        )
        assert isinstance(buf, io.BytesIO)
        assert buf.read(8) == b"\x89PNG\r\n\x1a\n"

    def test_returns_none_on_empty_data(self):
        assert (
            draw_bar_chart(
                {}, title="Empty", xlabel="PnL", ylabel="Strategy"
            )
            is None
        )

    @pytest.mark.parametrize("xticklabels", [None, []])
    def test_uses_xticklabels_when_provided(self, xticklabels):
        buf = draw_bar_chart(
            {"a": 1.0, "b": -2.0},
            title="T",
            xlabel="x",
            ylabel="y",
            xticklabels=xticklabels or ["alpha", "beta"],
        )
        assert isinstance(buf, io.BytesIO)
