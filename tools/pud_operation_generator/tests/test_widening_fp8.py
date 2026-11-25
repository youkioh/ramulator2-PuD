"""Exact FP8 fixed-point dot-product operations against rational references."""

from fractions import Fraction
from pathlib import Path
import random
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from pud_operation_generator.fp8 import E4M3, E5M2, normal_value
from pud_operation_generator.widening_fp8 import (accumulation_steps, accumulator_width,
                                                  build_fp8_accumulate, build_fp8_mul_fixed,
                                                  field_width, fixed_value)
from test_widening import run


def product_term(builder, format_, left, right):
    """Run the multiply and decode ``(one's-complement term, sign)`` to a signed integer."""
    field = field_width(format_)
    raw = run(builder, {"A": (left, 8), "B": (right, 8)}, len(left))
    out = []
    for value in raw:                       # run() sign-extends from bit ``field`` (the sign)
        value &= (1 << (field + 1)) - 1
        sign, body = value >> field, value & ((1 << field) - 1)
        out.append(-(body ^ ((1 << field) - 1)) if sign else body)
    return out


class WideningFP8Tests(unittest.TestCase):
    def test_fixed_value_matches_existing_normal_decoding(self):
        for format_ in (E4M3, E5M2):
            unit = Fraction(1, 1 << (format_.bias + format_.fraction_bits))
            for byte in range(256):
                if format_.is_normal(byte):
                    self.assertEqual(fixed_value(byte, format_) * unit, normal_value(byte, format_))

    def test_multiply_is_exact_for_every_encoding_pair(self):
        for format_ in (E4M3, E5M2):
            left = [a for a in range(256) for _ in range(256)]
            right = [b for _ in range(256) for b in range(256)]
            got = product_term(build_fp8_mul_fixed(format_), format_, left, right)
            expected = [fixed_value(a, format_) * fixed_value(b, format_)
                        for a, b in zip(left, right)]
            self.assertEqual(got, expected, format_.name)

    def test_chained_dot_product_is_exact(self):
        rng = random.Random(2)
        lanes, d = 32, 8
        for format_ in (E4M3, E5M2):
            field = field_width(format_)
            q = [[rng.randrange(256) for _ in range(lanes)] for _ in range(d)]
            k = [[rng.randrange(256) for _ in range(lanes)] for _ in range(d)]
            top = 0x7F                       # largest magnitude encoding
            for i in range(d):
                q[i][0], k[i][0] = top, top
                q[i][1], k[i][1] = top, top | 0x80
            mul = build_fp8_mul_fixed(format_)
            acc = []
            for i, (acc_width, out_width) in enumerate(accumulation_steps(format_, d)):
                raw = run(mul, {"A": (q[i], 8), "B": (k[i], 8)}, lanes)
                operands = {"B": (raw, field + 1)}
                if acc_width:
                    operands = {"A": (acc, acc_width), **operands}
                acc = run(build_fp8_accumulate(format_, acc_width, out_width), operands, lanes)
            self.assertEqual(out_width, accumulator_width(format_, d))
            expected = [sum(fixed_value(q[i][lane], format_) * fixed_value(k[i][lane], format_)
                            for i in range(d)) for lane in range(lanes)]
            self.assertEqual(acc, expected, format_.name)


if __name__ == "__main__":
    unittest.main()
