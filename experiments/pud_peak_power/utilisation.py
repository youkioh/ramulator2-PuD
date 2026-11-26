"""PuD compute-resource utilisation under tFAW accounting variants (BLP x SALP grid).

Question: with Bank-level (BLP, active Banks at k = 1) and subarray-level
(SALP, lockstep k-subarray commands at one Bank) parallelism, how much of the
provisioned PuD compute (Banks x k subarrays) does a tFAW activation window
leave usable? Report section "Fifth pass" of
docs/pud/references/investigations/2026-11-25-peak-power-and-parallelism.md.

Accounting modes (controller ``pud_activation_window``; all opt-in):
- ``exempt``: PuD activations outside tFAW (default; PRADA / field convention).
- per primitive (one charge per PuD compute Request, at its first command),
  weight w(k) = k^alpha with alpha = 0 (w1), ALPHA (wa, datasheet page-size
  scaling) or 1 (wk), in two readings:
  * amortised ("one big-page ACT", ``primitive``): a charge holds one of the
    four tFAW slots for ceil(w x tFAW);
  * strict ("k simultaneous ACTs", ``primitive_strict``): the whole weight
    must fit in the four-per-tFAW budget; w > 4 can never issue (cell
    infeasible, not simulated).
  ``-rrd`` variants also space the charges by tRRD_S/L across Banks.
- sensitivity: ``token-array`` (sensing-event/array-token, report §12/§16),
  ``sense`` (one unit at the sensing command, with tRRD; MIMDRAM-like count
  charged mid-primitive), ``sense_k``.

Metrics per cell (exact definitions in the report; computed from the command
trace): N_eff (time-based), N_eff' (throughput-based), utilisation, idle
attribution (direct ledger replay for primitive modes; by differencing vs
exempt for all modes), peaks (both k energy rules), bus utilisation.

  python -m experiments.pud_peak_power.utilisation --jobs 24 --out build/peak/util
  python -m experiments.pud_peak_power.utilisation --report   # tables from data/
"""
import argparse
import bisect
import csv
import math
import shutil
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from experiments.pud_peak_power import synth
from experiments.pud_peak_power import windows as W

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
BANKS = (1, 2, 4, 8, 16)
KS = (1, 2, 4, 8, 16, 32, 64)
nFAW, nRRDS, nRRDL, nRP = 26, 4, 6, 17  # DDR4-2400R, CK (tCK 0.833 ns)
ALPHA = math.log2(30.0 / 21.0)  # Micron 8Gb DDR4 Table 161/162: tFAW(2KB)/tFAW(1KB) = 30/21 ns, DDR4-2133..3200
FIRST = ("ACT_PUD_OC", "ACT_PUD_S_OC")  # occurrence 0 of every compute Request

WORKLOADS = {
    # e2e attention Score program (FP8 E4M3 row-set; MUL-type op mix), 4 repetitions per Bank
    "score": (synth.PROGRAM, 4),
    # tools/pud_operation_generator fp8-e4m3-add, default physical layout (ADD-type mix), 1 repetition
    "fp8add": (HERE / "program_fp8_add.txt", 1),
    # pure single-destination RowCopy stream (shortest primitive: most tFAW pressure), 1,272 per Bank
    "rowcopy": (None, 1),
}


def rowcopy_program(n=1272):
    return [("RowCopy", [str(2 + i % 20), str(30 + (i * 7) % 17)]) for i in range(n)]


def load_program(name):
    path, reps = WORKLOADS[name]
    return (rowcopy_program() if path is None else synth.program(path)), reps


def _prim(mode, alpha):
    return dict(pud_activation_window=mode, pud_activation_k_exponent=alpha)


