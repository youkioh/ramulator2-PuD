"""Decompose the reported peak power of one e2e attention run (Part B1).

Re-simulates the kept ``sim/trace.pud`` of an ``experiments.pud_e2e_attention``
run (``--keep-trace``) with its own ``config.json`` plus a ``CmdTraceRecorder``,
checks that the offline reconstruction reproduces the plugin's peaks, and
writes per-window-size peaks overall / restricted to PuD, transfer and host
phases, plus a command breakdown of each overall peak window.

  python -m experiments.pud_peak_power.decompose_e2e RUN_DIR --k 1 --csv out.csv
"""
import argparse
import csv
import json
from pathlib import Path

import numpy as np
import ramulator

from experiments.pud_peak_power import windows as W

WINDOWS = {"tFAW": 26, "tRC": 55, "1us": 1201}


def resimulate(sim_dir, out_dir):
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
    (out_dir / "stats.json").write_text(json.dumps(stats, indent=2) + "\n")
    return stats


def phases_of(sim_dir, stats):
    manifest = json.loads((sim_dir / "manifest.json").read_text())
    front = stats["frontend"]
    return [dict(label=p["label"], kind=p["kind"], start_cycle=s, end_cycle=e)
            for p, s, e in zip(manifest["phases"], front["phase_start_cycles"], front["phase_end_cycles"])]


def breakdown(rec, rows, start, w):
    """Energy of each component in [start, start+w) and the commands issued inside it."""
    comp = {c: float(rec[c][start:start + w].sum()) for c in W.COMPONENTS}
    issued = {}
    for clk, cmd, bg, bank, typ in rows:
        if start <= clk < start + w:
            issued[cmd] = issued.get(cmd, 0) + 1
    return comp, issued


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir", type=Path)
    ap.add_argument("--k", type=int, default=1)
    ap.add_argument("--csv", type=Path)
    ap.add_argument("--json", type=Path)
    args = ap.parse_args(argv)
    sim_dir = args.run_dir / "sim" if (args.run_dir / "sim").exists() else args.run_dir
    out_dir = sim_dir.parent / "peak_decomp"
    stats = resimulate(sim_dir, out_dir)
    record = W.load_record(out_dir / "energy.json.ch0")
    rows = W.load_trace(out_dir / "commands.csv.ch0")
    rec = W.reconstruct(rows, record, k=args.k)
    bad = W.validate(rec, record)
    if bad:
        raise SystemExit(f"reconstruction mismatch: {bad}")
    tck_ns = record["tck_ps"] / 1000.0
    phases = phases_of(sim_dir, stats)
    cycles = record["cycles"]
    out_rows, details = [], {}
    for name, w in WINDOWS.items():
        masks = W.phase_masks(phases, cycles, w)
        for scope, mask in [("all", None)] + list(masks.items()):
            for series_name, upper, dyn in (("total", False, False), ("dynamic", False, True),
                                            ("total_upper", True, False), ("dynamic_upper", True, True)):
                mw, start = W.peak(W.series(rec, upper, dyn), w, tck_ns, mask)
                if not np.isfinite(mw):
                    continue
                comp, issued = breakdown(rec, rows, start, w)
                kind = next((p["label"] for p in phases if p["start_cycle"] <= start < p["end_cycle"]), "")
                row = dict(window=name, window_ck=w, scope=scope, series=series_name, peak_mw=round(mw, 2),
                           start_cycle=start, phase_at_start=kind,
                           **{f"{c}_mw": round(v / (w * tck_ns) * 1000.0, 2) for c, v in comp.items()},
                           issued=";".join(f"{c}:{n}" for c, n in sorted(issued.items())))
                out_rows.append(row)
    for r in out_rows:
        if r["series"] in ("total", "dynamic"):
            print({k: r[k] for k in ("window", "scope", "series", "peak_mw", "start_cycle", "phase_at_start",
                                     "conv_actpre_mw", "array_rdwr_mw", "io_mw", "pud_mw", "ref_mw", "bg_mw",
                                     "issued")})
    if args.csv:
        with open(args.csv, "w", newline="") as f:
            wr = csv.DictWriter(f, fieldnames=list(out_rows[0]), lineterminator="\n")
            wr.writeheader()
            wr.writerows(out_rows)
    print("average_power_mw", record["average_power_mw"], "envelopes", record["envelopes_mw"])
    print("validated against plugin peaks: OK")


if __name__ == "__main__":
    main()
