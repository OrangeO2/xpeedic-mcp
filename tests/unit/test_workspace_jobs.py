import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from xpeedic_mcp.core.job_manager import Job, Jobs, job_logs
from xpeedic_mcp.core.sandbox import Workspace


def test_traversal_read_only_and_copy(fixtures: Path, tmp_path: Path) -> None:
    read_only = tmp_path / "original"
    read_only.mkdir()
    original = read_only / "input.sp"
    original.write_bytes((fixtures / "double_stub.sp").read_bytes())
    paths = Workspace((tmp_path,), (read_only,))
    assert paths.file("original/input.sp") == original
    with pytest.raises(ValueError, match="Parent"):
        paths.file("original/../original/input.sp")
    with pytest.raises(ValueError, match="read-only"):
        paths.output_file(read_only / "new.s2p")
    with pytest.raises(ValueError, match="read-only"):
        paths.create_run(read_only)
    with pytest.raises(ValueError, match="outside"):
        paths.path(tmp_path.parent / "outside.sp")
    job_id, directory = paths.create_run(None)
    copy = directory / "input.sp"
    paths.copy_file(original, copy)
    assert job_id in directory.name
    copy.write_text("* modified only the isolated input\n", encoding="ascii")
    assert original.read_bytes() == (fixtures / "double_stub.sp").read_bytes()
    assert not any(path.parent == directory for path in paths.walk_files(tmp_path))


def test_symlink_and_existing_output(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "outside.sp"
    outside.write_text("* synthetic external file\n", encoding="ascii")
    safe = root / "existing.s2p"
    safe.touch()
    paths = Workspace((root,))
    with pytest.raises(ValueError, match="already exists"):
        paths.output_file(safe, ".s2p")
    link = root / "link"
    try:
        link.symlink_to(outside.parent, target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            raise
        subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(outside.parent)],
            check=True,
            capture_output=True,
        )
    with pytest.raises(ValueError, match="outside"):
        paths.file(link / outside.name)
    with pytest.raises(ValueError, match="reparse point"):
        list(paths.walk_files(root, reject_links=True))


def test_job_logs_retain_diagnostics_across_files(tmp_path: Path) -> None:
    (tmp_path / "solver.log").write_text("Frequency [1] completed\n", encoding="utf-8")
    for name in ("console.log", "mesh.log"):
        (tmp_path / name).write_text(
            "Failed to check out HLFEMMesher with -5 code.\n", encoding="utf-8"
        )
    parsed = job_logs(Workspace((tmp_path,)), tmp_path, 1)["parsed"]
    assert parsed["completed_frequency_points_observed"] == 1
    assert parsed["status"] == "failed"
    assert [diagnostic["feature"] for diagnostic in parsed["diagnostics"]] == ["HLFEMMesher"]


async def _wait_heartbeat(path: Path) -> None:
    async with asyncio.timeout(5):
        while not path.exists():
            await asyncio.sleep(0.025)


@pytest.mark.parametrize("operation", ["cancel", "timeout"])
async def test_child_tree_cleanup(fixtures: Path, tmp_path: Path, operation: str) -> None:
    paths = Workspace((tmp_path, fixtures), (fixtures,))
    jobs = Jobs(paths, 1, 1.5 if operation == "timeout" else 10)

    async def run(job: Job) -> dict[str, Any]:
        script = job.directory / "heartbeat.py"
        paths.copy_file(fixtures / script.name, script)
        await job.execute(
            Path(sys.executable),
            [str(script), "parent", str(job.directory / "alive")],
            job.directory,
            1,
        )
        return {}

    accepted = jobs.submit("synthetic", str(tmp_path), {}, run)
    directory = Path(accepted.run_dir)
    heartbeat = directory / "alive"
    try:
        await _wait_heartbeat(heartbeat)
        assert jobs.status(accepted.job_id).state == "running"
        if sys.platform == "win32":
            assert (directory / "desktop").read_text(encoding="utf-8").startswith("XpeedicMCP-")
        result = await (
            jobs.cancel(accepted.job_id) if operation == "cancel" else jobs.wait(accepted.job_id)
        )
        assert result.state == ("cancelled" if operation == "cancel" else "failed")
        if operation == "timeout":
            assert "timeout" in str(result.error)
        stopped = heartbeat.stat().st_mtime_ns
        await asyncio.sleep(0.2)
        assert heartbeat.stat().st_mtime_ns == stopped
        meta = json.loads(Path(result.metadata_path).read_text(encoding="utf-8"))
        assert meta["commands"][0]["start_at"] and meta["commands"][0]["end_at"]
        assert meta["summary"]["state"] == result.state
        assert Jobs(paths, 1, 5).status(result.job_id).state == result.state
        assert job_logs(paths, directory, 1)["files"]
    finally:
        await jobs.close()


async def test_queue_and_early_cancellation(tmp_path: Path) -> None:
    jobs = Jobs(Workspace((tmp_path,)), 1, 5)
    release = asyncio.Event()

    async def run(job: Job) -> dict[str, Any]:
        await release.wait()
        return {"marker": 12}

    first = jobs.submit("example", None, {}, run)
    second = jobs.submit("example", None, {}, run)
    try:
        assert (await jobs.cancel(second.job_id)).state == "cancelled"
        await asyncio.sleep(0)
        assert jobs.status(first.job_id).state == "running"
        release.set()
        assert (await jobs.wait(first.job_id)).result == {"marker": 12}
        assert len(jobs.list_latest()) == 2
    finally:
        await jobs.close()
