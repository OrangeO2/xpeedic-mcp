import base64
import math
import struct
import zlib
from pathlib import Path

import numpy as np
import pytest

from xpeedic_mcp.core.sandbox import Workspace
from xpeedic_mcp.core.text import read_text
from xpeedic_mcp.models import Cavity, FemOverrides, Sweep
from xpeedic_mcp.parsers.eigen_results import read_eigen_results
from xpeedic_mcp.parsers.hermes_config import (
    inspect_config,
    parse_config,
    parse_status,
    render_config,
)
from xpeedic_mcp.parsers.netlist import inspect_netlist, prepare_netlist, spice_number
from xpeedic_mcp.parsers.solver_log import parse_log, tail
from xpeedic_mcp.parsers.touchstone import (
    compare,
    merge,
    read_touchstone,
    summarize,
    write_touchstone,
)
from xpeedic_mcp.parsers.vtu_field import read_field

GHZ = 1_000_000_000


def test_touchstone_units_and_orders(fixtures: Path) -> None:
    legacy = read_touchstone(fixtures / "legacy.s2p")
    vendor = read_touchstone(fixtures / "vendor_order.s2p")
    assert legacy.s[1, 0, 0] == pytest.approx(-0.1)
    assert legacy.s[1, 1, 0] == pytest.approx(0.7)
    assert vendor.s[1, 0, 1] == pytest.approx(0.7)
    assert vendor.s[1, 1, 0] == pytest.approx(0.4)
    assert vendor.reference == (44 - 8j, 53 + 17j)
    result = summarize(legacy, [0.9 * GHZ], 1e-6)
    assert result["samples"][0]["s"]["S11"]["db"] == pytest.approx(-20)
    assert result["samples"][0]["s"]["S11"]["vswr"] == pytest.approx(1.1 / 0.9)
    assert not result["reciprocal"]
    assert result["passive"]
    assert result["matching_minimum"]["frequency_hz"] == GHZ
    assert summarize(vendor, [GHZ], 1e-6)["samples"][0]["s"]["S11"]["vswr"] is None
    paired = compare(legacy, vendor, {"S11": "S22", "S21": "S12"}, [0.9 * GHZ, GHZ])
    assert paired["traces"]["S11"]["max_complex_abs_error"] < 1e-15
    assert paired["traces"]["S21"]["max_complex_abs_error"] < 1e-7
    assert not paired["traces"]["S11"]["reference_match"]
    assert paired["traces"]["S21"]["samples"][0]["delta_db"] == pytest.approx(0)


def test_touchstone_merge_roundtrip_and_refusals(fixtures: Path, tmp_path: Path) -> None:
    low = read_touchstone(fixtures / "segment_low.s2p")
    high = read_touchstone(fixtures / "segment_high.s2p")
    network, report = merge([high, low])
    assert report == {
        "point_count": 3,
        "start_hz": 8e8,
        "stop_hz": 1e9,
        "step_hz": 1e8,
        "overlap_count": 1,
        "max_overlap_error": 0,
    }
    output = tmp_path / "merged.s2p"
    assert write_touchstone(network, output) == "touchstone-2.0"
    written = read_touchstone(output)
    assert written.reference == (50, 50)
    np.testing.assert_array_equal(written.frequency, network.frequency)
    np.testing.assert_array_equal(written.s, network.s)
    with pytest.raises(FileExistsError):
        write_touchstone(network, output)
    other = tmp_path / "other.s2p"
    body = read_text(fixtures / "segment_high.s2p")
    other.write_text(body.replace("900 -20 0 -2", "900 -20 0 -3"), encoding="ascii")
    with pytest.raises(ValueError, match="Overlap"):
        merge([low, read_touchstone(other)])
    other.write_text(body.replace("\n900 ", "\n925 "), encoding="ascii")
    with pytest.raises(ValueError, match="steps"):
        merge([low, read_touchstone(other)])
    other.write_text(body.replace("\n900 ", "\n1100 "), encoding="ascii")
    with pytest.raises(ValueError, match="increasing"):
        read_touchstone(other)


