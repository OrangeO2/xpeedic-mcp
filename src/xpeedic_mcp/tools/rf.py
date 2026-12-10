import asyncio
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import Field, FiniteFloat

from xpeedic_mcp.core.sandbox import Workspace
from xpeedic_mcp.models import Cavity, Frequency, FrequencyPoints, PathArgument
from xpeedic_mcp.parsers.eigen_results import read_eigen_results
from xpeedic_mcp.parsers.touchstone import (
    compare,
    merge,
    read_touchstone,
    summarize,
    write_touchstone,
)
from xpeedic_mcp.parsers.vtu_field import ComplexLayout, read_field
from xpeedic_mcp.tools.plot import save_plot
from xpeedic_mcp.tools.projects import CREATES, READ_ONLY

Trace = Literal["S11", "S12", "S21", "S22"]
Tolerance = Annotated[FiniteFloat, Field(ge=0, le=1)]


def register(mcp: FastMCP, paths: Workspace) -> None:
    @mcp.tool(annotations=CREATES)
    async def rf_parse_touchstone(
        path: PathArgument,
        freq_points: FrequencyPoints | None = None,
        tolerance: Tolerance = 1e-6,
        plot_path: PathArgument | None = None,
    ) -> dict[str, Any]:
        """Read S-parameters with optional sampling in Hz and summarize matching and matrix checks."""
        target = paths.file(path)
        plot = paths.output_file(plot_path, ".png") if plot_path is not None else None

        def read() -> dict[str, Any]:
            network = read_touchstone(target)
            result = {"path": str(target), **summarize(network, freq_points, tolerance)}
            if plot is not None:
                save_plot(network, plot)
                result["plot_path"] = str(plot)
            return result

        return await asyncio.to_thread(read)

    @mcp.tool(annotations=READ_ONLY)
    async def rf_compare_touchstone(
        left_path: PathArgument,
        right_path: PathArgument,
        mapping: Annotated[dict[Trace, Trace], Field(min_length=1, max_length=4)] | None = None,
        freq_points: FrequencyPoints | None = None,
    ) -> dict[str, Any]:
        """Compare mapped traces in the common frequency interval, in their native references."""
        left = paths.file(left_path, ".s2p")
        right = paths.file(right_path, ".s2p")

        def read() -> dict[str, Any]:
            return {
                "left_path": str(left),
                "right_path": str(right),
                **compare(
                    read_touchstone(left),
                    read_touchstone(right),
                    dict(mapping.items()) if mapping else {"S11": "S11", "S21": "S21"},
                    freq_points,
                ),
            }

        return await asyncio.to_thread(read)

    @mcp.tool(annotations=CREATES)
    async def rf_merge_touchstone(
        input_paths: Annotated[list[PathArgument], Field(min_length=1, max_length=64)],
        output_path: PathArgument,
        step_hz: Frequency | None = None,
        overlap_tolerance: Tolerance = 1e-6,
        reference_ohms: Frequency | None = None,
    ) -> dict[str, Any]:
        """Validate and merge contiguous sweeps into a new two-port file."""
        files = [paths.file(file, ".s2p") for file in input_paths]
        output = paths.output_file(output_path, ".s2p")

        def combine() -> dict[str, Any]:
            network, data = merge(
                [read_touchstone(file) for file in files],
                overlap_tolerance,
                step_hz,
                reference_ohms,
            )
            dialect = write_touchstone(network, output)
            return {"path": str(output), "format": dialect, **data}

        return await asyncio.to_thread(combine)

    @mcp.tool(annotations=READ_ONLY)
    async def em_parse_eigenmode(
        path: PathArgument,
        cavity: Cavity | None = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 15,
    ) -> dict[str, Any]:
        """Read complex eigenfrequencies, recompute Q and optionally match an ideal rectangular cavity."""
        return await asyncio.to_thread(read_eigen_results, paths.file(path, ".txt"), cavity, limit)

    @mcp.tool(annotations=READ_ONLY)
    async def em_parse_vtu_field(
        path: PathArgument,
        field_name: Annotated[str, Field(max_length=200)] | None = None,
        complex_layout: ComplexLayout = "split",
        max_blocks: Annotated[int, Field(ge=1, le=30)] = 12,
        max_fields: Annotated[int, Field(ge=1, le=30)] = 12,
    ) -> dict[str, Any]:
        """Summarize VTM or VTU geometry and vector fields with bounded block and field selection."""
        return await asyncio.to_thread(
            read_field,
            paths.file(path, ".vtu", ".vtm"),
            paths.file,
            field_name,
            complex_layout,
            max_blocks,
            max_fields,
        )
