"""Opt-in fused dot-product mode of the d/u generator (dot = "fused")."""
import numpy as np
import pytest

from tools.pud_du_generator import DuLayout, DuWorkload, LayoutError
from tools.pud_du_generator import capacity as C
from tools.pud_du_generator import e2e
from tools.pud_du_generator.layout import fused_dot_requirements, fused_program_name
from tools.pud_du_generator.replay import (
    host_fold_fused, random_tensors, reference_step, replay_step,
)
from tools.pud_du_generator.simulate import run, workload_for
from tools.pud_du_generator.trace import build_manifest, iter_trace

KEYS = ("score_ps", "scores", "S", "S_scale", "context_ps", "context")
# (C, T_dot) of the fused d = 4 operation (measured from the default-layout lowering).
CT4 = {"int8": (2, 11), "fp8-e4m3": (2, 52)}


def _equal(a, b):
    return all(np.array_equal(a[k], b[k], equal_nan=True) for k in KEYS)


def _fused(fmt, **kw):
    kw = {"L": 2048, "G": 1, "n_inst": 1, **kw}
    return DuLayout(fmt, dot="fused", **kw)


# ---- layout ------------------------------------------------------------------
@pytest.mark.parametrize("fmt", ["int8", "fp8-e4m3"])
@pytest.mark.parametrize("du", [(4, 4), (4, 2), (2, 4), (8, 4)])
def test_row_budget_formula_and_regions(fmt, du):
    d, u = du
    lay = _fused(fmt, d_s=d, u_s=u)
    c, t = len(lay.arith["constants"]), fused_dot_requirements(fmt, d)["temporaries"]
    if d == 4:
        assert (c, t) == CT4[fmt]
    rows = c + t + 2 * (8 * d * (1 + u) + 32 * u)
    assert lay.row_budget["rows"] == lay.rows_used == rows
    assert lay.row_budget["temporaries"] == t and lay.row_budget["constants"] == c
    assert lay.row_budget["dot"] == "fused" and lay.row_budget["partial_sum_bits"] == 32
    assert lay.row_budget["slots"] == 2 * (d + d * u + u)
    order = ["score_input", "score_vector", "score_ps", "context_input", "context_vector", "context_ps"]
    assert list(lay.regions) == order                     # no P / X scratch
    firsts = [lay.regions[r][0] for r in order]
    assert firsts[0] == c + t and firsts == sorted(firsts)
    assert lay.slot_row("score_ps", 1) - lay.slot_row("score_ps", 0) == 32
    assert lay.slot_row("score_vector", 1) - lay.slot_row("score_vector", 0) == 8
    assert lay.slot_row("context_ps", u - 1) + 32 == rows
    assert lay.regions["context_input"][0] == lay.slot_row("score_ps", u - 1) + 32
    with pytest.raises(KeyError):
        lay.scratch_row("score", "P")


@pytest.mark.parametrize("fmt", ["int8", "fp8-e4m3"])
def test_split_row_budget_per_kind(fmt):
    c, t = CT4[fmt]
    lay = _fused(fmt, d_s=4, u_s=8, rows_per_subarray=1024, split=True)
    per_kind = c + t + 8 * 4 * 9 + 32 * 8
    assert lay.row_budget["kind_rows"] == dict(score=per_kind, context=per_kind)
    assert set(lay.regions) == {f"{k}_{r}" for k in ("score", "context") for r in ("input", "vector", "ps")}


@pytest.mark.parametrize("fmt", ["int8", "fp8-e4m3"])
def test_default_du_too_large_smaller_accepted(fmt):
    # The (4, 8) point of the existing tests fits mul-add but not fused in one 1,024-row subarray.
    DuLayout(fmt, L=2048, G=4, n_inst=16, d_s=4, u_s=8)
    with pytest.raises(LayoutError, match="row budget"):
        DuLayout(fmt, L=2048, G=4, n_inst=16, d_s=4, u_s=8, dot="fused")
    with pytest.raises(LayoutError, match="row budget"):
        _fused(fmt, d_s=4, u_s=4, rows_per_subarray=512)
    assert _fused(fmt, d_s=4, u_s=4).rows_used <= 1024
    assert _fused(fmt, d_s=4, u_s=2, rows_per_subarray=512).rows_used <= 512


