import os
import re
import shutil
import stat
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

RUNS = ".xpeedic_mcp_runs"
WINDOWS_DEVICE = re.compile(
    r"(?i)(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])(?:\..*)?$"
)
WINDOWS_INVALID = re.compile(r'[\x00-\x1f:<>"|?*]')


def is_link(path: Path) -> bool:
    info = path.lstat()
    return path.is_symlink() or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


class Workspace:
    def __init__(self, roots: tuple[Path, ...], read_only: tuple[Path, ...] = ()) -> None:
        self.roots = tuple(dict.fromkeys(self._root(path) for path in roots))
        self.read_only = tuple(self._root(path) for path in read_only)
        for root in self.read_only:
            if not any(root.is_relative_to(base) for base in self.roots):
                raise ValueError(f"Read-only directory must be inside the allowlist: {root}")

    @staticmethod
    def _root(path: Path) -> Path:
        if not path.is_absolute() or not path.is_dir():
            raise ValueError(f"Workspace roots must be existing absolute directories: {path}")
        return path.resolve(strict=True)

    def path(self, value: str | Path, *, write: bool = False) -> Path:
        path = Path(value)
        if ".." in path.parts:
            raise ValueError("Parent traversal is forbidden")
        if os.name == "nt" and (
            str(path).startswith(("\\\\?\\", "\\\\.\\"))
            or any(
                WINDOWS_INVALID.search(part)
                or part.rstrip(" .") != part
                or WINDOWS_DEVICE.fullmatch(part)
                for part in path.parts
                if part != path.anchor
            )
            or (path.anchor and not path.is_absolute())
        ):
            raise ValueError("Windows device paths, streams and drive-relative paths are forbidden")
        if not path.is_absolute():
            if len(self.roots) != 1:
                raise ValueError(
                    "Use an absolute path when the allowlist has zero or multiple roots"
                )
            path = self.roots[0] / path
        resolved = path.resolve()
        if not any(resolved.is_relative_to(root) for root in self.roots):
            raise ValueError(f"Path is outside XPEEDIC_MCP_ALLOWED_DIRS: {resolved}")
        if write and any(resolved.is_relative_to(root) for root in self.read_only):
            raise ValueError(f"Path is inside a read-only workspace: {resolved}")
        return resolved

    def file(self, value: str | Path, *suffixes: str) -> Path:
        path = self.path(value)
        if not path.is_file():
            raise ValueError(f"Expected an existing file: {path}")
        if suffixes and path.suffix.lower() not in suffixes:
            raise ValueError(f"Expected {', '.join(suffixes)}: {path}")
        return path

    def output_file(self, value: str | Path, *suffixes: str) -> Path:
        lexical = Path(value)
        if not lexical.is_absolute() and len(self.roots) == 1:
            lexical = self.roots[0] / lexical
        path = self.path(value, write=True)
        if lexical.exists() or lexical.is_symlink() or path.exists():
            raise ValueError(f"Output already exists: {lexical}")
        if suffixes and path.suffix.lower() not in suffixes:
            raise ValueError(f"Expected an output ending in {', '.join(suffixes)}")
        if not path.parent.is_dir():
            raise ValueError(f"Output parent must exist: {path.parent}")
        return path

    def folder(self, value: str | Path) -> Path:
        path = self.path(value)
        if not path.is_dir():
            raise ValueError(f"Expected an existing directory: {path}")
        return path

    def walk_files(
        self, parent: Path, *, include_runs: bool = False, reject_links: bool = False
    ) -> Iterator[Path]:
        parent = self.folder(parent)
        for directory, dirs, files in os.walk(parent):
            base = Path(directory)
            dirs.sort()
            for name in list(dirs) + sorted(files):
                candidate = base / name
                if is_link(candidate):
                    if reject_links:
                        raise ValueError(
                            f"Solver input contains a link or reparse point: {candidate}"
                        )
                    if name in dirs:
                        dirs.remove(name)
                    continue
                if name in dirs:
                    if not include_runs and name in {RUNS, ".git", ".venv"}:
                        dirs.remove(name)
                elif candidate.is_file():
                    yield self.file(candidate)

    def create_run(self, workspace: str | Path | None) -> tuple[str, Path]:
        base = (
            self.folder(workspace)
            if workspace is not None
            else next(
                (p for p in self.roots if not any(p.is_relative_to(r) for r in self.read_only)),
                None,
            )
        )
        if base is None:
            raise ValueError("Configure a writable workspace in XPEEDIC_MCP_ALLOWED_DIRS")
        parent = base / RUNS
        self.path(parent, write=True)
        if parent.exists() and is_link(parent):
            raise ValueError(f"Run storage cannot be a link: {parent}")
        parent.mkdir(exist_ok=True)
        job_id = uuid4().hex
        run = parent / f"{datetime.now(UTC):%Y%m%dT%H%M%S}_{job_id}"
        self.path(run, write=True).mkdir()
        return job_id, run

    def copy_file(self, source: Path, target: Path) -> None:
        source = self.file(source)
        target = self.path(target, write=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb") as original, target.open("xb") as isolated:
            shutil.copyfileobj(original, isolated)
