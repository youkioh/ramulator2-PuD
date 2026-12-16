"""'Convert-once Kulisch' for PuD FP8 reductions.

  C  convert   FP8 -> exact two's-complement fixed point (log-shifter on the exponent bits,
               no per-exponent loop, subnormals exact, specials masked + sticky flag)
  R  reduce    integer ADD tree (width grows by 1 bit per level; no CSA, no carry collision)
  F  finalize  once per output: |x|, log-stage LZC normalisation, FP8 truncation,
               FTZ below min normal, saturation above max normal

Every circuit is built with the repo Builder (RowCopy/NOT/NOT_COPY/TRA/5RA only), verified
bit-exact against a Python reference by lane-parallel execution, and costed with the
Ramulator-validated DDR4 CK model (analytic + 1 CK/request).
"""
import math
import random
import statistics
import sys
from collections import Counter, defaultdict

import _paths  # noqa: F401  (sets sys.path)
from pud_operation_generator import fp8
from pud_operation_generator.core import Primitive, execute, pack, unpack
from pud_operation_generator.fp8 import FP8Builder
from pred_opt import Maj5Builder, copy_opt, reads_writes, peak_live, build_add

TCK = 0.833
LCMOV_CK = 130  # one LC-MOV invocation incl. recovery (mimdram-execution-and-timing)
FMTS = {"e4m3": fp8.E4M3, "e5m2": fp8.E5M2}


def prim_ck(p):
    if p.op == "RowCopy":
        return 56 + 5 * (len(p.rows) - 1)
    if p.op == "NOT_COPY":
        return 104
    return {"TRA": 66, "5RA": 76, "NOT": 99}[p.op]


def merge_window(trace, win=16):
    last_write, first_ref = {}, {}
    for i, p in enumerate(trace):
        for r in reads_writes(p)[1]:
            last_write[r] = i
        for r in p.rows:
            first_ref.setdefault(r, i)
    anchor, extra, drop = {}, defaultdict(list), set()
    for i, p in enumerate(trace):
        if p.op != "RowCopy":
            continue
        s = p.rows[0]
        if last_write.get(s, -1) >= i:
            continue
        j = anchor.get(s)
        if j is not None and i - j <= win and all(first_ref[d] == i for d in p.rows[1:]):
            extra[j].extend(p.rows[1:])
            drop.add(i)
        else:
            anchor[s] = i
    return [Primitive(p.op, p.rows + tuple(extra[i]), p.stage) if i in extra else p
            for i, p in enumerate(trace) if i not in drop]


def cost(b, opt=False, outputs=()):
    tr = [p for p in b.trace if "output" not in p.stage]
    if opt:
        tr = merge_window(copy_opt(tr, set(b.inputs) | {b.zero, b.one}, set(outputs), True, False))
    return sum(prim_ck(p) + 1 for p in tr), len(tr)


def kmax(f):
    return f.exponent_mask if f.finite_only else f.exponent_mask - 1


def mag_width(f):  # bits of |X|, X = sig << (e'-1)
    return f.fraction_bits + kmax(f)


# ------------------------------------------------------------------ circuits
def mux(b, p, np_, yes, no):
    out = []
    for y, n in zip(yes, no):
        if y == n:
            out.append(y)
        elif y == b.zero:
            out.append(b.bit_and(np_, n))
        elif n == b.zero:
            out.append(b.bit_and(p, y))
        else:
            out.append(b.bit_or(b.bit_and(p, y), b.bit_and(np_, n)))
    return out


def convert(b, f, S, E, M):
    """FP8 fields -> (two's complement X with mag_width+1 bits, special flag)."""
    wM, wE = f.fraction_bits, f.exponent_bits
    normal = b.reduce_or(E)
    e = [b.bit_or(E[0], b.bit_not(normal))] + list(E[1:])  # e' = max(e, 1)
    x = list(M) + [normal]
    for i in range(wE):  # shift left by e' (bit 0 of the result is always 0)
        k = 1 << i
        src = [b.zero] * k + x
        x = mux(b, e[i], b.bit_not(e[i]), src, x + [b.zero] * k)
    W = mag_width(f)
    x = x[1:W + 1]
    if not f.finite_only:            # E5M2: e = all ones -> Inf/NaN
        special = b.reduce_and(E)
    elif f.has_nan:                  # E4M3: S.1111.111 -> NaN
        special = b.reduce_and(list(E) + list(M))
    else:
        special = None
    if special is not None:
        keep = b.bit_not(special)
        x = [b.bit_and(keep, r) for r in x]
    xs = b.conditional_twos_complement(x + [b.zero], S)
    return xs, special