@pytest.mark.parametrize("kwargs, match", [
    (dict(fmt="fp8-e4m3", arith_variant="l3-ftz"), "corrected-FP8"),
    (dict(fmt="fp8-e5m2", arith_variant="l4-gradual", optimized_add=False), "corrected-FP8"),
    (dict(fmt="mxint8"), "format"),
    (dict(fmt="int8", dot="mac"), "dot must be"),
])
def test_rejections(kwargs, match):
    fmt = kwargs.pop("fmt")
    kwargs = {"dot": "fused", **kwargs}
    with pytest.raises(LayoutError, match=match):
        DuLayout(fmt, L=16, G=1, n_inst=1, d_s=2, u_s=2, **kwargs)


def test_transfer_bytes_four_per_partial_sum():
    kw = dict(L=32, G=2, n_inst=3, d_s=4, u_s=2)
    fused, mul_add = DuLayout("int8", dot="fused", **kw), DuLayout("int8", **kw)
    n = fused.columns_per_instance
    tf, tm = fused.transfer_bytes(), mul_add.transfer_bytes()
    assert tf["per_query"]["score_ps"] == 3 * 2 * n * 4 == 4 * tm["per_query"]["score_ps"]
    assert tf["per_query"]["context_ps"] == 3 * 2 * n * 4
    assert tf["context_ps_rd"] == 2 * tf["per_query"]["context_ps"]
    for op in ("k_append", "v_append", "score_input", "context_input"):
        assert tf["per_query"][op] == tm["per_query"][op]
    group = fused.transfer_groups("score_ps")[0]
    assert len(group.local_rows) == 2 * 32
    assert group.local_rows[:32] == tuple(range(fused.slot_row("score_ps", 0), fused.slot_row("score_ps", 0) + 32))


# ---- program -----------------------------------------------------------------
@pytest.mark.parametrize("fmt", ["int8", "fp8-e4m3"])
def test_program_structure(fmt):
    lay = DuLayout(fmt, L=32, G=2, n_inst=2, d_s=2, u_s=4, d_c=4, u_c=2, dot="fused")
    w = DuWorkload(lay)
    temps = set(lay.temporary_rows)
    consts = set(lay.constant_rows.values())
    for kind, (d, u) in (("score", (2, 4)), ("context", (4, 2))):
        program = w.programs[kind]
        assert program.operation_counts() == {"DOT": u}
        name = fused_program_name(fmt, d)
        req = fused_dot_requirements(fmt, d)
        inputs = {lay.slot_row(f"{kind}_input", i) + b for i in range(d) for b in range(8)}
        for o in program.operations:
            assert o.program == name and o.end - o.first == req["primitive_count"]
            vectors = {lay.slot_row(f"{kind}_vector", o.slot * d + i) + b for i in range(d) for b in range(8)}
            ps = set(range(lay.slot_row(f"{kind}_ps", o.slot), lay.slot_row(f"{kind}_ps", o.slot) + 32))
            assert o.dst == min(ps)
            for group in (inputs, vectors, ps, temps, consts):
                assert all(0 <= r < lay.rows_used for r in group)
            assert len(inputs | vectors | ps | temps | consts) == \
                len(inputs) + len(vectors) + len(ps) + len(temps) + len(consts)
            used = {r for _, rows in program.primitives[o.first:o.end] for r in rows}
            assert used <= inputs | vectors | ps | temps | consts
            assert used & ps == ps                         # every result row is written
        assert len(program.primitives) == u * req["primitive_count"]
    assert len(lay.temporary_rows) == max(fused_dot_requirements(fmt, d)["temporaries"] for d in (2, 4))
    s = w.summary()
    assert s["dot"] == "fused" and s["arithmetic"]["dot"] == "fused"
    assert s["programs"]["score"]["operations_per_query_per_row_set"] == {"DOT": 4}


