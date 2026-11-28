"""Power versus time of the e2e GEMV runs, and what finer activation timing could buy (report §28).

Part 1 (``extract`` + ``figures``): per-cycle power per chip from the offline
reconstruction of the PuDEnergy model (``windows.reconstruct``; each command's
energy spread uniformly over its interval, decision E §6; NOT a measured
current waveform), for the (4,8) runs (B = 128 and B = 64), Case A / B,
k = 1, 2, 4: a 1 µs zoom of a steady stretch of the Score PuD phase at 1-cycle
resolution with the tFAW moving average and primitive starts, a whole-step
view (1 µs block average), and burstiness statistics of the PuD phases.

Part 2 (``retime``): offline re-timing of a steady segment of the Score PuD
phase of the Case B traces (each primitive keeps its simulated command offsets;
Banks stay serial; one command per cycle on the bus; refresh ignored):
- ``even``: count rule with evenly spaced starts (one weight-k start every
  k x tFAW / 4);
- ``cap``: no count rule, a rolling tFAW-window energy budget (power cap per
  chip), greedy list scheduling in the simulated order;
plus the closed-form bound N_max = (P_cap - P_base) / p_sub under ideal staggering.

  python -m experiments.pud_peak_power.power_time extract --jobs 12
  python -m experiments.pud_peak_power.power_time figures
  python -m experiments.pud_peak_power.power_time retime --jobs 6
"""
import argparse
import csv
import json
import math
import pickle
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from experiments.pud_peak_power import e2e_gemv as G
from experiments.pud_peak_power import windows as W
from tools.pud_du_generator import e2e

HERE = Path(__file__).resolve().parent
DATA, FIG = HERE / "data", HERE / "fig"
POINTS = ("4x8", "4x8-B64")
KS = (1, 2, 4)
CASES = ("A", "B")
OUT = Path("build/peak/e2e-gemv")
WORK = Path("build/peak/power-time")
nFAW, nRP = 26, 17
ZOOM = 1200            # cycles (1.0 µs) of the zoom view
BIN = 1201             # cycles (1 µs) per block of the whole-step view
SEG_SKIP, SEG_LEN = 300, 1200   # per-Bank primitive range of the re-timing segment (Score phase)
COMPONENTS = (("bg", "Background + refresh"), ("conv_actpre", "Conventional ACT/PRE"),
              ("array_rdwr", "RD/WR array"), ("io", "I/O"),
              ("pud_upper_wordline", "PuD wordline raise (ACT_PUD, ACT_PUD_OC)"),
              ("pud_upper_sense", "PuD sensing activation (ACT_PUD_S, ACT_PUD_S_OC)"),
              ("pud_upper_n", "PuD N (inversion)"), ("pud_upper_pre", "PuD precharge"))
COLORS = ("#c8c8c8", "#257de0", "#00b894", "#f2a600", "#ee7fac", "#f47230", "#6a4ce2", "#008a17")


def run_dir(point, k, case):
    cfg = G.config(point, k, case)
    key = e2e.config_key(cfg, extra=dict(baseline="simulated", predictor=False, host_cycles_override=None))
    return OUT / f"{e2e.run_name(cfg)}-{key}"


def load_run(point, k, case, work):
    d = run_dir(point, k, case)
    sim = d / "sim"
    stats = G.resimulate(sim, work)
    record = W.load_record(work / "energy.json.ch0")
    assert record["peak_power_mw"] == json.loads((sim / "energy.json.ch0").read_text())["peak_power_mw"]
    rows = W.load_trace(work / "commands.csv.ch0")
    manifest = json.loads((sim / "manifest.json").read_text())
    front = stats["frontend"]
    phases = [dict(label=p["label"], kind=p["kind"], start_cycle=s, end_cycle=e)
              for p, s, e in zip(manifest["phases"], front["phase_start_cycles"], front["phase_end_cycles"])]
    return rows, record, phases


