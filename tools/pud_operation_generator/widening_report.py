"""Cost of one d-element INT8/FP8 dot product: 8-bit interface vs widening.

Run ``python3 -m tools.pud_operation_generator.widening_report`` from the
repository root. Counts use the default-layout physical lowering (terminal
output exports removed), as in ``requirements.py``. Latency is the sum of
isolated primitive latencies, not a simulator run.
"""

from collections import Counter
from functools import lru_cache

from .fp8_corrected_report import primitive_latency_ns
from .integer import build_int8_add, build_int8_mul
from .lowering import lower_to_physical, make_default_physical_layout
from .widening import (PRODUCT_WIDTH, accumulation_steps, accumulator_width,
                       build_int8_mul_wide, build_int_accumulate)

COMMANDS = {"RowCopy": lambda n: n + 1, "NOT_COPY": lambda n: n + 2,
            "NOT": lambda n: 3, "TRA": lambda n: 4, "5RA": lambda n: 6}


def cost(builder):
    lowered = lower_to_physical(builder, make_default_physical_layout(builder))
    prims = lowered.primitives
    return Counter(
        primitives=len(prims),
        commands=sum(COMMANDS[p.opcode](len(p.physical_rows)) for p in prims),
        latency_ns=sum(primitive_latency_ns(p.opcode, len(p.physical_rows)) for p in prims),
    ), lowered.additional_temporary_rows


@lru_cache(maxsize=None)
def _accumulate_cost(acc_width, out_width):
    return cost(build_int_accumulate(acc_width, PRODUCT_WIDTH, out_width))


def dot_product(d, mode):
    """Total cost, max temporary rows and partial-sum bits of one dot product."""
    if mode == "int8":
        mul, mul_t = cost(build_int8_mul())
        add, add_t = cost(build_int8_add())
        total = Counter()
        for _ in range(d):
            total += mul
        for _ in range(d - 1):
            total += add
        return total, max(mul_t, add_t if d > 1 else 0), 8
    fixed = {"grow": None, "int32": 32}[mode]
    mul, temporaries = cost(build_int8_mul_wide())
    total = Counter()
    for _ in range(d):
        total += mul
    steps = accumulation_steps(d, fixed_width=fixed)
    for acc_width, out_width in steps:
        add, add_t = _accumulate_cost(acc_width, out_width)
        total += add
        temporaries = max(temporaries, add_t)
    return total, temporaries, steps[-1][1] if steps else PRODUCT_WIDTH


def fp8_dot_product(d, format_name, mode):
    """FP8 dot product: accepted truncating FP8->FP8 ops, or exact fixed-point accumulate."""
    from . import widening_fp8 as wf
    from .requirements import BUILDERS
    format_ = wf.FORMATS[format_name]
    total = Counter()
    if mode == "fp8":
        mul, mul_t = _cached_cost(BUILDERS[f"fp8-{format_name}-mul"])
        add, add_t = _cached_cost(BUILDERS[f"fp8-{format_name}-add"])
        for _ in range(d):
            total += mul
        for _ in range(d - 1):
            total += add
        return total, max(mul_t, add_t if d > 1 else 0), 8
    if mode == "fp32":
        from . import widening_fp32 as w32
        mul, mul_t = _cached_cost(_FP32_MUL[format_name])
        add, add_t = _cached_cost(w32.build_fp32_add)
        for _ in range(d):
            total += mul
        for _ in range(d - 1):
            total += add
        return total, max(mul_t, add_t if d > 1 else 0), 32
    mul, temporaries = _fixed_mul_cost(format_name)
    for _ in range(d):
        total += mul
    for acc_width, out_width in wf.accumulation_steps(format_, d):
        add, add_t = _fixed_accumulate_cost(format_name, acc_width, out_width)
        total += add
        temporaries = max(temporaries, add_t)
    return total, temporaries, wf.accumulator_width(format_, d)


def _fp32_mul_e4m3():
    from . import widening_fp32 as w32
    return w32.build_fp8_mul_fp32(w32.E4M3)


def _fp32_mul_e5m2():
    from . import widening_fp32 as w32
    from .fp8 import E5M2
    return w32.build_fp8_mul_fp32(E5M2)


_FP32_MUL = {"e4m3": _fp32_mul_e4m3, "e5m2": _fp32_mul_e5m2}


@lru_cache(maxsize=None)
def _cached_cost(factory):
    return cost(factory())


@lru_cache(maxsize=None)
def _fixed_mul_cost(format_name):
    from . import widening_fp8 as wf
    return cost(wf.build_fp8_mul_fixed(wf.FORMATS[format_name]))


@lru_cache(maxsize=None)
def _fixed_accumulate_cost(format_name, acc_width, out_width):
    from . import widening_fp8 as wf
    return cost(wf.build_fp8_accumulate(wf.FORMATS[format_name], acc_width, out_width))


def fp8_main():
    print("\nFP8 dot product of d elements, default-layout lowering")
    print(f"{'d':>4} {'format':>6} {'mode':>6} {'PS bits':>7} {'temp':>5} {'prims':>8} {'cmds':>8} {'latency us':>11} {'vs fp8':>8}")
    for format_name in ("e4m3", "e5m2"):
        for d in (1, 8, 32, 128):
            base = None
            for mode in ("fp8", "exact", "fp32"):
                total, temporaries, bits = fp8_dot_product(d, format_name, mode)
                base = base or total["latency_ns"]
                print(f"{d:>4} {format_name:>6} {mode:>6} {bits:>7} {temporaries:>5} {total['primitives']:>8} "
                      f"{total['commands']:>8} {total['latency_ns'] / 1000:>11.1f} "
                      f"{total['latency_ns'] / base:>7.2f}x")
    print("\nfp8  : accepted truncating FP8 MUL/ADD (d MUL + d-1 ADD, FP8 partial sum); "
          "exact: exact product placed in fixed point + integer accumulate (d MUL + d ADD); "
          "fp32: exact product in binary32 + chained binary32 RNE adds (d MUL + d-1 ADD)")