def sext_add(b, a, c):
    a = a + [a[-1]]
    c = c + [c[-1]]
    return b.add(a, c)[: len(a)]


def finalize(b, f, acc):
    """two's complement acc -> FP8 (truncate, FTZ, saturate). Returns 8 output rows."""
    wM, wE = f.fraction_bits, f.exponent_bits
    sign = acc[-1]
    mag = b.conditional_twos_complement(acc, sign)[: len(acc) - 1]
    Wn = len(mag)
    nonzero = b.reduce_or(mag)
    x, lz = mag, []
    j = (Wn - 1).bit_length() - 1
    stages = []
    while j >= 0:
        k = 1 << j
        z = b.bit_not(b.reduce_or(x[Wn - k:]))
        x = mux(b, z, b.bit_not(z), [b.zero] * k + x[: Wn - k], x)
        stages.append((j, z))
        j -= 1
    lzbits = [b.zero] * (max(j for j, _ in stages) + 1)
    for j, z in stages:
        lzbits[j] = z
    frac = x[Wn - 1 - wM: Wn - 1]
    ew = max(wE + 2, len(lzbits) + 2)
    # field = (Wn - wM) - lz   (signed, ew bits)
    const = b.const((Wn - wM) & ((1 << ew) - 1), ew)
    nlz = [b.bit_not(r) for r in lzbits] + [b.one] * (ew - len(lzbits))
    field = b.add(const, nlz, cin=b.one)[:ew]
    neg_or_zero = b.bit_or(field[-1], b.bit_not(b.reduce_or(field[:-1])))
    kmax_v = kmax(f)
    # overflow: field > kmax  <=>  (field - kmax - 1) >= 0
    over_c = b.const((-(kmax_v + 1)) & ((1 << ew) - 1), ew)
    over = b.bit_and(b.bit_not(field[-1]), b.bit_not(b.add(field, over_c)[ew - 1]))
    valid = b.bit_and(nonzero, b.bit_not(neg_or_zero))
    keep = b.bit_and(valid, b.bit_not(over))
    maxfrac = f.fraction_mask - (1 if f.finite_only and f.has_nan else 0)
    out_e = [b.bit_or(b.bit_and(keep, field[i]), b.bit_and(over, b.const(kmax_v, wE)[i]))
             for i in range(wE)]
    out_m = [b.bit_or(b.bit_and(keep, frac[i]), b.bit_and(over, b.const(maxfrac, wM)[i]))
             for i in range(wM)]
    return out_m + out_e + [sign]


# ------------------------------------------------------------------ reference
def fields(byte, f):
    return byte >> f.sign_bit, (byte >> f.fraction_bits) & f.exponent_mask, byte & f.fraction_mask


def to_fixed(byte, f):
    s, e, m = fields(byte, f)
    sig = m | ((e > 0) << f.fraction_bits)
    x = sig << (max(e, 1) - 1)
    return -x if s else x


def ref_finalize(X, f):
    wM = f.fraction_bits
    s, mag = int(X < 0), abs(X)
    if mag == 0:
        return s << f.sign_bit
    p = mag.bit_length() - 1
    field = p - wM + 1
    if field <= 0:
        return s << f.sign_bit
    if field > kmax(f):
        mf = f.fraction_mask - (1 if f.finite_only and f.has_nan else 0)
        return (s << f.sign_bit) | (kmax(f) << wM) | mf
    frac = (mag >> (p - wM)) & f.fraction_mask
    return (s << f.sign_bit) | (field << wM) | frac


