"""Opt-in corrected FP8 ADD/MUL variants with incremental feature levels.

This module is an exploration artifact. It leaves the existing E4M3/E5M2
builders in ``fp8.py`` untouched and adds separately named profiles whose
cost growth can be attributed to individual correctness features:

``l1``          zero handling: exponent field 0 with fraction 0 is a true
                zero, zero is an additive identity, ``-0 + -0 = -0``, and a
                zero operand makes the product a signed zero.
``l2-ftz``      ``l1`` plus flush-to-zero: subnormal inputs are read as signed
                zero (DAZ) and results below the minimum normal flush to a
                signed zero; the exponent no longer wraps on underflow.
``l2-gradual``  ``l1`` plus gradual underflow: subnormal inputs and results
                are handled; the exponent no longer wraps on underflow.
``l3-*``        ``l2-*`` plus overflow and special values. E4M3 overflow
                saturates to +-448 (``S.1111.110``); E5M2 overflow produces
                +-Inf. A NaN input produces the canonical NaN ``0x7F``; E5M2
                ``Inf - Inf`` and ``Inf * 0`` produce ``0x7F``; E5M2 Inf
                operands otherwise propagate as signed Inf.
``l4-*``        ``l3-*`` plus round-to-nearest-even with guard/round/sticky
                bits instead of truncation. ``l4-gradual`` equals the exact
                rational result rounded RNE (with the overflow policy above).
                ``l4-ftz`` rounds with an unbounded exponent and then flushes
                results below the minimum normal to a signed zero.

Levels ``l1``..``l3`` keep the existing truncating datapath (bounded alignment
window, discarded shifted-out bits), so their numerical results still differ
from exactly rounded arithmetic; only the range and special-value behavior is
corrected. The existing builders are level ``l0``.
"""

from dataclasses import dataclass, replace
from fractions import Fraction
from functools import lru_cache

from .fp8 import (
    E4M3,
    E5M2,
    FP8Builder,
    _alignment_predicates,
    _leading_bit_predicates,
)


@dataclass(frozen=True)
class CorrectionLevel:
    name: str
    subnormal: str | None  # None, "ftz", or "gradual"
    special: bool
    rne: bool
    zero: bool = True
    # ADD only. False: keep the existing fp8.py datapath structure so that the
    # growth is attributable (RNE levels must still widen the alignment and use
    # grouped alignment). True: grouped alignment, one effective-operation
    # negation instead of three conditional two's complements, and XOR built
    # from the existing full-adder sequence.
    optimized: bool = False


LEVELS = {
    "l1": CorrectionLevel("l1", None, False, False),
    "l2-ftz": CorrectionLevel("l2-ftz", "ftz", False, False),
    "l2-gradual": CorrectionLevel("l2-gradual", "gradual", False, False),
    "l3-ftz": CorrectionLevel("l3-ftz", "ftz", True, False),
    "l3-gradual": CorrectionLevel("l3-gradual", "gradual", True, False),
    "l4-ftz": CorrectionLevel("l4-ftz", "ftz", True, True),
    "l4-gradual": CorrectionLevel("l4-gradual", "gradual", True, True),
}

LEVEL_CONTRACTS = {
    "l1": "zero operands/results handled; subnormal, overflow, and special values outside the contract; truncating",
    "l2-ftz": "zero handling plus DAZ/FTZ (signed zero), no underflow exponent wrap; overflow and special values outside the contract; truncating",
    "l2-gradual": "zero handling plus gradual underflow (subnormal inputs and results), no underflow exponent wrap; overflow and special values outside the contract; truncating",
    "l3-ftz": "DAZ/FTZ plus overflow policy (E4M3 saturate, E5M2 Inf) and canonical NaN 0x7F; truncating",
    "l3-gradual": "gradual underflow plus overflow policy (E4M3 saturate, E5M2 Inf) and canonical NaN 0x7F; truncating",
    "l4-ftz": "l3-ftz with round-to-nearest-even (unbounded-exponent rounding, then flush below minimum normal)",
    "l4-gradual": "exact rational result rounded to nearest even, gradual underflow, E4M3 saturate / E5M2 Inf, canonical NaN 0x7F",
}

FORMATS = {"e4m3": E4M3, "e5m2": E5M2}
CANONICAL_NAN = 0x7F


class CorrectedFP8Builder(FP8Builder):
    """FP8 builder with constant folding and cached complements for new logic.

    The helpers only skip gates whose result is a known constant or an
    existing row; every emitted gate is an ordinary parent primitive. Rows are
    never modified after they are returned, so caching complements is safe.
    """

    def _not_cache(self):
        if not hasattr(self, "_nots"):
            self._nots = {}
        return self._nots

    def lnot(self, a):
        if a == self.zero:
            return self.one
        if a == self.one:
            return self.zero
        cache = self._not_cache()
        if a not in cache:
            cache[a] = self.bit_not(a)
        return cache[a]

    def land(self, a, b):
        if a == self.zero or b == self.zero:
            return self.zero
        if a == self.one:
            return b
        if b == self.one or a == b:
            return a
        return self.bit_and(a, b)

    def lor(self, a, b):
        if a == self.one or b == self.one:
            return self.one
        if a == self.zero:
            return b
        if b == self.zero or a == b:
            return a
        return self.bit_or(a, b)

    def land_all(self, bits):
        value = self.one
        for bit in bits:
            value = self.land(value, bit)
        return value

    def lor_all(self, bits):
        value = self.zero
        for bit in bits:
            value = self.lor(value, bit)
        return value

    def lmux(self, predicate, yes, no):
        if yes == no:
            return yes
        return self.lor(
            self.land(predicate, yes), self.land(self.lnot(predicate), no)
        )

    def lmaj(self, a, b, c):
        return self.majority([a, b, c])

    def equals_cached(self, value, constant):
        return self.land_all(
            row if (constant >> bit) & 1 else self.lnot(row)
            for bit, row in enumerate(value)
        )

    def xor_fast(self, a, b):
        """XOR as the sum output of the shared full-adder sequence (6 primitives)."""
        if a == self.zero:
            return b
        if b == self.zero:
            return a
        if a == self.one:
            return self.lnot(b)
        if b == self.one:
            return self.lnot(a)
        total, _ = self.full_add(a, b, self.zero)
        return total

    def conditional_negate_fast(self, magnitude, negative):
        inverted = [
            negative if row == self.zero else self.xor_fast(row, negative)
            for row in magnitude
        ]
        return self.add(inverted, [self.zero] * len(magnitude), cin=negative)[:-1]

    def prefix_or(self, bits):
        """prefix[k] = OR(bits[0..k]) with constant folding."""
        prefix = []
        value = self.zero
        for bit in bits:
            value = self.lor(value, bit)
            prefix.append(value)
        return prefix