# ---- functional replay -------------------------------------------------------
def _extreme_tensors(lay, seed):
    """Uniform random bytes (every encoding, incl. FP8 subnormal / NaN / Inf bytes) plus extremes."""
    rng = np.random.default_rng(seed)
    t = {name: rng.integers(0, 256, size=(lay.n_inst, rows, 128), dtype=np.uint8)
         for name, rows in (("Q", lay.G), ("K", lay.L), ("V", lay.L))}
    extremes = [0x7F, 0x80, 0xFF, 0x00, 0x01, 0x81] if lay.fmt == "int8" else \
        [0x7F, 0xFF, 0x7E, 0xFE, 0x01, 0x80, 0x00, 0x7C, 0x78]
    for name in ("Q", "K", "V"):
        t[name][0, 0, :len(extremes)] = extremes
        t[name][-1, -1, :] = extremes[0]                   # one all-maximum row
    t["Q"][0, 0, :] = extremes[0]
    t["K"][0, 1, :] = extremes[0]
    return t


@pytest.mark.parametrize("fmt, du", [("int8", (4, 2)), ("fp8-e4m3", (4, 2)), ("fp8-e5m2", (2, 2)),
                                     ("int8", (1, 2))])
def test_replay_bit_exact(fmt, du):
    lay = DuLayout(fmt, L=16, G=2, n_inst=2, d_s=du[0], u_s=du[1], dot="fused")
    for tensors in (random_tensors(lay, seed=5), _extreme_tensors(lay, seed=6)):
        out, ref = replay_step(lay, DuWorkload(lay), tensors), reference_step(lay, tensors)
        assert out["score_ps"].dtype == np.uint32 and out["score_ps"].shape == (2, 2, 16, 128 // du[0])
        assert _equal(out, ref)
        assert np.isfinite(out["scores"]).all()


def test_replay_mixed_du_k2():
    lay = DuLayout("fp8-e4m3", L=32, G=1, n_inst=2, d_s=2, u_s=4, d_c=4, u_c=2, k=2, dot="fused")
    tensors = _extreme_tensors(lay, seed=7)
    assert _equal(replay_step(lay, DuWorkload(lay), tensors), reference_step(lay, tensors))


def test_int8_partial_sums_are_exact_dot_products():
    lay = DuLayout("int8", L=16, G=2, n_inst=2, d_s=4, u_s=2, dot="fused")
    tensors = _extreme_tensors(lay, seed=8)
    out = replay_step(lay, DuWorkload(lay), tensors)
    q = tensors["Q"].astype(np.int8).astype(np.int64)
    k = tensors["K"].astype(np.int8).astype(np.int64)
    exact = (q[:, :, None, :] * k[:, None, :, :]).reshape(2, 2, 16, 32, 4).sum(-1)
    assert np.array_equal(out["score_ps"].view(np.int32), exact)
    assert np.array_equal(out["scores"], exact.sum(-1).astype(np.float32))


def test_host_fold_fused():
    ints = np.array([[2**31 - 1, -(2**31), 5, -7]], dtype=np.int64)
    folded = host_fold_fused((ints & 0xFFFFFFFF).astype(np.uint32), "int8")
    assert folded.tolist() == [np.float32(int(ints.sum()))]
    values = np.array([[1e8, 1.0, -1e8, 3.0]], dtype=np.float32)
    acc = np.float32(0)
    for v in values[0]:
        acc = np.float32(acc + v)
    assert acc == np.float32(3.0)                          # ascending order: 1.0 is absorbed
    assert host_fold_fused(values.view(np.uint32), "fp8-e4m3").tolist() == [acc]


# ---- capacity and e2e configuration -----------------------------------------
def test_capacity_accounting():
    col = C.column_rows("int8", 2048, (4, 4, 4, 4), dot="fused")
    assert col["rows"] == dict(constants=2, temporaries=11, replicas=64, payload=256, partial_sums=256, scratch=0)
    assert col["rows_used"] == 589 == _fused("int8", d_s=4, u_s=4).rows_used
    assert sum(col["score"].values()) == 2 + 11 + 8 * 4 * 5 + 32 * 4
    rec = C.capacity("llama3.1-8b", "int8", (4, 4), policy="column", rows_per_subarray=1024, dot="fused")
    assert rec["dot"] == "fused" and rec["row_budget_ok"] and rec["instance_layers_per_dimm_max"] == 256 * 16
    assert "dot" not in C.capacity("llama3.1-8b", "int8", (4, 4), policy="column", rows_per_subarray=1024)


def test_e2e_config():
    base = e2e.make_config("llama3.1-8b", "int8", (4, 2), rows_per_subarray=1024, L=32, G=1, n_inst=2)
    fused = e2e.make_config("llama3.1-8b", "int8", (4, 2), rows_per_subarray=1024, L=32, G=1, n_inst=2,
                            dot="fused")
    assert "dot" not in base and fused["dot"] == "fused"
    assert e2e.config_key(base) != e2e.config_key(fused)
    assert e2e.baseline_config(base) == e2e.baseline_config(fused)
    assert e2e.run_name(fused).startswith("llama3.1-8b-int8-l0-fused-du")
    w = e2e.build_workload(fused)
    assert w.layout.dot == "fused" and w.programs["score"].operation_counts() == {"DOT": 2}
    assert e2e.host_context(w)["read_bytes"]["score"] == 2 * 2 * w.layout.columns_per_instance * 4
    rec = C.report(fused)
    assert rec["dot"] == "fused" and rec["column_rows"]["scratch"] == 0
    with pytest.raises(ValueError, match="corrected-FP8"):
        e2e.make_config("llama3.1-8b", "fp8-e4m3", (4, 2), arith_variant="l3-ftz", dot="fused")
    with pytest.raises(ValueError, match="dot must be"):
        e2e.make_config("llama3.1-8b", "int8", (4, 2), dot="mac")


# ---- trace -------------------------------------------------------------------
def test_trace_generation(tmp_path):
    w = workload_for("int8", 2, 2, L=16, G=2, n_inst=2, dot="fused")
    lay = w.layout
    text = "".join(iter_trace(w))
    lines = text.splitlines()
    m = build_manifest(w)
    pud = sum(len(w.programs[p.program.kind].primitives) * len(lay.row_sets)
              for p in w.phases if p.kind == "pud")
    ops = {"RowCopy", "NOT", "NOT_COPY", "MAJ3", "MAJ5"}
    assert sum(1 for line in lines if line.split()[0] in ops) == pud == m["expected"]["pud_requests"]
    assert {line.split()[0] for line in lines} <= ops | {"PUD_TRACE", "PROFILE", "BANK_LEVELS", "BANK_SIZES",
                                                         "PHASE", "HOST", "CHAIN", "WR", "RD"}
    reads = sum(int(line.split()[-1]) for line in lines if line.startswith("RD "))
    assert reads == m["expected"]["host_reads"]
    assert m["row_budget"]["dot"] == "fused"
    result = run(w, tmp_path / "gen", generate_only=True)
    assert result["manifest"]["trace"]["lines"] == len(lines)
    # Short simulation: ``run`` raises unless every request and transfer count matches the manifest.
    sim = run(workload_for("int8", 2, 2, L=16, G=1, n_inst=1, dot="fused"), tmp_path / "sim", refresh=False)
    assert sim["host_reads"] == 2 * 2 * 512 * 4 // 64     # 2 kinds x u x 512 columns x 4 B / 64 B
