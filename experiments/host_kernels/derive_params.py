"""Analysis of the host-kernel measurements: fitted rates, peak and headline-size checks.

  python3 experiments/host_kernels/derive_params.py [data/summary.csv]

Since MODEL_VERSION attacc-1 the e2e host model (``tools/pud_du_generator/
host_model.py``) follows AttAcc's formulation and takes no input from these
measurements (decision H §5). This script remains as the analysis of the
stage-1 and headline-size measurements, a supporting check only: it shows
that the host operations' measured in-cache compute is below their memory
term (they are memory-bound), and it prints the rates the earlier calibrated
models (phase5-3, phase5-4) used, how they were derived, and their residuals.

Sources: ``data/summary.csv`` (unit ``main512_t32``, 128 instances per
socket, 2026-11-24) and ``data/headline/summary.csv`` (unit ``head512_t32``,
128 / 768 / 2,048 / 3,072 instances per socket at the capacity-derived
headline point, 2026-11-26). Both: 32 pinned physical cores, 512-bit,
sleeping workers; ``lo`` = operands cache-resident = C_lo (per-thread 3 MiB
windows above 96 MiB of phase input).

Rules (MODEL_VERSION phase5-4; the phase5-3 rules fitted the 128-instance
phases only and under-predicted the 3,072-instance headline phases by up to
31%, see ``headline_check``):

- dispatch = the empty-kernel phase (``noop``) median of the main unit,
  sleeping and spinning (the headline unit's own ``noop`` is a check).
- accumulation (Score, Context) and softmax: one rate per (term, format),
  the least-squares fit of ``t - dispatch = work / rate`` (no intercept)
  over the headline unit's C_lo phases with >= 768 instances per socket
  (FIT_MIN_INST: the sustained, capacity-batch regime; every shape; (4,4)
  for the accumulation), capped at the measured asymptotic (L2-block)
  peak of the same term and format (accumulation: the (4,4) block of the
  headline unit; softmax: the main unit's block).
- processor-only dot products: one rate per (term, format, G) by the same
  fit over the headline phases of the shape of that G (gpt3-6.7b G = 1,
  llama3.1-8b G = 4), capped at the G = 4 block peak for G = 4 (no G = 1
  block was measured). G = 8 (llama3.1-70b, excluded from the evaluation)
  keeps the phase5-3 rule ``work / (t - dispatch)`` at its 128-instance
  shape; a single rate per format misrepresents G = 1 by about 2x.
- naive baseline references: ``work / (t - dispatch)`` (llama3.1-8b only;
  INT8 and E4M3 measured, the E4M3 value serves both FP8 formats).
- CPU transposition (vertical -> horizontal only): least-squares fit as
  above over gpt3-6.7b and llama3.1-70b; llama3.1-8b is excluded because its
  ``lo`` run is not cache-resident (methodology report §7.5 item 5).
- GEMV compute bound: register-only instruction peaks (``peak_dpbusd``,
  ``peak_dpbf16``), a bound, not a GEMV measurement.
- C_hi (operands cold from this machine's DRAM): reported diagnostic only,
  never composed: the median ``work / t`` of the ``(1,4)`` phases per term
  and format.
"""
import csv
import sys
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
SUMMARY = HERE / "data" / "summary.csv"
HEADLINE = HERE / "data" / "headline" / "summary.csv"
FIT_MIN_INST = 768  # headline-unit phases entering the rate fits (instances per socket)
FORMATS = ("e4m3", "e5m2", "int8")
SHAPE_G = {"gpt3-6.7b": 1, "llama3.1-8b": 4, "llama3.1-70b": 8}


def load(path=SUMMARY, unit="main512_t32"):
    with open(path, newline="") as stream:
        return [r for r in csv.DictReader(stream) if r["unit"] == unit]


def load_headline(path=HEADLINE):
    return load(path, "head512_t32")


def _sel(rows, kernel, variant="lo", mode="sleep", **match):
    return [r for r in rows if r["kernel"] == kernel and r["variant"] == variant and r["mode"] == mode
            and all(r[k] == v for k, v in match.items())]


def _fit(points, dispatch):
    """Least-squares ``rate`` of ``t - dispatch = w / rate`` (no intercept)."""
    return sum(w * w for w, _ in points) / sum(w * (t - dispatch) for w, t in points)


def _points(rows):
    return [(float(r["work"]), float(r["median_ns"])) for r in rows]


def _large(rows):
    return [r for r in rows if int(r["ninst"]) >= FIT_MIN_INST]