def _new_corrected_builder(format_, level, op):
    builder = CorrectedFP8Builder(
        [
            f"{operand}{bit}"
            for operand in ("A", "B")
            for bit in range(format_.total_bits)
        ]
    )
    builder.width = format_.total_bits
    builder.format_name = format_.name
    builder.exponent_bits = format_.exponent_bits
    builder.fraction_bits = format_.fraction_bits
    builder.constants = {builder.zero: 0, builder.one: 1}
    builder.fp8_correction = level.name
    builder.fp8_level = level
    builder.fp8_operation = op
    return builder


def _shift_right_sticky(builder, bits, shift, prefix):
    """Shift right by ``shift``; position 0 becomes OR of everything at/below it."""
    width = len(bits)
    out = [builder.zero] * width
    for position in range(1, width):
        source = position + shift
        out[position] = bits[source] if source < width else builder.zero
    out[0] = prefix[min(shift, width - 1)]
    return out


def _special_inputs(builder, format_, operand):
    fraction_bits = format_.fraction_bits
    exponent = operand[fraction_bits:format_.sign_bit]
    fraction = operand[:fraction_bits]
    if format_ is E4M3:
        return {"nan": builder.land_all(operand[: format_.sign_bit])}
    special = builder.land_all(exponent)
    return {
        "special": special,
        "nan": builder.land(special, builder.lor_all(fraction)),
    }


def _apply_overflow_and_specials(
    builder, format_, fraction, exponent, sign, special_a, special_b, extra_nan
):
    """Saturate/Inf on overflow and force canonical NaN.

    ``exponent`` is nonnegative and at least E+1 bits wide.
    """
    exponent_bits = format_.exponent_bits
    up = format_.name.upper()
    builder.stage = f"{up} overflow and special values"
    low = exponent[:exponent_bits]
    # One combined force flag per field avoids separate saturate/Inf and NaN
    # OR passes: bits that are 1 in both the overflow and NaN encodings are
    # ORed once with (overflow OR nan).
    if format_ is E4M3:
        nan = builder.lor(special_a["nan"], special_b["nan"])
        overflow = builder.lor(
            builder.lor_all(exponent[exponent_bits:]),
            builder.land(builder.land_all(low), builder.land_all(fraction)),
        )
        force = builder.lor(overflow, nan)
        # Overflow saturates to S.1111.110; NaN becomes 0.1111.111.
        fraction = [
            builder.lor(nan, builder.land(builder.lnot(overflow), fraction[0]))
        ] + [builder.lor(force, bit) for bit in fraction[1:]]
        low = [builder.lor(force, bit) for bit in low]
    else:
        nan = builder.lor_all([special_a["nan"], special_b["nan"], extra_nan])
        overflow = builder.lor(
            builder.lor_all(exponent[exponent_bits:]), builder.land_all(low)
        )
        infinite = builder.lor_all(
            [overflow, special_a["special"], special_b["special"]]
        )
        # Inf is S.11111.00; NaN becomes 0.11111.11.
        fraction = [
            builder.lor(nan, builder.land(builder.lnot(infinite), bit))
            for bit in fraction
        ]
        force = builder.lor(infinite, nan)
        low = [builder.lor(force, bit) for bit in low]
    sign = builder.land(builder.lnot(nan), sign)
    builder.taps["result_nan"] = [nan]
    return fraction, low, sign


