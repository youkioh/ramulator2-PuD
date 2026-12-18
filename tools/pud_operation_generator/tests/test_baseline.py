"""Baseline pipeline: prior-work copy reductions on the unoptimized primitive trace."""

from pathlib import Path
import random
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from pud_operation_generator import baseline as bl
from pud_operation_generator import majgraph as mg
from pud_operation_generator.core import Builder, execute
from pud_operation_generator.lowering import lower_to_physical, make_default_physical_layout
from test_widening import run

VALUES = range(-128, 128)
LEFT = [a for a in VALUES for _ in VALUES]
RIGHT = [b for _ in VALUES for b in VALUES]


def temporaries(builder):
    return lower_to_physical(builder, make_default_physical_layout(builder, 8192)).additional_temporary_rows


class CopyReductionTests(unittest.TestCase):
    def reduce(self, build, **options):
        builder = Builder(["A", "B", "C"])
        builder.constants = {builder.zero: 0, builder.one: 1}
        outputs = build(builder)
        builder.export("R", outputs)
        before = list(builder.trace)
        record = bl.reduce_copies(builder, **options)
        lanes = 8
        initial = {"A": 0b11110000, "B": 0b11001100, "C": 0b10101010,
                   builder.zero: 0, builder.one: (1 << lanes) - 1}
        old, new = execute(before, initial, lanes), execute(builder.trace, initial, lanes)
        self.assertEqual([old[name] for name in builder.outputs["R"]],
                         [new[name] for name in builder.outputs["R"]])
        return builder, record

    def test_last_reference_copy_is_removed(self):
        def build(b):
            x = b.majority(["A", "B", "C"])
            return [b.majority([x, "A", b.zero])]          # x is copied at its only use
        builder, record = self.reduce(build)
        self.assertEqual(record["in_place"], 1)
        self.assertEqual(sum(p.op == "TRA" for p in builder.trace), 2)

    def test_dead_result_rows_replace_copies(self):
        def build(b):
            x = b.majority(["A", "B", "C"])                # result in three rows
            return [b.majority([x, "A", b.zero]), b.majority([x, "B", b.zero]),
                    b.majority([x, "C", b.one])]
        builder, record = self.reduce(build)
        # Three uses of x: the last one takes x's row, the other two the dead result rows.
        self.assertEqual((record["in_place"], record["result_rows"]), (1, 2))
        copied = [p.rows[0] for p in builder.trace
                  if p.op == "RowCopy" and not set(p.rows[1:]) & set(builder.outputs["R"])]
        self.assertTrue(all(row in ("A", "B", "C", builder.zero, builder.one) for row in copied))

    def test_copies_of_one_source_are_coalesced_within_the_budget(self):
        def build(b):
            return [b.majority(["A", "B", b.zero]), b.majority(["A", "C", b.zero])]
        merged, record = self.reduce(build, budget=10)
        self.assertGreaterEqual(record["coalesced_copies"], 2)        # A and CONST_ZERO
        self.assertTrue(any(p.op == "RowCopy" and p.rows[0] == "A" and len(p.rows) == 3
                            for p in merged.trace))
        tight, record = self.reduce(build, budget=3)                  # no room to keep a copy waiting
        self.assertEqual(record["coalesced_copies"], 0)
        self.assertLessEqual(record["peak_live_rows"], record["reference_peak_live_rows"])

    def test_destination_cap(self):
        def build(b):
            return [b.majority(["A", "B", b.zero]), b.majority(["A", "C", b.zero]),
                    b.majority(["A", "B", b.one])]
        builder, _ = self.reduce(build, budget=20, max_destinations=2)
        self.assertTrue(all(len(p.rows) <= 3 for p in builder.trace if p.op == "RowCopy"))


