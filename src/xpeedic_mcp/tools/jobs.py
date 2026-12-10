from pathlib import Path
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from xpeedic_mcp.core.job_manager import Jobs, job_logs
from xpeedic_mcp.models import JobSummary
from xpeedic_mcp.tools.projects import READ_ONLY

JobID = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


def register(mcp: FastMCP, jobs: Jobs) -> None:
    @mcp.tool(annotations=READ_ONLY)
    def xpeedic_job_status(job_id: JobID) -> JobSummary:
        """Return the job state, observed solver progress and absolute output paths."""
        return jobs.status(job_id)

    @mcp.tool(annotations=READ_ONLY)
    def xpeedic_job_logs(
        job_id: JobID,
        tail_lines: Annotated[int, Field(ge=1, le=100)] = 30,
    ) -> dict[str, Any]:
        """Read a bounded log tail and structured diagnostics from the job directory."""
        summary = jobs.lookup(job_id)
        return {"job_id": summary.job_id, **job_logs(jobs.paths, Path(summary.run_dir), tail_lines)}

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False
        )
    )
    async def xpeedic_job_cancel(job_id: JobID) -> JobSummary:
        """Cancel a queued or running job and terminate its entire contained process tree."""
        return await jobs.cancel(job_id)
