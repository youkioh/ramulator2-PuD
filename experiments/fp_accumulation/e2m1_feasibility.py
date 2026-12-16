"""E2M1 accumulation feasibility: accuracy of current FP ADD chain vs fixed-point (Kulisch) options,
and per-operation latency under the validated DDR4 PRADA CK model."""
import math
import random
import statistics
import sys

import _paths  # noqa: F401  (sets sys.path)
from pud_operation_generator import fp8
from pud_operation_generator.core import execute, pack, unpack
from pud_operation_generator.fp8 import FP8Builder
from kulisch_cost import ck, TCK

ZERO, ONE = "CONST_ZERO", "CONST_ONE"


def us(c):  # analytic CK + 1 CK/request (observed Ramulator offset) -> us
    return c * TCK / 1e3


def cost(b):
    return ck(b.trace) + len(b.trace)


# ---------- E2M1 value helpers ----------
def val(x):
    s, e, m = x >> 3, (x >> 1) & 3, x & 1
    v = m * 0.5 if e == 0 else (1 + m / 2) * 2 ** (e - 1)
    return -v if s else v


GRID = sorted({abs(val(x)) for x in range(16)})  # 0,0.5,1,1.5,2,3,4,6


def rne_sat(v):  # ideal FP4 accumulator: round-to-nearest(-even), saturate at 6
    a = min(abs(v), 6.0)
    best = min(GRID, key=lambda g: (abs(g - a), GRID.index(g) % 2))
    return math.copysign(best, v)


# ---------- fixed-point building blocks ----------
def decode(b, s, e0, e1, m):
    """E2M1 -> 4-bit unsigned magnitude in units of 0.5 (exact, incl. 0 and 0.5)."""
    ne0, ne1 = b.bit_not(e0), b.bit_not(e1)
    v0 = b.bit_and(m, ne1)
    v1 = b.bit_or(b.bit_and(ne1, e0), b.bit_and(b.bit_and(e1, ne0), m))
    v2 = b.bit_and(e1, b.bit_or(ne0, m))
    v3 = b.bit_and(e1, e0)
    return [v0, v1, v2, v3]


def signed_accumulate(b, acc, mag, s):
    """acc += (s ? -mag : mag), two's complement, W = len(acc)."""
    x = [b.bit_xor(v, s) for v in mag] + [s] * (len(acc) - len(mag))
    return b.add(acc, x, cin=s)[: len(acc)]


def guard(n):
    return math.ceil(math.log2(n))


def step_add(n):
    W = 4 + 1 + guard(n)
    b = FP8Builder(["S", "E0", "E1", "M"] + [f"ACC{i}" for i in range(W)])
    signed_accumulate(b, [f"ACC{i}" for i in range(W)], decode(b, "S", "E0", "E1", "M"), "S")
    return b, W


def step_mac(n):
    W = 8 + 1 + guard(n)
    names = [f"{o}{f}" for o in "AB" for f in ("S", "E0", "E1", "M")]
    b = FP8Builder(names + [f"ACC{i}" for i in range(W)])
    va = decode(b, "AS", "AE0", "AE1", "AM")
    vb = decode(b, "BS", "BE0", "BE1", "BM")
    prod = b.multiply(va, vb)  # 8 bits, units of 0.25
    s = b.bit_xor("AS", "BS")
    signed_accumulate(b, [f"ACC{i}" for i in range(W)], prod, s)
    return b, W


def int_add(width):
    b = FP8Builder([f"X{i}" for i in range(width)] + [f"Y{i}" for i in range(width)])
    b.add([f"X{i}" for i in range(width)], [f"Y{i}" for i in range(width)])
    return b


def bits(x):  # E2M1 code -> (S,E0,E1,M)
    return (x >> 3) & 1, (x >> 1) & 1, (x >> 2) & 1, x & 1


# ---------- functional verification of fixed-point variants (exact) ----------
def verify(kind, n=16, lanes=512):
    W = (4 if kind == "add" else 8) + 1 + guard(n)
    ops = 1 if kind == "add" else 2
    names = [f"{i}_{o}{f}" for i in range(n) for o in "AB"[:ops] for f in ("S", "E0", "E1", "M")]
    b = FP8Builder(names)
    acc = [ZERO] * W
    for i in range(n):
        if kind == "add":
            mag = decode(b, f"{i}_AS", f"{i}_AE0", f"{i}_AE1", f"{i}_AM")
            s = f"{i}_AS"
        else:
            va = decode(b, f"{i}_AS", f"{i}_AE0", f"{i}_AE1", f"{i}_AM")
            vb = decode(b, f"{i}_BS", f"{i}_BE0", f"{i}_BE1", f"{i}_BM")
            mag, s = b.multiply(va, vb), b.bit_xor(f"{i}_AS", f"{i}_BS")
        acc = signed_accumulate(b, acc, mag, s)
    data = [[random.randrange(16) for _ in range(n * ops)] for _ in range(lanes)]
    init = {ZERO: 0, ONE: (1 << lanes) - 1}
    for i in range(n):
        for o in range(ops):
            col = [d[i * ops + o] for d in data]
            for fi, f in enumerate(("S", "E0", "E1", "M")):
                init[f"{i}_{'AB'[o]}{f}"] = pack([bits(x)[fi] for x in col], 1)[0]
    rows = execute(b.trace, init, lanes)
    got = unpack([rows[r] for r in acc], lanes)
    unit = 0.5 if kind == "add" else 0.25
    bad = 0
    for lane, d in enumerate(data):
        exact = sum(val(d[i]) for i in range(n)) if kind == "add" else \
            sum(val(d[2 * i]) * val(d[2 * i + 1]) for i in range(n))
        g = got[lane] - (1 << W) if got[lane] >> (W - 1) else got[lane]
        bad += g * unit != exact
    return bad, lanes


