from pathlib import Path

import pytest

from xpeedic_mcp.core.job_manager import Job, Jobs
from xpeedic_mcp.core.sandbox import Workspace
from xpeedic_mcp.models import FemOverrides, MomSweep, Sweep
from xpeedic_mcp.parsers.hermes_config import parse_config
from xpeedic_mcp.parsers.touchstone import read_touchstone
from xpeedic_mcp.runners.fem3d_runner import fem_bundle, run_segmented
from xpeedic_mcp.runners.mom_runner import mom_inputs, run_mom
from xpeedic_mcp.runners.xspice_runner import run_parameter_sweep, xspice_source


async def test_xspice_sweep_adapter(
    fixtures: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = Workspace((tmp_path, fixtures), (fixtures,))
    jobs = Jobs(paths, 1, 5)
    source = xspice_source(fixtures / "double_stub.sp", {"feed_delay": 2e-11}, None)
    prepared = []

    async def solver(self, exe, arguments, cwd, cores):
        assert exe.name == "xspice.exe" and cores == 1
        assert arguments == ["-n", "-b", "-o", "analysis.log", "circuit.sp"]
        prepared.append((cwd / "circuit.sp").read_text())
        paths.copy_file(fixtures / "legacy.s2p", cwd / "circuit.s2p")

    monkeypatch.setattr(Job, "execute", solver)

    async def operation(job: Job):
        return await run_parameter_sweep(
            job,
            Path("xspice.exe"),
            source,
            {"feed_delay": [2e-11, 4e-11], "added": [1, 2]},
            {},
            None,
        )

    entry = jobs.submit("sweep", str(tmp_path), {}, operation)
    result = await jobs.wait(entry.job_id)
    assert result.state == "succeeded", result.error
    assert result.result["completed_cases"] == 4
    assert Path(result.result["sweep_csv"]).read_text().count("\n") == 5
    assert len(set(prepared)) == 4


async def test_mom_adapter(fixtures: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "sim.dat").write_text("Synthetic mesh placeholder")
    (source / "sim.geom").touch()
    (source / "stack.lyr").touch()
    paths = Workspace((tmp_path, fixtures), (source, fixtures))
    inputs = mom_inputs(paths, str(source / "sim.dat"), str(source / "stack.lyr"))
    jobs = Jobs(paths, 1, 5)

    async def solver(self, exe, arguments, cwd, cores):
        assert cwd != source
        flags = dict(zip(arguments[::2], arguments[1::2], strict=True))
        assert Path(flags["-log"]).is_dir() and flags["-f"] == "1000000000:1000000000:1:linear"
        assert Path(flags["-b"]).parent == cwd and (cwd / "sim.geom").exists()
        assert Path(flags["-p"]).suffix == ".lyr" and cores == 1
        paths.copy_file(fixtures / "legacy.s2p", cwd / "sim.s2p")

    monkeypatch.setattr(Job, "execute", solver)

    async def operation(job):
        return await run_mom(
            job, Path("MomSolver.exe"), inputs, MomSweep(start_hz=1e9, stop_hz=1e9, points=1), 1
        )

    accepted = jobs.submit("mom", str(tmp_path), {}, operation)
    result = await jobs.wait(accepted.job_id)
    assert result.state == "succeeded", result.error
    assert result.result["network"]["point_count"] == 3


async def test_fem_segmentation_uses_fresh_bundles(
    fixtures: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = tmp_path / "design"
    original.mkdir()
    (original / "modal.config").write_bytes((fixtures / "modal.config").read_bytes())
    paths = Workspace((tmp_path,), (original,))
    sweep = Sweep(start_hz=1e9, stop_hz=3e9, step_hz=0.5e9)
    overrides = FemOverrides(sweep=sweep)
    with pytest.raises(ValueError, match="material"):
        fem_bundle(paths, str(original / "modal.config"), overrides)
    for name in (
        "modal.material",
        "modal_NetInfo.xml",
        "modal/meshParameters.config",
        "modal/Geometry/finalBody.sat",
    ):
        target = original / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("synthetic input")
    bundle = fem_bundle(paths, str(original / "modal.config"), overrides)
    jobs = Jobs(paths, 1, 5)

    async def solver(self, exe, arguments, cwd, cores):
        assert arguments[:2] == ["-console", "-c"] and cores == 1
        config = Path(arguments[2])
        assert config.parent == cwd and (cwd / "modal/Geometry/finalBody.sat").is_file()
        region = parse_config(config.read_text()).regions[0]
        first, last, step = [
            round(region[key] * 1e9) for key in ("start_ghz", "stop_ghz", "step_ghz")
        ]
        data = [
            "# Hz S RI R 50",
            *(f"{f} .1 0 .5 0 .5 0 .1 0" for f in range(first, last + 1, step)),
        ]
        (cwd / "modal_d.s2p").write_text("\n".join(data) + "\n", encoding="ascii")

    monkeypatch.setattr(Job, "execute", solver)

    async def operation(job):
        return await run_segmented(
            job, Path("FEM3D.exe"), bundle, overrides, list(sweep.segments(3)), 1e-6, None
        )

    accepted = jobs.submit("fem", str(tmp_path), {}, operation)
    result = await jobs.wait(accepted.job_id)
    assert result.state == "succeeded", result.error
    assert result.result["segment_count"] == 2
    assert len(read_touchstone(Path(result.result["touchstone_path"])).frequency) == 5
    assert (original / "modal.config").read_bytes() == (fixtures / "modal.config").read_bytes()