def peaks(path=SUMMARY, headline=HEADLINE):
    """Asymptotic (repeated L2-resident block) peaks per [M] rate name that has one (work/ns per socket)."""
    main = {(r["kernel"], r["fmt"]): float(r["rate_per_ns"]) for r in load(path) if r["variant"] == "peak"}
    head = {(r["kernel"], r["fmt"]): float(r["rate_per_ns"]) for r in load_headline(headline)
            if r["variant"] == "peak"}
    out = {}
    for f in FORMATS:
        out[f"rate_acc_score_{f}"] = head[("acc_score", f)]      # (4,4) block
        out[f"rate_acc_context_{f}"] = head[("acc_context", f)]  # (4,4) block
        out[f"rate_softmax_{f}"] = main[("softmax", f)]
        for term in ("score", "context"):
            out[f"rate_base_{term}_{f}_g4"] = main[(f"base_{term}", f)]  # llama3.1-8b (G = 4) block
    return out


def derive(path=SUMMARY, headline=HEADLINE):
    """{parameter name: value} of every [M] host-model parameter, plus diagnostics."""
    rows = load(path)
    head = load_headline(headline)
    pk = peaks(path, headline)
    out = {}
    noop = {r["mode"]: float(r["median_ns"]) for r in rows if r["kernel"] == "noop"}
    dispatch = out["host_dispatch_ns"] = noop["sleep"]
    out["dispatch_spin_ns"] = noop["spin"]  # option value (documented in HOST_DEFAULTS source)
    for term, kernel in (("acc_score", "acc_score"), ("acc_context", "acc_context"), ("softmax", "softmax")):
        for f in FORMATS:
            name = f"rate_{term}_{f}"
            out[name] = min(_fit(_points(_large(_sel(head, kernel, fmt=f))), dispatch), pk[name])
    for term in ("score", "context"):
        for f in FORMATS:
            for shape, G in SHAPE_G.items():
                name = f"rate_base_{term}_{f}_g{G}"
                sel = _large(_sel(head, f"base_{term}", fmt=f, shape=shape))
                if sel:
                    out[name] = min(_fit(_points(sel), dispatch), pk.get(name, float("inf")))
                else:  # G = 8 (llama3.1-70b): 128-instance rule of phase5-3
                    (r,) = _sel(rows, f"base_{term}", fmt=f, shape=shape)
                    out[name] = float(r["work"]) / (float(r["median_ns"]) - dispatch)
        for f, key in (("int8", "int8"), ("e4m3", "fp8")):
            (r,) = _sel(rows, f"naive_{term}", fmt=f)
            out[f"rate_naive_{term}_{key}"] = float(r["work"]) / (float(r["median_ns"]) - dispatch)
    out["rate_transpose_v2h"] = _fit(_points([r for r in _sel(rows, "transpose_v2h")
                                              if r["shape"] != "llama3.1-8b"]), dispatch)
    instr = {r["kernel"]: float(r["rate_per_ns"]) for r in rows if r["kernel"].startswith("peak_")}
    out["rate_gemv_int8"] = instr["peak_dpbusd"]
    out["rate_gemv_fp8"] = instr["peak_dpbf16"]
    return out


def c_hi_rates(path=SUMMARY):
    """Diagnostic C_hi rates (work / t, cold operands) of the (1,4) phases: {term_fmt: rate}."""
    rows = load(path)
    out = {}
    for term, kernel in (("acc_score", "acc_score"), ("acc_context", "acc_context"),
                         ("base_score", "base_score"), ("base_context", "base_context")):
        for f in FORMATS:
            sel = _sel(rows, kernel, variant="hi", fmt=f, d="1", u="4")
            sel = [r for r in sel if r["layout"] == "fresh" and r["ninst"] == "128"]
            out[f"{term}_{f}"] = median(float(r["work"]) / float(r["median_ns"]) for r in sel)
    return out


def sig3(x):
    return float(f"{x:.3g}")


def _rate_name(r):
    k = r["kernel"]
    if k.startswith("base_"):
        return f"rate_{k}_{r['fmt']}_g{SHAPE_G[r['shape']]}"
    return f"rate_{k}_{r['fmt']}"


