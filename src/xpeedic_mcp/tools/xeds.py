from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from xpeedic_mcp.core.discovery import Installation
from xpeedic_mcp.core.job_manager import Job, Jobs
from xpeedic_mcp.models import FemOverrides, Frequency, JobAccepted, PathArgument, Sweep
from xpeedic_mcp.runners.fem3d_runner import (
    MesherMode,
    fem_bundle,
    mesher_inputs,
    run_fem,
    run_mesher,
    run_segmented,
)
from xpeedic_mcp.tools.projects import CREATES
from xpeedic_mcp.tools.rf import Tolerance
from xpeedic_mcp.tools.xds import Cores, check_cores


def register(mcp: FastMCP, install: Installation, jobs: Jobs, max_cores: int) -> None:
    @mcp.tool(annotations=CREATES)
    async def xeds_run_fem3d(
        config_path: PathArgument,
        overrides: FemOverrides | None = None,
        workspace: PathArgument | None = None,
    ) -> JobAccepted:
        """Queue a headless Modal or Eigenmode solve from a prepared Hermes geometry bundle."""
        options = overrides or FemOverrides()
        check_cores(options.cores, max_cores)
        bundle = fem_bundle(jobs.paths, config_path, options)
        exe = install.require("fem3d")

        async def run(job: Job) -> dict[str, Any]:
            return await run_fem(job, exe, bundle, options, job.directory)

        return jobs.submit(
            "fem3d",
            workspace,
            {"config": str(bundle.config), "overrides": options.model_dump()},
            run,
        )

    @mcp.tool(annotations=CREATES)
    async def xeds_run_segmented_sweep(
        config_path: PathArgument,
        sweep: Sweep,
        points_per_segment: Annotated[int, Field(ge=2, le=10001)] = 51,
        cores: Cores = 1,
        overlap_tolerance: Tolerance = 1e-6,
        reference_ohms: Frequency | None = None,
        workspace: PathArgument | None = None,
    ) -> JobAccepted:
        """Queue a discrete Modal sweep, validate every segment grid and merge the resulting S2P."""
        check_cores(cores, max_cores)
        options = FemOverrides(cores=cores, sweep=sweep)
        bundle = fem_bundle(jobs.paths, config_path, options)
        if (sweep.intervals + points_per_segment) // points_per_segment > 64:
            raise ValueError("A segmented sweep may contain at most 64 segments")
        segments = list(sweep.segments(points_per_segment))
        exe = install.require("fem3d")

        async def run(job: Job) -> dict[str, Any]:
            return await run_segmented(
                job, exe, bundle, options, segments, overlap_tolerance, reference_ohms
            )

        return jobs.submit(
            "fem3d_sweep",
            workspace,
            {
                "config": str(bundle.config),
                "cores": cores,
                "sweep": sweep.model_dump(),
                "segment_count": len(segments),
                "reference_ohms": reference_ohms,
                "overlap_tolerance": overlap_tolerance,
            },
            run,
        )

    @mcp.tool(annotations=CREATES)
    async def xeds_run_mesher(
        mode: MesherMode,
        input_path: PathArgument,
        auxiliary_path: PathArgument | None = None,
        workspace: PathArgument | None = None,
    ) -> JobAccepted:
        """Queue a FEMMesher operation on a self-contained geometry or conversion input."""
        inputs = mesher_inputs(jobs.paths, mode, input_path, auxiliary_path)
        exe = install.require("mesher")

        async def run(job: Job) -> dict[str, Any]:
            return await run_mesher(job, exe, mode, inputs)

        return jobs.submit(
            "mesher",
            workspace,
            {
                "mode": mode,
                "input": str(inputs.source),
                "auxiliary": str(inputs.auxiliary) if inputs.auxiliary else None,
            },
            run,
        )
