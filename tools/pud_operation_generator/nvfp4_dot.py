"""Exploratory NVFP4 fused dot product (Blackwell GST-FDPA) for the baseline pipeline.

Not an accepted modeling decision; existing operations are unchanged. The
arithmetic is that of ``nvfp4_reference`` (MMA-Sim Algorithm 9, Blackwell
NVFP4 -> FP32: ``G = 16``, ``F = 35``, ``RZ_FP32``). Circuits are gate-level
descriptions for ``majgraph.compile_circuit`` and reuse its helpers; as in
``majgraph.fp8_dot_product`` every sum is exact at the smallest width that
cannot overflow at that step.

Inputs: ``Q{k}_{bit}`` / ``K{k}_{bit}`` (E2M1 nibbles, 4 bits),
``QS{g}_{bit}`` / ``KS{g}_{bit}`` (UE4M3 scales, 7 bits, one per group of
16), ``C_{bit}`` (binary32). Outputs ``R0..``.

Cumulative variants:

- ``nvfp4_block_dot(pairs)`` (V1): ``p_g`` as a two's-complement integer in
  units of 2**-2 (13 bits for 16 pairs). Each product is
  ``fp8_mul_fixed_bits`` with the E2M1 format (8-bit magnitude XOR sign, then
  the sign, value times 4), accumulated with the one's-complement sign as the
  carry-in (``accumulate_bits(..., sign_carry=True)``).
- ``nvfp4_scaled_block(pairs)`` (V2): V1, then ``|s_g| = |p_g| * sig_a * sig_b``
  (19 bits, units of 2**-8), its sign, ``e'_g = (max(E_a, 1) - 1) +
  (max(E_b, 1) - 1)`` (5 bits, ``e_g = e'_g - 12``) and the not-zero-flagged
  bit of the zero rule. Outputs ``R0..R18`` = ``|s_g|``, ``R19`` = sign,
  ``R20..R24`` = ``e'_g``, ``R25`` = valid.
- ``nvfp4_gst_fdpa(length)`` (V3): the whole Algorithm 9 for ``length`` in
  {16, 32, 64} with ``c`` in and binary32 bits out (``R0..R31``).

V3 structure. Exponents use the binary32 bias: group ``E_g = e'_g + 115``,
``c``: ``max(E_c, 1)``. Instead of the literal ``e_zero = -139``, a valid bit
excludes zero-flagged terms from the maximum; this is equivalent because
every valid exponent is above ``e_zero`` and a zero-flagged term has a zero
significand. ``e_max`` is a serial compare-and-select; each term is shifted
right by ``e_max - E`` inside a frame with ``F`` fractional bits (group: 19 + 27
= 46 bits, ``c``: 24 + 12 = 36 bits; a distance of 64 or more clears it), which
is the truncation toward zero of the magnitude. Terms enter the exact sum in
one's complement with the sign as carry-in. The sum is normalized as in
``majgraph.fixed_to_fp32_bits`` (binary search) but truncated (RZ) instead
of rounded, with the exponent ``E_max + leading-one position - F``.

Domain (bit-exact inside it): no NaN scale (0x7F), ``c`` finite, and the
result neither overflows binary32 (the code gives Inf) nor is subnormal. A
subnormal result occurs only when ``c`` is subnormal and every group is
zero-flagged (the result is then ``c``); that case is excluded. Subnormal
``c`` is otherwise supported.
"""

from .fp8 import E2M1
from .majgraph import (CONST0, CONST1, accumulate_bits, fp8_mul_fixed_bits,
                       multiply_bits, ripple_add)
from .widening_fp8 import accumulation_steps

G = 16
F = 35
SCALE_BITS = 7
MAGNITUDE_LIMIT = 2304 * 15 * 15     # max |s_g| in units of 2**-8 (|p_g| <= 2,304 units of 2**-2)
MAGNITUDE_BITS = MAGNITUDE_LIMIT.bit_length()      # 19
GROUP_BIAS = 127 - 12        # E_g = e'_g + 115 in the binary32 bias
STAGES = ("products", "block sums", "zero rule", "scale multiply/exp add",
          "e_max/align/truncate", "fused sum", "normalize/RZ")
