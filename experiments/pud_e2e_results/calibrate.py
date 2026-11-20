"""WU5.1 calibrations: primitive latencies, RD/WR streaming efficiency, conventional energy.

  python -m experiments.pud_e2e_results.calibrate [--out build/pud-e2e/p5-calibration]

Writes ``data/calibration_primitives.csv`` and ``data/calibration_streams.csv``.

Streams: one ``PUD_TRACE 3`` phase moving 1 MiB (128 rows x 128 bursts) with
the e2e controller configuration (AllBank refresh, ``write_completion_delay``,
PuDEnergy), for several Bank placements and record shapes; the achieved
bandwidth is reported against ``BW_peak = 19.2 GB/s`` beside ``eta_mem``. The
closed-form streaming power is the datasheet IDD4R/IDD4W rule per chip
(``VDD*IDD4x + VPP*IPP3N``) plus I/O at the achieved burst rate.
"""
import argparse
import csv
import json
from pathlib import Path
from types import SimpleNamespace

import ramulator
from tools.pud_du_generator import e2e
from tools.pud_du_generator.layout import du_geometry
from tools.pud_du_generator.simulate import simulation_config, workload_for
from tools.pud_du_generator.trace import _header

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
ROWS, BURSTS = 128, 128  # 1 MiB


def _ctx(flat):
    return f"0 0 {flat % 4} {flat // 4}"


def stream_trace(op, banks, segment=BURSTS, order="row"):
    """1 MiB of ``op`` over ``banks`` (flat Bank list); records of ``segment`` bursts.

    ``order="row"`` visits each row once; ``"instance"`` visits every row of a
    Bank once per segment index (the d/u instance-major pattern).
    """
    g = du_geometry()
    rows_per_bank = ROWS // len(banks)
    chains = {b: [] for b in banks}
    for i, b in enumerate(banks):
        rows = [1000 + r for r in range(rows_per_bank)]
        if order == "row":
            recs = [(r, s) for r in rows for s in range(0, BURSTS, segment)]
        else:
            recs = [(r, s) for s in range(0, BURSTS, segment) for r in rows]
        chains[b] = [f"{op} {_ctx(b)} {r} {s} {segment}\n" for r, s in recs]
    text = _header(SimpleNamespace(geometry=g)) + "PHASE 0 stream\n"
    for b in banks:
        text += f"CHAIN {b}\n" + "".join(chains[b])
    return text


STREAMS = [
    ("16 Banks, whole rows", list(range(16)), BURSTS, "row"),
    ("4 Banks (4 BG), whole rows", [0, 1, 2, 3], BURSTS, "row"),
    ("2 Banks (2 BG), whole rows", [0, 1], BURSTS, "row"),
    ("2 Banks (same BG), whole rows", [0, 4], BURSTS, "row"),
    ("1 Bank, whole rows", [0], BURSTS, "row"),
    ("2 Banks (2 BG), 16-burst records, row order", [0, 1], 16, "row"),
    ("2 Banks (2 BG), 16-burst records, instance order", [0, 1], 16, "instance"),
    ("16 Banks, 16-burst records, instance order", list(range(16)), 16, "instance"),
]


