"""Figures and Markdown tables of the e2e results report from ``data/*.csv``.

  python -m experiments.pud_e2e_results.report [--tables-only]

Figures go to ``fig/`` (SVG); tables are printed as Markdown (the report
docs/pud/references/investigations/2026-11-20-e2e-attention-energy-results.md
quotes them).
"""
import argparse
import csv
import math
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA, FIG = HERE / "data", HERE / "fig"
SHAPES = ("gpt3-6.7b", "llama3.1-8b")
# Excluded from the evaluation at the user's direction (2026-11-25); its rows stay in the older CSVs.
EXCLUDED = ("llama3.1-70b",)
KS = (1, 2, 4, 8, 16, 64)
PARTS = (("pud", "PuD compute"), ("readback", "partial-sum readback"),
         ("host_accumulation", "host accumulation (proc.: dot products)"), ("write", "host writes"),
         ("host_other", "other host (QKV, proj., dispatch, softmax)"))
COLORS = ("#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4")  # dataviz categorical slots 1-5
INK, MUTED, GRID = "#1f1f1e", "#6b6a63", "#e4e3dd"


def _num(v):
    if v in (None, ""):
        return None
    if v in ("True", "False"):
        return v == "True"
    try:
        f = float(v)
        return int(f) if f.is_integer() and "." not in v and "e" not in v.lower() else f
    except ValueError:
        return v


def load(name):
    path = DATA / f"{name}.csv"
    if not path.exists():
        return []
    with open(path, newline="") as stream:
        rows = [{k: v if k == "key" else _num(v) for k, v in r.items()} for r in csv.DictReader(stream)
                if not str(r.get("shape", "")).startswith(EXCLUDED)]
    for r in rows:  # sweep shape labels carry the load ("llama3.1-8b-F4"); keep the W §9 name
        r["shape_label"] = r["shape"]
        r["shape"] = next((s for s in SHAPES if r["shape"].startswith(s)), r["shape"])
    return rows


def us(ns):
    return f"{ns / 1e3:,.0f}" if ns is not None else "-"


def best(rows, **match):
    sel = [r for r in rows if all(r.get(k) == v for k, v in match.items())]
    return min(sel, key=lambda r: r["latency.ns"]) if sel else None


def du(r):
    return f"({r['d_s']},{r['u_s']})"


def table(head, rows):
    out = ["| " + " | ".join(head) + " |", "|" + "|".join(" --- " for _ in head) + "|"]
    out += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return "\n".join(out)


# ---- tables ---------------------------------------------------------------------
def t_baseline(rows):
    body = []
    for s in SHAPES:
        b = best(rows, shape=s, k=1)
        if not b:
            continue
        sim, ana = b["comparison.simulated_ns"], b["comparison.analytical_ns"]
        body.append([s, du(b), us(b["latency.ns"]), us(b["latency.headline_ns.pud"]),
                     us(b["latency.headline_ns.readback"]), us(b["latency.headline_ns.host_accumulation"]),
                     us(b["latency.headline_ns.write"]), us(b["latency.headline_ns.host_other"]), us(sim), us(ana),
                     f"{b['latency.ns'] / sim:.2f}x", f"{b['latency.ns'] / ana:.2f}x"])
    return table(["shape", "best (d,u) k=1", "step us", "PuD", "readback", "host acc", "writes", "other host",
                  "proc-only sim us", "proc-only analytical us", "PuD / proc sim", "PuD / proc analytical"], body)


def t_named(rows):
    body = []
    for s in SHAPES:
        for d, u in ((4, 8), (8, 4)):
            r = best(rows, shape=s, k=1, d_s=d, u_s=u)
            if r:
                body.append([s, du(r), us(r["latency.ns"]), us(r["latency.headline_ns.pud"]),
                             us(r["latency.headline_ns.readback"] + r["latency.headline_ns.write"]),
                             f"{r['latency.ns'] / r['comparison.analytical_ns']:.2f}x",
                             f"{(r['data_movement.wr_bytes'] + r['data_movement.rd_bytes']) / 1e6:.2f}",
                             r["row_set_count"]])
    return table(["shape", "(d,u) k=1", "step us", "PuD us", "transfers us", "vs proc analytical",
                  "moved MB (WR+RD)", "row-sets (Banks)"], body)


