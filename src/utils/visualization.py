import io
from typing import Optional

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402


def draw_bar_chart(
    data: dict,
    title: str,
    xlabel: str,
    ylabel: str,
    xticklabels: Optional[list] = None,
) -> Optional[io.BytesIO]:
    """Draw a bar chart using the provided data.

    Args:
        data (dict): Data for the bar chart.
        title (str): Title of the chart.
        xlabel (str): Label for the x-axis.
        ylabel (str): Label for the y-axis.
        xticklabels (list, optional): Custom tick labels for the x-axis.

    Returns:
        BytesIO buffer with the PNG, or None if there is nothing to plot.
    """

    if not data:
        return None

    labels = xticklabels if xticklabels is not None else list(data.keys())
    values = list(data.values())

    # If data is a single series, use values directly
    if not isinstance(values[0], list):
        values = [values]
        series_labels = [list(data.keys())[0] if len(data) == 1 else None]
    else:
        series_labels = list(data.keys())

    plt.figure(figsize=(10, max(6, len(labels) * 0.5)))

    # For single series, create horizontal bar chart
    if len(values) == 1:
        colors = ["green" if v >= 0 else "red" for v in values[0]]
        plt.barh(labels, values[0], color=colors)
    else:
        # For multiple series, use grouped bars
        y_pos = range(len(labels))
        for i, (series_label, series_values) in enumerate(zip(series_labels, values)):
            offset = (i - len(values) / 2 + 0.5) * 0.2
            y_positions = [y + offset for y in y_pos]
            plt.barh(y_positions, series_values, height=0.2, label=series_label)
        plt.legend()

    plt.title(title)
    plt.xlabel(xlabel)
    plt.ylabel(ylabel)
    plt.axvline(x=0, color="black", linewidth=0.8, linestyle="-")
    plt.tight_layout()

    buf = io.BytesIO()
    plt.savefig(buf, format="png")
    plt.close()
    buf.seek(0)
    return buf


def draw_pie_chart(data: dict, title: str) -> Optional[io.BytesIO]:
    """Draw a pie chart using the provided data.

    Returns:
        BytesIO buffer with the PNG, or None if there is nothing to plot.
    """

    labels = list(data.keys())
    sizes = list(data.values())

    if not sizes or sum(sizes) == 0:
        return None

    plt.figure(figsize=(8, 8))
    plt.pie(sizes, labels=labels, autopct="%1.1f%%", startangle=140)
    plt.title(title)
    plt.axis("equal")  # Equal aspect ratio ensures that pie is drawn as a circle.

    buf = io.BytesIO()
    plt.savefig(buf, format="png")
    plt.close()
    buf.seek(0)
    return buf
