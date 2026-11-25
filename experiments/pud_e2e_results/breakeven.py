"""Host-rate break-even analysis (review R8) by phase-additive recomposition.

  python -m experiments.pud_e2e_results.breakeven [--out build/pud-e2e/p5]

Decision H §10 ("Host-compute calibration"). For every simulated point of the
E4M3 L0 grids the host phases are recomputed with ``host_model`` under
modified parameters while every other phase keeps its simulated duration
(phase durations add exactly, H §10). This is exact for the host phases; it
ignores the refresh-alignment shift a different host-phase length causes in
the later phases (checked against re-simulated points in
``data/breakeven-validation.csv``). Under ``host_overlap = "max"`` the
overlapped RD durations are the simulated ones.

Host terms (axis = factor ``s`` on the calibrated rate; ``s = inf`` is
compute 0): ``accumulation`` (Score + Context rates), ``softmax``,
``baseline`` (processor-only dot products), ``all`` (``host_rate_scale``);
``dispatch`` is an absolute axis (ns per host phase).

Outputs (``data/``):

- ``breakeven.csv``: per (term, rule, shape, load, k) and criterion the first
  factor on each side of the calibrated point at which (a) the best ``(d,u)``
  changes, (b) PuD/processor-only moves by 5%, (c) PuD-faster flips
  (best ``(d,u)`` re-chosen at every axis value, among simulated points).
- ``rate-axis.csv``: best ``(d,u)``, step, processor-only and speedup along
  the ``all`` axis for every (shape, load, k), both rules.
- ``breakeven-validation.csv``: recomposed vs re-simulated step and
  processor-only times at the sensitivity / axis points.
"""
import argparse
import csv
import json
import math
from pathlib import Path

from tools.pud_du_generator import e2e, host_model

from .report import load
from .sweep import DATA, DEFAULT_OUT

GRIDS = ("grid-e4m3-F1", "grid-e4m3-F4", "grid-e4m3-F16", "grid-e4m3-L8192")
RULES = ("sum", "max")
TERMS = ("accumulation", "softmax", "baseline", "all", "dispatch")
FACTORS = [2 ** (i / 4) for i in range(-28, 29)]          # 1/128 .. 128
DISPATCH_NS = [0.0] + [1000.0 * 2 ** (i / 4) for i in range(0, 41)]  # 0, 1 us .. 1 ms
AXIS = (math.inf, 4, 2, 1, 0.5, 0.25, 0.125)              # host_rate_scale points of rate-axis.csv
INF = math.inf


def overrides(term, value, fmt, rule):
    """Host-parameter overrides that put ``term`` at axis ``value`` under ``rule``."""
    f = host_model.FORMAT_KEYS[fmt]
    base = host_model.host_params()
    out = dict(host_overlap=rule)
    scale = 0.0 if value == INF else value
    if term == "accumulation":
        for name in (f"rate_acc_score_{f}", f"rate_acc_context_{f}"):
            out[name] = base[name] * scale
    elif term == "softmax":
        out[f"rate_softmax_{f}"] = base[f"rate_softmax_{f}"] * scale
    elif term == "baseline":
        for name in base:
            if name.startswith("rate_base_") and f"_{f}_g" in name:
                out[name] = base[name] * scale
    elif term == "all":
        out["host_rate_scale"] = scale
    elif term == "dispatch":
        out["host_dispatch_ns"] = value
    else:
        raise KeyError(term)
    return out


class _Adds:
    """Picklable stand-in for ``DuLayout.host_adds`` (host_model reads only these fields)."""

    def __init__(self, lay):
        self.fmt, self.n_inst, self.G, self.L = lay.fmt, lay.n_inst, lay.G, lay.L
        self._adds = lay.host_adds()

    def host_adds(self):
        return self._adds