class BaselinePipelineTests(unittest.TestCase):
    def check(self, describe, reference, **options):
        builder, record = bl.compile_baseline(describe, **options)
        got = run(builder, {"A": (LEFT, 8), "B": (RIGHT, 8)}, len(LEFT))
        self.assertEqual(got, [reference(a, b) for a, b in zip(LEFT, RIGHT)])
        return builder, record

    def test_adder_and_multiplier_for_every_int8_pair(self):
        wrap = lambda a, b: ((a + b + 128) % 256) - 128
        for options in ({}, {"mig": False}, {"max_destinations": 3}, {"maj5": False},
                        {"maj5": False, "max_destinations": 3}):
            self.check(mg.int_add(8, 8), wrap, **options)
            self.check(mg.int_multiply(8, 16), lambda a, b: a * b, **options)

    def test_adder_is_the_prada_full_adder_per_bit(self):
        # After the MAJ-node reduction each bit has two MAJ3 over (a, b, carry-in); the MAJ5
        # substitution must take the carry, giving TRA + NOT-and-copy + 5RA per bit and nothing else.
        from collections import Counter
        builder, _ = bl.compile_baseline(mg.int_add(8, 8))
        counts = Counter(p.op for p in builder.trace)
        self.assertEqual((counts["TRA"], counts["5RA"], counts["NOT_COPY"], counts["NOT"]), (8, 8, 8, 0))
        plain, _ = bl.compile_baseline(mg.int_add(8, 8), maj5=False)
        counts = Counter(p.op for p in plain.trace)
        self.assertEqual((counts["TRA"], counts["5RA"], counts["NOT_COPY"]), (24, 0, 0))

    def test_fewer_primitives_and_no_more_rows(self):
        from pud_operation_generator.fp8 import E4M3
        for describe in (mg.int_add(8, 8), mg.int_multiply(8, 16), mg.fp8_dot_product(E4M3, 4)):
            plain, _ = bl.compile_baseline(describe, reduce=False)
            reference, _ = bl.compile_baseline(describe, reduce=False)
            bl.reduce_copies(reference, coalesce=False)
            reduced, record = bl.compile_baseline(describe)
            self.assertLess(len(reduced.trace), len(reference.trace))
            self.assertLessEqual(len(reference.trace), len(plain.trace))
            self.assertLessEqual(record["copies"]["peak_live_rows"],
                                 record["copies"]["reference_peak_live_rows"])
            self.assertLessEqual(temporaries(reduced), temporaries(reference))
            self.assertLessEqual(temporaries(reference), temporaries(plain))

    def test_fp8_dot_products_match_the_amx_reference(self):
        from pud_operation_generator import amx_fp8_reference as amx
        from pud_operation_generator.fp8 import E4M3, E5M2
        rng = random.Random(11)
        lanes, d = 192, 4
        extremes = (0x80, 0x7F, 0x00, 0xFF, 0x7E, 0xFE, 0x01, 0x81)
        for format_, type_ in ((E4M3, amx.HF8), (E5M2, amx.BF8)):
            q = [[rng.randrange(256) for _ in range(lanes)] for _ in range(d)]
            k = [[rng.randrange(256) for _ in range(lanes)] for _ in range(d)]
            for lane, (x, y) in enumerate((a, b) for a in extremes for b in extremes):
                for i in range(d):
                    q[i][lane], k[i][lane] = x, y
            named = {f"Q{i}_": (q[i], 8) for i in range(d)}
            named.update({f"K{i}_": (k[i], 8) for i in range(d)})
            expected = [amx.convert_int128_to_fp32(
                amx.dot_int128([q[i][n] for i in range(d)], [k[i][n] for i in range(d)], type_, type_),
                type_, type_) for n in range(lanes)]
            for per_step in (False, True):      # MAJ-node reduction on the whole graph / per step
                blocks = []
                mark = (lambda graph, step: blocks.append(len(graph.nodes))) if per_step else None
                builder, _ = bl.compile_baseline(mg.fp8_dot_product(format_, d, mark), blocks=blocks)
                got = [value & 0xFFFFFFFF for value in run(builder, named, lanes)]
                self.assertEqual(got, expected, (format_.name, per_step))

    def test_int8_dot_product(self):
        rng = random.Random(12)
        lanes, d = 128, 4
        q = [[rng.randrange(256) for _ in range(lanes)] for _ in range(d)]
        k = [[rng.randrange(256) for _ in range(lanes)] for _ in range(d)]
        named = {f"Q{i}_": (q[i], 8) for i in range(d)}
        named.update({f"K{i}_": (k[i], 8) for i in range(d)})
        signed = lambda byte: byte - 256 if byte & 0x80 else byte
        builder, _ = bl.compile_baseline(mg.int8_dot_product(d))
        self.assertEqual(run(builder, named, lanes),
                         [sum(signed(q[i][n]) * signed(k[i][n]) for i in range(d)) for n in range(lanes)])


if __name__ == "__main__":
    unittest.main()
