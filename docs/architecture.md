# Architecture and solver contracts / 架构与求解契约

```mermaid
flowchart TD
    Client --> FastMCP
    FastMCP --> Schema["Pydantic input validation"]
    Schema --> Workspace["Allowlist + read-only roots"]
    Workspace --> Parsers["L1 · Netlist, Touchstone, Hermes, eigen, logs, VTK XML"]
    Workspace --> Scheduler["L2 · Queue, concurrency cap, timeout"]
    Workspace --> Templates["L3 · Python 3.8 replay files"]
    Scheduler --> Runs["Isolated input copies + metadata.json"]
    Runs --> Processes["Headless native executables"]
    Processes --> Artifacts["Parsed progress, result and output paths"]
```

## Workspace and job lifecycle / 工作区与任务

Configure one or more existing absolute roots. Relative paths resolve against the single root when there is exactly one. The server resolves junctions and symbolic links before allowing reads and rejects parent traversal, Windows device/alternate-stream names, and writes beneath configured read-only roots.

A solve uses a new `.xpeedic_mcp_runs/<UTC timestamp>_<job ID>` directory under an explicitly chosen workspace or the first writable allowlisted root. A case gets its own input copies, working directory, temporary environment and output. The server records arguments, timestamps, exit codes and artifacts in `metadata.json`. Queued jobs consume no solver slot. The configured timeout applies to the complete running job, including a parameter or segmented sweep. A server restart makes its archived summaries available for inspection. In-flight jobs belong to the originating process.

Windows assigns a console-hidden launcher to a Job Object before it can start the native solver. The launcher runs the solver on a private Windows desktop so any vendor dialogs remain off the user desktop. The Job Object terminates remaining descendants on cancellation, timeout or service exit. The portable scheduler uses a process group on Unix. The actual vendor executables are Windows-only. HTTP binds to loopback and uses the SDK's origin and host protections. Use stdio for clients that should own their server process.

## Observed 2026.01 entry points / 已核实的入口

| Solver | Invocation and input | Verification boundary |
| --- | --- | --- |
| XSPICE | `xspice.exe -n -b -o analysis.log circuit.sp`. A self-contained XSPICE netlist, `.sp` analysis and Touchstone output option are required for RF summaries. `-n` skips user and local startup files. | 2026.01.6933 checked out its license on the private desktop and produced a 21-point Touchstone result. The double-stub minimum was at 1.00 GHz, with `S11` approximately −185.03 dB and `|S21|` equal to 1. |
| MomSolver | `MomSolver.exe -b <mesh.dat> -p <stack.lyr> -f <start:stop:points:linear> -mt <cores> -o <run> -log <log-directory>`. Preserve the matching exported mesh sidecar files, including `.geom`, `.iris`, `.xtf`, `.dpconfig` or `.rfm` if present. | `-b` must point to an existing mesh file. `-log` takes an existing directory and the binary writes `MomSolver.log` there. The tool wraps a single case. |
| FEM3D | `FEM3D.exe -console -c <design.config>`. Supply `<design>.material`, `<design>_NetInfo.xml`, `<design>/meshParameters.config`, `<design>/Geometry/finalBody.sat` and `<design>/portref` if provided by the export. | 2026.01.1131 checked out `FEM3DSolver` and `FEM3DMesher`, meshed the staged SAT export and ran with one thread. Its cavity `_Results.txt` reported 7.20951 GHz and Q 7251.08. Local runs remove `ENABLE_AUTO_MPI`. |
| FEMMesher | `-new <model-directory>` expects `meshParameters.config` and `Geometry/finalBody.sat` under that directory. Expert modes use prepared packages. HFSS conversion takes a project and a current-mesh file. BDF conversion takes one self-contained BDF/NAS file according to the CLI help. | `-new` accepted a prepared model directory and rejected its config file when passed as the argument. The documented BDF switch rejected the local synthetic tetrahedron with a parameter error. Full HFSS and Expert conversion results require suitable exports. |

`xpeedic_generate_python_script` creates a Python 3.8 template for the embedded host. Pass a path to an operator recorded Python script to replay it with `PROJECT_PATH` and `PARAMETERS` available in the execution namespace. The server writes the template and leaves playback to the operator.

Local read-only verification covered the port-mapped comparison, a 201-point waveguide merge, five cavity modes and four compressed VTU blocks. The FR4 microstrip netlist passed MCP inspection and isolated sweep rewriting with its four built-in `tml` models and two ports.

`xpeedic_job_logs` reports an `HLFEMMesher` FlexLM `-5` under `parsed.diagnostics`. A subsequent `surface clean failed` message is a symptom of that checkout failure. In Hermes 3D, open **Solver Advanced > Mesh Advanced** and switch **Mesh Method** from **Auto** to **TAU** to use `FEM3DMesher` if licensed.

## Limitations / 局限

- MomSolver 2026.01.2745 reached license checkout at one core and received FlexLM `-5` for `IRISSolver`. It returned no Touchstone result. The test reports `xfail` specifically for this response. Explicitly passing `PROGRAMDATA`, `ALLUSERSPROFILE` and the local `LM_LICENSE_FILE` did not change the response.
- The allowlist covers API file access and staging. Native solvers still use their installed runtime, OS and license service. Use trusted exported native CAD and mesh bundles. Keep the HTTP endpoint within the local trust boundary.
- Positional Hermes status files expose raw header codes and mesh checkpoints. The documented job lifecycle comes from process state; reported convergence and progress come from recognizable log lines.
- Discrete Modal sweeps retain the configured in-band grid and report any extra out-of-band solver points they trim. Missing or unexpected in-band grid points fail the job.
- The XSPICE execution subset accepts self-contained netlists with common circuit cards and TML models. External includes, libraries and control blocks are excluded from the execution subset.
- The FEM3D adapter uses an observed SAT export contract. Alternate premeshed layouts, native CAD authoring, multi-rank MPI and vendor SKU-specific mesher modes need their own verified input contract.
- Complex-reference Touchstone is a vendor extension. The parser retains such references; the writer labels files that use that extension. Files with a bare `R` have an unknown reference until the caller supplies a known reference for writing. RF comparisons report trace-wise reference matches and use the values as stored.