# Category of a node in the bit-serial SIMD column (every column runs the same
# sequence, so data-dependent behaviour is computed as predicates and selects):
# select: chooses among alternatives under a data-dependent condition (variable
#   shifter MUXes, e_max MUXes, kill/zeroing masks, max(E, 1));
# predicate: computes only the conditions of those selects (comparators, shift
#   distances, hidden-bit / nonzero / valid flags, leading-one search, range
#   detects; the E2M1 exponent counts and their sum, which only drive the shift);
# sign: sign-conditional inversion (XOR with a sign, magnitude <-> two's complement);
# arithmetic: the rest (significand multipliers, block / fused sums, and the scale
#   exponent count, sum and bias add and the result exponent, whose values are
#   result exponents even where they also feed predicates).
CATEGORIES = ("select", "predicate", "sign", "arithmetic")
PRODUCT_STEPS = {"hidden bit": "predicate", "exponent count": "predicate",
                 "significand product": "arithmetic", "exponent sum": "predicate",
                 "shift": "select", "sign": "sign"}


class Tagger:
    """Records which stage, and which (category, part) step, created each
    original-graph node (first creator wins for both)."""

    def __init__(self):
        self.tags = {}
        self.parts = {}

    def __call__(self, graph, stage):
        for node in range(len(graph.nodes)):
            self.tags.setdefault(node, stage)

    def mark(self, graph, category, part):
        for node in range(len(self.parts), len(graph.nodes)):
            self.parts[node] = (category, part)


def _tag(tagger, graph, stage):
    if tagger is not None:
        tagger(graph, stage)


def _mark(tagger, graph, category, part):
    if tagger is not None:
        tagger.mark(graph, category, part)


def _product_marker(tagger, graph):
    if tagger is None:
        return None
    return lambda step: tagger.mark(graph, PRODUCT_STEPS[step], f"E2M1 {step}")


def _bits(graph, prefix, width):
    return [graph.input(f"{prefix}{bit}") for bit in range(width)]


def _or_all(graph, bits):
    value = bits[0]
    for bit in bits[1:]:
        value = graph.OR(value, bit)
    return value


def _constant(value, width):
    return [CONST1 if (value >> i) & 1 else CONST0 for i in range(width)]


def block_dot_bits(graph, first, pairs, tagger=None):
    """``p`` of pairs ``first .. first+pairs-1`` and their per-pair nonzero bits."""
    acc, nonzero = [], []
    _tag(tagger, graph, "inputs")
    for k, (_, out_width) in enumerate(accumulation_steps(E2M1, pairs)):
        q = _bits(graph, f"Q{first + k}_", 4)
        k_ = _bits(graph, f"K{first + k}_", 4)
        _tag(tagger, graph, "inputs")
        _mark(tagger, graph, "inputs", "inputs")
        term = fp8_mul_fixed_bits(graph, E2M1, q, k_, _product_marker(tagger, graph))
        _tag(tagger, graph, "products")
        acc = accumulate_bits(graph, acc, term, out_width, sign_carry=True)
        _tag(tagger, graph, "block sums")
        _mark(tagger, graph, "arithmetic", "block sum adder")
        # value != 0  <=>  hidden bit (OR of the exponent field, as in the product) or mantissa
        nonzero.append(graph.AND(graph.OR(graph.OR(q[1], q[2]), q[0]),
                                 graph.OR(graph.OR(k_[1], k_[2]), k_[0])))
        _tag(tagger, graph, "zero rule")
        _mark(tagger, graph, "predicate", "pair nonzero flag")
    return acc, nonzero


