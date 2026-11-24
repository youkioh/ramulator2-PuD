"""Correctness check of every benchmarked kernel against a NumPy reference (R5).

    build/hk512 --cpus 0-31 --check /tmp/hkcheck512
    ramulator2-venv/bin/python experiments/host_kernels/check.py /tmp/hkcheck512

References use the repository's host functions (tools/pud_du_generator/replay.py:
decode_table, host_fold, host_softmax, encode_run_format). Criteria (fixed):
- INT8 partial-sum folds and INT8 dot products: bit-exact.
- FP8 folds / dot products (reassociated SIMD sums): |out - ref64| <=
  1e-5 * sum|terms| + 1e-30 element-wise (FP32 rounding of a reassociated sum),
  NaN positions identical; the fraction bit-equal to the ascending-order FP32
  fold (W §8 functional-replay order) is reported.
- Softmax / fused phase: output code equal to encode_run_format(host_softmax(x))
  for >= 99.9% of elements and never more than one grid step away (the
  polynomial exp and FMA scaling differ from numpy in the last bits).
- Transposition: bit-exact.
Exit code 1 if any criterion fails.
"""
import os
import sys

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
from tools.pud_du_generator.replay import (_fp8_grid, decode_table, encode_run_format,  # noqa: E402
                                           host_fold, host_softmax)

FMT = {"e4m3": "fp8-e4m3", "e5m2": "fp8-e5m2", "int8": "int8"}
L, D = 2048, 128


def load(d, name, ext, dtype):
    return np.fromfile(os.path.join(d, f"{name}.{ext}.bin"), dtype=dtype)


def grid_index(codes, fmt):
    if fmt == "int8":
        return codes.astype(np.int64)
    _, cs = _fp8_grid(fmt)
    pos = np.full(256, -1, dtype=np.int64)
    pos[cs] = np.arange(len(cs))
    return pos[codes]


def fold_check(out, ps, fmt, exact):
    dec = decode_table(fmt)[ps].astype(np.float64)
    ref64 = dec.sum(axis=-2)  # sum over the chunk axis
    asc = host_fold(np.moveaxis(ps, -2, -1), fmt)  # ascending FP32 order
    nan_ref = np.isnan(ref64)
    if exact:
        ok = np.array_equal(out, asc.astype(np.float32))
        return ok, f"bit-exact={ok}"
    tol = 1e-5 * np.abs(np.nan_to_num(dec, posinf=0, neginf=0)).sum(axis=-2) + 1e-30
    with np.errstate(invalid="ignore"):
        err = np.abs(out.astype(np.float64) - ref64)
    finite = ~nan_ref & np.isfinite(ref64)
    inf = ~nan_ref & ~finite
    ok = bool(np.array_equal(np.isnan(out), nan_ref) and np.all(err[finite] <= tol[finite])
              and np.array_equal(out[inf], ref64[inf].astype(np.float32)))
    eq = float(np.mean((out == asc) | (np.isnan(out) & np.isnan(asc))))
    worst = f"{np.max(err[finite] / tol[finite]):.3g}" if finite.any() else "n/a"
    return ok, (f"max_err/tol={worst} finite={finite.mean():.3f} nan={nan_ref.mean():.3f} "
                f"bit-equal-to-ascending={eq:.4f}")


def softmax_check(out_codes, scores, fmt):
    ref, _ = encode_run_format(host_softmax(scores), fmt)
    a, b = grid_index(out_codes, fmt), grid_index(ref, fmt)
    diff = np.abs(a - b)
    frac = float(np.mean(diff == 0))
    ok = bool(diff.max() <= 1 and frac >= 0.999 and (a >= 0).all())
    return ok, f"equal={frac:.5f} max_step={diff.max()}"


