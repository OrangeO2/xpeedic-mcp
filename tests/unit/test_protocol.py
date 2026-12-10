import ast
import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import httpx
from jsonschema import Draft202012Validator
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from xpeedic_mcp.core.job_manager import Jobs
from xpeedic_mcp.core.sandbox import Workspace

TOOLS = set(
    """
xpeedic_detect_env xpeedic_inspect_project xds_inspect_netlist xds_run_xspice
xds_param_sweep xds_run_mom xeds_inspect_design xeds_run_fem3d xeds_run_segmented_sweep
xeds_run_mesher xpeedic_job_status xpeedic_job_logs xpeedic_job_cancel rf_parse_touchstone
rf_compare_touchstone rf_merge_touchstone em_parse_eigenmode em_parse_vtu_field
xpeedic_generate_python_script
""".split()
)
RESOURCES = {"xpeedic://env", "xpeedic://jobs", "xpeedic://projects/manifest"}
PROMPTS = {
    "workflow/double-stub-match",
    "workflow/waveguide-cutoff-check",
    "workflow/cavity-q-convergence",
}


async def test_stdio_protocol(fixtures: Path, tmp_path: Path) -> None:
    for path in fixtures.glob("*.*"):
        shutil.copyfile(path, tmp_path / path.name)
    (tmp_path / "synthetic.xds").write_text("Original synthetic project marker\n", encoding="ascii")
    paths = Workspace((tmp_path,))
    jobs = Jobs(paths, 1, 4)

    async def operation(_):
        return {"synthetic": True}

    job = jobs.submit("protocol_fixture", None, {}, operation)
    await jobs.wait(job.job_id)
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "xpeedic_mcp.server"],
        env={
            "XPEEDIC_MCP_ALLOWED_DIRS": str(tmp_path),
            "XPEEDIC_MCP_READ_ONLY_DIRS": "",
            "XPEEDIC_MCP_XPEEDIC_ROOT": str(tmp_path / "no-install"),
        },
    )
    async with stdio_client(parameters) as (read, write), ClientSession(read, write) as session:
        initialized = await session.initialize()
        assert initialized.serverInfo.name == "xpeedic-mcp"
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
        assert set(tools) == TOOLS
        for tool in tools.values():
            Draft202012Validator.check_schema(tool.inputSchema)
            assert tool.outputSchema is not None
            Draft202012Validator.check_schema(tool.outputSchema)
        assert {str(item.uri) for item in (await session.list_resources()).resources} == RESOURCES
        assert {
            item.uriTemplate for item in (await session.list_resource_templates()).resourceTemplates
        } == {
            "xpeedic://jobs/{job_id}/summary",
        }
        assert {item.name for item in (await session.list_prompts()).prompts} == PROMPTS
        for uri in (*RESOURCES, f"xpeedic://jobs/{job.job_id}/summary"):
            [resource] = (await session.read_resource(uri)).contents
            document = json.loads(resource.text)
            assert isinstance(document, (dict, list))
        prompt = await session.get_prompt(
            "workflow/double-stub-match", {"netlist_path": "double_stub.sp"}
        )
        assert "xds_run_xspice" in prompt.messages[0].content.text

        samples = {
            "xpeedic_detect_env": {},
            "xpeedic_inspect_project": {"path": "."},
            "xds_inspect_netlist": {"path": "double_stub.sp"},
            "xeds_inspect_design": {"path": "modal.config"},
            "xpeedic_job_status": {"job_id": job.job_id},
            "xpeedic_job_logs": {"job_id": job.job_id, "tail_lines": 1},
            "xpeedic_job_cancel": {"job_id": job.job_id},
            "rf_parse_touchstone": {"path": "legacy.s2p", "freq_points": [1e9]},
            "rf_compare_touchstone": {
                "left_path": "legacy.s2p",
                "right_path": "vendor_order.s2p",
                "mapping": {"S11": "S22", "S21": "S12"},
            },
            "rf_merge_touchstone": {
                "input_paths": ["segment_high.s2p", "segment_low.s2p"],
                "output_path": "merged.s2p",
            },
            "em_parse_eigenmode": {
                "path": "resonator_Results.txt",
                "cavity": {"a_m": 0.1, "b_m": 0.06, "length_m": 0.15},
            },
            "em_parse_vtu_field": {"path": "field.vtm"},
            "xpeedic_generate_python_script": {
                "project_path": "synthetic.xds",
                "output_path": "replay.py",
                "host": "XDS",
            },
        }
        for name, arguments in samples.items():
            result = await session.call_tool(name, arguments)
            assert result.isError is False, (name, result)
            assert result.structuredContent is not None
            Draft202012Validator(tools[name].outputSchema).validate(result.structuredContent)
        ast.parse((tmp_path / "replay.py").read_text(encoding="utf-8"), feature_version=(3, 8))
        assert (await session.call_tool("rf_parse_touchstone", {"path": "../outside.s2p"})).isError
        assert (
            await session.call_tool("xpeedic_job_logs", {"job_id": "invalid", "tail_lines": 1000})
        ).isError
        result = await session.call_tool("xeds_run_fem3d", {"config_path": "modal.config"})
        assert result.isError and "missing" in result.content[0].text


async def test_streamable_http_protocol(tmp_path: Path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    environment = {
        **os.environ,
        "XPEEDIC_MCP_ALLOWED_DIRS": str(tmp_path),
        "XPEEDIC_MCP_READ_ONLY_DIRS": "",
        "XPEEDIC_MCP_XPEEDIC_ROOT": str(tmp_path / "no-install"),
    }
    url = f"http://127.0.0.1:{port}/mcp"
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "xpeedic_mcp.server",
        "--transport",
        "http",
        "--port",
        str(port),
        env=environment,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    try:
        async with asyncio.timeout(30), httpx.AsyncClient() as client:
            while True:
                try:
                    await client.get(url)
                    break
                except httpx.TransportError:
                    assert process.returncode is None
                    await asyncio.sleep(0.05)
            async with (
                streamable_http_client(url) as (read, write, _),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                assert {tool.name for tool in (await session.list_tools()).tools} == TOOLS
                response = await session.call_tool("xpeedic_detect_env", {})
                assert not response.isError
                assert response.structuredContent["sandbox"]["allowed_dirs"] == [str(tmp_path)]
            denied = await client.get(url, headers={"Origin": "https://example.invalid"})
            assert denied.status_code == 403
    finally:
        if process.returncode is None:
            process.terminate()
        await process.wait()
