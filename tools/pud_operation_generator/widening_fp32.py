"""Exploratory FP8 dot product with IEEE 754 binary32 accumulation (not GEMV profiles).

This is the conventional FP8 GEMM arrangement: FP8 operands, products
accumulated in FP32 with round-to-nearest-even.

- ``build_fp8_mul_fp32``: two FP8 bytes -> the binary32 encoding of their
  product. The product is exact (at most ``2 * (fraction_bits + 1)``
  significand bits and a small exponent range), so no rounding occurs and
  MUL-then-ADD equals a fused multiply-add.
- ``build_fp32_add``: the repository's validated exact-RNE adder
  (``fp8_corrected`` level ``l4-gradual``, optimized datapath), instantiated
  at binary32 widths. Its dataflow is the PRADA-derived one documented in the
  README; it is not a new datapath.

Domain: finite values. Sums of FP8 products are multiples of the product unit
and stay far below binary32 overflow, so NaN/Inf and subnormal results cannot
arise from a dot product; they are outside this exploration.
"""

from .core import Builder
from .fp8 import E4M3, FP8Format
from .fp8_corrected import _build_corrected_add, corrected_level
from .widening_fp8 import _xor

BINARY32 = FP8Format("b32", exponent_bits=8, fraction_bits=23, bias=127,
                     finite_only=False, has_nan=True)


def build_fp32_add():
    """binary32 + binary32 -> binary32, round-to-nearest-even."""
    return _build_corrected_add(BINARY32, corrected_level("l4-gradual", True))


def _significand(builder, exponent, fraction):
    """``1.f`` for normals, ``f << 1`` for subnormals (LSB first): value = sig << exponent."""
    hidden = builder.reduce_or(exponent)
    bits = [builder.bit_and(hidden, fraction[0])]
    bits += [builder.select(hidden, fraction[i], fraction[i - 1]) for i in range(1, len(fraction))]
    bits.append(builder.bit_or(hidden, fraction[-1]))
    return bits


def _constant(builder, value, width):
    return [builder.one if (value >> bit) & 1 else builder.zero for bit in range(width)]


def _normalize_left(builder, value):
    """Shift the leading one to the top bit; returns (value, no-shift flags by step)."""
    width = len(value)
    step = 1
    while step * 2 < width:
        step *= 2
    flags = []
    while step:
        occupied = builder.reduce_or(value[width - step:])
        shifted = []
        for i in range(width):
            if i >= step:
                shifted.append(builder.select(occupied, value[i], value[i - step]))
            else:
                shifted.append(builder.bit_and(occupied, value[i]))
        value = shifted
        flags.append((step, occupied))
        step //= 2
    return value, flags


def build_fp8_mul_fp32(format_=E4M3):
    f, e = format_.fraction_bits, format_.exponent_bits
    fraction_bits, exponent_bits = BINARY32.fraction_bits, BINARY32.exponent_bits
    builder = Builder([f"{operand}{bit}" for operand in "AB" for bit in range(format_.total_bits)])
    builder.format_name = f"{format_.name}-mul-fp32"
    builder.width = BINARY32.total_bits
    builder.constants = {builder.zero: 0, builder.one: 1}
    fields = {}
    for operand in "AB":
        bits = [f"{operand}{bit}" for bit in range(format_.total_bits)]
        fields[operand] = (bits[:f], bits[f:f + e], bits[-1])
    builder.stage = "significands (hidden bit, subnormal pre-shift)"
    significands = [_significand(builder, fields[o][1], fields[o][0]) for o in "AB"]
    builder.stage = "exact significand product"
    product = builder.multiply(*significands)
    builder.stage = "exponent sum e_a + e_b"
    amount = builder.add(fields["A"][1], fields["B"][1])
    builder.stage = "normalize"
    value, flags = _normalize_left(builder, product)
    width = len(value)
    # value = sig_a*sig_b * 2**(e_a+e_b) units of 2**(-2*(bias+f)); after
    # normalization the leading one sits at bit width-1-z with z the shift.
    max_shift = sum(step for step, _ in flags)
    offset = width - 1 - max_shift - 2 * (format_.bias + f) + BINARY32.bias
    kept = [builder.zero] * exponent_bits
    for step, occupied in flags:
        kept[step.bit_length() - 1] = occupied
    builder.stage = "binary32 exponent"
    pad = lambda bits: list(bits) + [builder.zero] * (exponent_bits - len(bits))
    exponent = builder.add(pad(amount), _constant(builder, offset, exponent_bits))[:exponent_bits]
    exponent = builder.add(exponent, kept)[:exponent_bits]
    nonzero = value[-1]
    exponent = [builder.bit_and(nonzero, bit) for bit in exponent]
    builder.stage = "sign"
    sign = _xor(builder, fields["A"][2], fields["B"][2])
    builder.stage = "output"
    zeros = builder.copy_many(builder.zero, fraction_bits - (width - 1))
    builder.export("R", zeros + value[:-1] + exponent + [sign])
    return builder
