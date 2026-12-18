"""SIMDRAM Step 1 part 2 (MIG optimization): equivalence, never-increase, rules."""

from pathlib import Path
import random
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from pud_operation_generator import majgraph as mg
from pud_operation_generator import mig_opt
from pud_operation_generator.fp8 import E4M3, E5M2


def evaluate(graph, outputs, assignment, vectors):
    """Bit-parallel evaluation: ``assignment[name]`` holds one bit per test vector."""
    mask = (1 << vectors) - 1
    value = [0] * len(graph.nodes)
    for node, record in enumerate(graph.nodes):
        if record[0] == "in":
            value[node] = assignment[record[1]]
        elif record[0] == "maj":
            bits = [value[lit >> 1] ^ (mask if lit & 1 else 0) for lit in record[1]]
            if len(bits) == 3:
                a, b, c = bits
                value[node] = (a & b) | (a & c) | (b & c)
            else:
                need, result = len(bits) // 2 + 1, 0
                for v in range(vectors):
                    result |= (sum((b >> v) & 1 for b in bits) >= need) << v
                value[node] = result
    return [value[lit >> 1] ^ (mask if lit & 1 else 0) for lit in outputs]


def random_assignment(names, vectors, seed=1):
    rng = random.Random(seed)
    mask = (1 << vectors) - 1
    # vector 0 is all-zeros, vector 1 is all-ones
    return {name: ((rng.getrandbits(vectors) & ~1) | 2) & mask for name in names}


def exhaustive_assignment(names):
    vectors = 1 << len(names)
    return {name: sum(((v >> i) & 1) << v for v in range(vectors))
            for i, name in enumerate(names)}, vectors


def maj_count(graph, outputs):
    return sum(graph.count(outputs).values())


CIRCUITS = {
    "int_add(8,8)": lambda: mg.int_add(8, 8),
    "int_multiply(8,16)": lambda: mg.int_multiply(8, 16),
    "fp8_mul_fixed(E4M3)": lambda: mg.fp8_mul_fixed(E4M3),
    "fixed_to_fp32(29,18)": lambda: mg.fixed_to_fp32(29, 18),
    "fp8_dot_product(E4M3,4)": lambda: mg.fp8_dot_product(E4M3, 4),
    "fp8_dot_product(E5M2,4)": lambda: mg.fp8_dot_product(E5M2, 4),
}