def residuals(path=SUMMARY, headline=HEADLINE, params=None):
    """Per measured C_lo phase of both units: (unit, kernel, fmt, shape, d, u, instances, measured us,
    composed us, error %); composed = dispatch + work / rate (``params``: default = ``derive()``)."""
    p = derive(path, headline) if params is None else params
    d = p["host_dispatch_ns"]
    out = []
    for unit, rows in (("main", load(path)), ("headline", load_headline(headline))):
        for kernel in ("acc_score", "acc_context", "softmax", "base_score", "base_context"):
            for r in _sel(rows, kernel):
                if _rate_name(r) not in p:  # PHASE5_3 lists only the rates the headline unit measures
                    continue
                t = float(r["median_ns"])
                pred = d + float(r["work"]) / p[_rate_name(r)]
                out.append((unit, kernel, r["fmt"], r["shape"], r["d"], r["u"], int(r["ninst"]), t / 1e3,
                            pred / 1e3, 100 * (pred - t) / t))
    return out


# The phase5-3 [M] rates (fitted on the 128-instance phases only), kept for the headline-size check.
PHASE5_3 = {"host_dispatch_ns": 15000.0,
            "rate_acc_score_e4m3": 779.0, "rate_acc_score_e5m2": 781.0, "rate_acc_score_int8": 2250.0,
            "rate_acc_context_e4m3": 842.0, "rate_acc_context_e5m2": 835.0, "rate_acc_context_int8": 2880.0,
            "rate_softmax_e4m3": 201.0, "rate_softmax_e5m2": 199.0, "rate_softmax_int8": 209.0,
            "rate_base_score_e4m3_g1": 1250.0, "rate_base_score_e4m3_g4": 3600.0,
            "rate_base_score_e5m2_g1": 1220.0, "rate_base_score_e5m2_g4": 3520.0,
            "rate_base_score_int8_g1": 3970.0, "rate_base_score_int8_g4": 9120.0,
            "rate_base_context_e4m3_g1": 1180.0, "rate_base_context_e4m3_g4": 3360.0,
            "rate_base_context_e5m2_g1": 1140.0, "rate_base_context_e5m2_g4": 3270.0,
            "rate_base_context_int8_g1": 4550.0, "rate_base_context_int8_g4": 10400.0}


def headline_check(path=SUMMARY, headline=HEADLINE):
    """Headline-unit C_lo phases: (kernel, fmt, shape, (d,u), instances, measured us, phase5-3 composed us,
    error %, phase5-4 composed us, error %)."""
    old = {(r[1], r[2], r[3], r[6]): r for r in residuals(path, headline, PHASE5_3) if r[0] == "headline"}
    out = []
    for r in residuals(path, headline):
        if r[0] != "headline":
            continue
        o = old[(r[1], r[2], r[3], r[6])]
        out.append((r[1], r[2], r[3], f"({r[4]},{r[5]})", r[6], r[7], o[8], o[9], r[8], r[9]))
    return out


def peak_violations(params, path=SUMMARY, headline=HEADLINE, tol=1.0):
    """[(name, rate, peak)] of every rate above ``tol`` x its measured asymptotic peak."""
    return [(n, params[n], v) for n, v in peaks(path, headline).items() if params[n] > tol * v]


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    path = Path(argv[0]) if argv else SUMMARY
    for name, value in derive(path).items():
        print(f"{name:32s} {value:12.1f}  (3 s.f.: {sig3(value):g})")
    print("\nC_hi diagnostic rates (not composed):")
    for name, value in c_hi_rates(path).items():
        print(f"  {name:20s} {value:8.1f}")
    print("\nAsymptotic-peak cross-check (rate / L2-block peak):")
    p = derive(path)
    for name, peak in peaks(path).items():
        print(f"  {name:28s} {p[name]:8.1f} / {peak:8.1f} = {p[name] / peak:.3f}")
    print(f"  violations: {peak_violations(p, path) or 'none'}"
          f" (phase5-3 rates: {[v[0] for v in peak_violations(PHASE5_3, path)]})")
    print("\nHeadline-size check: measured C_lo vs dispatch + work/rate (phase5-3 rates, phase5-4 rates):")
    for kernel, f, shape, du, n, t, p3, e3, p4, e4 in headline_check(path):
        print(f"  {kernel:12s} {f:5s} {shape:12s} {du} {n:5d} inst  measured {t:8.1f} us  phase5-3 {p3:8.1f}"
              f" ({e3:+5.1f}%)  phase5-4 {p4:8.1f} ({e4:+5.1f}%)")
    print("\nResidual of dispatch + work/rate vs measured C_lo phase time (128-instance main unit):")
    for unit, kernel, f, shape, d, u, n, t, pred, err in residuals(path):
        if unit == "main":
            print(f"  {kernel:12s} {f:5s} {shape:13s} ({d},{u}) measured {t:7.1f} us  composed {pred:7.1f} us"
                  f"  {err:+5.1f}%  ({pred - t:+.1f} us)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
