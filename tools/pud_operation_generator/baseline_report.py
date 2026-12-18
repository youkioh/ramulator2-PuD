"""Cost and floating-point step breakdown of the baseline FP8 fused dot product.

Run from the repository root::

    python3 -m tools.pud_operation_generator.baseline_report [--d 4 8 16] [--json OUT]

Every operation is ``majgraph.fp8_dot_product`` (exact products, exact
fixed-point sum, one conversion to binary32) built three ways from the same
graph: ``unoptimized`` (``majgraph.emit``, every operand copied), ``in-place``
(only the last-reference copy removal of ``baseline.reduce_copies``) and
``baseline`` (all prior-work copy reductions, ``baseline.compile_baseline``).

Time is the DDR4-2400R controller-cycle model of the accepted PRADA timing
decision for one serial chain: RowCopy ``56 + 5 * destinations`` CK, MAJ3 66,
MAJ5 76, NOT 99, NOT_COPY ``99 + 5 * destinations``, plus 1 CK per request;
``tCK = 0.833 ns``. It is not a simulator run (``tools.pud_du_generator`` runs
the same sequences through Ramulator2).

Each primitive is charged to the graph node it was emitted for and that node to
the step of the floating-point algorithm that first created it
(``STEPS``; a rewritten node takes the step of the original node). A coalesced
RowCopy is charged to the node of the copy it was merged into.
"""

import argparse
from collections import Counter
import json

from . import baseline as bl
from . import majgraph as mg
from .fp8 import E4M3, E5M2
from .lowering import lower_to_physical, make_default_physical_layout
from .nvfp4_dot import Tagger

TCK_NS = 0.833
FORMATS = {"e4m3": E4M3, "e5m2": E5M2}
# step of the ``mark`` hook of ``majgraph.fp8_dot_product`` -> (group, description)
STEPS = {
    "inputs": ("other", "inputs"),
    "hidden bit": ("operand unpacking", "hidden bit (exponent field != 0)"),
    "exponent count": ("operand unpacking", "exponent - 1 (0 for a subnormal)"),
    "significand product": ("significand multiplication", "significand x significand"),
    "exponent sum": ("exponent addition", "exponent + exponent"),
    "shift": ("alignment shift", "shift the product left by the exponent sum"),
    "sign": ("sign handling", "product sign and conditional inversion"),
    "integer sum": ("fixed-point accumulation", "add the aligned product to the running sum"),
    "magnitude": ("sign handling", "two's complement sum -> sign and magnitude"),
    "leading-one search": ("normalization", "leading-one detection"),
    "normalization shift": ("normalization", "normalization shift"),
    "rounding decision": ("rounding", "guard / sticky and round-up decision"),
    "rounding increment": ("rounding", "significand increment"),
    "result exponent": ("result exponent", "exponent from the leading-one position"),
    "zero-result mask": ("other", "zero result"),
    "output copy": ("other", "result copy"),
}
GROUPS = ("operand unpacking", "significand multiplication", "exponent addition", "alignment shift",
          "sign handling", "fixed-point accumulation", "normalization", "rounding", "result exponent",
          "other")
VARIANTS = ("unoptimized", "in-place", "baseline")
BLOCKS = True       # MAJ-node reduction per step of the operation (False: whole graph at once)
MAJ5 = True         # False: 3-input majority only (no MAJ5 substitution)
MAX_DESTINATIONS = None     # destinations of one RowCopy (None: no limit)
TYPES = ("RowCopy", "TRA", "5RA", "NOT", "NOT_COPY")


def primitive_ck(opcode, row_count):
    if opcode == "RowCopy":
        return 56 + 5 * (row_count - 1) + 1
    if opcode == "NOT_COPY":
        return 99 + 5 * (row_count - 1) + 1
    return {"TRA": 66, "5RA": 76, "NOT": 99}[opcode] + 1


def build(format_, d, variant, *, mig=True):
    """(builder, record, tagger) of one fused dot product."""
    tagger = Tagger()
    blocks = [] if BLOCKS else None

    def mark(graph, step):
        tagger.mark(graph, *STEPS[step])
        if BLOCKS:
            blocks.append(len(graph.nodes))
    describe = mg.fp8_dot_product(format_, d, mark)
    builder, record = bl.compile_baseline(describe, mig=mig, reduce=variant == "baseline",
                                          blocks=blocks, maj5=MAJ5,
                                          max_destinations=MAX_DESTINATIONS)
    if variant == "in-place":
        record["copies"] = bl.reduce_copies(builder, coalesce=False)
    graph = record["graphs"][0]
    tagger.mark(graph, *STEPS["zero-result mask"])
    return builder, record, tagger


def measure(format_, d, variant, *, mig=True):
    """Counts, CK and rows of one fused dot product, with the per-step attribution."""
    builder, record, tagger = build(format_, d, variant, mig=mig)
    new = record["graphs"][2]
    lowered = lower_to_physical(builder, make_default_physical_layout(builder, 8192))
    counts, ck = Counter(), Counter()
    by_step_count, by_step_ck, by_step_type = Counter(), Counter(), Counter()
    destinations = Counter()
    for p in lowered.primitives:
        cost = primitive_ck(p.opcode, len(p.physical_rows))
        counts[p.opcode] += 1
        ck[p.opcode] += cost
        if p.stage.startswith("node "):
            key = tagger.parts[new.origin[int(p.stage[5:])]]
        else:
            key = STEPS["output copy"]
        by_step_count[key] += 1
        by_step_ck[key] += cost
        by_step_type[key + (p.opcode,)] += cost
        if p.opcode == "RowCopy":
            destinations[len(p.physical_rows) - 1] += 1
    return dict(
        format=format_.name, d=d, variant=variant, gates=record["gates"], nodes=record["nodes"],
        mig=record.get("mig"), copies=record.get("copies"),
        counts=dict(counts), ck=dict(ck), total_ck=sum(ck.values()),
        latency_us=sum(ck.values()) * TCK_NS / 1000,
        inputs=len(lowered.designated_inputs), constants=len(lowered.designated_constants),
        results=len(lowered.designated_outputs), temporaries=lowered.additional_temporary_rows,
        steps={key: (by_step_count[key], by_step_ck[key]) for key in by_step_count},
        step_types={key: value for key, value in by_step_type.items()},
        destinations=dict(sorted(destinations.items())))


