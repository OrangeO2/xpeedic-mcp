import asyncio
import json
import os
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from xpeedic_mcp.core.process import run_process, solver_environment
from xpeedic_mcp.core.sandbox import RUNS, Workspace, is_link
from xpeedic_mcp.models import JobAccepted, JobSummary
from xpeedic_mcp.parsers.solver_log import parse_log, tail

Operation = Callable[["Job"], Awaitable[dict[str, Any]]]


class Job:
    def __init__(
        self, paths: Workspace, job_id: str, kind: str, directory: Path, parameters: dict[str, Any]
    ) -> None:
        self.paths = paths
        self.directory = directory
        self.created = time.monotonic()
        self.started: float | None = None
        self.metadata = directory / "metadata.json"
        self.summary = JobSummary(
            job_id=job_id,
            kind=kind,
            state="queued",
            elapsed_seconds=0,
            run_dir=str(directory),
            metadata_path=str(self.metadata),
        )
        self.record: dict[str, Any] = {
            "created_at": datetime.now(UTC).isoformat(),
            "parameters": parameters,
            "commands": [],
        }
        self.write()

    def write(self) -> None:
        temporary = self.metadata.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {**self.record, "summary": self.summary.model_dump(mode="json")},
                ensure_ascii=False,
                indent=2,
                allow_nan=False,
            ),
            encoding="utf-8",
        )
        temporary.replace(self.metadata)

    async def execute(self, exe: Path, args: list[str], cwd: Path, cores: int) -> None:
        command = [str(exe), *args]
        console = cwd / "mcp-console.log"
        item: dict[str, Any] = {
            "argv": command,
            "cwd": str(cwd),
            "log": str(console),
            "start_at": datetime.now(UTC).isoformat(),
            "exit_code": None,
        }
        self.record["commands"].append(item)
        self.write()
        try:
            code = await run_process(command, cwd, console, solver_environment(exe, cwd, cores))
            item["exit_code"] = self.summary.exit_code = code
            if code:
                raise ValueError(
                    f"{exe.name} exited with code {code}. Read the job logs for details"
                )
        finally:
            item["end_at"] = datetime.now(UTC).isoformat()
            self.write()

    def artifacts(self) -> list[str]:
        returns = {
            ".s1p",
            ".s2p",
            ".s3p",
            ".s4p",
            ".log",
            ".raw",
            ".txt",
            ".csv",
            ".vtm",
            ".vtu",
            ".mesh3d",
            ".status",
        }
        return [
            str(path)
            for path in self.paths.walk_files(self.directory)
            if path.suffix.lower() in returns
            and (path.suffix.lower() != ".txt" or path.name.lower().endswith("_results.txt"))
        ]