def test_touchstone_undefined_reference_and_singular_value(fixtures: Path, tmp_path: Path) -> None:
    path = tmp_path / "native.s2p"
    path.write_text("# Hz S RI R\n1000000000 .8 0 .8 0 .8 0 .8 0\n", encoding="ascii")
    native = read_touchstone(path)
    assert native.reference is None
    assert not summarize(native, None, 1e-6)["passive"]
    with pytest.raises(ValueError, match="known references"):
        write_touchstone(native, tmp_path / "unspecified.s2p")
    network, _ = merge([native], reference_ohms=62)
    assert network.reference == (62, 62)
    vendor = read_touchstone(fixtures / "vendor_order.s2p")
    out = tmp_path / "complex.s2p"
    assert write_touchstone(vendor, out) == "xpeedic-complex-reference"
    assert read_touchstone(out).reference == vendor.reference


def test_netlist_analysis_and_overrides(fixtures: Path) -> None:
    source = fixtures / "double_stub.sp"
    net = inspect_netlist(source)
    assert net["port_count"] == 2 and net["device_count"] == 4
    assert net["ports"][1]["reference_ohms"] == {"real": 50, "imag": 0}
    assert net["sweeps"][0]["step_hz"] == pytest.approx(1e7)
    grid = Sweep(start_hz=0.9 * GHZ, stop_hz=1.1 * GHZ, step_hz=0.05 * GHZ)
    text = prepare_netlist(read_text(source), {"FEED_DELAY": 3.75e-11, "unused": 2}, grid)
    assert ".sweepblock frequency_grid 900000000 1100000000 50000000" in text
    assert ".param feed_delay=25p" not in text
    assert ".param unused=2" in text
    scoped = ".title x\n.subckt stage 1 2\n.param foo=3\n.ends stage\n.end\n"
    result = prepare_netlist(scoped, {"FOO": 7}, None)
    assert ".param FOO=7\n.subckt" in result and ".param foo=3" in result
    with pytest.raises(ValueError, match="pattern"):
        prepare_netlist(".title x\n.end", {"p\n.control": 1}, None)
    with pytest.raises(ValueError, match="batch card"):
        prepare_netlist(".title x\n.control\nshell not-allowed\n.endc\n.end", {}, None)
    with pytest.raises(ValueError, match="batch card"):
        prepare_netlist(".title x\n.include ../../outside.sp\n.end", {}, None)


def test_original_double_stub_theoretical_frequency(fixtures: Path) -> None:
    netlist = inspect_netlist(fixtures / "double_stub.sp")
    delays = [spice_number(device["parameters"]["td"]) for device in netlist["devices"][:3]]

    def reflection(frequency: float) -> float:
        left, spacing, right = [2 * math.pi * frequency * delay for delay in delays]
        admittance = 1 - 1j / math.tan(right)
        tangent = math.tan(spacing)
        admittance = (admittance + 1j * tangent) / (1 + 1j * admittance * tangent)
        admittance -= 1j / math.tan(left)
        return abs((1 - admittance) / (1 + admittance))

    assert reflection(1e9) < 1e-9
    assert min(range(900_000_000, 1_100_000_001, 10_000_000), key=reflection) == 1e9


