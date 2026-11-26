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


if __name__ == "__main__":
    unittest.main()
