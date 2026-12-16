"""Where does convert-once Kulisch spend time, and what would hypothetical circuit changes buy?

Hypothetical primitives (NOT in the accepted model; each costed explicitly):
  H1 non-destructive MAJ/NOT : operands are not overwritten -> no protective RowCopy;
                               result written to a fresh row (+5 CK per op)
  H2 masked RowCopy          : per-bitline write-enable latched from a predicate row.
                               mux(p,y,n) = load p (61 CK) + RowCopy n (61) + masked copy y (61/bit)
  H3 carry-latch bit-serial add: sense-amp carry latch; 2 row ops per bit (61 CK each)
  H4 column shift            : row-wide shift by 2^k columns in the row buffer,
                               1 op (61 CK) per row instead of (L/H) LC-MOV requests (130 CK)
"""
import math
import sys
from collections import Counter

import _paths  # noqa: F401  (sets sys.path)
import kulisch_tree as kt
from pud_operation_generator.fp8 import FP8Builder

TCK = kt.TCK
RC = 61          # RowCopy-equivalent single-destination op
H = 4            # positions per movement request (DDR4 HFF)

# ---- tag primitives emitted inside mux() and add() --------------------------------
_orig_mux = kt.mux
_orig_add = FP8Builder.add


def tagged_mux(b, p, np_, yes, no):
    st = b.stage
    b.stage = st + "|MUX"
    before = len(b.trace)
    out = _orig_mux(b, p, np_, yes, no)
    b.stage = st
    real = sum(1 for y, n in zip(yes, no) if y != n)
    b.mux_calls.append(real)
    return out


def tagged_add(self, a, c, cin=None):
    st = self.stage
    if "|ADD" in st or "|MUX" in st or not hasattr(self, "add_bits"):
        return _orig_add(self, a, c, cin)
    self.stage = st + "|ADD"
    out = _orig_add(self, a, c, cin)
    self.stage = st
    self.add_bits.append(len(a))
    return out


kt.mux = tagged_mux
FP8Builder.add = tagged_add


class TB(FP8Builder):
    def __init__(self, names):
        super().__init__(names)
        self.mux_calls, self.add_bits = [], []


def costs(b):
    tr = [p for p in b.trace if "output" not in p.stage]
    base = sum(kt.prim_ck(p) + 1 for p in tr)
    by_op = Counter()
    for p in tr:
        by_op[p.op] += kt.prim_ck(p) + 1
    by_part = Counter()
    for p in tr:
        part = "mux" if "|MUX" in p.stage else "add" if "|ADD" in p.stage else "other"
        by_part[part] += kt.prim_ck(p) + 1

    def ck(p, h1):
        if h1:
            if p.op == "RowCopy":
                return 0
            return kt.prim_ck(p) + 5 + 1
        return kt.prim_ck(p) + 1

    out = {"base": base}
    for h1 in (False, True):
        for h2 in (False, True):
            for h3 in (False, True):
                c = 0
                for p in tr:
                    if h2 and "|MUX" in p.stage:
                        continue
                    if h3 and "|ADD" in p.stage:
                        continue
                    c += ck(p, h1)
                if h2:
                    c += sum(RC + RC + RC * bits for bits in b.mux_calls)
                if h3:
                    c += sum(2 * RC * w for w in b.add_bits)
                out[(h1, h2, h3)] = c
    return out, by_op, by_part


def build(kind, f, w=None):
    if kind == "convert":
        S, E, M = kt.in_names("", f)
        b = TB(S + E + M)
        kt.convert(b, f, S[0], E, M)
    elif kind == "add":
        b = TB([f"A{i}" for i in range(w)] + [f"B{i}" for i in range(w)])
        kt.sext_add(b, [f"A{i}" for i in range(w)], [f"B{i}" for i in range(w)])
    else:
        b = TB([f"A{i}" for i in range(w)])
        kt.finalize(b, f, [f"A{i}" for i in range(w)])
    return b


def us(c):
    return c * TCK / 1e3


if __name__ == "__main__":
    for name, f in kt.FMTS.items():
        W0 = kt.mag_width(f) + 1
        L0, levels = 128, 5              # 128 elements -> H=4 residuals in one mat
        print(f"\n################ {name.upper()}  (N=128 in one mat -> {H} residuals; W0={W0})")
        comps = {"convert": build("convert", f)}
        for lvl in range(levels):
            comps[f"add{lvl}"] = build("add", f, W0 + lvl)
        comps["finalize"] = build("finalize", f, W0 + levels + 2)  # 2 more levels if PuD finishes
        res = {k: costs(b) for k, b in comps.items()}

        print("  -- where the time goes (baseline primitives) --")
        for k in ("convert", "add0", "finalize"):
            c, by_op, by_part = res[k]
            tot = c["base"]
            print(f"  {k:9} {us(tot):6.1f} us | RowCopy {100*by_op['RowCopy']/tot:4.1f}% "
                  f"MAJ {100*(by_op['TRA']+by_op['5RA'])/tot:4.1f}% "
                  f"NOT/NOT_COPY {100*(by_op['NOT']+by_op['NOT_COPY'])/tot:4.1f}% | "
                  f"in mux {100*by_part['mux']/tot:4.1f}% in add {100*by_part['add']/tot:4.1f}%")

        def move(h4):
            tot = 0
            for lvl in range(levels):
                w = W0 + lvl
                cols = L0 >> (lvl + 1)
                tot += w * RC if h4 else (cols // H) * w * kt.LCMOV_CK
            return tot

        def total(key, h4, fin):
            c = res["convert"][0][key] + sum(res[f"add{l}"][0][key] for l in range(levels))
            c += move(h4)
            if fin:
                c += res["finalize"][0][key]
            return c

        from pred_opt import build_add as pb
        fa = kt.cost(pb(f))[0]
        cur = levels * fa + sum((L0 >> (l + 1)) // H * 8 * kt.LCMOV_CK for l in range(levels))
        print(f"  -- reduction phase (convert + 5 levels [+ finalize]); current FP-ADD tree = "
              f"{us(cur):.0f} us --")
        print(f"     {'variant':38} {'GPU finalize':>14} {'PuD finalize':>14}")
        for label, key, h4 in (
            ("baseline primitives", "base", False),
            ("H1 non-destructive MAJ", (True, False, False), False),
            ("H2 masked RowCopy (mux)", (False, True, False), False),
            ("H3 carry-latch add", (False, False, True), False),
            ("H4 column shift (movement)", "base", True),
            ("H1+H2", (True, True, False), False),
            ("H1+H2+H4", (True, True, False), True),
            ("H2+H3+H4", (False, True, True), True),
            ("H1+H2+H3+H4", (True, True, True), True),
        ):
            k = key
            a, b2 = total(k, h4, False), total(k, h4, True)
            print(f"     {label:38} {us(a):7.0f} us x{a/cur:4.2f} {us(b2):7.0f} us x{b2/cur:4.2f}")
        mv = move(False)
        print(f"     (movement alone, baseline: {us(mv):.0f} us; with H4: {us(move(True)):.1f} us)")
