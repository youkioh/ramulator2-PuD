"""Statistics and tables of the host-kernel measurement (R7 pre-specified).

    python3 experiments/host_kernels/analyze.py experiments/host_kernels/data

Reads samples.csv[.xz] and launches.csv; only launches with accepted=1 enter
the statistics (all samples stay in the raw file). Per (unit, config): the
median over the timed repetitions of each launch, then the median of those
per-launch medians (the reported statistic), a percentile bootstrap 95% CI of
it over launches (10,000 resamples, seed 1), the p95 / max / min of all timed
samples, and the frequency (median over timed repetitions of the per-rep
median over threads; p5 over repetitions of the per-rep minimum over threads).
Writes summary.csv and tables.md.
"""
import csv
import io
import lzma
import os
import random
import statistics as st
import sys

C_SYS = 8
SHAPE_G = {"gpt3-6.7b": 1, "llama3.1-8b": 4, "llama3.1-70b": 8, "none": 1}
ASSUMED_ACC = 1024.0
L, D = 2048, 128


def open_samples(d):
    p = os.path.join(d, "samples.csv")
    if os.path.exists(p + ".xz"):
        return io.TextIOWrapper(lzma.open(p + ".xz"), encoding="ascii")
    return open(p)


def in_bytes(r):
    """Input bytes of one execution of the config (all instances)."""
    G, d, n = SHAPE_G[r["shape"]], int(r["d"]), int(r["ninst"])
    k = r["kernel"]
    if r["variant"] == "peak":
        return None
    if k in ("acc_score", "phase_softmax", "transpose_v2h"):
        return n * G * L * (D // d)
    if k == "acc_context":
        return n * G * D * (L // d)
    if k == "softmax":
        return n * G * L * 4
    if k.startswith("base") or k.startswith("naive"):
        return n * L * D
    if k == "readbw":
        return n * 16 * 2 ** 20
    return None


def boot_ci(meds, n=10000, seed=1):
    rng = random.Random(seed)
    k = len(meds)
    bs = sorted(st.median(rng.choices(meds, k=k)) for _ in range(n))
    return bs[int(0.025 * n)], bs[int(0.975 * n) - 1]


def pct(v, q):
    v = sorted(v)
    return v[min(len(v) - 1, max(0, int(round(q * (len(v) - 1)))))]


def main(d):
    acc = {}
    unit_of = {}
    for r in csv.DictReader(open(os.path.join(d, "launches.csv"))):
        acc[r["launch"]] = r["accepted"] == "1"
        unit_of[r["launch"]] = r["unit"]
    groups = {}
    meta = {}
    for r in csv.DictReader(open_samples(d)):
        if not acc.get(r["launch"]) or r["warm"] == "1":
            continue
        key = (unit_of[r["launch"]], r["id"])
        g = groups.setdefault(key, {})
        g.setdefault(r["launch"], []).append((float(r["ns"]), float(r["ghz_med"]), float(r["ghz_min"]),
                                              float(r["work"])))
        meta[key] = r
    rows = []
    for key, per in sorted(groups.items()):
        r = meta[key]
        meds = [st.median(x[0] for x in v) for v in per.values()]
        allns = [x[0] for v in per.values() for x in v]
        med = st.median(meds)
        lo, hi = boot_ci(meds)
        work = float(r["work"])
        rate, rate_lo, rate_hi = work / med, work / hi, work / lo
        works = {x[3] for v in per.values() for x in v}
        if len(works) > 1:
            # Peaks and instruction probes calibrate their iterations per launch, so the work differs between
            # launches: the rate is the median of the per-launch rates (fix of 2026-11-26; before it, the last
            # launch's work was divided by the median time of all launches).
            rates = [v[0][3] / st.median(x[0] for x in v) for v in per.values()]
            rate = st.median(rates)
            rate_lo, rate_hi = boot_ci(rates)
            work = rate * med
        ib = in_bytes(r)
        rows.append(dict(unit=key[0], id=key[1], kernel=r["kernel"], fmt=r["fmt"], shape=r["shape"],
                         variant=r["variant"], d=r["d"], u=r["u"], mode=r["mode"], layout=r["layout"],
                         threads=r["threads"], build=r["build"], ninst=r["ninst"], launches=len(meds),
                         samples=len(allns), median_ns=med, ci_lo_ns=lo, ci_hi_ns=hi, min_ns=min(allns),
                         p95_ns=pct(allns, 0.95), max_ns=max(allns), work=work, unit_work=r["unit"],
                         rate_per_ns=rate, rate_ci_lo=rate_lo, rate_ci_hi=rate_hi,
                         in_bytes=ib if ib else "", in_gbps=(ib / med) if ib else "",
                         ghz_med=st.median(x[1] for v in per.values() for x in v),
                         ghz_p5_min=pct([x[2] for v in per.values() for x in v], 0.05)))
    out = os.path.join(d, "summary.csv")
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    print(f"wrote {out} ({len(rows)} rows)")
    if {r["unit"] for r in rows} == {"head512_t32"}:
        write_headline_tables(d, rows)
    else:
        write_tables(d, rows)


def write_headline_tables(d, rows):
    """Tables of the headline-size unit (data/headline/, run.py set_headline)."""
    L_ = []
    p = L_.append
    p("### Headline-size unit (32 threads, 512-bit): phase time per socket vs instances\n")
    p("Times in us, median of per-launch medians [bootstrap 95% CI]; rate = work / time per socket. `lo` = "
      "operands cache-resident (per-thread 3 MiB input windows when the phase input exceeds 96 MiB, marked *); "
      "`hi` = cold inputs (rotating >= 1 GiB pool; above 128 instances outputs in a 256 KiB per-thread window).\n")
    for r in rows:
        if r["kernel"] == "noop":
            p(f"Empty dispatch + barrier ({r['mode']}): {fmt_us(r['median_ns'])} us "
              f"[{fmt_us(r['ci_lo_ns'])}, {fmt_us(r['ci_hi_ns'])}], p95 {fmt_us(r['p95_ns'])}.\n")
    p("| kernel | fmt | shape | (d,u) | instances | work (M) | C_lo us [CI] | C_lo rate | C_hi us [CI] | C_hi rate |"
      " GHz lo/hi |")
    p("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    by = {}
    for r in rows:
        if r["variant"] in ("lo", "hi") and r["kernel"] != "noop":
            by.setdefault((r["kernel"], r["fmt"], r["shape"], r["d"], r["u"], int(r["ninst"])), {})[r["variant"]] = r
    order = ("acc_score", "acc_context", "softmax", "phase_softmax", "base_score", "base_context")
    for key in sorted(by, key=lambda k: (order.index(k[0]), k[1], k[2], k[5])):
        lo, hi = by[key].get("lo"), by[key].get("hi")
        if not lo or not hi:
            continue
        star = "*" if lo["layout"] != "fresh" else ""
        p(f"| {key[0]} | {key[1]} | {key[2]} | ({key[3]},{key[4]}) | {key[5]} | {lo['work'] / 1e6:.1f} | "
          f"{fmt_us(lo['median_ns'])}{star} [{fmt_us(lo['ci_lo_ns'])}, {fmt_us(lo['ci_hi_ns'])}] | "
          f"{lo['rate_per_ns']:.0f} | {fmt_us(hi['median_ns'])} [{fmt_us(hi['ci_lo_ns'])}, {fmt_us(hi['ci_hi_ns'])}] | "
          f"{hi['rate_per_ns']:.0f} | {lo['ghz_med']:.2f}/{hi['ghz_med']:.2f} |")
    p("\n### Repeated L2-resident block peaks at (4,4) (llama3.1-8b block, one dispatch per >= 2 ms)\n")
    p("| kernel | fmt | adds/ns per socket | GHz |")
    p("| --- | --- | --- | --- |")
    for r in rows:
        if r["variant"] == "peak":
            p(f"| {r['kernel']} | {r['fmt']} | {r['rate_per_ns']:.0f} | {r['ghz_med']:.2f} |")
    path = os.path.join(d, "tables.md")
    open(path, "w").write("\n".join(L_) + "\n")
    print(f"wrote {path}")


def fmt_us(ns):
    return f"{ns / 1000:.1f}"


def write_tables(d, rows):
    R = {(r["unit"], r["id"]): r for r in rows}

    def get(unit, kernel, fmt, shape, d_, u, var, mode="sleep", suffix=""):
        return R.get((unit, f"{kernel}.{fmt}.{shape}.d{d_}u{u}.{var}.{mode}{suffix}"))

    L_ = []
    p = L_.append
    M = "main512_t32"
    # instruction peaks
    p("### Instruction-throughput probes (32 threads, register-only, 512-bit)\n")
    p("| probe | socket rate | per core per cycle | GHz (median) |")
    p("| --- | --- | --- | --- |")
    peaks = {}
    for k, unit, per in (("peak_dpbusd", "MACs/ns", 4), ("peak_dpbf16", "MACs/ns", 2), ("peak_addps", "FP32 lanes/ns", 1),
                         ("peak_paddd", "int32 lanes/ns", 1)):
        r = get(M, k, "int8", "none", 1, 1, "peak")
        if not r:
            continue
        peaks[k] = r["rate_per_ns"]
        pc = r["rate_per_ns"] / 32 / r["ghz_med"]
        p(f"| {k} | {r['rate_per_ns']:.0f} {unit} | {pc:.1f} ({pc / 16 / per:.2f} zmm instr/cycle) | {r['ghz_med']:.2f} |")
    rb = get(M, "readbw", "int8", "none", 1, 1, "hi")
    if rb:
        p(f"\nMeasured read bandwidth (32 threads, 2 GiB, AVX-512 loads): **{rb['in_gbps']:.1f} GB/s** "
          f"(CI {rb['in_bytes'] / rb['ci_hi_ns']:.1f}-{rb['in_bytes'] / rb['ci_lo_ns']:.1f}).\n")
    nz = get(M, "noop", "int8", "none", 1, 1, "lo", "sleep")
    ns_ = get(M, "noop", "int8", "none", 1, 1, "lo", "spin")
    if nz and ns_:
        p(f"Empty dispatch + barrier (32 threads): sleeping workers (futex wake) {fmt_us(nz['median_ns'])} us "
          f"(p95 {fmt_us(nz['p95_ns'])}), spinning workers {fmt_us(ns_['median_ns'])} us.\n")
    # accumulation
    p("### Partial-sum accumulation, one host phase per socket (32 threads, 512-bit)\n")
    p("Times in us, median of per-launch medians [bootstrap 95% CI]; rate = model adds / time (adds/ns per socket);"
      " model time today = adds / 1024. `lo` = operands cache-resident (aliased per-thread 3 MiB windows when the phase"
      " input exceeds 96 MiB, marked *), `hi` = operands cold from DRAM (rotating >= 1 GiB pool).\n")
    p("| kernel | fmt | shape | (d,u) | adds (M) | model today | C_lo | C_lo rate | C_hi | C_hi rate | C_hi GB/s | GHz lo/hi |")
    p("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for k in ("acc_score", "acc_context"):
        for f in ("e4m3", "e5m2", "int8"):
            for s in ("gpt3-6.7b", "llama3.1-8b", "llama3.1-70b"):
                for d_, u in ((1, 4), (4, 8), (8, 4)):
                    lo, hi = get(M, k, f, s, d_, u, "lo"), get(M, k, f, s, d_, u, "hi")
                    if not lo or not hi:
                        continue
                    star = "*" if lo["layout"] != "fresh" else ""
                    p(f"| {k} | {f} | {s} | ({d_},{u}) | {lo['work'] / 1e6:.1f} | {fmt_us(lo['work'] / ASSUMED_ACC)} | "
                      f"{fmt_us(lo['median_ns'])}{star} [{fmt_us(lo['ci_lo_ns'])}, {fmt_us(lo['ci_hi_ns'])}] | "
                      f"{lo['rate_per_ns']:.0f} | {fmt_us(hi['median_ns'])} [{fmt_us(hi['ci_lo_ns'])}, "
                      f"{fmt_us(hi['ci_hi_ns'])}] | {hi['rate_per_ns']:.0f} | {hi['in_gbps']:.0f} | "
                      f"{lo['ghz_med']:.2f}/{hi['ghz_med']:.2f} |")
    # softmax and fused phase
    p("\n### Softmax (scale, max, exp, sum, normalise, quantise) and fused host_softmax phase (32 threads)\n")
    p("| kernel | fmt | shape | elements (M) | C_lo us [CI] | C_lo elem/ns | C_hi us [CI] | C_hi elem/ns |")
    p("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for k in ("softmax", "phase_softmax"):
        for f in ("e4m3", "e5m2", "int8"):
            for s in ("gpt3-6.7b", "llama3.1-8b", "llama3.1-70b"):
                lo, hi = get(M, k, f, s, 1, 4, "lo"), get(M, k, f, s, 1, 4, "hi")
                if not lo or not hi:
                    continue
                el = 128 * SHAPE_G[s] * L
                p(f"| {k} | {f} | {s} | {el / 1e6:.2f} | {fmt_us(lo['median_ns'])} [{fmt_us(lo['ci_lo_ns'])}, "
                  f"{fmt_us(lo['ci_hi_ns'])}] | {el / lo['median_ns']:.1f} | {fmt_us(hi['median_ns'])} "
                  f"[{fmt_us(hi['ci_lo_ns'])}, {fmt_us(hi['ci_hi_ns'])}] | {el / hi['median_ns']:.1f} |")
    # baseline
    p("\n### Processor-only baseline dot products, one phase per socket (32 threads)\n")
    p("| kernel | fmt | shape | MACs (M) | C_lo us [CI] | C_lo MACs/ns | C_hi us [CI] | C_hi MACs/ns | C_hi K/V GB/s |"
      " L2-block peak MACs/ns | peak / instr. peak |")
    p("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for k in ("base_score", "base_context"):
        for f in ("int8", "e4m3", "e5m2"):
            pk = get(M, k, f, "llama3.1-8b", 1, 4, "peak")
            ip = peaks.get("peak_dpbusd" if f == "int8" else "peak_dpbf16")
            for s in ("gpt3-6.7b", "llama3.1-8b", "llama3.1-70b"):
                lo, hi = get(M, k, f, s, 1, 4, "lo"), get(M, k, f, s, 1, 4, "hi")
                if not lo or not hi:
                    continue
                pks = f"{pk['rate_per_ns']:.0f}" if pk and s == "llama3.1-8b" else ""
                frac = f"{pk['rate_per_ns'] / ip:.0%}" if pk and ip and s == "llama3.1-8b" else ""
                p(f"| {k} | {f} | {s} | {lo['work'] / 1e6:.0f} | {fmt_us(lo['median_ns'])} [{fmt_us(lo['ci_lo_ns'])}, "
                  f"{fmt_us(lo['ci_hi_ns'])}] | {lo['rate_per_ns']:.0f} | {fmt_us(hi['median_ns'])} "
                  f"[{fmt_us(hi['ci_lo_ns'])}, {fmt_us(hi['ci_hi_ns'])}] | {hi['rate_per_ns']:.0f} | "
                  f"{hi['in_gbps']:.0f} | {pks} | {frac} |")
    p("\nNaive scalar references (llama3.1-8b, 32 threads, in-cache):\n")
    p("| kernel | fmt | us | MACs/ns | optimized C_lo / naive |")
    p("| --- | --- | --- | --- | --- |")
    for k in ("naive_score", "naive_context"):
        for f in ("int8", "e4m3"):
            r = get(M, k, f, "llama3.1-8b", 1, 4, "lo")
            o = get(M, k.replace("naive", "base"), f, "llama3.1-8b", 1, 4, "lo")
            if r and o:
                p(f"| {k} | {f} | {fmt_us(r['median_ns'])} | {r['rate_per_ns']:.0f} | "
                  f"{o['rate_per_ns'] / r['rate_per_ns']:.0f}x |")
    if rb:
        p(f"\nStreaming runs (R6; llama3.1-8b, 32x the phase = 4096 instances, 1 GiB of K or V, cold; outputs in an "
          f"L2-resident per-thread window). Read bandwidth reference {rb['in_gbps']:.1f} GB/s; pre-stated criterion "
          f">= 80%.\n")
        p("| kernel | fmt | MACs/ns | K/V GB/s | fraction of read BW |")
        p("| --- | --- | --- | --- | --- |")
        for k in ("base_score", "base_context"):
            for f in ("int8", "e4m3"):
                r = get(M, k, f, "llama3.1-8b", 1, 4, "hi", suffix=".x32")
                if r:
                    p(f"| {k} | {f} | {r['rate_per_ns']:.0f} | {r['in_gbps']:.1f} | {r['in_gbps'] / rb['in_gbps']:.0%} |")
    # transposition
    p("\n### CPU software transposition, vertical -> horizontal (N1; Score partial sums at (1,4))\n")
    p("| shape | MiB | C_lo us [CI] | C_lo GB/s | C_hi us [CI] | C_hi GB/s |")
    p("| --- | --- | --- | --- | --- | --- |")
    for s in ("gpt3-6.7b", "llama3.1-8b", "llama3.1-70b"):
        lo, hi = get(M, "transpose_v2h", "e4m3", s, 1, 4, "lo"), get(M, "transpose_v2h", "e4m3", s, 1, 4, "hi")
        if lo and hi:
            p(f"| {s} | {lo['in_bytes'] / 2**20:.0f} | {fmt_us(lo['median_ns'])} [{fmt_us(lo['ci_lo_ns'])}, "
              f"{fmt_us(lo['ci_hi_ns'])}] | {lo['in_gbps']:.0f} | {fmt_us(hi['median_ns'])} [{fmt_us(hi['ci_lo_ns'])}, "
              f"{fmt_us(hi['ci_hi_ns'])}] | {hi['in_gbps']:.0f} |")
    pk = get(M, "transpose_v2h", "e4m3", "gpt3-6.7b", 1, 4, "peak")
    if pk:
        p(f"\nL2-block peak: {pk['rate_per_ns']:.0f} B/ns per socket.\n")
    # peaks (repeated block)
    p("### Repeated L2-resident block peaks (32 threads, llama3.1-8b block, one dispatch per >= 2 ms)\n")
    p("| kernel | e4m3 | e5m2 | int8 | unit |")
    p("| --- | --- | --- | --- | --- |")
    for k, un in (("acc_score", "adds/ns"), ("acc_context", "adds/ns"), ("softmax", "elements/ns"),
                  ("phase_softmax", "adds/ns"), ("base_score", "MACs/ns"), ("base_context", "MACs/ns")):
        vals = []
        for f in ("e4m3", "e5m2", "int8"):
            r = get(M, k, f, "llama3.1-8b", 1, 4, "peak")
            vals.append(f"{r['rate_per_ns']:.0f}" if r else "")
        p(f"| {k} | {' | '.join(vals)} | {un} |")
    if "peak_addps" in peaks:
        p(f"\nFADD instruction peak for comparison: {peaks['peak_addps']:.0f} FP32 adds/ns per socket.\n")
    # scaling and width
    p("### Thread scaling and 256- vs 512-bit (llama3.1-8b, (1,4)); rate per socket, GHz median\n")
    p("| kernel | fmt | var | 1 thr | 8 thr | 32 thr | 64 thr (SMT) | 32 thr 256-bit | 256/512 |")
    p("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for k in ("acc_score", "acc_context", "softmax", "base_score", "base_context", "transpose_v2h"):
        for f in (("e4m3",) if k == "transpose_v2h" else ("e4m3", "e5m2", "int8")):
            for v in ("lo", "hi", "peak"):
                cells = []
                for unit in ("sub512_t1", "sub512_t8", M, "sub512_t64", "w256_t32"):
                    r = get(unit, k, f, "llama3.1-8b", 1, 4, v)
                    rate = r["rate_per_ns"] if r and v != "peak" else (r["rate_per_ns"] if r else None)
                    if k == "softmax" and r and v != "peak":
                        rate = 128 * 4 * L / r["median_ns"]
                    cells.append((rate, r["ghz_med"] if r else None))
                if all(c[0] is None for c in cells):
                    continue
                txt = [f"{c[0]:.0f} @{c[1]:.2f}" if c[0] else "" for c in cells]
                ratio = f"{cells[4][0] / cells[2][0]:.2f}" if cells[4][0] and cells[2][0] else ""
                p(f"| {k} | {f} | {v} | {' | '.join(txt)} | {ratio} |")
    for k in ("peak_dpbusd", "peak_dpbf16", "peak_addps", "peak_paddd", "readbw", "noop"):
        cells = []
        for unit in ("sub512_t1", "sub512_t8", M, "sub512_t64", "w256_t32"):
            var = "hi" if k == "readbw" else ("lo" if k == "noop" else "peak")
            r = get(unit, k, "int8", "none", 1, 1, var)
            val = (r["median_ns"] / 1000 if k == "noop" else (r["in_gbps"] if k == "readbw" else r["rate_per_ns"])) if r else None
            cells.append((val, r["ghz_med"] if r else None))
        txt = [f"{c[0]:.1f} @{c[1]:.2f}" if c[0] is not None else "" for c in cells]
        ratio = f"{cells[4][0] / cells[2][0]:.2f}" if cells[4][0] and cells[2][0] else ""
        unitname = {"noop": "us", "readbw": "GB/s"}.get(k, "ops/ns")
        p(f"| {k} ({unitname}) | | | {' | '.join(txt)} | {ratio} |")
    path = os.path.join(d, "tables.md")
    open(path, "w").write("\n".join(L_) + "\n")
    print(f"wrote {path}")


if __name__ == "__main__":
    main(sys.argv[1])
