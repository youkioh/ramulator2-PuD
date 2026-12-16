"""GEMV (IntraMatFirst, DDR4, canonical config) with the FP ADD replaced by alternative ADD traces.

Method (timing-only substitution):
  - generate the repo baseline GEMV trace;
  - each reduction FP ADD is a contiguous block of the lowered ADD program between MOV runs;
  - replace every such block by the alternative ADD trace, issued in the same context/mats and
    mapped onto that block's own physical rows (same subarray/workspace);
  - masked primitives are issued as stand-ins: MCOPY/LDM -> RowCopy (61 CK), LDMN -> NOT_COPY;
    MCOPY costs M=80/100 CK are added analytically per chain (+ (M-61) CK per MCOPY).
Functional correctness of each ADD variant is established separately (masked_fpadd.py, exhaustive).
"""
import json
import sys
from collections import Counter
from pathlib import Path

import _paths  # noqa: F401  (sets sys.path)
import kulisch_gemv as kg                       # simulate(), write_trace(), repo imports
import masked_fpadd as mf
import masked_split as ms                       # NoHW builder (runs its demo on import -> guarded)
import pred_opt as po
from tools.pud_gemv_generator.generator import generate, OPCODES
from pud_operation_generator import fp8

OUT = _paths.OUT / "mgemv"
STAND = {"TRA": "MAJ3", "5RA": "MAJ5", "LDM": "RowCopy", "MCOPY": "RowCopy", "LDMN": "NOT_COPY"}


def variants(f):
    o = po.build_add(f, po.Maj5Builder, "log")
    t_o = mf.pw.merge_window(po.copy_opt(o.trace, set(o.inputs) | {o.zero, o.one},
                                         o.outputs["R"], True, False), 16)
    n = ms.build(ms.NoHW, f)
    t_n = mf.pw.merge_window(po.copy_opt_fixed(n.trace, set(n.inputs) | {n.zero, n.one},
                                         n.outputs["R"], True, False), 16)
    b = mf.build_masked(f)
    t_b = mf.pw.merge_window(po.copy_opt(b.trace, set(b.inputs) | {b.zero, b.one},
                                         b.outputs["R"], True, False), 16)
    strip = lambda t: [p for p in t if "output" not in p.stage]
    return {"O1+O2+O3": strip(t_o), "restructured (no HW)": strip(t_n), "masked HW": strip(t_b)}


def substitute(trace, meta, add_len, new_add):
    """Return new trace lines + updated records."""
    out, records = [], []
    mcopy = sum(p.op == "MCOPY" for p in new_add)
    for rec in meta["outputs"]:
        start = rec["first_request_index"] - 1
        end = rec["domains"][-1]["completion_index"]
        mul_end = rec["initial_mul_final_request_index"]
        seg = trace[start:end]
        new = list(seg[: mul_end - start])
        i, n_add = mul_end - start, 0
        while i < len(seg):
            if "MOV" in seg[i].split()[0]:
                new.append(seg[i]); i += 1
                continue
            block = seg[i:i + add_len]
            assert len(block) == add_len and not any("MOV" in l.split()[0] for l in block)
            head = block[0].split()
            ctx = head[1:7]                                  # context(4) + first + last mats
            phys = sorted({int(x) for l in block for x in l.split()[7:]})
            mapping, pool = {}, list(phys)
            def rid(r, used):
                if r not in mapping:
                    mapping[r] = pool[len(mapping) % len(pool)]
                v = mapping[r]
                k = 0
                while v in used:                             # keep rows distinct in one request
                    k += 1
                    v = pool[(pool.index(mapping[r]) + k) % len(pool)]
                return v
            for p in new_add:
                rows = list(p.rows) + (["__MASK__"] if p.op in ("LDM", "LDMN") else [])
                used, phy = set(), []
                for r in rows:
                    v = rid(r, used); used.add(v); phy.append(v)
                new.append(" ".join([STAND.get(p.op, OPCODES.get(p.op, p.op)), *ctx, *map(str, phy)]))
            i += add_len
            n_add += 1
        r = dict(rec)
        r["first_request_index"] = len(out) + 1
        r["initial_mul_final_request_index"] = len(out) + (mul_end - start)
        out.extend(new)
        r["domains"] = [dict(rec["domains"][-1], completion_index=len(out))]
        r["n_add"] = n_add
        r["mcopy_per_add"] = mcopy
        records.append(r)
    m2 = dict(meta, outputs=records)
    return out, m2


def run(fmt, m, n, add_variants):
    f = kg.FMT[fmt]
    meta, trace = generate(f"MIMDRAM-IntraMatFirst-fp8-{fmt}", m, n)
    add_len = meta["micro_operation_requirements"][f"fp8-{fmt}-add"]["primitive_count"]
    res = {}
    path = kg.write_trace(meta, trace, OUT / f"{fmt}-{m}-{n}-base.trace")
    res["baseline"] = dict(kg.simulate(path, meta["outputs"]), n_add=None, mcopy=0)
    for name, add in add_variants.items():
        t2, m2 = substitute(trace, meta, add_len, add)
        p2 = kg.write_trace(m2, t2, OUT / f"{fmt}-{m}-{n}-{name.split()[0]}.trace")
        r = kg.simulate(p2, m2["outputs"])
        r["n_add"] = m2["outputs"][0]["n_add"]
        r["mcopy"] = m2["outputs"][0]["mcopy_per_add"]
        res[name] = r
    return res


if __name__ == "__main__":
    us = lambda c: c * mf.TCK / 1e3
    table = {}
    for fmt in ("e4m3", "e5m2"):
        av = variants(kg.FMT[fmt])
        for n in (128, 512, 2048):
            for m in (1, 16):
                res = run(fmt, m, n, av)
                table[f"{fmt}-{n}-{m}"] = res
                b = res["baseline"]
                print(f"\n{fmt.upper()} N={n} M={m}: baseline MUL {us(b['mul_mean']):.1f} us, "
                      f"reduction {us(b['red_mean']):.1f} us, total ctrl {us(b['controller_cycles']):.1f} us")
                for name, r in res.items():
                    if name == "baseline":
                        continue
                    line = (f"  {name:22} reduction {us(r['red_mean']):6.1f} us (x{r['red_mean']/b['red_mean']:.2f})"
                            f"  total {us(r['controller_cycles']):6.1f} us (x{r['controller_cycles']/b['controller_cycles']:.2f})")
                    if r["mcopy"]:
                        for M in (80, 100):
                            extra = r["n_add"] * r["mcopy"] * (M - 61)
                            red = r["red_mean"] + extra
                            line += f" | M={M}: red {us(red):.1f} us (x{red/b['red_mean']:.2f})"
                    print(line)
    (OUT / "results.json").write_text(json.dumps(table, indent=1))