def t_per_k(rows, shape, load_):
    base = best(rows, shape=shape, load=load_, k=1)
    body = []
    for k in KS:
        r = best(rows, shape=shape, load=load_, k=k)
        if not r:
            continue
        h = {p: r[f"latency.headline_ns.{p}"] for p, _ in PARTS}
        host_side = h["readback"] + h["host_accumulation"] + h["write"]
        body.append([r["variant"], du(r), r["row_set_count"], r["sequential_row_sets_per_bank"], us(r["latency.ns"]),
                     us(h["pud"]), us(h["readback"]), us(h["host_accumulation"]), us(h["write"]), us(h["host_other"]),
                     f"{h['pud'] / r['latency.ns']:.0%}", f"{host_side / r['latency.ns']:.0%}",
                     f"{base['latency.ns'] / r['latency.ns']:.2f}x",
                     f"{r['comparison.simulated_ns'] / r['latency.ns']:.3f}"])
    return table(["k", "best (d,u)", "row-sets", "per Bank", "step us", "PuD", "readback", "host acc", "writes",
                  "other host", "PuD share", "readback+acc+writes share", "vs best k=1", "speedup vs proc sim"],
                 body)


def t_energy(rows):
    body = []
    for s in SHAPES:
        for k in (1, None):
            r = best(rows, shape=s, k=k) if k else best(rows, shape=s)
            if not r:
                continue
            body.append([s, f"{r['variant']} {du(r)}", f"{r['energy_nj.dram_total'] / 1e3:,.1f}",
                         f"{r['energy_nj.pud_dynamic'] / 1e3:,.1f}", f"{r['energy_nj.io'] / 1e3:,.1f}",
                         f"{r['energy_nj.background'] / 1e3:,.1f}", f"{r['energy_nj.host'] / 1e3:,.1f}",
                         f"{r['baseline.energy_nj.dram_total'] / 1e3:,.1f}", f"{r['baseline.energy_nj.host'] / 1e3:,.1f}",
                         f"{r['flops_per_j.core'] / 1e9:.2f}", f"{r['flops_per_j.layer_with_host'] / 1e9:.3f}",
                         f"{r['baseline.flops_per_j.layer_with_host'] / 1e9:.3f}",
                         f"{r['power.dimm_average_mw']:,.0f}", f"{r['power.peak.tFAW.dimm_total_mw']:,.0f}",
                         f"{r['power.peak.tFAW.vs_idd7_envelope']:.2f}", f"{r['power.peak.tFAW.vs_tfaw_envelope']:.2f}",
                         f"{r['power.peak.1us.dimm_total_mw']:,.0f}", f"{r['bus.utilization']:.3f}",
                         f"{r['bus.max_phase_utilization']:.3f}"])
    return table(["shape", "config", "DRAM uJ", "PuD dyn uJ", "I/O uJ", "backgr uJ", "host uJ", "proc DRAM uJ",
                  "proc host uJ", "core GFLOPS/J", "layer+host GFLOPS/J", "proc layer+host GFLOPS/J",
                  "DIMM avg mW", "DIMM peak tFAW mW", "peak/IDD7", "peak/tFAW env", "DIMM peak 1us mW",
                  "bus util", "max phase util"], body)


