"""Synthetic single-phase PuD traces: one row-set program on N Banks with k subarrays (Parts B2-B4).

The program is the 318-primitive FP8 E4M3 Score program of one row-set of the
e2e attention workload (gpt3-6.7b, l0, ``program.txt`` beside this script,
local rows of subarray-set base 0). Each of the N Banks runs it ``reps``
times in one CHAIN (one outstanding Request per Bank, as in the e2e PuD
phases). Banks are taken BankGroup-first (flat order bg0b0, bg1b0, bg2b0,
bg3b0, bg0b1, ...), as the e2e layout's CHAIN order.

The controller configuration is the e2e one (``simulation_config``) with
NoRefresh (refresh-free PuD steady state), plus PuDEnergy and
CmdTraceRecorder. ``activation_window`` selects the opt-in controller
parameter ``pud_activation_window`` (default ``exempt``: unchanged model).
``TOKEN_PRESETS`` name per-rail charge-token budgets (report §11): each PuD
command is charged its derived ACT-equivalents on one supply rail, x k.

  python -m experiments.pud_peak_power.synth --banks 1 2 4 8 16 --k 1 --csv out.csv
"""
import argparse
import csv
import itertools
import json
from pathlib import Path

import numpy as np
import ramulator

from experiments.pud_peak_power import windows as W
from tools.pud_du_generator.simulate import simulation_config

HERE = Path(__file__).resolve().parent
PROGRAM = HERE / "program.txt"
HEADER = ("PUD_TRACE 3\nPROFILE MIMDRAM-DDR4_8Gb_x8 modeled placement profile v1\n"
          "BANK_LEVELS Channel Rank BankGroup Bank\nBANK_SIZES 1 1 4 4\n")
WINDOWS = {"tFAW": 26, "tRC": 55, "1us": 1201}
# (mode, weights ACT_PUD, ACT_PUD_OC, ACT_PUD_S, ACT_PUD_S_OC, N, terminal PRE) in
# ACT-equivalents of one rail; derivation in the report §10 (Derived, not sourced values).
TOKEN_PRESETS = {
    "token-vpp": ("token", "1,1,1,1,0,0"),            # one raised wordline per subarray = 1
    "token-array": ("token", "0.2,0.2,1,1,1,0"),      # sensing/re-sense = 1, extra restored cell = 0.2
    "token-array-primary": ("token_primary", "0.2,0.2,1,1,1,0"),
}
ACT_CMDS = ("ACT_PUD", "ACT_PUD_OC", "ACT_PUD_S", "ACT_PUD_S_OC")
SENSE_CMDS = ("ACT_PUD_S", "ACT_PUD_S_OC")


def program(path=PROGRAM):
    # "OP ch rank bg bank mat_lo mat_hi k row..." -> (OP, [row...])
    return [(f[0], f[8:]) for f in (line.split() for line in Path(path).read_text().splitlines())]


def bank_of(i):
    return i % 4, i // 4  # (BankGroup, Bank)


def write_trace(path, banks, k, reps, prog=None):
    prog = program() if prog is None else prog
    with open(path, "w") as s:
        s.write(HEADER + "PHASE 0 pud\n")
        for i in range(banks):
            bg, b = bank_of(i)
            s.write(f"CHAIN {bg * 4 + b}\n")
            head = f"0 0 {bg} {b} 0 127 {k}"
            for _ in range(reps):
                for op, rows in prog:
                    s.write(f"{op} {head} {' '.join(rows)}\n")


def run_one(out, banks, k, reps, activation_window="exempt", refresh=False, prog=None, ideal_salp=False,
            ctrl_params=None):
    """``ctrl_params`` (if given) replaces the controller parameters derived from ``activation_window``."""
    out.mkdir(parents=True, exist_ok=True)
    trace = out / "trace.pud"
    write_trace(trace, banks, k, reps, prog)
    if ctrl_params is not None:
        pass
    elif activation_window in TOKEN_PRESETS:
        mode, weights = TOKEN_PRESETS[activation_window]
        ctrl_params = dict(pud_activation_window=mode, pud_activation_weights=weights)
    else:
        ctrl_params = {} if activation_window == "exempt" else dict(pud_activation_window=activation_window)
    frontend, memory, tick_ps = simulation_config(
        trace, argparse.Namespace(ideal_salp=ideal_salp), refresh=refresh, energy_path=out / "energy.json",
        command_trace_path=out / "commands.csv", controller_params=ctrl_params)
    (out / "config.json").write_text(json.dumps(dict(frontend=frontend, memory_system=memory), indent=2))
    sim = ramulator.Simulation(frontend, memory)
    try:
        sim.run()
        stats = sim.stats
    finally:
        sim.finalize()
    record = W.load_record(out / "energy.json.ch0")
    rows = W.load_trace(out / "commands.csv.ch0")
    rec = W.reconstruct(rows, record, k=k, shared_roles=SENSE_CMDS)
    bad = W.validate(rec, record)
    if bad:
        raise RuntimeError(f"reconstruction mismatch {out}: {bad}")
    return stats, record, rows, rec


