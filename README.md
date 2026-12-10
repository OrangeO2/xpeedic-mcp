# xpeedic-mcp

> 本项目为独立社区开源封装，与芯和半导体（Xpeedic）无官方隶属或背书关系。调用本地求解器需要用户本机具备合法的软件授权。
>
> This is an independent, open-source community integration. It is unaffiliated with and has no endorsement from Xpeedic. Running a local solver requires a valid Xpeedic software license on the user's machine.

面向本地 AI Agent 的 RF 与电磁仿真 MCP 服务。可在任意受支持的平台读取和分析工程数据，在有许可的 Windows 上运行 XDS 与 XEDS / Hermes 3D 求解器。

A local MCP server for RF and electromagnetic simulation agents. Read and analyze project data on supported platforms, and run XDS and XEDS / Hermes 3D solvers on licensed Windows installations.

```mermaid
flowchart LR
    Agent["MCP client"] --> Server["FastMCP · stdio / HTTP"]
    Server --> Files["L1 · Parsers and RF / EM analysis"]
    Server --> Jobs["L2 · Workspace and job manager"]
    Jobs --> Native["XSPICE · MomSolver · FEM3D · FEMMesher"]
    Server --> Scripts["L3 · Python 3.8 replay templates"]
```

## 安装与启动 / Install and run

需要 Python 3.11+、uv 和至少一个已存在的白名单工作目录。PowerShell 示例从仓库根目录运行，应用于 Linux 或 macOS 时将环境变量按 shell 语法设置。默认 stdio 由客户端启动，HTTP 地址为 `http://127.0.0.1:8765/mcp`。

Use Python 3.11+, uv and an existing allowlisted workspace. The PowerShell example starts from the checkout root. Set the same environment variables in your shell on Linux or macOS. Clients normally start the stdio process directly. HTTP listens at `http://127.0.0.1:8765/mcp`.

```powershell
uv sync --locked
$rfWorkspace = (New-Item -ItemType Directory -Force -Path (Join-Path $env:TEMP 'xpeedic-workspace')).FullName
$env:XPEEDIC_MCP_ALLOWED_DIRS = $rfWorkspace
uv run xpeedic-mcp --transport http
```

| 环境变量 / Environment variable | 设置 / Meaning |
| --- | --- |
| `XPEEDIC_MCP_ALLOWED_DIRS` | 工作区绝对路径列表。Windows 用分号，Unix 用冒号。默认空列表。 / Absolute workspace roots, separated by the platform's path separator. Defaults to an empty list. |
| `XPEEDIC_MCP_READ_ONLY_DIRS` | 白名单内只读目录。 / Read-only roots within the allowlist. |
| `XPEEDIC_MCP_XPEEDIC_ROOT` 或 `XPEEDIC_ROOT` | 指定安装目录，未设置时探测系统和 PATH。 / Override the installation root. When unset, the server searches system locations and PATH. |
| `XPEEDIC_MCP_MAX_CORES` | 每个任务的核数上限，默认为 4 和逻辑核数中的较小值。 / Per-job cap, defaults to the lower of four and the logical CPU count. |
| `XPEEDIC_MCP_TIMEOUT` | 作业执行超时，默认 600 秒。 / Run timeout in seconds, default 600. |
| `XPEEDIC_MCP_MAX_CONCURRENT_JOBS` | 同时运行的作业数，默认 1。 / Active job limit, default one. |

## 工具 / Tools

| 范围 / Area | MCP tools |
| --- | --- |
| 环境与工程 / Environment and projects | `xpeedic_detect_env`, `xpeedic_inspect_project` |
| XDS | `xds_inspect_netlist`, `xds_run_xspice`, `xds_param_sweep`, `xds_run_mom` |
| XEDS / Hermes 3D | `xeds_inspect_design`, `xeds_run_fem3d`, `xeds_run_segmented_sweep`, `xeds_run_mesher` |
| 作业 / Jobs | `xpeedic_job_status`, `xpeedic_job_logs`, `xpeedic_job_cancel` |
| 科学后处理 / RF and EM analysis | `rf_parse_touchstone`, `rf_compare_touchstone`, `rf_merge_touchstone`, `em_parse_eigenmode`, `em_parse_vtu_field` |
| 脚本 / Replay | `xpeedic_generate_python_script` |

