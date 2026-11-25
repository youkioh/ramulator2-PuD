"""Part B4b: largest banks x k whose tFAW-window peak stays within an envelope.

Reads the exempt (default-model) synthetic grid and reports, per envelope and
k-scaling rule, the admissible (banks, k) points and the best throughput.

  python -m experiments.pud_peak_power.analyze data/synth-grid.csv
"""
import csv
import sys

ENVELOPES_MW = {"tFAW": 1380.09, "IDD7": 2508.80}  # plugin envelopes_mw (per DIMM, total)


def main(path):
    rows = [r for r in csv.DictReader(open(path)) if r["activation_window"] == "exempt"]
    out = []
    for env, cap in ENVELOPES_MW.items():
        for rule, col in (("primary", "peak_tFAW_total_mw"), ("upper", "peak_tFAW_total_upper_mw")):
            ok = [r for r in rows if float(r[col]) <= cap]
            best = max(ok, key=lambda r: float(r["subarray_primitives_per_us"]))
            max_bk = max(int(r["banks"]) * int(r["k"]) for r in ok)
            pts = " ".join(f"{r['banks']}x{r['k']}" for r in ok)
            out.append(dict(envelope=env, cap_mw=cap, k_rule=rule, max_banks_x_k=max_bk,
                            best=f"{best['banks']}x{best['k']}",
                            best_throughput=best["subarray_primitives_per_us"],
                            best_peak_mw=best[col], admissible=pts))
    w = csv.DictWriter(sys.stdout, fieldnames=list(out[0]))
    w.writeheader()
    w.writerows(out)


if __name__ == "__main__":
    main(sys.argv[1])
