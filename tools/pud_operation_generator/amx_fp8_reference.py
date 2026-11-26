"""Scalar transcription of the Intel AMX-FP8 dot-product pseudocode.

Source: Intel Architecture Instruction Set Extensions Programming Reference,
319433-062: helpers ``convert_bf8_to_int64`` / ``convert_hf8_to_int64`` /
``convert_int128_to_fp32`` (pp. 3-7..3-9) and the ``TDPBF8PS`` / ``TDPBHF8PS``
/ ``TDPHBF8PS`` / ``TDPHF8PS`` Operation (pp. 3-23..3-25). BF8 is E5M2 and
HF8 is E4M3.

Only the finite integer path is transcribed. The instruction's NaN/Inf
rules are given as prose in the reference and are not modeled; the sign of a
zero sum is unspecified there and is returned as +0.
"""

import struct

BF8, HF8 = "bf8", "hf8"
_LAYOUT = {BF8: (0x7C, 2, 0x03, 0x4), HF8: (0x78, 3, 0x07, 0x8)}
_FACTOR = {(BF8, BF8): 32, (HF8, HF8): 18, (BF8, HF8): 25, (HF8, BF8): 25}


def convert_fp8_to_int64(byte, type_):
    """``value is 2^16*in`` (BF8) or ``2^9*in`` (HF8)."""
    exponent_mask, shift, fraction_mask, hidden = _LAYOUT[type_]
    exp = (byte & exponent_mask) >> shift
    frac = byte & fraction_mask
    mant = frac if exp == 0 else frac | hidden
    e_count = 0 if exp == 0 else exp - 1
    magnitude = mant << e_count
    return -magnitude if byte & 0x80 else magnitude


def dot_int128(left, right, type1, type2):
    """``temp1.int128 += s1 * s2`` over all products of one destination element."""
    return sum(convert_fp8_to_int64(a, type1) * convert_fp8_to_int64(b, type2)
               for a, b in zip(left, right))


def convert_int128_to_fp32(value, type1, type2):
    """Normalize to the J bit at bit 126, round to nearest even at L=103/G=102."""
    if value == 0:
        return 0
    sign = int(value < 0)
    magnitude = abs(value)
    jbit_position = 126
    while not (magnitude >> 126) & 1:
        jbit_position -= 1
        magnitude <<= 1
    l_bit = (magnitude >> 103) & 1
    g_bit = (magnitude >> 102) & 1
    sticky = int(magnitude & ((1 << 102) - 1) != 0)
    rnd_add1 = g_bit & (l_bit | sticky)
    rnd_mantissa = (magnitude >> 103) + rnd_add1
    ovf = rnd_mantissa >> 24
    exp = 127 + jbit_position - _FACTOR[type1, type2] + ovf
    frac = rnd_mantissa & 0x7FFFFF
    return sign << 31 | exp << 23 | frac


def as_float(bits):
    return struct.unpack("<f", struct.pack("<I", bits))[0]
