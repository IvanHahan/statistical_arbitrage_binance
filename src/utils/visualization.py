import io

import matplotlib.pyplot as plt


def draw_bar_chart(data: dict, title: str, xlabel: str, ylabel: str) -> None:
    """Draw a bar chart using the provided data."""

    labels = list(data.keys())
    values = list(data.values())

    plt.figure(figsize=(10, 6))
    plt.barh(labels, values, color="skyblue")
    plt.title(title)
    plt.xlabel(ylabel)
    plt.ylabel(xlabel)
    plt.tight_layout()

    buf = io.BytesIO()
    plt.savefig(buf, format="png")
    plt.close()
    buf.seek(0)
    return buf


def draw_pie_chart(data: dict, title: str) -> None:
    """Draw a pie chart using the provided data."""

    labels = list(data.keys())
    sizes = list(data.values())

    plt.figure(figsize=(8, 8))
    plt.pie(sizes, labels=labels, autopct="%1.1f%%", startangle=140)
    plt.title(title)
    plt.axis("equal")  # Equal aspect ratio ensures that pie is drawn as a circle.

    buf = io.BytesIO()
    plt.savefig(buf, format="png")
    plt.close()
    buf.seek(0)
    return buf
