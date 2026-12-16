"""Cost of LogFlex-style LNS arithmetic on PuD (repo Builder primitives, DDR4 CK model).

LNS8 value = (-1)^s * 2^L, L fixed point with I integer and F fraction bits (I+F = 7).
  MUL : s = sA xor sB ; L = LA + LB                         (fixed-point add)
  ADD (LogFlex direct LNS addition, eq. 5/6):
        max(LA,LB) + log2(1 +/- 2^-I(d) * 2^-F(d)),  d = |LA-LB|
        2^-F(d) : LUT_Frac (paper: 32 entries) ; log2(1+x): LUT_Log (paper: 256 entries + interp.)
  HYB : LNS MUL, then LNS -> linear fixed point once (2^f LUT + shift by integer part),
        then the convert-once Kulisch integer reduction tree.
A table lookup on bit-serial SIMD data is a data-dependent select: every output bit is an
OR of decoded index minterms (implemented below with a 2-level predecoder).
Costs are estimates; LNS circuits here are structural cost models, not verified arithmetic
(except the LUT and adders, which are the generic repo/prototype circuits).
"""
import math
import sys

import _paths  # noqa: F401  (sets sys.path)
import kulisch_tree as kt
from pud_operation_generator.fp8 import FP8Builder
from pred_opt import build_add as fp_add

TCK = kt.TCK
LCMOV = kt.LCMOV_CK
H = 4


def ck(b):
    return sum(kt.prim_ck(p) + 1 for p in b.trace if "output" not in p.stage)


def us(c):
    return c * TCK / 1e3


def lut(b, idx, table, m):
    """Generic LUT: idx rows (LSB first), table of ints, m output bits."""
    k = len(idx)
    lo_n = k // 2
    nidx = [b.bit_not(r) for r in idx]
    lit = lambda i, v: idx[i] if (v >> i) & 1 else nidx[i]

    def minterms(bits):
        out = {}
        for v in range(1 << len(bits)):
            terms = [lit(i, v >> n & 1 and 1 << i or 0) if False else
                     (idx[i] if (v >> n) & 1 else nidx[i]) for n, i in enumerate(bits)]
            out[v] = terms[0] if len(terms) == 1 else b.reduce_and(terms)
        return out
    lo = minterms(list(range(lo_n))) if lo_n else {0: b.one}
    hi = minterms(list(range(lo_n, k)))
    mt = {}
    for v in range(1 << k):
        l, h = lo[v & ((1 << lo_n) - 1)], hi[v >> lo_n]
        mt[v] = h if l == b.one else b.bit_and(l, h)
    out = []
    for j in range(m):
        ones = [mt[v] for v in range(1 << k) if (table[v] >> j) & 1]
        zeros = [mt[v] for v in range(1 << k) if not (table[v] >> j) & 1]
        if not ones:
            out.append(b.zero)
        elif not zeros:
            out.append(b.one)
        elif len(ones) <= len(zeros):
            out.append(b.reduce_or(ones))
        else:
            out.append(b.bit_not(b.reduce_or(zeros)))
    return out


def mux(b, p, np_, yes, no):
    return kt.mux(b, p, np_, yes, no)


def log_shift_right(b, x, amt):
    for i, a in enumerate(amt):
        k = 1 << i
        src = x[k:] + [b.zero] * k
        x = mux(b, a, b.bit_not(a), src, x)
    return x


def log_shift_left(b, x, amt, width):
    x = x + [b.zero] * (width - len(x))
    for i, a in enumerate(amt):
        k = 1 << i
        src = ([b.zero] * k + x)[:width]
        x = mux(b, a, b.bit_not(a), src, x)
    return x


# ---------------- operations ----------------
def lns_mul(bits=7):
    a = [f"A{i}" for i in range(bits)]
    c = [f"B{i}" for i in range(bits)]
    b = FP8Builder(a + c + ["SA", "SB"])
    b.bit_xor("SA", "SB")
    kt.sext_add(b, a, c)                           # L = LA + LB (signed, bits+1)
    return ck(b)


def lns_add(I=4, F=3, frac_lut_bits=5, log_lut_bits=8, out=8):
    """LogFlex direct LNS addition; interpolation multiply omitted (lower bound)."""
    w = I + F
    a = [f"A{i}" for i in range(w)]
    c = [f"B{i}" for i in range(w)]
    b = FP8Builder(a + c + ["SA", "SB"])
    d = b.add(a + [a[-1]], [b.bit_not(r) for r in c + [c[-1]]], cin=b.one)[: w + 1]
    neg = d[-1]
    nneg = b.bit_not(neg)
    mx = mux(b, neg, nneg, c, a)                    # max(LA, LB)
    mag = b.conditional_twos_complement(d, neg)[:w]
    fr, ip = mag[:F], mag[F:]
    fidx = (fr + [b.zero] * frac_lut_bits)[:frac_lut_bits]
    t = lut(b, fidx, [round(2 ** (-(v / (1 << frac_lut_bits))) * (1 << out)) & ((1 << out) - 1)
                      for v in range(1 << frac_lut_bits)], out)      # 2^-F in [0.5,1)
    t = log_shift_right(b, t + [b.one], ip)          # * 2^-I
    sub = b.bit_xor("SA", "SB")                      # 1 + x  or  1 - x
    t2 = b.conditional_twos_complement(t + [b.zero], sub)
    one = b.const(1 << out, out + 2)
    xv = b.add(one, (t2 + [t2[-1]])[: out + 2])[: out + 2]
    idx = xv[out + 1 - log_lut_bits: out + 1]       # top bits of x in [0, 2)
    lg = lut(b, idx, [max(0, int(round(math.log2(max(v / (1 << (log_lut_bits - 1)), 0.1)) * (1 << F))))
                      & ((1 << (F + 1)) - 1) for v in range(1 << log_lut_bits)], F + 1)
    b.add(mx + [mx[-1]], (lg + [b.zero] * (w + 1))[: w + 1])
    # sign of result: sign of larger operand
    b.bit_or(b.bit_and(neg, "SB"), b.bit_and(nneg, "SA"))
    return ck(b)


