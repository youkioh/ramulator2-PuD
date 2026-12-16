"""Candidate fixes for the FP ADD predication bottleneck, verified bit-exact against the
current generator trace over ALL input pairs, costed with the validated DDR4 CK model.

 O1  MAJ5 reductions:   OR3 = MAJ5(a,b,c,1,1), AND3 = MAJ5(a,b,c,0,0) in reduce/case_select
 O2  log-shifter alignment instead of one-hot predicates + (2F+3)-way case_select
 O3  copy optimisation (trace post-pass): drop copies of dead temporaries, merge copies of
     the same source into one multi-destination RowCopy (56+5k CK instead of 61k CK)
"""
import sys
from collections import Counter, defaultdict

import _paths  # noqa: F401  (sets sys.path)
from pud_operation_generator import fp8
from pud_operation_generator.core import Primitive, execute, pack, unpack
from pud_operation_generator.fp8 import FP8Builder, _leading_bit_predicates

TCK = 0.833
FORMATS = {"e2m1": fp8.E2M1, "e4m3": fp8.E4M3, "e5m2": fp8.E5M2}


def prim_ck(p):
    if p.op == "RowCopy":
        return 56 + 5 * (len(p.rows) - 1)
    if p.op == "NOT_COPY":
        return 104
    return {"TRA": 66, "5RA": 76, "NOT": 99}[p.op]


def trace_ck(trace):  # +1 CK/request = observed Ramulator offset; exports are lowered away
    t = [p for p in trace if "output" not in p.stage]
    return sum(prim_ck(p) + 1 for p in t), len(t)


# ---------------- O1: MAJ5-based 3-input reductions ----------------
class Maj5Builder(FP8Builder):
    def _reduce(self, bits, const):
        bits = list(bits)
        if not bits:
            raise ValueError
        while len(bits) > 1:
            if len(bits) >= 3:
                a, b, c = bits[:3]
                bits = [self.majority([a, b, c, const, const])] + bits[3:]
            else:
                bits = [self.majority([bits[0], bits[1], const])]
        return bits[0]

    def reduce_or(self, bits):
        return self._reduce(bits, self.one)

    def reduce_and(self, bits):
        return self._reduce(bits, self.zero)


# ---------------- shared helpers ----------------
def mux_bits(b, p, np_, yes, no):
    """per-bit select with ONE shared NOT(p) (generator's select() recomputes it per bit)."""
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