资源涵盖环境、作业列表、作业摘要和工程清单。工作流提示词涵盖双枝节匹配、矩形波导截止和谐振腔 Q 收敛。工具使用 Hz 和绝对输出路径。按需要传入 `freq_points` 或 `tail_lines` 控制返回大小。详见 [工具手册 / Tool reference](docs/tools-reference.md)。

Resources cover the environment, job list, job summaries and project inventory. Workflow prompts cover double-stub matching, rectangular waveguide cutoff and cavity Q convergence. Tools use Hz and return absolute output paths. Use `freq_points` and `tail_lines` to limit returned data.

## 客户端示例 / Client example

Claude Code 项目级示例。将 `WORKSPACE` 改为允许代理读写的工作区绝对路径；将 `CHECKOUT` 改为仓库绝对路径。

Claude Code project-level example. Replace `WORKSPACE` with an absolute path to a workspace the agent can access, and `CHECKOUT` with the absolute checkout path.

```powershell
claude mcp add --transport stdio --scope project --env 'XPEEDIC_MCP_ALLOWED_DIRS=WORKSPACE' xpeedic-mcp -- uv --directory 'CHECKOUT' run --locked xpeedic-mcp
```

见 [客户端接入 / Client setup](docs/client-setup.md)，含 T3 Code、Claude Code、Cursor 和 Codex。架构与本机命令行边界见 [架构 / Architecture](docs/architecture.md)。

## 开发与验证 / Development and verification

```shell
uv run ruff check .
uv run mypy src
uv run pytest -m "not xpeedic"
uv build
```

在有授权的 Windows 本机运行 `uv run pytest -m xpeedic`。将 `XPEEDIC_MCP_TEST_REFERENCE` 指向本机实验数据目录，可开启只读数据核验与单核 MoM、FEM3D 实测。2026.01 校园网实测中，XSPICE 在 1.00 GHz 得到与解析值吻合的匹配谷值，FEM3D 生成 7.20951 GHz 的谐振腔本征模结果。可选绘图安装 `uv sync --extra viz`。

Run `uv run pytest -m xpeedic` on a licensed Windows installation. Set `XPEEDIC_MCP_TEST_REFERENCE` to include read-only lab-data checks and the single-core MoM and FEM3D runs. On the campus license server, XSPICE 2026.01 reproduced the analytical 1.00 GHz matching minimum and FEM3D produced a 7.20951 GHz cavity eigenmode. Install `uv sync --extra viz` for optional plotting.

## 局限 / Limitations

Windows 求解使用现有网表或已导出的求解输入。Hermes 的三维几何由外部流程准备。FEMMesher 的转换支持取决于安装版本和输入格式，已复现的 2026.01 边界见架构文档。

Windows solvers use existing netlists or exported solver bundles. Prepare Hermes geometry separately. FEMMesher conversion behavior depends on the installed build and input format. See the architecture document for observed 2026.01 behavior.

校内浮动授权服务对 MoM 返回 `IRISSolver` Feature 缺失（FlexLM `-5`），该用例记为 `xfail`，数值求解须使用包含此 Feature 的合法授权。FEMMesher 的 `-BDFConvert` 对合成四面体输入返回参数错误。

The campus floating license server reported `IRISSolver` missing (FlexLM `-5`). That MoM case is reported as `xfail`. A numerical MoM solve requires a license with the feature. FEMMesher `-BDFConvert` returned a parameter error for the synthetic tetrahedron.

[MIT License](LICENSE) · Copyright (c) 2026 OrangeO2
