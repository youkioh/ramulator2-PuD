"""Exploratory exact FP8 dot-product operations (not GEMV profiles).

The conventional FP8 GEMM keeps FP8 operands but accumulates products at a
higher precision. In a bit-serial substrate the cheapest exact form is a
fixed-point accumulator: every finite FP8 value is ``sig * 2**(e - 1)`` units
of ``2**(-bias - fraction_bits)`` (with ``sig`` the significand, shifted left
once for subnormals), so a product is ``(sig_a * sig_b) << (e_a + e_b)`` units
squared. No rounding, normalization, or exponent comparison is needed; the only
data-dependent step is that left shift.

- ``build_fp8_mul_fixed``: two FP8 bytes -> ``R0..R{F-1}`` = the product
  magnitude XOR sign, and ``R{F}`` = the sign (one's complement; the +1 is the
  carry-in of the accumulate).
- ``build_fp8_accumulate``: signed fixed-point ``acc + term``.

Every encoding is treated as a finite number; NaN/Inf encodings are outside
this exploration. The accepted FP8 profiles are unchanged.
"""

from .core import Builder
from .fp8 import E4M3, E5M2


def field_width(format_) -> int:
    """Bits of the unsigned product magnitude ``(sig_a * sig_b) << (e_a + e_b)``."""
    return 2 * (format_.fraction_bits + 1) + 2 * format_.exponent_mask


def accumulator_width(format_, terms: int) -> int:
    """Smallest signed width holding any sum of ``terms`` products (0 terms: 0)."""
    if terms == 0:
        return 0
    significand = (1 << (format_.fraction_bits + 1)) - 1
    bound = terms * significand * significand << (2 * format_.exponent_mask)
    return bound.bit_length() + 1


def fixed_value(byte: int, format_) -> int:
    """Signed value of one encoding in units of ``2**(-bias - fraction_bits)``."""
    exponent = (byte >> format_.fraction_bits) & format_.exponent_mask
    fraction = byte & format_.fraction_mask
    magnitude = ((1 << format_.fraction_bits) + fraction) << exponent if exponent else fraction << 1
    return -magnitude if byte >> format_.sign_bit else magnitude


def _xor(builder, a, b):
    return builder.full_add(a, b, builder.zero)[0]


def _significand(builder, exponent, fraction):
    """``1.f`` for normals, ``f << 1`` for subnormals (LSB first)."""
    hidden = builder.reduce_or(exponent)
    bits = [builder.bit_and(hidden, fraction[0])]
    bits += [builder.select(hidden, fraction[i], fraction[i - 1]) for i in range(1, len(fraction))]
    bits.append(builder.bit_or(hidden, fraction[-1]))
    return bits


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
    builder.stage = "significands (hidden bit, subnormal pre-shift)"
    significands = [_significand(builder, fields[o][1], fields[o][0]) for o in "AB"]
    builder.stage = "exact significand product"
    product = builder.multiply(*significands)
    builder.stage = "shift amount e_a + e_b"
    amount = builder.add(fields["A"][1], fields["B"][1])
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
