import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from xpeedic_mcp.core.text import read_text

UNITS = {"HZ": 1, "KHZ": 1e3, "MHZ": 1e6, "GHZ": 1e9}
SECTION = re.compile(r"^\[([^\]]+)]\s*(.*)$")


def parse_impedance(value: str) -> complex:
    text = re.sub(r"\s+", "", value.lower().replace("i", "j").replace("*", ""))
    text = re.sub(r"j(\d+(?:\.\d*)?(?:e[+-]?\d+)?|\.\d+(?:e[+-]?\d+)?)", r"\1j", text)
    result = complex(text)
    if not np.isfinite(result) or result.real <= 0:
        raise ValueError("Reference impedance must be finite with a positive real part")
    return result


@dataclass(frozen=True)
class Network:
    frequency: NDArray[np.float64]
    s: NDArray[np.complex128]
    reference: tuple[complex, ...] | None
    version: str
    source_format: str

    @property
    def ports(self) -> int:
        return self.s.shape[1]


def read_touchstone(path: Path) -> Network:
    extension = re.fullmatch(r"\.s(\d+)p", path.suffix.lower())
    ports = int(extension[1]) if extension else 0
    version, unit, representation, order, matrix = "1.0", "GHZ", "MA", "21_12", "full"
    uniform_ref: complex | None = 50 + 0j
    raw_ref: list[str] = []
    data: list[str] = []
    section = "legacy"
    expected_count = None
    for line in read_text(path).splitlines():
        line = line.partition("!")[0].strip()
        if not line:
            continue
        if line.startswith("#"):
            options = line[1:].upper().split()
            reference_index = options.index("R") if "R" in options else len(options)
            for option in options[:reference_index]:
                if option in UNITS:
                    unit = option
                elif option in {"RI", "MA", "DB"}:
                    representation = option
                elif option != "S":
                    raise ValueError(f"Unsupported Touchstone option: {option}")
            if reference_index < len(options):
                uniform_ref = (
                    parse_impedance(options[reference_index + 1])
                    if len(options) > reference_index + 1
                    else None
                )
            continue
        tag = SECTION.match(line)
        if tag:
            section, value = tag[1].lower(), tag[2]
            if section == "version":
                version = value
                if version not in {"1.0", "2.0", "2.1"}:
                    raise ValueError(f"Unsupported Touchstone version: {version}")
            elif section == "number of ports":
                declared_ports = int(value)
                if ports and declared_ports != ports:
                    raise ValueError("Touchstone extension conflicts with [Number of Ports]")
                ports = declared_ports
            elif section == "number of frequencies":
                expected_count = int(value)
            elif section == "reference":
                raw_ref.extend(value.split())
            elif section == "two-port data order":
                order = value.upper()
            elif section == "matrix format":
                matrix = value.lower()
            elif section == "mixed-mode order":
                raise ValueError("Use a single-ended Touchstone export for mixed-mode networks")
            elif section == "network data":
                data.extend(value.split())
            elif section == "end":
                break
        elif section == "reference":
            raw_ref.extend(line.split())
        elif section in {"legacy", "network data"}:
            data.extend(line.split())

    if not (1 <= ports <= 64) or matrix not in {"full", "lower", "upper"}:
        raise ValueError("Expected 1–64 S-parameter ports and a supported matrix format")
    if ports == 2 and order not in {"21_12", "12_21"}:
        raise ValueError("Unrecognized two-port data order")
    if matrix == "full":
        positions = [(row, col) for row in range(ports) for col in range(ports)]
        if ports == 2 and order == "21_12":
            positions[1:3] = reversed(positions[1:3])
    elif matrix == "lower":
        positions = [(row, col) for row in range(ports) for col in range(row + 1)]
    else:
        positions = [(row, col) for row in range(ports) for col in range(row, ports)]
    columns = len(positions) * 2 + 1
    if not data or len(data) % columns:
        raise ValueError("Incomplete Touchstone network record")
    flat = np.asarray([float(part.replace("D", "E").replace("d", "e")) for part in data])
    values = flat.reshape(-1, columns)
    if expected_count is not None and expected_count != len(values):
        raise ValueError("[Number of Frequencies] does not match the network data")
    frequency = values[:, 0] * UNITS[unit]
    if not np.isfinite(frequency).all() or np.any(frequency < 0) or np.any(np.diff(frequency) <= 0):
        raise ValueError("Touchstone frequencies must be nonnegative and strictly increasing")
    a, b = values[:, 1::2], values[:, 2::2]
    if representation == "RI":
        pairs = a + 1j * b
    else:
        amplitude = np.power(10.0, a / 20) if representation == "DB" else a
        if np.any(amplitude < 0):
            raise ValueError("MA magnitude must be nonnegative")
        pairs = amplitude * np.exp(1j * np.deg2rad(b))
    if not np.isfinite(pairs).all():
        raise ValueError("S-parameters must have finite real and imaginary parts")
    s = np.zeros((len(values), ports, ports), dtype=np.complex128)
    for index, (row, col) in enumerate(positions):
        s[:, row, col] = pairs[:, index]
        if matrix != "full":
            s[:, col, row] = pairs[:, index]
    reference = (
        tuple(map(parse_impedance, raw_ref))
        if raw_ref
        else ((uniform_ref,) * ports if uniform_ref is not None else None)
    )
    if reference is not None and len(reference) != ports:
        raise ValueError("[Reference] must contain one impedance per port")
    return Network(frequency, s, reference, version, representation)


