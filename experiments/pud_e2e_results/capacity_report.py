"""Capacity tables and capacity-derived-batch results of the e2e report (§11).

  python -m experiments.pud_e2e_results.capacity_report

Writes ``data/capacity.csv`` (W §10a capacity model, every shape x (d,u) x
geometry/policy) and prints the Markdown tables of report §11 from it and from
``data/cap-e4m3-r512.csv``, ``data/cap-proc.csv`` and ``data/cap-sens.csv``.
Report: docs/pud/references/investigations/2026-11-20-e2e-attention-energy-results.md
"""
import csv
from pathlib import Path

from tools.pud_du_generator import capacity as C
from tools.pud_du_generator.layout import LayoutError

from .report import COLORS, DATA, FIG, INK, MUTED, _save, _setup, _style, load, table, us

SHAPES = ("gpt3-6.7b", "llama3.1-8b")  # llama3.1-70b excluded (user, 2026-11-25)
POW2 = (1, 2, 4, 8, 16, 32, 64, 128)
FMT = "fp8-e4m3"
# Geometry / packing variants of the capacity table: (label, capacity() keyword arguments).
VARIANTS = (
    ("r512-split-shared", dict(rows_per_subarray=512, split=True)),                 # default (W §10a)
    ("r512-combined-shared", dict(rows_per_subarray=512, split=False)),
    ("r1024-combined-shared", dict(rows_per_subarray=1024, split=False)),
    ("r1024-column", dict(rows_per_subarray=1024, split=False, policy="column")),  # as implemented
    ("r512-split-private", dict(rows_per_subarray=512, split=True, policy="private-io")),
    ("4Gb-r512-split-shared", dict(rows_per_subarray=512, split=True, rows_per_bank=32768)),
)
PUBLISHED = {"gpt3-6.7b": (4, 16, 64), "llama3.1-8b": (16, 64, 256)}


def capacity_rows():
    rows = []
    for shape in SHAPES:
        weights = C.weight_reserved_fraction(shape)
        for d in POW2:
            for u in POW2:
                for label, kw in VARIANTS:
                    try:
                        rec = C.capacity(shape, FMT, (d, u), **kw)
                    except LayoutError:
                        continue
                    b = rec["breakdown_at_B_max"]
                    row = dict(shape=shape, variant=label, d=d, u=u, rows_per_subarray=rec["rows_per_subarray"],
                               split=rec["split"], policy=rec["policy"], layers=rec["layers"],
                               column_rows=rec["rows_used"], kind_rows=max(map(sum, zip(rec["shared_rows"],
                                                                                         rec["band_rows"]))),
                               row_budget_ok=rec["row_budget_ok"], bands_per_subarray=rec["bands_per_subarray"],
                               n_inst_max=rec["n_inst_max"], B_max=rec["B_max"],
                               instance_layers_per_dimm=rec["instance_layers_per_dimm_max"],
                               layout_efficiency=rec["layout_efficiency"],
                               **{f"cells.{k}": b[k] for k in ("payload", "replicas", "partial_sums", "workspace",
                                                               "unusable", "free")})
                    if label == "r512-split-shared":
                        row["B_max_weights_reserved"] = (
                            C.capacity(shape, FMT, (d, u), reserved_fraction=weights)["B_max"] if weights < 1 else 0)
                    rows.append({k: float(f"{v:.6g}") if isinstance(v, float) else v for k, v in row.items()})
        proc = C.processor_capacity(shape)
        rows.append(dict(shape=shape, variant="processor-only", n_inst_max=proc["n_inst_max"], B_max=proc["B_max"],
                         layout_efficiency=float(f"{proc['layout_efficiency']:.6g}"),
                         B_max_weights_reserved=(C.processor_capacity(shape, reserved_fraction=weights)["B_max"]
                                                 if weights < 1 else 0)))
        rows.append(dict(shape=shape, variant="processor-only-4Gb",
                         B_max=C.processor_capacity(shape, rows_per_bank=32768)["B_max"]))
    return rows


