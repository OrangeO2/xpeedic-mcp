import os
from pathlib import Path

from pydantic import BaseModel, Field

PREFIX = "XPEEDIC_MCP_"


class Settings(BaseModel):
    xpeedic_root: Path | None = None
    allowed_dirs: tuple[Path, ...] = ()
    read_only_dirs: tuple[Path, ...] = ()
    max_cores: int = Field(default_factory=lambda: min(os.cpu_count() or 1, 4), ge=1)
    timeout: float = Field(default=600, gt=0, allow_inf_nan=False)
    max_concurrent_jobs: int = Field(default=1, ge=1, le=32)

    @classmethod
    def from_env(cls) -> "Settings":
        def paths(name: str) -> tuple[Path, ...]:
            return tuple(
                Path(path) for path in os.getenv(PREFIX + name, "").split(os.pathsep) if path
            )

        root = os.getenv(PREFIX + "XPEEDIC_ROOT") or os.getenv("XPEEDIC_ROOT")
        return cls(
            xpeedic_root=Path(root) if root else None,
            allowed_dirs=paths("ALLOWED_DIRS"),
            read_only_dirs=paths("READ_ONLY_DIRS"),
            max_cores=int(os.getenv(PREFIX + "MAX_CORES", str(min(os.cpu_count() or 1, 4)))),
            timeout=float(os.getenv(PREFIX + "TIMEOUT", "600")),
            max_concurrent_jobs=int(os.getenv(PREFIX + "MAX_CONCURRENT_JOBS", "1")),
        )