def value(byte, f):
    s, e, m = fields(byte, f)
    if e == 0:
        v = m * 2.0 ** (1 - f.bias - f.fraction_bits)
    else:
        v = (1 + m / (1 << f.fraction_bits)) * 2.0 ** (e - f.bias)
    return -v if s else v


# ------------------------------------------------------------------ build helpers
def in_names(prefix, f):
    return ([f"{prefix}S"], [f"{prefix}E{i}" for i in range(f.exponent_bits)],
            [f"{prefix}M{i}" for i in range(f.fraction_bits)])


def build_convert(f, cls=FP8Builder):
    S, E, M = in_names("", f)
    b = cls(S + E + M)
    xs, sp = convert(b, f, S[0], E, M)
    b.stage = "output"
    b.export("X", xs)
    return b


def build_intadd(width, cls=FP8Builder):
    b = cls([f"A{i}" for i in range(width)] + [f"B{i}" for i in range(width)])
    out = sext_add(b, [f"A{i}" for i in range(width)], [f"B{i}" for i in range(width)])
    b.stage = "output"
    b.export("X", out)
    return b


def build_finalize(f, width, cls=FP8Builder):
    b = cls([f"A{i}" for i in range(width)])
    out = finalize(b, f, [f"A{i}" for i in range(width)])
    b.stage = "output"
    b.export("R", out)
    return b


def build_full_tree(f, n, cls=FP8Builder):
    names = []
    for i in range(n):
        S, E, M = in_names(f"x{i}_", f)
        names += S + E + M
    b = cls(names)
    level = []
    for i in range(n):
        S, E, M = in_names(f"x{i}_", f)
        level.append(convert(b, f, S[0], E, M)[0])
    while len(level) > 1:
        level = [sext_add(b, level[i], level[i + 1]) for i in range(0, len(level), 2)]
    out = finalize(b, f, level[0])
    return b, out


def verify(f, n=16, lanes=4096):
    random.seed(3)
    b, out = build_full_tree(f, n)
    allowed = [x for x in range(256) if fields(x, f)[1] != (f.exponent_mask if not f.finite_only else -1)
               and not (f.finite_only and f.has_nan and (x & 0x7F) == 0x7F)]
    data = [[random.choice(allowed) for _ in range(n)] for _ in range(lanes)]
    init = {b.zero: 0, b.one: (1 << lanes) - 1}
    for i in range(n):
        col = [d[i] for d in data]
        S, E, M = in_names(f"x{i}_", f)
        for name, bit in zip(M + E + S, range(8)):
            init[name] = pack([(v >> bit) & 1 for v in col], 1)[0]
    rows = execute(b.trace, init, lanes)
    got = unpack([rows[r] for r in out], lanes)
    exp = [ref_finalize(sum(to_fixed(x, f) for x in d), f) for d in data]
    return sum(g != e for g, e in zip(got, exp)), lanes


# ------------------------------------------------------------------ accuracy study
def quantize_grid(f):
    return sorted({value(x, f) for x in range(256) if f.is_normal(x & ((1 << f.sign_bit) - 1))
                   and fields(x, f)[0] == 0}), {value(x, f): x for x in range(256)
                                                if f.is_normal(x & ((1 << f.sign_bit) - 1))}


def accuracy(f, n, lanes=1500, sigma=1.0):
    """current: pairwise tree of the bit-exact generated FP ADD; kulisch: exact then one truncation."""
    random.seed(11)
    grid, enc = quantize_grid(f)

    def q(v):
        a = min(grid, key=lambda g: abs(g - abs(v)))
        return enc[-a if v < 0 else a]

    data = [[q(random.gauss(0, sigma)) for _ in range(n)] for _ in range(lanes)]
    add = fp8._build_fp8_add(f)
    level = data
    while len(level[0]) > 1:
        half = len(level[0]) // 2
        flat_a = [row[2 * i] for row in level for i in range(half)]
        flat_b = [row[2 * i + 1] for row in level for i in range(half)]
        L = len(flat_a)
        init = {add.zero: 0, add.one: (1 << L) - 1}
        for o, vals in (("A", flat_a), ("B", flat_b)):
            for i, w in enumerate(pack(vals, 8)):
                init[f"{o}{i}"] = w
        rows = execute(add.trace, init, L)
        res = unpack([rows[f"R{i}"] for i in range(8)], L)
        level = [res[r * half:(r + 1) * half] for r in range(lanes)]
    cur = [value(r[0], f) for r in level]
    exact = [sum(value(x, f) for x in d) for d in data]
    kul = [value(ref_finalize(sum(to_fixed(x, f) for x in d), f), f) for d in data]

    def rel(approx):
        return [abs(a - e) / max(abs(e), 1e-12) for a, e in zip(approx, exact)]
    return rel(cur), rel(kul)


