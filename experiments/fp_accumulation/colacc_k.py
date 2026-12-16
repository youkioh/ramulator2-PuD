import math, sys, json
import _paths  # noqa: F401  (sets sys.path)
import colacc_gemv as cg, kulisch_masked as km, kulisch_tree as kt, masked_fpadd as mf, masked_split as ms, pred_opt as po
import masked_gemv as mg
from pud_operation_generator import fp8
U = cg.TCK / 1e3
out = {}
def per_j(make):
    t = {J: cg.sim([make(J)], f"k-{J}")["chain_max"] for J in (16, 32)}
    return (t[32] - t[16]) / 16
for fmt, f in (("e4m3", fp8.E4M3), ("e5m2", fp8.E5M2)):
    # FP no-HW restructured, corrected optimizer
    av = mg.variants(cg.kg.FMT[fmt])
    pj = per_j(lambda J: cg.fp_chain(fmt, J, av["restructured (no HW)"]))
    out[f"{fmt}|FP restructured noHW"] = pj
    print(fmt, "FP restructured (no HW, fixed) per-j %.2f us" % (pj * U), flush=True)
    for N in (128, 2048):
        wacc = kt.mag_width(f) + 1 + math.ceil(math.log2(N))
        for lab, cls in (("noHW", ms.NoHW), ("masked", mf.MB)):
            b = km.build_step_masked(f, wacc, cls=cls)
            pr = set(b.inputs) | {b.zero, b.one}
            t = mf.pw.merge_window(po.copy_opt_fixed(b.trace, pr, b.outputs["R"], True, False), 16)
            assert km.check(b, f, wacc, t)
            step = [p for p in t if "output" not in p.stage]
            mc = sum(p.op == "MCOPY" for p in step)
            pj = per_j(lambda J: cg.kulisch_chain(fmt, J, wacc, step=step))
            out[f"{fmt}|Kulisch {lab} W={wacc}"] = dict(per_j=pj, mcopy=mc)
            print(fmt, f"Kulisch {lab:6} W={wacc}: per-j %.2f us" % (pj * U)
                  + (f" (M=80 {(pj + mc*19)*U:.2f}, M=100 {(pj + mc*39)*U:.2f})" if mc else ""), flush=True)
json.dump(out, open(cg.OUT / "results_k.json", "w"), indent=1)