def scaled_block_bits(graph, group, pairs, tagger=None):
    """``(|s| 19 bits, sign, e' 5 bits, valid)`` of one group (V2)."""
    p, nonzero = block_dot_bits(graph, group * pairs, pairs, tagger)
    scales = []
    for prefix in ("QS", "KS"):
        bits = _bits(graph, f"{prefix}{group}_", SCALE_BITS)
        _tag(tagger, graph, "inputs")
        _mark(tagger, graph, "inputs", "inputs")
        mantissa, exponent = bits[:3], bits[3:]
        hidden = _or_all(graph, exponent)
        _mark(tagger, graph, "predicate", "UE4M3 hidden bit")
        count = ripple_add(graph, exponent, [hidden] * 4)[0]      # max(E, 1) - 1
        _mark(tagger, graph, "arithmetic", "UE4M3 exponent count")
        flag = graph.OR(hidden, _or_all(graph, mantissa))
        _mark(tagger, graph, "predicate", "UE4M3 nonzero flag")
        scales.append((mantissa + [hidden], count, flag))
        _tag(tagger, graph, "scale multiply/exp add")     # before the next scale's inputs
    valid = graph.AND(_or_all(graph, nonzero), graph.AND(scales[0][2], scales[1][2]))
    _tag(tagger, graph, "zero rule")
    _mark(tagger, graph, "predicate", "group valid flag")
    sign = p[-1]
    magnitude = ripple_add(graph, [graph.XOR(bit, sign) for bit in p[:-1]],
                           [CONST0] * (len(p) - 1), sign)[0]
    _mark(tagger, graph, "sign", "p_g two's complement -> magnitude")
    scale = multiply_bits(graph, scales[0][0], scales[1][0])
    _mark(tagger, graph, "arithmetic", "scale significand product")
    value = multiply_bits(graph, magnitude, scale)[:MAGNITUDE_BITS]
    _mark(tagger, graph, "arithmetic", "|p_g| x scale product")
    exp_sum, carry = ripple_add(graph, scales[0][1], scales[1][1])
    _tag(tagger, graph, "scale multiply/exp add")
    _mark(tagger, graph, "arithmetic", "scale exponent sum")
    return value, sign, exp_sum + [carry], valid


def nvfp4_block_dot(pairs=G, tagger=None):
    """V1: ``sum_k a_k * b_k`` of ``pairs`` E2M1 pairs in units of 2**-2 (13 bits for 16)."""
    def describe(graph):
        return block_dot_bits(graph, 0, pairs, tagger)[0]
    return describe


def nvfp4_scaled_block(pairs=G, tagger=None):
    """V2: one group with its two UE4M3 scales (output layout in the module docstring)."""
    def describe(graph):
        value, sign, exponent, valid = scaled_block_bits(graph, 0, pairs, tagger)
        return value + [sign] + exponent + [valid]
    return describe


def _align(graph, frame, distance, tagger=None):
    """Shift ``frame`` right by the 8-bit ``distance`` (bits shifted out are dropped)."""
    for k in range(6):
        step, enable = 1 << k, distance[k]
        frame = [graph.MUX(enable, frame[i + step] if i + step < len(frame) else CONST0, frame[i])
                 for i in range(len(frame))]
    _mark(tagger, graph, "select", "alignment shift")
    far = graph.NOT(graph.OR(distance[6], distance[7]))
    _mark(tagger, graph, "predicate", "distance >= 64 detect")
    frame = [graph.AND(far, bit) for bit in frame]
    _mark(tagger, graph, "select", "distance >= 64 kill")
    return frame


def fixed_to_fp32_rz_bits(graph, bits, exponent, fraction_bits, tagger=None):
    """Two's complement ``S`` (unit ``2**(e_max - fraction_bits)``) -> binary32, RZ.

    ``exponent`` is ``e_max`` in the binary32 bias (8 bits). Same magnitude and
    binary-search normalization as ``majgraph.fixed_to_fp32_bits``; the
    significand is truncated, and the biased exponent is
    ``E_max + leading-one position - fraction_bits`` (modulo 256: valid only
    inside the domain). A zero sum gives +0.
    """
    width = len(bits)
    sign = bits[-1]
    value = ripple_add(graph, [graph.XOR(bit, sign) for bit in bits], [CONST0] * width, sign)[0]
    _mark(tagger, graph, "sign", "sum two's complement -> magnitude")
    if width < 24:
        value = [CONST0] * (24 - width) + value
    size = len(value)
    step = 1
    while step * 2 < size:
        step *= 2
    max_shift, kept = 2 * step - 1, {}
    while step:
        occupied = value[size - step]
        for bit in value[size - step + 1:]:
            occupied = graph.OR(occupied, bit)
        _mark(tagger, graph, "predicate", "leading-one search")
        value = [graph.MUX(occupied, value[i], value[i - step]) if i >= step
                 else graph.AND(occupied, value[i]) for i in range(size)]
        _mark(tagger, graph, "select", "normalization shift")
        kept[step] = occupied
        step //= 2
    nonzero = value[-1]
    # leading-one position = (width - 1) - shift, shift = max_shift - sum(kept steps)
    offset = _constant(((width - 1) - max_shift - fraction_bits) % 256, 8)
    distance = [kept.get(1 << i, CONST0) for i in range(8)]
    exponent = ripple_add(graph, exponent, ripple_add(graph, offset, distance)[0])[0]
    _mark(tagger, graph, "arithmetic", "result exponent")
    exponent = [graph.AND(nonzero, bit) for bit in exponent]
    sign = graph.AND(nonzero, sign)
    _mark(tagger, graph, "select", "zero-result mask")
    return value[size - 24:size - 1] + exponent + [sign]


