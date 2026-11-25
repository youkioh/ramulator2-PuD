"""Power-limit caps on the synthetic grid, reported separately for BLP and SALP.

BLP = number of concurrently computing Banks at k = 1; SALP = k at one Bank.
A peak limit admits a point when its tFAW-window total peak (per DIMM, one k
rule) is <= the cap. Count rules (opt-in ``pud_activation_window``) are
reported as the throughput they reach. Mixed (Banks x k) optima are reported
separately.

  python -m experiments.pud_peak_power.analyze data/synth-grid.csv [--mixed | --factors]
"""
import csv
import sys

# Peak caps per DIMM (mW). tFAW / IDD7: plugin envelopes_mw.
CAPS_MW = {"tFAW-envelope": 1380.09, "IDD7-envelope": 2508.80,
           # Product budgets mapped onto this DIMM (mapping assumptions, report §6.1):
           "HBM-PIM+5.4%xIDD7": 1.054 * 2508.80,   # "+5.4% power vs HBM" applied to the IDD7 envelope
           "UPMEM-1.2Wx8chips": 9600.0}             # per-chip DRAM+DPU TDP x 8 chips
RULES = {"primary": "peak_tFAW_total_mw", "linear": "peak_tFAW_total_upper_mw",
         "sense-shared": "peak_tFAW_total_sense_mw"}
DEGREES = (1, 2, 4, 8, 16)


def load(path):
    return list(csv.DictReader(open(path)))


def pick(rows, mode, banks, k):
    return next(r for r in rows if r["activation_window"] == mode and int(r["banks"]) == banks and int(r["k"]) == k)


def thr(r):
    return float(r["subarray_primitives_per_us"])


def separate(rows, caps=CAPS_MW):
    out = []
    for axis in ("BLP", "SALP"):
        point = (lambda d: (d, 1)) if axis == "BLP" else (lambda d: (1, d))
        free = thr(pick(rows, "exempt", *point(16)))
        for limit, cap in caps.items():
            for rule, col in RULES.items():
                ok = [d for d in DEGREES if float(pick(rows, "exempt", *point(d))[col]) <= cap]
                d = max(ok) if ok else 0
                t = thr(pick(rows, "exempt", *point(d))) if d else 0.0
                out.append(dict(axis=axis, limit=limit, cap_mw=round(cap, 1), k_rule=rule, max_degree=d,
                                throughput=round(t, 2), unconstrained_throughput=round(free, 2),
                                loss=round(1 - t / free, 3)))
        for mode in ("sense", "sense_k", "all", "all_k", "token-vpp", "token-array", "token-array-primary"):
            r = pick(rows, mode, *point(16))
            out.append(dict(axis=axis, limit=f"count:{mode}", cap_mw="", k_rule="n/a", max_degree=16,
                            throughput=round(thr(r), 2), unconstrained_throughput=round(free, 2),
                            loss=round(1 - thr(r) / free, 3)))
    return out


def mixed(rows, caps=CAPS_MW):
    out = []
    for limit, cap in caps.items():
        for rule, col in RULES.items():
            ok = [r for r in rows if r["activation_window"] == "exempt" and float(r[col]) <= cap]
            best = max(thr(r) for r in ok)
            pts = [f"{r['banks']}x{r['k']}" for r in ok if thr(r) >= 0.99 * best]
            out.append(dict(limit=limit, cap_mw=round(cap, 1), k_rule=rule, best_throughput=round(best, 2),
                            best_points=" ".join(pts)))
    return out


def factors(rows, degree=16):
    """BLP (degree x 1) vs SALP (1 x degree): split energy/peak differences by cause, per k rule."""
    blp, salp = pick(rows, "exempt", degree, 1), pick(rows, "exempt", 1, degree)
    f = lambda r, c: float(r[c])
    salp_extra = f(salp, "bg_salp_extra_nj") / (f(salp, "primitives") * degree)
    out = []
    for rule, dcol, pcol, ddcol in (("primary", "dyn_nj_per_subprim_primary", "peak_tFAW_total_mw", "peak_tFAW_dynamic_mw"),
                                    ("linear", "dyn_nj_per_subprim_upper", "peak_tFAW_total_upper_mw", "peak_tFAW_dynamic_upper_mw"),
                                    ("sense-shared", "dyn_nj_per_subprim_sense", "peak_tFAW_total_sense_mw", "peak_tFAW_dynamic_sense_mw")):
        out.append(dict(
            degree=degree, k_rule=rule,
            blp_total_nj_per_subprim=round(f(blp, "bg_nj_per_subprim") + f(blp, dcol), 4),
            salp_total_nj_per_subprim=round(f(salp, "bg_nj_per_subprim") + f(salp, dcol), 4),
            d_energy_k_rule=round(f(salp, dcol) - f(blp, dcol), 4),
            d_energy_time_residency=round(f(salp, "bg_nj_per_subprim") - salp_extra - f(blp, "bg_nj_per_subprim"), 4),
            d_energy_salp_static=round(salp_extra, 4),
            blp_peak_tFAW_mw=f(blp, pcol), salp_peak_tFAW_mw=f(salp, pcol),
            d_peak_k_rule_mw=round(f(salp, ddcol) - f(salp, "peak_tFAW_dynamic_upper_mw"), 1),
            d_peak_burst_shape_mw=round(f(salp, "peak_tFAW_dynamic_upper_mw") - f(blp, "peak_tFAW_dynamic_mw"), 1),
            d_peak_background_mw=round((f(salp, pcol) - f(salp, ddcol)) - (f(blp, pcol) - f(blp, "peak_tFAW_dynamic_mw")), 1)))
    return out


def main(argv):
    rows = load(argv[0])
    if "--factors" in argv:
        out = factors(rows, 16) + factors(rows, 8)
    else:
        out = mixed(rows) if "--mixed" in argv else separate(rows)
    w = csv.DictWriter(sys.stdout, fieldnames=list(out[0]), lineterminator="\n")
    w.writeheader()
    w.writerows(out)


if __name__ == "__main__":
    main(sys.argv[1:])
