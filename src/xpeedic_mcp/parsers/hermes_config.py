import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from xpeedic_mcp.core.text import read_text
from xpeedic_mcp.models import FemOverrides

MESH_KEYS = {
    "MIN_ADAPTIVE_MESH_SIZE",
    "BASIS_ORDER",
    "USE_ADAPTIVE_MESHING",
    "USE_ACCURACY_INITIAL",
    "ADAPTIVE_SIMULATION_FREQUENCY",
    "MAXIMUM_NUMBER_OF_PASSES",
    "REFINEMENT_TOLERANCES",
    "MIN_CONVERGED_PASSES",
    "MIN_CONSECUTIVE_CONVERGED_PASSES",
    "MAX_DELTA_ENERGY",
    "PERCENT_MAX_DELTA_FREQ",
    "MESH_FIELD_OUTPUT",
    "SWEEP_FIELD_OUTPUT",
}
REGION = re.compile(r"(?ms)^BEGIN_REGION_FREQ[ \t]*\r?\n(.*?)^END_REGION_FREQ[ \t]*$")


@dataclass(frozen=True)
class Design:
    text: str
    directives: dict[str, str]
    regions: list[dict[str, Any]]

    @property
    def eigenmode(self) -> bool:
        return "EIGEN_ANALYSIS" in self.directives


def scalar(value: str) -> str | int | float | bool:
    if not value:
        return True
    try:
        return int(value)
    except ValueError:
        try:
            numeric = float(value)
            return numeric if abs(numeric) < float("inf") else value
        except ValueError:
            return value


def parse_config(text: str) -> Design:
    text = text.replace("\r\n", "\n")
    directives = {}
    depth = 0
    for line in text.splitlines():
        parts = line.strip().split(maxsplit=1)
        if not parts or parts[0].startswith(("#", "!", "//")):
            continue
        key = parts[0].upper()
        if key.startswith("BEGIN_"):
            depth += 1
        elif key.startswith("END_"):
            depth -= 1
        elif depth == 0 and re.fullmatch(r"[A-Z][A-Z_0-9]+", key):
            directives[key] = parts[1] if len(parts) > 1 else ""
        if depth < 0:
            raise ValueError("Unexpected END_ in Hermes config")
    if depth:
        raise ValueError("Unclosed BEGIN_ in Hermes config")
    regions: list[dict[str, Any]] = []
    if block := REGION.search(text):
        rows = [line.split() for line in block[1].splitlines() if line.strip()]
        if not rows or len(rows[0]) != 1 or int(rows[0][0]) != len(rows) - 1:
            raise ValueError("Hermes sweep region count does not match the records")
        for method, *values in rows[1:]:
            if method.upper() == "LINEARSTEP" and len(values) == 3:
                regions.append(
                    {
                        "method": method,
                        "start_ghz": float(values[0]),
                        "stop_ghz": float(values[1]),
                        "step_ghz": float(values[2]),
                    }
                )
            else:
                regions.append({"method": method, "values": [scalar(v) for v in values[:10]]})
    return Design(text, directives, regions)


def render_config(design: Design, overrides: FemOverrides) -> str:
    if design.eigenmode and overrides.sweep is not None:
        raise ValueError("Frequency sweeps require a Modal design")
    if not design.eigenmode and (
        overrides.eigen_modes is not None or overrides.eigen_min_hz is not None
    ):
        raise ValueError("Eigenmode overrides require an Eigenmode design")
    text = design.text
    settings = {"CPU_NUM": str(overrides.cores)}
    for key, value in (
        ("EIGEN_NUM_MODES", overrides.eigen_modes),
        (
            "EIGEN_MIN_FREQ",
            overrides.eigen_min_hz / 1e9 if overrides.eigen_min_hz is not None else None,
        ),
        ("MAXIMUM_NUMBER_OF_PASSES", overrides.max_passes),
    ):
        if value is not None:
            settings[key] = str(value)
    if overrides.sweep is not None:
        sweep = overrides.sweep
        settings["FREQ_SWEEP_TYPE"] = "0"
        spacing = (sweep.start_hz, sweep.stop_hz, sweep.step_hz)
        new_region = (
            "BEGIN_REGION_FREQ\n1\nLINEARSTEP "
            + " ".join(f"{v / 1e9:.16g}" for v in spacing)
            + "\nEND_REGION_FREQ"
        )
        text, count = REGION.subn(new_region, text)
        if count > 1:
            raise ValueError("Multiple Hermes sweep blocks")
        if not count:
            text += "\n" + new_region + "\n"
    for key, replacement in settings.items():
        text, count = re.subn(rf"(?m)^{key}(?:[ \t]+[^\n]*)?$", f"{key} {replacement}", text)
        if count > 1:
            raise ValueError(f"Duplicate Hermes directive: {key}")
        if not count:
            text = f"{key} {replacement}\n" + text
    text = re.sub(r"(?m)^ENABLE_AUTO_MPI[ \t]*$\n?", "", text)
    return text.rstrip() + "\n"


def parse_status(path: Path) -> dict[str, Any]:
    text = read_text(path).strip()
    if not text:
        return {"path": str(path), "format": "empty", "state": "unknown"}
    variables = {}
    for line in text.splitlines():
        key, equal, val = line.partition("=")
        if equal and re.fullmatch(r"\w+", key.strip()):
            variables[key.strip().lower()] = val.strip()[:128]
    if variables:
        return {
            "path": str(path),
            "format": "key_value",
            "state": variables.get("state", "unknown"),
            "fields": dict(list(variables.items())[:20]),
        }
    tokens = text.split()
    mesh = re.search(r"(?i)(mesh_iter\d+\.(?:dat|mesh3d))", text)
    codes = [int(token) for token in tokens[:7] if re.fullmatch(r"[+-]?\d{1,9}", token)]
    return {
        "path": str(path),
        "format": "hermes_positional",
        "state": "unknown",
        "header_codes": codes,
        "mesh_checkpoint": mesh[1] if mesh else None,
        "field_count": len(tokens),
    }


def inspect_config(path: Path) -> dict[str, Any]:
    design = parse_config(read_text(path))
    return {
        "path": str(path),
        "mode": "Eigenmode" if design.eigenmode else "Modal",
        "cpu_count": scalar(design.directives.get("CPU_NUM", ""))
        if "CPU_NUM" in design.directives
        else None,
        "sweep_regions": design.regions[:25],
        "eigen_settings": {
            k: scalar(v) for k, v in design.directives.items() if k.startswith("EIGEN_")
        },
        "mesh_settings": {k: scalar(v) for k, v in design.directives.items() if k in MESH_KEYS},
    }
