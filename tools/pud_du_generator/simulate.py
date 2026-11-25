"""Generate, configure and simulate one d/u decode step (WU3.3).

Configuration (H §6, plan WU4.2): GenericDDR, DDR4_PuD_Movement 8Gb x8
2400R one rank, ``MIMDRAM_DDR4_8Gb_x8_v1``, FRFCFS, Open rows, RoBaRaCoCh,
``AllBank`` refresh (``refresh=False`` only for validation),
``write_completion_delay = true``, ``pud_subarray_set_max = 16`` or the ideal
flag, optional ``PuDEnergy`` and ``CmdTraceRecorder`` plugins.

``run`` checks every controller/frontend count against the manifest and the
phase cycle statistics for order and additivity; it raises on any mismatch.
"""
import json
from pathlib import Path
from time import perf_counter

import ramulator
from tools.pud_gemv_generator.targets import target_config

from .layout import DU_PROFILES, DuLayout, du_dram_config
from .shapes import C_SYS_DEFAULT, SHAPES, n_inst_for
from .trace import STAT_NAMES, build_manifest, write_trace
from .workload import DuWorkload

RESULT_SCHEMA = "pud-du-sim"
RESULT_SCHEMA_VERSION = 1


def workload_for(fmt, d_s, u_s, d_c=None, u_c=None, *, shape=None, L=None, G=None, n_inst=None,
                 c_sys=C_SYS_DEFAULT, **layout_kwargs):
    """DuWorkload of a named W §9 shape (L, G, n_inst = B*H_kv/C_sys) or explicit sizes.

    Explicit ``L``/``G``/``n_inst`` override the shape (scaled-down runs).
    """
    if shape is not None:
        s = SHAPES[shape]
        L = s["L"] if L is None else L
        G = s["G"] if G is None else G
        n_inst = n_inst_for(shape, c_sys) if n_inst is None else n_inst
    if None in (L, G, n_inst):
        raise ValueError("give a shape or all of L, G and n_inst")
    return DuWorkload(DuLayout(fmt, L=L, G=G, n_inst=n_inst, d_s=d_s, u_s=u_s, d_c=d_c, u_c=u_c,
                               **layout_kwargs))


def simulation_config(trace_path, layout, *, refresh=True, write_completion_delay=True,
                      energy_path=None, energy_trace_path=None, command_trace_path=None,
                      energy_params=None, controller_params=None):
    """(frontend, memory system) config dicts of the d/u e2e simulation.

    ``controller_params`` adds controller parameters (sensitivity runs only;
    the e2e composer admits ``pud_salp_local_edge_penalty``).
    """
    c = target_config("DDR4")
    # W §10a: the layout's placement profile (1,024 rows/subarray: the frozen v1 profile; 512: r512).
    rows_per_subarray = getattr(layout, "geometry", {}).get("rows_per_subarray", 1024)
    controller = dict(
        impl="GenericDDR", dram=du_dram_config(rows_per_subarray), pud_placement_profile=DU_PROFILES[rows_per_subarray],
        scheduler=dict(impl="FRFCFS"), refresh_manager=dict(impl="AllBank" if refresh else "NoRefresh"),
        row_policy=dict(impl="Open"), addr_mapper=dict(impl="RoBaRaCoCh"),
        write_completion_delay=bool(write_completion_delay))
    if layout.ideal_salp:
        controller["pud_subarray_set_ideal"] = True
    else:
        controller["pud_subarray_set_max"] = 16
    controller.update(controller_params or {})
    plugins = []
    if command_trace_path is not None:
        plugins.append(dict(impl="CmdTraceRecorder", path=str(command_trace_path)))
    if energy_path is not None:
        energy = dict(impl="PuDEnergy", path=str(energy_path), **(energy_params or {}))
        if energy_trace_path is not None:
            energy["trace_path"] = str(energy_trace_path)
        plugins.append(energy)
    if plugins:
        controller["controller_plugins"] = plugins
    frontend = dict(impl="PuDTrace", clock_ratio=1, path=str(trace_path))
    memory = dict(impl="GenericDRAM", clock_ratio=1, channel_mapper=dict(impl="CacheLineInterleave"),
                  controllers=[controller])
    dram = c["dram"]
    tick_ps = dram.to_config()["timing"][dram.timing_params.index("tCK_ps")]
    return frontend, memory, tick_ps


def category(phase):
    """H §6 latency-breakdown category of a manifest phase record."""
    kind = phase["kind"]
    if kind == "pud":
        return "pud_score" if phase["label"].startswith("pud_score") else "pud_context"
    return {"host": "host_compute", "wr": "write_transfer", "rd": "read_transfer",
            "transpose": "transpose"}[kind]


