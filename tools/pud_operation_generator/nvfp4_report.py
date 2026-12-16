"""Cost of the exploratory NVFP4 fused dot product next to the INT8/FP8 fused ones.

Run ``python3 -m tools.pud_operation_generator.nvfp4_report`` from the
repository root. Every operation is built by the baseline pipeline
(``majgraph.compile_circuit``) and lowered once with the default physical
layout (row limit raised for counting only). Latency is the sum of the
isolated latencies of the primitives of one column
(``fp8_corrected_report.primitive_latency_ns``: continuous-time PRADA values,
RowCopy/NOT_COPY + 4 ns per destination beyond the first); all columns of a
row execute the same sequence at once. It is not a simulator run.

The NVFP4 stage and category tables attribute each primitive to the graph node
it was emitted for, and that node to the stage and the step (with its category,
``nvfp4_dot.CATEGORIES``) that first created it; a rewritten node takes the
attribution of the original node whose rewrite created it.

The last tables apply the same categories to E4M3: the fused dot product
(``majgraph.fp8_dot_product`` through its ``mark`` hook), and the dot product of
``tools/pud_du_generator``'s default ``mul-add`` mode (d ``fp8-e4m3-mul`` and
d-1 serial ``fp8-e4m3-add``, whose primitives are charged by trace index to the
steps of the ``mark`` hook of ``fp8._build_fp8_mul`` / ``_build_fp8_add``).
"""

from collections import Counter

from . import majgraph as mg
from . import nvfp4_dot as nd
from .fp8 import E4M3
from .fp8_corrected_report import PRIMITIVE_NAMES, primitive_latency_ns
from .lowering import lower_to_physical, make_default_physical_layout

TYPES = ("RowCopy", "TRA", "5RA", "NOT", "NOT_COPY")


def compile_tagged(describe, tagger=None):
    """``compile_circuit`` with the stage of each emitted primitive recoverable.

    Returns (builder, original graph, original outputs, rewritten graph, rewritten outputs).
    """
    graph = mg.Graph()
    outputs = describe(graph)
    new, new_outputs = mg.rewrite(graph, outputs)
    needs_one = any(mg.CONST1 in new.nodes[n][1] for n in new.reachable(new_outputs)
                    if new.nodes[n][0] == "maj") or mg.CONST1 in new_outputs
    builder = mg.emit(new, new_outputs, constants=("zero", "one") if needs_one else ("zero",))
    return builder, graph, outputs, new, new_outputs


def inverted_literals(graph, outputs):
    """Distinct inverted signals feeding live majority nodes (each needs a NOT or NOT_COPY)."""
    live = graph.reachable(outputs)
    return len({lit for n in live if graph.nodes[n][0] == "maj"
                for lit in graph.nodes[n][1] if lit & 1 and lit > mg.CONST1})


def measure(describe):
    builder, graph, outputs, new, new_outputs = compile_tagged(describe)
    lowered = lower_to_physical(builder, make_default_physical_layout(builder, 8192))
    counts, time = Counter(), Counter()
    for p in lowered.primitives:
        counts[p.opcode] += 1
        time[p.opcode] += primitive_latency_ns(p.opcode, len(p.physical_rows))
    total_rows = lowered.designated_rows + lowered.additional_temporary_rows
    return {
        "before": graph.count(outputs), "after": new.count(new_outputs),
        "inverted": inverted_literals(new, new_outputs),
        "counts": counts, "time": time,
        "inputs": len(lowered.designated_inputs), "constants": len(lowered.designated_constants),
        "results": len(lowered.designated_outputs), "temp": lowered.additional_temporary_rows,
        "rows": total_rows,
    }


def operations():
    yield "NVFP4 V1 block dot", 16, nd.nvfp4_block_dot(16)
    yield "NVFP4 V2 scaled block", 16, nd.nvfp4_scaled_block(16)
    for length in (16, 32, 64):
        yield "NVFP4 V3 GST-FDPA", length, nd.nvfp4_gst_fdpa(length)
    for d in (16, 32, 64):
        yield "INT8->INT32", d, mg.int8_dot_product(d)
    for d in (16, 32, 64):
        yield "E4M3->FP32", d, mg.fp8_dot_product(E4M3, d)


