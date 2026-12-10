import asyncio
import json

from mcp.server.fastmcp import FastMCP

from xpeedic_mcp.config import Settings
from xpeedic_mcp.core.discovery import Installation
from xpeedic_mcp.core.job_manager import Jobs
from xpeedic_mcp.tools.projects import environment, manifest


def register(mcp: FastMCP, install: Installation, jobs: Jobs, settings: Settings) -> None:
    @mcp.resource("xpeedic://env", mime_type="application/json")
    def environment_resource() -> str:
        """Installed solver capabilities and access limits."""
        return json.dumps(environment(install, jobs.paths, settings), ensure_ascii=False)

    @mcp.resource("xpeedic://jobs", mime_type="application/json")
    async def jobs_resource() -> str:
        """List the most recent queued, active or archived jobs."""
        return json.dumps(await asyncio.to_thread(jobs.list_latest), ensure_ascii=False)

    @mcp.resource("xpeedic://jobs/{job_id}/summary", mime_type="application/json")
    def job_resource(job_id: str) -> str:
        """Read the structured summary for one job."""
        return jobs.status(job_id).model_dump_json()

    @mcp.resource("xpeedic://projects/manifest", mime_type="application/json")
    async def projects_resource() -> str:
        """Index native project names within the active workspace allowlist."""
        return json.dumps(await asyncio.to_thread(manifest, jobs.paths), ensure_ascii=False)