def t_upper(rows):
    body = []
    for s in SHAPES:
        for k in (2, 4, 16, 64):
            r = best(rows, shape=s, k=k)
            if r:
                body.append([s, f"{r['variant']} {du(r)}", f"{r['energy_nj.pud_dynamic'] / 1e3:,.1f}",
                             f"{r['energy_nj.pud_dynamic_upper'] / 1e3:,.1f}",
                             f"{r['flops_per_j.core'] / 1e9:.2f}", f"{r['flops_per_j.core_upper'] / 1e9:.2f}",
                             f"{r['power.peak.tFAW.dimm_total_mw']:,.0f}", f"{r['power.peak.tFAW.dimm_total_upper_mw']:,.0f}",
                             f"{r['prior_art.total_nj'] / 1e3:,.1f}"])
    return table(["shape", "config", "PuD dyn primary uJ", "PuD dyn upper uJ", "core GFLOPS/J primary",
                  "core GFLOPS/J upper", "peak tFAW primary mW", "peak tFAW upper mW", "CACTI prior-art PuD uJ"], body)


def t_variant(l0, l3, load_="F1"):
    body = []
    for s in SHAPES:
        for k in (1, 4, 16):
            a, b = best(l0, shape=s, load=load_, k=k), best(l3, shape=s, load=load_, k=k)
            if a and b:
                body.append([s, k, f"{du(a)} {us(a['latency.ns'])}", f"{du(b)} {us(b['latency.ns'])}",
                             f"{b['latency.ns'] / a['latency.ns']:.2f}x",
                             f"{b['latency.headline_ns.pud'] / a['latency.headline_ns.pud']:.2f}x",
                             f"{b['energy_nj.dram_total'] / a['energy_nj.dram_total']:.2f}x"])
    return table(["shape", "k", "L0 best (d,u) us", "l3-ftz best (d,u) us", "step ratio", "PuD time ratio",
                  "DRAM energy ratio"], body)


def t_formats(sets):
    body = []
    for s in SHAPES:
        cells = [s]
        for name, rows in sets:
            r1, rb = best(rows, shape=s, k=1), best(rows, shape=s)
            cells.append(f"{du(r1)} {us(r1['latency.ns'])} / {rb['variant'].split('-')[0]} {du(rb)} {us(rb['latency.ns'])}"
                         if r1 else "-")
        body.append(cells)
    return table(["shape"] + [f"{n}: best k=1 / best overall (us)" for n, _ in sets], body)


def _f(v, fmt="{:.3f}"):
    return fmt.format(v) if isinstance(v, (int, float)) else str(v if v not in (None, "") else "-")


def t_calibration(e4, legacy):
    """Phase-5 assumed host model vs calibrated, per (shape, load) at k = 1 and the best k."""
    body = []
    for s in SHAPES:
        for load_ in ("F1", "F4", "F16"):
            new_all = best(e4, shape=s, load=load_)
            for k in sorted({1, new_all["k"]} if new_all else ()):
                new, old = best(e4, shape=s, load=load_, k=k), best(legacy, shape=s, load=load_, k=k)
                if not (new and old):
                    continue
                body.append([s, load_, k, f"{du(old)} {us(old['latency.ns'])}", us(old["comparison.simulated_ns"]),
                             f"{old['comparison.speedup_vs_simulated']:.3f}",
                             f"{du(new)} {us(new['latency.ns'])}", us(new["comparison.simulated_ns"]),
                             f"{new['comparison.speedup_vs_simulated']:.3f}",
                             f"{new['latency.ns'] / old['latency.ns']:.3f}",
                             f"{old['flops_per_j.layer_with_host'] / 1e9:.2f} / "
                             f"{old['baseline.flops_per_j.layer_with_host'] / 1e9:.2f}",
                             f"{new['flops_per_j.layer_with_host'] / 1e9:.2f} / "
                             f"{new['baseline.flops_per_j.layer_with_host'] / 1e9:.2f}"])
    return table(["shape", "load", "k", "phase-5 model: best (d,u) step us", "proc us", "speedup",
                  "calibrated: best (d,u) step us", "proc us", "speedup", "step new/old",
                  "layer+host GFLOPS/J PuD / proc (phase-5)", "(calibrated)"], body)