def main(d):
    failures = 0
    for line in open(os.path.join(d, "manifest.txt")):
        name, kn, f, shape, dd, u, G, n = line.split()
        dd, u, G, n = int(dd), int(u), int(G), int(n)
        fmt = FMT[f]
        exact = f == "int8"
        if kn in ("acc_score", "acc_context"):
            ps = load(d, name, "in", np.uint8)
            out = load(d, name, "out", np.float32)
            if kn == "acc_score":
                ps = ps.reshape(n, G, L // u, D // dd, u)
            else:
                ps = ps.reshape(n, G, D // u, L // dd, u)
            ok, msg = fold_check(out.reshape(ps.shape[:3] + (u,)), ps, fmt, exact)
        elif kn == "softmax":
            x = load(d, name, "in", np.float32).reshape(n, G, L)
            ok, msg = softmax_check(load(d, name, "out", np.uint8).reshape(n, G, L), x, fmt)
        elif kn == "phase_softmax":
            ps = load(d, name, "in", np.uint8).reshape(n, G, L // u, D // dd, u)
            scores = decode_table(fmt)[ps].astype(np.float64).sum(axis=-2).reshape(n, G, L).astype(np.float32)
            ok, msg = softmax_check(load(d, name, "out", np.uint8).reshape(n, G, L), scores, fmt)
        elif kn in ("base_score", "naive_score"):
            K = decode_table(fmt)[load(d, name, "in", np.uint8).reshape(n, L, D)].astype(np.float64)
            Q = decode_table(fmt)[load(d, name, "aux", np.uint8).reshape(n, G, D)].astype(np.float64)
            ref = np.einsum("ngi,nli->ngl", Q, K)
            out = load(d, name, "out", np.float32).reshape(n, G, L).astype(np.float64)
            if exact:
                ok = bool(np.array_equal(out, ref))
                msg = f"bit-exact={ok}"
            else:
                tol = 1e-5 * np.einsum("ngi,nli->ngl", np.abs(Q), np.abs(K)) + 1e-30
                ok = bool(np.all(np.abs(out - ref) <= tol))
                msg = f"max_err/tol={np.max(np.abs(out - ref) / tol):.3g}"
        elif kn in ("base_context", "naive_context"):
            V = decode_table(fmt)[load(d, name, "in", np.uint8).reshape(n, L, D)].astype(np.float64)
            Sb = load(d, name, "aux", np.uint8).reshape(n, G, L)
            S = (Sb.astype(np.float64) if exact else decode_table(fmt)[Sb].astype(np.float64))
            sc = load(d, name, "scale", np.float32).reshape(n, G).astype(np.float64) if exact else np.ones((n, G))
            acc = np.einsum("ngl,nlc->ngc", S, V)
            out = load(d, name, "out", np.float32).reshape(n, G, D).astype(np.float64)
            if exact:
                ref = (acc.astype(np.float32) * sc.astype(np.float32)[..., None]).astype(np.float64)
                ok = bool(np.array_equal(out, ref))
                msg = f"bit-exact(acc*scale)={ok}"
            else:
                tol = 1e-5 * np.einsum("ngl,nlc->ngc", np.abs(S), np.abs(V)) + 1e-30
                ok = bool(np.all(np.abs(out - acc) <= tol))
                msg = f"max_err/tol={np.max(np.abs(out - acc) / tol):.3g}"
        elif kn == "transpose_v2h":
            planes = load(d, name, "in", np.uint8).reshape(-1, 8, 64)
            bits = np.unpackbits(planes, axis=-1, bitorder="little").astype(np.uint16)  # [g, 8, 512]
            ref = (bits << np.arange(8, dtype=np.uint16)[None, :, None]).sum(axis=1).astype(np.uint8)
            out = load(d, name, "out", np.uint8).reshape(-1, 512)
            ok = bool(np.array_equal(out, ref))
            msg = f"bit-exact={ok}"
        else:
            raise ValueError(kn)
        failures += not ok
        print(f"{'PASS' if ok else 'FAIL'} {name:48s} {msg}")
    print(f"{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
