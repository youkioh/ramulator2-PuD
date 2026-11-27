"""E2E GEMV (decode-step attention) at 16 active Banks: k = 1, 2, 4, tFAW off (A) vs on (B).

Report: §27 of docs/pud/references/investigations/2026-11-25-peak-power-and-parallelism.md.

Workload: MHA ``gpt3-6.7b`` (G = 1), FP8 E4M3, existing arithmetic (L0);
(d,u) = (8,4), (4,8) (slide layouts; load B128 = 512 instances per channel)
and (2,2), (4,1) (load F4 = 64 instances). Each load gives 64 x 65,536
instance columns = 64 subarrays, i.e. at every k
exactly 16 Banks x 64/k/16 row-sets: 4 sequential row-sets per Bank at k = 1,
2 lockstep pairs at k = 2, 1 lockstep quad at k = 4 (asserted).
Case A = ``pud_activation_window = exempt`` (default); Case B =
``primitive_strict`` with ``pud_activation_k_exponent = 1``. Refresh on
(AllBank), as in the e2e runs. Points ``*-B64`` are the capacity-consistent
variant (B = 64, 256 instances: 16 Banks at k <= 2, 8 Banks at k = 4).

  python -m experiments.pud_peak_power.e2e_gemv run --jobs 12          # simulate (cached)
  python -m experiments.pud_peak_power.e2e_gemv analyze --jobs 12      # metrics -> data/e2e-gemv.csv
  python -m experiments.pud_peak_power.e2e_gemv figure                 # fig/e2e-gemv-<point>.{svg,png}
"""
import argparse
import csv
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import ramulator

from experiments.pud_e2e_results import sweep
from experiments.pud_peak_power import windows as W
from tools.pud_du_generator import e2e
from tools.pud_du_generator.simulate import simulation_config
from tools.pud_du_generator.trace import _header, _pud_lines

HERE = Path(__file__).resolve().parent
DATA, FIG = HERE / "data", HERE / "fig"
SHAPE = "gpt3-6.7b"
# (d,u) -> load: the batch whose instances fill exactly 64 subarrays (16 Banks x 4), i.e.
# n_inst = 64 x 65,536 / (128 x 2,048 / (d u)) = 16 d u; n_inst = B x H_kv / C_sys = 4 B.
# Capacity-consistent points (suffix -B64): B = B_max = 64 with all 32 layers' KV resident
# (report §27.4): 256 instances = 32 subarrays, so 16 Banks only at k <= 2 (8 Banks at k = 4).
POINTS = {"2x2": ((2, 2), "F4"), "4x1": ((4, 1), "F4"), "8x4": ((8, 4), "B128"), "4x8": ((4, 8), "B128"),
          "8x4-B64": ((8, 4), "B64"), "4x8-B64": ((4, 8), "B64")}
FILLS_16x4 = {"2x2", "4x1", "8x4", "4x8"}  # points whose load fills 16 Banks x 4 subarrays
SELECTED = [tuple(POINTS)]  # --points narrows run / analyze
KS = (1, 2, 4)
CASES = {"A": {}, "B": dict(pud_activation_window="primitive_strict", pud_activation_k_exponent=1.0)}
BANKS = 16
nFAW = 26
WINDOWS = {"tFAW": 26, "tRC": 55, "1us": 1201}
FIRST = ("ACT_PUD_OC", "ACT_PUD_S_OC")


REFRESH = [True]  # set False by --no-refresh (sensitivity: separates refresh from the bus / tFAW losses)


def config(point, k, case):
    du, load = POINTS[point]
    return sweep.config(SHAPE, load, du=du, k=k, controller=CASES[case], refresh=REFRESH[0])


