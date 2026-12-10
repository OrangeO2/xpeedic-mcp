import re
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from xpeedic_mcp.core.text import read_text
from xpeedic_mcp.models import ParameterValues, Sweep
from xpeedic_mcp.parsers.touchstone import parse_impedance

PARAMETERS = TypeAdapter(ParameterValues)
NUMERIC = re.compile(r"([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)([a-z]*)$", re.I)
ASSIGNMENT = re.compile(r"""([A-Za-z_]\w*)\s*=\s*('[^']*'|"[^"]*"|\{[^}]*\}|[^\s]+)""")
SAFE_CARDS = {
    ".title",
    ".param",
    ".options",
    ".option",
    ".sweepblock",
    ".sp",
    ".ac",
    ".tran",
    ".dc",
    ".op",
    ".subckt",
    ".ends",
    ".model",
    ".end",
    ".temp",
    ".print",
    ".save",
}
SAFE_DEVICES = set("rcltpxvqdmijeghfka")
SAFE_MODELS = {"tml", "d", "npn", "pnp", "nmos", "pmos", "r", "c", "l", "sw"}
SCALE = {
    "t": 1e12,
    "g": 1e9,
    "meg": 1e6,
    "k": 1e3,
    "m": 1e-3,
    "u": 1e-6,
    "n": 1e-9,
    "p": 1e-12,
    "f": 1e-15,
    "mil": 25.4e-6,
}


def spice_number(value: str) -> float:
    match = NUMERIC.fullmatch(value)
    if not match:
        raise ValueError(f"Not a numeric SPICE literal: {value}")
    suffix = match[2].lower()
    multiplier = next((SCALE[key] for key in ("meg", "mil", *SCALE) if suffix.startswith(key)), 1.0)
    return float(match[1]) * multiplier


def logical_lines(text: str) -> list[str]:
    lines: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("*"):
            continue
        if line.startswith("+"):
            if not lines:
                raise ValueError("Netlist has a continuation without a preceding card")
            lines[-1] += " " + line[1:].lstrip()
        else:
            lines.append(line)
    return lines


def assignments(line: str) -> dict[str, str]:
    return {match[1].lower(): match[2].strip("'\"") for match in ASSIGNMENT.finditer(line)}


def inspect_netlist(path: Path) -> dict[str, Any]:
    ports, models, sweeps, analyses = [], [], [], []
    devices: list[dict[str, Any]] = []
    scope: str | None = None
    params: dict[str, str] = {}
    includes = []
    for line in logical_lines(read_text(path)):
        fields = line.split()
        first = fields[0].lower()
        if first == ".subckt" and len(fields) >= 2:
            scope = fields[1]
        elif first == ".ends":
            scope = None
        elif first == ".param" and scope is None:
            params.update(assignments(line))
        elif first in {".include", ".inc", ".lib"}:
            includes.append(line[:200])
        elif first == ".sweepblock" and len(fields) >= 5:
            try:
                start, stop, step = map(spice_number, fields[2:5])
                sweeps.append(
                    {"name": fields[1], "start_hz": start, "stop_hz": stop, "step_hz": step}
                )
            except ValueError:
                sweeps.append({"name": fields[1], "expression": " ".join(fields[2:])[:160]})
        elif first in {".sp", ".ac", ".op", ".tran", ".dc"}:
            analyses.append({"kind": first[1:], "settings": " ".join(fields[1:])[:200]})
        elif first == ".model" and len(fields) >= 3:
            models.append(
                {
                    "name": fields[1],
                    "type": fields[2].partition("(")[0],
                    "parameters": line.split(maxsplit=2)[2][:400],
                }
            )
        elif first.startswith("p") and "port" in (props := assignments(line)):
            impedance = props.get("z0", "50")
            try:
                z = parse_impedance(impedance)
                reference: dict[str, float] | None = {"real": z.real, "imag": z.imag}
            except ValueError:
                reference = None
            ports.append(
                {
                    "element": fields[0],
                    "nodes": fields[1:3],
                    "number": int(props["port"]) if props["port"].isdigit() else props["port"],
                    "name": props.get("portname"),
                    "reference_ohms": reference,
                    "reference_expression": impedance,
                }
            )
        elif first.startswith(("t", "x", "a")) and len(fields) >= 3:
            devices.append(
                {
                    "name": fields[0],
                    "kind": {"t": "transmission_line", "x": "subcircuit", "a": "xspice_model"}[
                        first[0]
                    ],
                    "scope": scope,
                    "model": fields[-1] if first[0] == "a" else None,
                    "parameters": assignments(line),
                    "connections": line[:250],
                }
            )
    model_types = {model["name"].lower(): model["type"] for model in models}
    for device in devices:
        if device["model"] is not None:
            device["model_type"] = model_types.get(device["model"].lower())
    return {
        "path": str(path),
        "port_count": len(ports),
        "ports": ports[:32],
        "device_count": len(devices),
        "devices": devices[:32],
        "models": models[:32],
        "parameters": dict(list(params.items())[:32]),
        "sweeps": sweeps[:25],
        "analyses": analyses[:25],
        "includes": includes[:25],
    }


