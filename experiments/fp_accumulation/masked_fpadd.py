"""FP ADD rebuilt around a hypothetical masked-write substrate, verified bit-exact against the
repo generator over ALL input pairs, costed with the DDR4 CK model (+1 CK/request offset).

Hypothetical primitives (NOT in the accepted model):
  LDM(src)        mask latch <- row src            (RowCopy into the mask row)       61 CK
  LDMN(src)       mask latch <- NOT row src        (NOT_COPY-like)                   104 CK
  MCOPY(src,dst)  dst <- src in lanes with mask=1; other lanes keep dst              M CK (61/80/100)

Dataflow (same semantics as fp8._build_fp8_add: hidden 1 always, bounded alignment, truncation,
no special-value handling, exponent wraps mod 2^E, zero result -> +0 with exponent 0):
  1 ge = |L| >= |R|          carry-only comparator over E+F bits (TRA per bit, no sums)
  2 swap under mask ge       big/small fraction, big/small exponent, sign of big
  3 |d| = e_big - e_small    unsigned E-bit subtract (always >= 0)
  4 align small              in-place log shifter, one LDM + (F+1) MCOPY per stage, saturation
  5 eff = sL xor sR          NOT + LDMN + MCOPY
  6 X = small xor eff        NOT + MCOPY per row (mask eff)
  7 m = big + X + eff        aw-bit add; result is never negative (big >= small) -> no final negate
  8 normalize by overwrite   for lead L = 0..aw-1: LDM(m[L]); MCOPY fraction/exp-delta/zero-flag
                             (later L overwrite earlier ones -> leading one wins; no predicates)
  9 exp = e_big + delta      E-bit add; zero flag masks exponent and sign
"""
import sys
from collections import Counter
from itertools import combinations

import _paths  # noqa: F401  (sets sys.path)
import pred_opt as po
from pud_operation_generator import fp8
from pud_operation_generator.core import Primitive, pack, unpack
from pud_operation_generator.fp8 import FP8Builder

TCK = 0.833
NEWOPS = ("LDM", "LDMN", "MCOPY")


def prim_ck(p, m_ck):
    if p.op == "LDM":
        return 61
    if p.op == "LDMN":
        return 104
    if p.op == "MCOPY":
        return m_ck
    return po.prim_ck(p) + 1


def trace_ck(trace, m_ck):
    t = [p for p in trace if "output" not in p.stage]
    return sum(prim_ck(p, m_ck) for p in t), len(t)


