"""Cost of one d-element INT8 dot product: 8-bit interface vs widening.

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