def attributed_cost(describe, tagger, last_stage):
    """Primitives and time keyed by (stage, category, part) of the graph node each
    primitive was emitted for (``Tagger``; rewritten nodes via ``new.origin``).

    Primitives emitted for no node (the final output copies) get ``last_stage``
    and the category ``output copy``. A NOT that makes a shared inverted value
    is charged to the first node using it (``emit``)."""
    builder, graph, outputs, new, new_outputs = compile_tagged(describe)
    tagger(graph, last_stage)

    def key(name):
        if name.startswith("node "):
            node = new.origin[int(name[5:])]
            return (tagger.tags[node],) + tagger.parts[node]
        return last_stage, "output copy", "output copy"

    lowered = lower_to_physical(builder, make_default_physical_layout(builder, 8192))
    counts, time = Counter(), Counter()
    for p in lowered.primitives:
        k = key(p.stage)
        counts[k] += 1
        time[k] += primitive_latency_ns(p.opcode, len(p.physical_rows))
    return counts, time


def category_variants():
    yield "NVFP4 V1 block dot", 16, lambda t: nd.nvfp4_block_dot(16, t), "block sums"
    yield "NVFP4 V2 scaled block", 16, lambda t: nd.nvfp4_scaled_block(16, t), "scale multiply/exp add"
    for length in (16, 32, 64):
        yield "NVFP4 V3 GST-FDPA", length, lambda t, n=length: nd.nvfp4_gst_fdpa(n, t), "normalize/RZ"


def stage_breakdown(length=64):
    """Primitives and time of V3 by the stage that created each graph node."""
    tagger = nd.Tagger()
    builder, graph, outputs, new, new_outputs = compile_tagged(nd.nvfp4_gst_fdpa(length, tagger), tagger)
    tagger(graph, "normalize/RZ")

    def stage_of(name):
        if name.startswith("node "):
            return tagger.tags[new.origin[int(name[5:])]]
        return "normalize/RZ"                         # the final output copies

    lowered = lower_to_physical(builder, make_default_physical_layout(builder, 8192))
    counts, time = {}, {}
    for p in lowered.primitives:
        stage = stage_of(p.stage)
        counts.setdefault(stage, Counter())[p.opcode] += 1
        time.setdefault(stage, Counter())[p.opcode] += primitive_latency_ns(p.opcode, len(p.physical_rows))
    gates_before, gates_after = Counter(), Counter()
    for n in graph.reachable(outputs):
        if graph.nodes[n][0] == "maj":
            gates_before[tagger.tags[n]] += 1
    for n in new.reachable(new_outputs):
        if new.nodes[n][0] == "maj":
            gates_after[tagger.tags[new.origin[n]], len(new.nodes[n][1])] += 1
    return counts, time, gates_before, gates_after


# FP8 attribution with the rules of ``nvfp4_dot.CATEGORIES``.
# Fused (``majgraph.fp8_dot_product``): step of its ``mark`` hook -> (stage, category).
FP8_DOT_STAGES = ("products", "integer sum", "conversion to binary32")
FP8_DOT_STEPS = {
    "inputs": ("inputs", "inputs"),
    **{step: ("products", category) for step, category in nd.PRODUCT_STEPS.items()},
    "integer sum": ("integer sum", "arithmetic"),
    "magnitude": ("conversion to binary32", "sign"),
    "leading-one search": ("conversion to binary32", "predicate"),
    "normalization shift": ("conversion to binary32", "select"),
    "rounding decision": ("conversion to binary32", "predicate"),     # sticky, RndAdd1
    "rounding increment": ("conversion to binary32", "arithmetic"),
    "result exponent": ("conversion to binary32", "arithmetic"),
    "zero-result mask": ("conversion to binary32", "select"),
}
# Element-wise MUL/ADD (``fp8._build_fp8_mul`` / ``_build_fp8_add``): step -> category.
FP8_MUL_STEPS = {
    "sign XOR": "sign", "significand product": "arithmetic", "fraction selection": "select",
    "exponent sum": "arithmetic", "bias subtraction": "arithmetic", "overflow flag": "predicate",
    "exponent clamp": "select", "neither-exponent-zero flag": "predicate",
    "zero-exponent mask": "select", "all-ones exponent propagation": "select",
    "output copy": "output copy",
}
FP8_ADD_STEPS = {
    "exponent difference": "predicate", "alignment predicates": "predicate",
    "alignment selection": "select", "common exponent selection": "select",
    "operand two's complement": "sign", "significand add": "arithmetic",
    "sum magnitude": "sign", "leading-bit predicates": "predicate",
    "fraction selection": "select",
    "exponent delta selection": "select",   # case_select of constants; the leading-bit position
    "exponent delta add": "arithmetic", "nonzero flag": "predicate",
    "zero-result mask": "select", "output copy": "output copy",
}