class Point:
    """One simulated PuD step: fixed (non-host) cycles + host phases recomputed on demand."""

    def __init__(self, result):
        self.config = result["config"]
        self.tck = result["latency"]["tck_ps"]
        workload = e2e.build_workload(self.config)
        lay = workload.layout
        # Keep only what host_model reads from a layout (a full F16 layout is GBs).
        self.layout = _Adds(lay)
        self.ctx = e2e.host_context(workload)
        del workload, lay
        cyc = {p["label"]: p["cycles"] for p in result["phases"]}
        self.overlap = {kind: sum(cyc[label] for label in labels) for kind, labels in self.ctx["rd_labels"].items()}
        host_labels = {p["label"] for p in result["phases"] if p["kind"] == "host" or p["host_cycles"]}
        self.fixed = result["latency"]["cycles"] - sum(cyc[label] for label in host_labels)
        self.cycles = result["latency"]["cycles"]
        self.params = self.config["host"]

    def step_ns(self, over):
        params = host_model.host_params(dict(self.params, **over))
        comps = host_model.pud_host_components(self.config["shape_dims"], self.layout, params, self.tck,
                                               overlap=self.overlap, tails=self.ctx["tails"],
                                               transposes=self.ctx["transposes"])
        return (self.fixed + sum(host_model.phase_cycles(comps).values())) * self.tck / 1000.0


class Baseline:
    """The processor-only step of a point, recomposed the same way."""

    def __init__(self, result):
        self.config = result["config"]
        base = result["baselines"]["simulated"]
        self.tck = base["latency"]["tck_ps"]
        cyc = {p["label"]: p["cycles"] for p in base["phases"]}
        self.overlap = dict(score=cyc["rd_k"], context=cyc["rd_v"])
        self.fixed = base["latency"]["cycles"] - sum(cyc[p["label"]] for p in base["phases"] if p["kind"] == "host")
        self.tails = e2e._BaselinePlan(self.config).tails()
        self.params = self.config["host"]

    def step_ns(self, over):
        params = host_model.host_params(dict(self.params, **over))
        s = self.config["sizes"]
        comps = host_model.baseline_host_components(self.config["shape_dims"], s["L"], s["G"], s["n_inst"], params,
                                                    self.tck, fmt=self.config["format"], overlap=self.overlap,
                                                    tails=self.tails)
        return (self.fixed + sum(host_model.phase_cycles(comps).values())) * self.tck / 1000.0


def result_index(root):
    out = {}
    for d in Path(root).iterdir():
        if d.is_dir() and "-" in d.name:
            out[d.name.rsplit("-", 1)[1]] = d / "result.json"
    return out


def load_cases(root):
    """{(shape, load, k): (points [(du, Point)], Baseline)} of the default-parameter E4M3 grids."""
    index = result_index(root)
    cases = {}
    for name in GRIDS:
        for row in load(name):
            result = json.loads(index[row["key"]].read_text())
            key = (row["shape"], row["load"], row["k"])
            pts, base = cases.setdefault(key, ([], None))
            pts.append(((row["d_s"], row["u_s"]), Point(result)))
            if base is None:
                cases[key] = (pts, Baseline(result))
    return cases


# ---- capacity-derived batch (results report §11): B differs per (d,u) --------------------
CAP_GRID = "cap-e4m3-r512"


def _cap_point(path):
    result = json.loads(Path(path).read_text())
    return Point(result), Baseline(result), result["config"]["shape_dims"]["B"]


def load_cap_cases(root, jobs=6):
    """{(shape, "Cap", k): [(du, Point, Baseline, B)]}: each point has its own batch and baseline."""
    from concurrent.futures import ProcessPoolExecutor
    index = result_index(root)
    rows = load(CAP_GRID)
    with ProcessPoolExecutor(jobs) as pool:
        built = list(pool.map(_cap_point, [index[r["key"]] for r in rows]))
    cases = {}
    for row, (pt, base, B) in zip(rows, built):
        cases.setdefault((row["shape"], "Cap", row["k"]), []).append(((row["d_s"], row["u_s"]), pt, base, B))
    return cases


def evaluate_cap(case, term, value, rule):
    """Best (d,u) by throughput B/T; speedup vs processor-only at that point's batch."""
    fmt = case[0][1].config["format"]
    over = overrides(term, value, fmt, rule)
    best = None
    for du, pt, base, B in case:
        t = pt.step_ns(over)
        if best is None or B / t > best[0]:
            best = (B / t, du, t, base, B)
    tput, du, t, base, B = best
    proc = base.step_ns(over)
    return dict(du=du, step_ns=t, proc_ns=proc, speedup=proc / t, tokens_per_s=tput * 1e9, B=B)


