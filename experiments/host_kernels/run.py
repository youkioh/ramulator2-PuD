"""Measurement protocol driver (methodology report §6.4 R1-R4, R7).

    python3 experiments/host_kernels/run.py --out experiments/host_kernels/data [--launches 30]
    python3 experiments/host_kernels/run.py --dev ...   (light development run, no gate)

Protocol (fixed before measuring, 2026-11-24):
- Units: (config set, build, CPU list). They are executed round-robin, one
  process launch at a time, until each unit has --launches accepted launches.
  Inside a launch the configs are shuffled (seeded by the launch id) in
  groups that share an input arena.
- Load gate (R3): non-benchmark CPU use, in CPU-equivalents, is
  (delta busy jiffies of /proc/stat over all CPUs / USER_HZ - delta CPU time
  of the benchmark child) / wall time. A launch starts only after a 2 s
  pre-window with non-benchmark use <= GATE (0.75); it is accepted only if the
  use during the launch is also <= GATE. Rejected launches are kept in the raw
  data (launches.csv accepted=0, their samples in samples.csv) and excluded
  from the statistics. /proc/loadavg is recorded before and after every launch.
- Statistic (R7): per (unit, config) the median over the timed repetitions of
  each accepted launch, then the median of those per-launch medians, with a
  percentile bootstrap 95% CI over launches (10,000 resamples); p95/max of all
  timed samples are reported; nothing is discarded (warm-up repetitions are
  flagged warm=1).
"""
import argparse
import csv
import os
import random
import resource
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
HZ = os.sysconf("SC_CLK_TCK")
GATE = 0.75
SHAPES = ["gpt3-6.7b", "llama3.1-8b", "llama3.1-70b"]
FMTS = ["e4m3", "e5m2", "int8"]
DUS = [(1, 4), (4, 8), (8, 4)]
SAMPLE_HEADER = ("launch,build,threads,id,kernel,fmt,shape,variant,d,u,mode,layout,ninst,rep,warm,ns,work,unit,"
                 "ghz_min,ghz_med,ghz_max\n")
# arena kind per kernel (configs sharing (fmt, kind) are grouped in a launch)
KIND = {"acc_score": "score_ps", "phase_softmax": "score_ps", "transpose_v2h": "score_ps",
        "acc_context": "context_ps", "softmax": "scores_f32", "base_score": "operand", "base_context": "operand",
        "naive_score": "operand", "naive_context": "operand", "readbw": "operand"}


def cfg(kernel, fmt, shape, d, u, var, mode="sleep", reps=50, warm=10, mult=1, tag=""):
    cid = f"{kernel}.{fmt}.{shape}.d{d}u{u}.{var}.{mode}" + (f".x{mult}" if mult != 1 else "") + tag
    return (cid, kernel, fmt, shape, d, u, var, mode, reps, warm, mult)


def set_main():
    c = []
    for k in ("acc_score", "acc_context"):
        for f in FMTS:
            for s in SHAPES:
                for d, u in DUS:
                    for v in ("lo", "hi"):
                        c.append(cfg(k, f, s, d, u, v))
    for f in FMTS:
        for s in SHAPES:
            for v in ("lo", "hi"):
                c.append(cfg("softmax", f, s, 1, 4, v))
                c.append(cfg("phase_softmax", f, s, 1, 4, v))
                c.append(cfg("base_score", f, s, 1, 4, v))
                c.append(cfg("base_context", f, s, 1, 4, v))
    for s in SHAPES:
        for v in ("lo", "hi"):
            c.append(cfg("transpose_v2h", "e4m3", s, 1, 4, v))
    for k in ("naive_score", "naive_context"):
        for f in ("int8", "e4m3"):
            c.append(cfg(k, f, "llama3.1-8b", 1, 4, "lo", reps=30, warm=3))
    c.append(cfg("readbw", "int8", "none", 1, 1, "hi", reps=20, warm=3))
    for k in ("base_score", "base_context"):
        for f in ("int8", "e4m3"):
            c.append(cfg(k, f, "llama3.1-8b", 1, 4, "hi", reps=20, warm=3, mult=32))
    c.append(cfg("noop", "int8", "none", 1, 1, "lo", "sleep", reps=200, warm=20))
    c.append(cfg("noop", "int8", "none", 1, 1, "lo", "spin", reps=200, warm=20))
    for k in ("peak_dpbusd", "peak_dpbf16", "peak_addps", "peak_paddd"):
        c.append(cfg(k, "int8", "none", 1, 1, "peak", reps=30, warm=3))
    for k in ("acc_score", "acc_context", "softmax", "phase_softmax", "base_score", "base_context"):
        for f in FMTS:
            c.append(cfg(k, f, "llama3.1-8b", 1, 4, "peak", reps=30, warm=3))
    c.append(cfg("transpose_v2h", "e4m3", "gpt3-6.7b", 1, 4, "peak", reps=30, warm=3))
    return c