def check_stats(manifest, stats):
    """Raise RuntimeError unless the simulation reproduces the manifest exactly."""
    front = stats["frontend"]
    controller = stats["memory_system"]["controller"]
    expected = manifest["expected"]
    errors = []

    def same(name, got, want):
        if got != want:
            errors.append(f"{name}: simulated {got}, manifest {want}")

    same("physical_requests_submitted", front["physical_requests_submitted"], expected["pud_requests"])
    same("physical_requests_completed", front["physical_requests_completed"], expected["pud_requests"])
    for op, stat in STAT_NAMES.items():
        want = expected["pud_requests_by_type"].get(op, 0)
        same(f"num_pud_{stat}_reqs", controller[f"num_pud_{stat}_reqs"], want)
        same(f"num_pud_{stat}_reqs_completed", controller[f"num_pud_{stat}_reqs_completed"], want)
    same("host_reads_completed", front["host_reads_completed"], expected["host_reads"])
    same("host_writes_completed", front["host_writes_completed"], expected["host_writes"])
    same("num_read_reqs", controller["num_read_reqs"], expected["host_reads"])
    same("num_write_reqs", controller["num_write_reqs"], expected["host_writes"])
    phases = manifest["phases"]
    starts, ends = front["phase_start_cycles"], front["phase_end_cycles"]
    same("phase_ids", list(front["phase_ids"]), [p["id"] for p in phases])
    if len(starts) == len(ends) == len(phases) and phases:
        same("phase 0 start", starts[0], 0)
        same("phase starts", list(starts[1:]), list(ends[:-1]))
        same("controller cycles", controller["cycles"], ends[-1])
        for p, start, end in zip(phases, starts, ends):
            if end - start < p["host_cycles"]:
                errors.append(f"phase {p['label']} shorter than its HOST cycles")
            if p["kind"] == "transpose" and p["host_cycles"] == 0 and end != start:
                errors.append(f"transpose phase {p['label']} has nonzero duration")
    else:
        errors.append("phase statistics have the wrong length")
    if errors:
        raise RuntimeError("d/u simulation mismatch: " + "; ".join(errors))


def run(workload, out, *, shape=None, c_sys=C_SYS_DEFAULT, host_cycles=None, refresh=True,
        energy=False, energy_trace=False, command_trace=False, energy_params=None,
        generate_only=False, controller_params=None):
    """Write trace, manifest and config under ``out``; simulate; check; return the result.

    Files: ``trace.pud``, ``manifest.json``, ``config.json``, ``stats.json``,
    ``result.json`` (and ``energy.json``, ``energy_trace.csv``,
    ``commands.csv.ch0`` when requested).
    """
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    layout = workload.layout
    start = perf_counter()
    trace = write_trace(workload, out / "trace.pud", host_cycles)
    manifest = build_manifest(workload, shape=shape, c_sys=c_sys, host_cycles=host_cycles,
                              trace=dict(file="trace.pud", bytes=trace["bytes"], lines=trace["lines"],
                                         format=trace["format"]))
    generation = perf_counter() - start
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    frontend, memory, tick_ps = simulation_config(
        out / "trace.pud", layout, refresh=refresh,
        energy_path=out / "energy.json" if energy else None,
        energy_trace_path=out / "energy_trace.csv" if energy and energy_trace else None,
        command_trace_path=out / "commands.csv" if command_trace else None,
        energy_params=energy_params, controller_params=controller_params)
    (out / "config.json").write_text(json.dumps(dict(frontend=frontend, memory_system=memory), indent=2) + "\n")
    if generate_only:
        return dict(manifest=manifest, trace_generation_seconds=generation)
    start = perf_counter()
    sim = ramulator.Simulation(frontend, memory)
    try:
        sim.run()
        stats = sim.stats
    finally:
        sim.finalize()
    wall = perf_counter() - start
    (out / "stats.json").write_text(json.dumps(stats, indent=2) + "\n")
    check_stats(manifest, stats)
    front, controller = stats["frontend"], stats["memory_system"]["controller"]
    phases, breakdown = [], {}
    for p, s, e in zip(manifest["phases"], front["phase_start_cycles"], front["phase_end_cycles"]):
        phases.append(dict(id=p["id"], label=p["label"], kind=p["kind"], category=category(p),
                           query=p["query"], start_cycle=s, end_cycle=e, cycles=e - s,
                           host_cycles=p["host_cycles"], bytes=p["bytes"], bursts=p["bursts"]))
        breakdown[category(p)] = breakdown.get(category(p), 0) + e - s
    cycles = controller["cycles"]
    result = dict(
        schema=RESULT_SCHEMA, schema_version=RESULT_SCHEMA_VERSION, manifest="manifest.json",
        variant=manifest["variant"], format=manifest["format"], arithmetic=manifest["arithmetic"],
        du=[manifest[key] for key in ("d_s", "u_s", "d_c", "u_c")], k=manifest["k"],
        refresh_policy="AllBank" if refresh else "NoRefresh", write_completion_delay=True,
        cycles=cycles, tick_duration_ps=tick_ps, latency_ns=cycles * tick_ps / 1000,
        breakdown_cycles=breakdown, phases=phases,
        pud_requests_by_type={op: controller[f"num_pud_{stat}_reqs_completed"]
                              for op, stat in STAT_NAMES.items()},
        host_reads=front["host_reads_completed"], host_writes=front["host_writes_completed"],
        refreshes=controller.get("num_maintenance_reqs"),
        trace_bytes=trace["bytes"], trace_lines=trace["lines"],
        trace_generation_seconds=generation, simulation_wall_seconds=wall,
        # The plugin suffixes its output per Channel (energy.json.ch0).
        energy=sorted(p.name for p in out.glob("energy.json*")) if energy else None)
    (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    return result