def run_stream(out, name, op, banks, segment, order, refresh=True):
    out.mkdir(parents=True, exist_ok=True)
    trace = out / "trace.pud"
    trace.write_text(stream_trace(op, banks, segment, order))
    front, memory, tck_ps = simulation_config(trace, SimpleNamespace(ideal_salp=False), refresh=refresh,
                                              energy_path=out / "energy.json")
    sim = ramulator.Simulation(front, memory)
    try:
        sim.run()
        stats = sim.stats
    finally:
        sim.finalize()
    record = json.loads((out / "energy.json.ch0").read_text())
    cycles = stats["memory_system"]["controller"]["cycles"]
    nbytes = ROWS * BURSTS * 64
    ns = cycles * tck_ps / 1000
    c, d = record["constants"], record["derived"]
    val = lambda x: x["value"] if isinstance(x, dict) else x
    chips = record["chips"]
    idd = val(c["idd4r" if op == "RD" else "idd4w"])
    vdd, vpp, ipp3n = val(c["vdd"]), val(c["vpp"]), val(c["ipp3n"])
    rate = ROWS * BURSTS / ns  # bursts per ns
    e_io = val(d["E_IO"]) if "E_IO" in d else None
    t = record["totals_nj"]
    closed_full = chips * (vdd * idd + vpp * ipp3n)  # mW at 100% data-bus utilization
    util = ROWS * BURSTS * 4 / cycles
    p_idd3n = chips * (vdd * val(c["idd3n"]) + vpp * ipp3n)
    closed_util = p_idd3n + util * (closed_full - p_idd3n)
    return dict(
        stream=name, op=op, banks=len(banks), segment_bursts=segment, order=order, refresh=refresh,
        cycles=cycles, ck_per_burst=cycles / (ROWS * BURSTS), gbps=nbytes / ns, efficiency=nbytes / ns / 19.2,
        refreshes=record["command_counts"].get("REFab", {}).get("1", 0),
        acts=sum(record["command_counts"].get("ACT", {}).values()),
        plugin_avg_mw=t["total"] / ns * 1000,
        plugin_avg_without_io_ref_mw=(t["total"] - t["io"] - t["refresh"]) / ns * 1000,
        closed_form_idd_mw_full_util=closed_full, closed_form_idd_mw_at_util=closed_util,
        io_mw=t["io"] / ns * 1000, io_closed_mw=(e_io * rate * 1000) if e_io else None,
        data_bus_utilization=util)


def primitive_rows(root):
    rows = []
    for fmt, variant in (("int8", "l0"), ("fp8-e4m3", "l0"), ("fp8-e5m2", "l0"), ("fp8-e4m3", "l3-ftz")):
        for k in (1, 4):
            w = workload_for(fmt, 2, 2, L=64, G=1, n_inst=2, k=k, arith_variant=variant)
            costs = e2e.primitive_costs(w, root / "primitive_costs.json")
            seen = set()
            for prog in w.programs.values():
                for req in prog.requests(w.layout, w.layout.row_sets[0]):
                    key = f"{w.layout.geometry['name']}|{req[0]}|{len(req)}|k{k}|ideal0"
                    if key in seen:
                        continue
                    seen.add(key)
                    rows.append(dict(format=fmt, arith_variant=variant, k=k, opcode=req[0],
                                     operand_rows=len(req) - 8, cycles=costs[key]["cycles"],
                                     commands=costs[key]["commands"],
                                     ns=costs[key]["cycles"] * 0.833))
            # Program totals of one MUL and one ADD.
            for name in (w.layout.arith["mul"], w.layout.arith["add"]):
                rows.append(dict(format=fmt, arith_variant=variant, k=k, opcode=f"program:{name}",
                                 operand_rows=None, cycles=None, commands=None, ns=None,
                                 primitives=w.layout.arith["primitive_count"][name],
                                 temporary_rows=w.layout.arith["temporary_rows"][name]))
    return rows


def _write(name, rows):
    DATA.mkdir(parents=True, exist_ok=True)
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with open(DATA / name, "w", newline="") as stream:
        w = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", type=Path, default=Path("build/pud-e2e/p5-calibration"))
    args = p.parse_args(argv)
    rows = []
    for i, (name, banks, segment, order) in enumerate(STREAMS):
        for op in ("RD", "WR"):
            for refresh in (True, False):
                r = run_stream(args.out / f"s{i}-{op}-{int(refresh)}", name, op, banks, segment, order, refresh)
                rows.append(r)
                print(f"{name:50s} {op} refresh={int(refresh)}: {r['ck_per_burst']:.2f} CK/burst, "
                      f"{r['gbps']:.2f} GB/s ({r['efficiency']:.3f}), plugin {r['plugin_avg_without_io_ref_mw']:.0f} mW "
                      f"vs IDD closed form {r['closed_form_idd_mw_at_util']:.0f} mW")
    _write("calibration_streams.csv", rows)
    prim = primitive_rows(args.out)
    _write("calibration_primitives.csv", prim)
    for r in prim:
        print(r)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
