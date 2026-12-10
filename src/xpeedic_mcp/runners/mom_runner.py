from pathlib import Path
from typing import Any

from xpeedic_mcp.core.job_manager import Job
from xpeedic_mcp.core.sandbox import Workspace
from xpeedic_mcp.models import MomSweep
from xpeedic_mcp.parsers.touchstone import read_touchstone, summarize

SIDE_CAR_EXTENSIONS = {".geom", ".iris", ".xtf", ".dpconfig", ".rfm"}


def mom_inputs(paths: Workspace, mesh: str, stackup: str) -> tuple[Path, Path, tuple[Path, ...]]:
    source = paths.file(mesh, ".dat", ".mesh")
    process = paths.file(stackup, ".lyr")
    sidecars = tuple(
        paths.file(p)
        for p in sorted(source.parent.glob(source.stem + ".*"))
        if p.suffix.lower() in SIDE_CAR_EXTENSIONS
    )
    return source, process, sidecars


async def run_mom(
    job: Job,
    exe: Path,
    inputs: tuple[Path, Path, tuple[Path, ...]],
    spec: MomSweep,
    cores: int,
) -> dict[str, Any]:
    mesh, stackup, sidecars = inputs
    directory = job.directory
    for path in (mesh, *sidecars):
        job.paths.copy_file(path, directory / path.name)
    process = directory / "mcp-stackup.lyr"
    job.paths.copy_file(stackup, process)
    logs = directory / "logs"
    logs.mkdir()
    freq = f"{spec.start_hz:.17g}:{spec.stop_hz:.17g}:{spec.points}:{spec.method}"
    await job.execute(
        exe,
        [
            "-b",
            str(directory / mesh.name),
            "-p",
            str(process),
            "-f",
            freq,
            "-mt",
            str(cores),
            "-o",
            str(directory),
            "-log",
            str(logs),
        ],
        directory,
        cores,
    )
    outputs = sorted(directory.glob("*.s2p"))
    if not outputs:
        raise ValueError(
            "MomSolver exited without a two-port Touchstone product. Check mesh and stackup"
        )
    primary = next((path for path in outputs if path.stem == mesh.stem), outputs[0])
    return {
        "touchstone_path": str(primary),
        "network": summarize(read_touchstone(job.paths.file(primary)), None, 1e-6),
    }