def build_add(format_, cls=FP8Builder, align="onehot"):
    """Copy of fp8._build_fp8_add with a switchable ADD.1-2 alignment implementation."""
    orig_cls = fp8.FP8Builder
    fp8.FP8Builder = cls
    try:
        b = fp8._new_builder(format_)
    finally:
        fp8.FP8Builder = orig_cls
    left, right = ([f"{o}{i}" for i in range(format_.total_bits)] for o in "AB")
    E, F = format_.exponent_bits, format_.fraction_bits
    lexp, rexp = left[F:format_.sign_bit], right[F:format_.sign_bit]
    zero, one = b.zero, b.one
    aw = F + 2
    full_left = left[:F] + [one, zero]
    full_right = right[:F] + [one, zero]

    b.stage = "ADD.1: exponent difference"
    diff = b.add(lexp + [zero], [b.bit_not(r) for r in rexp + [zero]], cin=one)[: E + 1]
    if align == "onehot":
        b.stage = "ADD.1: alignment predicates"
        names, preds = fp8._alignment_predicates(b, diff, F)
        alts = [(full_left, [zero] * aw, lexp)]
        for s in range(F, 0, -1):
            alts.append((full_left, full_right[s:] + [zero] * s, lexp))
        alts.append((full_left, full_right, lexp))
        for s in range(1, F + 1):
            alts.append((full_left[s:] + [zero] * s, full_right, rexp))
        alts.append(([zero] * aw, full_right, rexp))
        b.stage = "ADD.2: case_select"
        al = b.case_select([(p, a[0]) for p, a in zip(preds, alts)], aw)
        ar = b.case_select([(p, a[1]) for p, a in zip(preds, alts)], aw)
        ce = b.case_select([(p, a[2]) for p, a in zip(preds, alts)], E)
    else:  # log-shifter: |d|, one swap, log2 stages, saturation mask
        b.stage = "ADD.1: |d| and swap"
        neg = diff[-1]
        nneg = b.bit_not(neg)
        mag = b.conditional_twos_complement(diff, neg)[:E]
        b.stage = "ADD.2: log shifter"
        small = mux_bits(b, neg, nneg, full_left, full_right)  # operand to shift
        stages = max(1, (F + 1).bit_length())  # shifts >= F+1 already give 0
        shifted = small
        for i in range(min(stages, E)):
            k = 1 << i
            src = shifted[k:] + [zero] * k
            shifted = mux_bits(b, mag[i], b.bit_not(mag[i]), src, shifted)
        hi = mag[stages:]
        if hi:  # |d| >= 2^stages  -> fully shifted out
            keep = b.bit_not(b.reduce_or(hi))
            shifted = [b.bit_and(keep, r) for r in shifted]
        al = mux_bits(b, neg, nneg, shifted, full_left)
        ar = mux_bits(b, neg, nneg, full_right, shifted)
        ce = mux_bits(b, neg, nneg, rexp, lexp)

    b.stage = "ADD.3"
    sl = b.conditional_twos_complement(al + [zero], left[format_.sign_bit])
    sr = b.conditional_twos_complement(ar + [zero], right[format_.sign_bit])
    b.stage = "ADD.4"
    ssum = b.add(sl, sr)[: aw + 1]
    sign = ssum[-1]
    b.stage = "ADD.5"
    magn = b.conditional_twos_complement(ssum, sign)[:aw]
    b.stage = "ADD.6: leading-bit predicates"
    _, npred = _leading_bit_predicates(b, magn)
    b.stage = "ADD.7: fraction select"
    fc = []
    for lead, p in zip(range(aw - 1, -1, -1), npred[:-1]):
        fc.append((p, [magn[lead - F + i] if lead - F + i >= 0 else zero for i in range(F)]))
    fc.append((npred[-1], [zero] * F))
    frac = b.case_select(fc, F)
    b.stage = "ADD.8: exponent adjust"
    ew = E + 2
    dc = [(p, b.const((lead - F) & ((1 << ew) - 1), ew))
          for lead, p in zip(range(aw - 1, -1, -1), npred[:-1])]
    dc.append((npred[-1], [zero] * ew))
    ed = b.case_select(dc, ew)
    ex = b.add(ce + [zero, zero], ed)[:ew]
    nz = b.bit_not(npred[-1])
    ex = [b.bit_and(nz, r) for r in ex]
    b.stage = "ADD output"
    b.export("R", frac + ex[:E] + [sign])
    return b


# ---------------- O3: copy optimisation post-pass ----------------
def reads_writes(p):
    if p.op == "RowCopy":
        return p.rows[:1], p.rows[1:]
    if p.op == "NOT_COPY":
        return p.rows[:1], p.rows
    return p.rows, p.rows


def copy_opt(trace, protected, outputs, dead=True, merge=True):
    trace = list(trace)
    protected, outputs = set(protected), set(outputs)
    if dead:  # reuse a dying temporary instead of copying it
        last_read = {}
        for i, p in enumerate(trace):
            for r in reads_writes(p)[0]:
                last_read[r] = i
        rename, out = {}, []
        for i, p in enumerate(trace):
            rows = tuple(rename.get(r, r) for r in p.rows)
            p = Primitive(p.op, rows, p.stage)
            src = rows[0]
            if (p.op == "RowCopy" and src not in protected and last_read.get(src) == i):
                victims = [d for d in rows[1:] if d not in outputs]
                if victims:
                    rename[victims[0]] = src
                    rest = tuple(d for d in rows[1:] if d != victims[0])
                    if rest:
                        out.append(Primitive("RowCopy", (src,) + rest, p.stage))
                    continue
            out.append(p)
        trace = out
    if merge:  # hoist all copies of a stable source into its first copy
        last_write = {}
        first_ref = {}
        for i, p in enumerate(trace):
            for r in reads_writes(p)[1]:
                last_write[r] = i
            for r in p.rows:
                first_ref.setdefault(r, i)
        first_copy, extra = {}, defaultdict(list)
        drop = set()
        for i, p in enumerate(trace):
            if p.op != "RowCopy" or "output" in p.stage:
                continue
            s = p.rows[0]
            if last_write.get(s, -1) >= i:
                continue
            if s in first_copy and all(first_ref[d] == i for d in p.rows[1:]):
                extra[first_copy[s]].extend(p.rows[1:])
                drop.add(i)
            elif s not in first_copy:
                first_copy[s] = i
        trace = [Primitive(p.op, p.rows + tuple(extra[i]), p.stage) if i in extra else p
                 for i, p in enumerate(trace) if i not in drop]
    return trace