# --------------------------------------------------------------------------- executor
def execute(trace, initial, lanes, protected):
    full = (1 << lanes) - 1
    rows, mask = dict(initial), None
    for p in trace:
        op, rr = p.op, p.rows
        if op in ("RowCopy", "NOT_COPY"):
            v = rows[rr[0]]
            if op == "NOT_COPY":
                v ^= full
                rows[rr[0]] = v
            for d in rr[1:]:
                rows[d] = v
        elif op == "NOT":
            rows[rr[0]] ^= full
        elif op in ("TRA", "5RA"):
            old = [rows[r] for r in rr]
            v = 0
            for g in combinations(old, len(old) // 2 + 1):
                t = full
                for w in g:
                    t &= w
                v |= t
            for r in rr:
                rows[r] = v
        elif op == "LDM":
            mask = rows[rr[0]]
        elif op == "LDMN":
            mask = rows[rr[0]] ^ full
        elif op == "MCOPY":
            s, d = rr
            rows[d] = (rows[s] & mask) | (rows[d] & ~mask & full)
        else:
            raise AssertionError(op)
    assert all(rows[r] == initial[r] for r in protected), "protected row changed"
    return rows


# --------------------------------------------------------------------------- builder
class MB(FP8Builder):
    def ldm(self, r, inv=False):
        self.emit("LDMN" if inv else "LDM", r)

    def mcopy(self, s, d):
        self.emit("MCOPY", s, d)

    def fresh_copy(self, src):
        return self.copy(src)

    def inv_temp(self, r):          # r is a dead temp: invert in place
        self.emit("NOT", r)
        return r


def build_masked(format_):
    b = MB([f"{o}{i}" for o in "AB" for i in range(format_.total_bits)])
    b.width, b.constants = format_.total_bits, {b.zero: 0, b.one: 1}
    E, F = format_.exponent_bits, format_.fraction_bits
    aw = F + 2
    L = [f"A{i}" for i in range(format_.total_bits)]
    R = [f"B{i}" for i in range(format_.total_bits)]
    zero, one = b.zero, b.one
    sb = format_.sign_bit

    # 1. ge = |L| >= |R| : carry of L + ~R + 1 over E+F bits, carry-only (MAJ chain)
    b.stage = "M.1 compare"
    c = b.copy(one)
    for i in range(E + F):
        nb = b.inv_temp(b.copy(R[i]))
        a = b.copy(L[i])
        b.emit("TRA", a, nb, c)       # a, nb, c all dead temps -> no protective copies
        c = a
    ge = c

    # 2. swap under mask ge
    b.stage = "M.2 swap"
    b.ldm(ge)

    def sel(yes, no):                 # ge ? yes : no  into a fresh row
        d = b.copy(no)
        b.mcopy(yes, d)
        return d
    big_f = [sel(L[i], R[i]) for i in range(F)]
    small_f = [sel(R[i], L[i]) for i in range(F)]
    e_big = [sel(L[F + i], R[F + i]) for i in range(E)]
    e_small = [sel(R[F + i], L[F + i]) for i in range(E)]
    s_big = sel(L[sb], R[sb])

    # 3. |d| = e_big - e_small (unsigned, >= 0)
    b.stage = "M.3 |d|"
    ns = [b.inv_temp(r) for r in e_small]
    mag = b.add(e_big, ns, cin=one)[:E]

    # 4. align small: in-place log shifter over the F+1 real rows (top row is constant 0)
    b.stage = "M.4 align"
    sh = small_f + [b.copy(one)]              # rows 0..F ; row F+1 == zero constant
    st = max(1, F.bit_length())               # shifts 0..2^st-1 >= F ; larger -> saturate
    st = min(st, E)

    def row(j):
        return sh[j] if j <= F else zero
    for i in range(st):
        k = 1 << i
        b.ldm(mag[i])
        for j in range(F + 1):                # ascending: source j+k not yet overwritten
            b.mcopy(row(j + k), sh[j])
    hi = mag[st:]
    if hi:
        per_bit = len(hi) * (1 + (F + 1))
        flag_way = 1 + 2 * len(hi) + 1 + (F + 1)
        if len(hi) == 1 or per_bit <= flag_way:
            for h in hi:
                b.ldm(h)
                for j in range(F + 1):
                    b.mcopy(zero, sh[j])
        else:
            flag = b.copy(zero)
            for h in hi:
                b.ldm(h)
                b.mcopy(one, flag)
            b.ldm(flag)
            for j in range(F + 1):
                b.mcopy(zero, sh[j])

    # 5. eff = sL xor sR
    b.stage = "M.5 eff"
    eff = b.inv_temp(b.copy(L[sb]))           # ~sL
    b.ldm(R[sb], inv=True)                    # mask = ~sR
    b.mcopy(L[sb], eff)                       # sR=0 -> sL ; sR=1 -> ~sL

    # 6. X = small xor eff  (in place)
    b.stage = "M.6 cond-invert"
    inv = [b.inv_temp(b.copy(r)) for r in sh]
    b.ldm(eff)
    for r, n in zip(sh, inv):
        b.mcopy(n, r)
    X = sh + [eff]                            # aw bits: top constant 0 xor eff = eff

    # 7. m = big + X + eff over aw bits (never negative, < 2^aw)
    b.stage = "M.7 add"
    m = b.add(big_f + [one, zero], X, cin=eff)[:aw]

    # 8. normalize by priority overwrite
    b.stage = "M.8 normalize"
    frac = [b.copy(zero) for _ in range(F)]
    ed = [b.copy(zero) for _ in range(E)]
    zf = b.copy(one)
    possible = {r: {zero} for r in frac + ed}  # symbolic sources a row may hold
    possible[zf] = {one}
    for lead in range(aw):
        b.ldm(m[lead])
        writes = [(m[lead - F + i] if lead - F + i >= 0 else zero, frac[i]) for i in range(F)]
        delta = (lead - F) % (1 << E)
        writes += [(one if (delta >> k) & 1 else zero, ed[k]) for k in range(E)]
        writes.append((zero, zf))
        for src, dst in writes:
            if possible[dst] == {src}:
                continue                      # every lane already holds this source
            b.mcopy(src, dst)
            possible[dst] = possible[dst] | {src}

    # 9. exponent, zero handling
    b.stage = "M.9 exponent"
    ex = b.add(e_big, ed)[:E]
    b.ldm(zf)
    for r in ex + [s_big]:
        b.mcopy(zero, r)
    b.stage = "ADD output"
    b.export("R", frac + ex + [s_big])
    return b


# --------------------------------------------------------------------------- O3 for new ops
from collections import defaultdict
def merge_window(trace, win):
    """multi-destination merge, but hoist a copy at most `win` primitives earlier."""
    trace = list(trace)
    last_write, first_ref = {}, {}
    for i, p in enumerate(trace):
        for r in rw(p)[1]:
            last_write[r] = i
        for r in p.rows:
            first_ref.setdefault(r, i)
    anchor, extra, drop = {}, defaultdict(list), set()
    for i, p in enumerate(trace):
        if p.op != "RowCopy" or "output" in p.stage:
            continue
        s = p.rows[0]
        if last_write.get(s, -1) >= i:
            continue
        j = anchor.get(s)
        if j is not None and i - j <= win and all(first_ref[d] == i for d in p.rows[1:]):
            extra[j].extend(p.rows[1:]); drop.add(i)
        else:
            anchor[s] = i
    return [Primitive(p.op, p.rows + tuple(extra[i]), p.stage) if i in extra else p
            for i, p in enumerate(trace) if i not in drop]



class _PW:
    pass
pw = _PW()
pw.merge_window = merge_window
def rw(p):
    if p.op in ("LDM", "LDMN"):
        return p.rows, ()
    if p.op == "MCOPY":
        return p.rows, p.rows[1:]
    if p.op == "RowCopy":
        return p.rows[:1], p.rows[1:]
    if p.op == "NOT_COPY":
        return p.rows[:1], p.rows
    return p.rows, p.rows


po.reads_writes = rw


def outputs(b, trace, f, protected):
    n = f.total_bits
    lanes = 1 << (2 * n)
    init = {b.zero: 0, b.one: (1 << lanes) - 1}
    for o, vals in (("A", [x & ((1 << n) - 1) for x in range(lanes)]),
                    ("B", [x >> n for x in range(lanes)])):
        for i, w in enumerate(pack(vals, n)):
            init[f"{o}{i}"] = w
    rows = execute(trace, init, lanes, protected)
    return unpack([rows[r] for r in b.outputs["R"]], lanes)


if __name__ == "__main__":
    for name in ("e2m1", "e5m2", "e4m3"):
        f = po.FORMATS[name]
        ref = fp8._build_fp8_add(f)
        prot_ref = set(ref.inputs) | {ref.zero, ref.one}
        ref_out = outputs(ref, ref.trace, f, prot_ref)
        # sanity: the generator trace matches the scalar reference
        n = f.total_bits
        scal = [fp8.fp8_add_reference(x & ((1 << n) - 1), x >> n, f) for x in range(1 << 2 * n)]
        base, _ = po.trace_ck(ref.trace)
        o = po.build_add(f, po.Maj5Builder, "log")
        t_o = pw.merge_window(po.copy_opt(o.trace, set(o.inputs) | {o.zero, o.one},
                                          o.outputs["R"], True, False), 16)
        o_ck, _ = po.trace_ck(t_o)
        fit = [(i, r["encoding"]) for i, r in enumerate(scal) if r["fields_fit"]]
        ref_ok = all(ref_out[i] == e for i, e in fit)
        print(f"\n=== {name.upper()} ADD: generator {base*TCK/1e3:.1f} us "
              f"(generator==scalar ref on {len(fit)}/{len(scal)} fields_fit pairs: {ref_ok}); "
              f"O1+O2+O3 {o_ck*TCK/1e3:.1f} us")
        b = build_masked(f)
        prot = set(b.inputs) | {b.zero, b.one}
        t3 = pw.merge_window(po.copy_opt(b.trace, prot, b.outputs["R"], True, False), 16)
        for label, tr in (("masked", b.trace), ("masked+O3", t3)):
            out = outputs(b, tr, f, prot)
            ok = out == ref_out and all(out[i] == e for i, e in fit)
            live = po.peak_live([p for p in tr if "output" not in p.stage], prot)
            ops = Counter(p.op for p in tr if "output" not in p.stage)
            res = []
            for m_ck in (61, 80, 100):
                c, cnt = trace_ck(tr, m_ck)
                res.append(f"M={m_ck}: {c*TCK/1e3:5.1f} us (x{base/c:4.2f})")
            print(f"  {label:10} bit-exact={ok}  {cnt} prims  peak live {live}  " + "  ".join(res))
            print(f"             ops {dict(ops)}")
        # stage breakdown at M=80 for the O3 version
        st = Counter()
        for p in t3:
            if "output" not in p.stage:
                st[p.stage.split()[0] + " " + p.stage.split()[1]] += prim_ck(p, 80)
        tot = sum(st.values())
        print("  breakdown (masked+O3, M=80): " + ", ".join(
            f"{k} {v*TCK/1e3:.1f}us({100*v/tot:.0f}%)" for k, v in st.items()))