def fp8_dot_tagged(format_, d, tagger):
    """``majgraph.fp8_dot_product`` (same graph) with its nodes tagged for ``attributed_cost``."""
    def mark(graph, step):
        stage, category = FP8_DOT_STEPS[step]
        tagger(graph, stage)
        tagger.mark(graph, category, f"{format_.name.upper()} {step}" if stage == "products" else step)
    return mg.fp8_dot_product(format_, d, mark)


def elementwise_cost(build, format_, steps):
    """Primitives and time of one element-wise MUL/ADD keyed by (step's category, step).

    Lowered as ``fp8_corrected_report.cost_record`` (default layout); each primitive
    is charged to the step whose trace range holds its ``original_index``."""
    from bisect import bisect_right

    ends, names = [], []

    def mark(builder, step):
        ends.append(len(builder.trace))
        names.append(step)
    builder = build(format_, mark)
    if ends[-1] != len(builder.trace):
        raise AssertionError("trace primitives after the last step")
    lowered = lower_to_physical(builder, make_default_physical_layout(builder))
    counts, time = Counter(), Counter()
    for p in lowered.primitives:
        if builder.trace[p.original_index].op != p.opcode:
            raise AssertionError("original_index does not name the trace primitive")
        step = names[bisect_right(ends, p.original_index)]
        counts[steps[step], step] += 1
        time[steps[step], step] += primitive_latency_ns(p.opcode, len(p.physical_rows))
    return counts, time, len(builder.trace)