# name -> (controller params, reading, k-weight label, alpha or None)
MODES = {
    "exempt": ({}, "none", "-", None),
    "amort-w1": (_prim("primitive", 0.0), "amortised", "1", 0.0),
    "amort-wa": (_prim("primitive", ALPHA), "amortised", "k^a", ALPHA),
    "amort-wk": (_prim("primitive", 1.0), "amortised", "k", 1.0),
    "amort-rrd-w1": (_prim("primitive_rrd", 0.0), "amortised+tRRD", "1", 0.0),
    "amort-rrd-wa": (_prim("primitive_rrd", ALPHA), "amortised+tRRD", "k^a", ALPHA),
    "amort-rrd-wk": (_prim("primitive_rrd", 1.0), "amortised+tRRD", "k", 1.0),
    "strict-w1": (_prim("primitive_strict", 0.0), "strict", "1", 0.0),
    "strict-wa": (_prim("primitive_strict", ALPHA), "strict", "k^a", ALPHA),
    "strict-wk": (_prim("primitive_strict", 1.0), "strict", "k", 1.0),
    "strict-rrd-wa": (_prim("primitive_strict_rrd", ALPHA), "strict+tRRD", "k^a", ALPHA),
    "strict-rrd-wk": (_prim("primitive_strict_rrd", 1.0), "strict+tRRD", "k", 1.0),
    "split": (_prim("primitive_strict", 1.0), "split (groups of <= 4, strict)", "k", 1.0),
    "split-rrd": (_prim("primitive_strict_rrd", 1.0), "split+tRRD", "k", 1.0),
    "token-vpp": (dict(pud_activation_window="token", pud_activation_weights="1,1,1,1,0,0"),
                  "units ledger (sensitivity)", "raised wordlines x k", None),
    "token-array": (dict(pud_activation_window="token", pud_activation_weights="0.2,0.2,1,1,1,0"),
                    "units ledger (sensitivity)", "sensing events x k", None),
    "sense": (dict(pud_activation_window="sense"), "units ledger at sensing cmd (sensitivity)", "1", None),
    "sense_k": (dict(pud_activation_window="sense_k"), "units ledger at sensing cmd (sensitivity)", "k", None),
}


# B-split: the controller issues a k-subarray primitive (k > 4) as k/4 lockstep
# groups of four subarrays (consecutive aligned subarray sets s0 = 4g), one
# Request per group in the same Bank CHAIN; each group is charged 4 (= its
# subarrays) under the strict ledger. PuD Requests of one Bank execute one at a
# time in this model, so the groups of a Bank are serial.
SPLIT = ("split", "split-rrd")
SPLIT_GROUP = 4
ROWS_PER_SUBARRAY = 1024  # DDR4 PuD profile geometry (python/ramulator/dram/ddr4_pud.py)


