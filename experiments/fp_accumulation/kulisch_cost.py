"""Cost (CK, DDR4 PRADA model) of Kulisch-style FP accumulation variants vs. current FP ADD.

Prototype only: built with the repo Builder primitives, counted with the same
per-primitive CK model validated against Ramulator (sim = analytic + 1 CK/request).
"""
import math
import sys

import _paths  # noqa: F401  (sets sys.path)
from pud_operation_generator import fp8
from pud_operation_generator.fp8 import FP8Builder, _leading_bit_predicates

TCK = 0.833


def ck(trace):
    t = 0
    for p in trace:
        if p.op == "RowCopy":
            t += 56 + 5 * (len(p.rows) - 1)
        elif p.op == "NOT_COPY":
            t += 104
        else:
            t += {"TRA": 66, "5RA": 76, "NOT": 99}[p.op]
    return t


FMT = {"e2m1": fp8.E2M1, "e5m2": fp8.E5M2, "e4m3": fp8.E4M3}


def kmax(f):
    # largest finite exponent field
    return f.exponent_mask if f.finite_only else f.exponent_mask - 1


def width(f, n):
    # offset(k) = max(k,1)-1 ; top bit = kmax-1+wM ; + sign + log2(N) guard
    return kmax(f) + f.fraction_bits + 1 + math.ceil(math.log2(n))


def new(f, acc_rows):
    names = ["S"] + [f"E{i}" for i in range(f.exponent_bits)] + [f"M{i}" for i in range(f.fraction_bits)]
    names += [f"AS{i}" for i in range(acc_rows)] + [f"AC{i}" for i in range(acc_rows)]
    b = FP8Builder(names)
    return b


def predicates(b, f, predecode):
    E = [f"E{i}" for i in range(f.exponent_bits)]
    nE = [b.bit_not(e) for e in E]
    lit = lambda i, v: E[i] if (v >> i) & 1 else nE[i]
    ks = range(kmax(f) + 1)
    if not predecode:
        return {k: b.reduce_and([lit(i, k) for i in range(f.exponent_bits)]) for k in ks}
    # 2-level decoder: low half / high half minterms, then one AND per k
    lo_bits = f.exponent_bits // 2
    hi_bits = f.exponent_bits - lo_bits

    def minterms(idx):
        out = {}
        for v in range(1 << len(idx)):
            terms = [lit(i, v >> n << i if False else ((v >> n) & 1) << i) for n, i in enumerate(idx)]
            out[v] = terms[0] if len(terms) == 1 else b.reduce_and(terms)
        return out

    lo = minterms(list(range(lo_bits)))
    hi = minterms(list(range(lo_bits, f.exponent_bits)))
    return {k: b.bit_and(lo[k & ((1 << lo_bits) - 1)], hi[k >> lo_bits]) for k in ks}


def kulisch_step(f, n, mode, predecode=True):
    """mode: 'slice' (as proposed), 'full' (corrected: propagate to W-1), 'binned'."""
    W = width(f, n)
    g = math.ceil(math.log2(n))
    B = f.fraction_bits + 2 + g  # per-exponent bucket width (signed)
    acc_rows = W if mode != "binned" else (kmax(f)) * B
    b = new(f, acc_rows)
    S, M = "S", [f"M{i}" for i in range(f.fraction_bits)]
    pk = predicates(b, f, predecode)
    acc_s = [f"AS{i}" for i in range(acc_rows)]
    acc_c = [f"AC{i}" for i in range(acc_rows)]
    for k, mk in pk.items():
        masked = [b.bit_and(mk, m) for m in M] + ([mk] if k > 0 else [])
        sact = b.bit_and(S, mk)
        signed = [b.bit_xor(x, sact) for x in masked]
        off = max(k, 1) - 1
        if mode == "slice":  # local 3:2 CSA, carry-in rides in the free carry LSB slot
            for j, x in enumerate(signed):
                b.full_add(acc_s[off + j], acc_c[off + j], x)
        elif mode == "full":  # sign-extend to W-1, CSA over whole upper range
            ext = signed + [sact] * (W - off - len(signed))
            for j, x in enumerate(ext):
                b.full_add(acc_s[off + j], acc_c[off + j], x)
        else:  # bucket k: plain ripple add of sign-extended value, no carry-save
            base = (max(k, 1) - 1) * B
            ext = signed + [sact] * (B - len(signed))
            b.add(acc_s[base:base + B], ext, cin=sact)
    return ck(b.trace), W, acc_rows


def finalize(f, n, mode):
    W = width(f, n)
    g = math.ceil(math.log2(n))
    B = f.fraction_bits + 2 + g
    b = new(f, W if mode != "binned" else kmax(f) * B)
    acc_s = [f"AS{i}" for i in range(W)]
    if mode == "binned":  # shift-add buckets into one W-bit value
        acc = None
        for k in range(1, kmax(f) + 1):
            base = (k - 1) * B
            bucket = [f"AS{base + i}" for i in range(B)]
            sh = [b.zero] * (k - 1) + bucket + [bucket[-1]] * (W - (k - 1) - B)
            sh = sh[:W]
            acc = sh if acc is None else b.add(acc, sh)[:W]
    else:
        acc = b.add(acc_s, [f"AC{i}" for i in range(W)])[:W]
    sign = acc[-1]
    mag = b.conditional_twos_complement(acc, sign)
    names, preds = _leading_bit_predicates(b, mag)
    cases = []
    for lead, p in zip(range(W - 1, -1, -1), preds[:-1]):
        cases.append((p, [mag[lead - f.fraction_bits + i] if lead - f.fraction_bits + i >= 0 else b.zero
                          for i in range(f.fraction_bits)]))
    b.case_select(cases, f.fraction_bits)
    ew = f.exponent_bits + 1
    b.case_select([(p, b.const(max(lead - g - f.fraction_bits, 0) & ((1 << ew) - 1), ew))
                   for lead, p in zip(range(W - 1, -1, -1), preds[:-1])], ew)
    return ck(b.trace)


def fp_add_ck(f):
    bld = getattr(fp8, f"build_{f.name}_add")()
    return ck([p for p in bld.trace if "output" not in p.stage])


if __name__ == "__main__":
    for n in (128, 4096):
        print(f"\n##### N = {n} operands accumulated per lane #####")
        for name, f in FMT.items():
            base = fp_add_ck(f)
            print(f"\n{name.upper()}: |K|={kmax(f)+1}, W={width(f, n)}, "
                  f"current FP ADD per operand = {base} CK ({base*TCK/1000:.1f} us)")
            for mode in ("slice", "full", "binned"):
                for pre in (False, True):
                    step, W, rows = kulisch_step(f, n, mode, pre)
                    fin = finalize(f, n, mode)
                    tot = step * n + fin
                    print(f"  {mode:6} predecode={pre!s:5}: per-op {step:7} CK ({step*TCK/1000:6.1f} us, "
                          f"x{step/base:5.2f} vs FP ADD) | final {fin:6} CK | acc rows {2*rows if mode!='binned' else rows:4} "
                          f"| N-op total {tot*TCK/1e3:9.0f} us vs FP ADD chain {base*(n-1)*TCK/1e3:9.0f} us")
