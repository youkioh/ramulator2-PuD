import sys
import _paths  # noqa: F401  (sets sys.path)
from pred_opt import *

def merge_window(trace, win):
    """multi-destination merge, but hoist a copy at most `win` primitives earlier."""
    trace = list(trace)
    last_write, first_ref = {}, {}
    for i, p in enumerate(trace):
        for r in reads_writes(p)[1]:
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

for name in ("e4m3", "e5m2"):
    f = FORMATS[name]
    ref = fp8._build_fp8_add(f); ref_out = outputs_of(ref, ref.trace, f)
    base, _ = trace_ck(ref.trace)
    b = build_add(f, Maj5Builder, "log")
    prot = set(b.inputs) | {b.zero, b.one}
    t0 = copy_opt(b.trace, prot, b.outputs["R"], dead=True, merge=False)
    print(f"{name.upper()} (O1+O2+O3a, then windowed merge)")
    for win in (0, 4, 8, 16, 32, 64, 10**9):
        tr = merge_window(t0, win) if win else t0
        ok = outputs_of(b, tr, f) == ref_out
        c, n = trace_ck(tr)
        live = peak_live([p for p in tr if "output" not in p.stage], prot)
        print(f"  window {('inf' if win > 1e6 else win):>4}: exact={ok} {c*TCK/1e3:5.1f} us "
              f"(-{100*(1-c/base):4.1f}%) peak live {live}")
