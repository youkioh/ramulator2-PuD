"""CLI: generate and simulate one d/u decode step.

Example:
  python -m tools.pud_du_generator --shape llama3.1-8b --format fp8-e4m3 \
      --du 4,8 --k 1 --out build/pud-du/llama8b-4-8-k1
"""
import argparse
import json
from pathlib import Path

from .layout import DOT_MODES, FORMATS, TRANSFER_GRANULARITIES
from .shapes import C_SYS_DEFAULT, SHAPES
from .simulate import run, workload_for


def _du(text):
    values = [int(v) for v in text.split(",")]
    if len(values) not in (2, 4):
        raise argparse.ArgumentTypeError("--du takes d_s,u_s or d_s,u_s,d_c,u_c")
    return values if len(values) == 4 else values + [None, None]


def _host(text):
    label, _, cycles = text.partition("=")
    return label, int(cycles)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--shape", choices=SHAPES)
    parser.add_argument("--L", type=int)
    parser.add_argument("--G", type=int)
    parser.add_argument("--n-inst", type=int)
    parser.add_argument("--c-sys", type=int, default=C_SYS_DEFAULT)
    parser.add_argument("--format", choices=FORMATS, default="fp8-e4m3")
    parser.add_argument("--arith-variant", default="l0",
                        help="l0 (existing arithmetic) or a corrected FP8 level, e.g. l3-ftz")
    parser.add_argument("--no-optimized-add", action="store_true",
                        help="corrected level with the unoptimized ADD datapath")
    parser.add_argument("--dot", choices=DOT_MODES, default="mul-add",
                        help="per-slot arithmetic: mul-add (default) or one fused dot product (opt-in)")
    parser.add_argument("--du", type=_du, required=True, help="d_s,u_s[,d_c,u_c]")
    parser.add_argument("--k", type=int, default=1)
    parser.add_argument("--ideal-salp", action="store_true")
    parser.add_argument("--transfer-granularity", choices=TRANSFER_GRANULARITIES, default="ideal")
    parser.add_argument("--host", type=_host, action="append", default=[], metavar="LABEL=CYCLES",
                        help="HOST cycles of a phase (repeatable; default 0)")
    parser.add_argument("--no-refresh", action="store_true")
    parser.add_argument("--energy", action="store_true", help="attach the PuDEnergy plugin")
    parser.add_argument("--energy-trace", action="store_true")
    parser.add_argument("--command-trace", action="store_true")
    parser.add_argument("--generate-only", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    d_s, u_s, d_c, u_c = args.du
    workload = workload_for(args.format, d_s, u_s, d_c, u_c, shape=args.shape, L=args.L, G=args.G,
                            n_inst=args.n_inst, c_sys=args.c_sys, k=args.k, ideal_salp=args.ideal_salp,
                            transfer_granularity=args.transfer_granularity,
                            arith_variant=args.arith_variant,
                            optimized_add=not args.no_optimized_add, dot=args.dot)
    result = run(workload, args.out, shape=args.shape, c_sys=args.c_sys, host_cycles=dict(args.host),
                 refresh=not args.no_refresh, energy=args.energy, energy_trace=args.energy_trace,
                 command_trace=args.command_trace, generate_only=args.generate_only)
    if args.generate_only:
        trace = result["manifest"]["trace"]
        print(f"trace {trace['bytes']} B, {trace['lines']} lines, "
              f"{result['trace_generation_seconds']:.1f} s")
    else:
        print(json.dumps(dict(variant=result["variant"], cycles=result["cycles"],
                              latency_ns=result["latency_ns"], breakdown_cycles=result["breakdown_cycles"],
                              trace_bytes=result["trace_bytes"],
                              simulation_wall_seconds=round(result["simulation_wall_seconds"], 2)),
                         indent=2))


if __name__ == "__main__":
    main()
