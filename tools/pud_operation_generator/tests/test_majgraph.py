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

    def test_whole_dot_products_as_one_operation(self):
        """One primitive trace per dot product: results and allocator row counts."""
        import random
        from pud_operation_generator import amx_fp8_reference as amx
        from pud_operation_generator.fp8 import E4M3, E5M2
        from pud_operation_generator.lowering import lower_to_physical, make_default_physical_layout
        rng = random.Random(8)
        lanes, d = 128, 4
        extremes = (0x80, 0x7F, 0x00, 0xFF, 0x7E, 0xFE, 0x01, 0x81)

        def operands():
            q = [[rng.randrange(256) for _ in range(lanes)] for _ in range(d)]
            k = [[rng.randrange(256) for _ in range(lanes)] for _ in range(d)]
            for lane, (x, y) in enumerate((a, b) for a in extremes for b in extremes):
                for i in range(d):
                    q[i][lane], k[i][lane] = x, y
            named = {f"Q{i}_": (q[i], 8) for i in range(d)}
            named.update({f"K{i}_": (k[i], 8) for i in range(d)})
            return q, k, named

        signed = lambda byte: byte - 256 if byte & 0x80 else byte
        q, k, named = operands()
        builder, _ = mg.compile_circuit(mg.int8_dot_product(d))
        self.assertEqual(len(builder.outputs["R"]), 32)
        self.assertEqual(run(builder, named, lanes),
                         [sum(signed(q[i][n]) * signed(k[i][n]) for i in range(d)) for n in range(lanes)])

        for format_, type_ in ((E4M3, amx.HF8), (E5M2, amx.BF8)):
            q, k, named = operands()
            builder, _ = mg.compile_circuit(mg.fp8_dot_product(format_, d))
            got = [value & 0xFFFFFFFF for value in run(builder, named, lanes)]
            expected = [amx.convert_int128_to_fp32(
                amx.dot_int128([q[i][n] for i in range(d)], [k[i][n] for i in range(d)], type_, type_),
                type_, type_) for n in range(lanes)]
            self.assertEqual(got, expected, format_.name)

        def temporaries(describe):
            program, _ = mg.compile_circuit(describe)
            lowered = lower_to_physical(program, make_default_physical_layout(program))
            return len(lowered.designated_outputs), lowered.additional_temporary_rows

        self.assertEqual(temporaries(mg.int8_dot_product(8)), (32, 12))
        self.assertEqual(temporaries(mg.fp8_dot_product(E4M3, 8)), (32, 53))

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
