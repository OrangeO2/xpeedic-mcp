import argparse
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from mcp.server.fastmcp import FastMCP

from xpeedic_mcp import prompts, resources
from xpeedic_mcp.config import Settings
from xpeedic_mcp.core.discovery import discover
from xpeedic_mcp.core.job_manager import Jobs
from xpeedic_mcp.core.sandbox import Workspace
from xpeedic_mcp.tools import jobs, projects, rf, scripts, xds, xeds


def create_server(
    settings: Settings | None = None, *, host: str = "127.0.0.1", port: int = 8765
) -> FastMCP:
    settings = settings or Settings.from_env()
    paths = Workspace(settings.allowed_dirs, settings.read_only_dirs)
    job_manager = Jobs(paths, settings.max_concurrent_jobs, settings.timeout)
    install = discover(settings)

    @asynccontextmanager
    async def lifespan(_: FastMCP) -> AsyncIterator[dict[str, object]]:
        try:
            yield {}
        finally:
            await job_manager.close()

    mcp = FastMCP(
        "xpeedic-mcp",
        host=host,
        port=port,
        lifespan=lifespan,
        stateless_http=False,
        instructions=(
            "Local RF and EM analysis. Supply allowlisted paths and frequency values in Hz. "
            "Use job status and bounded log tails for asynchronous work."
        ),
    )
    projects.register(mcp, paths, install, settings)
    rf.register(mcp, paths)
    jobs.register(mcp, job_manager)
    xds.register(mcp, install, job_manager, settings.max_cores)
    xeds.register(mcp, install, job_manager, settings.max_cores)
    scripts.register(mcp, paths)
    resources.register(mcp, install, job_manager, settings)
    prompts.register(mcp)
    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(prog="xpeedic-mcp")
    parser.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    parser.add_argument("--host", choices=("127.0.0.1", "::1"), default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    options = parser.parse_args()
    port = options.port
    if not 1 <= port <= 65535:
        parser.error("--port must be between 1 and 65535")
    server = create_server(host=options.host, port=port)
    if options.transport == "stdio":
        server.run(transport="stdio")
    else:
        server.run(transport="streamable-http")


if __name__ == "__main__":
    main()