def _build_corrected_add(format_, level):
    builder = _new_corrected_builder(format_, level, "add")
    b = builder
    exponent_bits = format_.exponent_bits
    fraction_bits = format_.fraction_bits
    sign_bit = format_.sign_bit
    left = [f"A{bit}" for bit in range(format_.total_bits)]
    right = [f"B{bit}" for bit in range(format_.total_bits)]
    zero, one = b.zero, b.one
    up = format_.name.upper()
    gradual = level.subnormal == "gradual"
    ftz = level.subnormal == "ftz"

    if level.special:
        b.stage = f"{up} ADD.S: detect special inputs"
        special_a = _special_inputs(b, format_, left)
        special_b = _special_inputs(b, format_, right)

    b.stage = f"{up} ADD.0: implicit bits and effective exponents"
    left_exponent = left[fraction_bits:sign_bit]
    right_exponent = right[fraction_bits:sign_bit]
    left_fraction = left[:fraction_bits]
    right_fraction = right[:fraction_bits]
    if level.zero:
        hidden_a = b.lor_all(left_exponent)
        hidden_b = b.lor_all(right_exponent)
    else:
        hidden_a = hidden_b = one  # existing implicit-one behavior
    if ftz:
        left_fraction = [b.land(hidden_a, bit) for bit in left_fraction]
        right_fraction = [b.land(hidden_b, bit) for bit in right_fraction]
    if gradual:
        left_exponent = [b.lor(left_exponent[0], b.lnot(hidden_a))] + left_exponent[1:]
        right_exponent = [b.lor(right_exponent[0], b.lnot(hidden_b))] + right_exponent[1:]

    guard = 3 if level.rne else 0
    aligned_width = fraction_bits + 2 + guard
    full_left = [zero] * guard + left_fraction + [hidden_a, zero]
    full_right = [zero] * guard + right_fraction + [hidden_b, zero]

    b.stage = f"{up} ADD.1: exponent difference and alignment predicates"
    result_sign_source = None
    if not (level.rne or level.optimized):
        # Existing bounded-alignment structure (fp8.py ADD.1/ADD.2).
        difference = b.add(
            left_exponent + [zero],
            [b.bit_not(row) for row in right_exponent + [zero]],
            cin=one,
        )[: exponent_bits + 1]
        branch_names, branch_predicates = _alignment_predicates(
            b, difference, fraction_bits
        )
        b.stage = f"{up} ADD.2: select aligned operands and common exponent"
        alternatives = [(full_left, [zero] * aligned_width, left_exponent)]
        for shift in range(fraction_bits, 0, -1):
            alternatives.append(
                (full_left, full_right[shift:] + [zero] * shift, left_exponent)
            )
        alternatives.append((full_left, full_right, left_exponent))
        for shift in range(1, fraction_bits + 1):
            alternatives.append(
                (full_left[shift:] + [zero] * shift, full_right, right_exponent)
            )
        alternatives.append(([zero] * aligned_width, full_right, right_exponent))
        cases = list(zip(branch_predicates, alternatives))
        aligned_left = b.case_select([(p, alt[0]) for p, alt in cases], aligned_width)
        aligned_right = b.case_select([(p, alt[1]) for p, alt in cases], aligned_width)
        common_exponent = b.case_select(
            [(p, alt[2]) for p, alt in cases], exponent_bits
        )
    elif level.optimized and level.rne:
        # Swap so that only one operand needs the widened sticky shifter, and
        # decode the shift from |d| (E bits) instead of signed d (E+1 bits).
        # (Measured: for the truncating levels the swap costs more than the
        # second shifter it removes, so they keep the grouped alignment below.)
        window = fraction_bits + 2
        difference = b.add(
            left_exponent + [zero],
            [b.lnot(row) for row in right_exponent] + [one],
            cin=one,
        )[: exponent_bits + 1]
        negative = difference[-1]
        distance = b.conditional_negate_fast(difference, negative)[:exponent_bits]
        equal = {shift: b.equals_cached(distance, shift) for shift in range(window + 1)}
        far = b.lnot(b.lor_all(list(equal.values())))
        b.stage = f"{up} ADD.2: swap, shift the smaller operand with sticky, common exponent"
        big = [b.lmux(negative, r, l) for l, r in zip(full_left, full_right)]
        small = [b.lmux(negative, l, r) for l, r in zip(full_left, full_right)]
        result_sign_source = b.lmux(negative, right[sign_bit], left[sign_bit])
        prefix_small = b.prefix_or(small)
        aligned_left = big
        aligned_right = b.case_select(
            [(equal[0], small)]
            + [
                (equal[shift], _shift_right_sticky(b, small, shift, prefix_small))
                for shift in range(1, window + 1)
            ]
            + [(far, _shift_right_sticky(b, small, aligned_width, prefix_small))],
            aligned_width,
        )
        common_exponent = [
            b.lmux(negative, r, l) for l, r in zip(left_exponent, right_exponent)
        ]
    else:
        # Grouped alignment: unshifted operands use one predicate (d >= 0 or
        # d <= 0) instead of one predicate per difference. With RNE the
        # window widens to F+2 and shifted-out bits collapse into a sticky bit.
        window = fraction_bits + 2 if level.rne else fraction_bits

        def shifted(bits, shift, prefix):
            if level.rne:
                return _shift_right_sticky(b, bits, shift, prefix)
            return bits[shift:] + [zero] * min(shift, len(bits))

        difference = b.add(
            left_exponent + [zero],
            [b.lnot(row) for row in right_exponent] + [one],
            cin=one,
        )[: exponent_bits + 1]
        negative = difference[-1]
        nonnegative = b.lnot(negative)
        equal = {
            delta: b.equals_cached(difference, delta % (1 << (exponent_bits + 1)))
            for delta in range(-window, window + 1)
        }
        if level.rne:
            right_far = b.land(
                nonnegative,
                b.lnot(b.lor_all([equal[d] for d in range(0, window + 1)])),
            )
            left_far = b.land(
                negative, b.lnot(b.lor_all([equal[-d] for d in range(1, window + 1)]))
            )
        else:
            right_far = left_far = zero  # beyond the window the operand is dropped
        right_unshifted = b.lor(negative, equal[0])
        b.stage = f"{up} ADD.2: select aligned operands with sticky and common exponent"
        prefix_left = b.prefix_or(full_left) if level.rne else None
        prefix_right = b.prefix_or(full_right) if level.rne else None
        aligned_left = b.case_select(
            [(nonnegative, full_left)]
            + [
                (equal[-d], shifted(full_left, d, prefix_left))
                for d in range(1, window + 1)
            ]
            + [(left_far, shifted(full_left, aligned_width, prefix_left))],
            aligned_width,
        )
        aligned_right = b.case_select(
            [(right_unshifted, full_right)]
            + [
                (equal[d], shifted(full_right, d, prefix_right))
                for d in range(1, window + 1)
            ]
            + [(right_far, shifted(full_right, aligned_width, prefix_right))],
            aligned_width,
        )
        common_exponent = b.case_select(
            [(nonnegative, left_exponent), (negative, right_exponent)], exponent_bits
        )
    if result_sign_source is None:
        result_sign_source = left[sign_bit]
    b.taps.update(
        aligned_left=aligned_left,
        aligned_right=aligned_right,
        common_exponent=common_exponent,
    )

    if not level.optimized:
        b.stage = f"{up} ADD.3: convert aligned operands to signed values"
        signed_left = b.conditional_twos_complement(aligned_left + [zero], left[sign_bit])
        signed_right = b.conditional_twos_complement(aligned_right + [zero], right[sign_bit])

        b.stage = f"{up} ADD.4: add signed significands"
        signed_sum = b.add(signed_left, signed_right)[: aligned_width + 1]
        sum_sign = signed_sum[-1]

        b.stage = f"{up} ADD.5: obtain sign and absolute magnitude"
        magnitude = b.conditional_twos_complement(signed_sum, sum_sign)[:aligned_width]
        # Both operands negative => negative result, including -0 + -0.
        sign = (
            b.lmaj(sum_sign, left[sign_bit], right[sign_bit]) if level.zero else sum_sign
        )
    else:
        b.stage = f"{up} ADD.3: effective operation"
        effective_subtract = b.xor_fast(left[sign_bit], right[sign_bit])
        inverted_right = [
            effective_subtract if row == zero else b.xor_fast(row, effective_subtract)
            for row in aligned_right + [zero]
        ]
        b.stage = f"{up} ADD.4: add or subtract aligned significands"
        signed_sum = b.add(aligned_left + [zero], inverted_right, cin=effective_subtract)[
            : aligned_width + 1
        ]
        sum_sign = signed_sum[-1]
        b.stage = f"{up} ADD.5: obtain sign and absolute magnitude"
        magnitude = b.conditional_negate_fast(signed_sum, sum_sign)[:aligned_width]
        sign = None  # needs the exact-zero test; resolved after normalization
    b.taps.update(magnitude=magnitude)

    hidden_position = fraction_bits + guard
    lowest = 2 if level.rne else 0
    detect = list(magnitude[lowest:])
    sentinel_positions = set()
    if gradual:
        b.stage = f"{up} ADD.6a: clamp normalization at the minimum exponent"
        for common in range(1, hidden_position - lowest + 1):
            position = hidden_position + 1 - common
            sentinel = b.equals_cached(common_exponent, common)
            detect[position - lowest] = b.lor(detect[position - lowest], sentinel)
            sentinel_positions.add(position)

    b.stage = f"{up} ADD.6: detect leading magnitude bit"
    _, predicates = _leading_bit_predicates(b, detect)
    leading_cases = list(
        zip(range(aligned_width - 1, lowest - 1, -1), predicates[:-1])
    )
    magnitude_zero = predicates[-1]

    prefix_magnitude = b.prefix_or(magnitude) if level.rne else None
    if sign is None:
        b.stage = f"{up} ADD.5b: result sign (x - x = +0)"
        if gradual and not level.rne:
            exact_zero = b.lnot(b.lor_all(magnitude))
        elif gradual:
            exact_zero = b.lnot(prefix_magnitude[-1])
        else:
            exact_zero = magnitude_zero
        cancellation = (
            b.land(effective_subtract, exact_zero) if level.zero else exact_zero
        )
        sign = b.land(b.xor_fast(result_sign_source, sum_sign), b.lnot(cancellation))
    b.taps["result_sign"] = [sign]

    b.stage = f"{up} ADD.7: select fraction, guard, and sticky bits"
    fraction_cases = []
    guard_cases = []
    sticky_cases = []
    for leading_bit, predicate in leading_cases:
        lsb = leading_bit - fraction_bits
        fraction_cases.append(
            (
                predicate,
                [
                    magnitude[lsb + bit] if lsb + bit >= 0 else zero
                    for bit in range(fraction_bits)
                ],
            )
        )
        if level.rne:
            guard_cases.append((predicate, [magnitude[lsb - 1] if lsb >= 1 else zero]))
            sticky_cases.append(
                (predicate, [prefix_magnitude[lsb - 2] if lsb >= 2 else zero])
            )
    fraction = b.case_select(fraction_cases, fraction_bits)

    b.stage = f"{up} ADD.8: apply normalization exponent adjustment"
    if gradual:
        exponent_width = exponent_bits + 1
    else:
        exponent_width = exponent_bits + 2
    exponent_mask = (1 << exponent_width) - 1
    delta_cases = [
        (predicate, b.const((leading_bit - hidden_position) & exponent_mask, exponent_width))
        for leading_bit, predicate in leading_cases
    ]
    exponent_delta = b.case_select(delta_cases, exponent_width)
    exponent = b.add(
        common_exponent + [zero] * (exponent_width - exponent_bits), exponent_delta
    )[:exponent_width]
    if gradual:
        hidden = b.lor_all(
            [
                b.land(predicate, magnitude[leading_bit])
                if leading_bit in sentinel_positions
                else predicate
                for leading_bit, predicate in leading_cases
            ]
        )
        exponent = [b.land(hidden, row) for row in exponent]
    else:
        nonzero = b.lnot(magnitude_zero)
        exponent = [b.land(nonzero, row) for row in exponent]

    if level.rne:
        b.stage = f"{up} ADD.9: round to nearest even"
        guard_bit = b.case_select(guard_cases, 1)[0]
        sticky_bit = b.case_select(sticky_cases, 1)[0]
        round_up = b.land(guard_bit, b.lor(sticky_bit, fraction[0]))
        code = b.add(fraction + exponent, [zero] * (fraction_bits + exponent_width), cin=round_up)
        fraction = code[:fraction_bits]
        exponent = code[fraction_bits:fraction_bits + exponent_width]

    if ftz:
        b.stage = f"{up} ADD.10: flush results below the minimum normal"
        keep = b.land(b.lnot(exponent[-1]), b.lor_all(exponent[:-1]))
        fraction = [b.land(keep, row) for row in fraction]
        exponent = [b.land(keep, row) for row in exponent]

    if level.special:
        extra_nan = zero
        if format_ is E5M2:
            extra_nan = b.land_all(
                [special_a["special"], special_b["special"], magnitude_zero]
            )
        fraction, low, sign = _apply_overflow_and_specials(
            b, format_, fraction, exponent, sign, special_a, special_b, extra_nan
        )
    else:
        low = exponent[:exponent_bits]
    b.taps.update(fraction=fraction, exponent_wide=exponent)

    b.stage = f"{up} ADD output: export fraction, exponent, and sign"
    b.export("R", fraction + low + [sign])
    return b


