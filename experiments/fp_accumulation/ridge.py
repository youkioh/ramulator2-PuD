"""Parametric PuD-vs-CPU/GPU estimate for FP8 GEMV (column-internal, weight-stationary).
All inputs are assumptions documented in the answer; t_j values come from Ramulator (DDR4) and are
scaled to GDDR7/HBM3 by the per-primitive latency ratio of the accepted timing bindings."""
import math

E_BIT = 0.122e-12          # J per bit-activation (DDR4 IDD0-derived, assumption; +-2x)
ACT_EQ = {"masked Kulisch": 907, "masked FP": 820, "current FP": 2409}   # ACT-equivalents per j
TJ_DDR4 = {"masked Kulisch": 34.0e-6, "masked FP": 30.5e-6, "current FP": 91.6e-6}
XGEN = 1.19                # x-row generation overhead (in-DRAM const RowCopies)

DEV = {  # per device: lanes, cmd-bus factor, latency scale vs DDR4, ext BW (B/s), power cap (W), bg (W)
    "DDR4-2400 rank(=1 ch)": dict(lanes=16 * 65536, cmd=0.91, lat=1.00, bw=19.2e9, cap=2.4, bg=0.4),
    "GDDR7 x32 device(4 ch)": dict(lanes=4 * 16 * 16384, cmd=0.95, lat=1.08, bw=128e9, cap=2.5, bg=0.3),
    "HBM3 8hi stack(16 ch)": dict(lanes=16 * 64 * 8192, cmd=0.30, lat=1.05, bw=819e9, cap=20.0, bg=2.0),
}
HOSTS = {  # name: (GEMV MAC/s, W)
    "CPU 8ch DDR4-2400": (8 * 19.2e9 * 0.8, 280),
    "CPU 12ch DDR5-4800": (12 * 38.4e9 * 0.8, 400),
    "GPU RTX5090 (GDDR7)": (1792e9 * 0.85, 450),
    "GPU H100 SXM (HBM3)": (3350e9 * 0.85, 600),
}
P_HOST = 50.0              # orchestration host power for a PuD system (assumption)


def device(dev, alg, capped):
    d = DEV[dev]
    tj = TJ_DDR4[alg] * d["lat"] * XGEN
    lanes = d["lanes"] * d["cmd"]
    e_mac = ACT_EQ[alg] * E_BIT * 1.05            # +5% x-gen energy
    p_dyn = lanes / tj * e_mac
    f = min(1.0, (d["cap"] - d["bg"]) / p_dyn) if capped else 1.0
    thr = lanes / tj * f
    return thr, p_dyn * f + d["bg"], e_mac


if __name__ == "__main__":
    for alg in ("masked Kulisch", "masked FP", "current FP"):
        print(f"\n=== {alg} ===")
        for dev in DEV:
            for capped in (False, True):
                thr, p, e = device(dev, alg, capped)
                ext = DEV[dev]["bw"] * 0.8
                tag = "cap" if capped else "nocap"
                line = (f"{dev:24} {tag:5} {thr/1e9:6.1f} GMAC/s/dev  {p:5.2f} W/dev  "
                        f"{e*1e12:4.0f} pJ/MAC  vs own ext BW x{thr/ext:4.2f}")
                ridges = []
                for h, (ht, hp) in HOSTS.items():
                    n_thr = ht / thr
                    # efficiency ridge: thr*n/(p*n+P_HOST) >= ht/hp
                    he = ht / hp
                    denom = thr - he * p
                    n_eff = he * P_HOST / denom if denom > 0 else float("inf")
                    ridges.append(f"{h.split()[0]}{h.split()[1][:6]}: thr {n_thr:5.1f} / eff {n_eff:5.1f}")
                print(line)
                print("      devices needed  " + " | ".join(ridges))
    # break-even per-j latency for iso-memory parity (PuD vs host reading the same devices)
    print("\n=== iso-memory parity: max t_j (us) so PuD >= host streaming the same devices ===")
    for dev, d in DEV.items():
        tj_max = d["lanes"] * d["cmd"] / (d["bw"] * 0.8) / XGEN
        print(f"{dev:24} t_j <= {tj_max*1e6:6.1f} us   (masked Kulisch {TJ_DDR4['masked Kulisch']*d['lat']*1e6:.1f} us)"
              f"  | w/o cmd-bus limit t_j <= {d['lanes']/(d['bw']*0.8)/XGEN*1e6:.1f} us")
    # single 4096x4096 GEMV latency vs DDR4 channels (readout-bound), iso-channel CPU
    print("\n=== single 4096^2 GEMV latency vs DDR4 channels (masked Kulisch) ===")
    tj = TJ_DDR4["masked Kulisch"] * XGEN
    for C in (1, 2, 4, 8, 16, 32, 64):
        bw = C * 19.2e9 * 0.8
        smax = int(C * 16 * 65536 * 0.91 / 4096)
        best = min(((4096 / S) * tj + 4096 * S * 3 / bw, S) for S in range(1, smax + 1))
        cpu = 4096 * 4096 / bw
        print(f"C={C:3}: PuD {best[0]*1e3:6.3f} ms (S={best[1]:5})  CPU(same {C} ch) {cpu*1e3:6.3f} ms  ratio x{cpu/best[0]:4.2f}")