def group_shares(result):
    total = result["total_ck"]
    shares = Counter()
    for (group, _), (_, ck) in result["steps"].items():
        shares[group] += ck
    return {group: shares[group] / total for group in GROUPS}


def print_report(results):
    print("FP8 fused dot product -> binary32: primitives, time (CK model) and rows of one column")
    print(f"{'format':6s} {'d':>3} {'variant':12s} " + " ".join(f"{t:>8}" for t in TYPES)
          + f" {'total':>7} {'CK':>9} {'us':>8} {'vs unopt':>8} {'temp':>5} {'rows':>5}")
    base = {}
    for r in results:
        key = (r["format"], r["d"])
        if r["variant"] == "unoptimized":
            base[key] = r["total_ck"]
        rows = r["inputs"] + r["constants"] + r["results"] + r["temporaries"]
        print(f"{r['format']:6s} {r['d']:>3} {r['variant']:12s} "
              + " ".join(f"{r['counts'].get(t, 0):>8}" for t in TYPES)
              + f" {sum(r['counts'].values()):>7} {r['total_ck']:>9} {r['latency_us']:>8.1f} "
              f"{r['total_ck'] / base[key]:>8.3f} {r['temporaries']:>5} {rows:>5}")
    print("rows = inputs + constants + 32 result rows + temporaries (default layout).")

    print("\nGate-level size (MAJ3 before / after the node reduction, MAJ3 + MAJ5 emitted)")
    for r in results:
        if r["variant"] == "baseline":
            mig = r["mig"] or {}
            print(f"{r['format']:6s} {r['d']:>3} gates {r['gates'][3]:>6}  after MIG reduction "
                  f"{mig.get('after', '-'):>6}  emitted MAJ3 {r['nodes'][3]:>6} MAJ5 {r['nodes'][5]:>6}  "
                  f"rules {mig.get('applied', {})}")

    print("\nCopy reductions of the baseline (see baseline.reduce_copies)")
    for r in results:
        if r["variant"] == "baseline":
            c = r["copies"]
            print(f"{r['format']:6s} {r['d']:>3} in-place {c['in_place']:>6}  result rows {c['result_rows']:>6}  "
                  f"coalesced copies {c['coalesced_copies']:>6} ({c['coalesced_destinations']} destinations)  "
                  f"live rows {c['peak_live_rows']} (limit {c['budget']})  "
                  f"destinations per RowCopy {r['destinations']}")

    for variant in ("baseline", "unoptimized"):
        chosen = [r for r in results if r["variant"] == variant]
        print(f"\nShare of the time by floating-point step group ({variant})")
        print(f"{'group':28s} " + " ".join(f"{r['format']}/{r['d']:<3}".rjust(10) for r in chosen))
        shares = [group_shares(r) for r in chosen]
        for group in GROUPS:
            print(f"{group:28s} " + " ".join(f"{100 * s[group]:>9.1f}%" for s in shares))

    for r in results:
        if r["variant"] != "baseline":
            continue
        print(f"\n{r['format']} d={r['d']} baseline by step: group, step, primitives, CK, share, "
              "of which RowCopy / NOT_COPY+NOT / MAJ3+MAJ5")
        total = r["total_ck"]
        for key in sorted(r["steps"], key=lambda k: (GROUPS.index(k[0]), -r["steps"][k][1])):
            count, ck = r["steps"][key]
            part = lambda *ops: sum(r["step_types"].get(key + (op,), 0) for op in ops) / ck
            print(f"{key[0]:28s} {key[1]:46s} {count:>6} {ck:>8} {100 * ck / total:>5.1f}%   "
                  f"{100 * part('RowCopy'):>4.0f}% / {100 * part('NOT_COPY', 'NOT'):>4.0f}% / "
                  f"{100 * part('TRA', '5RA'):>4.0f}%")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--d", type=int, nargs="+", default=[4, 8, 16])
    parser.add_argument("--formats", nargs="+", choices=FORMATS, default=list(FORMATS))
    parser.add_argument("--no-mig", action="store_true", help="skip the MAJ-node reduction (mig_opt)")
    parser.add_argument("--json")
    args = parser.parse_args(argv)
    results = [measure(FORMATS[name], d, variant, mig=not args.no_mig)
               for name in args.formats for d in args.d for variant in VARIANTS]
    print_report(results)
    if args.json:
        dump = []
        for r in results:
            r = dict(r, groups=group_shares(r))
            r["steps"] = [dict(group=k[0], step=k[1], primitives=v[0], ck=v[1]) for k, v in r["steps"].items()]
            r["step_types"] = [dict(group=k[0], step=k[1], opcode=k[2], ck=v) for k, v in r["step_types"].items()]
            dump.append(r)
        with open(args.json, "w") as handle:
            json.dump(dump, handle, indent=2)


if __name__ == "__main__":
    main()