def peak_live(trace, protected):
    first, last = {}, {}
    for i, p in enumerate(trace):
        for r in p.rows:
            first.setdefault(r, i)
            last[r] = i
    events = Counter()
    for r in first:
        if r in protected:
            continue
        events[first[r]] += 1
        events[last[r] + 1] -= 1
    live = peak = 0
    for i in range(len(trace) + 1):
        live += events[i]
        peak = max(peak, live)
    return peak


# ---------------- exhaustive equivalence check ----------------
def outputs_of(b, trace, format_):
    n = format_.total_bits
    lanes = 1 << (2 * n)
    a_vals = [x & ((1 << n) - 1) for x in range(lanes)]
    b_vals = [x >> n for x in range(lanes)]
    init = {b.zero: 0, b.one: (1 << lanes) - 1}
    for o, vals in (("A", a_vals), ("B", b_vals)):
        for i, w in enumerate(pack(vals, n)):
            init[f"{o}{i}"] = w
    rows = execute(trace, init, lanes)
    return unpack([rows[r] for r in b.outputs["R"]], lanes)


if __name__ == "__main__":
    for name, f in FORMATS.items():
        ref_b = fp8._build_fp8_add(f)
        ref_out = outputs_of(ref_b, ref_b.trace, f)
        base_ck, base_n = trace_ck(ref_b.trace)
        prot = set(ref_b.inputs) | {ref_b.zero, ref_b.one}
        base_live = peak_live([p for p in ref_b.trace if "output" not in p.stage], prot)
        print(f"\n=== {name.upper()} ADD  baseline {base_n} prims, {base_ck*TCK/1e3:.1f} us, "
              f"peak live temps {base_live} ===")
        for label, cls, align, dead, merge in (
            ("O1 MAJ5 reductions", Maj5Builder, "onehot", False, False),
            ("O2 log-shifter alignment", FP8Builder, "log", False, False),
            ("O1+O2", Maj5Builder, "log", False, False),
            ("O3a dead-copy reuse", FP8Builder, "onehot", True, False),
            ("O3b multi-dest copy merge", FP8Builder, "onehot", False, True),
            ("O3 (a+b)", FP8Builder, "onehot", True, True),
            ("O1+O2+O3", Maj5Builder, "log", True, True),
        ):
            b = build_add(f, cls, align)
            tr = b.trace
            if dead or merge:
                tr = copy_opt(tr, set(b.inputs) | {b.zero, b.one}, b.outputs["R"], dead, merge)
            ok = outputs_of(b, tr, f) == ref_out
            c, n = trace_ck(tr)
            live = peak_live([p for p in tr if "output" not in p.stage],
                             set(b.inputs) | {b.zero, b.one})
            ops = Counter(p.op for p in tr if "output" not in p.stage)
            print(f"  {label:27} bit-exact={ok!s:5} {n:5} prims {c*TCK/1e3:6.1f} us "
                  f"(x{c/base_ck:4.2f}, -{100*(1-c/base_ck):4.1f}%)  peak live {live:4}  "
                  f"RowCopy {ops['RowCopy']}")


def copy_opt_fixed(trace, protected, outputs, dead=True, merge=True):
    """copy_opt with transitive renaming in the dead-copy pass (safe for re-written rows)."""
    trace = list(trace)
    protected, outputs = set(protected), set(outputs)
    if dead:
        # last read is computed on the ORIGINAL names; aliases are resolved through `rename`
        last_read = {}
        for i, p in enumerate(trace):
            for r in reads_writes(p)[0]:
                last_read[r] = i
        rename, out = {}, []
        for i, p in enumerate(trace):
            rows = tuple(rename.get(r, r) for r in p.rows)
            q = Primitive(p.op, rows, p.stage)
            src_orig, src = p.rows[0], rows[0]
            if (p.op == "RowCopy" and src_orig not in protected and src not in protected
                    and last_read.get(src_orig) == i
                    and all(last_read.get(o, -1) <= i for o, a in rename.items() if a == src)):
                victims = [(do, d) for do, d in zip(p.rows[1:], rows[1:]) if do not in outputs]
                if victims:
                    do, d = victims[0]
                    rename[do] = src
                    rest = tuple(x for (xo, x) in zip(p.rows[1:], rows[1:]) if xo != do)
                    if rest:
                        out.append(Primitive("RowCopy", (src,) + rest, p.stage))
                    continue
            out.append(q)
        trace = out
    if merge:
        trace = copy_opt(trace, protected, outputs, dead=False, merge=True)
    return trace