def act_window_stats(rows, cycles, w=26, k=1):
    """Max / mean number of PuD activation commands (all, sensing, k-weighted) issued per w-cycle window."""
    out = {}
    for name, cmds, weight in (("act_all", ACT_CMDS, 1), ("act_sense", SENSE_CMDS, 1),
                               ("act_all_k", ACT_CMDS, k), ("act_sense_k", SENSE_CMDS, k)):
        x = np.zeros(cycles + 1)
        for clk, cmd, *_ in rows:
            if cmd in cmds:
                x[clk] += weight
        s = W.window_sums(x, w)
        out[f"{name}_per_tFAW_max"] = float(s.max())
        out[f"{name}_per_tFAW_mean"] = float(x.sum() / cycles * w)
    return out


def summarize(banks, k, reps, stats, record, rows, rec, activation_window, n_prog=None):
    tck_ns = record["tck_ps"] / 1000.0
    cycles = record["cycles"]
    n_prim = (len(program()) if n_prog is None else n_prog) * reps * banks
    cmds = len(rows)
    row = dict(banks=banks, k=k, reps=reps, activation_window=activation_window, cycles=cycles,
               time_ns=round(cycles * tck_ns, 1), primitives=n_prim,
               subarray_primitives_per_us=round(n_prim * k / (cycles * tck_ns) * 1000, 2),
               commands=cmds, bus_utilization=round(cmds / cycles, 4),
               avg_total_mw=round(record["average_power_mw"]["total"], 1),
               avg_total_upper_mw=round(record["average_power_mw"]["total_upper"], 1))
    for name, w in WINDOWS.items():
        for series, upper, dyn in (("total", False, False), ("dynamic", False, True),
                                   ("total_upper", True, False), ("dynamic_upper", True, True)):
            mw, _ = W.peak(W.series(rec, upper, dyn), w, tck_ns)
            row[f"peak_{name}_{series}_mw"] = round(mw, 1)
    row.update({k_: round(v, 3) for k_, v in act_window_stats(rows, cycles, 26, k).items()})
    row["energy_total_nj"] = round(record["totals_nj"]["total"], 1)
    row["energy_total_upper_nj"] = round(record["totals_nj"]["total_upper"], 1)
    t = record["totals_nj"]
    units = n_prim * k  # subarray-primitives
    sense_dyn = float(rec["pud_sense"].sum() + rec["conv_actpre"].sum() + rec["array_rdwr"].sum() + rec["io"].sum())
    bg = t["background"] + t["refresh"]
    for rule, dyn in (("primary", t["dynamic"]), ("upper", t["dynamic_upper"]), ("sense", sense_dyn)):
        row[f"dyn_nj_per_subprim_{rule}"] = round(dyn / units, 4)
        row[f"total_nj_per_subprim_{rule}"] = round((dyn + bg) / units, 4)
    row["bg_nj_per_subprim"] = round(bg / units, 4)
    row["bg_salp_extra_nj"] = round(record["energy_nj"]["background_salp_extra"], 1)
    for name, w in WINDOWS.items():
        row[f"peak_{name}_total_sense_mw"] = round(W.peak(W.series(rec, rule="sense"), w, tck_ns)[0], 1)
        row[f"peak_{name}_dynamic_sense_mw"] = round(
            W.peak(W.series(rec, dynamic_only=True, rule="sense"), w, tck_ns)[0], 1)
    row["avg_total_sense_mw"] = round((sense_dyn + bg) / (cycles * tck_ns) * 1000, 1)
    return row


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--banks", type=int, nargs="+", default=[1, 2, 4, 8, 16])
    ap.add_argument("--k", type=int, nargs="+", default=[1])
    ap.add_argument("--reps", type=int, default=4)
    ap.add_argument("--activation-window", nargs="+", default=["exempt"])
    ap.add_argument("--out", type=Path, default=Path("build/peak/synth"))
    ap.add_argument("--csv", type=Path)
    args = ap.parse_args(argv)
    rows_out = []
    for banks, k, aw in itertools.product(args.banks, args.k, args.activation_window):
        d = args.out / f"b{banks}-k{k}-{aw}"
        stats, record, rows, rec = run_one(d, banks, k, args.reps, aw)
        r = summarize(banks, k, args.reps, stats, record, rows, rec, aw)
        rows_out.append(r)
        print({key: r[key] for key in ("banks", "k", "activation_window", "time_ns", "subarray_primitives_per_us",
                                       "bus_utilization", "avg_total_mw", "peak_tFAW_total_mw",
                                       "peak_tFAW_dynamic_mw", "peak_tFAW_total_upper_mw", "peak_1us_total_mw",
                                       "act_all_per_tFAW_max", "act_sense_per_tFAW_max")}, flush=True)
        for f in ("trace.pud", "commands.csv.ch0"):
            (d / f).unlink()
    if args.csv:
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        with open(args.csv, "w", newline="") as f:
            wr = csv.DictWriter(f, fieldnames=list(rows_out[0]), lineterminator="\n")
            wr.writeheader()
            wr.writerows(rows_out)


if __name__ == "__main__":
    main()