def evaluate(case, term, value, rule):
    if isinstance(case, list):
        return evaluate_cap(case, term, value, rule)
    pts, base = case
    fmt = pts[0][1].config["format"]
    over = overrides(term, value, fmt, rule)
    times = [(p.step_ns(over), du) for du, p in pts]
    t, du = min(times)
    proc = base.step_ns(over)
    return dict(du=du, step_ns=t, proc_ns=proc, speedup=proc / t)


def _crossing(case, term, rule, axis, ref, test):
    """First axis value on each side of 1 (or of the calibrated dispatch) where ``test`` holds."""
    out = {}
    if term == "dispatch":
        d0 = host_model.HOST_DEFAULTS["host_dispatch_ns"][0]
        sides = dict(cheaper=[v for v in reversed(axis) if v < d0], costlier=[v for v in axis if v > d0])
    else:
        sides = dict(slower=[v for v in reversed(axis) if v < 1], faster=[v for v in axis if v > 1] + [INF])
    for side, values in sides.items():
        out[side] = None
        for v in values:
            e = evaluate(case, term, v, rule)
            if test(e, ref):
                out[side] = (v, e)
                break
    return out


CRITERIA = {
    "best_du_changes": lambda e, ref: e["du"] != ref["du"],
    "ratio_moves_5pct": lambda e, ref: abs(e["speedup"] / ref["speedup"] - 1) >= 0.05,
    "pud_faster_flips": lambda e, ref: (e["speedup"] > 1) != (ref["speedup"] > 1),
}


def breakeven(cases):
    rows = []
    for (shape, load_, k), case in sorted(cases.items()):
        fmt = (case[0][1] if isinstance(case, list) else case[0][0][1]).config["format"]
        for rule in RULES:
            for term in TERMS:
                axis = DISPATCH_NS if term == "dispatch" else FACTORS
                ref = evaluate(case, term, host_model.HOST_DEFAULTS["host_dispatch_ns"][0] if term == "dispatch"
                               else 1, rule)
                for crit, test in CRITERIA.items():
                    for side, hit in _crossing(case, term, rule, axis, ref, test).items():
                        v, e = hit if hit else (None, None)
                        rows.append(dict(
                            term=term, rule=rule, shape=shape, load=load_, k=k, criterion=crit, side=side,
                            value=("inf" if v == INF else v), rate=_rate(term, v, fmt),
                            ref_du=f"({ref['du'][0]},{ref['du'][1]})", ref_speedup=ref["speedup"],
                            du=f"({e['du'][0]},{e['du'][1]})" if e else None,
                            speedup=e["speedup"] if e else None))
    return rows


def _rate(term, v, fmt):
    """Absolute value of the axis point (first rate of the term), for the report."""
    if v is None:
        return None
    if term == "dispatch":
        return v
    if v == INF:
        return "inf"
    f = host_model.FORMAT_KEYS[fmt]
    name = {"accumulation": f"rate_acc_score_{f}", "softmax": f"rate_softmax_{f}",
            "baseline": f"rate_base_score_{f}_g4", "all": f"rate_acc_score_{f}"}[term]
    return host_model.HOST_DEFAULTS[name][0] * v


def rate_axis(cases):
    rows = []
    for (shape, load_, k), case in sorted(cases.items()):
        for rule in RULES:
            for s in AXIS:
                e = evaluate(case, "all", s, rule)
                rows.append(dict(shape=shape, load=load_, k=k, rule=rule, host_rate_scale="inf" if s == INF else s,
                                 du=f"({e['du'][0]},{e['du'][1]})", step_ns=e["step_ns"], proc_ns=e["proc_ns"],
                                 speedup=e["speedup"], **({"B": e["B"], "tokens_per_s": e["tokens_per_s"]}
                                                          if "B" in e else {})))
    return rows


