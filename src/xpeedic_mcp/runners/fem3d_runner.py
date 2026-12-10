import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

import numpy as np

from xpeedic_mcp.core.job_manager import Job
from xpeedic_mcp.core.sandbox import Workspace
from xpeedic_mcp.core.text import read_text
from xpeedic_mcp.models import FemOverrides, Sweep
from xpeedic_mcp.parsers.eigen_results import read_eigen_results
from xpeedic_mcp.parsers.hermes_config import Design, parse_config, render_config
from xpeedic_mcp.parsers.touchstone import merge, read_touchstone, summarize, write_touchstone

MesherMode = Literal["new", "tml", "via", "cable", "hfss", "bdf"]
MESHER_MODES = {
    "new": "-new",
    "tml": "-TMLExpert",
    "via": "-ViaExpert",
    "cable": "-CableExpert",
    "hfss": "-HFSSConvert",
    "bdf": "-BDFConvert",
}
MESH_PACKAGE = {
    ".config",
    ".xml",
    ".sat",
    ".step",
    ".stp",
    ".dat",
    ".material",
    ".mesh3d",
    ".mesh",
    ".msh",
    ".nas",
    ".bdf",
    ".aedt",
    ".cfg",
    ".txt",
}
EXTERNAL_PATH = re.compile(
    r"""(?i)(?:^|[\s"'=>(])(?:[a-z]:[\\/]|\\\\|(?://|/)[a-z0-9_.]|(?:\.\.[\\/]))"""
)


@dataclass(frozen=True)
class FemBundle:
    config: Path
    design: Design
    files: tuple[Path, ...]


def _check_references(path: Path) -> None:
    if path.suffix.lower() in {".config", ".xml", ".material", ".bdf", ".nas", ".lyr"}:
        data = read_text(path)
        if EXTERNAL_PATH.search(data):
            raise ValueError(
                f"Solver input references an absolute path or parent directory: {path.name}"
            )
        if path.suffix.lower() in {".bdf", ".nas"} and re.search(r"(?im)^\s*include\b", data):
            raise ValueError("Use a self-contained BDF/NAS input without INCLUDE")


def fem_bundle(paths: Workspace, config: str, overrides: FemOverrides) -> FemBundle:
    cfg = paths.file(config, ".config")
    model = cfg.parent / cfg.stem
    requirements = (
        cfg.with_suffix(".material"),
        cfg.parent / f"{cfg.stem}_NetInfo.xml",
        model / "meshParameters.config",
        model / "Geometry" / "finalBody.sat",
    )
    files = []
    for requirement in requirements:
        try:
            checked = paths.file(requirement)
        except ValueError as exc:
            raise ValueError(
                f"Hermes exported solver bundle is missing {requirement.relative_to(cfg.parent)}"
            ) from exc
        if not checked.is_relative_to(cfg.parent):
            raise ValueError("Hermes bundle files must resolve inside the config directory")
        files.append(checked)
    if (model / "portref").is_file():
        portref = paths.file(model / "portref")
        if not portref.is_relative_to(model):
            raise ValueError("Hermes portref must resolve inside the model directory")
        files.append(portref)
    for path in (cfg, *files):
        _check_references(path)
    design = parse_config(read_text(cfg))
    render_config(design, overrides)
    return FemBundle(cfg, design, tuple(files))


async def run_fem(
    job: Job,
    exe: Path,
    bundle: FemBundle,
    overrides: FemOverrides,
    directory: Path,
    *,
    discrete_output: bool = False,
) -> dict[str, Any]:
    for path in bundle.files:
        job.paths.copy_file(path, directory / path.relative_to(bundle.config.parent))
    config = directory / bundle.config.name
    config.write_text(render_config(bundle.design, overrides), encoding="utf-8")
    await job.execute(exe, ["-console", "-c", str(config)], directory, overrides.cores)
    if bundle.design.eigenmode:
        output = job.paths.file(directory / f"{config.stem}_Results.txt")
        return {"results_path": str(output), "eigenmode": read_eigen_results(output, limit=10)}
    discrete = directory / f"{config.stem}_d.s2p"
    preferred = (
        discrete if discrete_output and discrete.is_file() else directory / f"{config.stem}.s2p"
    )
    if not preferred.is_file() and discrete.is_file():
        preferred = discrete
    if not preferred.is_file():
        raise ValueError("FEM3D produced no two-port Touchstone file; inspect solver logs")
    output = job.paths.file(preferred)
    result: dict[str, Any] = {"touchstone_path": str(output)}
    if not discrete_output:
        result["network"] = summarize(read_touchstone(output), None, 1e-6)
    return result