# ---------------------------------------------------------------- part 1
def window_mean(x, w):
    return W.window_sums(x, w) / w


def extract_one(job):
    point, k, case = job
    work = WORK / f"{point}-k{k}-{case}"
    rows, record, phases = load_run(point, k, case, work)
    rec = W.reconstruct(rows, record, k=k, split=True)
    assert not W.validate(rec, record)
    chips, tck_ns = record["chips"], record["tck_ps"] / 1000.0
    to_mw = 1000.0 / (tck_ns * chips)  # nJ per cycle per DIMM -> mW per chip
    cycles = record["cycles"]
    comp = {"bg": (rec["bg"] + rec["ref"]) * to_mw}
    for name, _ in COMPONENTS[1:]:
        comp[name] = rec[name] * to_mw
    total_u = sum(comp.values())
    total_p = W.series(rec, False, False) * to_mw
    assert np.allclose(total_u, W.series(rec, True, False) * to_mw)
    pud = [p for p in phases if p["kind"] == "pud"]
    score = next(p for p in pud if p["label"].startswith("pud_score"))
    starts = np.array([c for c, cmd, _, _, typ in rows if cmd in G.FIRST and typ in W.PUD_TYPES])
    refs = np.array([c for c, cmd, _, _, _ in rows if cmd == "REFab"])
    # Zoom: a refresh-free 1 µs stretch from the middle of the Score phase on.
    z = (score["start_cycle"] + score["end_cycle"]) // 2
    while ((refs >= z - 600) & (refs < z + ZOOM + 600)).any():
        z += 997
    zoom = {n: v[z:z + ZOOM].copy() for n, v in comp.items()}
    zoom_ma = window_mean(total_u, nFAW)[z - nFAW // 2:z - nFAW // 2 + ZOOM]
    zoom_starts = starts[(starts >= z) & (starts < z + ZOOM)] - z
    nb = cycles // BIN
    whole = {n: v[:nb * BIN].reshape(nb, BIN).mean(axis=1) for n, v in comp.items()}
    # PuD-phase statistics (windows lying entirely inside PuD phases).
    mask = np.zeros(cycles, dtype=bool)
    for p in pud:
        mask[p["start_cycle"]:p["end_cycle"]] = True
    wmask = W.phase_masks(phases, cycles, nFAW)["pud"]
    stats = dict(point=point, k=k, case=case, chips=chips)
    for rule, x in (("upper", total_u), ("primary", total_p)):
        wm = window_mean(x, nFAW)[wmask]
        peak = float(wm.max())
        mean = float(x[mask].mean())
        stats.update({f"mean_{rule}_mw": mean, f"peak_tfaw_{rule}_mw": peak,
                      f"peak_1cycle_{rule}_mw": float(x[mask].max()),
                      f"tfaw_peak_to_mean_{rule}": peak / mean, f"cycle_peak_to_mean_{rule}": float(x[mask].max()) / mean,
                      f"frac_tfaw_below_50pct_{rule}": float((wm < 0.5 * peak).mean()),
                      f"frac_tfaw_below_80pct_{rule}": float((wm < 0.8 * peak).mean())})
    d = {n: record["derived"][n]["value"] for n in ("E", "E_ACT", "E_PRE", "P_ACT_STBY", "P_SALP_EXTRA")}
    stats["p_act_stby_chip_mw"] = d["P_ACT_STBY"]
    stats["p_salp_extra_chip_mw"] = d["P_SALP_EXTRA"]
    stats["ref_avg_pud_chip_mw"] = float(rec["ref"][mask].mean() * to_mw)
    stats["pud_energy_upper_nj"] = float(rec["pud_upper"][mask].sum())
    stats["pud_energy_primary_nj"] = float(rec["pud"][mask].sum())
    stats["n_prim_pud"] = int(sum(1 for s in starts if mask[s]))
    out = dict(stats=stats, zoom=zoom, zoom_ma=zoom_ma, zoom_starts=zoom_starts, zoom_start_cycle=int(z),
               whole=whole, phases=phases, tck_ns=tck_ns, derived=d, env_idd7_chip=record["envelopes_mw"]["idd7"] / chips,
               env_tfaw_chip=record["envelopes_mw"]["tfaw"] / chips)
    if case == "B" and point == "4x8":
        out["segment"] = segment(rows, score)
    (work / "commands.csv.ch0").unlink()
    with open(WORK / f"{point}-k{k}-{case}.pkl", "wb") as f:
        pickle.dump(out, f)
    return stats


def segment(rows, score):
    """Per Bank, primitives SEG_SKIP .. SEG_SKIP+SEG_LEN of the Score phase: (start, [(offset, role)], dur)."""
    per, cur = {}, {}
    for clk, cmd, bg, bank, typ in rows:
        if typ not in W.PUD_TYPES or not score["start_cycle"] <= clk < score["end_cycle"] + 200:
            continue
        b = bg * 4 + bank
        if cmd in G.FIRST:
            cur[b] = [clk, [(0, cmd)]]
        elif b in cur:
            role = "PREpb_PUD" if cmd == "PREpb" else cmd
            cur[b][1].append((clk - cur[b][0], role))
            if cmd == "PREpb":
                s, cmds = cur.pop(b)
                per.setdefault(b, []).append((s, cmds, cmds[-1][0] + nRP))
    return {b: v[SEG_SKIP:SEG_SKIP + SEG_LEN] for b, v in per.items()}


def extract(args):
    WORK.mkdir(parents=True, exist_ok=True)
    jobs = [(p, k, c) for p in POINTS for k in KS for c in CASES]
    with ProcessPoolExecutor(args.jobs) as pool:
        rows = list(pool.map(extract_one, jobs))
    with open(DATA / "power-time-stats.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k_: (round(v, 6) if isinstance(v, float) else v) for k_, v in r.items()})
    for r in rows:
        print(r["point"], r["k"], r["case"], {k_: round(v, 3) for k_, v in r.items()
                                              if k_.endswith("upper") or k_.endswith("upper_mw")})


def _svg_strip(path):
    path.write_text("\n".join(line.rstrip() for line in path.read_text().split("\n")))


def figures(args):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    for point in POINTS:
        data = {(k, c): pickle.load(open(WORK / f"{point}-k{k}-{c}.pkl", "rb")) for k in KS for c in CASES}
        any_ = data[(1, "A")]
        idd7 = any_["env_idd7_chip"]
        tck = any_["tck_ns"]
        B = 128 if point == "4x8" else 64
        # ---- zoom
        fig, axes = plt.subplots(2, 3, figsize=(13.5, 6.6), sharex=True)
        for j, k in enumerate(KS):
            top = max(max(sum(data[(k, c)]["zoom"].values()).max() for c in CASES), idd7) * 1.08
            for i, c in enumerate(CASES):
                a, d = axes[i, j], data[(k, c)]
                t = np.arange(ZOOM) * tck
                a.stackplot(t, [d["zoom"][n] for n, _ in COMPONENTS], colors=COLORS, step="post", linewidth=0,
                            labels=[lab for _, lab in COMPONENTS])
                a.plot(t, d["zoom_ma"], color="#191919", lw=1.4, label="tFAW-window (26 CK) moving average")
                a.axhline(idd7, color="#666666", ls="--", lw=1, label=f"Max. operating power (IDD7), {idd7:.1f} mW")
                a.plot(d["zoom_starts"] * tck, np.full(len(d["zoom_starts"]), -0.03 * top), "|", color="#191919",
                       ms=7, mew=1, clip_on=False, label="primitive start (first command)")
                a.set_ylim(0, top)
                a.set_title(f"Case {c}, k = {k}: {len(d['zoom_starts'])} starts / µs", fontsize=9)
                a.spines[["top", "right"]].set_visible(False)
                if j == 0:
                    a.set_ylabel("power per chip (mW)", fontsize=9)
                if i == 1:
                    a.set_xlabel("time within the 1 µs stretch (ns)", fontsize=9)
        h, l_ = axes[0, 0].get_legend_handles_labels()
        fig.legend(h, l_, loc="lower center", ncol=4, fontsize=7.5, frameon=False)
        fig.suptitle(f"Per-cycle power per chip, steady Score PuD phase, gpt3-6.7b (d,u) = (4,8), B = {B}, refresh-free 1 µs stretch\n"
                     "(model: each command's energy spread uniformly over its interval; linear k rule; not a measured waveform)",
                     fontsize=9.5)
        fig.tight_layout(rect=(0, 0.1, 1, 1))
        for ext in ("svg", "png"):
            fig.savefig(FIG / f"power-time-zoom-{point}.{ext}", dpi=150)
        plt.close(fig)
        _svg_strip(FIG / f"power-time-zoom-{point}.svg")
        # ---- whole step
        fig, axes = plt.subplots(2, 3, figsize=(13.5, 6.2))
        for j, k in enumerate(KS):
            for i, c in enumerate(CASES):
                a, d = axes[i, j], data[(k, c)]
                nb = len(d["whole"]["bg"])
                t = (np.arange(nb) + 0.5) * BIN * tck / 1000.0
                a.stackplot(t, [d["whole"][n] for n, _ in COMPONENTS], colors=COLORS, linewidth=0,
                            labels=[lab for _, lab in COMPONENTS])
                a.axhline(idd7, color="#666666", ls="--", lw=1, label=f"Max. operating power (IDD7), {idd7:.1f} mW")
                for p in d["phases"]:
                    if p["kind"] in ("pud", "wr", "rd") and p["end_cycle"] - p["start_cycle"] > 20 * BIN:
                        mid = (p["start_cycle"] + p["end_cycle"]) / 2 * tck / 1000.0
                        name = {"pud": "PuD " + p["label"].split("_")[1], "wr": "write", "rd": "readback"}[p["kind"]]
                        a.text(mid, a.get_ylim()[1] if False else 0, name, ha="center", va="bottom", fontsize=7,
                               color="#191919", rotation=90)
                a.set_title(f"Case {c}, k = {k}", fontsize=9)
                a.set_xlim(0, t[-1])
                a.set_ylim(0, max(idd7 * 1.15, max(sum(d["whole"].values())) * 1.1))
                a.spines[["top", "right"]].set_visible(False)
                if j == 0:
                    a.set_ylabel("power per chip, 1 µs mean (mW)", fontsize=9)
                if i == 1:
                    a.set_xlabel("time in decode step (µs)", fontsize=9)
        h, l_ = axes[0, 0].get_legend_handles_labels()
        fig.legend(h, l_, loc="lower center", ncol=5, fontsize=7.5, frameon=False)
        fig.suptitle(f"Whole decode step, power per chip (1 µs block mean), gpt3-6.7b (d,u) = (4,8), B = {B}, 16 Banks "
                     "(model reconstruction, linear k rule)", fontsize=9.5)
        fig.tight_layout(rect=(0, 0.09, 1, 1))
        for ext in ("svg", "png"):
            fig.savefig(FIG / f"power-time-step-{point}.{ext}", dpi=150)
        plt.close(fig)
        _svg_strip(FIG / f"power-time-step-{point}.svg")
        print("wrote", FIG / f"power-time-zoom-{point}.svg", FIG / f"power-time-step-{point}.svg")


# ---------------------------------------------------------------- part 2
E_PUD = {"ACT_PUD": 0.22, "ACT_PUD_OC": 0.22, "N": 0.88}  # x E (decision E §3); S roles use E_ACT; PRE uses E_PRE


def templates(seg, d, k, chips, tck_ns, rule):
    """Per primitive: per-cycle PuD energy (nJ per DIMM) incl. the SALP background extra, relative to its start."""
    factor = k if rule == "upper" else 0.496 + 0.504 * k
    salp = chips * d["P_SALP_EXTRA"] * tck_ns / 1000.0 * (k - 1)
    out = {}
    for b, prims in seg.items():
        lst = []
        for s, cmds, dur in prims:
            tpl = np.zeros(dur + 64)
            for off, role in cmds:
                if role == "PREpb_PUD":
                    n, e = nRP, d["E_PRE"]
                else:
                    n = W.PUD_TIMING_CK[W.PUD_INTERVAL[role]]
                    e = d["E_ACT"] if role in ("ACT_PUD_S", "ACT_PUD_S_OC") else E_PUD[role] * d["E"]
                tpl[off:off + n] += chips * e * factor / n
            tpl[:cmds[-1][0]] += salp
            lst.append((s, tuple(o for o, _ in cmds), np.trim_zeros(tpl, "b"), dur))
        out[b] = lst
    return out


def window_check(E, t, tpl, budget):
    lo = max(0, t - nFAW + 1)
    hi = t + len(tpl) + nFAW
    loc = E[lo:hi].copy()
    loc[t - lo:t - lo + len(tpl)] += tpl
    c = np.concatenate(([0.0], np.cumsum(loc)))
    return (c[nFAW:] - c[:-nFAW]).max() <= budget + 1e-9


def schedule(tpls, mode, k, base_cycle, budget=None):
    """Offline re-timing of the segment. Returns ([(start, dur, Bank)], energy series per cycle).

    ``sim``: the simulated starts (includes the refresh stalls of the run).
    Re-timed modes (refresh ignored; each Bank serial; one command per cycle;
    event-driven: at every cycle the ready Banks are tried in the order of
    their next primitive's simulated start):
    - ``asap``: count rule as in Case B (a weight-k start needs live weight
      + k <= 4 in the rolling tFAW window), started as early as allowed;
    - ``even``: count rule with evenly spaced starts, consecutive starts at
      least k x tFAW / 4 apart (fractional spacing accumulated);
    - ``cap``: no count rule; every rolling tFAW window's energy <= ``budget``.
    """
    if mode == "sim":
        prims = [(p[0], p[3], b, p[1], p[2]) for b, v in tpls.items() for p in v]
        t0 = min(p[0] for p in prims)
        horizon = max(p[0] for p in prims) - t0 + 2000
        E = np.full(horizon, base_cycle)
        for s0, dur, b, offs, tpl in prims:
            E[s0 - t0:s0 - t0 + len(tpl)] += tpl
        return [(s0 - t0, dur, b) for s0, dur, b, _, _ in prims], E
    total = sum(len(v) for v in tpls.values())
    span_sim = max(p[0] for v in tpls.values() for p in v) - min(p[0] for v in tpls.values() for p in v)
    horizon = int(span_sim * 2 + 20000)
    E = np.full(horizon, base_cycle)
    bus = np.zeros(horizon, dtype=bool)
    nxt_i = {b: 0 for b in tpls}
    ready = {b: 0 for b in tpls}
    recent = []          # start cycles of the last few primitives (count rule)
    next_slot = 0.0
    spacing = nFAW * k / 4.0
    starts = []
    t = 0
    while len(starts) < total:
        cands = sorted((tpls[b][nxt_i[b]][0], b) for b in tpls
                       if nxt_i[b] < len(tpls[b]) and ready[b] <= t)
        for _, b in cands:
            _, offs, tpl, dur = tpls[b][nxt_i[b]]
            if any(bus[t + o] for o in offs):
                continue
            if mode in ("asap", "even"):
                live = sum(1 for x in recent if x > t - nFAW) * k
                if live + k > 4:
                    break
                if mode == "even" and t < next_slot - 1e-9:
                    break
            elif not window_check(E, t, tpl, budget):
                continue
            for o in offs:
                bus[t + o] = True
            E[t:t + len(tpl)] += tpl
            ready[b] = t + dur
            nxt_i[b] += 1
            starts.append((t, dur, b))
            recent = [x for x in recent if x > t - nFAW] + [t]
            next_slot = max(next_slot, t - 0.999) + spacing
        t += 1
    end = max(s0 + dur for s0, dur, _ in starts)
    return starts, E[:end + nFAW]


def seg_metrics(starts, E, base_cycle, k, to_mw):
    begin = min(t for t, _, _ in starts)
    end = max(t + dur for t, dur, _ in starts)
    span = end - begin
    n = k * sum(dur for _, dur, _ in starts) / span   # active subarrays (simulated durations)
    x = E[begin:end]
    wm = W.window_sums(x, nFAW) / nFAW
    st = np.sort([t for t, _, _ in starts])
    count = np.searchsorted(st, st + nFAW, side="left") - np.arange(len(st))
    return dict(n_active=n, span_ck=span, mean_mw=float(x.mean() * to_mw), peak_tfaw_mw=float(wm.max() * to_mw),
                peak_1cycle_mw=float(x.max() * to_mw), max_starts_per_tfaw=int(count.max()) * k)


def retime_one(job):
    k, rule = job
    d = pickle.load(open(WORK / f"4x8-k{k}-B.pkl", "rb"))
    chips, tck = d["stats"]["chips"], d["tck_ns"]
    to_mw = 1000.0 / (tck * chips)
    tpls = templates(d["segment"], d["derived"], k, chips, tck, rule)
    base = chips * d["derived"]["P_ACT_STBY"] * tck / 1000.0
    res = {}
    for mode in ("sim", "asap", "even"):
        st, E = schedule(tpls, mode, k, base)
        res[mode] = seg_metrics(st, E, base, k, to_mw)
    caps = {"idd7": d["env_idd7_chip"], "b_peak": res["asap"]["peak_tfaw_mw"]}
    for name, cap in caps.items():
        budget = cap / to_mw * nFAW
        st, E = schedule(tpls, "cap", k, base, budget)
        res[f"cap_{name}"] = seg_metrics(st, E, base, k, to_mw)
        res[f"cap_{name}"]["cap_mw"] = cap
    # Ideal-staggering bound: P_base + N x p_sub <= P_cap (p_sub = power of one active subarray).
    all_t = [p for v in tpls.values() for p in v]
    e_sub = np.mean([p[2].sum() for p in all_t]) / k            # nJ per subarray-primitive incl. SALP extra
    T_p = np.mean([p[3] for p in all_t])
    p_sub = e_sub / T_p * to_mw                                 # mW per chip per active subarray
    p_base = d["derived"]["P_ACT_STBY"]
    res["bound"] = dict(e_sub_nj_dimm=e_sub, T_p_ck=T_p, p_sub_mw=p_sub, p_base_mw=p_base,
                        **{f"n_max_{n}": (cap - p_base) / p_sub for n, cap in caps.items()},
                        n_max_tfaw_env=(d["env_tfaw_chip"] - p_base) / p_sub)
    return k, rule, res


def retime_main(args):
    jobs = [(k, r) for k in KS for r in ("upper", "primary")]
    with ProcessPoolExecutor(args.jobs) as pool:
        out = list(pool.map(retime_one, jobs))
    rows = []
    for k, rule, res in out:
        for mode, m in res.items():
            rows.append(dict(k=k, rule=rule, schedule=mode, **{kk: (round(v, 4) if isinstance(v, float) else v)
                                                              for kk, v in m.items()}))
    fields = list(dict.fromkeys(f for r in rows for f in r))
    with open(DATA / "power-time-retime.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    for r in rows:
        print(r)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=("extract", "figures", "retime"))
    ap.add_argument("--jobs", type=int, default=12)
    args = ap.parse_args(argv)
    {"extract": extract, "figures": figures, "retime": retime_main}[args.step](args)


if __name__ == "__main__":
    main()
