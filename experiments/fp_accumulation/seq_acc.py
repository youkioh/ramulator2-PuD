"""accuracy of sequential (column-internal) FP8 accumulation with the generated ADD vs tree vs Kulisch."""
import random, sys, statistics
import _paths  # noqa: F401  (sets sys.path)
import kulisch_tree as kt
from pud_operation_generator import fp8
from pud_operation_generator.core import execute, pack, unpack

def run(f, n, lanes=1500):
    random.seed(11)
    grid, enc = kt.quantize_grid(f)
    q = lambda v: enc[-min(grid, key=lambda g: abs(g-abs(v))) if v < 0 else min(grid, key=lambda g: abs(g-abs(v)))]
    data = [[q(random.gauss(0, 1)) for _ in range(n)] for _ in range(lanes)]
    add = fp8._build_fp8_add(f)
    acc = [d[0] for d in data]
    for j in range(1, n):
        init = {add.zero: 0, add.one: (1 << lanes) - 1}
        for o, vals in (("A", acc), ("B", [d[j] for d in data])):
            for i, w in enumerate(pack(vals, 8)):
                init[f"{o}{i}"] = w
        rows = execute(add.trace, init, lanes)
        acc = unpack([rows[f"R{i}"] for i in range(8)], lanes)
    exact = [sum(kt.value(x, f) for x in d) for d in data]
    seq = [kt.value(a, f) for a in acc]
    rel = [abs(a-e)/max(abs(e), 1e-12) for a, e in zip(seq, exact)]
    rel.sort()
    return rel[len(rel)//2], rel[int(.95*len(rel))]

for name, f in (("E4M3", fp8.E4M3), ("E5M2", fp8.E5M2)):
    m, p = run(f, 128)
    print(f"{name} N=128 sequential FP8 accumulation rel.err median/p95 {m:.3f}/{p:.3f}")