def _build_corrected_mul(format_, level):
    builder = _new_corrected_builder(format_, level, "mul")
    b = builder
    exponent_bits = format_.exponent_bits
    fraction_bits = format_.fraction_bits
    sign_bit = format_.sign_bit
    left = [f"A{bit}" for bit in range(format_.total_bits)]
    right = [f"B{bit}" for bit in range(format_.total_bits)]
    zero, one = b.zero, b.one
    up = format_.name.upper()
    gradual = level.subnormal == "gradual"
    ftz = level.subnormal == "ftz"
    left_exponent = left[fraction_bits:sign_bit]
    right_exponent = right[fraction_bits:sign_bit]
    left_fraction = left[:fraction_bits]
    right_fraction = right[:fraction_bits]

    if level.special:
        b.stage = f"{up} MUL.S: detect special inputs"
        special_a = _special_inputs(b, format_, left)
        special_b = _special_inputs(b, format_, right)

    b.stage = f"{up} MUL.1: sign XOR"
    sign = b.bit_xor(left[sign_bit], right[sign_bit])

    signed_width = exponent_bits + 2
    if gradual:
        operands = []
        for name, exponent, fraction in (
            ("left", left_exponent, left_fraction),
            ("right", right_exponent, right_fraction),
        ):
            b.stage = f"{up} MUL.0: normalize {name} subnormal significand"
            hidden = b.lor_all(exponent)
            _, predicates = _leading_bit_predicates(b, fraction + [hidden])
            cases = []
            exponent_cases = []
            for leading_bit, predicate in zip(
                range(fraction_bits, -1, -1), predicates[:-1]
            ):
                shift = fraction_bits - leading_bit
                cases.append(
                    (
                        predicate,
                        [
                            fraction[bit - shift] if bit - shift >= 0 else zero
                            for bit in range(fraction_bits)
                        ],
                    )
                )
                if shift:
                    exponent_cases.append(
                        (
                            predicate,
                            b.const((1 - shift) % (1 << signed_width), signed_width),
                        )
                    )
            operands.append(
                (
                    b.case_select(cases, fraction_bits),
                    # The exponent field is zero unless the operand is normal,
                    # so it can be ORed with the subnormal constants unmasked.
                    [
                        b.lor(field, constant)
                        for field, constant in zip(
                            exponent + [zero, zero],
                            b.case_select(exponent_cases, signed_width),
                        )
                    ],
                    predicates[-1],
                )
            )
        (left_fraction, left_signed, left_zero), (
            right_fraction,
            right_signed,
            right_zero,
        ) = operands

    b.stage = f"{up} MUL.2: multiply implicit-one significands"
    product = b.multiply(left_fraction + [one], right_fraction + [one])
    b.taps["significand_product"] = product
    normalization = product[2 * fraction_bits + 1]

    b.stage = f"{up} MUL.3: select fraction (and guard/sticky) bits"
    fraction = [
        b.select(
            normalization,
            product[fraction_bits + 1 + bit],
            product[fraction_bits + bit],
        )
        for bit in range(fraction_bits)
    ]
    if level.rne:
        prefix_product = b.prefix_or(product)
        guard_bit = b.select(
            normalization, product[fraction_bits], product[fraction_bits - 1]
        )
        sticky_bit = b.select(
            normalization,
            prefix_product[fraction_bits - 1],
            prefix_product[fraction_bits - 2] if fraction_bits >= 2 else zero,
        )

    if not gradual:
        b.stage = f"{up} MUL.4: add exponents and normalization bit"
        exponent_sum = b.add(left_exponent, right_exponent, cin=normalization)
        b.stage = f"{up} MUL.5: subtract exponent bias"
        exponent_sum_width = exponent_bits + 1
        bias = b.const((1 << exponent_sum_width) - format_.bias, exponent_sum_width)
        adjusted = b.add(exponent_sum, bias)
        nonnegative = adjusted[exponent_bits + 1]
        b.stage = f"{up} MUL.7: mask zero-exponent inputs"
        hidden_a = b.reduce_or(left_exponent)
        hidden_b = b.reduce_or(right_exponent)
        neither_zero = b.bit_and(hidden_a, hidden_b)
        if level.special and format_ is E5M2:
            left_zero, right_zero = b.lnot(hidden_a), b.lnot(hidden_b)
        if ftz and not level.rne:
            neither_zero = b.land(
                neither_zero,
                b.land(nonnegative, b.lor_all(adjusted[: exponent_bits + 1])),
            )
        if not level.rne:
            b.stage = f"{up} MUL.6: clamp exponent field range"
            overflow = b.bit_and(nonnegative, adjusted[exponent_bits])
            exponent = [
                b.bit_or(overflow, b.bit_and(nonnegative, adjusted[bit]))
                for bit in range(exponent_bits)
            ]
            b.stage = f"{up} MUL.7: mask zero-exponent inputs and underflow"
            exponent = [b.land(bit, neither_zero) for bit in exponent]
            fraction = [b.land(bit, neither_zero) for bit in fraction]
            if level.special:
                overflow = b.land(neither_zero, overflow)
                exponent = exponent + [overflow]
        else:
            # Signed exponent: adjusted[0..E] with sign = NOT nonnegative.
            exponent = adjusted[: exponent_bits + 1] + [b.lnot(nonnegative)]
            b.stage = f"{up} MUL.9: round to nearest even"
            round_up = b.land(guard_bit, b.lor(sticky_bit, fraction[0]))
            code = b.add(
                fraction + exponent, [zero] * (fraction_bits + signed_width), cin=round_up
            )
            fraction = code[:fraction_bits]
            exponent = code[fraction_bits:fraction_bits + signed_width]
            b.stage = f"{up} MUL.10: flush zero inputs and results below the minimum normal"
            keep = b.land_all(
                [neither_zero, b.lnot(exponent[-1]), b.lor_all(exponent[:-1])]
            )
            fraction = [b.land(keep, row) for row in fraction]
            exponent = [b.land(keep, row) for row in exponent[:-1]]
    else:
        b.stage = f"{up} MUL.4: add signed exponents and subtract bias"
        exponent_sum = b.add(left_signed, right_signed, cin=normalization)[:signed_width]
        bias = b.const((-format_.bias) % (1 << signed_width), signed_width)
        exponent = b.add(exponent_sum, bias)[:signed_width]
        b.taps["exponent_signed"] = exponent
        negative = exponent[-1]
        positive = b.land(b.lnot(negative), b.lor_all(exponent[:-1]))
        maximum_shift = fraction_bits + 1 if level.rne else fraction_bits

        b.stage = f"{up} MUL.6: denormalize results below the minimum normal"
        if level.rne:
            extended = [sticky_bit, guard_bit] + fraction + [one]
        else:
            extended = fraction + [one]
        low_bits = 2 if level.rne else 0
        prefix_extended = b.prefix_or(extended)
        cases = [(positive, extended)]
        for shift in range(1, maximum_shift + 1):
            predicate = b.equals_cached(exponent, (1 - shift) % (1 << signed_width))
            if level.rne:
                shifted = _shift_right_sticky(b, extended, shift, prefix_extended)
            else:
                shifted = extended[shift:] + [zero] * shift
            cases.append((predicate, shifted))
        selected = b.case_select(cases, len(extended))
        fraction = selected[low_bits:low_bits + fraction_bits]
        exponent_field = [b.land(positive, row) for row in exponent[: exponent_bits + 1]]
        if level.rne:
            b.stage = f"{up} MUL.9: round to nearest even"
            round_up = b.land(selected[1], b.lor(selected[0], fraction[0]))
            code = b.add(
                fraction + exponent_field,
                [zero] * (fraction_bits + exponent_bits + 1),
                cin=round_up,
            )
            fraction = code[:fraction_bits]
            exponent_field = code[fraction_bits:]
        if not level.special:
            b.stage = f"{up} MUL.7: clamp exponent field range"
            overflow = b.land(b.lnot(negative), exponent[exponent_bits])
            exponent_field = [
                b.lor(overflow, bit) for bit in exponent_field[:exponent_bits]
            ]
        b.stage = f"{up} MUL.8: mask zero operands"
        nonzero = b.lnot(b.lor(left_zero, right_zero))
        fraction = [b.land(nonzero, row) for row in fraction]
        exponent = [b.land(nonzero, row) for row in exponent_field]

    if level.special:
        extra_nan = zero
        if format_ is E5M2:
            extra_nan = b.lor(
                b.land(special_a["special"], right_zero),
                b.land(special_b["special"], left_zero),
            )
        fraction, low, sign = _apply_overflow_and_specials(
            b, format_, fraction, exponent, sign, special_a, special_b, extra_nan
        )
    else:
        low = exponent[:exponent_bits]
        if not format_.finite_only:
            # Existing fp8.py MUL.8 step, kept for the non-special levels.
            b.stage = f"{up} MUL.8: propagate all-ones input exponents"
            either_all_ones = b.bit_or(
                b.reduce_and(left_exponent), b.reduce_and(right_exponent)
            )
            low = [b.bit_or(bit, either_all_ones) for bit in low]

    b.stage = f"{up} MUL output: export fraction, exponent, and sign"
    b.export("R", fraction + low + [sign])
    return b