def test_hermes_config_and_status(fixtures: Path) -> None:
    path = fixtures / "modal.config"
    assert inspect_config(path)["mode"] == "Modal"
    status = parse_status(fixtures / "modal.status")
    assert status["mesh_checkpoint"] == "mesh_iter08.dat" and status["header_codes"][:3] == [
        2,
        4,
        1,
    ]
    original = parse_config(read_text(path))
    grid = Sweep(start_hz=1e9, stop_hz=3e9, step_hz=0.5e9)
    segments = list(grid.segments(3))
    assert [(s.start_hz, s.stop_hz) for s in segments] == [(1e9, 2e9), (2.5e9, 3e9)]
    config = render_config(original, FemOverrides(cores=1, sweep=segments[1], max_passes=4))
    updated = parse_config(config)
    assert updated.regions == [
        {"method": "LINEARSTEP", "start_ghz": 2.5, "stop_ghz": 3, "step_ghz": 0.5}
    ]
    assert updated.directives["FREQ_SWEEP_TYPE"] == "0"
    assert "PORT_NAME Launch" in config
    with pytest.raises(ValueError, match="Eigenmode"):
        render_config(original, FemOverrides(eigen_modes=1))
    eigen = parse_config("EIGEN_ANALYSIS\nEIGEN_NUM_MODES 5\nENABLE_AUTO_MPI\n")
    assert "EIGEN_NUM_MODES 2" in render_config(eigen, FemOverrides(eigen_modes=2))
    assert "ENABLE_AUTO_MPI" not in render_config(eigen, FemOverrides())
    with pytest.raises(ValueError, match="regularly spaced"):
        Sweep(start_hz=1e9, stop_hz=2e9, step_hz=3e8)


def test_eigen_results_and_modes(fixtures: Path) -> None:
    cavity = Cavity(a_m=0.1, b_m=0.06, length_m=0.15)
    data = read_eigen_results(fixtures / "resonator_Results.txt", cavity)
    assert data["lossy"] and data["mode_count"] == 3
    first, second, third = data["modes"]
    assert first["frequency_hz"] == {"real": 1.801529e9, "imag": -250_000}
    assert first["q_recomputed"] == pytest.approx(3603.058)
    assert first["analytical_match"]["modes"] == ["TE_101"]
    assert abs(first["analytical_match"]["relative_error"]) < 1e-5
    assert second["q_recomputed"] == pytest.approx(2497.4)
    assert third["q_recomputed"] is None
    assert len(read_eigen_results(fixtures / "resonator_Results.txt", limit=1)["modes"]) == 1


def test_solver_log(fixtures: Path) -> None:
    result = parse_log(tail(fixtures / "solver.log", 100))
    assert result["solver"] == "FEM3D"
    assert result["status"] == "succeeded" and result["converged"]
    assert result["completed_frequency_points_observed"] == 2
    assert result["mesh_iteration"] == 2 and result["mesh_counts"]["tetra"] == 91
    assert result["delta_f"] == pytest.approx(4e-5) and result["delta_s"] == pytest.approx(0.0015)
    assert result["warning_count"] == 1 and result["progress_percent"] == 40
    assert (
        parse_log(["Simulation finished", "ERROR: failed to load geometry"])["status"] == "failed"
    )

    report = parse_log(
        ["Solver signal: bar progress 62 end", "Finished XSPICE analysis successfully"]
    )
    assert report["progress_percent"] == 62 and report["status"] == "succeeded"
    assert report["diagnostics"] == []


@pytest.mark.parametrize(
    "lines",
    [
        ["[error] Failed to check out feature HLFEMMesher with -5 code."],
        ["Failed to check out HLFEMMesher", "FlexLM error -5"],
        ["Failed to check out HLFEMMesher", "No such feature exists."],
        ["FlexNet Licensing error: -5,147", "Feature: HLFEMMesher"],
    ],
)
def test_hl_mesher_license_diagnostic(lines: list[str]) -> None:
    result = parse_log([*lines, *lines, "surface clean failed!"])
    assert result["status"] == "failed"
    [diagnostic] = result["diagnostics"]
    assert diagnostic["code"] == "mesher_license_feature_missing"
    assert diagnostic["feature"] == "HLFEMMesher" and diagnostic["license_code"] == -5
    assert "surface clean" in diagnostic["message"]
    assert "Solver Advanced > Mesh Advanced" in diagnostic["suggestion"]
    assert "TAU" in diagnostic["suggestion"] and "FEM3DMesher" in diagnostic["suggestion"]


