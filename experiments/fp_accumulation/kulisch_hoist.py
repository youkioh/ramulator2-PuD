import math, sys
import _paths  # noqa: F401  (sets sys.path)
from kulisch_cost import *

def step_hoisted(f, n, mode):
    W = width(f, n); g = math.ceil(math.log2(n)); B = f.fraction_bits + 2 + g
    rows = W if mode == "full" else kmax(f) * B
    b = new(f, rows)
    S, M = "S", [f"M{i}" for i in range(f.fraction_bits)]
    pk = predicates(b, f, True)
    signed = [b.bit_xor(m, S) for m in M] + [b.bit_not(S)]  # sign XOR once, not per k
    AS, AC = [f"AS{i}" for i in range(rows)], [f"AC{i}" for i in range(rows)]
    for k, mk in pk.items():
        x = [b.bit_and(mk, v) for v in (signed if k > 0 else signed[:-1])]
        sact = b.bit_and(S, mk)
        if k == 0: x.append(sact)          # implicit 0 -> sign-extension bit
        off = max(k, 1) - 1
        if mode == "full":
            for j, xj in enumerate(x + [sact] * (W - off - len(x))):
                b.full_add(AS[off + j], AC[off + j], xj)
        else:
            base = off * B
            b.add(AS[base:base + B], x + [sact] * (B - len(x)), cin=sact)
    return ck(b.trace)

for n in (128, 4096):
    for name, f in FMT.items():
        base = fp_add_ck(f)
        out = []
        for mode in ("full", "binned"):
            s = step_hoisted(f, n, mode)
            out.append(f"{mode}: {s*TCK/1e3:6.1f} us (x{s/base:4.2f})")
        print(f"N={n:4} {name}: FP ADD {base*TCK/1e3:5.1f} us | " + " | ".join(out))
