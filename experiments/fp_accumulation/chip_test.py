import sys
import _paths  # noqa: F401  (sets sys.path)
import colacc_gemv as cg
def mk(bank, chip):
    ch, ck = cg.fp_chain("e4m3", 8, None, bank=bank)
    ctx = ["0", "0", str(bank // 4), str(bank % 4), str(chip*16), str(chip*16+15)]
    ch.lines = [" ".join(l.split()[:1] + ctx + l.split()[7:]) for l in ch.lines]
    return ch, ck
print("1 chain   ", cg.sim([mk(0,0)], "c1")["controller_cycles"]*cg.TCK/1e3)
print("2 chips   ", cg.sim([mk(0,0), mk(0,1)], "c2")["controller_cycles"]*cg.TCK/1e3)
print("8 chips   ", cg.sim([mk(0,c) for c in range(8)], "c8")["controller_cycles"]*cg.TCK/1e3)
