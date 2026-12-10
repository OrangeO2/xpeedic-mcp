import asyncio
import ctypes
import math
import os
import shutil
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from xpeedic_mcp.config import Settings
from xpeedic_mcp.core.discovery import discover
from xpeedic_mcp.core.process import run_process, solver_environment
from xpeedic_mcp.core.sandbox import Workspace
from xpeedic_mcp.core.text import read_text
from xpeedic_mcp.models import Cavity, Sweep
from xpeedic_mcp.parsers.eigen_results import read_eigen_results
from xpeedic_mcp.parsers.netlist import inspect_netlist, prepare_netlist, spice_number
from xpeedic_mcp.parsers.touchstone import compare, merge, read_touchstone, write_touchstone
from xpeedic_mcp.parsers.vtu_field import read_field

pytestmark = [
    pytest.mark.xpeedic,
    pytest.mark.skipif(sys.platform != "win32", reason="Windows solvers"),
]


@pytest.fixture
def local_reference() -> Path:
    value = os.getenv("XPEEDIC_MCP_TEST_REFERENCE")
    if not value:
        pytest.skip("Set XPEEDIC_MCP_TEST_REFERENCE to run the local, read-only course-data checks")
    path = Path(value).resolve(strict=True)
    assert path.is_dir()
    return path


def _server_parameters(workspace: Path, read_only: Path | None = None) -> StdioServerParameters:
    roots = [str(workspace)]
    if read_only is not None:
        roots.append(str(read_only))
    environment = {
        "XPEEDIC_MCP_ALLOWED_DIRS": os.pathsep.join(roots),
        "XPEEDIC_MCP_READ_ONLY_DIRS": str(read_only) if read_only else "",
        "XPEEDIC_MCP_MAX_CORES": "1",
        "XPEEDIC_MCP_MAX_CONCURRENT_JOBS": "1",
        "XPEEDIC_MCP_TIMEOUT": "35",
    }
    for key in ("XPEEDIC_MCP_XPEEDIC_ROOT", "XPEEDIC_ROOT", "XPDLMD_LICENSE_FILE"):
        if value := os.getenv(key):
            environment[key] = value
    return StdioServerParameters(
        command=sys.executable, args=["-m", "xpeedic_mcp.server"], env=environment
    )


def _vendor_windows() -> set[tuple[int, int]]:
    user = ctypes.WinDLL("user32")
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    found: set[tuple[int, int]] = set()
    names = {
        "xds.exe", "xeds.exe", "xspice.exe", "momsolver.exe", "fem3d.exe", "femmesher.exe",
        "fem3dmesher.exe",
    }

    @callback
    def visit(window: int, _: int) -> bool:
        if not user.IsWindowVisible(window):
            return True
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(window, ctypes.byref(pid))
        process = kernel.OpenProcess(0x1000, False, pid)
        if process:
            try:
                image = ctypes.create_unicode_buffer(32768)
                length = wintypes.DWORD(len(image))
                if kernel.QueryFullProcessImageNameW(process, 0, image, ctypes.byref(length)):
                    if Path(image.value).name.lower() in names:
                        found.add((window, pid.value))
            finally:
                kernel.CloseHandle(process)
        return True

    user.EnumWindows(visit, 0)
    return found