class MigOptTests(unittest.TestCase):
    def assert_equivalent(self, graph, outputs, new, new_outputs, assignment, vectors):
        self.assertEqual(len(outputs), len(new_outputs))
        self.assertTrue(set(new.inputs) <= set(graph.inputs))
        self.assertEqual(evaluate(graph, outputs, assignment, vectors),
                         evaluate(new, new_outputs, assignment, vectors))

    def check_origin(self, graph, new, new_outputs):
        self.assertEqual(len(new.origin), len(new.nodes))
        self.assertEqual(new.origin[0], 0)
        for node in new.reachable(new_outputs):
            kind = new.nodes[node][0]
            if kind != "const":
                self.assertEqual(graph.nodes[new.origin[node]][0], kind)

    def test_circuits_equivalent_and_never_larger(self):
        for name, make in CIRCUITS.items():
            with self.subTest(name):
                graph = mg.Graph()
                outputs = make()(graph)
                new, new_outputs, stats = mig_opt.optimize(graph, outputs)
                self.assertEqual(stats["before"], maj_count(graph, outputs))
                self.assertEqual(stats["after"], maj_count(new, new_outputs))
                self.assertLessEqual(stats["after"], stats["before"])
                self.assertEqual(new.inputs, graph.inputs)
                vectors = 4096 + 2
                assignment = random_assignment(graph.inputs, vectors)
                self.assert_equivalent(graph, outputs, new, new_outputs, assignment, vectors)
                self.check_origin(graph, new, new_outputs)
                again, again_outputs, again_stats = mig_opt.optimize(new, new_outputs)
                self.assertLessEqual(again_stats["after"], stats["after"])
                self.assert_equivalent(graph, outputs, again, again_outputs, assignment, vectors)
                # deterministic
                repeat, repeat_outputs, repeat_stats = mig_opt.optimize(graph, outputs)
                self.assertEqual((repeat.nodes, repeat_outputs, repeat_stats),
                                 (new.nodes, new_outputs, stats))
                print(f"\n{name}: MAJ {stats['before']} -> {stats['after']} "
                      f"(again {again_stats['after']}) {stats['applied']}")

    def test_adder_exhaustive(self):
        graph = mg.Graph()
        outputs = mg.int_add(8, 8)(graph)
        new, new_outputs, _ = mig_opt.optimize(graph, outputs)
        assignment, vectors = exhaustive_assignment(graph.inputs)
        self.assertEqual(vectors, 65536)
        self.assert_equivalent(graph, outputs, new, new_outputs, assignment, vectors)

    def hand(self, build, names="xyuvz"):
        graph = mg.Graph()
        lits = {name: graph.input(name) for name in names}
        outputs = build(graph, lits)
        new, new_outputs, stats = mig_opt.optimize(graph, outputs)
        assignment, vectors = exhaustive_assignment(graph.inputs)
        self.assert_equivalent(graph, outputs, new, new_outputs, assignment, vectors)
        self.check_origin(graph, new, new_outputs)
        return stats

    def test_distributivity_right_to_left(self):
        for flip in (0, 1):     # flip: inverted edges to both inner nodes (rule I)
            def build(g, s):
                p = g.maj(s["x"] ^ flip, s["y"] ^ flip, s["u"] ^ flip) ^ flip
                q = g.maj(s["x"] ^ flip, s["y"] ^ flip, s["v"] ^ flip) ^ flip
                return [g.maj(p, q, s["z"])]
            stats = self.hand(build)
            self.assertEqual((stats["before"], stats["after"]), (3, 2))
            self.assertEqual(stats["applied"]["D_R2L"], 1)

    def test_distributivity_not_applied_to_shared_nodes(self):
        def build(g, s):
            p, q = g.maj(s["x"], s["y"], s["u"]), g.maj(s["x"], s["y"], s["v"])
            return [g.maj(p, q, s["z"]), p, q]
        stats = self.hand(build)
        self.assertEqual((stats["before"], stats["after"]), (3, 3))
        self.assertEqual(stats["applied"]["D_R2L"], 0)

    def test_associativity(self):
        def build(g, s):
            shared = g.maj(s["y"], s["u"], s["x"])
            return [g.maj(s["x"], s["u"], g.maj(s["y"], s["u"], s["z"])), shared]
        stats = self.hand(build)
        self.assertEqual((stats["before"], stats["after"]), (3, 2))
        self.assertEqual(stats["applied"]["A"], 1)

    def test_complementary_associativity(self):
        def build(g, s):
            shared = g.maj(s["y"], s["x"], s["z"])
            return [g.maj(s["x"], s["u"], g.maj(s["y"], s["u"] ^ 1, s["z"])), shared]
        stats = self.hand(build)
        self.assertEqual((stats["before"], stats["after"]), (3, 2))
        self.assertEqual(stats["applied"]["CA"], 1)

    def test_relevance(self):
        def build(g, s):
            shared = g.maj(s["y"] ^ 1, s["u"], s["v"])
            return [g.maj(s["x"], s["y"], g.maj(s["x"], s["u"], s["v"])), shared]
        stats = self.hand(build)
        self.assertEqual((stats["before"], stats["after"]), (3, 2))
        self.assertEqual(stats["applied"]["R"], 1)

    def test_amaru_figure_2a(self):
        # Amaru et al. (DAC 2014) Fig. 2(a): M(x, M(x, !z, w), M(x, y, z)) = x.
        def build(g, s):
            return [g.maj(s["x"], g.maj(s["x"], s["z"] ^ 1, s["w"]), g.maj(s["x"], s["y"], s["z"]))]
        stats = self.hand(build, names="xyzw")
        self.assertEqual((stats["before"], stats["after"]), (3, 0))

    def test_full_adder_reaches_three_nodes(self):
        # SIMDRAM Appendix A (Fig. 15): the full adder ends with 3 MAJ nodes.
        def textbook(g, s):
            return list(g.full_adder(s["x"], s["y"], s["z"]))

        def sum_of_products(g, s):
            a, b, c = s["x"], s["y"], s["z"]
            carry = g.OR(g.OR(g.AND(a, b), g.AND(b, c)), g.AND(c, a))
            total = g.OR(g.AND(g.OR(g.OR(a, b), c), carry ^ 1), g.AND(g.AND(a, b), c))
            return [total, carry]
        for build in (textbook, sum_of_products):
            stats = self.hand(build, names="xyz")
            self.assertEqual(stats["after"], 3)
            self.assertGreater(stats["applied"]["S"], 0)

    def test_blocks(self):
        for format_ in (E4M3, E5M2):
            graph, marks = mg.Graph(), []
            outputs = mg.fp8_dot_product(format_, 4, lambda g, step: marks.append(len(g.nodes)))(graph)
            new, new_outputs, stats = mig_opt.optimize_blocks(graph, outputs, marks)
            self.assertEqual(stats["after"], maj_count(new, new_outputs))
            self.assertLess(stats["after"], stats["before"])
            self.assertLess(stats["distinct blocks"], stats["blocks"])
            self.assertEqual(new.inputs, graph.inputs)
            vectors = 4096 + 2
            assignment = random_assignment(graph.inputs, vectors)
            self.assert_equivalent(graph, outputs, new, new_outputs, assignment, vectors)
            self.check_origin(graph, new, new_outputs)

    def test_majority_after_reshaping(self):
        # M(x, u, M(!x, u, z)) = u: one reshaping move, then rule M removes both nodes.
        def build(g, s):
            return [g.maj(s["x"], s["u"], g.maj(s["x"] ^ 1, s["u"], s["z"]))]
        stats = self.hand(build)
        self.assertEqual((stats["before"], stats["after"]), (2, 0))

    def test_naive_full_adder(self):
        def build(g, s):
            return list(g.full_adder(s["x"], s["y"], s["z"]))
        stats = self.hand(build, names="xyz")
        self.assertLessEqual(stats["after"], stats["before"])
        print(f"\nnaive full adder: MAJ {stats['before']} -> {stats['after']} {stats['applied']}")

    def test_five_input_nodes_copied(self):
        graph = mg.Graph()
        outputs = mg.int_add(8, 8)(graph)
        graph, outputs = mg.rewrite(graph, outputs)
        before = graph.count(outputs)
        self.assertGreater(before[5], 0)
        new, new_outputs, stats = mig_opt.optimize(graph, outputs)
        self.assertEqual(new.count(new_outputs)[5], before[5])
        self.assertLessEqual(stats["after"], stats["before"])
        assignment, vectors = exhaustive_assignment(graph.inputs)
        self.assert_equivalent(graph, outputs, new, new_outputs, assignment, vectors)


if __name__ == "__main__":
    unittest.main()
