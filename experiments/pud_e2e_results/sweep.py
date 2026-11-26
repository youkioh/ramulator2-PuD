"""Phase-5 sweep driver: every e2e result of the results report (WU5.2-WU5.3).

Each *series* is a list of e2e configurations (``tools.pud_du_generator.e2e``
``make_config``); this script runs them through ``e2e.compose`` (cached under
``--out``, default ``build/pud-e2e/p5``) with ``--jobs`` workers and writes
one compact CSV per series to ``experiments/pud_e2e_results/data/``.

Report: docs/pud/references/investigations/2026-11-20-e2e-attention-energy-results.md

Reproduce everything (about 1-2 h on 48 cores; cached runs are reused):

  python -m experiments.pud_e2e_results.sweep --series all --jobs 48
  python -m experiments.pud_e2e_results.calibrate          # WU5.1 streaming/energy calibrations
  python -m experiments.pud_e2e_results.report             # figures + tables

Loads ("load" column): ``F1`` = the W §9 shape (n_inst = B*H_kv/C_sys = 16,
L = 2048); ``Fn`` multiplies the batch B by n (n_inst x n); ``Bn`` sets the batch to
n; ``Ln`` sets the context length to n; ``Cap`` sets the batch to the W §10a
capacity-derived ``B_max(shape, d, u)`` (all layers resident, ``tools.pud_du_generator.capacity``;
the run is the fixed-batch ``B<B_max>`` configuration, so its cache entry is shared). A larger batch keeps the full-size weight phases (they
do not depend on B) and scales the QKV input bytes and layer FLOPs with B.
"""
import argparse
import csv
from concurrent.futures import ProcessPoolExecutor, as_completed
import itertools
from pathlib import Path
import sys
import traceback

from tools.pud_du_generator import capacity, e2e, host_model
from tools.pud_du_generator.layout import DuLayout, LayoutError
from tools.pud_du_generator.shapes import SHAPES

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
DEFAULT_OUT = Path("build/pud-e2e/p5")
# llama3.1-70b is excluded from the evaluation at the user's direction (2026-11-25, W §9); the
# committed phase5-3 CSVs still contain its earlier fixed-batch rows, which the report omits.
SHAPE_NAMES = ("gpt3-6.7b", "llama3.1-8b")
POW2 = (1, 2, 4, 8, 16, 32, 64, 128)
K_PAGE = (1, 2, 4, 8, 16)
K_ALL = K_PAGE + (64,)  # 64 = ideal flag (k64-ideal)
HEADLINE = "llama3.1-8b"
CAP_SHAPES = ("gpt3-6.7b", "llama3.1-8b")
# Best (d,u) per (shape, load, k) of the E4M3 L0 grids under the phase-5 assumed host model
# (MODEL_VERSION phase5-1/2 CSVs): the "old model" side of the calibration-effect comparison.
PHASE5_BEST = (
    [(s, "F1", (1, 4), k) for s in SHAPE_NAMES for k in (1, 2, 4, 8, 64)]
    + [(s, "F1", (1, 2), 16) for s in SHAPE_NAMES]
    + [(s, load, du, k) for s in SHAPE_NAMES for load in ("F4",)
       for du, k in (((1, 16), 1), ((2, 4), 2), ((2, 4), 4), ((2, 4), 8), ((2, 2), 16), ((1, 2), 64))]
    + [(s, "F16", du, k) for s in SHAPE_NAMES
       for du, k in (((1, 16), 1), ((2, 16), 2), ((4, 4), 4), ((4, 4), 8), ((4, 4), 16), ((2, 4), 64))])
# Host-rate axis (x the calibrated rates; 0 = compute 0) of the GPT-3 GEMV at 256 instances.
RATE_AXIS = (0, 0.25, 0.5, 1, 2, 4)


def shape_for(name, load):
    """Shape dict of a W §9 shape at a load label (F<n>: batch x n; L<n>: context n)."""
    dims = dict(SHAPES[name])
    if load == "F1":
        return name, None
    if load.startswith("F"):
        dims["B"] *= int(load[1:])
    elif load.startswith("B"):
        dims["B"] = int(load[1:])
    elif load.startswith("L"):
        dims["L"] = int(load[1:])
    else:
        raise ValueError(load)
    return f"{name}-{load}", dims