def t_kgain(e4, legacy):
    """Best-k gain over k = 1 (step k=1 / best step over k <= 16 and k64-ideal), both host models."""
    body = []
    for s in SHAPES:
        for load_ in ("F1", "F4", "F16"):
            cells = [s, load_]
            for rows in (legacy, e4):
                k1 = best(rows, shape=s, load=load_, k=1)
                bk = min((r for r in rows if r["shape"] == s and r["load"] == load_ and r["k"] <= 16),
                         key=lambda r: r["latency.ns"], default=None)
                cells.append(f"{k1['latency.ns'] / bk['latency.ns']:.2f}x (k={bk['k']} {du(bk)})" if k1 and bk else "-")
            body.append(cells)
    return table(["shape", "load", "best-k gain, phase-5 host model", "best-k gain, calibrated"], body)


def t_host_terms(e4):
    """Charged host time per kind at the best k = 1 points (F1)."""
    body = []
    for s in SHAPES:
        r = best(e4, shape=s, load="F1", k=1)
        if not r:
            continue
        g = lambda key: r.get(key) or 0.0
        body.append([s, du(r), us(g("latency.host_ns_by_kind.dispatch")), us(g("latency.host_ns_by_kind.memory")),
                     us(g("latency.host_ns_by_kind.accumulation")), us(g("latency.host_ns_by_kind.elementwise")),
                     us(g("baseline.host_ns_by_kind.dispatch")), us(g("baseline.host_ns_by_kind.accumulation")),
                     us(g("baseline.host_ns_by_kind.elementwise"))])
    return table(["shape", "best (d,u) k=1", "PuD dispatch", "PuD weights (memory)", "PuD accumulation",
                  "PuD softmax", "proc dispatch", "proc dot products", "proc softmax"], body)


def t_sensitivity(rows):
    points = []
    for r in rows:
        key = (r["load"], du(r), r["k"])
        if key not in points:
            points.append(key)
    default = {key: next(r for r in rows if (r["load"], du(r), r["k"]) == key and r["sensitivity"] == "default")
               for key in points}
    tags = list(dict.fromkeys(r["sensitivity"] for r in rows))
    body = [["default step us / speedup"] + [f"{us(default[k]['latency.ns'])} / "
                                             f"{default[k]['comparison.speedup_vs_simulated']:.3f}" for k in points]]
    for tag in tags[1:]:
        cells = [tag]
        for key in points:
            r = next((x for x in rows if (x["load"], du(x), x["k"]) == key and x["sensitivity"] == tag), None)
            cells.append(f"{r['latency.ns'] / default[key]['latency.ns'] - 1:+.1%} / "
                         f"{r['comparison.speedup_vs_simulated']:.3f}" if r else "-")
        body.append(cells)
    return table(["parameter"] + [f"{l} k{k} {d}" for l, d, k in points], body)


def t_gpt3_axis(rows, axis):
    """GPT-3 GEMV at 256 instances across host_rate_scale (simulated) and recomposed best-(d,u) speedup."""
    body = []
    pts = sorted({(r["k"], du(r)) for r in rows})
    for rule in ("sum", "max"):
        for scale in (0, 0.25, 0.5, 1, 2, 4):
            tag = f"host_rate_scale={scale},host_overlap={rule}"
            cells = [rule, "compute 0" if scale == 0 else f"{scale}x"]
            for k, d in pts:
                r = next((x for x in rows if x["k"] == k and du(x) == d and x["sensitivity"] == tag), None)
                cells.append(f"{r['comparison.speedup_vs_simulated']:.3f}" if r else "-")
            ax = [a for a in axis if a["shape"] == "gpt3-6.7b" and a["load"] == "F16" and a["rule"] == rule
                  and str(a["host_rate_scale"]) == ("inf" if scale == 0 else str(scale))]
            best_k = max(ax, key=lambda a: a["speedup"]) if ax else None
            cells.append(f"{best_k['speedup']:.3f} (k={best_k['k']} {best_k['du']})" if best_k else "-")
            body.append(cells)
    return table(["rule", "host rate"] + [f"k={k} {d}" for k, d in pts] + ["best over grid (recomposed)"], body)


