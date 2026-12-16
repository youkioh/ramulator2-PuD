"""Simulate lowered FP ADD/MUL as one serialized chain on DDR4_PuD (canonical config)."""
import sys, tempfile
from pathlib import Path
import _paths  # noqa: F401  (sets sys.path)
import fp_add_breakdown as bd  # installs stage/helper tagging
import pud_operation_generator.fp8 as fp8
from pud_operation_generator.lowering import lower_to_physical, make_default_physical_layout
import ramulator
from tools.pud_gemv_generator.targets import target_config
from tools.pud_gemv_generator.generator import placement_profile

OPC = {"TRA": "MAJ3", "5RA": "MAJ5"}
geo = placement_profile("DDR4")
cfg = target_config("DDR4")
hdr = f"PUD_TRACE\nPROFILE {geo['name']}\nRANKS 1\n"


def simulate(prims, tmp, tag):
    path = Path(tmp) / f"{tag}.trace"
    lines = [f"{OPC.get(p.opcode, p.opcode)} 0 0 0 0 0 0 " + " ".join(map(str, p.physical_rows))
             for p in prims]
    path.write_text(hdr + "CHAIN 0\n" + "\n".join(lines) + "\n")
    ctrl = getattr(ramulator.controller, cfg["controller"])(
        dram=cfg["dram"], pud_buffer_size=32, pud_placement_profile=cfg["profile"],
        scheduler=ramulator.scheduler.FRFCFS(), refresh_manager=ramulator.refresh_manager.NoRefresh(),
        row_policy=ramulator.row_policy.Open(), addr_mapper=ramulator.addr_mapper.RoBaRaCoCh())
    ms = ramulator.memory_system.GenericDRAM(clock_ratio=1, controllers=[ctrl],
                                             channel_mapper=ramulator.channel_mapper.CacheLineInterleave())
    fe = ramulator.frontend.PuDTrace(clock_ratio=1, path=str(path), latency_chain_ids=[0],
                                     latency_checkpoint_requests=[len(prims)])
    sim = ramulator.Simulation(fe, ms)
    try:
        sim.run(); st = sim.stats["frontend"]
    finally:
        sim.finalize()
    return st["final_complete_cycles"][0] - st["first_submit_cycles"][0]


with tempfile.TemporaryDirectory() as tmp:
    print(f"{'op':10} {'#prim':>5} {'analytic CK':>11} {'sim CK':>7} {'sim us':>7} | "
          f"{'core-only sim CK':>16} {'pred. overhead':>15} {'slowdown':>8}")
    for fmt in ("e2m1", "e5m2", "e4m3"):
        for kind in ("add", "mul"):
            b = getattr(fp8, f"build_{fmt}_{kind}")()
            prog = lower_to_physical(b, make_default_physical_layout(b))
            prims = prog.primitives
            analytic = sum(bd.prim_ck(type("P", (), {"op": p.opcode, "rows": p.physical_rows})) for p in prims)
            full = simulate(prims, tmp, f"{fmt}{kind}")
            core = [p for p in prims if bd.classify(*p.stage.split("||")) != "predication"]
            core_ck = simulate(core, tmp, f"{fmt}{kind}core") if len(core) != len(prims) else full
            print(f"{fmt}-{kind:5} {len(prims):5} {analytic:11} {full:7} {full*0.833/1000:7.2f} | "
                  f"{core_ck:16} {full-core_ck:8} ({100*(full-core_ck)/full:4.1f}%) x{full/core_ck:.2f}")
