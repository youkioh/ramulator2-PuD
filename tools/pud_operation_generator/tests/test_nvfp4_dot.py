"""NVFP4 fused dot product (Blackwell GST-FDPA) against the exact reference.

Every circuit check runs the generated primitive sequence symbolically and
through the default-layout physical lowering (``test_widening.run``).
"""

from fractions import Fraction
from pathlib import Path
import random
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from pud_operation_generator import majgraph as mg, nvfp4_dot as nd, nvfp4_reference as ref
from test_widening import run

NIBBLES = range(16)
SCALES = range(0x7F)                      # 0x7F is NaN (outside the domain)


def operands(cases, length, groups):
    """Bit-sliced inputs of ``(a, b, alpha, beta, c)`` cases (scales and c optional)."""
    named = {}
    for k in range(length):
        named[f"Q{k}_"] = ([case[0][k] for case in cases], 4)
        named[f"K{k}_"] = ([case[1][k] for case in cases], 4)
    if groups:
        for g in range(groups):
            named[f"QS{g}_"] = ([case[2][g] for case in cases], 7)
            named[f"KS{g}_"] = ([case[3][g] for case in cases], 7)
        if len(cases[0]) > 4:
            named["C_"] = ([case[4] for case in cases], 32)
    return named


def in_domain(bits):
    """Result neither Inf (overflow) nor subnormal."""
    exponent = (bits >> 23) & 0xFF
    return exponent != 0xFF and (exponent != 0 or bits & 0x7FFFFFFF == 0)


def random_group(rng, kind):
    if kind == "zero":
        a = [rng.choice((0, 8)) if rng.random() < 0.5 else rng.randrange(16) for _ in range(16)]
        return a, [0 if x & 7 else rng.randrange(16) for x in a]
    if kind == "cancel":
        a = [rng.randrange(16) for _ in range(8)]
        b = [rng.randrange(16) for _ in range(8)]
        return a + [x ^ 8 for x in a], b + b
    if kind == "sparse":
        return ([rng.randrange(16) if rng.random() < 0.15 else 0 for _ in range(16)],
                [rng.randrange(16) for _ in range(16)])
    if kind == "max":
        sign = rng.choice((0, 8))
        return [7] * 16, [7 | sign] * 16
    return [rng.randrange(16) for _ in range(16)], [rng.randrange(16) for _ in range(16)]


def random_c(rng, groups_exponent):
    roll = rng.random()
    sign = rng.randrange(2) << 31
    if roll < 0.08:
        return sign                                         # +-0
    if roll < 0.13:
        return sign | rng.randrange(1, 1 << 23)             # subnormal
    if roll < 0.20:
        return sign | rng.randrange(1, 254) << 23 | rng.getrandbits(23)
    exponent = max(1, min(254, groups_exponent + rng.randint(-40, 40)))
    return sign | exponent << 23 | rng.getrandbits(23)


def random_case(rng, length):
    groups = length // 16
    a, b, alpha, beta = [], [], [], []
    for _ in range(groups):
        kind = rng.choice(("random", "random", "random", "sparse", "zero", "cancel", "max"))
        x, y = random_group(rng, kind)
        a += x
        b += y
        for scales in (alpha, beta):
            roll = rng.random()
            scales.append(0 if roll < 0.05 else rng.randrange(1, 8) if roll < 0.2 else rng.randrange(0x7F))
    return a, b, alpha, beta, random_c(rng, 127 + rng.randint(-12, 16))


class ReferenceTests(unittest.TestCase):
    def test_worked_example(self):
        self.assertEqual(ref.gst_fdpa(*ref.worked_example()), 0x47800002)
        self.assertEqual(ref.exact_rne_fp32(*ref.worked_example()), 0x47800003)
        self.assertEqual(ref.gst_fdpa(*ref.worked_example(alpha0=0x24, a16=0x9)), 0x47800003)

    def test_fixed_point_conversions(self):
        values = [Fraction(ref.e2m1_fixed(n), 2) for n in NIBBLES]
        self.assertEqual(values[:8], [0, Fraction(1, 2), 1, Fraction(3, 2), 2, 3, 4, 6])
        self.assertEqual(values[8:], [-v for v in values[:8]])
        self.assertEqual(ref.ue4m3(0x01), (1, -6))
        self.assertEqual(ref.ue4m3(0x38), (8, 0))
        self.assertEqual(ref.ue4m3(0x7E), (14, 8))
        self.assertRaises(ValueError, ref.ue4m3, 0x7F)

    def test_zero_group_versus_cancelling_group(self):
        """A cancelling group keeps its scale exponent and can truncate ``c``."""
        c = 0x3F800001                                   # 1 + 2**-23
        a = [0x2, 0xA] + [0] * 14
        b = [0x2, 0x2] + [0] * 14
        big = [0x7E]
        self.assertEqual(ref.gst_fdpa(a, b, big, big, c), 0x3F800000)        # c truncated
        zero = [0] * 16
        self.assertEqual(ref.gst_fdpa(zero, b, big, big, c), c)               # e_zero: c kept
        self.assertEqual(ref.gst_fdpa(a, b, [0], big, c), c)                  # zero scale


