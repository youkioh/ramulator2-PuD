"""Figures and report tables for the utilisation study (``data/utilisation-grid.csv``).

  python -m experiments.pud_peak_power.figures            # SVG + PNG into fig/
  python -m experiments.pud_peak_power.figures --tables   # markdown tables to stdout

Headline: Case A = tFAW not applied to PuD (``exempt``); Case B = tFAW applied,
one subarray-primitive = one ACTIVATE, a k-subarray primitive counts k, strict
(``strict-wk``: k > 4 not allowed). Sensitivity modes are labelled as such.
"""
import csv
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data" / "utilisation-grid.csv"
FIG = HERE / "fig"
BANKS = (1, 2, 4, 8, 16)
KS = (1, 2, 4, 8, 16, 32, 64)
INK, MUTED, GRID = "#191919", "#666666", "#e6e6e6"
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
RAMP = ["#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]  # one hue, light -> dark
LABEL = {
    "exempt": "A: tFAW not applied",
    "strict-wk": "B: tFAW applied (1 subarray-primitive = 1 ACT; k > 4 not allowed)",
    "split": "alt: k > 4 issued as serial groups of 4",
    "amort-wk": "alt: amortised big-page ACT (weight k)",
    "amort-wa": "alt: amortised, weight k^0.515 (page-size)",
    "amort-w1": "alt: weight 1 per primitive (MIMDRAM-like)",
    "strict-wa": "alt: strict, weight k^0.515",
    "strict-rrd-wk": "alt: B + tRRD between Banks",
    "token-array": "alt: sensing-event token (array rail)",
    "token-vpp": "alt: per-wordline token (VPP rail)",
    "sense": "alt: 1 unit at the sensing command (+tRRD)",
}
SHORT = {"exempt": "A (tFAW off)", "strict-wk": "B (tFAW on)", "split": "B-split", "amort-wk": "amortised k",
         "amort-wa": "amortised k^0.515", "amort-w1": "weight 1", "strict-wa": "strict k^0.515",
         "strict-rrd-wk": "B + tRRD", "token-array": "array token", "token-vpp": "wordline token",
         "sense": "sense count", "amort-rrd-w1": "weight 1 + tRRD", "split-rrd": "B-split + tRRD",
         "sense_k": "sense_k", "strict-w1": "strict weight 1", "amort-rrd-wk": "amortised k + tRRD",
         "amort-rrd-wa": "amortised k^a + tRRD", "strict-rrd-wa": "strict k^a + tRRD"}


def load(path=DATA):
    rows = list(csv.DictReader(open(path)))
    return {(r["workload"], r["mode"], int(r["banks"]), int(r["k"])): r for r in rows}


def val(d, wl, mode, b, k, col):
    r = d.get((wl, mode, b, k))
    if r is None or r["feasible"] != "True":
        return None
    if col == "underutil_throughput":  # 1 - productive (throughput-based) utilisation
        return 1 - float(r["utilisation_throughput"])
    return None if r[col] == "" else float(r[col])


# ---------------------------------------------------------------- figures

def _setup():
    import matplotlib
    matplotlib.use("Agg")
    matplotlib.rcParams.update({"svg.fonttype": "none", "svg.hashsalt": "pud-util", "font.family": "DejaVu Sans",
                                "axes.facecolor": "white", "figure.facecolor": "white"})


def _save(fig, stem):
    FIG.mkdir(exist_ok=True)
    path = FIG / f"{stem}.svg"
    fig.savefig(path, metadata={"Date": None})
    text = path.read_text()
    path.write_text("\n".join(line.rstrip() for line in text.splitlines()) + "\n")
    fig.savefig(FIG / f"{stem}.png", dpi=130, metadata={"Software": None})


def _style(ax):
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(MUTED)
    ax.tick_params(colors=MUTED, labelsize=8)
    ax.grid(True, color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)


def heatmap_panel(ax, d, wl, mode, col, fmt, vmax=1.0, log=False, title=None):
    import matplotlib.pyplot as plt
    from matplotlib.colors import LinearSegmentedColormap, LogNorm, Normalize
    cmap = LinearSegmentedColormap.from_list("ramp", RAMP)
    norm = LogNorm(1, vmax) if log else Normalize(0, vmax)
    for i, k in enumerate(KS):
        for j, b in enumerate(BANKS):
            v = val(d, wl, mode, b, k, col)
            if v is None:
                ax.add_patch(plt.Rectangle((j, i), 0.96, 0.92, facecolor="#f2f2f2", edgecolor="#b3b3b3",
                                           hatch="///", linewidth=0.0))
                ax.text(j + 0.48, i + 0.46, "not allowed\nunder tFAW", ha="center", va="center", fontsize=5.5,
                        color=INK, bbox=dict(boxstyle="round,pad=0.15", facecolor="white", edgecolor="none"))
                continue
            c = norm(max(v, 1) if log else v)
            ax.add_patch(plt.Rectangle((j, i), 0.96, 0.92, color=cmap(c)))
            ax.text(j + 0.48, i + 0.46, fmt(v), ha="center", va="center", fontsize=7,
                    color="white" if c > 0.5 else INK)
    ax.set_xlim(0, len(BANKS))
    ax.set_ylim(0, len(KS))
    ax.set_xticks([j + 0.48 for j in range(len(BANKS))], [str(b) for b in BANKS])
    ax.set_yticks([i + 0.46 for i in range(len(KS))], [str(k) for k in KS])
    ax.tick_params(length=0, colors=MUTED, labelsize=8)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.set_xlabel("Bank-level parallelism (active banks)", fontsize=8, color=MUTED)
    ax.set_title(title or LABEL.get(mode, mode), fontsize=8, color=INK, wrap=True)
    return cmap, norm


def _colorbar(fig, axes, cmap, norm, label):
    import matplotlib.cm as cm
    sm = cm.ScalarMappable(norm=norm, cmap=cmap)
    cb = fig.colorbar(sm, ax=axes, fraction=0.025, pad=0.02)
    cb.set_label(label, fontsize=8, color=MUTED)
    cb.ax.tick_params(labelsize=7, colors=MUTED)
    cb.outline.set_visible(False)


def heatmaps(d, wl):
    import matplotlib.pyplot as plt
    pct = lambda v: f"{100 * v:.0f}%"
    # (1) under-utilisation, with the attributable parts in a second row
    fig, axes = plt.subplots(2, 2, figsize=(10, 9.2))
    fig.subplots_adjust(hspace=0.38, top=0.9)
    panels = [("exempt", "underutilisation", "A: tFAW not applied\nunder-utilisation (total)"),
              ("strict-wk", "underutilisation", "B: tFAW applied (k counts k; k > 4 not allowed)\n"
                                                "under-utilisation (total)"),
              ("exempt", "underutil_bus", "A: part due to the command bus\n(1 command/CK; by differencing)"),
              ("strict-wk", "underutil_tfaw", "B: part due to tFAW only\n(B minus A, same cell)")]
    for ax, (mode, col, title) in zip(axes.flat, panels):
        cmap, norm = heatmap_panel(ax, d, wl, mode, col, pct, title=title)
    for ax in axes[:, 0]:
        ax.set_ylabel("Subarray-level parallelism (k)", fontsize=8, color=MUTED)
    _colorbar(fig, axes, cmap, norm, "under-utilisation = 1 - N_eff / (banks x k)")
    fig.suptitle(f"PuD compute under-utilisation, workload '{wl}' (DDR4-2400, one rank; tFAW = 26 CK)",
                 fontsize=10, color=INK)
    _save(fig, f"heatmap-underutil-{wl}")
    plt.close(fig)
    # (2) utilisation
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.6))
    for ax, mode in zip(axes, ("exempt", "strict-wk")):
        cmap, norm = heatmap_panel(ax, d, wl, mode, "utilisation", pct)
    axes[0].set_ylabel("Subarray-level parallelism (k)", fontsize=8, color=MUTED)
    _colorbar(fig, axes, cmap, norm, "utilisation = N_eff / (banks x k)")
    fig.suptitle(f"PuD compute utilisation, workload '{wl}'", fontsize=10, color=INK)
    _save(fig, f"heatmap-util-{wl}")
    plt.close(fig)
    # (3) N_eff
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.6))
    for ax, mode in zip(axes, ("exempt", "strict-wk")):
        cmap, norm = heatmap_panel(ax, d, wl, mode, "n_eff_time", lambda v: f"{v:.1f}" if v < 100 else f"{v:.0f}",
                                   vmax=1024, log=True)
    axes[0].set_ylabel("Subarray-level parallelism (k)", fontsize=8, color=MUTED)
    _colorbar(fig, axes, cmap, norm, "N_eff (average concurrently active subarrays, log)")
    fig.suptitle(f"Effective parallelism N_eff, workload '{wl}'", fontsize=10, color=INK)
    _save(fig, f"heatmap-neff-{wl}")
    plt.close(fig)