def db(value: complex | float) -> float | None:
    return 20 * float(np.log10(abs(value))) if value else None


def metric(value: complex) -> dict[str, float | None]:
    return {"db": db(value), "phase_deg": float(np.angle(value, deg=True)), "magnitude": abs(value)}


def interpolated(
    network: Network, frequencies: NDArray[np.float64], row: int, col: int
) -> NDArray[np.complex128]:
    if np.any(frequencies < network.frequency[0]) or np.any(frequencies > network.frequency[-1]):
        raise ValueError("Requested frequencies lie outside the measured range")
    return np.asarray(np.interp(frequencies, network.frequency, network.s[:, row, col]))


def matching_minimum(network: Network) -> dict[str, float | None]:
    idx = int(np.argmin(np.abs(network.s[:, 0, 0])))
    return {
        "frequency_hz": float(network.frequency[idx]),
        "s11_db": db(network.s[idx, 0, 0]),
        "return_loss_db": -attenuation
        if (attenuation := db(network.s[idx, 0, 0])) is not None
        else None,
        "insertion_loss_db": (
            -transmission
            if network.ports > 1 and (transmission := db(network.s[idx, 1, 0])) is not None
            else None
        ),
    }


def summarize(network: Network, points: list[float] | None, tolerance: float) -> dict[str, Any]:
    if points is None:
        points = sorted(
            {
                float(network.frequency[0]),
                float(network.frequency[-1]),
                float(network.frequency[np.argmin(np.abs(network.s[:, 0, 0]))]),
            }
        )
    frequencies = np.asarray(points, dtype=np.float64)
    diagonal = list(range(network.ports))
    pairs = (
        [(row, col) for row in diagonal for col in diagonal]
        if network.ports <= 4
        else [(row, row) for row in diagonal[:4]]
    )
    values = [interpolated(network, frequencies, row, col) for row, col in pairs]
    samples = []
    for index, frequency in enumerate(points):
        data = {}
        for (row, col), trace in zip(pairs, values, strict=True):
            value = complex(trace[index])
            measurement = metric(value)
            if row == col:
                gamma = abs(value)
                reference = network.reference
                measurement["vswr"] = (
                    (1 + gamma) / (1 - gamma)
                    if (gamma < 1 and reference is not None and reference[row].imag == 0)
                    else None
                )
            data[f"S{row + 1},{col + 1}" if network.ports > 9 else f"S{row + 1}{col + 1}"] = (
                measurement
            )
        samples.append({"frequency_hz": frequency, "s": data})
    reciprocity = float(np.max(np.abs(network.s - network.s.transpose(0, 2, 1))))
    singular = np.linalg.svd(network.s, compute_uv=False)
    max_singular = float(np.max(singular))
    return {
        "version": network.version,
        "source_format": network.source_format,
        "port_count": network.ports,
        "point_count": len(network.frequency),
        "start_hz": float(network.frequency[0]),
        "stop_hz": float(network.frequency[-1]),
        "reference_ohms": [{"real": z.real, "imag": z.imag} for z in network.reference]
        if network.reference is not None
        else None,
        "matching_minimum": matching_minimum(network),
        "samples": samples,
        "max_reciprocity_error": reciprocity,
        "reciprocal": reciprocity <= tolerance,
        "max_singular_value": max_singular,
        "passive": max_singular <= 1 + tolerance,
    }