def split_program(prog, k):
    return [(op, [str(int(r) + g * SPLIT_GROUP * ROWS_PER_SUBARRAY) for r in rows])
            for op, rows in prog for g in range(k // SPLIT_GROUP)]


def feasible(mode, k):
    _, reading, _, alpha = MODES[mode]
    return not (reading.startswith("strict") and k ** alpha > 4 + 1e-9)


# ---------------------------------------------------------------- trace metrics

def primitives(rows):
    """Per flat Bank, list of (start, end) of each primitive in issue order.

    start = issue of the Request's first command; end = terminal PRE issue + nRP.
    """
    per = {}
    for clk, cmd, bg, bank, typ in rows:
        if typ not in W.PUD_TYPES:
            continue
        b = bg * 4 + bank
        if cmd in FIRST:
            per.setdefault(b, []).append([clk, None])
        elif cmd == "PREpb":
            per[b][-1][1] = clk + nRP
    return {b: [tuple(p) for p in v] for b, v in per.items()}


def union_length(intervals):
    total, cur_s, cur_e = 0, None, None
    for s, e in sorted(intervals):
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                total += cur_e - cur_s
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    return total + (cur_e - cur_s if cur_e is not None else 0)


def blocked_intervals(starts, span, threshold):
    """Intervals where at least ``threshold`` charges (each live for ``span``) are live."""
    ev = sorted([(s, 1) for s in starts] + [(s + span, -1) for s in starts], key=lambda x: (x[0], x[1]))
    out, live, open_at = [], 0, None
    for t, d in ev:
        live += d
        if live >= threshold and open_at is None:
            open_at = t
        elif live < threshold and open_at is not None:
            if t > open_at:
                out.append((open_at, t))
            open_at = None
    return out


def overlap(gaps, blocks):
    """Total overlap of (possibly mutually overlapping) ``gaps`` with disjoint sorted ``blocks``."""
    if not blocks:
        return 0
    starts = [b[0] for b in blocks]
    cum = np.concatenate(([0], np.cumsum([e - s for s, e in blocks])))

    def before(t):  # blocked length in (-inf, t)
        i = bisect.bisect_right(starts, t) - 1
        if i < 0:
            return 0
        s, e = blocks[i]
        return cum[i] + min(t, e) - s

    return float(sum(before(e) - before(s) for s, e in gaps))


def trace_metrics(rows, k, iso, mode):
    """Utilisation metrics of one run. ``iso``: isolated duration (CK) per program index."""
    per = primitives(rows)
    banks = len(per)
    allint = [p for v in per.values() for p in v]
    t_obs = union_length(allint)
    busy = sum(e - s for s, e in allint)
    n_prog = len(iso)
    productive = sum(iso[i % n_prog] for v in per.values() for i in range(len(v)))
    lo, hi = min(s for s, _ in allint), max(e for _, e in allint)
    gaps, nowork = [], 0
    for v in per.values():
        nowork += (v[0][0] - lo) + (hi - v[-1][1])
        gaps += [(a[1], b[0]) for a, b in zip(v, v[1:]) if b[0] > a[1]]
    wait = sum(e - s for s, e in gaps)
    n_prim = len(allint)
    # Observation time. In-flight conditioning (>= 1 primitive in flight; the
    # BLP-metric style) excludes intervals in which every subarray waits for the
    # window, so it hides whole-system stalls (e.g. one Bank). Work-pending
    # conditioning (the PuD phase span: work is queued throughout in these
    # synthetic traces) is the utilisation denominator used in the tables.
    t_span = hi - lo
    out = dict(t_obs_ck=t_span, t_inflight_ck=t_obs, n_prim=n_prim,
               n_eff_time_inflight=k * busy / t_obs,
               n_eff_time=k * busy / t_span, n_eff_productive=k * productive / t_span,
               n_eff_throughput=k * n_prim * (sum(iso) / n_prog) / t_span,
               frac_productive=productive / (banks * t_span), frac_stretch=(busy - productive) / (banks * t_span),
               frac_wait=wait / (banks * t_span), frac_nowork=nowork / (banks * t_span))
    # Direct attribution for primitive modes: replay the ledger from the trace and
    # count the waiting time during which the window was full.
    _, reading, _, alpha = MODES[mode]
    out["frac_wait_ledger_full"] = ""
    if alpha is not None:
        w = k ** alpha
        starts = [s for s, _ in allint]
        if reading.startswith("amortised"):
            span, thr = math.ceil(nFAW * w - 1e-9), 4
        else:
            span, thr = nFAW, int(math.floor(4 / w + 1e-9))
        blk = blocked_intervals(starts, span, thr)
        out["frac_wait_ledger_full"] = overlap(gaps, blk) / (banks * t_span)
        # Check the ledger invariant independently of the simulator.
        cnt = blocked_intervals(starts, span, thr + 1)
        assert not cnt, f"ledger replay: more than {thr} live charges in {mode}"
    return out


# ---------------------------------------------------------------- one cell

def run_cell(args):
    workload, mode, banks, k, out_root, iso = args
    prog, reps = load_program(workload)
    d = Path(out_root) / workload / f"{mode}-b{banks}-k{k}"
    params = MODES[mode][0]
    k_cmd = k
    if mode in SPLIT and k > SPLIT_GROUP:
        prog, k_cmd = split_program(prog, k), SPLIT_GROUP
        iso = None if iso is None else [d_ for d_ in iso for _ in range(k // SPLIT_GROUP)]
    stats, record, rows, rec = synth.run_one(d, banks, k_cmd, reps, mode, prog=prog, ideal_salp=True,
                                            ctrl_params=params)
    row = synth.summarize(banks, k_cmd, reps, stats, record, rows, rec, mode, n_prog=len(prog))
    row["k"] = k
    row["workload"] = workload
    if iso is not None:
        row.update(trace_metrics(rows, k_cmd, iso, mode))
    else:
        row["_iso"] = isolated_durations(rows)
    shutil.rmtree(d, ignore_errors=True)
    return row


def isolated_durations(rows):
    per = primitives(rows)
    assert len(per) == 1
    return [e - s for s, e in per[next(iter(per))]]


# ---------------------------------------------------------------- analytic model

def program_constants(workload, iso):
    prog, _ = load_program(workload)
    cmds = {"RowCopy": lambda r: 1 + (len(r) - 1) + 1, "MAJ3": lambda r: 4, "MAJ5": lambda r: 6,
            "NOT": lambda r: 3, "NOT_COPY": lambda r: 4}
    c = float(np.mean([cmds[op](r) for op, r in prog]))
    arr = {"RowCopy": lambda r: 1 + 0.2 * (len(r) - 1), "MAJ3": lambda r: 1.4, "MAJ5": lambda r: 1.8,
           "NOT": lambda r: 2.0, "NOT_COPY": lambda r: 2.2}
    w_arr = float(np.mean([arr[op](r) for op, r in prog]))
    vpp = {"RowCopy": lambda r: len(r), "MAJ3": lambda r: 3, "MAJ5": lambda r: 5, "NOT": lambda r: 1,
           "NOT_COPY": lambda r: 2}
    w_vpp = float(np.mean([vpp[op](r) for op, r in prog]))
    return dict(T_p=float(np.mean(iso)), c=c, w_array=w_arr, w_vpp=w_vpp)


def predict(mode, banks, k, const):
    """Closed form N_eff = min(provisioned, bus cap, window cap) (subarrays)."""
    T, c = const["T_p"], const["c"]
    prov = banks * k
    bus = k * T / c  # one command per CK on the shared C/A bus
    _, reading, _, alpha = MODES[mode]
    if mode == "exempt":
        win = math.inf
    elif mode in SPLIT:
        g = min(k, SPLIT_GROUP)  # subarrays per group (one group in flight per Bank)
        rate = math.floor(4.0 / g + 1e-9) / nFAW  # groups per CK
        win = g * T * rate
        prov = banks * g  # at most one group of g subarrays in flight per Bank
        bus = g * T / c
    elif alpha is not None:
        w = k ** alpha
        if reading.startswith("amortised"):
            rate = 4.0 / (nFAW * w)  # primitives per CK
        else:
            rate = math.floor(4.0 / w + 1e-9) / nFAW
        win = k * T * rate
    elif mode == "token-vpp":
        win = 4.0 * T / (nFAW * const["w_vpp"])
    elif mode == "token-array":
        win = 4.0 * T / (nFAW * const["w_array"])  # (k units x k subarrays cancel)
    elif mode == "sense":
        win = 4.0 * k * T / nFAW
    else:  # sense_k: k units per primitive
        win = 4.0 * T / nFAW
    return min(prov, bus, win), dict(provisioned=prov, bus_cap=bus, window_cap=win)


# ---------------------------------------------------------------- driver

FIELDS = ["workload", "mode", "reading", "k_weight", "alpha", "banks", "k", "n_provisioned", "feasible",
          "n_eff_time", "n_eff_throughput", "n_eff_productive", "n_eff_time_inflight", "utilisation", "underutilisation",
          "utilisation_throughput", "underutil_nowork", "underutil_bus", "underutil_tfaw",
          "frac_stretch", "frac_wait", "frac_wait_ledger_full", "throughput_subprim_per_us",
          "n_eff_pred", "pred_bus_cap", "pred_window_cap", "pred_error", "pred_error_time",
          "bus_utilization", "time_ns", "avg_total_mw", "avg_total_upper_mw",
          "peak_tFAW_total_mw", "peak_tFAW_dynamic_mw", "peak_tFAW_total_upper_mw", "peak_tFAW_dynamic_upper_mw",
          "peak_tRC_total_mw", "peak_tRC_dynamic_mw", "peak_tRC_total_upper_mw", "peak_tRC_dynamic_upper_mw",
          "peak_1us_total_mw", "peak_1us_dynamic_mw", "peak_1us_total_upper_mw", "peak_1us_dynamic_upper_mw"]


def finish(rows, consts):
    ex = {(r["workload"], r["banks"], r["k"]): r for r in rows if r["mode"] == "exempt" and r["feasible"]}
    out = []
    for r in rows:
        _, reading, kw, alpha = MODES[r["mode"]]
        o = dict(workload=r["workload"], mode=r["mode"], reading=reading, k_weight=kw,
                 alpha="" if alpha is None else round(alpha, 4), banks=r["banks"], k=r["k"],
                 n_provisioned=r["banks"] * r["k"], feasible=r["feasible"])
        pred, caps = predict(r["mode"], r["banks"], r["k"], consts[r["workload"]])
        o.update(n_eff_pred=round(pred, 3), pred_bus_cap=round(caps["bus_cap"], 3),
                 pred_window_cap=round(caps["window_cap"], 3) if caps["window_cap"] != math.inf else "inf")
        if not r["feasible"]:
            out.append(o)
            continue
        prov = o["n_provisioned"]
        u = r["n_eff_time"] / prov
        e = ex[(r["workload"], r["banks"], r["k"])]
        u_ex = e["n_eff_time"] / prov
        o.update(n_eff_time=round(r["n_eff_time"], 4), n_eff_throughput=round(r["n_eff_throughput"], 4),
                 n_eff_productive=round(r["n_eff_productive"], 4),
                 n_eff_time_inflight=round(r["n_eff_time_inflight"], 4), utilisation=round(u, 4),
                 underutilisation=round(1 - u, 4), utilisation_throughput=round(r["n_eff_throughput"] / prov, 4),
                 underutil_nowork=round(r["frac_nowork"], 4),
                 # by differencing: what exempt (same cell) already loses besides no-work = command bus
                 underutil_bus=round(max(0.0, 1 - u_ex - e["frac_nowork"]), 4),
                 frac_stretch=round(r["frac_stretch"], 4), frac_wait=round(r["frac_wait"], 4),
                 frac_wait_ledger_full=(round(r["frac_wait_ledger_full"], 4)
                                        if r["frac_wait_ledger_full"] != "" else ""),
                 throughput_subprim_per_us=r["subarray_primitives_per_us"],
                 # the closed form predicts productive (throughput-based) N_eff
                 pred_error=round(pred / r["n_eff_throughput"] - 1, 4),
                 pred_error_time=round(pred / r["n_eff_time"] - 1, 4))
        o["underutil_tfaw"] = round(max(0.0, (1 - u) - o["underutil_nowork"] - o["underutil_bus"]), 4)
        for f in FIELDS:
            if f not in o and f in r:
                o[f] = r[f]
        out.append(o)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--workloads", nargs="+", default=list(WORKLOADS))
    ap.add_argument("--modes", nargs="+", default=list(MODES))
    ap.add_argument("--banks", type=int, nargs="+", default=list(BANKS))
    ap.add_argument("--k", type=int, nargs="+", default=list(KS))
    ap.add_argument("--jobs", type=int, default=16)
    ap.add_argument("--out", type=Path, default=Path("build/peak/util"))
    ap.add_argument("--csv", type=Path, default=DATA / "utilisation-grid.csv")
    args = ap.parse_args(argv)
    iso, consts = {}, {}
    with ProcessPoolExecutor(args.jobs) as pool:
        for wl, r in zip(args.workloads, pool.map(run_cell, [(wl, "exempt", 1, 1, args.out, None)
                                                             for wl in args.workloads])):
            iso[wl] = r["_iso"]
            consts[wl] = program_constants(wl, iso[wl])
            print(wl, {k_: round(v, 3) for k_, v in consts[wl].items()}, flush=True)
        jobs, rows = [], []
        for wl in args.workloads:
            for mode in args.modes:
                for b in args.banks:
                    for k in args.k:
                        if feasible(mode, k):
                            jobs.append((wl, mode, b, k, args.out, iso[wl]))
                        else:
                            rows.append(dict(workload=wl, mode=mode, banks=b, k=k, feasible=False))
        jobs.sort(key=lambda j: -(j[2] * j[3]))  # big cells first
        for r in pool.map(run_cell, jobs):
            r["feasible"] = True
            r["mode"] = r.pop("activation_window")
            rows.append(r)
            print(r["workload"], r["mode"], r["banks"], r["k"], round(r["n_eff_time"], 2),
                  round(r["n_eff_throughput"], 2), flush=True)
    out = finish(rows, consts)
    order = {m: i for i, m in enumerate(MODES)}
    out.sort(key=lambda o: (list(WORKLOADS).index(o["workload"]), order[o["mode"]], o["banks"], o["k"]))
    args.csv.parent.mkdir(parents=True, exist_ok=True)
    with open(args.csv, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n", extrasaction="ignore")
        w.writeheader()
        w.writerows(out)
    with open(args.csv.with_name("utilisation-constants.csv"), "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["workload", "T_p_ck", "cmds_per_primitive", "array_token_weight", "alpha"])
        for wl, c in consts.items():
            w.writerow([wl, round(c["T_p"], 3), round(c["c"], 4), round(c["w_array"], 4), round(ALPHA, 4)])


if __name__ == "__main__":
    main()
