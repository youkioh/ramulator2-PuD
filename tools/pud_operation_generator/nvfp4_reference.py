"""Exact scalar reference of the NVFP4 dot product of NVIDIA Blackwell Tensor Cores.

Source of the arithmetic: MMA-Sim (arXiv 2511.10909 v3), section IV-A.3(d),
Algorithm 9 "GST-FDPA", with the Blackwell MXFP4/NVFP4 -> FP32 parameters of
Table III: group size ``G = 16``, ``L_max = 64``, ``F = 35`` fractional bits,
final rounding ``RZ_FP32``. NVFP4 has one scale per 16 elements
(``K_block = G = 16``). Details the paper leaves to the code are taken from
MMA-Sim's ``gst_fdpa`` / ``truncated_fused_sum`` / ``ldexp_and_normalize`` /
``frexp_and_normalize`` (``fdpa.py``, code HEAD b953d74) and ``helper.py``;
that code is used only as a specification, not imported.

Step 1 (per group ``g`` of 16 pairs)
    ``p_g = sum_k a_k * b_k`` exactly. E2M1 decode (OCP MX v1.0, section 5.3,
    Table 5): values 0, 0.5, 1, 1.5, 2, 3, 4, 6 with a sign; exponent field 0
    is subnormal; no Inf/NaN. Integer form as in the ACE v2
    ``fp4_e2m1_to_fixpoint`` pseudocode: ``mag = mant if exp == 0 else
    (2 + mant) << (exp - 1)`` is the value times 2, so a product is an integer
    in units of 2**-2 and ``|p_g| <= 576`` (2,304 units).
    ``s_g = p_g * SignedSig(alpha_g) * SignedSig(beta_g)``,
    ``e_g = Exp(alpha_g) + Exp(beta_g)``. UE4M3 scale (the E4M3 byte with the
    sign cleared, ``truncate_e4m3_to_ue4m3``): bias 7; normal ``1.mmm`` with
    ``Exp = E - 7``; subnormal (E = 0) ``0.mmm`` with ``Exp = -6`` (not
    renormalized, ``frexp_and_normalize`` with ``e_subnormal = -6``); 0x7F is
    NaN. ``s_g`` is an integer in units of 2**-8.
    Zero rule (code only, ``gst_fdpa``): a group whose 16 products are all
    zero, or whose scale product is zero, gets ``e_zero = -139``; a group whose
    products cancel to zero keeps its scale exponent.
Step 2 (truncated fused sum of ``L/G + 1`` terms, ``truncated_fused_sum``)
    ``c`` is the last term: ``SignedSig(c)`` in [1, 2) (subnormal: < 1) and
    ``Exp(c)`` (subnormal: -126); a zero ``c`` gets ``e_zero``.
    ``e_max = max e``; each term ``s * 2**(e - e_max)`` is truncated toward zero
    to ``F`` fractional bits (``torch.trunc``, i.e. RZ on the magnitude) before
    the exact sum ``S``.
Step 3 (``ldexp_and_normalize`` with ``rho = "RZ-FP32"``)
    ``d = RZ_FP32(S * 2**e_max)``; a -0 result becomes +0 (``+ 0.0``). A result
    of 2**128 or more is Inf in the code (float conversion after truncation).

Only finite inputs are modeled: NaN scales and Inf/NaN ``c`` are rejected.
"""

from fractions import Fraction
import struct

G = 16
F = 35
E_ZERO = -139


def e2m1_fixed(nibble):
    """Signed E2M1 value times 2 (``fp4_e2m1_to_fixpoint``)."""
    exp, mant = (nibble >> 1) & 3, nibble & 1
    magnitude = mant if exp == 0 else (2 + mant) << (exp - 1)
    return -magnitude if nibble & 8 else magnitude


def ue4m3(byte):
    """``(significand in units of 2**-3, Exp)`` of a UE4M3 scale byte (7 bits)."""
    byte &= 0x7F
    if byte == 0x7F:
        raise ValueError("NaN scale")
    exponent, mantissa = byte >> 3, byte & 7
    if exponent == 0:
        return mantissa, -6
    return 8 | mantissa, exponent - 7


def fp32_fields(bits):
    """``(sign, significand in units of 2**-23, Exp)``; subnormal: Exp = -126."""
    sign, exponent, fraction = bits >> 31, (bits >> 23) & 0xFF, bits & 0x7FFFFF
    if exponent == 0xFF:
        raise ValueError("Inf/NaN c")
    if exponent == 0:
        return sign, fraction, -126
    return sign, fraction | 1 << 23, exponent - 127