def prepare_netlist(text: str, parameters: dict[str, float], sweep: Sweep | None) -> str:
    if any(char in text for char in ("\x00", "\x1a")):
        raise ValueError("Netlist contains unsupported control characters")
    lines = logical_lines(text)
    scope = 0
    values = PARAMETERS.validate_python(parameters)
    pending = {name.lower(): (name, value) for name, value in values.items()}
    if len(pending) != len(parameters):
        raise ValueError("Duplicate case-insensitive parameter name")
    output = []
    declared: set[str] = set()
    for index, line in enumerate(lines):
        first = line.split()[0].lower()
        if (
            ";" in line
            or line.endswith("\\")
            or has_file_option(line)
            or (first.startswith(".") and first not in SAFE_CARDS)
            or (not first.startswith(".") and first[0] not in SAFE_DEVICES and index != 0)
        ):
            raise ValueError(f"Unsupported XSPICE batch card: {first[:80]}")
        if first == ".model":
            model = re.match(r"\.model\s+\S+\s+(\w+)", line, re.I)
            if not model or model[1].lower() not in SAFE_MODELS:
                raise ValueError("Unsupported batch .model type")
        if first == ".subckt":
            scope += 1
        elif first == ".ends":
            scope -= 1
        if scope < 0:
            raise ValueError("Netlist has .ends without .subckt")
        if not scope and first == ".param":
            declared.update(assignments(line))

            def replace(match: re.Match[str]) -> str:
                substitution = pending.get(match[1].lower())
                return f"{match[1]}={substitution[1]:.17g}" if substitution else match[0]

            output.append(ASSIGNMENT.sub(replace, line))
        else:
            output.append(line)
    if scope:
        raise ValueError("Netlist has an unclosed .subckt")
    added = [
        f".param {name}={val:.17g}" for key, (name, val) in pending.items() if key not in declared
    ]
    if not output:
        raise ValueError("Empty XSPICE netlist")
    if not output[0].lower().startswith(".title"):
        if output[0].startswith(".") or re.match(r"\w+\d+\s", output[0]):
            output.insert(0, ".title xpeedic-mcp batch")
        else:
            output[0] = ".title " + output[0]
    output[1:1] = added
    if sweep is not None:
        active = [
            assignments(line).get("sweepblock")
            for line in output
            if line.split()[0].lower() == ".sp"
        ]
        if len(active) != 1:
            raise ValueError("Sweep override requires exactly one .sp analysis")
        start, stop, step = (
            f"{value:.17g}" for value in (sweep.start_hz, sweep.stop_hz, sweep.step_hz)
        )
        if active[0]:
            selected = [
                i
                for i, line in enumerate(output)
                if (parts := line.split())[0].lower() == ".sweepblock"
                and len(parts) >= 2
                and parts[1].lower() == str(active[0]).lower()
            ]
            if len(selected) != 1:
                raise ValueError("Expected exactly one named .sweepblock for the .sp analysis")
            output[selected[0]] = f".sweepblock {active[0]} {start} {stop} {step}"
        else:
            i = next(i for i, line in enumerate(output) if line.split()[0].lower() == ".sp")
            output[i : i + 1] = [
                f".sweepblock mcp_sweep {start} {stop} {step}",
                ".sp sweepblock=mcp_sweep",
            ]
    return "\n".join(output) + "\n"


def has_file_option(line: str) -> bool:
    return bool(
        re.search(
            r"""(?i)(?:^|\W)(?:file(?:name)?|out_file|rawfile|output_file|library|modelpath)\s*=""",
            line,
        )
    )