def config(name, load="F1", fmt="fp8-e4m3", du=(4, 8), k=1, *, variant="l0", host=None, energy=None,
           rows=1024, **kw):
    """One sweep configuration. ``rows`` = rows per subarray: 1,024 for the phase-5 series (v1
    profile, combined Score/Context), 512 for the W §10a series (r512 profile, split)."""
    if load == "Cap":
        B = capacity.capacity_batch(name, fmt, du, arith_variant=variant, rows_per_subarray=rows)
        if B < 1:
            raise LayoutError("no batch fits the DRAM at this (d,u)")
        load = f"B{B}"
    label, dims = shape_for(name, load)
    shape = label if dims is None else dict(dims, name=label)
    return e2e.make_config(shape, fmt, du, k, arith_variant=variant, ideal_salp=k > 16, host=host,
                           energy=energy, rows_per_subarray=rows, **kw)


def feasible(cfg):
    """Layout-only feasibility (W §7 rules; cheaper than building the workload)."""
    sz = cfg["sizes"]
    d_s, u_s, d_c, u_c = cfg["du"]
    try:
        DuLayout(cfg["format"], L=sz["L"], G=sz["G"], n_inst=sz["n_inst"], d_s=d_s, u_s=u_s, d_c=d_c,
                 u_c=u_c, k=cfg["k"], ideal_salp=cfg["ideal_salp"], arith_variant=cfg["arith_variant"],
                 optimized_add=cfg["optimized_add"] if cfg["arith_variant"] != "l0" else True,
                 **e2e.geometry_kwargs(cfg))
    except LayoutError:
        return False
    return True


def grid(name, load, fmt="fp8-e4m3", variant="l0", ks=K_ALL, max_du=None, **kw):
    """Every feasible (d,u) (with (d_c,u_c) = (d_s,u_s)) x k (optionally d*u <= max_du)."""
    out = []
    for d, u, k in itertools.product(POW2, POW2, ks):
        if max_du and d * u > max_du:
            continue
        try:
            c = config(name, load, fmt, (d, u), k, variant=variant, **kw)
        except (LayoutError, ValueError):  # Cap: no batch fits / infeasible (d,u)
            continue
        if feasible(c):
            out.append(c)
    return out


def _tag(cfgs, **tags):
    return [(c, dict(tags)) for c in cfgs]