def block_dot(a, b):
    """Step 1: exact ``p_g`` in units of 2**-2."""
    return sum(e2m1_fixed(x) * e2m1_fixed(y) for x, y in zip(a, b))


def scaled_block(a, b, alpha, beta):
    """Step 1 with the scales: ``(s_g in units of 2**-8, e_g, zero-flagged)``."""
    sig_a, exp_a = ue4m3(alpha)
    sig_b, exp_b = ue4m3(beta)
    all_zero = all(e2m1_fixed(x) * e2m1_fixed(y) == 0 for x, y in zip(a, b))
    zero = all_zero or sig_a * sig_b == 0
    return block_dot(a, b) * sig_a * sig_b, (E_ZERO if zero else exp_a + exp_b), zero


def terms(a, b, alpha, beta, c):
    """Exact ``(s, e)`` terms of Step 2: one per group, then ``c``."""
    out = []
    for g in range(len(a) // G):
        part = slice(g * G, (g + 1) * G)
        s, e, _ = scaled_block(a[part], b[part], alpha[g], beta[g])
        out.append((Fraction(s, 1 << 8), e))
    sign, sig, exp = fp32_fields(c)
    out.append((Fraction(-sig if sign else sig, 1 << 23), E_ZERO if sig == 0 else exp))
    return out


def fused_sum(term_list):
    """Step 2: ``(S as an integer in units of 2**-F, e_max)``."""
    e_max = max(e for _, e in term_list)
    total = 0
    for s, e in term_list:
        scaled = s * Fraction(2) ** (e - e_max + F)
        total += int(scaled)                      # int() truncates toward zero
    return total, e_max


def rz_fp32(value, *, nearest_even=False):
    """Step 3: round toward zero to binary32 bits; -0 -> +0; overflow -> Inf.

    ``nearest_even`` rounds to nearest even instead (for contrast only).
    """
    if value == 0:
        return 0
    sign = int(value < 0)
    magnitude = abs(value)
    exponent = magnitude.numerator.bit_length() - magnitude.denominator.bit_length()
    if Fraction(2) ** exponent > magnitude:
        exponent -= 1
    quantum = Fraction(2) ** (max(exponent, -126) - 23)
    units = int(magnitude / quantum)              # truncation of the magnitude
    if nearest_even:
        rest = magnitude / quantum - units
        units += rest > Fraction(1, 2) or (rest == Fraction(1, 2) and units & 1)
    if units >> 24:                               # rounding carried into the next binade
        units, exponent = units >> 1, exponent + 1
    if exponent > 127:
        return sign << 31 | 0x7F800000
    if units < 1 << 23:
        return sign << 31 | units
    return sign << 31 | (max(exponent, -126) + 127) << 23 | (units - (1 << 23))


def gst_fdpa(a, b, alpha, beta, c):
    """NVFP4 ``d = a . b * scales + c`` (Algorithm 9) for one chunk of ``L <= 64``.

    ``a``, ``b``: E2M1 nibbles; ``alpha``, ``beta``: one UE4M3 byte per group
    of 16; ``c``: binary32 bits. Returns binary32 bits.
    """
    if len(a) != len(b) or len(a) % G or len(a) // G != len(alpha) or len(alpha) != len(beta):
        raise ValueError("one scale pair per 16 element pairs required")
    total, e_max = fused_sum(terms(a, b, alpha, beta, c))
    return rz_fp32(Fraction(total) * Fraction(2) ** (e_max - F))


def exact_rne_fp32(a, b, alpha, beta, c):
    """Exact sum rounded to nearest even (for contrast only; not Blackwell's rule)."""
    return rz_fp32(sum(s * Fraction(2) ** e for s, e in terms(a, b, alpha, beta, c)), nearest_even=True)


def as_float(bits):
    return struct.unpack("<f", struct.pack("<I", bits))[0]


def worked_example(alpha0=0x22, a16=0x1):
    """NVFP4, L = 32: 1.5*1 - 0.5*1 in group 0, 0.5*0.5 in group 1, c = 65536."""
    a, b = [0] * 32, [0] * 32
    a[0], b[0], a[1], b[1], a[16], b[16] = 0x3, 0x2, 0x9, 0x2, a16, 0x1
    return a, b, [alpha0, 0x01], [0x20, 0x01], 0x47800000