def test_unrelated_mesh_and_license_errors() -> None:
    assert parse_log(["surface clean failed!"])["diagnostics"] == []
    assert parse_log(
        [
            "Failed to check out HLFEMMesher with -4 code",
            "Failed to check out IRISSolver with -5 code",
            "No such feature exists.",
        ]
    )["diagnostics"] == []


def test_ascii_multiblock(fixtures: Path) -> None:
    paths = Workspace((fixtures,))
    result = read_field(fixtures / "field.vtm", paths.file)
    [block] = result["blocks"]
    assert block["name"] == "Example volume"
    assert block["point_count"] == 2 and block["cell_count"] == 1
    assert block["bounds"] == {"min": [0, 1, -2], "max": [3, 5, 2]}
    field, phasor = block["fields"]
    assert field["components"]["x"]["max"] == 6
    assert field["magnitude"]["max"] == 10 and field["components"]["z"]["mean"] == 4
    assert phasor["magnitude"]["max"] == pytest.approx(np.sqrt(25 + 25 + 144))
    assert read_field(fixtures / "field.vtm", paths.file, "phasor")["blocks"][0]["field_count"] == 1


def _vtk_bytes(variant: str) -> bytes:
    points = struct.pack(">6d", -1, 0.25, 3, 8, 4, -3)
    shape = '<VTKFile type="UnstructuredGrid" byte_order="BigEndian" header_type="UInt64"'
    open_grid = '<UnstructuredGrid><Piece NumberOfPoints="2" NumberOfCells="0"><Points>'
    close_grid = "</DataArray></Points></Piece></UnstructuredGrid>"
    if variant == "inline":
        data = base64.b64encode(struct.pack(">Q", len(points)) + points).decode()
        return (
            shape
            + ">"
            + open_grid
            + '<DataArray type="Float64" format="binary">'
            + data
            + close_grid
            + "</VTKFile>"
        ).encode()
    if variant == "compressed":
        shape += ' compressor="vtkZLibDataCompressor"'
        first = zlib.compress(points[:32])
        second = zlib.compress(points[32:])
        header = struct.pack(">5Q", 2, 32, 16, len(first), len(second))
        block = base64.b64encode(header) + base64.b64encode(first + second)
        return (
            (
                shape
                + ">"
                + open_grid
                + '<DataArray type="Float64" format="appended" offset="4">'
                + close_grid
                + '<AppendedData encoding="base64">_AAAA'
            ).encode()
            + block
            + b"</AppendedData></VTKFile>"
        )
    return (
        (
            shape
            + ">"
            + open_grid
            + '<DataArray type="Float64" format="appended" offset="0">'
            + close_grid
            + '<AppendedData encoding="raw">_'
        ).encode()
        + struct.pack(">Q", len(points))
        + points
        + b"</AppendedData></VTKFile>"
    )


@pytest.mark.parametrize("variant", ["inline", "compressed", "raw"])
def test_binary_field_encodings(tmp_path: Path, variant: str) -> None:
    path = tmp_path / "field.vtu"
    path.write_bytes(_vtk_bytes(variant))
    [mesh] = read_field(path, Workspace((tmp_path,)).file)["blocks"]
    assert mesh["bounds"] == {"min": [-1, 0.25, -3], "max": [8, 4, 3]}
    assert mesh["point_count"] == 2


def test_vtm_dependency_is_checked(tmp_path: Path) -> None:
    file = tmp_path / "traverse.vtm"
    file.write_text(
        '<VTKFile type="vtkMultiBlockDataSet"><DataSet file="../other.vtu"/></VTKFile>',
        encoding="ascii",
    )
    with pytest.raises(ValueError, match="references"):
        read_field(file, Workspace((tmp_path,)).file)