# ---------- accuracy of chained current E2M1 ADD trace (bit-exact execution) ----------
def chain_current(seqs):
    b = fp8.build_e2m1_add()
    lanes = len(seqs)
    acc = [s[0] for s in seqs]
    for t in range(1, len(seqs[0])):
        init = {ZERO: 0, ONE: (1 << lanes) - 1}
        for f, words in (("A", pack(acc, 4)), ("B", pack([s[t] for s in seqs], 4))):
            for i, w in enumerate(words):
                init[f"{f}{i}"] = w
        rows = execute(b.trace, init, lanes)
        acc = unpack([rows[f"R{i}"] for i in range(4)], lanes)
    return [val(x) for x in acc]


def accuracy(n, lanes=2000, normal_only=False):
    pool = [x for x in range(16) if (x >> 1) & 3] if normal_only else list(range(16))
    seqs = [[random.choice(pool) for _ in range(n)] for _ in range(lanes)]
    exact = [sum(val(x) for x in s) for s in seqs]
    cur = chain_current(seqs)
    ideal = []
    for s in seqs:
        a = val(s[0])
        for x in s[1:]:
            a = rne_sat(a + val(x))
        ideal.append(a)
    def stats(approx):
        err = [abs(a - e) for a, e in zip(approx, exact)]
        return (sum(a == e for a, e in zip(approx, exact)) / lanes * 100,
                statistics.mean(err))
    rng = sum(abs(e) > 6 for e in exact) / lanes * 100
    mean_abs = statistics.mean(abs(e) for e in exact)
    return stats(cur), stats(ideal), rng, mean_abs


if __name__ == "__main__":
    random.seed(7)
    if "--skip-acc" not in sys.argv:
      print("== 1. Accuracy of accumulating N E2M1 values (2000 lanes, uniform random codes) ==")
      print(f"{'inputs':12} {'N':>4} {'|exact|>6':>9} {'mean|sum|':>9} | {'cur PuD chain':>22} | "
          f"{'ideal FP4 (RNE,sat)':>22} | fixed-point")
      for normal_only in (False, True):
        for n in (4, 8, 16, 32, 128):
            (ce, cm), (ie, im), rng, ma = accuracy(n, normal_only=normal_only)
            print(f"{'normal-only' if normal_only else 'all 16':12} {n:4} {rng:8.1f}% {ma:9.2f} | "
                  f"exact {ce:5.1f}% MAE {cm:6.2f} | exact {ie:5.1f}% MAE {im:6.2f} | exact 100%")

    print("\n== 2. Functional check of fixed-point variants (bit-exact trace execution) ==")
    for kind in ("add", "mac"):
        bad, lanes = verify(kind)
        print(f"  {kind}: N=16, {lanes} lanes, mismatches vs exact = {bad}")

    print("\n== 3. Per-operation latency (DDR4, CK model incl. +1 CK/request) ==")
    base_add = cost(fp8.build_e2m1_add()) - 4 * 57  # drop 4 export RowCopies removed by lowering
    base_mul = cost(fp8.build_e2m1_mul()) - 4 * 57
    for n in (16, 32, 128, 4096):
        a, Wa = step_add(n)
        m, Wm = step_mac(n)
        print(f"  N={n:5}: ACC  current E2M1 ADD {us(base_add):5.1f} us | fixed-point W={Wa:2}: "
              f"{us(cost(a)):5.1f} us (x{cost(a)/base_add:4.2f}), prims {len(a.trace)} vs 481")
        print(f"           MAC  current MUL+ADD    {us(base_mul+base_add):5.1f} us | fused fixed-point W={Wm:2}: "
              f"{us(cost(m)):5.1f} us (x{cost(m)/(base_mul+base_add):4.2f}), prims {len(m.trace)} vs 603")

    print("\n== 4. Reduction-tree view: move+add W-bit integer vs 4-bit E2M1 ==")
    for n in (16, 32, 128):
        W = 4 + 1 + guard(n)
        ia = int_add(W)
        print(f"  N={n:4}: W={W:2} int ADD {us(cost(ia)):5.1f} us vs E2M1 ADD {us(base_add):5.1f} us; "
              f"rows moved per hop {W} vs 4 (x{W/4:.1f})")

    print("\n== 5. Breakdown of fixed-point ACC step (N=128) ==")
    b, W = step_add(128)
    import collections
    print("  ops:", dict(collections.Counter(p.op for p in b.trace)))
