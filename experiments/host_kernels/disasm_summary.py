"""Count zmm/ymm/xmm register uses per kernel function in the disassembly (R4).

Usage: python3 disasm_summary.py build/hk512 build/hk256
"""
import re
import subprocess
import sys

FUNCS = ["acc_e4m3", "acc_e5m2", "acc_int8", "sm_e4m3", "sm_e5m2", "sm_int8", "bs_i8_any", "bc_i8_any",
         "bs_bf_e4m3", "bs_bf_e5m2", "bc_bf_e4m3", "bc_bf_e5m2", "tr_v2h_k", "readbw_k", "peak_dpbusd_k",
         "peak_dpbf16_k", "peak_addps_k", "peak_paddd_k"]
KEY = ["vpdpbusd", "vdpbf16ps", "vaddps", "vgf2p8affineqb", "vscalefps", "vpternlogd", "vpmovzxbd", "vpmovzxbw"]


def main():
    for binary in sys.argv[1:]:
        dis = subprocess.run(["objdump", "-d", "--no-show-raw-insn", binary], capture_output=True, text=True,
                             check=True).stdout
        blocks = re.split(r"\n(?=[0-9a-f]+ <)", dis)
        print(f"== {binary}")
        print(f"{'function':16s} {'insns':>6s} {'zmm':>5s} {'ymm':>5s} {'xmm':>5s}  key instructions (count)")
        for f in FUNCS:
            body = [b for b in blocks if re.match(r"[0-9a-f]+ <%s(\.[a-z0-9.]+)?>:" % re.escape(f), b)]
            if not body:
                print(f"{f:16s} (not found / inlined)")
                continue
            lines = [ln for b in body for ln in b.splitlines()[1:] if "\t" in ln]
            z = sum("%zmm" in ln for ln in lines)
            y = sum("%ymm" in ln for ln in lines)
            x = sum("%xmm" in ln for ln in lines)
            keys = ", ".join(f"{k}:{sum(k in ln for ln in lines)}" for k in KEY if any(k in ln for ln in lines))
            print(f"{f:16s} {len(lines):6d} {z:5d} {y:5d} {x:5d}  {keys}".rstrip())


if __name__ == "__main__":
    main()
