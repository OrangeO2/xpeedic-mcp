import re
from collections import defaultdict
from itertools import product
from pathlib import Path
from typing import Any

from scipy.constants import c

from xpeedic_mcp.core.text import read_text
from xpeedic_mcp.models import Cavity

NUM = r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eEdD][+-]?\d+)?"
COMPLEX = re.compile(rf"^\s*([+-]?{NUM})(?:\s*([+-])\s*(?:j\s*({NUM})|({NUM})\s*j))?\s*$", re.I)


def _number(value: str) -> float:
    return float(value.replace("D", "E").replace("d", "e"))


def _maybe_number(value: str) -> float | None:
    return _number(value) if re.fullmatch(rf"[+-]?{NUM}", value) else None


def cavity_modes(cavity: Cavity) -> list[tuple[float, list[str]]]:
    modes: dict[float, list[str]] = defaultdict(list)
    speed = float(c) / (cavity.relative_permittivity * cavity.relative_permeability) ** 0.5
    for m, n, p in product(range(cavity.max_index + 1), repeat=3):
        labels = []
        if p and (m or n):
            labels.append(f"TE_{m}{n}{p}" if max(m, n, p) < 10 else f"TE_({m},{n},{p})")
        if m and n:
            labels.append(f"TM_{m}{n}{p}" if max(m, n, p) < 10 else f"TM_({m},{n},{p})")
        if labels:
            squared = (m / cavity.a_m) ** 2 + (n / cavity.b_m) ** 2 + (p / cavity.length_m) ** 2
            modes[round(speed / 2 * squared**0.5, 5)].extend(labels)
    return sorted(modes.items())


def read_eigen_results(path: Path, cavity: Cavity | None = None, limit: int = 20) -> dict[str, Any]:
    text = read_text(path)
    flag = re.search(r"LossyFlag\s*=\s*(true|false|0|1)", text, re.I)
    header = re.search(r"Frequency\s*\(\s*([GMK]?Hz)\s*\)", text, re.I)
    multiplier = {"HZ": 1, "KHZ": 1e3, "MHZ": 1e6, "GHZ": 1e9}[
        header[1].upper() if header else "GHZ"
    ]
    modes: list[dict[str, Any]] = []
    analytical = cavity_modes(cavity) if cavity else []
    total = 0
    for line in text.splitlines():
        parts = [part.strip() for part in line.split("|")]
        tag = re.fullmatch(r"Mode\s+(\d+)", parts[0], re.I)
        if not tag:
            continue
        if len(parts) < 2 or not (frequency := COMPLEX.fullmatch(parts[1])):
            raise ValueError(f"Invalid frequency for eigenmode {tag[1]}")
        total += 1
        if len(modes) >= limit:
            continue
        real = _number(frequency[1]) * multiplier
        imag = _number(frequency[3] or frequency[4] or "0") * multiplier
        if frequency[2] == "-":
            imag = -imag
        quality = _maybe_number(parts[2]) if len(parts) > 2 else None
        q_recomputed = real / (2 * abs(imag)) if imag else None
        mode: dict[str, Any] = {
            "mode": int(tag[1]),
            "frequency_hz": {"real": real, "imag": imag},
            "q_reported": quality,
            "q_recomputed": q_recomputed,
            "q_relative_error": (quality - q_recomputed) / q_recomputed
            if quality is not None and q_recomputed
            else None,
            "max_e": _maybe_number(parts[3]) if len(parts) > 3 else None,
        }
        if analytical:
            ideal, labels = min(analytical, key=lambda item: abs(item[0] - real))
            mode["analytical_match"] = {
                "modes": labels,
                "frequency_hz": ideal,
                "relative_error": (real - ideal) / ideal,
            }
        modes.append(mode)
    if not total:
        raise ValueError("No Hermes eigenmode rows found")
    return {
        "path": str(path),
        "lossy": flag[1].lower() in {"true", "1"} if flag else None,
        "mode_count": total,
        "modes": modes,
    }