def lns_to_fixed(ip_bits=5, F=3, m=6, guard=0):
    """product L (ip_bits signed-free integer offset + F frac) -> two's complement fixed point."""
    L = [f"L{i}" for i in range(ip_bits + F)]
    b = FP8Builder(L + ["S"])
    fr, ip = L[:F], L[F:]
    sig = lut(b, fr, [round(2 ** (v / (1 << F)) * (1 << (m - 1))) & ((1 << m) - 1) for v in range(1 << F)], m)
    sig = sig[:m - 1] + [b.one]                      # implicit leading 1 of 2^f in [1,2)
    W = (1 << ip_bits) + m
    x = log_shift_left(b, sig, ip, W)
    b.conditional_twos_complement(x + [b.zero], "S")
    return ck(b), W + 1


def int_add(w):
    return ck(kt.build_intadd(w)) if False else ck(_intadd(w))


def _intadd(w):
    a, c = [f"A{i}" for i in range(w)], [f"B{i}" for i in range(w)]
    b = FP8Builder(a + c)
    kt.sext_add(b, a, c)
    return b


def tree_cost(add_ck_of_width, w0, grow, n=128):
    """IntraMatFirst-like: n lanes in one mat -> H residuals; movement (L/H)*w LC-MOV."""
    tot, w, valid = 0, w0, n
    while valid > H:
        half = valid // 2
        tot += (half // H) * w * LCMOV + add_ck_of_width(w)
        w += grow
        valid = half
    return tot


if __name__ == "__main__":
    print("== operation latency (one op, all lanes in parallel) ==")
    fp_mul = ck(kt.fp8.build_e4m3_mul.__wrapped__() if hasattr(kt.fp8.build_e4m3_mul, "__wrapped__")
                else kt.fp8.build_e4m3_mul())
    e4_add = ck(fp_add(kt.fp8.E4M3))
    lm = lns_mul()
    la = lns_add()
    la_small = lns_add(frac_lut_bits=3, log_lut_bits=5)
    conv_fp, W_fp = ck(kt.build_convert(kt.fp8.E4M3)), kt.mag_width(kt.fp8.E4M3) + 1
    print(f"  FP8 E4M3 MUL                     {us(fp_mul):6.1f} us")
    print(f"  LNS8 MUL (xor + 7-bit add)       {us(lm):6.1f} us")
    print(f"  FP8 E4M3 ADD                     {us(e4_add):6.1f} us")
    print(f"  LNS8 direct ADD, paper LUTs (32/256, no interp.) {us(la):6.1f} us")
    print(f"  LNS8 direct ADD, small LUTs (8/32, no interp.)   {us(la_small):6.1f} us")
    for ipb, F, m in ((4, 3, 5), (5, 3, 5), (4, 4, 6)):
        c, W = lns_to_fixed(ipb, F, m)
        print(f"  LNS->fixed (int span 2^{ipb}, F={F}, sig {m}b) W={W:2}: {us(c):6.1f} us "
              f"(vs FP8 E4M3 convert {us(conv_fp):.1f} us, W={W_fp})")

    print("\n== GEMV reduction of N=128 products in one mat -> 4 residuals (DDR4, CK model) ==")
    fp_tree = tree_cost(lambda w: e4_add, 8, 0)
    kul_tree = conv_fp + tree_cost(int_add, W_fp, 1)
    lns_direct = tree_cost(lambda w: la, 8, 0)
    c, W = lns_to_fixed(4, 3, 5)
    lns_hyb = c + tree_cost(int_add, W, 1)
    rows = [("FP8 E4M3: FP MUL + FP ADD tree (current)", fp_mul, fp_tree),
            ("FP8 E4M3: FP MUL + convert-once Kulisch", fp_mul, kul_tree),
            ("LNS8: LNS MUL + direct LNS ADD tree (LogFlex)", lm, lns_direct),
            ("LNS8: LNS MUL + LNS->fixed + INT tree (hybrid)", lm, lns_hyb)]
    base = fp_mul + fp_tree
    for name, mul, red in rows:
        print(f"  {name:48} MUL {us(mul):5.1f} + reduction {us(red):6.1f} = {us(mul+red):6.1f} us "
              f"(x{(mul+red)/base:4.2f})")