def sensitivity_heatmaps(d, wl):
    import matplotlib.pyplot as plt
    pct = lambda v: f"{100 * v:.0f}%"
    modes = ["split", "amort-wk", "amort-w1", "amort-wa", "token-array", "token-vpp"]
    fig, axes = plt.subplots(2, 3, figsize=(14, 9.2))
    fig.subplots_adjust(hspace=0.38, top=0.9)
    for ax, mode in zip(axes.flat, modes):
        cmap, norm = heatmap_panel(ax, d, wl, mode, "underutil_throughput", pct)
    for ax in axes[:, 0]:
        ax.set_ylabel("Subarray-level parallelism (k)", fontsize=8, color=MUTED)
    _colorbar(fig, axes, cmap, norm, "under-utilisation, throughput-based = 1 - N_eff' / (banks x k)")
    fig.suptitle(f"Sensitivity: alternative accountings (not the headline), workload '{wl}'", fontsize=10, color=INK)
    _save(fig, f"heatmap-underutil-sensitivity-{wl}")
    plt.close(fig)


LINE_MODES = ["exempt", "strict-wk", "split", "amort-wk", "amort-w1", "amort-wa"]


def lines(d, wl):
    import matplotlib.pyplot as plt
    for col, stem, ylabel, ideal in (("n_eff_time", "neff", "N_eff (concurrently active subarrays)", True),
                                     ("utilisation", "util", "utilisation N_eff / provisioned", False)):
        fig, axes = plt.subplots(1, 2, figsize=(10, 4))
        for ax, axis in zip(axes, ("BLP", "SALP")):
            xs = BANKS if axis == "BLP" else KS
            pt = (lambda x: (x, 1)) if axis == "BLP" else (lambda x: (1, x))
            if ideal:
                ax.plot(xs, xs, color=MUTED, linewidth=1, linestyle=":", label="ideal y = x")
            for mode, color in zip(LINE_MODES, SERIES):
                ys = [val(d, wl, mode, *pt(x), col) for x in xs]
                pts = [(x, y) for x, y in zip(xs, ys) if y is not None]
                ax.plot([p[0] for p in pts], [p[1] for p in pts], color=color, linewidth=2 if mode in
                        ("exempt", "strict-wk") else 1.2, linestyle="-" if mode in ("exempt", "strict-wk") else "--",
                        marker="o", markersize=4, label=SHORT[mode])
            ax.set_xscale("log", base=2)
            if ideal:
                ax.set_yscale("log", base=2)
            ax.set_xticks(xs, [str(x) for x in xs])
            _style(ax)
            ax.set_xlabel("Bank-level parallelism (active banks), k = 1" if axis == "BLP"
                          else "Subarray-level parallelism (k), 1 bank", fontsize=8, color=MUTED)
            ax.set_title(f"{axis} axis", fontsize=9, color=INK)
        axes[0].set_ylabel(ylabel, fontsize=8, color=MUTED)
        axes[1].legend(fontsize=7, frameon=False, loc="upper left" if ideal else "lower left")
        fig.suptitle(f"{ylabel}, workload '{wl}'", fontsize=10, color=INK)
        fig.tight_layout()
        _save(fig, f"{stem}-vs-degree-{wl}")
        plt.close(fig)