def job_logs(paths: Workspace, run: Path, lines: int) -> dict[str, Any]:
    logs = sorted(
        (p for p in paths.walk_files(run) if p.suffix.lower() == ".log"),
        key=lambda p: (p.stat().st_mtime_ns, p.name),
        reverse=True,
    )
    if not logs:
        return {"files": [], "lines": [], "parsed": parse_log([])}
    recent = logs[:4]
    displayed = recent[:lines]
    parsed = [parse_log(tail(p, 3000)) for p in recent]
    progress = max(
        parsed, key=lambda p: (p["completed_frequency_points_observed"], p["mesh_iteration"] or 0)
    )
    warnings = list(dict.fromkeys(w for p in parsed for w in p["warnings"]))
    errors = list(dict.fromkeys(e for p in parsed for e in p["errors"]))
    diagnostics = {d["code"]: d for p in parsed for d in p["diagnostics"]}
    return {
        "files": [str(p) for p in recent],
        "lines": [
            {
                "path": str(p),
                "tail": tail(p, lines // len(displayed) + (i < lines % len(displayed))),
            }
            for i, p in enumerate(displayed)
        ],
        "parsed": {
            **progress,
            "status": "failed" if diagnostics else progress["status"],
            "warnings": warnings[-10:],
            "errors": errors[-10:],
            "diagnostics": list(diagnostics.values()),
            "warning_count": len(warnings),
            "error_count": len(errors),
        },
    }


class Jobs:
    def __init__(self, paths: Workspace, concurrency: int, timeout: float) -> None:
        self.paths = paths
        self.timeout = timeout
        self.slots = asyncio.Semaphore(concurrency)
        self.entries: dict[str, Job] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}

    def submit(
        self, kind: str, workspace: str | None, parameters: dict[str, Any], run: Operation
    ) -> JobAccepted:
        if len(self.tasks) >= 128:
            raise ValueError("The job queue is full")
        job_id, directory = self.paths.create_run(workspace)
        job = Job(self.paths, job_id, kind, directory, parameters)
        self.entries[job_id] = job
        task = asyncio.create_task(self._work(job, run))
        self.tasks[job_id] = task
        task.add_done_callback(lambda _: self.tasks.pop(job_id, None))
        return JobAccepted(job_id=job_id, run_dir=str(directory))

    async def _work(self, job: Job, run: Operation) -> None:
        try:
            async with self.slots:
                job.summary.state = "running"
                job.started = time.monotonic()
                job.record["started_at"] = datetime.now(UTC).isoformat()
                job.write()
                async with asyncio.timeout(self.timeout):
                    job.summary.result = await run(job)
                job.summary.state = "succeeded"
        except TimeoutError:
            job.summary.state = "failed"
            job.summary.error = f"Job exceeded its {self.timeout:g}-second timeout"
        except asyncio.CancelledError:
            job.summary.state = "cancelled"
        except Exception as exc:
            job.summary.state = "failed"
            job.summary.error = str(exc)[:800]
        finally:
            self._finish(job)

    @staticmethod
    def _finish(job: Job) -> None:
        job.record["ended_at"] = datetime.now(UTC).isoformat()
        job.summary.elapsed_seconds = round(time.monotonic() - (job.started or job.created), 3)
        artifacts = job.artifacts()
        job.summary.artifact_count = len(artifacts)
        job.summary.artifacts = artifacts[:30]
        job.write()

    def _archive(self, job_id: str | None = None) -> list[JobSummary]:
        summaries = []
        for root in self.paths.roots:
            for directory, dirs, _ in os.walk(root):
                path = Path(directory)
                visible = [name for name in dirs if not is_link(path / name)]
                dirs[:] = [name for name in visible if name not in {RUNS, ".git", ".venv"}]
                if RUNS not in visible:
                    continue
                storage = self.paths.folder(path / RUNS)
                for metadata in storage.glob(f"*_{job_id or '*'}/metadata.json"):
                    try:
                        file = self.paths.file(metadata)
                        if not file.is_relative_to(storage):
                            continue
                        item = JobSummary.model_validate(
                            json.loads(file.read_text(encoding="utf-8"))["summary"]
                        )
                        if item.run_dir != str(file.parent) or item.metadata_path != str(file):
                            continue
                        if item.state in {"running", "queued"} and item.job_id not in self.entries:
                            item.state = "failed"
                            item.error = "Job is no longer managed by this server process"
                        summaries.append(item)
                    except (OSError, ValueError, KeyError, TypeError):
                        continue
        return summaries

    def lookup(self, job_id: str) -> JobSummary:
        if not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise ValueError("Invalid job ID")
        if job_id not in self.entries:
            matches = self._archive(job_id)
            if not matches:
                raise ValueError("Unknown job ID")
            job_summary = matches[0]
        else:
            item = self.entries[job_id]
            job_summary = item.summary.model_copy(deep=True)
            if item.started is not None and job_summary.state == "running":
                job_summary.elapsed_seconds = round(time.monotonic() - item.started, 3)
                artifacts = item.artifacts()
                job_summary.artifacts = artifacts[:30]
                job_summary.artifact_count = len(artifacts)
        return job_summary

    def status(self, job_id: str) -> JobSummary:
        job_summary = self.lookup(job_id)
        summary = job_logs(self.paths, Path(job_summary.run_dir), 1)["parsed"]
        job_summary.progress = {
            key: value
            for key, value in summary.items()
            if key not in {"warnings", "errors"} and value is not None
        }
        return job_summary

    def list_latest(self) -> list[dict[str, str]]:
        archived = {item.job_id: item for item in self._archive()}
        archived.update((key, item.summary) for key, item in self.entries.items())
        return [
            {"job_id": item.job_id, "state": item.state, "kind": item.kind, "run_dir": item.run_dir}
            for item in sorted(
                archived.values(), key=lambda entry: Path(entry.run_dir).name, reverse=True
            )[:50]
        ]

    async def wait(self, job_id: str) -> JobSummary:
        if task := self.tasks.get(job_id):
            await asyncio.shield(task)
        return self.status(job_id)

    async def cancel(self, job_id: str) -> JobSummary:
        if job_id not in self.entries:
            return self.status(job_id)
        job = self.entries[job_id]
        task = self.tasks.get(job_id)
        if task and not task.done() and job.summary.state in {"queued", "running"}:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if job.summary.state == "queued":
                job.summary.state = "cancelled"
                self._finish(job)
        return self.status(job_id)

    async def close(self) -> None:
        await asyncio.gather(*(self.cancel(job_id) for job_id in list(self.tasks)))
