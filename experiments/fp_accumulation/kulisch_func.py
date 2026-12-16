"""Bit-level model of the proposed slice-local CSA (one lane), vs exact sum."""
import random, sys
import _paths  # noqa: F401  (sets sys.path)
from pud_operation_generator.fp8 import E4M3 as F

WM, KMAX, G = F.fraction_bits, 15, 8
W = KMAX + WM + 1 + G

def value_int(byte):  # exact value in units of 2^(1-bias-wM)
    s, e, m = byte >> 7, (byte >> WM) & 15, byte & 7
    sig = m | ((e > 0) << WM)
    v = sig << (max(e, 1) - 1)
    return -v if s else v

def run(ops, sign_extend):
    S, C = [0]*W, [0]*W
    for byte in ops:
        s, e, m = byte >> 7, (byte >> WM) & 15, byte & 7
        for k in range(KMAX + 1):          # controller loop over all k
            mk = int(e == k)
            sig = [(m >> i) & 1 for i in range(WM)] + [int(k > 0)]
            sact = s & mk
            x = [(b & mk) ^ sact for b in sig]
            off = max(k, 1) - 1
            hi = W if sign_extend else off + WM + 1
            x += [sact] * (hi - off - len(x))
            nS, nC = S[:], C[:]
            for j, xj in enumerate(x):
                p = off + j
                nS[p] = S[p] ^ C[p] ^ xj
                if p + 1 < W:
                    nC[p + 1] = (S[p] + C[p] + xj) >= 2
            nC[off] = sact                  # +1 of two's complement in freed carry LSB
            S, C = nS, nC
    tot = sum(b << i for i, b in enumerate(S)) + sum(b << i for i, b in enumerate(C))
    tot &= (1 << W) - 1
    return tot - (1 << W) if tot >> (W - 1) else tot

random.seed(1)
normals = [b for b in range(256) if F.is_normal(b & 0x7f)]
for label, se in (("as proposed (slice only)", False), ("sign-extended to W-1", True)):
    bad = 0
    for _ in range(300):
        ops = random.choices(normals, k=16)
        bad += run(ops, se) != sum(map(value_int, ops))
    pos = 0
    for _ in range(300):
        ops = random.choices([b for b in normals if b < 128], k=16)
        pos += run(ops, se) != sum(map(value_int, ops))
    print(f"{label:28}: mixed-sign wrong {bad}/300, positive-only wrong {pos}/300")
