"""Column-internal Kulisch step  acc' = acc + to_fixed(p)  (p = FP8 product byte), built on
(a) the original prototype (convert with MAJ muxes + conditional two's complement, then sext add),
(b) the same restructured dataflow with masked primitives emulated by MAJ muxes (no new HW),
(c) masked primitives (LDM/LDMN/MCOPY, hypothetical).

Restructured dataflow (b, c):
  normal = OR(E)                 mask-OR into a flag row
  e0'    = normal ? E0 : 1       e' = max(e, 1)
  special zeroing on the inputs  (E5M2: E all ones; E4M3: S.1111.111) -> shifted value is 0
  in-place left log shifter by e' over the significand rows (only possibly-nonzero rows written)
  X ^= S                         NOT + MCOPY per row (mask S)
  acc' = acc + sext(X) + S       the two's-complement +1 is the carry-in of the accumulate add
Verified exhaustively over all 256 product bytes x random accumulators.
"""
import random
import sys

import _paths  # noqa: F401  (sets sys.path)
import kulisch_tree as kt
import masked_fpadd as mf
import masked_split as ms
import pred_opt as po
from pud_operation_generator import fp8
from pud_operation_generator.core import pack, unpack
from pud_operation_generator.fp8 import FP8Builder


def build_step_masked(f, wacc, cls=mf.MB):
    wM, wE = f.fraction_bits, f.exponent_bits
    P = [f"P{i}" for i in range(8)]                 # LSB-first: fraction, exponent, sign
    ACC = [f"A{i}" for i in range(wacc)]
    b = cls(ACC + P)
    b.constants = {b.zero: 0, b.one: 1}
    M, E, S = P[:wM], P[wM:wM + wE], P[f.sign_bit]
    zero, one = b.zero, b.one

    b.stage = "K.1 normal/e'"
    normal = b.copy(zero)
    for r in E:
        b.ldm(r); b.mcopy(one, normal)
    e0 = b.copy(one)
    b.ldm(normal); b.mcopy(E[0], e0)
    e = [e0] + E[1:]

    b.stage = "K.2 significand + specials"
    x = [b.copy(r) for r in M] + [b.copy(normal)]
    if not f.finite_only:
        sp_bits = E
    elif f.has_nan:
        sp_bits = E + M
    else:
        sp_bits = []
    if sp_bits:
        sp = b.copy(one)
        for r in sp_bits:
            b.ldm(r, inv=True); b.mcopy(zero, sp)      # AND via clearing on any zero bit
        b.ldm(sp)
        for r in x:
            b.mcopy(zero, r)

    b.stage = "K.3 log shift"
    L = wM + 1 + (1 << wE) - 1
    X = x + [b.copy(zero) for _ in range(L - len(x))]
    top = wM                                         # highest possibly-nonzero row
    for i in range(wE):
        k = 1 << i
        b.ldm(e[i])
        new_top = min(L - 1, top + k)
        for j in range(new_top, -1, -1):
            src = X[j - k] if j - k >= 0 else zero
            src_nz = j - k >= 0 and j - k <= top
            if not src_nz and j > top:
                continue                             # both zero: nothing to write
            b.mcopy(src if src_nz else zero, X[j])
        top = new_top
    W = kt.mag_width(f)
    x = X[1:W + 1]                                   # bit 0 always zero

    b.stage = "K.4 X ^= S"
    inv = [b.inv_temp(b.copy(r)) for r in x]
    b.ldm(S)
    for r, n in zip(x, inv):
        b.mcopy(n, r)
    xs = x + [S] * (wacc - W)                        # sign extension: (0 ^ S) = S

    b.stage = "K.5 acc + X + S"
    out = b.add(ACC, xs, cin=S)[:wacc]
    b.stage = "output"
    b.export("R", out)
    return b


def build_step_orig(f, wacc):
    wM, wE = f.fraction_bits, f.exponent_bits
    P = [f"P{i}" for i in range(8)]
    ACC = [f"A{i}" for i in range(wacc)]
    b = FP8Builder(ACC + P)
    b.constants = {b.zero: 0, b.one: 1}
    xs, _ = kt.convert(b, f, P[f.sign_bit], P[wM:wM + wE], P[:wM])
    cx = xs + [xs[-1]] * (wacc - len(xs))
    out = b.add(ACC, cx)[:wacc]
    b.stage = "output"
    b.export("R", out)
    return b


def check(b, f, wacc, trace, lanes_acc=64):
    random.seed(5)
    ps = [p for p in range(256) for _ in range(lanes_acc)]
    accs = [random.randrange(1 << wacc) for _ in ps]
    lanes = len(ps)
    init = {b.zero: 0, b.one: (1 << lanes) - 1}
    for i, w in enumerate(pack(ps, 8)):
        init[f"P{i}"] = w
    for i, w in enumerate(pack(accs, wacc)):
        init[f"A{i}"] = w
    rows = mf.execute(trace, init, lanes, set(b.inputs) | {b.zero, b.one})
    got = unpack([rows[r] for r in b.outputs["R"]], lanes)
    mask = (1 << wacc) - 1

    def special(p):
        e = (p >> f.fraction_bits) & f.exponent_mask
        if not f.finite_only:
            return e == f.exponent_mask
        return f.has_nan and (p & 0x7F) == 0x7F
    exp = [(a + (0 if special(p) else kt.to_fixed(p, f))) & mask for p, a in zip(ps, accs)]
    return got == exp


def ck(trace, m_ck=61):
    return mf.trace_ck(trace, m_ck)[0]


if __name__ == "__main__":
    import math
    for name, f in (("e4m3", fp8.E4M3), ("e5m2", fp8.E5M2)):
        for N in (128, 2048):
            wacc = kt.mag_width(f) + 1 + math.ceil(math.log2(N))
            o = build_step_orig(f, wacc)
            m = build_step_masked(f, wacc)
            n = build_step_masked(f, wacc, cls=ms.NoHW)
            res = []
            for label, b in (("orig", o), ("noHW", n), ("masked", m)):
                pr = set(b.inputs) | {b.zero, b.one}
                # NoHW rewrites rows: it needs the transitive dead-copy renaming (copy_opt_fixed).
                opt = po.copy_opt_fixed if label == "noHW" else po.copy_opt
                t = mf.pw.merge_window(opt(b.trace, pr, b.outputs["R"], True, False), 16)
                ok = check(b, f, wacc, t)
                t = [p for p in t if "output" not in p.stage]
                res.append(f"{label}: exact={ok} {ck(t)*mf.TCK/1e3:.1f} us"
                           + (f" (M=80 {ck(t,80)*mf.TCK/1e3:.1f}, M=100 {ck(t,100)*mf.TCK/1e3:.1f})"
                              if label == "masked" else ""))
            print(f"{name} W={wacc}: " + " | ".join(res))
