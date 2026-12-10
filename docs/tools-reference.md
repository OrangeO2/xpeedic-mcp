# Tools, resources and prompts / 工具、资源与提示词

Paths are absolute or relative to a single configured allowlist root. Input frequencies are in Hz, dimensions are in meters, and reference impedances are in ohms. Solver logs and large results remain in the run directory. Unless listed otherwise, direct output paths must point to a new file.

## Tools / 工具

| Name | Main inputs and result |
| --- | --- |
| `xpeedic_detect_env` | Installation paths, release, cores and sandbox limits. |
| `xpeedic_inspect_project` | `path`, optional `max_items` per group. Reads a directory or a project marker with its companion folder. |
| `xds_inspect_netlist` | `path`. Summarizes ports, complex impedance, TML models, devices, parameters and analysis directives. |
| `xds_run_xspice` | `path`, optional `parameters`, `sweep`, `freq_points`, `workspace`. Waits and returns a job summary with the Touchstone path, matching minimum and sampled RF metrics. |
| `xds_param_sweep` | `path`, `axes` mapping one or two names to arrays of values, optional fixed `parameters`, `sweep`, `workspace`. Queues at most 128 combinations and writes a CSV with matching and insertion-loss metrics. |
| `xds_run_mom` | `mesh_path`, `stackup_path`, `sweep` with `start_hz/stop_hz/points/method`, optional `cores` and `workspace`. Returns a queued job. |
| `xeds_inspect_design` | `path`, optional `status_path`. Shows Modal/Eigenmode, sweep regions, mesh settings and neighboring status and log information. Hermes config frequencies are displayed in GHz. |
| `xeds_run_fem3d` | `config_path`, optional `overrides` and `workspace`. Overrides support `cores`, `sweep`, `eigen_modes`, `eigen_min_hz` and `max_passes`. Returns a queued job. |
| `xeds_run_segmented_sweep` | `config_path`, `sweep`, optional `points_per_segment`, `cores`, `overlap_tolerance`, `reference_ohms`, `workspace`. Validates each discrete grid and writes a single merged S2P. |
| `xeds_run_mesher` | `mode` (`new`, `tml`, `via`, `cable`, `hfss`, `bdf`), `input_path`, `auxiliary_path` for HFSS, optional `workspace`. Returns a queued job. |
| `xpeedic_job_status` | `job_id`. State, elapsed time, recent observed progress, bounded artifact paths and result. |
| `xpeedic_job_logs` | `job_id`, optional `tail_lines` (1–100 total). Recent lines plus recognized warnings, errors, progress and `parsed.diagnostics` with actionable findings. |
| `xpeedic_job_cancel` | `job_id`. Cancels the queued or active job and returns the resulting state. |
| `rf_parse_touchstone` | `path`, optional `freq_points` (up to 25), `tolerance` and `plot_path` with the viz extra. Reports dB, phase, VSWR, reciprocity, passivity and the S11 minimum. |
| `rf_compare_touchstone` | `left_path`, `right_path`, optional `mapping` and `freq_points`. Returns sample deltas and peak errors across the shared frequency grid. |
| `rf_merge_touchstone` | `input_paths`, `output_path`, optional `step_hz`, `overlap_tolerance` and `reference_ohms`. Checks step, duplicated samples and reference consistency before creating an S2P. |
| `em_parse_eigenmode` | `path`, optional `cavity` (`a_m/b_m/length_m`, optional relative permittivity and permeability) and `limit`. Returns complex frequencies, Q and nearest ideal TE/TM candidate labels. |
| `em_parse_vtu_field` | `path`, optional `field_name`, `complex_layout`, `max_blocks`, `max_fields`. Returns mesh extents, counts, and component/magnitude min, max, mean and RMS. |
| `xpeedic_generate_python_script` | `host` (`XDS` or `XEDS`), `project_path`, `output_path`, optional `parameters` and `recording_path`. Writes a Python 3.8 replay template. |

A regular `sweep` has `start_hz`, `stop_hz` and `step_hz` and includes both endpoints. For example, compare port-swapped circuit and layout traces:

```json
{"left_path":"circuit.s2p","right_path":"layout.s2p","mapping":{"S11":"S22","S21":"S12"},"freq_points":[1000000000]}
```

## Resources and prompts / 资源和提示词

| Resource | Content |
| --- | --- |
| `xpeedic://env` | Solver discovery and sandbox configuration |
| `xpeedic://jobs` | Recent job index |
| `xpeedic://jobs/{job_id}/summary` | One job summary |
| `xpeedic://projects/manifest` | Native project index under the allowlist |

`workflow/double-stub-match`, `workflow/waveguide-cutoff-check` and `workflow/cavity-q-convergence` return domain-specific MCP workflow messages.

## Limitations / 局限

- Touchstone sampling interpolates the complex coefficients. A null dB value represents zero magnitude. VSWR is defined here for real reference impedance and reflection magnitude below one. The S-matrix singular-value check assumes power-wave normalization. The reciprocity test reports matrix symmetry in the original normalization.
- Cavity matches use the nearest ideal frequency for a homogeneous closed rectangular cavity with z along `length_m`. Multiple labels may share that frequency. A zero imaginary part yields null for computed Q.
- VTK XML supports ASCII, inline binary and appended raw/base64 arrays, with optional zlib compression. Six-component fields default to `[Re(x), Re(y), Re(z), Im(x), Im(y), Im(z)]`. Select `interleaved` for component pairs. Counts on the top-level result describe the returned blocks and can count interfaces shared by multiple blocks.