def set_subset(reps=50, warm=10, fmts=FMTS):
    """Width / thread-scaling subset: llama3.1-8b at the best point (1,4)."""
    c = []
    for f in fmts:
        for v in ("lo", "hi"):
            for k in ("acc_score", "acc_context", "softmax", "base_score", "base_context"):
                c.append(cfg(k, f, "llama3.1-8b", 1, 4, v, reps=reps, warm=warm))
    for v in ("lo", "hi"):
        c.append(cfg("transpose_v2h", "e4m3", "llama3.1-8b", 1, 4, v, reps=reps, warm=warm))
    c.append(cfg("readbw", "int8", "none", 1, 1, "hi", reps=20, warm=3))
    c.append(cfg("noop", "int8", "none", 1, 1, "lo", "sleep", reps=200, warm=20))
    for k in ("peak_dpbusd", "peak_dpbf16", "peak_addps", "peak_paddd"):
        c.append(cfg(k, "int8", "none", 1, 1, "peak", reps=30, warm=3))
    for k in ("acc_score", "softmax", "base_score"):
        for f in fmts:
            c.append(cfg(k, f, "llama3.1-8b", 1, 4, "peak", reps=30, warm=3))
    return c


HEAD_SHAPES = ("gpt3-6.7b", "llama3.1-8b")


def set_headline():
    """Headline-size unit (2026-11-26, results report §11): the capacity-derived best point (4,4)
    at B*H_kv = 3,072 instances per socket (gpt3-6.7b B = 96 x 32 heads, llama3.1-8b B = 384 x 8;
    mult 24), plus 128 (mult 1) and 768 (mult 6) instances for a size fit, and the processor-only
    dot products and softmax also at 2,048 (mult 16: the k = 1 best point's B = 64 / 256).
    Same protocol as the main unit (R1-R7). At mult > 1 the phase inputs exceed 96 MiB, so C_lo
    uses the existing per-thread 3 MiB window convention (alias_*), and C_hi uses the existing
    streaming-run convention (cold rotating input pool, outputs in a 256 KiB per-thread window).
    (1,16) is not measured: the FP8 fold supports u <= 8."""
    c = []
    c.append(cfg("noop", "int8", "none", 1, 1, "lo", "sleep", reps=200, warm=20))
    c.append(cfg("noop", "int8", "none", 1, 1, "lo", "spin", reps=200, warm=20))
    for s in HEAD_SHAPES:
        for v in ("lo", "hi"):
            for k in ("acc_score", "acc_context"):
                for f, mults in (("e4m3", (1, 6, 24)), ("int8", (1, 6, 24)), ("e5m2", (1, 24))):
                    for m in mults:
                        c.append(cfg(k, f, s, 4, 4, v, mult=m))
            for f, mults in (("e4m3", (1, 6, 16, 24)), ("int8", (1, 6, 16, 24)), ("e5m2", (24,))):
                for m in mults:
                    c.append(cfg("softmax", f, s, 1, 4, v, mult=m))
                    for k in ("base_score", "base_context"):
                        c.append(cfg(k, f, s, 1, 4, v, mult=m))
            for f in ("e4m3", "int8"):
                for m in (1, 24):
                    c.append(cfg("phase_softmax", f, s, 4, 4, v, mult=m))
    for k in ("acc_score", "acc_context"):
        for f in FMTS:
            c.append(cfg(k, f, "llama3.1-8b", 4, 4, "peak", reps=30, warm=3))
    return c


UNITS = {
    # name: (config list, binary, cpus)
    "head512_t32": (set_headline, "hk512", "0-31"),
    "main512_t32": (set_main, "hk512", "0-31"),
    "w256_t32": (set_subset, "hk256", "0-31"),
    "sub512_t8": (lambda: set_subset(reps=30, warm=5), "hk512", "0-7"),
    "sub512_t1": (lambda: set_subset(reps=15, warm=2, fmts=("e4m3", "int8")), "hk512", "0"),
    "sub512_t64": (set_subset, "hk512", "0-63"),
}


def proc_stat():
    with open("/proc/stat") as f:
        v = [int(x) for x in f.readline().split()[1:]]
    # user nice system idle iowait irq softirq steal guest guest_nice
    busy = v[0] + v[1] + v[2] + v[5] + v[6] + v[7]
    return busy, sum(v[:8])