def series_definitions():
    """{series: [(config, tags)]}; tags are extra CSV columns."""
    s = {}
    # WU5.3 headline grids (FP8 E4M3, existing arithmetic L0).
    for load in ("F1", "F4"):
        s[f"grid-e4m3-{load}"] = [x for n in SHAPE_NAMES for x in _tag(grid(n, load), load=load)]
    s["grid-e4m3-L8192"] = _tag(grid(HEADLINE, "L8192"), load="L8192")
    # F16 (256 instances): d*u <= 16 plus (2,16), and (4,8)/(8,4) at k <= 2, where the H §6a
    # predictor puts them within 8% of (or below) the best d*u <= 16 point under the calibrated
    # host model. The other d*u >= 32 points need >10 GB per simulation at this load and are
    # predicted >= 10% slower than the best at every k.
    s["grid-e4m3-F16"] = [x for n in SHAPE_NAMES
                          for x in _tag([c for c in grid(n, "F16")
                                         if c["du"][0] * c["du"][1] <= 16 or c["du"][:2] == [2, 16]
                                         or (c["du"][:2] in ([4, 8], [8, 4]) and c["k"] <= 2)],
                                        load="F16")]
    # Corrected FP8 (opt-in l3-ftz with the optimized adder) comparison series.
    s["grid-e4m3-l3ftz-F1"] = [x for n in SHAPE_NAMES for x in _tag(grid(n, "F1", variant="l3-ftz"), load="F1")]
    s["grid-e4m3-l3ftz-F4"] = _tag(grid(HEADLINE, "F4", variant="l3-ftz"), load="F4")
    # Secondary formats.
    for fmt in ("int8", "fp8-e5m2"):
        s[f"grid-{fmt}-F1"] = [x for n in SHAPE_NAMES for x in _tag(grid(n, "F1", fmt), load="F1")]
    s["grid-int8-F4"] = _tag(grid(HEADLINE, "F4", "int8"), load="F4")
    # 2-Bank transfer finding: row-major WR/RD record order (sensitivity).
    s["order-row"] = [x for load in ("F1", "F4")
                      for x in _tag(grid(HEADLINE, load, ks=K_PAGE, transfer_order="row"), load=load)]
    # V1 row-set weak scaling and V4 units-per-DIMM / sequence-length linearity:
    # llama3.1-8b (4,8) k=1 (8 instances per row-set at L=2048).
    v = []
    for batch in (8, 16, 32, 64, 128, 256, 512):
        load = "F1" if batch == 16 else f"B{batch}"
        v.append((config(HEADLINE, load, du=(4, 8)), dict(load=load, check="V1V4-batch")))
    for L in (4096, 8192, 16384):
        v.append((config(HEADLINE, f"L{L}", du=(4, 8)), dict(load=f"L{L}", check="V4-L")))
    for f in ("F1", "F4", "F16"):
        v.append((config(HEADLINE, f, du=(1, 4)), dict(load=f, check="V4-batch-1x4")))
    s["validate-scaling"] = v
    # V5 refresh on/off.
    s["validate-refresh"] = [(config(HEADLINE, load, du=du, k=k, refresh=r), dict(load=load, check="V5"))
                             for load, du, k in (("F1", (1, 4), 1), ("F1", (4, 8), 1), ("F4", (1, 4), 4))
                             for r in (True, False)]
    # Sensitivities at the headline points (the grids' best points, llama3.1-8b).
    sens = []
    for load, du, k in SENSITIVITY_POINTS:
        def add(tag, **kw):
            c = config(HEADLINE, load, du=du, k=k, **kw)
            if feasible(c):
                sens.append((c, dict(load=load, sensitivity=tag)))
        add("default")
        for tag, host in sensitivity_hosts():
            add(tag, host=host)
        add("io_energy_pj_per_bit=5.5", energy=dict(io_energy_pj_per_bit=5.5))
        add("transfer_granularity=row_burst", transfer_granularity="row_burst")
        add("transfer_order=row", transfer_order="row")
        if k > 1:
            for p in (2, 5, 10):
                add(f"salp_penalty={p}", controller=dict(pud_salp_local_edge_penalty=p))
    s["sensitivity"] = sens
    # Host compute rate x full grid (where host cost overtakes depends on it).
    s["grid-rate-scale"] = [x for load in ("F1", "F4") for scale in (0.25, 4)
                            for x in _tag(grid(HEADLINE, load, ks=K_PAGE, host=dict(host_rate_scale=scale)),
                                          load=load, sensitivity=f"host_rate_scale={scale}")]
    # Calibration effect: the phase-5 assumed host model (legacy parameters) at the phase-5 best points
    # and at the calibrated best points (same simulator, same energy default).
    legacy = host_model.legacy_overrides("fp8-e4m3")
    pts = dict.fromkeys(PHASE5_BEST + CALIBRATED_BEST)
    s["calibration-legacy"] = [(config(n, load, du=du, k=k, host=legacy), dict(load=load, sensitivity="phase5-host"))
                               for n, load, du, k in pts]
    # GPT-3 GEMV at 256 instances across the host-rate axis, both compositions (review R8/R9).
    # W §10a capacity-derived batch (r512 profile, Score/Context split, all layers resident):
    # every feasible (d,u) at B = B_max(shape, d, u), k <= 16. llama3.1-70b is analysed but not
    # simulated (its nominal weights alone exceed the 8 x 8 GiB system; results report §11).
    s["cap-e4m3-r512"] = [x for n in CAP_SHAPES for x in _tag(grid(n, "Cap", ks=K_PAGE, rows=512), load="Cap")]
    # Geometry before/after at fixed batch: published best points (phase-5 CSVs, 1,024 rows) re-run on r512.
    s["fixed-r512"] = [(config(n, load, du=du, k=k, rows=512), dict(load=load, check="geometry-r512"))
                       for n in CAP_SHAPES for load, du, k in FIXED_R512_POINTS]
    # Capacity-derived batch: secondary formats and the corrected FP8 variant (d*u >= 4; d*u < 4 is never
    # best and is the most expensive to simulate), k = 1 and k = 8 (99% of the k = 16 throughput).
    s["cap-formats-r512"] = [
        x for n in CAP_SHAPES for fmt, variant in (("int8", "l0"), ("fp8-e5m2", "l0"), ("fp8-e4m3", "l3-ftz"))
        for x in _tag([c for c in grid(n, "Cap", fmt, variant, ks=(1, 8), rows=512) if c["du"][0] * c["du"][1] >= 4],
                      load="Cap")]
    # Capacity-derived batch: sensitivities at the best points (E4M3 L0; (4,4) is best at every k >= 4,
    # (1,16) at k = 1, for both shapes).
    sens = []
    for n in CAP_SHAPES:
        def add(tag, du, k, **kw):
            sens.append((config(n, "Cap", du=du, k=k, rows=512, **kw), dict(load="Cap", sensitivity=tag)))
        for k in (4, 8, 16):
            for pen in (2, 5, 10):
                add(f"salp_penalty={pen}", (4, 4), k, controller=dict(pud_salp_local_edge_penalty=pen))
        for du, k in (((1, 16), 1), ((4, 4), 4), ((4, 4), 8), ((4, 4), 16)):
            add("transposition=cpu_v2h", du, k, host=dict(transposition="cpu_v2h"))
            add("host_overlap=max", du, k, host=dict(host_overlap="max"))
            # Host-side dispatch of the WR/RD transfer phases (uncharged by default, H §10).
            add("transfer_dispatch=on", du, k, host=dict(transfer_dispatch="on"))
            add("transfer_dispatch=on,host_overlap=max", du, k, host=dict(transfer_dispatch="on", host_overlap="max"))
        for du, k in (((1, 16), 1), ((4, 4), 16)):
            for scale in (0, 0.25, 4):
                for rule in ("sum", "max"):
                    add(f"host_rate_scale={scale},host_overlap={rule}", du, k,
                        host=dict(host_rate_scale=scale, host_overlap=rule))
    s["cap-sens-r512"] = sens
    s["gpt3-f16-axis"] = [(config("gpt3-6.7b", "F16", du=du, k=k,
                                  host=dict(host_rate_scale=scale, host_overlap=rule)),
                           dict(load="F16", sensitivity=f"host_rate_scale={scale},host_overlap={rule}"))
                          for du, k in GPT3_F16_POINTS for scale in RATE_AXIS for rule in ("sum", "max")]
    return s


