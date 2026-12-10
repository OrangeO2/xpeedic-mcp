import asyncio
import os
import re
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from xpeedic_mcp.config import Settings
from xpeedic_mcp.core.discovery import Installation
from xpeedic_mcp.core.sandbox import Workspace
from xpeedic_mcp.models import PathArgument
from xpeedic_mcp.parsers.hermes_config import inspect_config, parse_status
from xpeedic_mcp.parsers.solver_log import parse_log, tail

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
CREATES = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)

KINDS = {
    ".xds": "projects",
    ".xeds": "projects",
    ".sp": "netlists",
    ".config": "design_configs",
    ".status": "status_files",
    ".lyr": "stackups",
    ".vtm": "fields",
    ".vtu": "fields",
    ".mesh3d": "meshes",
    ".dat": "meshes",
    ".log": "solver_logs",
}


def environment(install: Installation, paths: Workspace, settings: Settings) -> dict[str, Any]:
    return {
        **install.describe(),
        "sandbox": {
            "allowed_dirs": [str(p) for p in paths.roots],
            "read_only_dirs": [str(p) for p in paths.read_only],
            "max_cores": min(settings.max_cores, os.cpu_count() or 1),
            "max_concurrent_jobs": settings.max_concurrent_jobs,
            "timeout_seconds": settings.timeout,
            "copy_on_write": True,
        },
    }


def inspect_project(paths: Workspace, value: str, max_items: int) -> dict[str, Any]:
    path = paths.path(value)
    project_file = None
    if path.is_file() and path.suffix.lower() in {".xds", ".xeds"}:
        project_file = str(path)
        root = paths.folder(path.with_suffix("")) if path.with_suffix("").is_dir() else path.parent
    else:
        root = paths.folder(path)
    groups: dict[str, list[str]] = {}
    counts: dict[str, int] = {}
    for candidate in paths.walk_files(root):
        extension = candidate.suffix.lower()
        kind = KINDS.get(extension)
        if re.fullmatch(r"\.s\d+p", extension):
            kind = "touchstone"
        elif candidate.name.lower().endswith("_results.txt"):
            kind = "eigen_results"
        if kind:
            counts[kind] = counts.get(kind, 0) + 1
            items = groups.setdefault(kind, [])
            if len(items) < max_items:
                items.append(str(candidate))
    return {
        "path": str(path),
        "scan_root": str(root),
        "project_file": project_file,
        "counts": counts,
        "files": groups,
        "solver_status": [
            parse_status(paths.file(file)) for file in groups.get("status_files", [])[:3]
        ],
    }


def inspect_design(paths: Workspace, value: str, status_path: str | None) -> dict[str, Any]:
    config = paths.file(value, ".config")
    default_status = config.with_suffix(".status")
    status = (
        paths.file(status_path, ".status")
        if status_path
        else (paths.file(default_status, ".status") if default_status.is_file() else None)
    )
    result = inspect_config(config)
    result["status"] = parse_status(status) if status is not None else None
    log = config.with_name(config.stem + "_FEM3D.log")
    if log.is_file():
        result["solver_progress"] = parse_log(tail(paths.file(log), 2500))
    return result


def manifest(paths: Workspace) -> dict[str, Any]:
    groups: list[dict[str, Any]] = []
    for root in paths.roots:
        projects: list[str] = []
        count = 0
        for path in paths.walk_files(root):
            if path.suffix.lower() in {".xds", ".xeds"}:
                count += 1
                if len(projects) < 30:
                    projects.append(str(path))
        groups.append({"root": str(root), "project_count": count, "projects": projects})
    return {"workspaces": groups}


def register(mcp: FastMCP, paths: Workspace, install: Installation, settings: Settings) -> None:
    @mcp.tool(annotations=READ_ONLY)
    def xpeedic_detect_env() -> dict[str, Any]:
        """List the discovered local solver executables, installed release and sandbox limits."""
        return environment(install, paths, settings)

    @mcp.tool(annotations=READ_ONLY)
    async def xpeedic_inspect_project(
        path: PathArgument,
        max_items: Annotated[int, Field(ge=1, le=30)] = 10,
    ) -> dict[str, Any]:
        """Index an allowlisted directory or a project file and its companion directory."""
        return await asyncio.to_thread(inspect_project, paths, path, max_items)

    @mcp.tool(annotations=READ_ONLY)
    async def xeds_inspect_design(
        path: PathArgument,
        status_path: PathArgument | None = None,
    ) -> dict[str, Any]:
        """Read a Hermes design config, companion status and solver log when available."""
        return await asyncio.to_thread(inspect_design, paths, path, status_path)