# ---------------------------------------------------------------------------
# Scalar references
# ---------------------------------------------------------------------------


def _fields(value, format_):
    return (
        (value >> format_.sign_bit) & 1,
        (value >> format_.fraction_bits) & format_.exponent_mask,
        value & format_.fraction_mask,
    )


def _apply_specials_scalar(format_, value, sign, fraction, exponent, nan_extra, a, b):
    """Scalar transcription of _apply_overflow_and_specials."""
    fraction_bits = format_.fraction_bits
    exponent_mask = format_.exponent_mask
    fraction_mask = format_.fraction_mask
    _, exponent_a, fraction_a = _fields(a, format_)
    _, exponent_b, fraction_b = _fields(b, format_)
    if format_ is E4M3:
        nan = (a & 0x7F) == 0x7F or (b & 0x7F) == 0x7F
        overflow = exponent > exponent_mask or (
            exponent == exponent_mask and fraction == fraction_mask
        )
        if overflow:
            exponent, fraction = exponent_mask, fraction_mask - 1
    else:
        special_a = exponent_a == exponent_mask
        special_b = exponent_b == exponent_mask
        nan = (
            (special_a and fraction_a != 0)
            or (special_b and fraction_b != 0)
            or nan_extra(special_a, special_b)
        )
        if exponent >= exponent_mask or special_a or special_b:
            exponent, fraction = exponent_mask, 0
    if nan:
        return CANONICAL_NAN
    return (sign << format_.sign_bit) | ((exponent & exponent_mask) << fraction_bits) | fraction