def write_capacity_csv():
    rows = capacity_rows()
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with open(DATA / "capacity.csv", "w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return load("capacity")


def _cap(rows, shape, variant, d, u):
    for r in rows:
        if (r["shape"], r["variant"], r.get("d"), r.get("u")) == (shape, variant, d, u):
            return r
    return None


def t_capacity(rows, shape):
    """Per (d,u): rows per kind, bands, B_max for each geometry, efficiency and cell breakdown (r512 default)."""
    out = []
    for r in rows:
        if r["shape"] != shape or r["variant"] != "r512-split-shared" or not r["row_budget_ok"]:
            continue
        d, u = r["d"], r["u"]
        alt = {v: (_cap(rows, shape, v, d, u) or {}).get("B_max", 0) for v, _ in VARIANTS[1:]}
        out.append([f"({d},{u})", r["kind_rows"], r["bands_per_subarray"], r["n_inst_max"], r["B_max"],
                    f"{r['layout_efficiency']:.3f}",
                    " / ".join(f"{r[f'cells.{k}']:.3f}" for k in ("replicas", "partial_sums", "workspace",
                                                                  "unusable")),
                    alt["r512-combined-shared"], alt["r1024-combined-shared"],
                    alt["r1024-column"], alt["r512-split-private"], alt["4Gb-r512-split-shared"]])
    proc = next(r for r in rows if r["shape"] == shape and r["variant"] == "processor-only")
    proc4 = next(r for r in rows if r["shape"] == shape and r["variant"] == "processor-only-4Gb")
    out.append(["processor-only (horizontal)", "-", "-", proc["n_inst_max"], proc["B_max"],
                f"{proc['layout_efficiency']:.3f}", "0 / 0 / 0 / 0",
                "-", "-", "-", "-", proc4["B_max"]])
    return table(["(d,u)", "rows/kind (512)", "bands/subarray", "n_inst/channel", "B_max (8 ch)",
                  "K/V payload share", "replicas / PS / workspace / unusable", "512 combined", "1024 combined (shared-io)", "1024 as implemented (column)",
                  "512 private-io", "4Gb x8 (512 x 64)"], out)


def t_capacity_compact(rows):
    """gpt3-6.7b B_max per (d,u) (r512 default) beside the layout as implemented."""
    out = []
    for r in rows:
        if r["shape"] != "gpt3-6.7b" or r["variant"] != "r512-split-shared" or not r["row_budget_ok"]:
            continue
        d, u = r["d"], r["u"]
        out.append([f"({d},{u})", r["n_inst_max"], r["B_max"], f"{r['layout_efficiency']:.3f}",
                    _cap(rows, "gpt3-6.7b", "r1024-column", d, u)["B_max"]])
    p = next(r for r in rows if r["shape"] == "gpt3-6.7b" and r["variant"] == "processor-only")
    out.append(["processor-only", p["n_inst_max"], p["B_max"], f"{p['layout_efficiency']:.3f}", "-"])
    return table(["(d,u)", "n_inst/channel", "B_max (8 ch)", "K/V payload share", "as implemented (1024, column)"],
                 out)


def t_published(rows):
    """Feasibility of the published fixed-batch points under each geometry (all layers resident)."""
    out = []
    for shape, loads in PUBLISHED.items():
        for load_, B in zip(("F1", "F4", "F16"), loads):
            cells = [shape, load_, B]
            for variant in ("r512-split-shared", "r1024-column", "r1024-combined-shared"):
                ok = sorted((r["d"] * r["u"], r["d"], r["u"]) for r in rows
                            if r["shape"] == shape and r["variant"] == variant and r["row_budget_ok"]
                            and r["B_max"] >= B)
                total = sum(1 for r in rows if r["shape"] == shape and r["variant"] == variant and r["row_budget_ok"])
                if not ok:
                    cells.append(f"none of {total}")
                elif len(ok) == total:
                    cells.append(f"all {total}")
                else:
                    cells.append(f"{len(ok)} of {total} (d*u >= {ok[0][0]})")
            out.append(cells)
    return table(["shape", "load", "B", "r512 split shared-io (default)", "1024 as implemented (column)",
                  "1024 shared-io"], out)


# ---- capacity-derived results ---------------------------------------------------------
def _tok(r):
    return r["throughput.tokens_per_s"]


def best_by(rows, key=_tok, **match):
    cands = [r for r in rows if all(r.get(k) == v for k, v in match.items())]
    return max(cands, key=key) if cands else None


def _parts(r):
    return [us(r[f"latency.headline_ns.{p}"]) for p in ("pud", "readback", "host_accumulation", "write",
                                                          "host_other")]


def t_cap_per_k(cap, proc, shape):
    out, base1 = [], best_by(cap, shape=shape, k=1)
    for k in (1, 2, 4, 8, 16):
        r = best_by(cap, shape=shape, k=k)
        if r is None:
            continue
        p = proc.get((shape, r["B"]))
        out.append([r["variant"], f"({r['d_s']},{r['u_s']})", r["B"], r["n_inst"], r["sequential_row_sets_per_bank"],
                    us(r["latency.ns"]), *_parts(r), f"{_tok(r):,.0f}", f"{_tok(r) / _tok(base1):.2f}x",
                    us(p["latency.ns"]), f"{p['throughput.tokens_per_s']:,.0f}",
                    f"{r['comparison.speedup_vs_simulated']:.3f}",
                    f"{r['flops_per_j.layer_with_host'] / 1e9:.2f}", f"{p['flops_per_j.layer_with_host'] / 1e9:.2f}",
                    f"{r['power.peak.tFAW.dimm_total_mw'] / 1e3:.2f}"])
    return table(["k", "best (d,u) by tokens/s", "B", "n_inst", "row-sets/Bank", "step us", "PuD", "readback",
                  "host acc", "writes", "other host", "tokens/s (layer)", "vs best k=1", "proc step us (same B)",
                  "proc tokens/s (same B)", "PuD/proc speed", "PuD layer+host GFLOPS/J", "proc GFLOPS/J",
                  "DIMM peak tFAW W"], out)


def t_cap_du(cap, proc, shape):
    """Every (d,u) at its own capacity-derived batch, best k: the capacity vs per-step time trade-off."""
    out = []
    dus = sorted({(r["d_s"], r["u_s"]) for r in cap if r["shape"] == shape}, key=lambda x: (x[0] * x[1], x))
    for d, u in dus:
        r1 = best_by(cap, shape=shape, d_s=d, u_s=u, k=1)
        r = best_by(cap, shape=shape, d_s=d, u_s=u)
        p = proc[(shape, r["B"])]
        out.append([f"({d},{u})", r["B"], us(r1["latency.ns"]), f"{_tok(r1):,.0f}", r["k"], us(r["latency.ns"]),
                    f"{_tok(r):,.0f}", f"{_tok(r) / _tok(r1):.2f}x", f"{r['comparison.speedup_vs_simulated']:.3f}",
                    f"{r['flops_per_j.layer_with_host'] / 1e9:.2f}", f"{p['flops_per_j.layer_with_host'] / 1e9:.2f}"])
    return table(["(d,u)", "B = B_max", "k=1 step us", "k=1 tokens/s", "best k", "step us", "tokens/s",
                  "k gain", "PuD/proc speed (same B)", "PuD GFLOPS/J", "proc GFLOPS/J"], out)


def t_own_capacity(cap, proc):
    out = []
    for shape in sorted({r["shape"] for r in cap}, key=SHAPES.index):
        own = next(p for p in proc.values() if p["shape"] == shape and p["own_capacity"])
        for k in (1, 16):
            r = best_by(cap, shape=shape, k=k)
            out.append([shape, f"k={k} ({r['d_s']},{r['u_s']})", r["B"], us(r["latency.ns"]), f"{_tok(r):,.0f}",
                        f"{r['flops_per_j.layer_with_host'] / 1e9:.2f}", own["B"], us(own["latency.ns"]),
                        f"{own['throughput.tokens_per_s']:,.0f}", f"{own['flops_per_j.layer_with_host'] / 1e9:.2f}",
                        f"{_tok(r) / own['throughput.tokens_per_s']:.3f}"])
    return table(["shape", "PuD best", "PuD B", "PuD step us", "PuD tokens/s", "PuD GFLOPS/J", "proc own B_max",
                  "proc step us", "proc tokens/s", "proc GFLOPS/J", "PuD/proc throughput"], out)


def fig_capacity(cap, proc, path):
    """Per (d,u) at its own B_max: tokens/s at k = 1 and the best k, beside processor-only at that B."""
    _setup()
    import matplotlib.pyplot as plt
    shapes = sorted({r["shape"] for r in cap}, key=SHAPES.index)
    fig, axes = plt.subplots(len(shapes), 1, figsize=(9.5, 3.0 * len(shapes)))
    for ax, shape in zip(axes, shapes):
        dus = sorted({(r["d_s"], r["u_s"]) for r in cap if r["shape"] == shape}, key=lambda x: (x[0] * x[1], x))
        x = range(len(dus))
        k1 = [_tok(best_by(cap, shape=shape, d_s=d, u_s=u, k=1)) / 1e3 for d, u in dus]
        bk = [_tok(best_by(cap, shape=shape, d_s=d, u_s=u)) / 1e3 for d, u in dus]
        pr = [proc[(shape, best_by(cap, shape=shape, d_s=d, u_s=u)["B"])]["throughput.tokens_per_s"] / 1e3
              for d, u in dus]
        w = 0.27
        ax.bar([i - w for i in x], k1, w, color=COLORS[1], label="PuD k=1")
        ax.bar(list(x), bk, w, color=COLORS[0], label="PuD best k <= 16")
        ax.bar([i + w for i in x], pr, w, color=MUTED, label="processor-only, same B")
        own = next(p for p in proc.values() if p["shape"] == shape and p["own_capacity"])
        ax.axhline(own["throughput.tokens_per_s"] / 1e3, color=INK, linewidth=0.8, linestyle="--",
                   label=f"processor-only at its own B_max = {own['B']}")
        labels = [f"({d},{u})\nB={best_by(cap, shape=shape, d_s=d, u_s=u)['B']}" for d, u in dus]
        _style(ax)
        ax.set_xticks(list(x), labels, fontsize=6.5)
        ax.set_ylabel("layer tokens/s (x1000)", fontsize=8, color=MUTED)
        ax.set_title(f"{shape}: every (d,u) at its capacity-derived batch (r512, all layers resident)",
                     fontsize=9, color=INK)
        ax.set_ylim(0, max(bk + pr) * 1.12)
        ax.legend(fontsize=7, frameon=False, ncol=4, loc="lower center", bbox_to_anchor=(0.5, -0.42))
    fig.tight_layout()
    _save(fig, path)
    plt.close(fig)


def _sens(sens, r, tag):
    return next((x for x in sens if (x["shape"], x["d_s"], x["u_s"], x["k"]) == (r["shape"], r["d_s"], r["u_s"], r["k"])
                 and x["sensitivity"] == tag), None)


def _rules(r, sens):
    """(PuD, proc) step ns and FLOPS/J (layer+host, layer) under sum/sum, max/max and PuD sum vs proc max."""
    m = _sens(sens, r, "host_overlap=max")
    if m is None:
        return None
    out = {}
    for name, pud, base in (("sum/sum", r, r), ("max/max", m, m), ("PuD sum / proc max", r, m)):
        out[name] = dict(pud_ns=pud["latency.ns"], proc_ns=base["baseline.latency.ns"],
                         speed=base["baseline.latency.ns"] / pud["latency.ns"],
                         pud_fj_host=pud["flops_per_j.layer_with_host"],
                         proc_fj_host=base["baseline.flops_per_j.layer_with_host"],
                         pud_fj=pud["flops_per_j.layer"], proc_fj=base["baseline.flops_per_j.layer"])
    return out


def t_rules(cap, sens):
    """M1/M5 headline: the best sum point of each k under both composition rules and the asymmetric pairing."""
    out = []
    for shape in SHAPES:
        for k in (1, 4, 8, 16):
            r = best_by(cap, shape=shape, k=k)
            rules = _rules(r, sens) if r else None
            if not rules:
                continue
            td = {rule: _sens(sens, r, tag) for rule, tag in (("sum", "transfer_dispatch=on"),
                                                                ("max", "transfer_dispatch=on,host_overlap=max"))}
            cells = [shape, k, f"({r['d_s']},{r['u_s']})", r["B"]]
            for name in ("sum/sum", "max/max", "PuD sum / proc max"):
                x = rules[name]
                cells.append(f"{us(x['proc_ns'])} / {us(x['pud_ns'])} = **{x['speed']:.3f}**")
            for rule in ("sum", "max"):
                t = td[rule]
                cells.append(f"{t['comparison.speedup_vs_simulated']:.3f}" if t else "-")
            out.append(cells)
    return table(["shape", "k", "best (d,u) (sum)", "B", "sum/sum: proc us / PuD us = speed",
                  "max/max", "PuD sum vs proc max", "transfer dispatch on, sum/sum", "..., max/max"], out)


def t_rules_energy(cap, sens):
    """Layer FLOPS/J per channel with and without the modeled host energy under each composition pairing."""
    out = []
    for shape in SHAPES:
        for k in (1, 4, 8, 16):
            r = best_by(cap, shape=shape, k=k)
            rules = _rules(r, sens) if r else None
            if not rules:
                continue
            cells = [shape, k, f"({r['d_s']},{r['u_s']})"]
            for name in ("sum/sum", "max/max", "PuD sum / proc max"):
                x = rules[name]
                cells.append(f"{x['pud_fj_host'] / 1e9:.2f} / {x['proc_fj_host'] / 1e9:.2f} "
                             f"({x['pud_fj_host'] / x['proc_fj_host']:.2f}x)")
            for name in ("sum/sum", "max/max", "PuD sum / proc max"):
                x = rules[name]
                cells.append(f"{x['pud_fj'] / 1e9:.1f} / {x['proc_fj'] / 1e9:.1f} ({x['pud_fj'] / x['proc_fj']:.2f}x)")
            out.append(cells)
    return table(["shape", "k", "(d,u)", "layer+host GFLOPS/J PuD / proc: sum/sum", "max/max", "PuD sum vs proc max",
                  "DRAM-only (layer, no host) GFLOPS/J: sum/sum", "max/max", "PuD sum vs proc max"], out)


def t_energy_split(cap):
    """Per-channel energy per step at the best points: DRAM (incl. analytical weight traffic) vs modeled host."""
    out = []
    for shape in SHAPES:
        for k in (1, 16):
            r = best_by(cap, shape=shape, k=k)
            dram = r["energy_nj.dram_total"] + r["energy_nj.host_traffic_dram_analytical"]
            out.append([shape, k, f"({r['d_s']},{r['u_s']})", f"{dram / 1e6:.1f}", f"{r['energy_nj.host'] / 1e6:.1f}",
                        f"{r['baseline.energy_nj.dram_total'] / 1e6:.1f}", f"{r['baseline.energy_nj.host'] / 1e6:.1f}"])
    return table(["shape", "k", "(d,u)", "PuD DRAM mJ (layer)", "PuD host mJ", "proc DRAM mJ (core)", "proc host mJ"],
                 out)


def fig_rate_axis(axis, path):
    """PuD/processor-only speed (same batch, best (d,u)) along the host-rate axis, the calibrated point marked."""
    _setup()
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(1, len(SHAPES), figsize=(10, 3.6), sharey=False)
    for ax, shape in zip(axes, SHAPES):
        for i, k in enumerate((1, 4, 8, 16)):
            for rule, style in (("sum", "-"), ("max", "--")):
                pts = sorted((float(r["host_rate_scale"]), r["speedup"]) for r in axis
                             if r["shape"] == shape and r["rule"] == rule and r["k"] == k
                             and str(r["host_rate_scale"]) != "inf")
                if pts:
                    ax.plot([p[0] for p in pts], [p[1] for p in pts], style, color=COLORS[i], linewidth=2,
                            marker="o", markersize=4, label=f"k={k} {rule}")
        ax.axvline(1.0, color=INK, linewidth=0.8, linestyle=":")
        ax.annotate("calibrated\n(measured)", (1.0, ax.get_ylim()[1]), fontsize=7, color=MUTED, ha="left",
                    va="top", xytext=(3, -2), textcoords="offset points")
        ax.axhline(1.0, color=MUTED, linewidth=0.8)
        ax.set_xscale("log", base=2)
        _style(ax)
        ax.set_xlabel("host compute rate (x calibrated EPYC 9335 rates)", fontsize=8, color=MUTED)
        ax.set_ylabel("PuD / processor-only speed (same B)", fontsize=8, color=MUTED)
        ax.set_title(f"{shape}, capacity-derived batch", fontsize=9, color=INK)
    axes[0].legend(fontsize=6.5, frameon=False, ncol=2)
    fig.suptitle("Host-rate axis (recomposed; solid = sum, dashed = max; calibrated host, hypothetical pairing "
                 "with simulated DDR4-2400)", fontsize=8.5, color=INK)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    _save(fig, path)
    plt.close(fig)


def t_rate_axis_cap(axis):
    """Best (d,u) by throughput and PuD/processor-only speed (same B) along the host-rate axis."""
    out = []
    for shape in SHAPES:
        for rule in ("sum", "max"):
            for scale in ("inf", 4, 2, 1, 0.5, 0.25, 0.125):
                cells = [shape, rule, "compute 0" if scale == "inf" else f"{scale}x"]
                for k in (1, 4, 8, 16):
                    r = next((r for r in axis if r["shape"] == shape and r["rule"] == rule and r["k"] == k
                              and str(r["host_rate_scale"]) == str(scale)), None)
                    cells.append(f"{r['speedup']:.3f} {r['du']}" if r else "-")
                out.append(cells)
    return table(["shape", "rule", "host rate", "k=1", "k=4", "k=8", "k=16"], out)


def t_sens_cap(sens, cap):
    """Sensitivities at the best capacity-batch points: step change and speedup vs processor-only."""
    out = []
    ref = {(r["shape"], r["d_s"], r["u_s"], r["k"]): r for r in cap}
    pts = sorted({(r["shape"], r["d_s"], r["u_s"], r["k"]) for r in sens}, key=lambda x: (SHAPES.index(x[0]), x[3]))
    tags = list(dict.fromkeys(r["sensitivity"] for r in sens))
    for tag in tags:
        cells = [tag]
        for p in pts:
            r = next((r for r in sens if (r["shape"], r["d_s"], r["u_s"], r["k"]) == p and r["sensitivity"] == tag),
                     None)
            d = ref[p]
            cells.append(f"{r['latency.ns'] / d['latency.ns'] - 1:+.1%} / {r['comparison.speedup_vs_simulated']:.3f}"
                         if r else "-")
        out.append(cells)
    out.insert(0, ["default"] + [f"{us(ref[p]['latency.ns'])} us / {ref[p]['comparison.speedup_vs_simulated']:.3f}"
                                 for p in pts])
    short = {"gpt3-6.7b": "gpt3", "llama3.1-8b": "8B"}
    return table(["parameter"] + [f"{short[p[0]]} ({p[1]},{p[2]}) k={p[3]}" for p in pts], out)


def t_formats_cap(fmts, cap):
    """Best (d,u) by throughput per (shape, format/variant, k) at its own capacity-derived batch."""
    out = []
    sets = [("E4M3 L0", [r for r in cap if r["d_s"] * r["u_s"] >= 4]),
            ("INT8", [r for r in fmts if r["format"] == "int8"]),
            ("E5M2 L0", [r for r in fmts if r["format"] == "fp8-e5m2"]),
            ("E4M3 l3-ftz", [r for r in fmts if r["arith_variant"] == "l3-ftz"])]
    for shape in SHAPES:
        for k in (1, 8):
            cells = [shape, k]
            for _, rows in sets:
                r = best_by(rows, shape=shape, k=k)
                cells.append(f"({r['d_s']},{r['u_s']}) B={r['B']} {_tok(r):,.0f} / {r['comparison.speedup_vs_simulated']:.3f}"
                             if r else "-")
            out.append(cells)
    return table(["shape", "k"] + [f"{n}: best (d,u), B, tokens/s / speed vs proc" for n, _ in sets], out)


def main():
    rows = write_capacity_csv()
    for shape in SHAPES:
        print(f"\n## Capacity, {shape} (E4M3 L0, all layers resident)\n" + t_capacity(rows, shape))
    print("\n## Capacity, gpt3-6.7b (compact)\n" + t_capacity_compact(rows))
    print("\n## Published fixed-batch points under capacity\n" + t_published(rows))
    if not (DATA / "cap-e4m3-r512.csv").exists():
        return 0
    cap = [r for r in load("cap-e4m3-r512")]
    for r in cap:
        r["shape"] = C.base_shape(r["shape"])
    proc = {}
    if (DATA / "cap-proc.csv").exists():
        for p in load("cap-proc"):
            p["shape"] = C.base_shape(p["shape"])
            proc[(p["shape"], p["B"])] = p
    for shape in sorted({r["shape"] for r in cap}, key=SHAPES.index):
        print(f"\n## Capacity-derived batch, best (d,u) per k, {shape}\n" + t_cap_per_k(cap, proc, shape))
        print(f"\n## Capacity-derived batch, every (d,u), {shape}\n" + t_cap_du(cap, proc, shape))
    print("\n## Each system at its own capacity\n" + t_own_capacity(cap, proc))
    axis = load("rate-axis-cap")
    if axis:
        print("\n## Host-rate axis at the capacity-derived batch (recomposed)\n" + t_rate_axis_cap(axis))
    be = load("breakeven-cap")
    if be:
        from .report import t_breakeven
        print("\n## Break-even at the capacity-derived batch (nearest over gpt3/8b, k <= 16)\n" + t_breakeven(be))
    sens = load("cap-sens-r512")
    if sens:
        for r in sens:
            r["shape"] = C.base_shape(r["shape"])
        print("\n## Composition rules at the best points (headline)\n" + t_rules(cap, sens))
        print("\n## FLOPS/J with and without host under each pairing\n" + t_rules_energy(cap, sens))
        print("\n## Energy split per channel and step\n" + t_energy_split(cap))
        print("\n## Sensitivities at the capacity-derived batch\n" + t_sens_cap(sens, cap))
    fmts = load("cap-formats-r512")
    if fmts:
        print("\n## Formats and corrected FP8 at the capacity-derived batch\n" + t_formats_cap(fmts, cap))
    FIG.mkdir(exist_ok=True)
    fig_capacity(cap, proc, FIG / "capacity-throughput.svg")
    if axis:
        fig_rate_axis(axis, FIG / "capacity-rate-axis.svg")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
