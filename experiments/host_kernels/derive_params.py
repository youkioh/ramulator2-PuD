"""Stage 2: derive the [M] host-model parameters from the stage-1 measurements.

  python3 experiments/host_kernels/derive_params.py [data/summary.csv]

Prints every measured value that ``tools/pud_du_generator/host_model.py``
``HOST_DEFAULTS`` carries with label ``[M]``, how it is derived, and the
residual of the composed cost ``dispatch + work / rate`` at every measured
phase (decision H §10, "Host-compute calibration"). The unit test
``test_measured_defaults_match_derivation`` checks that ``HOST_DEFAULTS``
equals ``derive()`` rounded to three significant digits.

Rules (all from ``summary.csv``, unit ``main512_t32``: 32 pinned physical
cores, 512-bit, sleeping workers; ``lo`` = operands cache-resident = C_lo):

- dispatch = the empty-kernel phase (``noop``) median, sleeping and spinning.
- accumulation (Score, Context) and softmax: one rate per (term, format),
  the least-squares fit of ``t - dispatch = work / rate`` over every measured
  shape and ``(d,u)`` (no intercept; large phases weigh most).
- processor-only dot products: one rate per (term, format, G) with
  ``rate = work / (t - dispatch)`` at the measured shape of that ``G``
  (gpt3-6.7b G = 1, llama3.1-8b G = 4, llama3.1-70b G = 8); a single rate
  per format misrepresents G = 1 by about 2x (K/V reuse grows with G).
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
FORMATS = ("e4m3", "e5m2", "int8")
SHAPE_G = {"gpt3-6.7b": 1, "llama3.1-8b": 4, "llama3.1-70b": 8}


def load(path=SUMMARY):
    with open(path, newline="") as stream:
        return [r for r in csv.DictReader(stream) if r["unit"] == "main512_t32"]


def _sel(rows, kernel, variant="lo", mode="sleep", **match):
    return [r for r in rows if r["kernel"] == kernel and r["variant"] == variant and r["mode"] == mode
            and all(r[k] == v for k, v in match.items())]


def _fit(points, dispatch):
    """Least-squares ``rate`` of ``t - dispatch = w / rate`` (no intercept)."""
    return sum(w * w for w, _ in points) / sum(w * (t - dispatch) for w, t in points)


def _points(rows):
    return [(float(r["work"]), float(r["median_ns"])) for r in rows]


def derive(path=SUMMARY):
    """{parameter name: value} of every [M] host-model parameter, plus diagnostics."""
    rows = load(path)
    out = {}
    noop = {r["mode"]: float(r["median_ns"]) for r in rows if r["kernel"] == "noop"}
    dispatch = out["host_dispatch_ns"] = noop["sleep"]
    out["dispatch_spin_ns"] = noop["spin"]  # option value (documented in HOST_DEFAULTS source)
    for term, kernel in (("acc_score", "acc_score"), ("acc_context", "acc_context"), ("softmax", "softmax")):
        for f in FORMATS:
            out[f"rate_{term}_{f}"] = _fit(_points(_sel(rows, kernel, fmt=f)), dispatch)
    for term in ("score", "context"):
        for f in FORMATS:
            for shape, G in SHAPE_G.items():
                (r,) = _sel(rows, f"base_{term}", fmt=f, shape=shape)
                out[f"rate_base_{term}_{f}_g{G}"] = float(r["work"]) / (float(r["median_ns"]) - dispatch)
        for f, key in (("int8", "int8"), ("e4m3", "fp8")):
            (r,) = _sel(rows, f"naive_{term}", fmt=f)
            out[f"rate_naive_{term}_{key}"] = float(r["work"]) / (float(r["median_ns"]) - dispatch)
    out["rate_transpose_v2h"] = _fit(_points([r for r in _sel(rows, "transpose_v2h")
                                              if r["shape"] != "llama3.1-8b"]), dispatch)
    peaks = {r["kernel"]: float(r["rate_per_ns"]) for r in rows if r["kernel"].startswith("peak_")}
    out["rate_gemv_int8"] = peaks["peak_dpbusd"]
    out["rate_gemv_fp8"] = peaks["peak_dpbf16"]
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


def residuals(path=SUMMARY):
    """Per measured C_lo phase: (kernel, fmt, shape, d, u, measured us, composed us, error %)."""
    rows, p = load(path), derive(path)
    d = p["host_dispatch_ns"]
    out = []
    for kernel, name in (("acc_score", "rate_acc_score_{f}"), ("acc_context", "rate_acc_context_{f}"),
                         ("softmax", "rate_softmax_{f}")):
        for r in _sel(rows, kernel):
            t = float(r["median_ns"])
            pred = d + float(r["work"]) / p[name.format(f=r["fmt"])]
            out.append((kernel, r["fmt"], r["shape"], r["d"], r["u"], t / 1e3, pred / 1e3, 100 * (pred - t) / t))
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    path = Path(argv[0]) if argv else SUMMARY
    for name, value in derive(path).items():
        print(f"{name:32s} {value:12.1f}  (3 s.f.: {sig3(value):g})")
    print("\nC_hi diagnostic rates (not composed):")
    for name, value in c_hi_rates(path).items():
        print(f"  {name:20s} {value:8.1f}")
    print("\nResidual of dispatch + work/rate vs measured C_lo phase time:")
    for kernel, f, shape, d, u, t, pred, err in residuals(path):
        print(f"  {kernel:12s} {f:5s} {shape:13s} ({d},{u}) measured {t:7.1f} us  composed {pred:7.1f} us"
              f"  {err:+5.1f}%  ({pred - t:+.1f} us)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