# Sensitivity points: best (d,u) of the calibrated llama3.1-8b E4M3 grids (F1 k=1, 4; F4 k=1, 4).
SENSITIVITY_POINTS = [("F1", (1, 4), 1), ("F1", (1, 4), 4), ("F4", (1, 16), 1), ("F4", (2, 4), 4)]
# Best (d,u) per (shape, load, k) of the calibrated E4M3 L0 grids where it differs from PHASE5_BEST
# (from the regenerated CSVs; every other best point is unchanged).
CALIBRATED_BEST = ([(s, "F4", (2, 1), 64) for s in SHAPE_NAMES] + [(s, "F16", (4, 8), 2) for s in SHAPE_NAMES]
                   + [(s, "F16", (4, 2), 64) for s in ("llama3.1-8b",)])
# Published best points re-simulated on the 512-row geometry (fixed batch, before/after).
FIXED_R512_POINTS = (("F1", (1, 4), 1), ("F1", (1, 4), 4), ("F4", (1, 16), 1), ("F4", (2, 4), 8),
                     ("F16", (1, 16), 1), ("F16", (4, 8), 2), ("F16", (4, 4), 4), ("F16", (4, 4), 16))
# GPT-3 F16 points of the rate axis: the best (d,u) per k <= 16 of the calibrated grid.
GPT3_F16_POINTS = (((1, 16), 1), ((4, 8), 2), ((4, 4), 4), ((4, 4), 8), ((4, 4), 16))