async def run_segmented(
    job: Job,
    exe: Path,
    bundle: FemBundle,
    overrides: FemOverrides,
    segments: list[Sweep],
    tolerance: float,
    reference: float | None,
) -> dict[str, Any]:
    networks = []
    trimmed = 0
    for index, sweep in enumerate(segments, start=1):
        directory = job.directory / f"segment-{index:03d}"
        directory.mkdir()
        result = await run_fem(
            job,
            exe,
            bundle,
            overrides.model_copy(update={"sweep": sweep}),
            directory,
            discrete_output=True,
        )
        network = read_touchstone(Path(result["touchstone_path"]))
        grid = sweep.start_hz + np.arange(sweep.intervals + 1) * sweep.step_hz
        atol = sweep.step_hz * 1e-6
        selected = (network.frequency >= sweep.start_hz - atol) & (
            network.frequency <= sweep.stop_hz + atol
        )
        values = network.frequency[selected]
        if len(grid) != len(values) or not np.allclose(grid, values, rtol=0, atol=atol):
            raise ValueError(f"FEM3D output did not cover the configured grid for segment {index}")
        trimmed += len(network.frequency) - len(values)
        networks.append(replace(network, frequency=values, s=network.s[selected]))
        job.summary.result = {"segments_completed": index, "segment_count": len(segments)}
        job.write()
    network, result = merge(networks, tolerance, segments[0].step_hz, reference)
    output = job.directory / "merged.s2p"
    dialect = write_touchstone(network, output)
    return {
        **job.summary.result,
        **result,
        "touchstone_path": str(output),
        "format": dialect,
        "trimmed_solver_points": trimmed,
    }


@dataclass(frozen=True)
class MeshInputs:
    source: Path
    files: tuple[Path, ...]
    auxiliary: Path | None


def mesher_inputs(
    paths: Workspace, mode: MesherMode, source: str, auxiliary: str | None
) -> MeshInputs:
    additional = None
    files: tuple[Path, ...]
    if mode == "hfss":
        path = paths.file(source, ".aedt")
        if auxiliary is None:
            raise ValueError(
                "HFSS conversion requires auxiliary_path pointing to the exported current mesh"
            )
        additional = paths.file(auxiliary)
        if additional.suffix.lower() in {".exe", ".dll", ".bat", ".cmd", ".ps1", ".py"}:
            raise ValueError("Expected a data file for the HFSS current mesh")
        files = (path, additional)
    elif auxiliary is not None:
        raise ValueError("auxiliary_path is only used by the HFSS converter")
    elif mode == "bdf":
        path = paths.file(source, ".bdf", ".nas")
        files = (path,)
    else:
        path = paths.path(source)
        if mode == "new":
            if path.is_file():
                path = paths.file(path, ".config").parent
            path = paths.folder(path)
            try:
                paths.file(path / "meshParameters.config")
                paths.file(path / "Geometry" / "finalBody.sat")
            except ValueError as exc:
                raise ValueError(
                    "Mesher -new requires a model directory with meshParameters.config and Geometry/finalBody.sat"
                ) from exc
        parent = path if path.is_dir() else path.parent
        if not path.exists() or (path.is_file() and path.suffix.lower() not in MESH_PACKAGE):
            raise ValueError("Expected a prepared mesher input file or package directory")
        files = tuple(
            p
            for p in paths.walk_files(parent, reject_links=True)
            if p.suffix.lower() in MESH_PACKAGE or p.name == "portref"
        )
        if not files:
            raise ValueError("Prepared mesher package contains no eligible data files")
    for item in files:
        _check_references(item)
    return MeshInputs(path, files, additional)


async def run_mesher(job: Job, exe: Path, mode: MesherMode, inputs: MeshInputs) -> dict[str, Any]:
    stage = job.directory / "inputs"
    stage.mkdir()
    source, files = inputs.source, inputs.files
    staged: set[Path] = set()
    if mode in {"hfss", "bdf"}:
        path = stage / source.name
        job.paths.copy_file(source, path)
        staged.add(path)
        args = [MESHER_MODES[mode], str(path)]
        if inputs.auxiliary is not None:
            aux = stage / ("mesh-input" + inputs.auxiliary.suffix)
            job.paths.copy_file(inputs.auxiliary, aux)
            staged.add(aux)
            args.append(str(aux))
    else:
        parent = source if source.is_dir() else source.parent
        for item in files:
            target = stage / item.relative_to(parent)
            job.paths.copy_file(item, target)
            staged.add(target)
        args = [MESHER_MODES[mode], str(stage if source.is_dir() else stage / source.name)]
    await job.execute(exe, args, job.directory, 1)
    products = [
        p
        for p in job.paths.walk_files(job.directory)
        if p.suffix.lower() in {".mesh3d", ".msh"} and p not in staged and p.stat().st_size > 0
    ]
    if not products:
        raise ValueError("FEMMesher returned without a new nonempty mesh output")
    return {"mesh_count": len(products), "mesh_paths": [str(p) for p in products[:12]]}
