"""End-to-end decode-step attention layer on one PuD DDR4 channel (WU4.2).

Authority: docs/pud/decisions/pud-e2e-attention-host-model.md (H),
pud-energy-power-model.md (E), pud-fullrow-salp-du-workload.md (W).

One configuration per (shape, format, arithmetic variant, (d,u), k); ``--du``
and ``--k`` take several values for a sweep (cartesian product, run with
``--jobs`` workers). Each run is cached under ``--out`` by a hash of its full
configuration (``tools.pud_du_generator.e2e.config_key``); ``--force`` reruns.
Every result is ``<run dir>/result.json`` (schema ``pud-e2e-result`` v1) and
``<run dir>/result.csv`` (one flat row); ``--csv`` collects the rows of all
runs of the invocation into one file. Infeasible (d,u,k) are reported and
skipped.

Examples:
  python -m experiments.pud_e2e_attention --shape llama3.1-8b --format fp8-e4m3 --du 4,8 --k 1
  python -m experiments.pud_e2e_attention --shape llama3.1-8b --du 4,8 8,4 2,8 --k 1 2 4 \\
      --arith-variant l3-ftz --baseline simulated --jobs 4 --csv build/pud-e2e/sweep.csv
  python -m experiments.pud_e2e_attention --shape llama3.1-8b --k 1 --list-candidates
  python -m experiments.pud_e2e_attention --shape llama3.1-8b --du 4,4 --k 4 --batch capacity

Geometry (W §10a): ``--rows-per-subarray 512`` (default; r512 profile, Score and
Context in separate subarrays) or ``1024`` (v1 profile, the phase-5 results).
``--batch capacity`` sets B to the capacity-derived B_max(shape, d, u) with all
layers resident (``tools.pud_du_generator.capacity``); every run reports its
capacity check (``capacity`` in result.json, ``capacity.*`` CSV columns).
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
import itertools
import json
from pathlib import Path
import sys

from tools.pud_du_generator import capacity, e2e
from tools.pud_du_generator.host_model import HOST_DEFAULTS
from tools.pud_du_generator.layout import FORMATS, TRANSFER_GRANULARITIES, TRANSFER_ORDERS, LayoutError
from tools.pud_du_generator.shapes import SHAPES

DEFAULT_OUT = Path("build/pud-e2e")


def _du(text):
    values = [int(v) for v in text.split(",")]
    if len(values) not in (2, 4):
        raise argparse.ArgumentTypeError("--du takes d_s,u_s or d_s,u_s,d_c,u_c")
    return tuple(values)


def _value(text):
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _assign(text):
    name, sep, value = text.partition("=")
    if not sep:
        raise argparse.ArgumentTypeError("expected NAME=VALUE")
    return name, _value(value)


def parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--shape", choices=SHAPES, required=True)
    p.add_argument("--format", choices=FORMATS, default="fp8-e4m3")
    p.add_argument("--arith-variant", default="l0",
                   help="l0 (existing arithmetic) or an opt-in corrected FP8 level, e.g. l3-ftz")
    p.add_argument("--no-optimized-add", action="store_true")
    p.add_argument("--du", type=_du, nargs="+", default=[(4, 8)], help="d_s,u_s[,d_c,u_c] (several: sweep)")
    p.add_argument("--k", type=int, nargs="+", default=[1])
    p.add_argument("--ideal-salp", action="store_true", help="admit k = 32, 64 (k*-ideal variants)")
    p.add_argument("--baseline", choices=e2e.BASELINES, default="simulated")
    p.add_argument("--no-refresh", action="store_true", help="NoRefresh (validation V5 only)")
    p.add_argument("--transfer-granularity", choices=TRANSFER_GRANULARITIES, default="ideal")
    p.add_argument("--transfer-order", choices=TRANSFER_ORDERS, default="instance",
                   help="WR/RD record order per Bank chain (sensitivity; default instance)")
    p.add_argument("--salp-penalty", type=int, default=0, metavar="CK",
                   help="pud_salp_local_edge_penalty for k > 1 requests (sensitivity; default 0)")
    p.add_argument("--L", type=int, help="scaled-down context length")
    p.add_argument("--G", type=int, help="scaled-down queries per KV head")
    p.add_argument("--n-inst", type=int, help="scaled-down instances per channel")
    p.add_argument("--rows-per-subarray", type=int, choices=(512, 1024), default=512)
    p.add_argument("--batch", help="batch B: an integer, or 'capacity' for B_max(shape, d, u) (default: W §9)")
    p.add_argument("--layers-resident", type=int, help="layers resident for the capacity check (default: all)")
    p.add_argument("--reserved-fraction", type=float, default=0.0,
                   help="fraction of every DIMM reserved for non-KV data [A] (default 0)")
    p.add_argument("--packing", choices=capacity.POLICIES, default=capacity.DEFAULT_POLICY)
    p.add_argument("--host-param", type=_assign, action="append", default=[], metavar="NAME=VALUE",
                   help="host-model parameter: " + ", ".join(HOST_DEFAULTS))
    p.add_argument("--energy-param", type=_assign, action="append", default=[], metavar="NAME=VALUE",
                   help="PuDEnergy plugin parameter (e.g. io_energy_pj_per_bit=5.5)")
    p.add_argument("--trace-window-ck", type=int, default=e2e.TRACE_WINDOW_CK_DEFAULT)
    p.add_argument("--predictor", action="store_true", help="add the H §6a analytical predictor")
    p.add_argument("--list-candidates", action="store_true",
                   help="print feasible (d,u) with predictor estimates and exit (no step simulation)")
    p.add_argument("--keep-trace", action="store_true", help="keep trace.pud of each run")
    p.add_argument("--force", action="store_true", help="ignore cached results")
    p.add_argument("--jobs", type=int, default=1)
    p.add_argument("--csv", type=Path, help="write the flat rows of all runs here")
    p.add_argument("--out", type=Path, default=DEFAULT_OUT, help="cache root")
    return p


def _capacity_options(args):
    opts = {}
    if args.layers_resident is not None:
        opts["layers"] = args.layers_resident
    if args.reserved_fraction:
        opts["reserved_fraction"] = args.reserved_fraction
    if args.packing != capacity.DEFAULT_POLICY:
        opts["policy"] = args.packing
    return opts


def _shape(args, du):
    """W §9 shape name, or a shape dict at the requested batch (label ``<shape>-B<B>``)."""
    if args.batch is None:
        return args.shape
    if args.batch == "capacity":
        B = capacity.capacity_batch(args.shape, args.format, du, rows_per_subarray=args.rows_per_subarray,
                                    layers=args.layers_resident, reserved_fraction=args.reserved_fraction,
                                    policy=args.packing, arith_variant=args.arith_variant,
                                    optimized_add=not args.no_optimized_add)
        if B < 1:
            raise LayoutError("no batch fits the DRAM at this (d,u)")
    else:
        B = int(args.batch)
    return dict(SHAPES[args.shape], B=B, name=f"{args.shape}-B{B}")


def _configs(args):
    for du, k in itertools.product(args.du, args.k):
        try:
            config = e2e.make_config(
                _shape(args, du), args.format, du, k, arith_variant=args.arith_variant,
                optimized_add=not args.no_optimized_add, ideal_salp=args.ideal_salp,
                transfer_granularity=args.transfer_granularity, refresh=not args.no_refresh,
                L=args.L, G=args.G, n_inst=args.n_inst, host=dict(args.host_param),
                energy=dict(args.energy_param), trace_window_ck=args.trace_window_ck,
                transfer_order=args.transfer_order,
                controller=dict(pud_salp_local_edge_penalty=args.salp_penalty),
                capacity=_capacity_options(args), rows_per_subarray=args.rows_per_subarray)
            e2e.build_workload(config)
        except LayoutError as error:
            yield du, k, None, str(error)
            continue
        yield du, k, config, None


def _run(job):
    config, out, baseline, predictor, force, force_baseline, keep_trace = job
    return e2e.compose(config, out, baseline_mode=baseline, predictor=predictor, force=force,
                       force_baseline=force_baseline, keep_trace=keep_trace)


def summary_line(result):
    lat, h = result["latency"], result["latency"]["headline_ns"]
    c = result["config"]
    cmp = result.get("comparison") or {}
    return (f"{c['shape']} {c['format']}/{c['arith_variant']} du={tuple(c['du'])} k={c['k']}: "
            f"{lat['ns'] / 1e3:.1f} us (pud {h['pud'] / 1e3:.1f}, readback {h['readback'] / 1e3:.1f}, "
            f"host acc {h['host_accumulation'] / 1e3:.1f}, write {h['write'] / 1e3:.1f}, "
            f"host other {h['host_other'] / 1e3:.1f}) "
            f"core {result['throughput']['core_flops_per_s_system'] / 1e9:.2f} GFLOPS(sys) "
            f"FLOPS/J core {result['flops_per_j']['core']:.3g} layer+host {result['flops_per_j']['layer_with_host']:.3g}"
            + (f" speedup vs proc-only(sim) {cmp['speedup_vs_simulated']:.3f}" if "speedup_vs_simulated" in cmp else "")
            + (f" capacity: B={c['shape_dims']['B']} <= B_max {result['capacity']['B_max']}"
               f" ({'feasible' if result['capacity']['feasible'] else 'INFEASIBLE'})"
               if result.get("capacity") else "")
            + (" [cached]" if result.get("cached") else "")
            + f" -> {result['directory']}")


def list_candidates(args):
    """H §6a: every feasible (d,u) per k, ascending by predicted step latency."""
    for k in args.k:
        template = e2e.make_config(
            args.shape, args.format, (1, 1), k, arith_variant=args.arith_variant,
            optimized_add=not args.no_optimized_add, ideal_salp=args.ideal_salp,
            transfer_granularity=args.transfer_granularity, refresh=not args.no_refresh,
            L=args.L, G=args.G, n_inst=args.n_inst, host=dict(args.host_param),
            rows_per_subarray=args.rows_per_subarray)
        for entry in e2e.predict_candidates(template, args.out / "primitive_costs.json"):
            print(f"k={k} (d,u)=({entry['d']},{entry['u']}) rows={entry['rows']} "
                  f"row_sets={entry['row_sets']} predicted {entry['total_ns'] / 1e3:.1f} us")


def main(argv=None):
    args = parser().parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    if args.list_candidates:
        list_candidates(args)
        return 0
    jobs, skipped = [], []
    for du, k, config, error in _configs(args):
        if config is None:
            skipped.append((du, k, error))
            print(f"skip du={du} k={k}: {error}", file=sys.stderr)
        else:
            jobs.append((config, args.out, args.baseline, args.predictor, args.force, False, args.keep_trace))
    # The processor-only baseline does not depend on (d,u,k): run it once up
    # front (shared through its own cache key), then every job reuses it.
    if jobs and args.baseline == "simulated":
        for key, config in {e2e.config_key(e2e.baseline_config(j[0])): j[0] for j in jobs}.items():
            e2e.baseline(config, args.out, "simulated", force=args.force)
    if args.jobs > 1 and len(jobs) > 1:
        with ProcessPoolExecutor(args.jobs) as pool:
            results = list(pool.map(_run, jobs))
    else:
        results = [_run(j) for j in jobs]
    for result in results:
        print(summary_line(result))
    if args.csv and results:
        rows = [e2e.flat_row(r) for r in results]
        fields = list(dict.fromkeys(k for r in rows for k in r))
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        with open(args.csv, "w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