def compare(
    left: Network, right: Network, mapping: Mapping[str, str], points: list[float] | None
) -> dict[str, Any]:
    if left.ports != 2 or right.ports != 2:
        raise ValueError("Comparison requires two-port networks")
    start = float(max(left.frequency[0], right.frequency[0]))
    end = float(min(left.frequency[-1], right.frequency[-1]))
    if start > end:
        raise ValueError("The networks have no common frequency range")
    union = np.union1d(left.frequency, right.frequency)
    grid = union[(union >= start) & (union <= end)]
    samples = np.asarray(points if points is not None else sorted({start, end}), dtype=float)
    if np.any(samples < start) or np.any(samples > end):
        raise ValueError("Comparison samples must lie inside the common frequency range")
    results = {}
    labels = {"S11": (0, 0), "S12": (0, 1), "S21": (1, 0), "S22": (1, 1)}
    for a, b in mapping.items():
        if a not in labels or b not in labels:
            raise ValueError("Port mapping uses S11, S12, S21 and S22")
        ar, ac = labels[a]
        br, bc = labels[b]
        delta = np.abs(interpolated(left, grid, ar, ac) - interpolated(right, grid, br, bc))
        location = int(np.argmax(delta))
        a_values, b_values = (
            np.abs(interpolated(left, grid, ar, ac)),
            np.abs(interpolated(right, grid, br, bc)),
        )
        valid = (a_values > 0) & (b_values > 0)
        db_delta = 20 * (np.log10(a_values[valid]) - np.log10(b_values[valid]))
        selected = []
        for freq, av, bv in zip(
            samples,
            interpolated(left, samples, ar, ac),
            interpolated(right, samples, br, bc),
            strict=True,
        ):
            a_db, b_db = db(av), db(bv)
            selected.append(
                {
                    "frequency_hz": float(freq),
                    "left_db": a_db,
                    "right_db": b_db,
                    "delta_db": a_db - b_db if a_db is not None and b_db is not None else None,
                    "complex_abs_error": float(abs(av - bv)),
                    "phase_delta_deg": float(np.angle(av * np.conj(bv), deg=True))
                    if av and bv
                    else None,
                }
            )
        results[a] = {
            "right": b,
            "max_complex_abs_error": float(delta[location]),
            "max_error_frequency_hz": float(grid[location]),
            "max_abs_db_error_on_grid": float(np.max(np.abs(db_delta))) if len(db_delta) else None,
            "reference_match": left.reference is not None
            and right.reference is not None
            and (left.reference[ar], left.reference[ac])
            == (right.reference[br], right.reference[bc]),
            "samples": selected,
        }
    return {"start_hz": start, "stop_hz": end, "comparison_points": len(grid), "traces": results}


def merge(
    networks: list[Network],
    overlap_tolerance: float = 1e-6,
    step_hz: float | None = None,
    reference_ohms: float | None = None,
) -> tuple[Network, dict[str, Any]]:
    if not networks or any(n.ports != 2 for n in networks):
        raise ValueError("Merge requires two-port networks")
    reference = networks[0].reference
    if any(n.reference != reference for n in networks):
        raise ValueError("Segments have inconsistent reference impedances")
    if reference is None and reference_ohms is not None:
        reference = (complex(reference_ohms),) * 2
    elif (
        reference is not None
        and reference_ohms is not None
        and reference != (complex(reference_ohms),) * 2
    ):
        raise ValueError(
            "reference_ohms may only supply a missing reference, or confirm the existing one"
        )
    f = np.concatenate([n.frequency for n in networks])
    s = np.concatenate([n.s for n in networks])
    order = np.argsort(f, kind="stable")
    f, s = f[order], s[order]
    largest_frequency = float(f[-1])
    same_frequency = max(float(np.spacing(largest_frequency)) * 8, 1e-12)
    unique_indices = [0]
    max_overlap, overlaps = 0.0, 0
    for index in range(1, len(f)):
        last = unique_indices[-1]
        if f[index] - f[last] <= same_frequency:
            error = float(np.max(np.abs(s[index] - s[last])))
            if error > overlap_tolerance:
                raise ValueError(f"Overlap differs at {f[index]:.12g} Hz by {error:.6g}")
            max_overlap = max(max_overlap, error)
            overlaps += 1
        else:
            unique_indices.append(index)
    f, s = f[unique_indices], s[unique_indices]
    gaps = np.diff(f)
    if len(gaps):
        step_hz = float(np.median(gaps)) if step_hz is None else step_hz
        if not np.allclose(gaps, step_hz, rtol=1e-6, atol=same_frequency):
            raise ValueError("Merged sweep has missing points or inconsistent frequency steps")
    return Network(f, s, reference, "2.0", "RI"), {
        "point_count": len(f),
        "start_hz": float(f[0]),
        "stop_hz": float(f[-1]),
        "step_hz": step_hz,
        "overlap_count": overlaps,
        "max_overlap_error": max_overlap,
    }


def write_touchstone(network: Network, path: Path) -> str:
    if network.ports != 2 or network.reference is None:
        raise ValueError(
            "Writing requires a two-port network and known references (see reference_ohms)"
        )
    dialect = (
        "xpeedic-complex-reference" if any(z.imag for z in network.reference) else "touchstone-2.0"
    )
    references = " ".join(
        f"{z.real:.17g}"
        if not z.imag
        else f"{z.real:.17g}{'+' if z.imag > 0 else '-'}j{abs(z.imag):.17g}"
        for z in network.reference
    )
    with path.open("x", encoding="ascii", newline="\n") as file:
        file.write(
            "[Version] 2.0\n# Hz S RI R 50\n[Number of Ports] 2\n"
            "[Two-Port Data Order] 21_12\n"
            f"[Number of Frequencies] {len(network.frequency)}\n"
            f"[Reference] {references}\n[Network Data]\n"
        )
        for frequency, matrix in zip(network.frequency, network.s, strict=True):
            numbers = [frequency]
            for value in matrix.flatten(order="F"):
                numbers.extend((value.real, value.imag))
            file.write(" ".join(f"{part:.17g}" for part in numbers) + "\n")
        file.write("[End]\n")
    return dialect