def t_breakeven(rows):
    """Nearest break-even per (term, rule, criterion) over all E4M3 cases with k <= 16 (k64-ideal excluded)."""
    body = []
    for term in ("all", "accumulation", "softmax", "baseline", "dispatch"):
        for rule in ("sum", "max"):
            for crit in ("best_du_changes", "ratio_moves_5pct", "pud_faster_flips"):
                cells = [term, rule, crit]
                for side in (("slower", "faster") if term != "dispatch" else ("cheaper", "costlier")):
                    sel = [r for r in rows if r["term"] == term and r["rule"] == rule and r["criterion"] == crit
                           and r["side"] == side and r["value"] not in (None, "") and r["k"] <= 16]
                    if not sel:
                        cells.append("none")
                        continue
                    if term == "dispatch":
                        hit = min(sel, key=lambda r: abs(float(r["value"]) - 15000))
                        cells.append(f"{float(hit['value']) / 1e3:.1f} us ({hit['shape']} {hit['load']} k{hit['k']})")
                    else:
                        hit = min(sel, key=lambda r: abs(math.log(float(r["value"]))) if r["value"] != "inf"
                                  else math.inf)
                        v = "compute 0" if hit["value"] == "inf" else f"{float(hit['value']):.3g}x"
                        cells.append(f"{v} ({hit['shape']} {hit['load']} k{hit['k']})")
                body.append(cells)
    return table(["term", "rule", "criterion", "nearest slower/cheaper", "nearest faster/costlier"], body)


# ---- figures --------------------------------------------------------------------
def _setup():
    import matplotlib
    matplotlib.use("Agg")
    matplotlib.rcParams.update({"svg.fonttype": "none", "svg.hashsalt": "pud-e2e", "font.family": "DejaVu Sans",
                                "axes.facecolor": "white", "figure.facecolor": "white"})


def _save(fig, path):
    fig.savefig(path, metadata={"Date": None})
    text = Path(path).read_text()  # matplotlib leaves trailing spaces in path data
    Path(path).write_text("\n".join(line.rstrip() for line in text.splitlines()) + "\n")
    preview = Path(__import__("os").environ.get("PUD_FIG_PREVIEW", ""))
    if preview.name:
        preview.mkdir(parents=True, exist_ok=True)
        fig.savefig(preview / (Path(path).stem + ".png"), dpi=110)


def _style(ax):
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(MUTED)
    ax.tick_params(colors=MUTED, labelsize=8)
    ax.yaxis.grid(True, color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)


def fig_headline(rows, shape, loads, path, title):
    _setup()
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(1, len(loads), figsize=(3.4 * len(loads), 3.6))
    for ax, (load_, label) in zip(axes, loads):
        cols, names = [], []
        for k in KS:
            r = best(rows, shape=shape, load=load_, k=k)
            if r:
                cols.append([r[f"latency.headline_ns.{p}"] / 1e3 for p, _ in PARTS])
                names.append(f"k={k}{'*' if k > 16 else ''}\n{du(r)}")
        b = best(rows, shape=shape, load=load_, k=1)
        cols.append([b[f"baseline.headline_ns.{p}"] / 1e3 for p, _ in PARTS])
        names.append("proc.\nonly")
        x = range(len(cols))
        bottom = [0.0] * len(cols)
        for i, ((_, name), color) in enumerate(zip(PARTS, COLORS)):
            vals = [c[i] for c in cols]
            ax.bar(x, vals, 0.7, bottom=bottom, color=color, edgecolor="white", linewidth=1,
                   label=name if ax is axes[0] else None)
            bottom = [a + v for a, v in zip(bottom, vals)]
        _style(ax)
        ax.set_xticks(list(x), names, fontsize=7)
        ax.set_title(label, fontsize=9, color=INK)
        ax.set_ylabel("decode-step latency (us)" if ax is axes[0] else "", fontsize=8, color=MUTED)
    fig.legend(loc="lower center", ncol=5, fontsize=7, frameon=False)
    fig.suptitle(title, fontsize=10, color=INK)
    fig.tight_layout(rect=(0, 0.08, 1, 0.95))
    _save(fig, path)
    plt.close(fig)


