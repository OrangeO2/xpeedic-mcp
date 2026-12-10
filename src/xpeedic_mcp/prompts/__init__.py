from mcp.server.fastmcp import FastMCP


def register(mcp: FastMCP) -> None:
    @mcp.prompt(name="workflow/double-stub-match")
    def double_stub(netlist_path: str, target_hz: float = 1e9) -> str:
        """Match a two-stub transmission-line network and compare with a layout."""
        return (
            f"Inspect {netlist_path} using xds_inspect_netlist. Verify the physical input port, "
            f"reference impedances and a sweep around {target_hz:g} Hz. Use xds_run_xspice and "
            "compare the S11 valley and S21 there to a transmission-line calculation. "
            "Use xds_param_sweep for one or two declared tuning parameters. If a layout sweep "
            "is supplied, compare mapped traces using rf_compare_touchstone and record reference differences."
        )

    @mcp.prompt(name="workflow/waveguide-cutoff-check")
    def waveguide(width_m: float, config_path: str = "") -> str:
        """Check rectangular-waveguide cutoff against a Modal or measured sweep."""
        return (
            f"Calculate the vacuum TE10 cutoff c/(2a) for a={width_m:g} m. "
            f"If a Hermes input is supplied ({config_path}), inspect the config and exported solver bundle, "
            "then queue a segmented Modal sweep around cutoff. Use rf_parse_touchstone for "
            "the transmission transition and report native port normalization. Summarize one below-cutoff "
            "and one above-cutoff electric field if VTM/VTU files are available."
        )

    @mcp.prompt(name="workflow/cavity-q-convergence")
    def cavity(results_path: str, a_m: float, b_m: float, length_m: float) -> str:
        """Check rectangular-cavity frequency modes and Q convergence."""
        return (
            f"Read {results_path} using em_parse_eigenmode with cavity dimensions "
            f"{a_m:g}, {b_m:g}, {length_m:g} m. Report near-degenerate analytical labels, "
            "frequency deviations and Q recomputed from the imaginary frequency. "
            "If a prepared solver bundle is supplied, compare two mesh-resolved runs "
            "with different pass counts and inspect DeltaF and Q changes."
        )