def pipeline_main():
    """Hand-ported Builder programs vs the baseline pipeline (``majgraph``)."""
    from . import majgraph as mg, widening as wi, widening_fp8 as wf
    from .fp8 import E4M3

    def line(name, hand, piped):
        (h, ht), (p, pt) = hand, piped
        print(f"{name:26s} {h['primitives']:>7} {h['commands']:>8} {h['latency_ns'] / 1000:>9.1f} {ht:>5}   "
              f"{p['primitives']:>7} {p['commands']:>8} {p['latency_ns'] / 1000:>9.1f} {pt:>5}   "
              f"{p['latency_ns'] / h['latency_ns']:>5.2f}x")

    def total(costs):
        out, temporaries = Counter(), 0
        for record, t in costs:
            out += record
            temporaries = max(temporaries, t)
        return out, temporaries

    piped = lambda describe: cost(mg.compile_circuit(describe)[0])
    print("\nHand-ported Builder vs baseline pipeline (prims, cmds, latency us, temp rows)")
    print(f"{'':26s} {'hand':>7} {'':>8} {'':>9} {'':>5}   {'pipeline':>7}")
    line("INT8 ADD (8-bit)", cost(build_int8_add()), piped(mg.int_add(8, 8)))
    line("INT8 MUL 8x8->16", cost(build_int8_mul_wide()), piped(mg.int_multiply(8, 16)))
    field = wf.field_width(E4M3)
    line("E4M3 multiply-align", _fixed_mul_cost("e4m3"), piped(mg.fp8_mul_fixed(E4M3)))
    for d in (64, 128):
        steps = accumulation_steps(d)
        line(f"INT8 dot product d={d}",
             total([cost(build_int8_mul_wide())] * d + [_accumulate_cost(a, o) for a, o in steps]),
             total([piped(mg.int_multiply(8, 16))] * d
                   + [piped(mg.accumulate(a, PRODUCT_WIDTH, o)) for a, o in steps]))
        steps = wf.accumulation_steps(E4M3, d)
        line(f"E4M3 fused dot d={d}",
             total([_fixed_mul_cost("e4m3")] * d
                   + [_fixed_accumulate_cost("e4m3", a, o) for a, o in steps]),
             total([piped(mg.fp8_mul_fixed(E4M3))] * d
                   + [piped(mg.accumulate(a, field + 1, o, sign_carry=True)) for a, o in steps]))


def whole_main():
    """Each dot product as ONE operation: rows from a single interval allocation."""
    from . import majgraph as mg
    from .fp8 import E4M3, E5M2

    print("\nWhole dot product as one operation (baseline pipeline, one interval allocation)")
    print(f"{'operation':>12} {'d':>4} {'input':>6} {'result':>6} {'temp':>5} {'prims':>8} {'cmds':>8} {'latency us':>11}")
    programs = [("INT8->INT32", mg.int8_dot_product), ("E4M3->FP32", lambda d: mg.fp8_dot_product(E4M3, d)),
                ("E5M2->FP32", lambda d: mg.fp8_dot_product(E5M2, d))]
    for name, make in programs:
        for d in (8, 32, 64, 128):
            builder, _ = mg.compile_circuit(make(d))
            # Row limit raised for counting only: d = 128 has 2,048 input rows.
            lowered = lower_to_physical(builder, make_default_physical_layout(builder, 8192))
            prims = lowered.primitives
            print(f"{name:>12} {d:>4} {len(lowered.designated_inputs):>6} {len(lowered.designated_outputs):>6} "
                  f"{lowered.additional_temporary_rows:>5} {len(prims):>8} "
                  f"{sum(COMMANDS[p.opcode](len(p.physical_rows)) for p in prims):>8} "
                  f"{sum(primitive_latency_ns(p.opcode, len(p.physical_rows)) for p in prims) / 1000:>11.1f}")
    print("temp: additional temporary rows beyond the 32 result rows (result rows may hold "
          "intermediates before the final value)")


def main():
    print("INT8 dot product of d elements (d MUL + d-1 serial ADD), default-layout lowering")
    print(f"{'d':>4} {'mode':>6} {'PS bits':>7} {'temp':>5} {'prims':>8} {'cmds':>8} {'latency us':>11} {'vs int8':>8}")
    for d in (1, 2, 4, 8, 16, 32, 64, 128):
        base = None
        for mode in ("int8", "grow", "int32"):
            total, temporaries, bits = dot_product(d, mode)
            base = base or total["latency_ns"]
            print(f"{d:>4} {mode:>6} {bits:>7} {temporaries:>5} {total['primitives']:>8} "
                  f"{total['commands']:>8} {total['latency_ns'] / 1000:>11.1f} "
                  f"{total['latency_ns'] / base:>7.2f}x")
    print("\nint8 : accepted 8-bit interface (low-8-bit wrap); grow: minimal no-overflow "
          f"width per step (d=128 -> {accumulator_width(128)} bits); int32: fixed 32-bit accumulator")


if __name__ == "__main__":
    main()
    fp8_main()
    pipeline_main()
    whole_main()
