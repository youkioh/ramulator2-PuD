"""Exploratory fused FP8 dot-product operations (not GEMV profiles).

The operation order follows the Intel AMX-FP8 ``TDPBF8PS`` family pseudocode
(Intel ISE Programming Reference 319433-062, pp. 3-7..3-9 and 3-23..3-25;
transcribed in ``amx_fp8_reference.py``):

1. ``convert_fp8_to_int64``: ``mant = exp == 0 ? frac : frac | hidden``,
   ``e_count = exp == 0 ? 0 : exp - 1``, ``magnitude = mant << e_count``,
   negated when the sign bit is set.
2. each product is formed exactly as an integer;
3. products are summed exactly in a wide integer (``temp1.int128 +=``).

Steps 4-5 of the instruction (one conversion of the exact sum to binary32,
then a binary32 add into the destination) are not built here; in the d/u
workload the host converts and accumulates partial sums.

Bit-serial realization of steps 1-3:

- ``build_fp8_mul_fixed``: two FP8 bytes -> ``R0..R{F-1}`` = the product
  magnitude ``(mant_a * mant_b) << (e_count_a + e_count_b)`` XOR sign, and
  ``R{F}`` = the sign (one's complement; the +1 is the carry-in of the
  accumulate). ``(m_a << a) * (m_b << b) == (m_a * m_b) << (a + b)``, so the
  shift is applied once to the mantissa product.
- ``build_fp8_accumulate``: ``acc + product`` in two's complement, at the
  smallest width that cannot overflow (Intel uses a fixed int128).

As in the integer helper of the pseudocode, every encoding is decoded as a
finite number; the NaN/Inf rules of the instruction are prose-only in the
reference and are outside this exploration.
"""

from .core import Builder
from .fp8 import E4M3, E5M2


def field_width(format_) -> int:
    """Bits of the product magnitude ``(mant_a * mant_b) << (e_count_a + e_count_b)``."""
    return 2 * (format_.fraction_bits + 1) + 2 * (format_.exponent_mask - 1)


def accumulator_width(format_, terms: int) -> int:
    """Smallest signed width holding any sum of ``terms`` products (0 terms: 0)."""
    if terms == 0:
        return 0
    mantissa = (1 << (format_.fraction_bits + 1)) - 1
    bound = terms * mantissa * mantissa << (2 * (format_.exponent_mask - 1))
    return bound.bit_length() + 1


def fixed_value(byte: int, format_) -> int:
    """``convert_fp8_to_int64``: signed value in units of ``2**(1 - bias - fraction_bits)``."""
    exponent = (byte >> format_.fraction_bits) & format_.exponent_mask
    fraction = byte & format_.fraction_mask
    mantissa = fraction | (1 << format_.fraction_bits) if exponent else fraction
    magnitude = mantissa << (exponent - 1 if exponent else 0)
    return -magnitude if byte >> format_.sign_bit else magnitude


def _xor(builder, a, b):
    return builder.full_add(a, b, builder.zero)[0]


def _decode(builder, exponent, fraction):
    """``(mant, e_count)`` of one operand, LSB first.

    ``hidden = OR(exponent)``; ``mant = fraction | hidden << f``;
    ``e_count = exponent - hidden`` (``exp - 1`` for normals, 0 for subnormals),
    computed as ``exponent + (hidden ? all-ones : 0)`` with the carry dropped.
    """
    hidden = builder.reduce_or(exponent)
    count = builder.add(exponent, [hidden] * len(exponent))[:len(exponent)]
    return list(fraction) + [hidden], count


def _shift_left(builder, value, amount, limit):
    """Zero-fill barrel shifter; ``amount`` is LSB first, output capped at ``limit`` bits."""
    for k, enable in enumerate(amount):
        step = 1 << k
        disable = builder.bit_not(enable)
        width = min(len(value) + step, limit)
        shifted = []
        for i in range(width):
            keep = value[i] if i < len(value) else None
            move = value[i - step] if i >= step else None
            if keep is not None and move is not None:
                kept = builder.bit_and(disable, keep)
                moved = builder.bit_and(enable, move)
                shifted.append(builder.bit_or(kept, moved))
            elif keep is not None:
                shifted.append(builder.bit_and(disable, keep))
            else:
                shifted.append(builder.bit_and(enable, move))
        value = shifted
    return value


def build_fp8_mul_fixed(format_=E4M3):
    f, e = format_.fraction_bits, format_.exponent_bits
    builder = Builder([f"{operand}{bit}" for operand in "AB" for bit in range(format_.total_bits)])
    builder.format_name = f"{format_.name}-mul-fixed"
    builder.constants = {builder.zero: 0, builder.one: 1}
    fields = {}
    for operand in "AB":
        bits = [f"{operand}{bit}" for bit in range(format_.total_bits)]
        fields[operand] = (bits[:f], bits[f:f + e], bits[-1])
    builder.stage = "decode: mant and e_count (convert_fp8_to_int64)"
    decoded = [_decode(builder, fields[o][1], fields[o][0]) for o in "AB"]
    builder.stage = "exact mantissa product"
    product = builder.multiply(decoded[0][0], decoded[1][0])
    builder.stage = "shift amount e_count_a + e_count_b"
    amount = builder.add(decoded[0][1], decoded[1][1])
    builder.stage = "fixed-point placement"
    magnitude = _shift_left(builder, product, amount, field_width(format_))
    builder.stage = "sign"
    sign = _xor(builder, fields["A"][2], fields["B"][2])
    term = [_xor(builder, bit, sign) for bit in magnitude]
    builder.width = len(term) + 1
    builder.stage = "output"
    builder.export("R", term + [sign])
    return builder


def build_fp8_accumulate(format_, acc_width: int, out_width: int):
    """``A[acc_width] + term -> R[out_width]``; ``acc_width == 0`` converts the first term."""
    field = field_width(format_)
    if out_width < max(acc_width, field + 1):
        raise ValueError("out_width must not truncate an operand")
    left = [f"A{bit}" for bit in range(acc_width)]
    right = [f"B{bit}" for bit in range(field + 1)]
    builder = Builder(left + right)
    builder.width = out_width
    builder.format_name = f"{format_.name}-acc{acc_width}->{out_width}"
    builder.constants = {builder.zero: 0}
    sign = right[-1]
    left += [left[-1] if left else builder.zero] * (out_width - acc_width)
    addend = right[:-1] + [sign] * (out_width - field)
    builder.stage = "signed fixed-point accumulate (carry-in completes the negation)"
    result = builder.add(left, addend, cin=sign)
    builder.stage = "output"
    builder.export("R", result[:out_width])
    return builder


def accumulation_steps(format_, d: int):
    """``(acc_width, out_width)`` of the ``d`` serial accumulates of one dot product."""
    return [(accumulator_width(format_, i), accumulator_width(format_, i + 1)) for i in range(d)]


FORMATS = {"e4m3": E4M3, "e5m2": E5M2}