def corrected_add_truncating_reference(a, b, format_, level):
    """Scalar transcription of the corrected truncating (l1..l3) ADD datapath."""
    if level.rne:
        raise ValueError("RNE levels are checked against the exact reference")
    fraction_bits = format_.fraction_bits
    exponent_bits = format_.exponent_bits
    sign_a, exponent_a, fraction_a = _fields(a, format_)
    sign_b, exponent_b, fraction_b = _fields(b, format_)
    hidden_a, hidden_b = int(exponent_a != 0), int(exponent_b != 0)
    if not level.zero:
        hidden_a = hidden_b = 1
    if level.subnormal == "ftz":
        fraction_a *= hidden_a
        fraction_b *= hidden_b
    if level.subnormal == "gradual":
        exponent_a, exponent_b = max(exponent_a, 1), max(exponent_b, 1)
    significand_a = (hidden_a << fraction_bits) | fraction_a
    significand_b = (hidden_b << fraction_bits) | fraction_b
    difference = exponent_a - exponent_b
    if difference > fraction_bits:
        aligned_a, aligned_b, common = significand_a, 0, exponent_a
    elif difference >= 0:
        aligned_a, aligned_b, common = significand_a, significand_b >> difference, exponent_a
    elif difference >= -fraction_bits:
        aligned_a, aligned_b, common = significand_a >> -difference, significand_b, exponent_b
    else:
        aligned_a, aligned_b, common = 0, significand_b, exponent_b
    total = (-aligned_a if sign_a else aligned_a) + (-aligned_b if sign_b else aligned_b)
    sum_sign = int(total < 0)
    magnitude = abs(total)
    sign = int(sum_sign + sign_a + sign_b >= 2) if level.zero else sum_sign
    gradual = level.subnormal == "gradual"
    clamp = gradual and common <= fraction_bits
    if magnitude == 0 and not clamp:
        fraction, exponent = 0, 0
    else:
        leading = magnitude.bit_length() - 1
        if clamp:
            leading = max(leading, fraction_bits + 1 - common)
        lsb = leading - fraction_bits
        shifted = magnitude >> lsb if lsb >= 0 else magnitude << -lsb
        fraction = shifted & format_.fraction_mask
        exponent = common + leading - fraction_bits
        if gradual and not (magnitude >> leading) & 1:
            exponent = 0
    width = exponent_bits + 1 if gradual else exponent_bits + 2
    exponent_wide = exponent % (1 << width)
    if level.subnormal == "ftz" and exponent <= 0:
        fraction, exponent_wide = 0, 0
    if not level.special:
        return (
            (sign << format_.sign_bit)
            | ((exponent_wide & format_.exponent_mask) << fraction_bits)
            | fraction
        )
    return _apply_specials_scalar(
        format_,
        None,
        sign,
        fraction,
        exponent_wide,
        lambda special_a, special_b: special_a and special_b and magnitude == 0,
        a,
        b,
    )