def sensitivity_hosts():
    """(tag, host overrides) of the host-model sensitivities (H §8, §10)."""
    out = [(f"host_power={i}/{a}", dict(p_idle_w=i, p_active_w=a))
           for i, a in ((25, 75), (100, 300), (50, 250))]
    # TDP anchor: 210 W from a Supermicro CPU table, not verified on the AMD datasheet (methodology §3.1).
    out.append(("host_power=50/210(TDP-unverified)", dict(p_idle_w=50, p_active_w=210)))
    out += [(f"host_rate_scale={x}", dict(host_rate_scale=x)) for x in (0.25, 4, 0)]
    out += [("host_dispatch_ns=2110(spin)", dict(host_dispatch_ns=host_model.DISPATCH_SPIN_NS)),
            ("host_dispatch_ns=0", dict(host_dispatch_ns=0)),
            ("compute=0,dispatch=0", dict(host_rate_scale=0, host_dispatch_ns=0)),
            ("host_overlap=max", dict(host_overlap="max")),
            ("host_overlap=max,host_rate_scale=0.25", dict(host_overlap="max", host_rate_scale=0.25)),
            ("baseline_compute=none", dict(baseline_compute="none")),
            ("baseline_compute=naive", dict(baseline_compute="naive")),
            ("gemv_compute_bound=on", dict(gemv_compute_bound="on")),
            ("transposition=cpu_v2h", dict(transposition="cpu_v2h")),
            ("phase5-host", host_model.legacy_overrides("fp8-e4m3"))]
    out += [(f"eta_mem={eta}", dict(eta_mem=eta)) for eta in (0.6, 1.0)]
    return out


# ---- compact CSV row ---------------------------------------------------------------
def _phase_ck_per_burst(result, kind):
    phases = [p for p in result["phases"] if p["kind"] == kind and p["bursts"]]
    bursts = sum(p["bursts"] for p in phases)
    return sum(p["cycles"] for p in phases) / bursts if bursts else None


COLUMNS = (
    "shape", "format", "arith_variant", "d_s", "u_s", "d_c", "u_c", "k", "variant", "transfer_granularity",
    "transfer_order", "salp_local_edge_penalty", "refresh", "L", "G", "n_inst", "row_set_count",
    "sequential_row_sets_per_bank", "host_adds", "latency.ns", "latency.headline_ns.pud",
    "latency.headline_ns.readback", "latency.headline_ns.host_accumulation", "latency.headline_ns.write",
    "latency.headline_ns.host_other", "latency.breakdown_ns.pud_score", "latency.breakdown_ns.pud_context",
    "throughput.core_flops_per_s_system", "throughput.layer_flops_per_s_system", "throughput.tokens_per_s",
    "energy_nj.pud_dynamic", "energy_nj.pud_dynamic_upper", "energy_nj.conventional", "energy_nj.io",
    "energy_nj.background", "energy_nj.background_upper", "energy_nj.refresh", "energy_nj.dram_total",
    "energy_nj.dram_total_upper", "energy_nj.host_traffic_dram_analytical", "energy_nj.host",
    "flops_per_j.core", "flops_per_j.core_with_host", "flops_per_j.layer", "flops_per_j.layer_with_host",
    "flops_per_j.core_upper", "flops_per_j.layer_with_host_upper", "power.dimm_average_mw",
    "power.system_average_w", "power.system_average_without_host_w",
    "power.peak.tFAW.dimm_total_mw", "power.peak.tFAW.dimm_total_upper_mw", "power.peak.tFAW.vs_idd7_envelope",
    "power.peak.tFAW.vs_tfaw_envelope", "power.peak.tFAW.vs_idd7_envelope_upper",
    "power.peak.tRC.dimm_total_mw", "power.peak.1us.dimm_total_mw", "power.peak.1us.vs_idd7_envelope",
    "power.peak.tFAW.system_w", "bus.utilization", "bus.max_phase_utilization", "bus.flagged",
    "data_movement.wr_bytes", "data_movement.rd_bytes", "cross_check.total_ns",
    "cross_check.transfer_efficiency", "comparison.analytical_ns", "comparison.simulated_ns",
    "comparison.speedup_vs_simulated", "comparison.speedup_vs_analytical",
    "comparison.energy_ratio_vs_simulated.layer_with_host", "comparison.energy_ratio_vs_simulated.core",
    "prior_art.total_nj", "refreshes", "latency.host_ns_by_kind.dispatch", "latency.host_ns_by_kind.memory",
    "latency.host_ns_by_kind.accumulation", "latency.host_ns_by_kind.elementwise",
    "latency.host_ns_by_kind.gemv_compute", "latency.host_ns_by_kind.transpose", "latency.breakdown_ns.transpose",
    "B", *(f"capacity.{name}" for name in e2e.CAPACITY_COLUMNS), "capacity.feasible_column_layout",
    "capacity.B_max_column_layout",
)


