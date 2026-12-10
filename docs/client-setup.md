# Client setup / 客户端接入

Run `uv sync --locked` in the checkout. Replace `CHECKOUT` and `WORKSPACE` with existing absolute paths. Directory strings use doubled backslashes in JSON on Windows. Use the full path to the uv executable as the command when the client's GUI environment does not inherit PATH. If your installation depends on an explicit license variable, supply it through the client's environment or secret settings.

在仓库中执行 `uv sync --locked`。将 `CHECKOUT` 和 `WORKSPACE` 改为本机已存在的绝对路径。Windows 的 JSON 路径使用双反斜杠。图形客户端未继承 PATH 时可填写 uv 的完整路径。需要显式指定授权变量的安装可通过客户端的环境变量或密钥设置传入。

## T3 Code and Cursor / T3 Code 与 Cursor

Add a stdio MCP server named `xpeedic-mcp` in T3 Code's MCP settings for the current environment or project. Supply the `command`, `args` and `env` fields below. T3's tool-based configuration uses the same fields inside its `server` object. In Cursor, place the JSON in `.cursor/mcp.json` for the project, or use the global MCP settings.

在 T3 Code 的环境或工程 MCP 设置中添加 `xpeedic-mcp`，传输选择 stdio，并填写下列命令、参数和环境变量。Cursor 可把完整 JSON 放到项目的 `.cursor/mcp.json`。

```json
{
  "mcpServers": {
    "xpeedic-mcp": {
      "command": "uv",
      "args": ["--directory", "CHECKOUT", "run", "--locked", "xpeedic-mcp", "--transport", "stdio"],
      "env": {"XPEEDIC_MCP_ALLOWED_DIRS": "WORKSPACE"}
    }
  }
}
```

## Claude Code

```powershell
claude mcp add --transport stdio --scope local --env 'XPEEDIC_MCP_ALLOWED_DIRS=WORKSPACE' xpeedic-mcp -- uv --directory 'CHECKOUT' run --locked xpeedic-mcp --transport stdio
claude mcp list
```

## Codex

```powershell
codex mcp add xpeedic-mcp --env 'XPEEDIC_MCP_ALLOWED_DIRS=WORKSPACE' -- uv --directory 'CHECKOUT' run --locked xpeedic-mcp --transport stdio
codex mcp list
```

## Streamable HTTP

Start the server after setting the workspace environment and register `http://127.0.0.1:8765/mcp` as a Streamable HTTP URL in the client. For Claude Code use the `--transport http` option with the URL as the endpoint. Use `xpeedic_detect_env` to verify the active allowlist and solver discovery.

设置工作区后启动服务，在客户端添加同一 Streamable HTTP URL。调用 `xpeedic_detect_env` 确认白名单和求解器识别结果。

```powershell
$env:XPEEDIC_MCP_ALLOWED_DIRS = 'WORKSPACE'
uv --directory 'CHECKOUT' run --locked xpeedic-mcp --transport http
```

- [Claude Code MCP](https://code.claude.com/docs/en/mcp)
- [Cursor MCP](https://cursor.com/docs/context/mcp)
- [Codex MCP](https://developers.openai.com/codex/mcp)