def validation(root):
    """Recomposed (from the default run at the same point) vs re-simulated, for every non-default host run."""
    index = result_index(root)
    defaults = {}
    for name in GRIDS:
        for row in load(name):
            defaults[(row["shape_label"], row["d_s"], row["u_s"], row["k"])] = row["key"]
    rows = []
    base_params = host_model.host_params()
    for name in ("sensitivity", "gpt3-f16-axis", "grid-rate-scale", "calibration-legacy"):
        for row in load(name):
            ref = defaults.get((row["shape_label"], row["d_s"], row["u_s"], row["k"]))
            if not ref:
                continue
            sim = json.loads(index[row["key"]].read_text())
            cfg = sim["config"]
            if (cfg["energy"] or cfg["transfer_granularity"] != "ideal" or "transfer_order" in cfg
                    or "controller" in cfg):
                continue
            over = {n: v for n, v in cfg["host"].items() if v != base_params[n]}
            if not over or set(over) & {"p_idle_w", "p_active_w", "eta_mem"}:
                continue
            default = json.loads(index[ref].read_text())
            p, b = Point(default), Baseline(default)
            t, tb = p.step_ns(over), b.step_ns(over)
            st, sb = sim["latency"]["ns"], sim["baselines"]["simulated"]["latency"]["ns"]
            rows.append(dict(series=name, tag=row.get("sensitivity"), shape=row["shape_label"],
                             du=f"({row['d_s']},{row['u_s']})", k=row["k"], recomposed_ns=t, simulated_ns=st,
                             error=t / st - 1, proc_recomposed_ns=tb, proc_simulated_ns=sb, proc_error=tb / sb - 1))
    return rows


def validation_cap(root):
    """Recomposed (from the default cap run) vs re-simulated, for the cap-sens host runs."""
    index = result_index(root)
    defaults = {(r["shape_label"], r["d_s"], r["u_s"], r["k"]): r["key"] for r in load(CAP_GRID)}
    base_params = host_model.host_params()
    rows = []
    for row in load("cap-sens-r512"):
        ref = defaults.get((row["shape_label"], row["d_s"], row["u_s"], row["k"]))
        sim = json.loads(index[row["key"]].read_text())
        cfg = sim["config"]
        over = {n: v for n, v in cfg["host"].items() if v != base_params[n]}
        if not ref or "controller" in cfg or not over or "transposition" in over:
            continue
        default = json.loads(index[ref].read_text())
        p, b = Point(default), Baseline(default)
        t, tb = p.step_ns(over), b.step_ns(over)
        st, sb = sim["latency"]["ns"], sim["baselines"]["simulated"]["latency"]["ns"]
        rows.append(dict(series="cap-sens-r512", tag=row.get("sensitivity"), shape=row["shape_label"],
                         du=f"({row['d_s']},{row['u_s']})", k=row["k"], recomposed_ns=t, simulated_ns=st,
                         error=t / st - 1, proc_recomposed_ns=tb, proc_simulated_ns=sb, proc_error=tb / sb - 1))
    return rows


def _write(name, rows):
    if not rows:
        return
    with open(DATA / name, "w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        for r in rows:
            writer.writerow({k: float(f"{v:.6g}") if isinstance(v, float) else v for k, v in r.items()})


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", type=Path, default=DEFAULT_OUT)
    p.add_argument("--skip-validation", action="store_true")
    p.add_argument("--cap", action="store_true",
                   help="capacity-derived batch (cap-e4m3-r512): breakeven-cap.csv, rate-axis-cap.csv, "
                        "breakeven-cap-validation.csv")
    p.add_argument("--jobs", type=int, default=6)
    args = p.parse_args(argv)
    if args.cap:
        cases = load_cap_cases(args.out, args.jobs)
        _write("rate-axis-cap.csv", rate_axis(cases))
        _write("breakeven-cap.csv", breakeven(cases))
        if not args.skip_validation:
            _write("breakeven-cap-validation.csv", validation_cap(args.out))
        return 0
    cases = load_cases(args.out)
    _write("rate-axis.csv", rate_axis(cases))
    _write("breakeven.csv", breakeven(cases))
    if not args.skip_validation:
        _write("breakeven-validation.csv", validation(args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