def corrected_mul_truncating_reference(a, b, format_, level):
    """Scalar transcription of the corrected truncating (l1..l3) MUL datapath."""
    if level.rne:
        raise ValueError("RNE levels are checked against the exact reference")
    fraction_bits = format_.fraction_bits
    exponent_bits = format_.exponent_bits
    exponent_mask = format_.exponent_mask
    fraction_mask = format_.fraction_mask
    sign_a, exponent_a, fraction_a = _fields(a, format_)
    sign_b, exponent_b, fraction_b = _fields(b, format_)
    sign = sign_a ^ sign_b
    if level.subnormal != "gradual":
        product = ((1 << fraction_bits) | fraction_a) * ((1 << fraction_bits) | fraction_b)
        normalized = product >> (2 * fraction_bits + 1)
        fraction = (product >> (fraction_bits + normalized)) & fraction_mask
        adjusted = exponent_a + exponent_b - format_.bias + normalized
        overflow = adjusted >= (1 << exponent_bits)
        exponent = exponent_mask if overflow else max(0, adjusted)
        keep = exponent_a != 0 and exponent_b != 0
        if level.subnormal == "ftz":
            keep = keep and adjusted > 0
        if not keep:
            fraction, exponent, overflow = 0, 0, False
        zero_a, zero_b = exponent_a == 0, exponent_b == 0
        exponent_wide = exponent | ((1 << exponent_bits) if overflow else 0)
    else:
        normalized_operands = []
        for exponent_x, fraction_x in ((exponent_a, fraction_a), (exponent_b, fraction_b)):
            if exponent_x:
                normalized_operands.append(((1 << fraction_bits) | fraction_x, exponent_x, False))
            elif fraction_x:
                shift = fraction_bits - (fraction_x.bit_length() - 1)
                normalized_operands.append((fraction_x << shift, 1 - shift, False))
            else:
                normalized_operands.append((1 << fraction_bits, 0, True))
        (significand_a, signed_a, zero_a), (significand_b, signed_b, zero_b) = normalized_operands
        product = significand_a * significand_b
        normalized = product >> (2 * fraction_bits + 1)
        fraction = (product >> (fraction_bits + normalized)) & fraction_mask
        exponent = signed_a + signed_b - format_.bias + normalized
        if exponent >= 1:
            exponent_wide = exponent
        else:
            shift = 1 - exponent
            fraction = (((1 << fraction_bits) | fraction) >> shift) if shift <= fraction_bits else 0
            exponent_wide = 0
        if not level.special and exponent >= (1 << exponent_bits):
            exponent_wide = exponent_mask
        if zero_a or zero_b:
            fraction, exponent_wide = 0, 0
    if not level.special:
        if not format_.finite_only and exponent_mask in (exponent_a, exponent_b):
            exponent_wide = exponent_mask
        return (
            (sign << format_.sign_bit)
            | ((exponent_wide & exponent_mask) << fraction_bits)
            | fraction
        )
    return _apply_specials_scalar(
        format_,
        None,
        sign,
        fraction,
        exponent_wide,
        lambda special_a, special_b: (special_a and zero_b) or (special_b and zero_a),
        a,
        b,
    )


# Independent exact-rational reference -------------------------------------


def exact_decode(value, format_, daz=False):
    """Return ('nan',), ('inf', sign) or ('num', sign, Fraction magnitude)."""
    sign, exponent, fraction = _fields(value, format_)
    if format_ is E4M3 and exponent == 15 and fraction == 7:
        return ("nan",)
    if format_ is E5M2 and exponent == 31:
        return ("nan",) if fraction else ("inf", sign)
    if exponent == 0:
        magnitude = Fraction(fraction, 1 << format_.fraction_bits) * Fraction(2) ** (1 - format_.bias)
        if daz:
            magnitude = Fraction(0)
    else:
        magnitude = (1 + Fraction(fraction, 1 << format_.fraction_bits)) * Fraction(2) ** (exponent - format_.bias)
    return ("num", sign, magnitude)


def _round_half_even(value):
    floor = value.numerator // value.denominator
    remainder = value - floor
    if remainder > Fraction(1, 2) or (remainder == Fraction(1, 2) and floor % 2):
        return floor + 1
    return floor


def exact_encode(sign, magnitude, format_, subnormal="gradual"):
    """Round an exact magnitude to nearest even and apply the overflow policy."""
    fraction_bits = format_.fraction_bits
    if magnitude == 0:
        return sign << format_.sign_bit
    minimum_normal = Fraction(2) ** (1 - format_.bias)
    if subnormal == "gradual" and magnitude < minimum_normal:
        code = _round_half_even(magnitude / (minimum_normal / (1 << fraction_bits)))
    else:
        exponent = magnitude.numerator.bit_length() - magnitude.denominator.bit_length()
        if Fraction(2) ** exponent > magnitude:
            exponent -= 1
        elif Fraction(2) ** (exponent + 1) <= magnitude:
            exponent += 1
        significand = _round_half_even(magnitude / Fraction(2) ** (exponent - fraction_bits))
        rounded = significand * Fraction(2) ** (exponent - fraction_bits)
        if rounded < minimum_normal:
            return sign << format_.sign_bit  # flush (FTZ only)
        code = ((exponent + format_.bias) << fraction_bits) + significand - (1 << fraction_bits)
    limit = 0x7F if format_ is E4M3 else 0x7C
    if code >= limit:
        code = 0x7E if format_ is E4M3 else 0x7C
    return (sign << format_.sign_bit) | code