def waterfall(d, wl, points=((16, 1), (16, 4), (4, 4))):
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(1, len(points), figsize=(4 * len(points), 3.8))
    for ax, (b, k) in zip(axes, points):
        prov = b * k
        a = val(d, wl, "exempt", b, k, "n_eff_time")
        bb = val(d, wl, "strict-wk", b, k, "n_eff_time")
        nowork = val(d, wl, "exempt", b, k, "underutil_nowork") * prov
        steps = [("provisioned\nbanks x k", prov), ("A: after\ncommand bus", a), ("B: after\ntFAW", bb)]
        for i, (name, v) in enumerate(steps):
            ax.bar(i, v, 0.6, color=SERIES[0] if i == 0 else (SERIES[1] if i == 1 else SERIES[2]))
            ax.text(i, v, f"{v:.1f}", ha="center", va="bottom", fontsize=8, color=INK)
        ax.set_xticks(range(3), [s[0] for s in steps], fontsize=7)
        _style(ax)
        ax.set_title(f"{b} banks x k = {k}  (no-work tail {nowork:.2f})", fontsize=8, color=INK)
    axes[0].set_ylabel("concurrently active subarrays", fontsize=8, color=MUTED)
    fig.suptitle(f"Waterfall: provisioned -> command bus -> tFAW, workload '{wl}'", fontsize=10, color=INK)
    fig.tight_layout()
    _save(fig, f"waterfall-{wl}")
    plt.close(fig)


