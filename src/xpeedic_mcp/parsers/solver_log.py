import re
from pathlib import Path
from typing import Any

FLOAT = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?"
FREQ_INDEX = re.compile(r"Frequency\s*\[\s*(\d+)\s*].*?\b(?:finished|completed|solved)\b", re.I)
FREQ_VALUE = re.compile(rf"({FLOAT})\s*([kmg]?hz)\b", re.I)
MESH_ROUND = re.compile(r"(?:mesh(?:ing)?\s+iter(?:ation)?|adaptive\s+pass)\s*[:#=]?\s*(\d+)", re.I)
MESH_SIZE = re.compile(
    r"(?:mesh\s+(node|edge|face|tetra|port)\s+number|number of\s+(?:solved\s+)?(elements|tetrahedra|nodes|unknowns))\s*[:=]\s*(\d+)",
    re.I,
)
DELTA = re.compile(
    rf"(?:max(?:imum)?\s+)?(?:relative\s+)?delta\s*(s|f(?:requency)?)\b\s*[:=]?\s*({FLOAT})\s*(%?)",
    re.I,
)
PERCENT = re.compile(rf"\b(?:bar\s+progress\s+|progress\s*[:=]\s*)({FLOAT})", re.I)
ERROR = re.compile(
    r"(?:\*error\*|\[error\]|\bfatal\b|\berror\s*[:!#]|\bfailed to\b|\b(?:licen[cs]e|solver|analysis|convergence)\s+(?:denied|failed))",
    re.I,
)
WARNING = re.compile(r"(?:\*warning\*|\[warn(?:ing)?\]|\bwarn(?:ing)?\s*[:!#])", re.I)
HL_MESHER = re.compile(r"\bHLFEMMesher\b", re.I)
CHECKOUT_FAILURE = re.compile(r"\b(?:failed to check\s*out|check\s*out failed)\b", re.I)
MISSING_FEATURE = re.compile(r"(?<!\d)-5(?!\d)|\bno such feature exists\b", re.I)
FLEXLM = re.compile(r"\bflex(?:lm|net)\b", re.I)
SUCCESS = re.compile(
    r"(?:simulation|analysis|solver|sweep|meshing)\s+(?:has\s+)?(?:finished|completed|ended|succeeded)(?: successfully)?\b|"
    r"\bfinish(?:ed)?\s+\w+\s+(?:simulation|analysis)\s+successfully\b|Total analysis time|^--\s*end\s*--",
    re.I,
)


def tail(path: Path, lines: int) -> list[str]:
    with path.open("rb") as file:
        file.seek(0, 2)
        size = file.tell()
        file.seek(max(0, size - 128 * 1024))
        raw = file.read(128 * 1024)
    contents = raw.decode("utf-8", errors="replace").splitlines()
    if size > len(raw):
        contents = contents[1:]
    return [line[:600] for line in contents[-lines:]]


def parse_log(lines: list[str]) -> dict[str, Any]:
    warnings, errors = [], []
    rounds: dict[int, dict[str, float]] = {}
    points: set[tuple[str, float | int]] = set()
    mesh: dict[str, int] = {}
    current_round = 0
    delta: dict[str, float] = {}
    percent: float | None = None
    solver: str | None = None
    converged: bool | None = None
    success = False
    mesher_feature_missing = False
    missing_feature_at: int | None = None
    mesher_checkout_at: int | None = None
    for index, line in enumerate(lines):
        if version := re.search(
            r"\bVersion:\s*(?:Xpeedic\s+)?(XSPICE|Mom\s*Solver|FEM3D|FEMPlugin|FEMM?esher)\b",
            line,
            re.I,
        ):
            solver = solver or version[1]
        if WARNING.search(line):
            warnings.append(line[:400])
        if ERROR.search(line):
            errors.append(line[:400])
        checkout_failed = bool(CHECKOUT_FAILURE.search(line))
        if checkout_failed:
            mesher_checkout_at = index if HL_MESHER.search(line) else None
            missing_feature_at = None
        if HL_MESHER.search(line) and MISSING_FEATURE.search(line):
            mesher_feature_missing = True
        elif MISSING_FEATURE.search(line) and (
            FLEXLM.search(line) or "no such feature" in line.lower()
        ):
            missing_feature_at = index
            mesher_feature_missing |= mesher_checkout_at is not None and index - mesher_checkout_at <= 4
        elif HL_MESHER.search(line) and re.search(r"\bfeature\s*:", line, re.I):
            # FlexLM can list the missing feature after the error code.
            mesher_feature_missing |= missing_feature_at is not None and index - missing_feature_at <= 4
        if match := FREQ_INDEX.search(line):
            points.add(("index", int(match[1])))
        elif re.search(r"(?:frequenc|solve).*(?:finish|complet|solved)", line, re.I):
            if frequency := FREQ_VALUE.search(line):
                unit = {"hz": 1, "khz": 1e3, "mhz": 1e6, "ghz": 1e9}[frequency[2].lower()]
                points.add(("hz", float(frequency[1]) * unit))
        if mesh_round := MESH_ROUND.search(line):
            current_round = int(mesh_round[1])
            rounds.setdefault(current_round, {})
        if count := MESH_SIZE.search(line):
            mesh[count[1] or count[2]] = int(count[3])
        if match := DELTA.search(line):
            key = "delta_s" if match[1].lower() == "s" else "delta_f"
            delta[key] = float(match[2]) / (100 if match[3] else 1)
            if current_round:
                rounds[current_round][key] = delta[key]
        if progress := PERCENT.search(line):
            percent = float(progress[1])
        if re.search(r"\b(?:not converged|did not converge|convergence failed)\b", line, re.I):
            converged = False
        elif re.search(r"\bconverged\b", line, re.I):
            converged = True
        success |= bool(SUCCESS.search(line))
    diagnostics = []
    if mesher_feature_missing:
        diagnostics.append(
            {
                "code": "mesher_license_feature_missing",
                "feature": "HLFEMMesher",
                "license_code": -5,
                "message": (
                    "The HLFEMMesher license feature is missing. A subsequent surface clean failure "
                    "from this checkout is a licensing symptom and does not establish a geometry defect."
                ),
                "suggestion": (
                    "In Hermes 3D, open Solver Advanced > Mesh Advanced and change Mesh Method "
                    "from Auto to TAU to use FEM3DMesher."
                ),
            }
        )
    return {
        "solver": solver,
        "status": "failed" if errors or diagnostics else "succeeded" if success else "unknown",
        "completed_frequency_points_observed": len(points),
        "mesh_iteration": max(rounds, default=None),
        "mesh_rounds": [{"iteration": i, **metrics} for i, metrics in sorted(rounds.items())[-12:]],
        "mesh_counts": mesh,
        "progress_percent": percent,
        "converged": converged,
        **delta,
        "warning_count": len(warnings),
        "error_count": len(errors),
        "warnings": warnings[-10:],
        "errors": errors[-10:],
        "diagnostics": diagnostics,
    }
