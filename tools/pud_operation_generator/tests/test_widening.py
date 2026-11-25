"""Functional and physical checks of the exploratory widening operations."""

from pathlib import Path
import random
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from pud_operation_generator.core import execute, pack, signed_value, unpack
from pud_operation_generator.lowering import lower_to_physical, make_default_physical_layout
from pud_operation_generator.physical_replay import execute_physical, extract_physical_results
from pud_operation_generator.validation import validate_physical_lowering
from pud_operation_generator.widening import (accumulation_steps, accumulator_width,
                                              build_int8_mul_wide, build_int_accumulate)


def run(builder, operands, lanes):
    """Symbolic and physical replay; returns signed results after checking they agree."""
    initial = {}
    for prefix, (values, width) in operands.items():
        for bit, word in enumerate(pack([v & ((1 << width) - 1) for v in values], width)):
            initial[f"{prefix}{bit}"] = word
    mask = (1 << lanes) - 1
    for name, value in builder.constants.items():
        initial[name] = mask if value else 0
    outputs = builder.outputs["R"]
    rows = execute(builder.trace, initial, lanes)
    symbolic = unpack([rows[name] for name in outputs], lanes)
    lowered = lower_to_physical(builder, make_default_physical_layout(builder))
    validate_physical_lowering(builder, lowered)
    physical_rows = execute_physical(
        lowered, {lowered.bindings[name]: value for name, value in initial.items()}, lanes)
    results = extract_physical_results(lowered, physical_rows)
    physical = unpack([results[name] for name in outputs], lanes)
    assert symbolic == physical
    return [signed_value(value, len(outputs)) for value in symbolic]


class WideningTests(unittest.TestCase):
    def test_accumulator_width(self):
        self.assertEqual([accumulator_width(n) for n in (1, 2, 3, 4, 127, 128)],
                         [16, 17, 17, 18, 22, 23])
        self.assertEqual(accumulation_steps(4), [(16, 17), (17, 17), (17, 18)])
        self.assertEqual(accumulation_steps(3, fixed_width=32), [(16, 32), (32, 32)])

    def test_wide_multiply_is_exact_for_every_int8_pair(self):
        values = range(-128, 128)
        left = [a for a in values for _ in values]
        right = [b for _ in values for b in values]
        got = run(build_int8_mul_wide(), {"A": (left, 8), "B": (right, 8)}, len(left))
        self.assertEqual(got, [a * b for a, b in zip(left, right)])

    def test_accumulate_covers_extremes_at_every_step(self):
        rng = random.Random(0)
        for terms, (acc_width, out_width) in enumerate(accumulation_steps(128), start=1):
            if terms > 8 and terms not in (15, 16, 63, 64, 127):
                continue
            low, high = terms * -128 * 127, terms * 16384
            acc = [low, high, 0, -1] + [rng.randint(low, high) for _ in range(60)]
            add = [-16256, 16384, -1, 0] + [rng.randint(-16256, 16384) for _ in range(60)]
            got = run(build_int_accumulate(acc_width, 16, out_width),
                      {"A": (acc, acc_width), "B": (add, 16)}, len(acc))
            self.assertEqual(got, [a + b for a, b in zip(acc, add)], (terms, acc_width, out_width))

    def test_chained_dot_product_matches_integer_reference(self):
        rng = random.Random(1)
        lanes, d = 64, 16
        q = [[rng.randint(-128, 127) for _ in range(lanes)] for _ in range(d)]
        k = [[rng.randint(-128, 127) for _ in range(lanes)] for _ in range(d)]
        for lane in range(4):                     # worst-case magnitudes
            for i in range(d):
                q[i][lane] = -128
                k[i][lane] = -128 if lane % 2 == 0 else 127
        mul = build_int8_mul_wide()
        acc = run(mul, {"A": (q[0], 8), "B": (k[0], 8)}, lanes)
        for i, (acc_width, out_width) in enumerate(accumulation_steps(d), start=1):
            product = run(mul, {"A": (q[i], 8), "B": (k[i], 8)}, lanes)
            acc = run(build_int_accumulate(acc_width, 16, out_width),
                      {"A": (acc, acc_width), "B": (product, 16)}, lanes)
        expected = [sum(q[i][lane] * k[i][lane] for i in range(d)) for lane in range(lanes)]
        self.assertEqual(acc, expected)


if __name__ == "__main__":
    unittest.main()
