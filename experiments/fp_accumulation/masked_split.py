"""(1) same dataflow without masked hardware (MCOPY emulated with MAJ mux, one NOT per LDM);
   (2) Ramulator replay of the masked trace with MCOPY/LDM -> RowCopy, LDMN -> NOT_COPY (M=61 proxy)."""
import sys, tempfile
from pathlib import Path
import _paths  # noqa: F401  (sets sys.path)
import masked_fpadd as mf
import pred_opt as po
from pud_operation_generator import fp8

class NoHW(mf.MB):
    def ldm(self, r, inv=False):
        p = self.copy(r)
        np_ = self.bit_not(r)
        self._m = (np_, p) if inv else (p, np_)
    def mcopy(self, s, d):
        p, np_ = self._m
        if s == self.zero:
            v = self.bit_and(np_, d)
        elif s == self.one:
            v = self.bit_or(p, d)
        else:
            v = self.bit_or(self.bit_and(p, s), self.bit_and(np_, d))
        self.emit("RowCopy", v, d)

orig = mf.MB
def build(cls, f):
    mf.MB = cls
    try:
        return mf.build_masked(f)
    finally:
        mf.MB = orig

import ramulator
from tools.pud_gemv_generator.targets import target_config
from tools.pud_gemv_generator.generator import placement_profile
geo = placement_profile("DDR4"); cfg = target_config("DDR4")
hdr = f"PUD_TRACE\nPROFILE {geo['name']}\nRANKS 1\n"
OPC = {"TRA": "MAJ3", "5RA": "MAJ5", "LDM": "RowCopy", "MCOPY": "RowCopy", "LDMN": "NOT_COPY"}

def simulate(trace, tmp, tag):
    ids = {}
    def rid(r): return ids.setdefault(r, len(ids) + 1)
    lines = []
    for p in trace:
        if "output" in p.stage: continue
        rows = list(p.rows)
        if p.op in ("LDM", "LDMN"): rows = rows + ["__MASK__"]
        if p.op == "NOT": rows = rows  # in-place NOT
        lines.append(f"{OPC.get(p.op, p.op)} 0 0 0 0 0 0 " + " ".join(str(rid(r)) for r in rows))
    path = Path(tmp) / f"{tag}.trace"
    path.write_text(hdr + "CHAIN 0\n" + "\n".join(lines) + "\n")
    ctrl = getattr(ramulator.controller, cfg["controller"])(
        dram=cfg["dram"], pud_buffer_size=32, pud_placement_profile=cfg["profile"],
        scheduler=ramulator.scheduler.FRFCFS(), refresh_manager=ramulator.refresh_manager.NoRefresh(),
        row_policy=ramulator.row_policy.Open(), addr_mapper=ramulator.addr_mapper.RoBaRaCoCh())
    ms = ramulator.memory_system.GenericDRAM(clock_ratio=1, controllers=[ctrl],
                                             channel_mapper=ramulator.channel_mapper.CacheLineInterleave())
    fe = ramulator.frontend.PuDTrace(clock_ratio=1, path=str(path), latency_chain_ids=[0],
                                     latency_checkpoint_requests=[len(lines)])
    sim = ramulator.Simulation(fe, ms)
    try:
        sim.run(); st = sim.stats["frontend"]
    finally:
        sim.finalize()
    return st["final_complete_cycles"][0] - st["first_submit_cycles"][0], len(ids)

if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        for name in ("e5m2", "e4m3"):
            f = po.FORMATS[name]
            ref = fp8._build_fp8_add(f)
            base, _ = po.trace_ck(ref.trace)
            n = build(NoHW, f)
            prot = set(n.inputs) | {n.zero, n.one}
            # NoHW rewrites rows, so the dead-copy pass must rename transitively (copy_opt_fixed);
            # exactness is checked on the optimized trace.
            tn = mf.pw.merge_window(po.copy_opt_fixed(n.trace, prot, n.outputs["R"], True, False), 16)
            exact = mf.outputs(n, tn, f, prot) == mf.outputs(ref, ref.trace, f, set(ref.inputs) | {ref.zero, ref.one})
            cn, _ = mf.trace_ck(tn, 61)
            b = build(orig, f)
            pb = set(b.inputs) | {b.zero, b.one}
            t3 = mf.pw.merge_window(po.copy_opt(b.trace, pb, b.outputs["R"], True, False), 16)
            ana, _ = mf.trace_ck(t3, 61)
            sim, nrows = simulate(t3, tmp, name)
            print(f"{name.upper()}: same dataflow WITHOUT masked HW (+O3): exact={exact} {cn*mf.TCK/1e3:.1f} us (x{base/cn:.2f})")
            print(f"       masked+O3 M=61: analytic {ana} CK = {ana*mf.TCK/1e3:.2f} us | Ramulator {sim} CK = {sim*mf.TCK/1e3:.2f} us (rows used {nrows})")
