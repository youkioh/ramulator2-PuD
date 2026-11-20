"""Tests for the opt-in corrected FP8 variants (fp8_corrected.py)."""

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_PARENT = ROOT.parent
if str(PACKAGE_PARENT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_PARENT))

from pud_operation_generator.__main__ import BUILDERS, build
from pud_operation_generator.artifacts import PROFILES, write_program
from pud_operation_generator.core import execute, pack, unpack
from pud_operation_generator.fp8 import (
    E4M3,
    E5M2,
    build_e4m3_add,
    build_e5m2_add,
)
from pud_operation_generator.fp8_corrected import (
    CORRECTED_FP8_BUILDERS,
    CORRECTED_FP8_PROFILES,
    LEVELS,
    corrected_reference_table,
    exact_add_reference,
    exact_mul_reference,
    exact_reference_table,
    fp8_variant_builders,
)
from pud_operation_generator.lowering import (
    lower_to_physical,
    make_default_physical_layout,
)
from pud_operation_generator.requirements import (
    BUILDERS as REQUIREMENT_BUILDERS,
    operation_requirements,
)
from pud_operation_generator.validation import verify

LEFT = [value for value in range(256) for _ in range(256)]
RIGHT = list(range(256)) * 256


def replay(program, pairs=None):
    left, right = (LEFT, RIGHT) if pairs is None else map(list, zip(*pairs))
    lanes = len(left)
    initial = dict(zip(program.inputs, pack(left, 8) + pack(right, 8)))
    initial.update(
        {row: (1 << lanes) - 1 if value else 0 for row, value in program.constants.items()}
    )
    rows = execute(program.trace, initial, lanes)
    return unpack([rows[row] for row in program.outputs["R"]], lanes)