def fig_heatmap(rows, shape, loads, path):
    _setup()
    import matplotlib.pyplot as plt
    from matplotlib.colors import LinearSegmentedColormap, LogNorm
    cmap = LinearSegmentedColormap.from_list("blue", ["#cde2fb", "#2a78d6", "#0d366b"])
    fig, axes = plt.subplots(1, len(loads), figsize=(3.6 * len(loads), 4.4))
    for ax, (load_, label) in zip(axes, loads):
        sel = [r for r in rows if r["shape"] == shape and r["load"] == load_]
        dus = sorted({(r["d_s"], r["u_s"]) for r in sel}, key=lambda t: (t[0] * t[1], t[0]))
        grid = [[None] * len(KS) for _ in dus]
        for r in sel:
            grid[dus.index((r["d_s"], r["u_s"]))][KS.index(r["k"])] = r["latency.ns"] / r["comparison.simulated_ns"]
        vals = [v for row in grid for v in row if v]
        norm = LogNorm(min(vals), max(vals))
        for i, row in enumerate(grid):
            for j, v in enumerate(row):
                if v is None:
                    continue
                ax.add_patch(plt.Rectangle((j, i), 0.96, 0.92, color=cmap(norm(v))))
                ax.text(j + 0.48, i + 0.46, f"{v:.1f}", ha="center", va="center", fontsize=6,
                        color="white" if norm(v) > 0.45 else INK)
        best_per_k = {}
        for j, k in enumerate(KS):
            col = [(v, i) for i, v in enumerate(row[j] for row in grid) if v]
            if col:
                best_per_k[j] = min(col)[1]
        for j, i in best_per_k.items():
            ax.add_patch(plt.Rectangle((j, i), 0.96, 0.92, fill=False, edgecolor=INK, linewidth=1.2))
        ax.set_xlim(0, len(KS))
        ax.set_ylim(len(dus), 0)
        ax.set_xticks([j + 0.48 for j in range(len(KS))], [f"{k}{'*' if k > 16 else ''}" for k in KS], fontsize=7)
        ax.set_yticks([i + 0.46 for i in range(len(dus))], [f"({d},{u})" for d, u in dus], fontsize=7)
        ax.set_xlabel("k (subarrays per activation; * ideal flag)", fontsize=8, color=MUTED)
        ax.set_title(label, fontsize=9, color=INK)
        for s in ax.spines.values():
            s.set_visible(False)
        ax.tick_params(length=0, colors=MUTED)
    axes[0].set_ylabel("(d,u), ordered by d*u", fontsize=8, color=MUTED)
    fig.suptitle(f"{shape}: step latency / processor-only (simulated); framed = best (d,u) per k",
                 fontsize=9, color=INK)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    _save(fig, path)
    plt.close(fig)


