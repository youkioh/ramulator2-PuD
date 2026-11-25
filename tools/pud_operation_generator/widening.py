"""Exploratory widening integer dot-product operations (not GEMV profiles).

Conventional quantized inference multiplies INT8 operands into a full-width
product and accumulates products in a wider integer, requantizing once at the
end. These builders express that with the existing arithmetic core:

- ``build_int8_mul_wide``: the existing INT8 MUL, exporting all 16 product
  bits instead of the low eight.
- ``build_int_accumulate``: a signed ``acc + addend`` whose output width is
  chosen by the caller, so each accumulation step uses only the bits that the
  running sum can occupy.

This module does not change the accepted 8-bit GEMV interface; it exists to
measure the alternative.
"""

from .core import Builder
from .integer import _build_multiply

PRODUCT_WIDTH = 16


def accumulator_width(terms: int, operand_width: int = 8) -> int:
    """Smallest signed width holding any sum of ``terms`` signed products."""
    if terms < 1:
        raise ValueError("at least one product is required")
    low = -(1 << (operand_width - 1))
    high = (1 << (operand_width - 1)) - 1
    maximum = terms * low * low
    minimum = terms * low * high
    width = 1
    while not (-(1 << (width - 1)) <= minimum and maximum <= (1 << (width - 1)) - 1):
        width += 1
    return width


def build_int8_mul_wide():
    """Signed INT8 x INT8 -> exact 16-bit product (``R0..R15``)."""
    return _build_multiply(signed=True, width=8, output_width=PRODUCT_WIDTH)


def build_int_accumulate(acc_width: int, addend_width: int, out_width: int):
    """Signed ``A[acc_width] + B[addend_width] -> R[out_width]``.

    Both operands are sign-extended to ``out_width``. The caller must choose
    an ``out_width`` that holds every reachable sum; the carry out of the top
    bit is discarded.
    """
    if out_width < max(acc_width, addend_width):
        raise ValueError("out_width must not truncate an operand")
    left = [f"A{bit}" for bit in range(acc_width)]
    right = [f"B{bit}" for bit in range(addend_width)]
    builder = Builder(left + right)
    builder.width = out_width
    builder.signed = True
    builder.format_name = f"int-acc{acc_width}+{addend_width}->{out_width}"
    builder.constants = {builder.zero: 0}
    left += [left[-1]] * (out_width - acc_width)
    right += [right[-1]] * (out_width - addend_width)
    builder.stage = f"signed accumulate: sign-extend both operands to {out_width} bits"
    result = builder.add(left, right)
    builder.carry_beyond_output = [result[-1]]
    builder.taps["full_result"] = result[:-1]
    builder.stage = f"output: copy {out_width} sum bits to R rows"
    builder.export("R", result[:out_width])
    return builder


def accumulation_steps(d: int, *, fixed_width: int | None = None):
    """``(acc_width, out_width)`` of the ``d - 1`` serial ADDs of one dot product.

    Step ``i`` (1-based) adds product ``i`` to the sum of products ``0..i-1``.
    ``fixed_width`` instead sign-extends the first product to that width and
    accumulates at it throughout (e.g. 32 for an INT32 accumulator).
    """
    if fixed_width is not None:
        return [(PRODUCT_WIDTH if i == 1 else fixed_width, fixed_width) for i in range(1, d)]
    return [(accumulator_width(i), accumulator_width(i + 1)) for i in range(1, d)]
