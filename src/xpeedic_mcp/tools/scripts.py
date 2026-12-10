from typing import Any

from mcp.server.fastmcp import FastMCP

from xpeedic_mcp.core.sandbox import Workspace
from xpeedic_mcp.models import ParameterValues, PathArgument
from xpeedic_mcp.runners.script_gen import Host, script_text
from xpeedic_mcp.tools.projects import CREATES


def register(mcp: FastMCP, paths: Workspace) -> None:
    @mcp.tool(annotations=CREATES)
    def xpeedic_generate_python_script(
        host: Host,
        project_path: PathArgument,
        output_path: PathArgument,
        parameters: ParameterValues | None = None,
        recording_path: PathArgument | None = None,
    ) -> dict[str, Any]:
        """Write a Python 3.8 replay template for an operator's optional recorded automation."""
        project = paths.file(project_path, ".xds" if host == "XDS" else ".xeds")
        recording = paths.file(recording_path, ".py") if recording_path else None
        output = paths.output_file(output_path, ".py")
        script = script_text(host, project, parameters or {}, recording)
        with output.open("x", encoding="utf-8", newline="\n") as file:
            file.write(script)
        return {
            "path": str(output),
            "host": host,
            "python": "3.8",
            "project_path": str(project),
            "has_recording": recording is not None,
        }