# ------------------------------------------------------------------ main
if __name__ == "__main__":
    print("== 1. bit-exact verification (convert + 16-leaf INT tree + finalize vs reference) ==")
    for name, f in FMTS.items():
        bad, lanes = verify(f)
        print(f"  {name}: mismatches {bad}/{lanes}")

    print("\n== 2. component latency (per request chain, DDR4 CK model) ==")
    comp = {}
    for name, f in FMTS.items():
        W0 = mag_width(f) + 1
        for opt in (False, True):
            cls = Maj5Builder if opt else FP8Builder
            cv = cost(build_convert(f, cls), opt, [])[0]
            fa = cost(build_add(f, cls, "log" if opt else "onehot"), opt, [f"R{i}" for i in range(8)])[0]
            comp[(name, opt)] = (W0, cv, fa)
            print(f"  {name} {'O1-O3' if opt else 'baseline'}: W0={W0} convert {cv*TCK/1e3:5.1f} us | "
                  f"FP ADD {fa*TCK/1e3:5.1f} us | INT ADD W0 "
                  f"{cost(build_intadd(W0, cls), opt)[0]*TCK/1e3:4.1f} us")

    print("\n== 3. expected latency of reducing N FP8 values to one FP8 output (tree, per output) ==")
    print("   model: every level = move partner fragment (rows x LC-MOV) + one ADD; lanes parallel")
    for name, f in FMTS.items():
        for opt in (False, True):
            cls = Maj5Builder if opt else FP8Builder
            W0, cv, fa = comp[(name, opt)]
            for n in (32, 128, 1024):
                L = int(math.log2(n))
                cur = L * (fa + 8 * LCMOV_CK)
                k = cv
                for lvl in range(L):
                    w = W0 + lvl
                    k += cost(build_intadd(w, cls), opt)[0] + w * LCMOV_CK
                fin = cost(build_finalize(f, W0 + L, cls), opt)[0]
                k += fin
                print(f"  {name} {'O1-O3' if opt else 'base '} N={n:5}: current FP-ADD tree "
                      f"{cur*TCK/1e3:7.1f} us | Kulisch {k*TCK/1e3:7.1f} us (x{k/cur:4.2f}) "
                      f"[convert {cv*TCK/1e3:.1f}, finalize {fin*TCK/1e3:.1f}, acc rows {W0+L}]")

    print("\n== 4. vertical (output-stationary) accumulation, per operand ==")
    for name, f in FMTS.items():
        for opt in (False, True):
            cls = Maj5Builder if opt else FP8Builder
            W0, cv, fa = comp[(name, opt)]
            for n in (128, 4096):
                W = W0 + math.ceil(math.log2(n))
                step = cv + cost(build_intadd(W, cls), opt)[0]
                print(f"  {name} {'O1-O3' if opt else 'base '} N={n:5}: per operand {step*TCK/1e3:5.1f} us "
                      f"vs FP ADD {fa*TCK/1e3:5.1f} us (x{step/fa:4.2f}); acc rows {W}")

    print("\n== 5. accuracy: sum of N values ~ FP8(N(0,1)), 1500 lanes ==")
    for name, f in FMTS.items():
        for n in (32, 128):
            rc, rk = accuracy(f, n)
            q = lambda v, p: sorted(v)[int(p * (len(v) - 1))]
            print(f"  {name} N={n:4}: rel.err median/p95  current tree {q(rc,.5):.3f}/{q(rc,.95):.3f} | "
                  f"Kulisch {q(rk,.5):.3f}/{q(rk,.95):.3f}")