class CorrectedFP8Tests(unittest.TestCase):
    def test_registry_is_opt_in_and_disjoint(self):
        self.assertEqual(len(PROFILES), 14)
        self.assertFalse(set(CORRECTED_FP8_PROFILES) & set(PROFILES))
        self.assertEqual(set(CORRECTED_FP8_BUILDERS), set(CORRECTED_FP8_PROFILES))
        # 2 formats x (7 MUL levels + 7 ADD levels + 8 optimized ADD levels).
        self.assertEqual(len(CORRECTED_FP8_BUILDERS), 44)
        self.assertNotIn("fp8-e4m3-add-l3-ftz", BUILDERS)
        self.assertEqual(
            len(build("fp8-e4m3-add-l3-ftz").trace),
            len(CORRECTED_FP8_BUILDERS["fp8-e4m3-add-l3-ftz"]().trace),
        )

    def test_every_variant_matches_its_level_reference_exhaustively(self):
        # Same path as the existing profile tests: serialized trace, structure
        # check, replay, then the level reference (exact RNE for l4-*).
        with tempfile.TemporaryDirectory() as directory:
            for name, factory in CORRECTED_FP8_BUILDERS.items():
                with self.subTest(name=name):
                    program = factory()
                    path, info = write_program(name, program, Path(directory))
                    report = verify(name, program, path, info)
                    self.assertEqual(report["pairs"], 65536)
                    self.assertEqual(report["reference_mismatches"], 0)
                    if program.fp8_level.rne:
                        mode = program.fp8_level.subnormal
                        self.assertEqual(
                            report[f"exact_rne_{mode}_differences_diagnostic"], 0
                        )

    def test_top_level_equals_exact_rational_rne(self):
        for format_name in ("e4m3", "e5m2"):
            for op in ("add", "mul"):
                names = [f"fp8-{format_name}-{op}-l4-gradual"]
                if op == "add":
                    names.append(f"fp8-{format_name}-add-l4-gradual-opt")
                exact = exact_reference_table(format_name, op, "gradual")
                for name in names:
                    with self.subTest(name=name):
                        raw = replay(CORRECTED_FP8_BUILDERS[name]())
                        self.assertEqual(
                            sum(r != e for r, e in zip(raw, exact)), 0
                        )

    def test_optimized_l0_is_bit_identical_to_existing_adder(self):
        for name, baseline in (
            ("fp8-e4m3-add-l0-opt", build_e4m3_add),
            ("fp8-e5m2-add-l0-opt", build_e5m2_add),
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    replay(CORRECTED_FP8_BUILDERS[name]()), replay(baseline())
                )

    def test_optimized_adders_match_existing_structure_semantics(self):
        for format_name in ("e4m3", "e5m2"):
            for level in LEVELS:
                with self.subTest(format=format_name, level=level):
                    name = f"fp8-{format_name}-add-{level}"
                    self.assertEqual(
                        replay(CORRECTED_FP8_BUILDERS[name]()),
                        replay(CORRECTED_FP8_BUILDERS[name + "-opt"]()),
                    )

    def test_selected_values(self):
        cases = {
            # (name, a, b): expected
            ("fp8-e4m3-add-l1", 0x00, 0x00): 0x00,
            ("fp8-e4m3-add-l1", 0x80, 0x80): 0x80,  # -0 + -0 = -0
            ("fp8-e4m3-add-l1", 0x38, 0xB8): 0x00,  # 1 - 1 = +0
            ("fp8-e4m3-add-l1", 0x00, 0x38): 0x38,  # 0 is an identity
            ("fp8-e4m3-mul-l1", 0x00, 0x38): 0x00,
            ("fp8-e4m3-mul-l1", 0x80, 0x38): 0x80,  # signed zero product
            ("fp8-e4m3-add-l2-gradual", 0x01, 0x01): 0x02,  # subnormals
            ("fp8-e4m3-add-l2-gradual", 0x08, 0x81): 0x07,  # result subnormal
            ("fp8-e4m3-add-l2-ftz", 0x01, 0x01): 0x00,  # DAZ
            ("fp8-e4m3-add-l2-ftz", 0x08, 0x81): 0x08,  # DAZ: 2^-6 + (-0)
            ("fp8-e4m3-add-l2-ftz", 0x09, 0x88): 0x00,  # flushed result
            ("fp8-e4m3-mul-l2-gradual", 0x01, 0x40): 0x02,  # 2^-9 * 2
            ("fp8-e4m3-mul-l2-gradual", 0x03, 0x48): 0x0C,  # 3*2^-9 * 4 = 1.5*2^-6
            ("fp8-e4m3-mul-l2-ftz", 0x08, 0x30): 0x00,  # 2^-6 * 0.5 flushes
            ("fp8-e4m3-add-l3-ftz", 0x7E, 0x7E): 0x7E,  # saturate to 448
            ("fp8-e4m3-mul-l3-ftz", 0xFE, 0x40): 0xFE,  # saturate to -448
            ("fp8-e4m3-add-l3-ftz", 0x7F, 0x38): 0x7F,  # NaN in, NaN out
            ("fp8-e5m2-add-l3-ftz", 0x7B, 0x7B): 0x7C,  # overflow -> +Inf
            ("fp8-e5m2-add-l3-ftz", 0x7C, 0xFC): 0x7F,  # Inf - Inf = NaN
            ("fp8-e5m2-add-l3-gradual", 0xFC, 0x3C): 0xFC,  # -Inf + 1 = -Inf
            ("fp8-e5m2-mul-l3-gradual", 0x7C, 0x00): 0x7F,  # Inf * 0 = NaN
            ("fp8-e5m2-mul-l3-gradual", 0x7C, 0xBC): 0xFC,  # Inf * -1 = -Inf
            # 1.125 + 0.0625 = 1.1875 is a tie: truncation 1.125, RNE 1.25.
            ("fp8-e4m3-add-l3-gradual", 0x39, 0x18): 0x39,
            ("fp8-e4m3-add-l4-gradual", 0x39, 0x18): 0x3A,
            ("fp8-e4m3-add-l4-gradual-opt", 0x39, 0x18): 0x3A,
            # 1.0 + 0.0625 = 1.0625 ties to even 1.0.
            ("fp8-e4m3-add-l4-gradual", 0x38, 0x18): 0x38,
        }
        by_name = {}
        for (name, a, b), expected in cases.items():
            by_name.setdefault(name, []).append(((a, b), expected))
        for name, items in by_name.items():
            raw = replay(CORRECTED_FP8_BUILDERS[name](), [pair for pair, _ in items])
            for ((a, b), expected), actual in zip(items, raw):
                with self.subTest(name=name, a=hex(a), b=hex(b)):
                    self.assertEqual(actual, expected)

    def test_exact_reference_special_rules(self):
        self.assertEqual(exact_add_reference(0x7C, 0x7C, E5M2), 0x7C)
        self.assertEqual(exact_add_reference(0x7C, 0xFC, E5M2), 0x7F)
        self.assertEqual(exact_mul_reference(0xFC, 0x80, E5M2), 0x7F)
        self.assertEqual(exact_mul_reference(0x7B, 0x40, E5M2), 0x7C)
        self.assertEqual(exact_mul_reference(0x7E, 0x40, E4M3), 0x7E)
        self.assertEqual(exact_add_reference(0x80, 0x00, E4M3), 0x00)
        self.assertEqual(exact_add_reference(0x80, 0x80, E4M3), 0x80)
        # FTZ: 2^-6 * 0.5 underflows; gradual keeps the subnormal 0x04.
        self.assertEqual(exact_mul_reference(0x08, 0x30, E4M3, "ftz"), 0x00)
        self.assertEqual(exact_mul_reference(0x08, 0x30, E4M3, "gradual"), 0x04)

    def test_variants_lower_physically(self):
        program = CORRECTED_FP8_BUILDERS["fp8-e4m3-add-l3-ftz-opt"]()
        lowered = lower_to_physical(program, make_default_physical_layout(program))
        self.assertEqual(len(lowered.primitives), len(program.trace) - 8)
        with tempfile.TemporaryDirectory() as directory:
            path, info = write_program("fp8-e4m3-add-l3-ftz-opt", program, Path(directory))
            report = verify("fp8-e4m3-add-l3-ftz-opt", program, path, info, lowered=lowered)
        self.assertEqual(
            report["physical_lowering"]["reference_symbolic_physical_mismatches"], 0
        )

    def test_requirements_opt_in_keeps_default(self):
        default = operation_requirements()
        self.assertEqual(default, operation_requirements(REQUIREMENT_BUILDERS))
        substituted = operation_requirements(
            {**REQUIREMENT_BUILDERS, **fp8_variant_builders("l3-ftz")}
        )
        self.assertEqual(set(substituted), set(default))
        self.assertEqual(substituted["int8-add"], default["int8-add"])
        self.assertNotEqual(
            substituted["fp8-e4m3-add"]["primitive_count"],
            default["fp8-e4m3-add"]["primitive_count"],
        )
        self.assertEqual(
            len(fp8_variant_builders("l4-gradual")["fp8-e4m3-add"]().trace),
            len(CORRECTED_FP8_BUILDERS["fp8-e4m3-add-l4-gradual-opt"]().trace),
        )

    def test_reference_tables_are_row_major(self):
        level = LEVELS["l3-ftz"]
        table = corrected_reference_table("e4m3", "add", level)
        self.assertEqual(len(table), 65536)
        self.assertEqual(table[0x7E * 256 + 0x7E], 0x7E)


if __name__ == "__main__":
    unittest.main()
