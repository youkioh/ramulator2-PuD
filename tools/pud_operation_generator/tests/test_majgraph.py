"""Baseline pipeline: gate circuit -> MAJ3/NOT graph -> MAJ5 substitution -> primitives."""

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from pud_operation_generator import majgraph as mg
from test_widening import run

VALUES = range(-128, 128)
LEFT = [a for a in VALUES for _ in VALUES]
RIGHT = [b for _ in VALUES for b in VALUES]


class MajGraphTests(unittest.TestCase):
    def check(self, describe, reference, **options):
        builder, counts = mg.compile_circuit(describe, **options)
        got = run(builder, {"A": (LEFT, 8), "B": (RIGHT, 8)}, len(LEFT))
        self.assertEqual(got, [reference(a, b) for a, b in zip(LEFT, RIGHT)])
        return counts

    def test_adder_for_every_int8_pair(self):
        wrap = lambda a, b: ((a + b + 128) % 256) - 128
        for options in ({}, {"full_adder": False}, {"rewrite_graph": False}):
            counts = self.check(mg.int_add(8, 8), wrap, **options)
        counts = self.check(mg.int_add(8, 8), wrap)
        self.assertEqual(counts, {"before": {3: 51, 5: 0}, "after": {3: 8, 5: 8}})

    def test_widening_multiplier_for_every_int8_pair(self):
        product = lambda a, b: a * b
        self.check(mg.int_multiply(8, 16), product, full_adder=False)
        self.check(mg.int_multiply(8, 16), product, rewrite_graph=False)
        counts = self.check(mg.int_multiply(8, 16), product)
        self.assertEqual(counts, {"before": {3: 425, 5: 0}, "after": {3: 122, 5: 56}})


    def test_fp8_fused_dot_product_matches_the_amx_reference(self):
        import random
        from pud_operation_generator import amx_fp8_reference as amx
        from pud_operation_generator.fp8 import E4M3, E5M2
        from pud_operation_generator.widening_fp8 import accumulation_steps, field_width
        every_a = [a for a in range(256) for _ in range(256)]
        every_b = [b for _ in range(256) for b in range(256)]
        rng = random.Random(6)
        for format_, type_ in ((E4M3, amx.HF8), (E5M2, amx.BF8)):
            field = field_width(format_)
            mul, _ = mg.compile_circuit(mg.fp8_mul_fixed(format_))
            raw = run(mul, {"A": (every_a, 8), "B": (every_b, 8)}, len(every_a))
            for a, b, value in zip(every_a, every_b, raw):
                value &= (1 << (field + 1)) - 1
                body = value & ((1 << field) - 1)
                term = -(body ^ ((1 << field) - 1)) if value >> field else body
                self.assertEqual(term, amx.convert_fp8_to_int64(a, type_) * amx.convert_fp8_to_int64(b, type_))
            lanes, d = 32, 8
            q = [[rng.randrange(256) for _ in range(lanes)] for _ in range(d)]
            k = [[rng.randrange(256) for _ in range(lanes)] for _ in range(d)]
            acc = []
            for i, (acc_width, out_width) in enumerate(accumulation_steps(format_, d)):
                term = run(mul, {"A": (q[i], 8), "B": (k[i], 8)}, lanes)
                add, _ = mg.compile_circuit(mg.accumulate(acc_width, field + 1, out_width, sign_carry=True))
                operands = {"B": (term, field + 1)}
                if acc_width:
                    operands = {"A": (acc, acc_width), **operands}
                acc = run(add, operands, lanes)
            expected = [amx.dot_int128([q[i][n] for i in range(d)], [k[i][n] for i in range(d)], type_, type_)
                        for n in range(lanes)]
            self.assertEqual(acc, expected, format_.name)

    def test_fixed_to_fp32_matches_the_amx_conversion(self):
        import random
        from pud_operation_generator import amx_fp8_reference as amx
        from pud_operation_generator.fp8 import E4M3, E5M2
        from pud_operation_generator.widening_fp8 import accumulator_width
        rng = random.Random(7)
        for format_, type_, factor in ((E4M3, amx.HF8, 18), (E5M2, amx.BF8, 32)):
            width = accumulator_width(format_, 64)
            high = (1 << (width - 1)) - 1
            values = [0, 1, -1, high, -high, 3 << 24, -(3 << 24), (1 << 25) - 1]
            for _ in range(600):
                magnitude = rng.getrandbits(rng.randint(1, width - 1))
                values.append(rng.choice((-1, 1)) * magnitude)
            for _ in range(200):                     # exact ties and near-ties at G
                top = rng.randint(25, width - 2)
                mantissa = (1 << 23 | rng.getrandbits(23)) << 1 | 1
                shifted = mantissa << (top - 24)
                values += [shifted, -shifted, shifted + rng.choice((1, -1))]
            builder, _ = mg.compile_circuit(mg.fixed_to_fp32(width, factor))
            got = [v & 0xFFFFFFFF for v in run(builder, {"A": (values, width)}, len(values))]
            self.assertEqual(got, [amx.convert_int128_to_fp32(v, type_, type_) for v in values],
                             format_.name)

    def test_int_accumulate_widths(self):
        from pud_operation_generator.widening import accumulation_steps
        for terms, (acc_width, out_width) in enumerate(accumulation_steps(16), start=1):
            low, high = terms * -128 * 127, terms * 16384
            acc = [low, high, 0, -1, low // 3, high // 5]
            add = [-16256, 16384, -1, 0, 12345, -9876]
            builder, _ = mg.compile_circuit(mg.accumulate(acc_width, 16, out_width))
            got = run(builder, {"A": (acc, acc_width), "B": (add, 16)}, len(acc))
            self.assertEqual(got, [x + y for x, y in zip(acc, add)])


if __name__ == "__main__":
    unittest.main()