def nvfp4_gst_fdpa(length, tagger=None):
    """V3: NVFP4 ``d = sum_g s_g 2**e_g + c`` (Algorithm 9), ``length`` in {16, 32, 64}."""
    if length % G or not 0 < length <= 64:
        raise ValueError("length must be 16, 32, or 64")

    def describe(graph):
        terms = []                    # (frame bits, sign, exponent 8 bits, valid, magnitude bound)
        for group in range(length // G):
            value, sign, exp_sum, valid = scaled_block_bits(graph, group, G, tagger)
            exponent = ripple_add(graph, exp_sum + [CONST0] * 3, _constant(GROUP_BIAS, 8))[0]
            _mark(tagger, graph, "arithmetic", "group exponent bias add")
            terms.append(([CONST0] * (F - 8) + value, sign, exponent, valid,
                          MAGNITUDE_LIMIT << (F - 8)))
            _tag(tagger, graph, "e_max/align/truncate")
        c = _bits(graph, "C_", 32)
        _tag(tagger, graph, "inputs")
        _mark(tagger, graph, "inputs", "inputs")
        fraction, field, c_sign = c[:23], c[23:31], c[31]
        hidden = _or_all(graph, field)
        _mark(tagger, graph, "predicate", "c hidden bit")
        exponent = [graph.OR(field[0], graph.NOT(hidden))] + field[1:]     # max(E_c, 1)
        _tag(tagger, graph, "e_max/align/truncate")
        _mark(tagger, graph, "select", "c exponent max(E, 1)")
        c_valid = graph.OR(hidden, _or_all(graph, fraction))
        _tag(tagger, graph, "zero rule")
        _mark(tagger, graph, "predicate", "c valid flag")
        terms.append(([CONST0] * (F - 23) + fraction + [hidden], c_sign, exponent, c_valid,
                      ((1 << 24) - 1) << (F - 23)))

        e_max, any_valid = terms[0][2], terms[0][3]
        for _, _, exponent, valid, _ in terms[1:]:
            not_less = ripple_add(graph, e_max, [graph.NOT(b) for b in exponent], CONST1)[1]
            _mark(tagger, graph, "predicate", "e_max compare")
            take = graph.AND(valid, graph.OR(graph.NOT(any_valid), graph.NOT(not_less)))
            _mark(tagger, graph, "predicate", "e_max take condition")
            e_max = [graph.MUX(take, new, old) for new, old in zip(exponent, e_max)]
            _mark(tagger, graph, "select", "e_max select")
            any_valid = graph.OR(any_valid, valid)
            _mark(tagger, graph, "predicate", "e_max take condition")
        aligned = []
        for frame, sign, exponent, _, limit in terms:
            distance = ripple_add(graph, e_max, [graph.NOT(b) for b in exponent], CONST1)[0]
            _mark(tagger, graph, "predicate", "alignment distance e_max - E")
            aligned.append((_align(graph, frame, distance, tagger), sign, limit))
        _tag(tagger, graph, "e_max/align/truncate")

        acc, bound = [], 0
        for frame, sign, limit in aligned:
            bound += limit
            term = [graph.XOR(bit, sign) for bit in frame] + [sign]
            _mark(tagger, graph, "sign", "term sign inversion")
            acc = accumulate_bits(graph, acc, term, bound.bit_length() + 1, sign_carry=True)
            _mark(tagger, graph, "arithmetic", "fused sum adder")
        _tag(tagger, graph, "fused sum")
        result = fixed_to_fp32_rz_bits(graph, acc, e_max, F, tagger)
        _tag(tagger, graph, "normalize/RZ")
        return result
    return describe