def main():
    rows = [(name, d, measure(describe)) for name, d, describe in operations()]
    print("Primitive counts (default-layout lowering) and share of the count")
    print(f"{'operation':22s} {'d/L':>3} " + " ".join(f"{PRIMITIVE_NAMES[t]:>15}" for t in TYPES) + f" {'total':>7}")
    for name, d, m in rows:
        total = sum(m["counts"].values())
        cells = " ".join(f"{m['counts'][t]:>7} ({100 * m['counts'][t] / total:4.1f}%)" for t in TYPES)
        print(f"{name:22s} {d:>3} {cells} {total:>7}")

    print("\nShare of the time (sum of primitive latencies of one column) and total latency")
    print(f"{'operation':22s} {'d/L':>3} " + " ".join(f"{PRIMITIVE_NAMES[t]:>9}" for t in TYPES) + f" {'latency us':>11}")
    for name, d, m in rows:
        total = sum(m["time"].values())
        cells = " ".join(f"{100 * m['time'][t] / total:>8.1f}%" for t in TYPES)
        print(f"{name:22s} {d:>3} {cells} {total / 1000:>11.1f}")

    print("\nRows (one interval allocation) and gate-level nodes")
    print(f"{'operation':22s} {'d/L':>3} {'input':>6} {'const':>5} {'result':>6} {'temp':>5} {'total':>6} "
          f"{'512':>4} {'1024':>5}  {'MAJ3 pre':>8} {'MAJ3':>6} {'MAJ5':>6} {'inv':>6}")
    for name, d, m in rows:
        fits = lambda limit: "yes" if m["rows"] <= limit else "no"
        print(f"{name:22s} {d:>3} {m['inputs']:>6} {m['constants']:>5} {m['results']:>6} {m['temp']:>5} "
              f"{m['rows']:>6} {fits(512):>4} {fits(1024):>5}  {m['before'][3]:>8} {m['after'][3]:>6} "
              f"{m['after'][5]:>6} {m['inverted']:>6}")
    print("temp: additional temporary rows beyond the designated input, constant, and result rows "
          "(result rows may hold intermediates). MAJ3 pre: MAJ3 nodes of the gate circuit before the "
          "rewrite; MAJ3/MAJ5: after node reduction and MAJ5 substitution; inv: distinct inverted "
          "signals feeding live nodes (inverters are edge attributes, not nodes).")

    counts, time, gates_before, gates_after = stage_breakdown(64)
    print("\nNVFP4 V3 L=64 by stage (node tagging; see the module docstring of nvfp4_dot)")
    print(f"{'stage':24s} {'MAJ3 pre':>8} {'MAJ3':>6} {'MAJ5':>6} " + " ".join(f"{PRIMITIVE_NAMES[t]:>8}" for t in TYPES)
          + f" {'prims':>7} {'prim %':>6} {'time us':>8} {'time %':>6}")
    all_prims = sum(sum(c.values()) for c in counts.values())
    all_time = sum(sum(c.values()) for c in time.values())
    for stage in nd.STAGES:
        c, t = counts.get(stage, Counter()), time.get(stage, Counter())
        print(f"{stage:24s} {gates_before[stage]:>8} {gates_after[stage, 3]:>6} {gates_after[stage, 5]:>6} "
              + " ".join(f"{c[x]:>8}" for x in TYPES)
              + f" {sum(c.values()):>7} {100 * sum(c.values()) / all_prims:>5.1f}% "
              f"{sum(t.values()) / 1000:>8.1f} {100 * sum(t.values()) / all_time:>5.1f}%")
    print(f"{'total':24s} {sum(gates_before.values()):>8} "
          f"{sum(v for (s, k), v in gates_after.items() if k == 3):>6} "
          f"{sum(v for (s, k), v in gates_after.items() if k == 5):>6} "
          + " ".join(f"{sum(c[x] for c in counts.values()):>8}" for x in TYPES)
          + f" {all_prims:>7} {'':>6} {all_time / 1000:>8.1f}")

    variants = []
    for name, d, factory, last in category_variants():
        tagger = nd.Tagger()
        counts, time = attributed_cost(factory(tagger), tagger, last)
        assert {k[0] for k in counts} <= set(nd.STAGES), "node with no stage"
        variants.append((name, d, counts, time))
    copies = any(k[1] == "output copy" for _, _, counts, _ in variants for k in counts)
    cats = nd.CATEGORIES + (("output copy",) if copies else ())
    by = lambda table, i, value: sum(v for k, v in table.items() if k[i] == value)

    _, _, counts, time = variants[-1]
    print("\nNVFP4 V3 L=64 by stage and category (of the step that first created each node; "
          "see CATEGORIES in nvfp4_dot); primitives / time us")
    print(f"{'stage':24s} " + " ".join(f"{c:>18}" for c in cats) + f" {'total':>18}")
    for stage in nd.STAGES + ("total",):
        row = {k: v for k, v in counts.items() if stage in ("total", k[0])}
        trow = {k: v for k, v in time.items() if stage in ("total", k[0])}
        print(f"{stage:24s} " + " ".join(f"{by(row, 1, c):>8} {by(trow, 1, c) / 1000:>9.1f}" for c in cats)
              + f" {sum(row.values()):>8} {sum(trow.values()) / 1000:>9.1f}")

    print("\nNVFP4 V3 L=64 by step: stage, category, step, primitives, time us, share of the time")
    total_time = sum(time.values())
    for key in sorted(counts, key=lambda k: (nd.STAGES.index(k[0]), cats.index(k[1]), -time[k])):
        print(f"{key[0]:24s} {key[1]:11s} {key[2]:36s} {counts[key]:>7} {time[key] / 1000:>8.1f} "
              f"{100 * time[key] / total_time:>5.1f}%")

    print("\nNVFP4 by category: primitives, time us, share of the time")
    print(f"{'operation':22s} {'d/L':>3} " + " ".join(f"{c:>24}" for c in cats) + f" {'total':>16}")
    for name, d, counts, time in variants:
        total = sum(time.values())
        print(f"{name:22s} {d:>3} " + " ".join(
            f"{by(counts, 1, c):>7} {by(time, 1, c) / 1000:>8.1f} {100 * by(time, 1, c) / total:>5.1f}%"
            for c in cats) + f" {sum(counts.values()):>7} {total / 1000:>8.1f}")

    fp8_rows(variants)


def _print_steps(counts, time, stage_order, cat_order):
    total_time = sum(time.values())
    for key in sorted(counts, key=lambda k: (stage_order.index(k[0]), cat_order.index(k[1]), -time[k])):
        print(f"{key[0]:24s} {key[1]:11s} {key[2]:36s} {counts[key]:>7} {time[key] / 1000:>8.1f} "
              f"{100 * time[key] / total_time:>5.1f}%")


