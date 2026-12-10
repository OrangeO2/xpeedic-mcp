import math
import os
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from pydantic import Field, FiniteFloat

from xpeedic_mcp.core.discovery import Installation
from xpeedic_mcp.core.job_manager import Job, Jobs
from xpeedic_mcp.models import (
    FrequencyPoints,
    JobAccepted,
    JobSummary,
    MomSweep,
    ParameterName,
    ParameterValues,
    PathArgument,
    Sweep,
)
from xpeedic_mcp.parsers.netlist import inspect_netlist
from xpeedic_mcp.runners.mom_runner import mom_inputs, run_mom
from xpeedic_mcp.runners.xspice_runner import run_parameter_sweep, run_xspice, xspice_source
from xpeedic_mcp.tools.projects import CREATES, READ_ONLY

Axis = Annotated[list[FiniteFloat], Field(min_length=1, max_length=64)]
Cores = Annotated[int, Field(ge=1)]


def check_cores(cores: int, configured: int) -> None:
    limit = min(configured, os.cpu_count() or 1)
    if cores > limit:
        raise ValueError(f"cores must not exceed this server's limit ({limit})")


def register(mcp: FastMCP, install: Installation, jobs: Jobs, max_cores: int) -> None:
    paths = jobs.paths

    @mcp.tool(annotations=READ_ONLY)
    def xds_inspect_netlist(path: PathArgument) -> dict[str, Any]:
        """Inspect XSPICE ports, reference impedance, parameters, devices and sweep cards."""
        return inspect_netlist(paths.file(path, ".sp", ".cir", ".spi"))

    @mcp.tool(annotations=CREATES)
    async def xds_run_xspice(
        path: PathArgument,
        parameters: ParameterValues | None = None,
        sweep: Sweep | None = None,
        freq_points: FrequencyPoints | None = None,
        workspace: PathArgument | None = None,
    ) -> JobSummary:
        """Run a self-contained XSPICE netlist in batch mode and wait for a compact result."""
        netlist = paths.file(path, ".sp", ".cir", ".spi")
        values = parameters or {}
        text = xspice_source(netlist, values, sweep)
        exe = install.require("xspice")

        async def run(job: Job) -> dict[str, Any]:
            return await run_xspice(job, exe, text, job.directory, values, sweep, freq_points)

        accepted = jobs.submit(
            "xspice",
            workspace,
            {
                "path": str(netlist),
                "parameters": values,
                "sweep": sweep.model_dump() if sweep else None,
            },
            run,
        )
        return await jobs.wait(accepted.job_id)

    @mcp.tool(annotations=CREATES)
    async def xds_param_sweep(
        path: PathArgument,
        axes: Annotated[dict[ParameterName, Axis], Field(min_length=1, max_length=2)],
        parameters: ParameterValues | None = None,
        sweep: Sweep | None = None,
        workspace: PathArgument | None = None,
    ) -> JobAccepted:
        """Queue a one- or two-dimensional SPICE parameter sweep and save a result CSV."""
        netlist = paths.file(path, ".sp", ".cir", ".spi")
        base = parameters or {}
        axis_names = {name.lower() for name in axes}
        if len(axes) != len(axis_names) or axis_names.intersection(name.lower() for name in base):
            raise ValueError("Use distinct parameter names for fixed parameters and sweep axes")
        if math.prod(map(len, axes.values())) > 128:
            raise ValueError("A sweep may contain at most 128 combinations")
        text = xspice_source(
            netlist, {**base, **{key: axis[0] for key, axis in axes.items()}}, sweep
        )
        exe = install.require("xspice")

        async def run(job: Job) -> dict[str, Any]:
            return await run_parameter_sweep(job, exe, text, axes, base, sweep)

        return jobs.submit(
            "xspice_sweep",
            workspace,
            {
                "path": str(netlist),
                "axes": axes,
                "parameters": base,
                "sweep": sweep.model_dump() if sweep else None,
            },
            run,
        )

    @mcp.tool(annotations=CREATES)
    async def xds_run_mom(
        mesh_path: PathArgument,
        stackup_path: PathArgument,
        sweep: MomSweep,
        cores: Cores = 1,
        workspace: PathArgument | None = None,
    ) -> JobAccepted:
        """Queue a MoM solve from a prepared mesh file, its sidecars and a LYR stackup."""
        check_cores(cores, max_cores)
        inputs = mom_inputs(paths, mesh_path, stackup_path)
        exe = install.require("mom")

        async def run(job: Job) -> dict[str, Any]:
            return await run_mom(job, exe, inputs, sweep, cores)

        return jobs.submit(
            "mom",
            workspace,
            {
                "mesh": str(inputs[0]),
                "stackup": str(inputs[1]),
                "sweep": sweep.model_dump(),
                "cores": cores,
            },
            run,
        )