def compact_row(result, tags):
    flat = e2e.flat_row(result)
    row = dict(tags)
    for name in COLUMNS:
        row[name] = flat.get(name)
    row["B"] = result["config"]["shape_dims"]["B"]
    row["banks_used"] = result["manifest"]["banks_used"]
    row["wr_ck_per_burst"] = _phase_ck_per_burst(result, "wr")
    row["rd_ck_per_burst"] = _phase_ck_per_burst(result, "rd")
    row["refreshes"] = result.get("refreshes")
    base = (result.get("baselines") or {}).get("simulated")
    if base:
        for key in ("pud", "readback", "host_accumulation", "write", "host_other"):
            row[f"baseline.headline_ns.{key}"] = base["latency"]["headline_ns"][key]
        row["baseline.flops_per_j.layer_with_host"] = base["flops_per_j"]["layer_with_host"]
        row["baseline.flops_per_j.layer"] = base["flops_per_j"]["layer"]
        row["baseline.energy_nj.dram_total"] = base["energy_nj"]["dram_total"]
        row["baseline.energy_nj.host"] = base["energy_nj"]["host"]
        row["baseline.power.dimm_average_mw"] = base["power"]["dimm_average_mw"]
        row["baseline.power.peak.tFAW.dimm_total_mw"] = base["power"]["peak"]["tFAW"]["dimm_total_mw"]
        row["baseline.bus.utilization"] = base["bus"]["utilization"]
        row["baseline.rd_ck_per_burst"] = _phase_ck_per_burst(base, "rd")
        for kind, ns in base["latency"]["host_ns_by_kind"].items():
            row[f"baseline.host_ns_by_kind.{kind}"] = ns
        row["baseline.latency.ns"] = base["latency"]["ns"]
    row["key"] = result["key"]
    # 6 significant digits keep the committed CSVs small (tables quote <= 4).
    return {k: float(f"{v:.6g}") if isinstance(v, float) else v for k, v in row.items()}


def _run(job):
    cfg, out = job
    try:
        return e2e.compose(cfg, out, baseline_mode="simulated"), None
    except Exception:  # report and continue: one failed point must not lose the sweep
        return None, traceback.format_exc()


# Processor-only baseline at its own capacity-limited batch (horizontal KV, no layout overhead) and at
# every capacity-derived PuD batch of cap-e4m3-r512 (W §10a, results report §11).
BASELINE_SERIES = {"cap-proc": CAP_SHAPES}


def baseline_series_items(name):
    items = []
    for shape in BASELINE_SERIES[name]:
        own = capacity.processor_capacity(shape)["B_max"]
        pud = sorted({c["shape_dims"]["B"] for c, _ in series_definitions()["cap-e4m3-r512"]
                      if c["shape"].startswith(shape)})
        for B in sorted(set(pud) | {own}):
            items.append((config(shape, f"B{B}", rows=512), dict(load="Cap", own_capacity=B == own)))
    return items