class CircuitTests(unittest.TestCase):
    def test_v1_every_product_and_extreme_sums(self):
        every = [(x, y) for x in NIBBLES for y in NIBBLES]
        builder, _ = mg.compile_circuit(nd.nvfp4_block_dot(1))
        got = run(builder, operands([([x], [y]) for x, y in every], 1, 0), len(every))
        self.assertEqual(got, [ref.e2m1_fixed(x) * ref.e2m1_fixed(y) for x, y in every])

        rng = random.Random(41)
        cases = [([x] * 16, [y] * 16) for x, y in every]            # 16x every product, +-576
        cases += [random_group(rng, kind) for kind in ("random", "sparse", "cancel", "max") * 250]
        builder, _ = mg.compile_circuit(nd.nvfp4_block_dot(16))
        self.assertEqual(len(builder.outputs["R"]), 13)
        got = run(builder, operands(cases, 16, 0), len(cases))
        expected = [ref.block_dot(a, b) for a, b in cases]
        self.assertEqual(got, expected)
        self.assertEqual((max(expected), min(expected)), (2304, -2304))

        builder, _ = mg.compile_circuit(nd.nvfp4_block_dot(32))     # MXFP4-style 32 pairs
        cases = [random_group(rng, "random") + random_group(rng, "max") for _ in range(200)]
        cases = [(a + c, b + d) for a, b, c, d in cases]
        self.assertEqual(run(builder, operands(cases, 32, 0), len(cases)),
                         [ref.block_dot(a, b) for a, b in cases])

    def test_v2_scaled_block(self):
        rng = random.Random(42)
        cases = []
        for alpha in SCALES:                                      # every scale, both sides
            cases.append(random_group(rng, "random") + ([alpha], [rng.choice(SCALES)]))
            cases.append(random_group(rng, "max") + ([rng.choice(SCALES)], [alpha]))
        for kind in ("zero", "cancel", "sparse", "random", "max") * 120:
            cases.append(random_group(rng, kind) + ([rng.choice(SCALES)], [rng.choice(SCALES)]))
        cases.append(random_group(rng, "max") + ([0x77], [0x77]))   # largest |s_g|
        builder, _ = mg.compile_circuit(nd.nvfp4_scaled_block(16))
        got = run(builder, operands(cases, 16, 1), len(cases))
        for case, value in zip(cases, got):
            value &= (1 << 26) - 1
            magnitude, sign = value & ((1 << 19) - 1), (value >> 19) & 1
            exponent, valid = (value >> 20) & 31, value >> 25
            s, e, zero = ref.scaled_block(case[0], case[1], case[2][0], case[3][0])
            self.assertEqual((-magnitude if sign else magnitude, valid), (s, int(not zero)), case)
            if not zero:
                self.assertEqual(exponent - 12, e, case)
        self.assertIn(2304 * 225, [abs(ref.scaled_block(a, b, x[0], y[0])[0]) for a, b, x, y in cases])

    def directed(self, length):
        """Directed V3 cases for ``length`` pairs (each is in the domain)."""
        groups = length // 16
        zeros = ([0] * length, [0] * length, [0x38] * groups, [0x38] * groups)
        cases = []
        if length == 32:
            cases += [ref.worked_example(), ref.worked_example(alpha0=0x24, a16=0x9),
                      ref.worked_example(alpha0=0x24), ref.worked_example(a16=0x9)]
        a, b, alpha, beta = (list(x) for x in zeros)
        for c in (0, 0x80000000, 0x3F800000, 0xC0490FDB, 0x00800000, 0x7F7FFFFF, 0xFF7FFFFF):
            cases.append((a, b, alpha, beta, c))                     # all groups zero: d = c
        for c in (0x00000001, 0x807FFFFF):                           # subnormal c, nonzero group
            x, y = list(a), list(b)
            x[0], y[0] = 0x1, 0x1
            cases.append((x, y, [0x01] * groups, [0x01] * groups, c))
        for sign in (0, 8):                                          # extreme sums, largest scale
            cases.append(([7] * length, [7 | sign] * length, [0x77] * groups, [0x7E] * groups, 0))
            cases.append(([7] * length, [7 | sign] * length, [0x01] * groups, [0x01] * groups, 0x3F800000))
        # cancelling group (keeps its exponent) vs zero group, around c = 1 + 2**-23
        x, y = list(a), list(b)
        x[:2], y[:2] = [0x2, 0xA], [0x2, 0x2]
        cases.append((x, y, [0x7E] + [0x38] * (groups - 1), [0x7E] * groups, 0x3F800001))
        cases.append((a, y, [0x7E] * groups, [0x7E] * groups, 0x3F800001))
        cases.append((x, y, [0x00] + [0x38] * (groups - 1), [0x7E] * groups, 0x3F800001))
        # tiny negative term below 2**-35 of e_max: truncated to 0 (floor would give -1 unit)
        x, y = list(a), list(b)
        x[0], y[0] = 0x9, 0x1
        cases.append((x, y, [0x01] * groups, [0x01] * groups, 0x47800000))
        cases.append((x, y, [0x01] * groups, [0x01] * groups, 0xC7800000))
        return cases

    def test_v3_matches_the_reference(self):
        coverage = {}
        for length in (16, 32, 64):
            rng = random.Random(43 + length)
            cases = self.directed(length)
            while len(cases) < 1500:
                case = random_case(rng, length)
                if in_domain(ref.gst_fdpa(*case)):
                    cases.append(case)
            expected = [ref.gst_fdpa(*case) for case in cases]
            self.assertTrue(all(map(in_domain, expected)))
            builder, _ = mg.compile_circuit(nd.nvfp4_gst_fdpa(length))
            got = [value & 0xFFFFFFFF for value in run(builder, operands(cases, length, length // 16), len(cases))]
            for case, x, y in zip(cases, got, expected):
                self.assertEqual(x, y, (length, case))
            coverage[length] = [sum(other(*case) != y for case, y in zip(cases, expected))
                                for other in (ref.exact_rne_fp32, floor_variant, zero_cancel_variant)]
        # the cases distinguish RZ/F = 35 from exact RNE, truncation from floor, and the
        # cancelling-group rule from treating a cancelled group as zero
        for length, differs in coverage.items():
            self.assertTrue(all(count >= 20 for count in differs), (length, differs))


class AttributionTests(unittest.TestCase):
    """The FP8 ``mark`` hooks leave the circuits unchanged and attribute every primitive."""

    def test_fp8_hooks_and_totals(self):
        from pud_operation_generator import fp8, nvfp4_report as report
        from pud_operation_generator.fp8 import E4M3

        plain, marked = mg.Graph(), mg.Graph()
        outputs = mg.fp8_dot_product(E4M3, 4)(plain)
        tagger = nd.Tagger()
        self.assertEqual(report.fp8_dot_tagged(E4M3, 4, tagger)(marked), outputs)
        self.assertEqual(marked.nodes, plain.nodes)
        tagger = nd.Tagger()
        counts, _ = report.attributed_cost(report.fp8_dot_tagged(E4M3, 4, tagger), tagger,
                                           "conversion to binary32")
        whole = report.measure(mg.fp8_dot_product(E4M3, 4))
        self.assertEqual(sum(counts.values()), sum(whole["counts"].values()))
        self.assertEqual({k[0] for k in counts} - set(report.FP8_DOT_STAGES), set())
        for build, steps in ((fp8._build_fp8_mul, report.FP8_MUL_STEPS),
                             (fp8._build_fp8_add, report.FP8_ADD_STEPS)):
            seen = []
            builder = build(E4M3, lambda b, step: seen.append(step))
            self.assertEqual(builder.trace, build(E4M3).trace)
            self.assertEqual(set(seen) - set(steps), set())
            counts, _, symbolic = report.elementwise_cost(build, E4M3, steps)
            self.assertEqual(symbolic, len(builder.trace))
            lowered = report.lower_to_physical(builder, report.make_default_physical_layout(builder))
            self.assertEqual(sum(counts.values()), len(lowered.primitives))


def _alternative(case, round_down, cancelled_is_zero):
    terms = ref.terms(*case)
    if cancelled_is_zero:
        terms = [(s, ref.E_ZERO if s == 0 else e) for s, e in terms]
    e_max = max(e for _, e in terms)
    total = 0
    for s, e in terms:
        x = s * Fraction(2) ** (e - e_max + ref.F)
        total += x.numerator // x.denominator if round_down else int(x)
    return ref.rz_fp32(Fraction(total) * Fraction(2) ** (e_max - ref.F))


def floor_variant(*case):
    """Terms rounded toward minus infinity instead of toward zero."""
    return _alternative(case, True, False)


def zero_cancel_variant(*case):
    """A group whose products cancel treated like a zero group (e_zero)."""
    return _alternative(case, False, True)

if __name__ == "__main__":
    unittest.main()
