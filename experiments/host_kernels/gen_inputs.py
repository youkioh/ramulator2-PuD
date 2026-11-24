"""Input value distributions for the host-kernel benchmark (review R5).

Writes ``inputs/hist_<fmt>_<kind>.txt`` with 256 integer weights (one per
byte code) drawn from the repository's own functional-replay reference
(``tools/pud_du_generator/replay.py``): the PuD MUL/ADD scalar tables of the
run format applied to ``random_tensors``-style operands, exactly as
``reference_step`` does, for Score and Context partial sums at d in {1,4,8},
the operand bytes (Q/K/V), and the S bytes produced by the host softmax +
run-format encoding. The C benchmark samples bytes from these histograms and
mixes in 1% of uniformly drawn non-NaN encodings so the saturation range
(E4M3 +-448, E5M2 +-57344) is exercised. Decode is branch-free, so the timing
does not depend on the distribution; the histograms make the inputs
realistic, not the time.

Run from the repository root:
    ramulator2-venv/bin/python experiments/host_kernels/gen_inputs.py
"""
import os
import sys

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from tools.pud_du_generator.replay import (FP8, _serial, encode_run_format,  # noqa: E402
                                           host_fold, host_softmax, scalar_tables)

D_HEAD = 128
OUT = os.path.join(os.path.dirname(__file__), "inputs")


def draw(rng, fmt, shape):
    """Operand bytes as ``replay.random_tensors``."""
    if fmt == "int8":
        return rng.integers(0, 256, size=shape, dtype=np.uint8)
    f = FP8[fmt]
    e = rng.integers(f.bias - 2, f.bias + 2, size=shape)
    m = rng.integers(0, 1 << f.fraction_bits, size=shape)
    s = rng.integers(0, 2, size=shape)
    return ((s << f.sign_bit) | (e << f.fraction_bits) | m).astype(np.uint8)


def main():
    os.makedirs(OUT, exist_ok=True)
    rng = np.random.default_rng(20261124)
    n, G, L = 4, 2, 256
    for fmt in ("fp8-e4m3", "fp8-e5m2", "int8"):
        mul_t, add_t = scalar_tables(fmt, "l0")
        Q = draw(rng, fmt, (n, G, D_HEAD))
        K = draw(rng, fmt, (n, L, D_HEAD))
        V = draw(rng, fmt, (n, L, D_HEAD))
        hists = {"operand": np.bincount(np.concatenate([Q.ravel(), K.ravel(), V.ravel()]), minlength=256)}
        score_ps_all, ctx_ps_all, s_all = [], [], []
        for d in (1, 4, 8):
            q = Q.reshape(n, G, 1, D_HEAD // d, d)
            k = K.reshape(n, 1, L, D_HEAD // d, d)
            q, k = np.broadcast_arrays(q, k)
            sps = _serial(mul_t, add_t, q, k)
            score_ps_all.append(sps.ravel())
            scores = host_fold(sps, fmt)
            S, _ = encode_run_format(host_softmax(scores), fmt)
            s_all.append(S.ravel())
            s = S.reshape(n, G, 1, L // d, d)
            v = V.reshape(n, 1, L // d, d, D_HEAD).transpose(0, 1, 4, 2, 3)
            s, v = np.broadcast_arrays(s, v)
            ctx_ps_all.append(_serial(mul_t, add_t, s, v).ravel())
        hists["score_ps"] = np.bincount(np.concatenate(score_ps_all), minlength=256)
        hists["context_ps"] = np.bincount(np.concatenate(ctx_ps_all), minlength=256)
        hists["s"] = np.bincount(np.concatenate(s_all), minlength=256)
        tag = fmt.replace("fp8-", "")
        for kind, h in hists.items():
            path = os.path.join(OUT, f"hist_{tag}_{kind}.txt")
            np.savetxt(path, h.astype(np.int64), fmt="%d")
            nz = np.flatnonzero(h)
            print(f"{tag:5s} {kind:10s} codes={len(nz):3d} total={h.sum()}")


if __name__ == "__main__":
    main()
