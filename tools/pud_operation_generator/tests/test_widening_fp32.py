"""FP8 product -> binary32 and binary32 accumulation, bit-exact against numpy float32."""

from pathlib import Path
import random
import sys
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from pud_operation_generator.fp8 import E4M3, E5M2
from pud_operation_generator.widening_fp32 import build_fp32_add, build_fp8_mul_fp32
from pud_operation_generator.widening_fp8 import fixed_value
from test_widening import run

MASK = 0xFFFFFFFF


def as_float32(bytes_, format_):
    """Exact float32 value of each FP8 encoding, keeping the sign of zero."""
    unit = np.float32(2.0 ** -(format_.bias + format_.fraction_bits - 1))
    magnitude = np.array([abs(fixed_value(b, format_)) for b in bytes_], dtype=np.float32) * unit
    negative = np.array([b >> format_.sign_bit for b in bytes_], dtype=bool)
    return np.where(negative, -magnitude, magnitude).astype(np.float32)


def bits(values):
    return [int(v) for v in np.asarray(values, dtype=np.float32).view(np.uint32)]


def raw(builder, operands, lanes):
    return [value & MASK for value in run(builder, operands, lanes)]


class WideningFP32Tests(unittest.TestCase):
    def test_product_is_the_exact_float32_for_every_encoding_pair(self):
        for format_ in (E4M3, E5M2):
            left = [a for a in range(256) for _ in range(256)]
            right = [b for _ in range(256) for b in range(256)]
            expected = bits(as_float32(left, format_) * as_float32(right, format_))
            got = raw(build_fp8_mul_fp32(format_), {"A": (left, 8), "B": (right, 8)}, len(left))
            self.assertEqual(got, expected, format_.name)

    def test_add_matches_numpy_float32(self):
        rng = random.Random(3)
        a, b = [], []
        for _ in range(3000):                    # dot-product-shaped operands
            scale = 2.0 ** rng.randint(-20, 18)
            x = np.float32(rng.uniform(-1, 1) * scale)
            y = np.float32(rng.choice((-1, 1)) * rng.randint(0, 255) * 2.0 ** rng.randint(-20, 10))
            a.append(x); b.append(y)
        for _ in range(1000):                    # cancellation and ties
            x = np.float32(rng.uniform(-1, 1) * 2.0 ** rng.randint(-10, 10))
            a.append(x); b.append(-np.nextafter(x, np.float32(rng.choice((-1e9, 1e9)))))
            m = rng.getrandbits(24) | 1 << 23
            a.append(np.float32(m)); b.append(np.float32(rng.choice((0.5, 1.5, -0.5, 2 ** -2))))
        a += [np.float32(0.0), np.float32(-0.0), np.float32(1.5), np.float32(-1.5)]
        b += [np.float32(-0.0), np.float32(-0.0), np.float32(-1.5), np.float32(0.0)]
        a, b = np.array(a, dtype=np.float32), np.array(b, dtype=np.float32)
        got = raw(build_fp32_add(), {"A": (bits(a), 32), "B": (bits(b), 32)}, len(a))
        self.assertEqual(got, bits(a + b))

    def test_chained_dot_product_matches_sequential_float32(self):
        rng = random.Random(4)
        lanes, d = 64, 12
        add = build_fp32_add()
        for format_ in (E4M3, E5M2):
            nan = {b for b in range(256)
                   if (b >> format_.fraction_bits) & format_.exponent_mask == format_.exponent_mask}
            finite = [b for b in range(256) if b not in nan]
            q = [[rng.choice(finite) for _ in range(lanes)] for _ in range(d)]
            k = [[rng.choice(finite) for _ in range(lanes)] for _ in range(d)]
            mul = build_fp8_mul_fp32(format_)
            acc = raw(mul, {"A": (q[0], 8), "B": (k[0], 8)}, lanes)
            expected = as_float32(q[0], format_) * as_float32(k[0], format_)
            for i in range(1, d):
                product = raw(mul, {"A": (q[i], 8), "B": (k[i], 8)}, lanes)
                acc = raw(add, {"A": (acc, 32), "B": (product, 32)}, lanes)
                expected = expected + as_float32(q[i], format_) * as_float32(k[i], format_)
            self.assertEqual(acc, bits(expected), format_.name)


if __name__ == "__main__":
    unittest.main()
