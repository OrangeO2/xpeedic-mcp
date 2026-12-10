from importlib import import_module
from pathlib import Path

import numpy as np

from xpeedic_mcp.parsers.touchstone import Network


def save_plot(network: Network, output: Path) -> None:
    try:
        figure = import_module("matplotlib.figure").Figure(figsize=(7.2, 4.3), layout="constrained")
        canvas = import_module("matplotlib.backends.backend_agg").FigureCanvasAgg(figure)
    except ModuleNotFoundError as exc:
        raise ValueError("PNG output requires the viz extra (uv sync --extra viz)") from exc
    axis = figure.subplots()
    traces = [(0, "S11"), (1, "S21")] if network.ports > 1 else [(0, "S11")]
    for row, name in traces:
        magnitude = np.abs(network.s[:, row, 0])
        axis.plot(network.frequency / 1e9, 20 * np.log10(np.maximum(magnitude, 1e-15)), label=name)
    axis.set(xlabel="Frequency (GHz)", ylabel="Magnitude (dB)")
    axis.grid(alpha=0.25)
    axis.legend()
    with output.open("xb") as file:
        canvas.print_png(file)