def peaks(d, wl):
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(1, 2, figsize=(10, 4))
    for ax, axis in zip(axes, ("BLP", "SALP")):
        xs = BANKS if axis == "BLP" else KS
        pt = (lambda x: (x, 1)) if axis == "BLP" else (lambda x: (1, x))
        for (mode, col, ls, name), color in zip(
                (("exempt", "peak_tFAW_total_upper_mw", "-", "A, linear k-energy (reference)"),
                 ("exempt", "peak_tFAW_total_mw", "--", "A, primary k-energy"),
                 ("strict-wk", "peak_tFAW_total_upper_mw", "-", "B, linear k-energy (reference)"),
                 ("strict-wk", "peak_tFAW_total_mw", "--", "B, primary k-energy")),
                (SERIES[0], SERIES[0], SERIES[1], SERIES[1])):
            pts = [(x, val(d, wl, mode, *pt(x), col)) for x in xs]
            pts = [(x, y / 1000) for x, y in pts if y is not None]
            ax.plot([p[0] for p in pts], [p[1] for p in pts], color=color, linestyle=ls, marker="o", markersize=4,
                    linewidth=1.6, label=name)
        ax.set_xscale("log", base=2)
        ax.set_xticks(xs, [str(x) for x in xs])
        _style(ax)
        ax.set_xlabel("active banks (k = 1)" if axis == "BLP" else "k (1 bank)", fontsize=8, color=MUTED)
        ax.set_title(f"{axis}: PuD-phase peak, tFAW window (total, per DIMM)", fontsize=8, color=INK)
    axes[0].set_ylabel("peak power (W)", fontsize=8, color=MUTED)
    axes[1].legend(fontsize=7, frameon=False)
    fig.tight_layout()
    _save(fig, f"peak-vs-degree-{wl}")
    plt.close(fig)


# ---------------------------------------------------------------- tables

def matrix(d, wl, mode, col, fmt):
    head = "| k \\ banks | " + " | ".join(str(b) for b in BANKS) + " |"
    out = [head, "|" + " ---: |" * (len(BANKS) + 1)]
    for k in KS:
        cells = []
        for b in BANKS:
            v = val(d, wl, mode, b, k, col)
            cells.append("n/a" if v is None else fmt(v))
        out.append(f"| {k} | " + " | ".join(cells) + " |")
    return "\n".join(out)


def matrix2(d, wl, mode):
    head = "| k \\ banks | " + " | ".join(str(b) for b in BANKS) + " |"
    out = [head, "|" + " ---: |" * (len(BANKS) + 1)]
    for k in KS:
        cells = []
        for b in BANKS:
            t = val(d, wl, mode, b, k, "underutilisation")
            p = val(d, wl, mode, b, k, "underutil_throughput")
            cells.append("n/a" if t is None else (f"{100 * t:.0f}%" if abs(t - p) < 0.01 else
                                                  f"{100 * t:.0f}% ({100 * p:.0f}%)"))
        out.append(f"| {k} | " + " | ".join(cells) + " |")
    return "\n".join(out)


def tables(d, wl="score"):
    pct = lambda v: f"{100 * v:.0f}%"
    out = []
    for mode in ("exempt", "strict-wk", "split", "amort-wk", "amort-w1", "amort-wa", "strict-wa", "token-array",
                 "token-vpp", "sense", "strict-rrd-wk"):
        out.append(f"\n{wl} / {mode} ({LABEL.get(mode, mode)}): under-utilisation, time-based (throughput-based)\n")
        out.append(matrix2(d, wl, mode))
    out.append(f"\n{wl} / strict-wk: tFAW-attributable under-utilisation\n")
    out.append(matrix(d, wl, "strict-wk", "underutil_tfaw", pct))
    out.append(f"\n{wl} / exempt: bus-attributable under-utilisation\n")
    out.append(matrix(d, wl, "exempt", "underutil_bus", pct))
    for mode in ("exempt", "strict-wk"):
        out.append(f"\n{wl} / {mode}: N_eff\n")
        out.append(matrix(d, wl, mode, "n_eff_time", lambda v: f"{v:.2f}"))
    return "\n".join(out)


def main(argv):
    d = load()
    if "--tables" in argv:
        for wl in ("score", "fp8add", "rowcopy"):
            print(tables(d, wl))
        return
    _setup()
    for wl in ("score", "fp8add", "rowcopy"):
        heatmaps(d, wl)
    sensitivity_heatmaps(d, "score")
    lines(d, "score")
    waterfall(d, "score")
    peaks(d, "score")


if __name__ == "__main__":
    main(sys.argv[1:])