def check_layout(point, cfg):
    """Banks used and row-sets per Bank; every row-set full and every used Bank equally loaded."""
    lay = e2e.build_workload(cfg).layout
    per = {}
    for rs in lay.row_sets:
        per[rs.flat_bank] = per.get(rs.flat_bank, 0) + 1
    k = cfg["k"]
    full = all(rs.used_columns == k * lay.geometry["row_bits"] for rs in lay.row_sets)
    assert full and len(set(per.values())) == 1, (point, k, per)
    if point in FILLS_16x4:
        assert len(per) == BANKS and set(per.values()) == {4 // k}, (point, k, per)
    return dict(row_sets=len(lay.row_sets), banks_used=len(per), row_sets_per_bank=next(iter(per.values())),
                subarrays_used=len(lay.row_sets) * k)


# ---------------------------------------------------------------- simulation
def _run(job):
    point, k, case, out, refresh = job
    REFRESH[0] = refresh
    cfg = config(point, k, case)
    r = e2e.compose(cfg, out, baseline_mode="simulated", keep_trace=True)
    return point, k, case, r["directory"], r["latency"]["ns"]


def run(args):
    jobs = [(pt, k, case, args.out, REFRESH[0]) for pt in SELECTED[0] for k in KS for case in CASES]
    for pt, k, case, _, _ in jobs:
        print(pt, k, case, check_layout(pt, config(pt, k, case)), flush=True)
    for load in sorted({POINTS[pt][1] for pt in SELECTED[0]}):
        e2e.baseline(config(next(pt for pt in SELECTED[0] if POINTS[pt][1] == load), 1, "A"), args.out, "simulated")
    with ProcessPoolExecutor(args.jobs) as pool:
        for du, k, case, d, ns in pool.map(_run, jobs):
            print(du, k, case, round(ns / 1e3, 1), "us", d, flush=True)


# ---------------------------------------------------------------- analysis
def resimulate(sim_dir, out_dir):
    """Re-run the kept trace with its config plus a CmdTraceRecorder (window trace dropped)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = json.loads((sim_dir / "config.json").read_text())
    ctrl = cfg["memory_system"]["controllers"][0]
    plugins = [p for p in ctrl.get("controller_plugins", []) if p["impl"] == "PuDEnergy"]
    for p in plugins:
        p["path"] = str(out_dir / "energy.json")
        p.pop("trace_path", None)
    ctrl["controller_plugins"] = [dict(impl="CmdTraceRecorder", path=str(out_dir / "commands.csv"))] + plugins
    cfg["frontend"]["path"] = str(sim_dir / "trace.pud")
    sim = ramulator.Simulation(cfg["frontend"], cfg["memory_system"])
    try:
        sim.run()
        stats = sim.stats
    finally:
        sim.finalize()
    return stats


def isolated(point, k, kind, scratch):
    """Isolated duration (CK) and command count of every primitive of one program.

    The program runs alone on row-set 0 (one Bank chain, NoRefresh, exempt),
    so each primitive executes without contention (§22's isolated reference).
    """
    cfg = config(point, k, "A")
    wl = e2e.build_workload(cfg)
    lay = wl.layout
    phase = next(p for p in wl.phases if p.kind == "pud" and p.program.kind == kind)
    scratch.mkdir(parents=True, exist_ok=True)
    path = scratch / f"iso-{kind}.pud"
    lines = _pud_lines(lay, phase, lay.row_sets[0].flat_bank, {})[:len(phase.program.primitives)]
    path.write_text(_header(lay) + "PHASE 0 iso\nCHAIN 0\n" + "".join(lines))
    front, memory, _ = simulation_config(path, lay, refresh=False, command_trace_path=scratch / f"iso-{kind}.csv")
    sim = ramulator.Simulation(front, memory)
    try:
        sim.run()
    finally:
        sim.finalize()
    rows = W.load_trace(scratch / f"iso-{kind}.csv.ch0")
    prims = primitives(rows, [(0, 10 ** 12, kind)])[kind]
    assert len(prims) == 1 and len(prims[0]) == len(phase.program.primitives)
    dur = [e - s for s, e in prims[0]]
    cmds = sum(1 for r in rows if r[4] in W.PUD_TYPES)
    return dur, cmds / len(dur)


def primitives(rows, spans):
    """{span label: {flat Bank: [(start, end)]}} for primitives starting inside each span.

    start = issue of the Request's first command, end = terminal PRE + nRP (§22).
    """
    nRP = 17
    out = {lab: {} for _, _, lab in spans}
    open_ = {}
    for clk, cmd, bg, bank, typ in rows:
        if typ not in W.PUD_TYPES:
            continue
        b = bg * 4 + bank
        if cmd in FIRST:
            lab = next((lab for s, e, lab in spans if s <= clk < e), None)
            open_[b] = [clk, None, lab]
        elif cmd == "PREpb":
            # A PREpb with no primitive open closes the row a WR/RD phase left open
            # (issued on behalf of the PuD Request); it is not a primitive's terminal PRE.
            p = open_.pop(b, None)
            if p is not None and p[2] is not None:
                out[p[2]].setdefault(b, []).append((p[0], clk + nRP))
    return {lab: dict(v) for lab, v in out.items()}


def analyze_one(job):
    point, k, case, run_dir, refresh = job
    du = POINTS[point][0]
    REFRESH[0] = refresh
    run_dir = Path(run_dir)
    result = json.loads((run_dir / "result.json").read_text())
    sim_dir = run_dir / "sim"
    work = run_dir / "gemv_analysis"
    stats = resimulate(sim_dir, work)
    orig = json.loads((sim_dir / "stats.json").read_text())
    assert stats["memory_system"]["controller"]["cycles"] == orig["memory_system"]["controller"]["cycles"]
    assert stats["frontend"]["phase_end_cycles"] == orig["frontend"]["phase_end_cycles"]
    record = W.load_record(work / "energy.json.ch0")
    ref = json.loads((sim_dir / "energy.json.ch0").read_text())
    assert record["peak_power_mw"] == ref["peak_power_mw"], "re-simulation peaks differ from the run"
    rows = W.load_trace(work / "commands.csv.ch0")
    rec = W.reconstruct(rows, record, k=k)
    bad = W.validate(rec, record)
    assert not bad, bad
    chips = record["chips"]
    tck_ns = record["tck_ps"] / 1000.0
    manifest = json.loads((sim_dir / "manifest.json").read_text())
    front = stats["frontend"]
    phases = [dict(label=p["label"], kind=p["kind"], start_cycle=s, end_cycle=e)
              for p, s, e in zip(manifest["phases"], front["phase_start_cycles"], front["phase_end_cycles"])]
    pud = [p for p in phases if p["kind"] == "pud"]
    spans = [(p["start_cycle"], p["end_cycle"], p["label"].split("_")[1]) for p in pud]
    prims = primitives(rows, spans)
    cycles = record["cycles"]
    lay = check_layout(point, config(point, k, case))
    banks = lay["banks_used"]
    out = dict(point=point, du=f"{du[0]}x{du[1]}", d=du[0], u=du[1], k=k, case=case, refresh=refresh,
               load=POINTS[point][1], B=result["config"]["shape_dims"]["B"],
               n_inst=result["config"]["sizes"]["n_inst"], chips=chips,
               mode=CASES[case].get("pud_activation_window", "exempt"),
               n_provisioned=banks * k, **lay)
    t_pud = sum(p["end_cycle"] - p["start_cycle"] for p in pud)
    prod = busy = n_prim = 0
    t_p_all, c_all = [], []
    for kind in ("score", "context"):
        iso, c = isolated(point, k, kind, work / "iso")
        per = prims[kind]
        assert len(per) == banks, (kind, len(per))
        n = len(iso)
        for v in per.values():
            assert len(v) == lay["row_sets_per_bank"] * n, (kind, len(v), n)
        p_kind = sum(iso[i % n] for v in per.values() for i in range(len(v)))
        b_kind = sum(e - s for v in per.values() for s, e in v)
        n_kind = sum(len(v) for v in per.values())
        span = next(e - s for s, e, lab in spans if lab == kind)
        out[f"n_avg_{kind}"] = k * p_kind / span
        out[f"pud_{kind}_ns"] = span * tck_ns
        out[f"T_p_{kind}_ck"] = float(np.mean(iso))
        out[f"cmds_per_prim_{kind}"] = c
        prod, busy, n_prim = prod + p_kind, busy + b_kind, n_prim + n_kind
        t_p_all += iso
        c_all.append(c)
    # ---- utilisation (productive / throughput-based N_eff of §22, §24) ----
    out["pud_ns"] = t_pud * tck_ns
    out["step_ns"] = cycles * tck_ns
    out["n_primitives"] = n_prim
    out["n_avg"] = k * prod / t_pud                       # average active subarrays, PuD phases
    out["n_avg_time"] = k * busy / t_pud                  # time-based cross-check (trace intervals)
    # Denominator = maximum active subarrays = (active Banks) x k; also vs 16 x k.
    out["utilisation"] = out["n_avg"] / (banks * k)
    out["utilisation_time"] = out["n_avg_time"] / (banks * k)
    out["utilisation_16k"] = out["n_avg"] / (BANKS * k)
    out["n_avg_step"] = k * prod / cycles                 # same numerator over the whole step
    out["utilisation_step"] = out["n_avg_step"] / (banks * k)
    out["utilisation_step_16k"] = out["n_avg_step"] / (BANKS * k)
    out["subprim_per_us"] = k * n_prim / (t_pud * tck_ns / 1000.0)
    iso_rate = 1000.0 / (float(np.mean(t_p_all)) * tck_ns)  # single subarray, isolated, prim/us
    out["n_avg_throughput"] = out["subprim_per_us"] / iso_rate  # = n_avg (same programs)
    T_p, c = float(np.mean(t_p_all)), float(np.mean(c_all))
    out["T_p_ck"], out["cmds_per_prim"] = T_p, c
    out["pred_bus_cap"] = k * T_p / c
    out["pred_window_cap"] = 4 * T_p / nFAW               # N* = 4 T_p / tFAW (k in {1,2,4})
    caps = [banks * k, out["pred_bus_cap"]] + ([out["pred_window_cap"]] if case == "B" else [])
    out["n_pred"] = min(caps)
    out["pred_error"] = out["n_pred"] / out["n_avg"] - 1
    # ---- FLOPS (logical 2·M·K·N of Score and Context, H §8) ----
    flops = result["throughput"]["core_flops_per_channel"]
    c_sys = result["config"]["host"]["c_sys"]
    out["core_flops_channel"] = flops
    out["pud_gflops_channel"] = flops / out["pud_ns"]      # FLOP/ns = GFLOP/s
    out["e2e_gflops_channel"] = flops / out["step_ns"]
    out["pud_gflops_system"] = out["pud_gflops_channel"] * c_sys
    out["e2e_gflops_system"] = out["e2e_gflops_channel"] * c_sys
    out["c_sys"] = c_sys
    out["tokens_per_s"] = result["throughput"]["tokens_per_s"]
    h = result["latency"]["breakdown_ns"]
    for key in ("pud_score", "pud_context", "write_transfer", "read_transfer", "host_accumulation",
                "host_compute", "transpose"):
        out[f"t_{key}_ns"] = h[key]
    out["baseline_step_ns"] = result["baselines"]["simulated"]["latency"]["ns"]
    out["speedup_vs_baseline"] = out["baseline_step_ns"] / out["step_ns"]
    out["refreshes"] = result["refreshes"]
    out["bus_util_pud"] = sum(1 for r in rows if any(s <= r[0] < e for s, e, _ in spans)) / t_pud
    # ---- power, per chip (DIMM / chips; all chips act in lockstep) ----
    env = record["envelopes_mw"]
    out["env_tfaw_chip_mw"] = env["tfaw"] / chips
    out["env_idd7_chip_mw"] = env["idd7"] / chips
    out["avg_chip_mw"] = result["power"]["dimm_average_mw"] / chips
    out["avg_upper_chip_mw"] = result["power"]["dimm_average_upper_mw"] / chips
    mask_pud = np.zeros(cycles, dtype=bool)
    for p in pud:
        mask_pud[p["start_cycle"]:p["end_cycle"]] = True
    for rule, upper in (("upper", True), ("primary", False)):
        x = W.series(rec, upper, False)
        out[f"avg_pud_{rule}_chip_mw"] = float(x[mask_pud].sum()) / (mask_pud.sum() * tck_ns) * 1000.0 / chips
    for name, w in WINDOWS.items():
        masks = W.phase_masks(phases, cycles, w)
        for scope, mask in (("step", None), ("pud", masks["pud"])):
            for rule, upper in (("upper", True), ("primary", False)):
                for part, dyn in (("total", False), ("dynamic", True)):
                    mw, _ = W.peak(W.series(rec, upper, dyn), w, tck_ns, mask)
                    out[f"peak_{scope}_{name}_{part}_{rule}_chip_mw"] = mw / chips
                    if scope == "step" and part == "total":
                        out[f"peak_step_{name}_total_{rule}_dimm_mw"] = mw
    (work / "commands.csv.ch0").unlink()
    return out


def finish(rows):
    by = {(r["point"], r["k"], r["case"]): r for r in rows}
    for r in rows:
        a = by[(r["point"], r["k"], "A")]
        r["underutil"] = 1 - r["utilisation"]
        r["underutil_bus"] = 1 - a["utilisation"]               # Case A loss: bus, refresh, phase edges
        r["underutil_tfaw"] = max(0.0, a["utilisation"] - r["utilisation"]) if r["case"] == "B" else 0.0
    return rows


def analyze(args):
    jobs = []
    for pt in SELECTED[0]:
        for k in KS:
            for case in CASES:
                cfg = config(pt, k, case)
                key = e2e.config_key(cfg, extra=dict(baseline="simulated", predictor=False, host_cycles_override=None))
                d = args.out / f"{e2e.run_name(cfg)}-{key}"
                assert (d / "sim" / "trace.pud").exists(), d
                jobs.append((pt, k, case, str(d), REFRESH[0]))
    with ProcessPoolExecutor(args.jobs) as pool:
        rows = finish(list(pool.map(analyze_one, jobs)))
    DATA.mkdir(exist_ok=True)
    fields = list(rows[0])
    done = {r["point"] for r in rows}
    if args.csv.exists():  # keep the rows of points not analysed in this call
        rows = [r for r in csv.DictReader(open(args.csv)) if r.get("point", r["du"]) not in done] + rows
        rows.sort(key=lambda r: (list(POINTS).index(r.get("point", r["du"])), int(r["k"]), r["case"]))
    with open(args.csv, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k_: (round(v, 6) if isinstance(v, float) else v) for k_, v in r.items()})
    table([r for r in rows if r.get("point") in done])


def table(rows):
    print("du k case | PuD GFLOPS | e2e GFLOPS | sub-prim/us | step us | PuD us | tFAW peak/chip upper(primary) mW"
          " | 1us peak/chip | N_avg (time) | U | U_step | pred")
    for r in rows:
        print(f"{r['point']} {r['k']} {r['case']} b{r['banks_used']} | {r['pud_gflops_channel']:.1f} | {r['e2e_gflops_channel']:.2f} | "
              f"{r['subprim_per_us']:.1f} | {r['step_ns'] / 1e3:.1f} | {r['pud_ns'] / 1e3:.1f} | "
              f"{r['peak_pud_tFAW_total_upper_chip_mw']:.1f} ({r['peak_pud_tFAW_total_primary_chip_mw']:.1f}) | "
              f"{r['peak_pud_1us_total_upper_chip_mw']:.1f} | {r['n_avg']:.2f} ({r['n_avg_time']:.2f}) | "
              f"{r['utilisation']:.1%} | {r['utilisation_step']:.2%} | {r['n_pred']:.2f}")


# ---------------------------------------------------------------- figure
def figure(args):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    rows = list(csv.DictReader(open(args.csv)))
    FIG.mkdir(exist_ok=True)
    colors = {"A": "#257de0", "B": "#f47230"}  # dataviz reference categorical slots 1, 2
    labels = {"A": "Case A: tFAW not applied to PuD", "B": "Case B: tFAW applied (primitive_strict)"}
    for pt in [p for p in POINTS if any(r.get("point") == p for r in rows)]:
        sel = [r for r in rows if r.get("point") == pt]
        du = sel[0]["du"]
        fig, ax = plt.subplots(1, 3, figsize=(11.5, 4.3))
        panels = (("pud_gflops_channel", "PuD-phase GEMV throughput\n(GFLOPS, one channel / DIMM)", 1.0),
                  ("peak_pud_tFAW_total_upper_chip_mw", "PuD-phase peak power, tFAW window\n(mW per chip, linear k rule)", 1.0),
                  ("utilisation", "PuD compute utilisation\n(avg active / (active Banks x k) subarrays, %)", 100.0))
        x = np.arange(len(KS))
        for a, (col, title, scale) in zip(ax, panels):
            for j, case in enumerate(("A", "B")):
                ys = [float(next(r for r in sel if int(r["k"]) == k and r["case"] == case)[col]) * scale for k in KS]
                bars = a.bar(x + (j - 0.5) * 0.38, ys, 0.36, color=colors[case], label=labels[case], edgecolor="white", linewidth=2)
                for b, y in zip(bars, ys):
                    a.text(b.get_x() + b.get_width() / 2, y, f"{y:.0f}" if y >= 10 else f"{y:.1f}",
                           ha="center", va="bottom", fontsize=8, color="#191919")
            if col.startswith("peak"):
                env = float(sel[0]["env_idd7_chip_mw"])
                a.axhline(env, color="#666666", lw=1, ls="--",
                          label=f"Max. operating power (IDD7), {env:.1f} mW per chip")
            a.set_xticks(x, [f"k = {k}" for k in KS])
            a.set_title(title, fontsize=9.5)
            a.spines[["top", "right"]].set_visible(False)
            a.margins(y=0.15)
        h1, l1 = ax[1].get_legend_handles_labels()
        handles = ax[0].get_legend_handles_labels()[0] + [h for h, l_ in zip(h1, l1) if l_.startswith("Max.")]
        fig.legend(handles=handles, loc="lower center", ncol=3, fontsize=8, frameon=False)
        fig.suptitle(f"gpt3-6.7b decode attention GEMVs, FP8 E4M3, (d,u) = ({du.replace('x', ',')}), "
                     f"B = {sel[0]['B']} ({sel[0]['n_inst']} instances / channel), active Banks at k = 1, 2, 4: "
                     f"{', '.join(next(r['banks_used'] for r in sel if int(r['k']) == k) for k in KS)}\n"
                     f"(DDR4-2400R, 1,024-row subarrays, refresh on)", fontsize=9.5)
        fig.tight_layout(rect=(0, 0.07, 1, 1))
        for ext in ("svg", "png"):
            fig.savefig(FIG / f"e2e-gemv-{pt}.{ext}", dpi=160)
        svg = FIG / f"e2e-gemv-{pt}.svg"  # strip matplotlib's trailing spaces (git diff --check)
        svg.write_text("\n".join(line.rstrip() for line in svg.read_text().split("\n")))
        plt.close(fig)
        print("wrote", FIG / f"e2e-gemv-{pt}.svg")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=("run", "analyze", "figure"))
    ap.add_argument("--jobs", type=int, default=12)
    ap.add_argument("--out", type=Path, default=Path("build/peak/e2e-gemv"))
    ap.add_argument("--csv", type=Path)
    ap.add_argument("--no-refresh", action="store_true", help="NoRefresh sensitivity series")
    ap.add_argument("--points", nargs="+", choices=list(POINTS), help="subset of points")
    args = ap.parse_args(argv)
    if args.points:
        SELECTED[0] = tuple(args.points)
    REFRESH[0] = not args.no_refresh
    if args.csv is None:
        args.csv = DATA / ("e2e-gemv-norefresh.csv" if args.no_refresh else "e2e-gemv.csv")
    {"run": run, "analyze": analyze, "figure": figure}[args.step](args)


if __name__ == "__main__":
    main()
