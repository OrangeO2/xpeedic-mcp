import asyncio
import csv
import re
from itertools import product
from pathlib import Path
from typing import Any

from xpeedic_mcp.core.job_manager import Job
from xpeedic_mcp.core.text import read_text
from xpeedic_mcp.models import Sweep
from xpeedic_mcp.parsers.netlist import prepare_netlist
from xpeedic_mcp.parsers.solver_log import parse_log, tail
from xpeedic_mcp.parsers.touchstone import matching_minimum, read_touchstone, summarize


async def run_xspice(
    job: Job,
    exe: Path,
    source: str,
    directory: Path,
    parameters: dict[str, float],
    sweep: Sweep | None,
    points: list[float] | None,
    *,
    metrics_only: bool = False,
) -> dict[str, Any]:
    text = prepare_netlist(source, parameters, sweep)
    (directory / "circuit.sp").write_text(text, encoding="utf-8")
    await job.execute(exe, ["-n", "-b", "-o", "analysis.log", "circuit.sp"], directory, 1)
    logs = [directory / name for name in ("mcp-console.log", "analysis.log", "circuit.log")]
    diagnostics = parse_log([line for path in logs if path.is_file() for line in tail(path, 1000)])
    if diagnostics["errors"]:
        raise ValueError("XSPICE reported errors. Read the job logs for details")
    candidates = await asyncio.to_thread(
        lambda: sorted(
            path for path in directory.iterdir() if re.fullmatch(r"\.s\d+p", path.suffix.lower())
        )
    )
    if len(candidates) != 1:
        raise ValueError(
            "Expected one XSPICE Touchstone output. Enable out_ts_file and run a .sp analysis"
        )
    path = job.paths.file(candidates[0])
    network = read_touchstone(path)
    result: dict[str, Any] = {
        "touchstone_path": str(path),
        "matching_minimum": matching_minimum(network),
        "converged": diagnostics["converged"] is not False,
    }
    if not metrics_only:
        result["network"] = summarize(network, points, 1e-6)
    return result


def xspice_source(path: Path, parameters: dict[str, float], sweep: Sweep | None) -> str:
    text = read_text(path)
    prepare_netlist(text, parameters, sweep)
    return text


async def run_parameter_sweep(
    job: Job,
    exe: Path,
    source: str,
    axes: dict[str, list[float]],
    parameters: dict[str, float],
    sweep: Sweep | None,
) -> dict[str, Any]:
    fields = ["frequency_hz", "s11_db", "return_loss_db", "insertion_loss_db", "touchstone_path"]
    output = job.directory / "sweep.csv"
    preview: list[dict[str, Any]] = []
    with output.open("x", encoding="utf-8", newline="") as table:
        writer = csv.DictWriter(table, fieldnames=[*(f"param_{key}" for key in axes), *fields])
        writer.writeheader()
        for index, values in enumerate(product(*axes.values()), start=1):
            case = job.directory / f"case-{index:03d}"
            case.mkdir()
            selected = dict(zip(axes, values, strict=True))
            computed = await run_xspice(
                job, exe, source, case, {**parameters, **selected}, sweep, None, metrics_only=True
            )
            writer.writerow(
                {
                    **{f"param_{key}": value for key, value in selected.items()},
                    **computed["matching_minimum"],
                    "touchstone_path": computed["touchstone_path"],
                }
            )
            table.flush()
            if len(preview) < 12:
                preview.append({"parameters": selected, **computed})
            job.summary.result = {
                "completed_cases": index,
                "sweep_csv": str(output),
                "preview": preview,
            }
            job.write()
    return job.summary.result