def exact_add_reference(a, b, format_, subnormal="gradual"):
    daz = subnormal == "ftz"
    x, y = exact_decode(a, format_, daz), exact_decode(b, format_, daz)
    if x[0] == "nan" or y[0] == "nan":
        return CANONICAL_NAN
    if x[0] == "inf" or y[0] == "inf":
        if x[0] == "inf" and y[0] == "inf" and x[1] != y[1]:
            return CANONICAL_NAN
        sign = x[1] if x[0] == "inf" else y[1]
        return (sign << format_.sign_bit) | 0x7C
    value = (-x[2] if x[1] else x[2]) + (-y[2] if y[1] else y[2])
    if value == 0:
        return (x[1] & y[1]) << format_.sign_bit
    return exact_encode(int(value < 0), abs(value), format_, subnormal)


def exact_mul_reference(a, b, format_, subnormal="gradual"):
    daz = subnormal == "ftz"
    x, y = exact_decode(a, format_, daz), exact_decode(b, format_, daz)
    if x[0] == "nan" or y[0] == "nan":
        return CANONICAL_NAN
    sign = x[1] ^ y[1]
    if x[0] == "inf" or y[0] == "inf":
        if (x[0] == "num" and x[2] == 0) or (y[0] == "num" and y[2] == 0):
            return CANONICAL_NAN
        return (sign << format_.sign_bit) | 0x7C
    return exact_encode(sign, x[2] * y[2], format_, subnormal)


@lru_cache(maxsize=None)
def exact_reference_table(format_name, op, subnormal):
    """Exact RNE results for all 65,536 ordered pairs, row-major in (a, b)."""
    format_ = FORMATS[format_name]
    function = exact_add_reference if op == "add" else exact_mul_reference
    size = 1 << format_.total_bits
    return tuple(
        function(a, b, format_, subnormal) for a in range(size) for b in range(size)
    )


def corrected_reference_table(format_name, op, level):
    """Level reference for all ordered pairs, row-major in (a, b)."""
    if level.rne:
        return exact_reference_table(format_name, op, level.subnormal)
    format_ = FORMATS[format_name]
    size = 1 << format_.total_bits
    return tuple(
        corrected_reference(a, b, format_, level, op)
        for a in range(size)
        for b in range(size)
    )


def corrected_reference(a, b, format_, level, op):
    """The scalar reference that the bit-serial builder must match exactly."""
    if level.rne:
        function = exact_add_reference if op == "add" else exact_mul_reference
        return function(a, b, format_, level.subnormal)
    function = (
        corrected_add_truncating_reference
        if op == "add"
        else corrected_mul_truncating_reference
    )
    return function(a, b, format_, level)


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


# The existing builders expressed as a level, for the optimized ADD datapath.
L0 = CorrectionLevel("l0", None, False, False, zero=False)


def corrected_level(level_name, optimized=False):
    level = L0 if level_name == "l0" else LEVELS[level_name]
    return replace(level, optimized=optimized)


def build_corrected(format_name, op, level_name, optimized=False):
    """Build one corrected variant; ``optimized`` selects the optimized ADD datapath."""
    if op not in ("add", "mul"):
        raise ValueError(op)
    if op == "mul" and optimized:
        raise ValueError("the optimized datapath option applies to ADD only")
    if level_name == "l0" and not optimized:
        raise ValueError("use the existing fp8.py builders for level l0")
    format_ = FORMATS[format_name]
    level = corrected_level(level_name, optimized)
    factory = _build_corrected_add if op == "add" else _build_corrected_mul
    return factory(format_, level)


def _factory(format_name, op, level_name, optimized):
    def build():
        return build_corrected(format_name, op, level_name, optimized)

    suffix = "_opt" if optimized else ""
    build.__name__ = (
        f"build_{format_name}_{op}_{level_name.replace('-', '_')}{suffix}"
    )
    return build


CORRECTED_FP8_BUILDERS = {}
CORRECTED_FP8_PROFILES = {}
for _format in ("e5m2", "e4m3"):
    for _op in ("add", "mul"):
        _variants = [(_level, False) for _level in LEVELS]
        if _op == "add":
            _variants += [(_level, True) for _level in ["l0", *LEVELS]]
        for _level, _optimized in _variants:
            _name = f"fp8-{_format}-{_op}-{_level}" + ("-opt" if _optimized else "")
            CORRECTED_FP8_BUILDERS[_name] = _factory(_format, _op, _level, _optimized)
            _contract = (
                "existing semantics (bit-identical to the existing profile)"
                if _level == "l0"
                else LEVEL_CONTRACTS[_level]
            )
            _datapath = "optimized ADD datapath" if _optimized else "existing datapath structure"
            CORRECTED_FP8_PROFILES[_name] = (
                f"Opt-in corrected OFP8 {_format.upper()} {_op.upper()} level "
                f"{_level} ({_datapath}): {_contract}."
            )


def fp8_variant_builders(level_name, optimized_add=True, formats=("e5m2", "e4m3")):
    """Return {existing FP8 profile name: corrected factory} for opting in.

    Example: ``operation_requirements({**BUILDERS, **fp8_variant_builders(
    "l3-ftz")})`` replaces the four FP8 GEMV operation profiles with the
    selected level while keeping their profile names. MUL has no separate
    optimized datapath, so ``optimized_add`` only affects ADD.
    """
    if level_name not in LEVELS:
        raise ValueError(f"unknown correction level {level_name!r}")
    selected = {}
    for format_name in formats:
        add_name = f"fp8-{format_name}-add-{level_name}" + ("-opt" if optimized_add else "")
        selected[f"fp8-{format_name}-add"] = CORRECTED_FP8_BUILDERS[add_name]
        selected[f"fp8-{format_name}-mul"] = CORRECTED_FP8_BUILDERS[
            f"fp8-{format_name}-mul-{level_name}"
        ]
    return selected