def fig_scaling(rows, path):
    _setup()
    import matplotlib.pyplot as plt
    sel = sorted([r for r in rows if r.get("check") == "V1V4-batch"], key=lambda r: r["n_inst"])
    fig, ax = plt.subplots(figsize=(5, 3.4))
    x = [r["n_inst"] for r in sel]
    for (p, name), color in zip(PARTS[:4], COLORS):
        ax.plot(x, [r[f"latency.headline_ns.{p}"] / 1e3 for r in sel], marker="o", markersize=4, linewidth=2,
                color=color, label=name)
    _style(ax)
    ax.set_xscale("log", base=2)
    ax.set_yscale("log")
    ax.set_xlabel("instances per channel (llama3.1-8b, (4,8), k=1; 8 instances per row-set)", fontsize=8,
                  color=MUTED)
    ax.set_ylabel("time per step (us)", fontsize=8, color=MUTED)
    ax.axvline(128, color=MUTED, linewidth=0.8, linestyle=":")
    ax.text(128, ax.get_ylim()[1], " 16 row-sets = 16 Banks", fontsize=7, color=MUTED, va="top")
    ax.legend(fontsize=7, frameon=False)
    fig.tight_layout()
    _save(fig, path)
    plt.close(fig)


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--tables-only", action="store_true")
    args = p.parse_args(argv)
    e4 = [r for n in ("grid-e4m3-F1", "grid-e4m3-F4", "grid-e4m3-F16", "grid-e4m3-L8192") for r in load(n)]
    f1 = [r for r in e4 if r["load"] == "F1"]
    print("## Best k=1 vs processor-only (F1)\n" + t_baseline(f1))
    print("\n## Named O10 points (4,8), (8,4) at k=1 (F1)\n" + t_named(f1))
    for s in SHAPES:
        for load_ in ("F1", "F4", "F16", "L8192"):
            if any(r["shape"] == s and r["load"] == load_ for r in e4):
                print(f"\n## Best (d,u) per k: {s} {load_}\n" + t_per_k(e4, s, load_))
    print("\n## Energy, FLOPS/J, power (F1; best k=1 and best overall)\n" + t_energy(f1))
    print("\n## k energy scaling primary vs upper (F1)\n" + t_upper(f1))
    for load_ in ("F4", "F16"):
        print(f"\n## Energy, FLOPS/J, power ({load_})\n" + t_energy([r for r in e4 if r["load"] == load_]))
    l3 = load("grid-e4m3-l3ftz-F1") + load("grid-e4m3-l3ftz-F4")
    if l3:
        print("\n## Corrected FP8 (l3-ftz, optimized adder) vs L0 (F1)\n" + t_variant(f1, l3))
        print("\n## Corrected FP8 vs L0 (llama3.1-8b F4)\n" + t_variant(e4, l3, "F4"))
    sets = [("E4M3 L0", f1), ("INT8", load("grid-int8-F1")), ("E5M2 L0", load("grid-fp8-e5m2-F1")),
            ("E4M3 l3-ftz", load("grid-e4m3-l3ftz-F1"))]
    if all(s[1] for s in sets):
        print("\n## Formats (F1)\n" + t_formats(sets))
    legacy = load("calibration-legacy")
    if legacy:
        print("\n## Calibration effect (phase-5 assumed host model vs calibrated)\n" + t_calibration(e4, legacy))
        print("\n## k gain (phase-5 host model vs calibrated)\n" + t_kgain(e4, legacy))
    print("\n## Host terms at the best k=1 points (F1)\n" + t_host_terms(e4))
    sens = load("sensitivity")
    if sens:
        print("\n## Sensitivities (llama3.1-8b)\n" + t_sensitivity(sens))
    axis = load("rate-axis")
    g = load("gpt3-f16-axis")
    if g:
        print("\n## GPT-3 F16 across the host-rate axis (speedup vs processor-only)\n" + t_gpt3_axis(g, axis))
    be = load("breakeven")
    if be:
        print("\n## Break-even (nearest over all E4M3 grid cases)\n" + t_breakeven(be))
    for name in ("validate-scaling", "validate-refresh", "order-row", "grid-rate-scale", "grid-int8-F4"):
        rows = load(name)
        if rows:
            print(f"\n<!-- {name}: {len(rows)} rows -->")
    if not args.tables_only:
        FIG.mkdir(exist_ok=True)
        loads = (("F1", "16 instances/channel (W §9)"), ("F4", "64 instances (batch x4)"),
                 ("F16", "256 instances (batch x16)"))
        for s in SHAPES:
            have = tuple(x for x in loads if any(r["shape"] == s and r["load"] == x[0] for r in e4))
            if have:
                loads_s, loads = loads, have
                fig_headline(e4, s, loads, FIG / f"headline-{s}.svg",
                             f"{s} FP8 E4M3 (L0): best (d,u) per k, step-time decomposition")
                fig_heatmap(e4, s, loads, FIG / f"grid-{s}.svg")
                loads = loads_s
        v = load("validate-scaling")
        if v:
            fig_scaling(v, FIG / "v1-v4-scaling.svg")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