def run_baseline_series(name, out, jobs):
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for cfg, tags in baseline_series_items(name):
        b = e2e.baseline(cfg, out, "simulated")
        sim = b["simulated"]
        row = dict(tags, shape=cfg["shape"], B=cfg["shape_dims"]["B"], n_inst=cfg["sizes"]["n_inst"],
                   **{"capacity.B_max_processor": capacity.processor_capacity(capacity.base_shape(cfg["shape"]))["B_max"]})
        flat = {}
        for section in ("latency", "throughput", "energy_nj", "flops_per_j", "power", "bus", "data_movement"):
            e2e._flatten(section, sim.get(section), flat)
        row.update({k: v for k, v in flat.items() if not k.startswith("latency.breakdown")})
        row["analytical_ns"] = b["analytical"]["ns"]
        rows.append({k: float(f"{v:.6g}") if isinstance(v, float) else v for k, v in row.items()})
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with open(DATA / f"{name}.csv", "w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return len(rows), []


def run_series(name, items, out, jobs):
    out.mkdir(parents=True, exist_ok=True)
    # Shared processor-only baselines first (one per shape/host/energy config).
    seen = set()
    for cfg, _ in items:
        bkey = e2e.config_key(e2e.baseline_config(cfg), extra="baseline")
        if bkey not in seen:
            seen.add(bkey)
            e2e.baseline(cfg, out, "simulated")
    rows, failures = [None] * len(items), []
    with ProcessPoolExecutor(jobs) as pool:
        futures = {pool.submit(_run, (cfg, out)): i for i, (cfg, _) in enumerate(items)}
        for n, future in enumerate(as_completed(futures), 1):
            i = futures[future]
            result, error = future.result()
            if error:
                failures.append((e2e.run_name(items[i][0]), error))
                print(f"[{name}] FAILED {e2e.run_name(items[i][0])}\n{error}", file=sys.stderr)
                continue
            rows[i] = compact_row(result, items[i][1])
            if n % 10 == 0 or n == len(items):
                print(f"[{name}] {n}/{len(items)}", file=sys.stderr, flush=True)
    rows = [r for r in rows if r]
    DATA.mkdir(parents=True, exist_ok=True)
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with open(DATA / f"{name}.csv", "w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return len(rows), failures


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--series", nargs="+", default=["all"])
    p.add_argument("--jobs", type=int, default=8)
    p.add_argument("--out", type=Path, default=DEFAULT_OUT)
    p.add_argument("--exclude", nargs="*", default=[], help="series to skip (e.g. run F16 separately)")
    p.add_argument("--list", action="store_true", help="print series sizes and exit")
    args = p.parse_args(argv)
    defs = series_definitions()
    order = ("grid-e4m3-F1", "grid-e4m3-F4", "validate-scaling", "validate-refresh", "sensitivity",
             "grid-e4m3-l3ftz-F1", "grid-int8-F1", "grid-fp8-e5m2-F1", "grid-e4m3-L8192", "grid-e4m3-l3ftz-F4",
             "grid-int8-F4", "order-row", "grid-rate-scale", "grid-e4m3-F16", "calibration-legacy",
             "gpt3-f16-axis", "cap-e4m3-r512", "cap-proc", "fixed-r512", "cap-formats-r512",
             "cap-sens-r512")
    names = sorted(list(defs) + list(BASELINE_SERIES), key=lambda n: order.index(n) if n in order else len(order)) \
        if args.series == ["all"] else args.series
    names = [n for n in names if n not in args.exclude]
    if args.list:
        for n in names:
            print(n, len(baseline_series_items(n)) if n in BASELINE_SERIES else len(defs[n]))
        return 0
    bad = 0
    for n in names:
        if n in BASELINE_SERIES:
            count, failures = run_baseline_series(n, args.out, args.jobs)
        else:
            count, failures = run_series(n, defs[n], args.out, args.jobs)
        print(f"{n}: {count} rows, {len(failures)} failures")
        bad += len(failures)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