def loadavg():
    with open("/proc/loadavg") as f:
        return f.read().split()[0]


def other_busy(seconds):
    b0, _ = proc_stat()
    t0 = time.time()
    time.sleep(seconds)
    b1, _ = proc_stat()
    return (b1 - b0) / HZ / (time.time() - t0)


def child_cpu():
    r = resource.getrusage(resource.RUSAGE_CHILDREN)
    return r.ru_utime + r.ru_stime


def write_configs(path, configs, seed):
    rng = random.Random(seed)
    groups = {}
    for c in configs:
        groups.setdefault((c[2], KIND.get(c[1], "none")), []).append(c)
    keys = sorted(groups)
    rng.shuffle(keys)
    with open(path, "w") as f:
        for k in keys:
            g = groups[k][:]
            rng.shuffle(g)
            for c in g:
                f.write(" ".join(str(x) for x in c) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--units", default=",".join(UNITS))
    ap.add_argument("--launches", type=int, default=30)
    ap.add_argument("--max-attempts", type=int, default=60, help="per unit")
    ap.add_argument("--wait-limit", type=float, default=3 * 3600, help="s to wait for a quiet machine overall")
    ap.add_argument("--dev", action="store_true", help="no gate, single launch per unit")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    samples = os.path.join(a.out, "samples.csv")
    launches = os.path.join(a.out, "launches.csv")
    if not os.path.exists(samples):
        open(samples, "w").write(SAMPLE_HEADER)
    new = not os.path.exists(launches)
    lf = open(launches, "a", newline="")
    lw = csv.writer(lf, lineterminator="\n")
    if new:
        lw.writerow(["launch", "unit", "binary", "cpus", "start", "end", "wall_s", "loadavg1_before",
                     "loadavg1_after", "pre_other_cpus", "during_other_cpus", "child_cpu_s", "gate", "accepted",
                     "returncode"])
    # resume: count accepted launches per unit and the next launch id
    done = {u: 0 for u in UNITS}
    attempts = {u: 0 for u in UNITS}
    next_id = 0
    if not new:
        for r in csv.DictReader(open(launches)):
            next_id = max(next_id, int(r["launch"]) + 1)
            attempts[r["unit"]] = attempts.get(r["unit"], 0) + 1
            done[r["unit"]] = done.get(r["unit"], 0) + int(r["accepted"])
    units = a.units.split(",")
    target = 1 if a.dev else a.launches
    waited = 0.0
    while True:
        todo = [u for u in units if done[u] < target and attempts[u] < a.max_attempts]
        if not todo:
            break
        for u in todo:
            make, binary, cpus = UNITS[u]
            if not a.dev:
                while True:
                    pre = other_busy(2.0)
                    if pre <= GATE:
                        break
                    print(f"[gate] busy {pre:.2f} > {GATE}, waiting (waited {waited / 60:.0f} min)", flush=True)
                    if waited > a.wait_limit:
                        print("[gate] wait limit reached; stopping", flush=True)
                        return 2
                    time.sleep(30)
                    waited += 32
            else:
                pre = other_busy(0.5)
            cfgpath = os.path.join(a.out, f"configs_{next_id}.txt")
            write_configs(cfgpath, make(), next_id)
            la0 = loadavg()
            b0, _ = proc_stat()
            c0 = child_cpu()
            t0 = time.time()
            start = time.strftime("%Y-%m-%dT%H:%M:%S")
            cmd = [os.path.join(HERE, "build", binary), "--cpus", cpus, "--configs", cfgpath, "--out", samples,
                   "--launch", str(next_id), "--build", binary, "--inputs", os.path.join(HERE, "inputs")]
            with open(os.path.join(a.out, f"launch_{next_id}.log"), "w") as log:
                rc = subprocess.call(cmd, stdout=log, stderr=log)
            wall = time.time() - t0
            b1, _ = proc_stat()
            cc = child_cpu() - c0
            during = ((b1 - b0) / HZ - cc) / wall
            ok = int(rc == 0 and (a.dev or (pre <= GATE and during <= GATE)))
            lw.writerow([next_id, u, binary, cpus, start, time.strftime("%Y-%m-%dT%H:%M:%S"), f"{wall:.1f}", la0,
                         loadavg(), f"{pre:.3f}", f"{during:.3f}", f"{cc:.1f}", GATE, ok, rc])
            lf.flush()
            os.remove(cfgpath) if not a.dev else None
            print(f"[launch {next_id}] {u} wall {wall:.0f}s pre {pre:.2f} during {during:.2f} "
                  f"accepted {ok} ({done[u] + ok}/{target})", flush=True)
            attempts[u] += 1
            done[u] += ok
            next_id += 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
