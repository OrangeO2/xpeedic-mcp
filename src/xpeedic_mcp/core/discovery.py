import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from xpeedic_mcp.config import Settings

SOLVERS = {
    "xspice": ("XDS", "xspice.exe"),
    "mom": ("XDS", "MomSolver.exe"),
    "fem3d": ("XEDS", "FEM3D.exe"),
    "mesher": ("XEDS", "FEMMesher.exe"),
}
CAPABILITIES = {
    "xspice": ("batch", "parameter_sweep"),
    "mom": ("exported_mesh", "linear_sweep"),
    "fem3d": ("modal", "eigenmode", "segmented_modal_sweep"),
    "mesher": ("new", "tml", "via", "cable", "hfss", "bdf"),
}


@dataclass(frozen=True)
class Installation:
    root: Path | None
    executables: dict[str, Path]

    def require(self, name: str) -> Path:
        if sys.platform != "win32":
            raise ValueError("Local Xpeedic solver execution requires Windows")
        if name not in self.executables:
            raise ValueError(f"Solver {name} was not found. Set XPEEDIC_MCP_XPEEDIC_ROOT")
        return self.executables[name]

    def describe(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, (product, _) in SOLVERS.items():
            exe = self.executables.get(key)
            result[key] = {
                "product": product,
                "path": str(exe) if exe else None,
                "available": exe is not None and sys.platform == "win32",
                "modes": CAPABILITIES[key],
            }
        versions = {}
        for product in ("XDS", "XEDS"):
            locations = [
                p.parent for key, p in self.executables.items() if SOLVERS[key][0] == product
            ]
            if locations:
                versions[product] = (
                    locations[0].parent.name if locations[0].name.upper() == product else None
                )
        return {
            "root": str(self.root) if self.root else None,
            "product_versions": versions,
            "cpu_count": os.cpu_count() or 1,
            "platform": sys.platform,
            "solvers": result,
        }


def _discover_roots() -> list[Path]:
    if sys.platform != "win32":
        return []
    bases = []
    drive = os.getenv("SystemDrive")
    if drive:
        bases.append(Path(drive + os.sep) / "Xpeedic")
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if value := os.getenv(variable):
            bases.append(Path(value) / "Xpeedic")
    roots = [base for base in bases if base.is_dir()]
    return [
        candidate
        for base in roots
        for candidate in (*sorted(base.iterdir(), key=lambda path: path.name, reverse=True), base)
        if candidate.is_dir()
    ]


def discover(settings: Settings) -> Installation:
    roots = [settings.xpeedic_root] if settings.xpeedic_root is not None else _discover_roots()
    for root in roots:
        found = {}
        for key, (product, executable) in SOLVERS.items():
            for candidate in (root / product / executable, root / executable):
                if candidate.is_file():
                    found[key] = candidate.resolve()
                    break
        if found or settings.xpeedic_root is not None:
            return Installation(root.resolve(), found)
    found = {}
    if sys.platform == "win32":
        for key, (_, executable) in SOLVERS.items():
            if match := shutil.which(executable):
                found[key] = Path(match).resolve()
    return Installation(None, found)