def fp8_rows(nvfp4_variants):
    """E4M3 fused dot product and the MUL+ADD dot product of ``tools/pud_du_generator``
    (default ``mul-add``: d MULs and d-1 serial ADDs, l0 ``fp8-e4m3-mul`` / ``fp8-e4m3-add``)
    by the categories of ``nvfp4_dot.CATEGORIES``."""
    from . import fp8

    by = lambda table, value: sum(v for k, v in table.items() if k[-2] == value)
    cats = nd.CATEGORIES + ("output copy",)
    fused = {}
    for d in (4, 16, 32, 64):
        tagger = nd.Tagger()
        counts, time = attributed_cost(fp8_dot_tagged(E4M3, d, tagger), tagger, FP8_DOT_STAGES[-1])
        assert {k[0] for k in counts} <= set(FP8_DOT_STAGES), "node with no stage"
        fused[d] = counts, time

    counts, time = fused[64]
    used = [c for c in cats if by(counts, c)]
    print("\nE4M3->FP32 fused d=64 by stage and category (majgraph.fp8_dot_product, mark hook); "
          "primitives / time us")
    print(f"{'stage':24s} " + " ".join(f"{c:>18}" for c in used) + f" {'total':>18}")
    for stage in FP8_DOT_STAGES + ("total",):
        row = {k: v for k, v in counts.items() if stage in ("total", k[0])}
        trow = {k: v for k, v in time.items() if stage in ("total", k[0])}
        print(f"{stage:24s} " + " ".join(f"{by(row, c):>8} {by(trow, c) / 1000:>9.1f}" for c in used)
              + f" {sum(row.values()):>8} {sum(trow.values()) / 1000:>9.1f}")
    print("\nE4M3->FP32 fused d=64 by step: stage, category, step, primitives, time us, share of the time")
    _print_steps(counts, time, FP8_DOT_STAGES, cats)

    elementwise = {}
    for op, build, steps in (("MUL", fp8._build_fp8_mul, FP8_MUL_STEPS),
                             ("ADD", fp8._build_fp8_add, FP8_ADD_STEPS)):
        c, t, symbolic = elementwise_cost(build, E4M3, steps)
        elementwise[op] = c, t
        print(f"\nE4M3 {op} (fp8-e4m3-{op.lower()}, {symbolic:,} symbolic primitives) by step: "
              "category, step, primitives, time us, share of the time")
        _print_steps({(f"E4M3 {op}",) + k: v for k, v in c.items()},
                     {(f"E4M3 {op}",) + k: v for k, v in t.items()}, (f"E4M3 {op}",), cats)

    def mul_add(d):
        out_c, out_t = Counter(), Counter()
        for op, n in (("MUL", d), ("ADD", d - 1)):
            c, t = elementwise[op]
            for k in c:
                out_c[(op,) + k] += n * c[k]
                out_t[(op,) + k] += n * t[k]
        return out_c, out_t

    rows = [(name, d, c, t) for name, d, c, t in nvfp4_variants if name != "NVFP4 V2 scaled block"]
    rows += [("E4M3->FP32 fused", d, *fused[d]) for d in fused]
    rows += [(f"E4M3 {op}", 1, *elementwise[op]) for op in ("MUL", "ADD")]
    rows += [("E4M3 MUL+ADD (d/u)", d, *mul_add(d)) for d in (4, 16, 32, 64)]
    used = [c for c in cats if any(by(c_, c) for _, _, c_, _ in rows)]
    print("\nBy category: primitives, time us, share of the time; pred = select + predicate "
          "(share of the time), +sign = select + predicate + sign")
    print(f"{'operation':22s} {'d/L':>3} " + " ".join(f"{c:>24}" for c in used)
          + f" {'total':>16} {'pred':>6} {'+sign':>6}")
    for name, d, c, t in rows:
        total = sum(t.values())
        share = lambda *names: 100 * sum(by(t, n) for n in names) / total
        print(f"{name:22s} {d:>3} " + " ".join(
            f"{by(c, x):>7} {by(t, x) / 1000:>8.1f} {share(x):>5.1f}%" for x in used)
            + f" {sum(c.values()):>7} {total / 1000:>8.1f} {share('select', 'predicate'):>5.1f}% "
            f"{share('select', 'predicate', 'sign'):>5.1f}%")


if __name__ == "__main__":
    main()