async def _call(session: ClientSession, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    response = await session.call_tool(tool, arguments)
    assert not response.isError, (tool, response.content)
    return response.structuredContent


async def _observe(task: asyncio.Task) -> Any:
    before = _vendor_windows()
    seen = set()
    while not task.done():
        seen.update(_vendor_windows() - before)
        await asyncio.sleep(0.04)
    seen.update(_vendor_windows() - before)
    assert not seen, f"Visible solver or desktop application windows appeared: {seen}"
    return await task


async def _status(session: ClientSession, job_id: str) -> dict[str, Any]:
    async with asyncio.timeout(42):
        while True:
            result = await _call(session, "xpeedic_job_status", {"job_id": job_id})
            if result["state"] not in {"queued", "running"}:
                return result
            await asyncio.sleep(0.15)


async def test_detect_and_probe_real_executables(tmp_path: Path) -> None:
    async with (
        stdio_client(_server_parameters(tmp_path)) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        env = await _call(session, "xpeedic_detect_env", {})
    assert set(env["product_versions"]) == {"XDS", "XEDS"}
    assert set(env["product_versions"].values()) == {"2026.01"}
    installation = discover(Settings.from_env())
    for name, match, argument in [
        ("xspice", "XSPICE", "-v"),
        ("mom", "Mom Solver", "-v"),
        ("fem3d", "FEM3D", "-v"),
        ("mesher", "FEMesher", "-v"),
    ]:
        exe = installation.require(name)
        output = tmp_path / f"{name}.log"
        async with asyncio.timeout(12):
            assert (
                await _observe(
                    asyncio.create_task(
                        run_process(
                            [str(exe), argument],
                            tmp_path,
                            output,
                            solver_environment(exe, tmp_path, 1),
                        )
                    )
                )
                == 0
            )
        assert match.lower() in output.read_text(encoding="utf-8", errors="replace").lower()
        assert Path(env["solvers"][name]["path"]) == exe
    print("Installed release and four headless version commands confirmed")


def test_read_only_course_acceptance(local_reference: Path, tmp_path: Path) -> None:
    workspace = Workspace((tmp_path, local_reference), (local_reference,))
    match_lab = next(local_reference.glob("01_*"))
    layout = read_touchstone(workspace.file(next(match_lab.glob("*/Layout_S_parameters.s2p"))))
    project = next(next(local_reference.glob("XDS_*")).glob("XDS_Example"))
    circuit = read_touchstone(
        workspace.file(project / "Library1/Cell2_Clone/Schematic/Results/Cell2_SP0/Cell2_SP0.s2p")
    )
    comparison = compare(circuit, layout, {"S11": "S22", "S21": "S12"}, [1e9])
    assert comparison["comparison_points"] == 200
    assert layout.reference == (50 + 50j, 50 + 0j)
    assert comparison["traces"]["S11"]["samples"][0]["delta_db"] == pytest.approx(
        -2.260431495, abs=1e-7
    )
    assert comparison["traces"]["S21"]["samples"][0]["delta_db"] == pytest.approx(
        0.532067625, abs=1e-7
    )

    waveguide = next(local_reference.glob("02_*"))
    segments = [
        read_touchstone(workspace.file(path)) for path in sorted(waveguide.glob("*/*/*_d.s2p"))
    ]
    assert len(segments) == 4
    merged, report = merge(segments, step_hz=50e6)
    original = read_touchstone(workspace.file(next(waveguide.glob("Waveguide*.s2p"))))
    assert report["point_count"] == 201 and report["overlap_count"] == 5
    np.testing.assert_array_equal(merged.frequency, original.frequency)
    np.testing.assert_allclose(merged.s, original.s, rtol=0, atol=2e-12)
    assert (
        write_touchstone(merged, workspace.output_file(tmp_path / "verification.s2p"))
        == "touchstone-2.0"
    )

    resonator = next(local_reference.glob("03_*"))
    cavity = Cavity(a_m=0.02286, b_m=0.01016, length_m=0.05)
    eigen = read_eigen_results(workspace.file(next(resonator.glob("*_Results.txt"))), cavity)
    assert eigen["mode_count"] == 5
    assert [mode["analytical_match"]["modes"][0] for mode in eigen["modes"]] == [
        "TE_101",
        "TE_102",
        "TE_103",
        "TE_201",
        "TE_104",
    ]
    assert all(
        abs(m["analytical_match"]["relative_error"]) < 6.4e-5 and abs(m["q_relative_error"]) < 3e-6
        for m in eigen["modes"]
    )

    field = read_field(
        workspace.file(next(waveguide.glob("*/*_EField.vtm"))),
        workspace.file,
        field_selector := "1:1_6.9e+09",
    )
    assert field["block_count"] == 4
    assert field["point_count_in_blocks"] == 1448
    assert field["cell_count_in_blocks"] == 4974
    air, guide, left, right = field["blocks"]
    assert air["fields"][0]["magnitude"]["max"] == 0
    assert guide["fields"][0]["name"] == field_selector
    assert guide["bounds"]["max"] == pytest.approx([0.02286, 0.01016, 0.05])
    assert guide["fields"][0]["magnitude"]["max"] == pytest.approx(4565.2633194, abs=1e-6)
    assert left["bounds"]["min"][2] == 0.0 and right["bounds"]["min"][2] == pytest.approx(0.05)
    print(
        "Port mapping, 201 merged frequency points, five eigenmodes and four compressed VTU blocks verified"
    )


async def test_read_only_fr4_microstrip(local_reference: Path, tmp_path: Path) -> None:
    project = next(local_reference.glob("XDS_*")) / "XDS_Example"
    source = project / "Library1/Cell2_Clone/Schematic/Results/Cell2_SP0/Cell2_SP0.sp"
    async with (
        stdio_client(_server_parameters(tmp_path, local_reference)) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        netlist = await _call(session, "xds_inspect_netlist", {"path": str(source)})
    assert netlist["port_count"] == 2 and netlist["device_count"] == 4
    assert netlist["ports"][1]["reference_ohms"] == {"real": 50, "imag": 50}
    assert [model["type"].lower() for model in netlist["models"]] == ["tml"] * 4
    assert not netlist["includes"]

    paths = Workspace((tmp_path, local_reference), (local_reference,))
    survey = Sweep(start_hz=990e6, stop_hz=1010e6, step_hz=10e6)
    staged = paths.output_file(tmp_path / "microstrip.sp")
    staged.write_text(prepare_netlist(read_text(paths.file(source)), {}, survey), encoding="utf-8")
    checked = inspect_netlist(staged)
    assert checked["models"] == netlist["models"]
    assert checked["sweeps"] == [
        {"name": "sweep1", "start_hz": 990e6, "stop_hz": 1010e6, "step_hz": 10e6}
    ]
    print("FR4 microstrip inspection and isolated sweep rewrite verified")


def _double_stub_theory(stub_delay: float) -> float:
    # Normalized admittance, matched load, and two identical shunt shorted stubs at 1 GHz.
    stub = -1j / math.tan(2 * math.pi * 1e9 * stub_delay)
    y_after_second = 1.0 + stub
    tangent = math.tan(math.pi / 4)
    y_input = (y_after_second + 1j * tangent) / (1 + 1j * y_after_second * tangent) + stub
    return abs((1 - y_input) / (1 + y_input))


async def test_xspice_headless_double_stub(fixtures: Path, tmp_path: Path) -> None:
    source = fixtures / "double_stub.sp"
    stub_delay = spice_number(inspect_netlist(source)["devices"][0]["parameters"]["td"])
    shutil.copyfile(source, tmp_path / "double_stub.sp")
    async with (
        stdio_client(_server_parameters(tmp_path)) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        task = asyncio.create_task(
            _call(
                session,
                "xds_run_xspice",
                {
                    "path": "double_stub.sp",
                    "parameters": {"feed_delay": 25e-12},
                    "freq_points": [1e9],
                },
            )
        )
        result = await _observe(task)
        logs = await _call(
            session, "xpeedic_job_logs", {"job_id": result["job_id"], "tail_lines": 8}
        )
    print(
        "XSPICE",
        result["state"],
        result["exit_code"],
        result["error"],
        "license diagnostic:",
        _licensing_evidence(logs, result),
    )
    assert result["state"] == "succeeded", (
        f"{result['error']}; license diagnostic: {_licensing_evidence(logs, result)}"
    )
    assert Path(result["run_dir"]).is_relative_to(tmp_path / ".xpeedic_mcp_runs")
    assert result["result"]["matching_minimum"]["frequency_hz"] == pytest.approx(1e9)
    params = result["result"]["network"]["samples"][0]["s"]
    theory = _double_stub_theory(stub_delay)
    print(
        f"XSPICE {result['elapsed_seconds']:.3f}s at 1 GHz, "
        f"|S11|={params['S11']['magnitude']:.10g} (analytic {theory:.10g}), "
        f"S11={params['S11']['db']:.5f} dB, |S21|={params['S21']['magnitude']:.10g}"
    )
    assert params["S11"]["magnitude"] == pytest.approx(theory, abs=2e-5)
    assert params["S21"]["magnitude"] == pytest.approx(1, abs=2e-5)


def _licensing_evidence(logs: dict[str, Any], result: dict[str, Any]) -> str:
    text = " ".join(line for item in logs["lines"] for line in item["tail"])
    text += " ".join(logs["parsed"]["errors"])
    text = text.lower()
    if any(
        term in text
        for term in (
            "no xpeedic license",
            "license file not found",
            "license checkout failed",
            "cannot connect to license",
            "check out feature",
            "licensing error",
            "failed to check out",
            "license server",
            "error checking out",
        )
    ):
        return "checkout or license server diagnostics"
    if "license" in text:
        return "license messages present"
    if "timeout" in str(result.get("error", "")).lower():
        return "timed out before a completed solve"
    return "no explicit licensing message in the log tail"


@pytest.mark.parametrize("kind", ["mom", "fem3d"])
async def test_real_low_core_solver_contract(
    kind: str, local_reference: Path, tmp_path: Path
) -> None:
    if kind == "fem3d":
        cavity = next(local_reference.glob("03_*"))
        name, arguments = (
            "xeds_run_fem3d",
            {
                "config_path": str(next(cavity.glob("*.config"))),
                "overrides": {"cores": 1, "eigen_modes": 1, "max_passes": 2},
            },
        )
    else:
        project = next(next(local_reference.glob("XDS_*")).glob("XDS_Example"))
        mesh = next((project / "Library1/Cell2_Clone_Clone/Layout").glob("*/Library1*Layout.dat"))
        name, arguments = (
            "xds_run_mom",
            {
                "mesh_path": str(mesh),
                "stackup_path": str(next((project / "Definitions/Stackup").glob("*.lyr"))),
                "sweep": {"start_hz": 1e9, "stop_hz": 1e9, "points": 1},
                "cores": 1,
            },
        )
    async with (
        stdio_client(_server_parameters(tmp_path, local_reference)) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()

        async def solve() -> dict[str, Any]:
            job = await _call(session, name, arguments)
            return await _status(session, job["job_id"])

        summary = await _observe(asyncio.create_task(solve()))
        logs = await _call(
            session, "xpeedic_job_logs", {"job_id": summary["job_id"], "tail_lines": 20}
        )
    run_dir = Path(summary["run_dir"])
    assert run_dir.is_relative_to(tmp_path)
    assert len(logs["files"]) >= 2, summary
    assert any(
        (("_fem3d.log" if kind == "fem3d" else "momsolver.log") in path.lower())
        for path in logs["files"]
    ), logs
    print(kind, summary["state"], summary["exit_code"], f"{summary['elapsed_seconds']:.3f}s")
    result = summary["result"]
    if kind == "mom":
        if summary["state"] == "failed" and any(
            "failed to check out" in line.lower() and "irissolver with -5 code" in line.lower()
            for line in logs["parsed"]["errors"]
        ):
            assert not list(run_dir.glob("*.s2p"))
            pytest.xfail("Floating license server reports IRISSolver missing (FlexLM -5)")
        assert summary["state"] == "succeeded", (summary, logs["parsed"]["errors"])
        output = Path(result["touchstone_path"])
        assert output.is_relative_to(run_dir) and output.is_file()
        np.testing.assert_array_equal(read_touchstone(output).frequency, [1e9])
    else:
        assert summary["state"] == "succeeded", (summary, logs["parsed"]["errors"])
        output = Path(result["results_path"])
        assert output.is_relative_to(run_dir) and output.is_file()
        [mode] = result["eigenmode"]["modes"]
        assert mode["frequency_hz"]["real"] == pytest.approx(7.20951e9, rel=1e-4)
        assert mode["q_reported"] > 0 and abs(mode["q_relative_error"]) < 3e-6
        print(f"FEM3D eigenmode {mode['frequency_hz']['real'] / 1e9:.5f} GHz, Q={mode['q_reported']}")


async def test_mesher_conversion_contract(fixtures: Path, tmp_path: Path) -> None:
    shutil.copyfile(fixtures / "tetra.bdf", tmp_path / "tetra.bdf")
    async with (
        stdio_client(_server_parameters(tmp_path)) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        accepted = await _call(
            session, "xeds_run_mesher", {"mode": "bdf", "input_path": "tetra.bdf"}
        )
        summary = await _observe(asyncio.create_task(_status(session, accepted["job_id"])))
        log = await _call(
            session, "xpeedic_job_logs", {"job_id": accepted["job_id"], "tail_lines": 10}
        )
    if summary["state"] == "failed":
        assert any(
            "parameters error" in line.lower() for item in log["lines"] for line in item["tail"]
        ), summary
        print("FEMMesher BDF flag was advertised by help and rejected the synthetic tetrahedron")
    else:
        assert summary["state"] == "succeeded" and summary["result"]["mesh_count"] >= 1
