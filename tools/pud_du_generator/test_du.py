"""WU3.1/WU3.2: d/u layout, operation streams, functional replay (W §7-§10, H §2)."""
import numpy as np
import pytest

from tools.pud_du_generator import SHAPES, DuLayout, DuWorkload, LayoutError, n_inst_for
from tools.pud_du_generator.layout import D_HEAD, variant_label
from tools.pud_du_generator.replay import (
    decode_table, reference_step, random_tensors, replay_step,
)
from tools.pud_operation_generator.requirements import operation_requirements

KEYS = ("score_ps", "scores", "S", "S_scale", "context_ps", "context")


def _equal(a, b):
    return all(np.array_equal(a[k], b[k], equal_nan=True) for k in KEYS)


# ---- layout ------------------------------------------------------------------
@pytest.mark.parametrize("fmt, rows", [("fp8-e4m3", 744), ("int8", 740), ("fp8-e5m2", 739)])
def test_row_budget_4_8(fmt, rows):
    lay = DuLayout(fmt, L=2048, G=4, n_inst=16, d_s=4, u_s=8)
    assert lay.row_budget["rows"] == rows == lay.rows_used
    assert lay.row_budget["constants"] == 2 and lay.row_budget["slots"] == 90
    # Fixed local-row order: constants, temporaries, Score, Context, P, X.
    order = ["score_input", "score_vector", "score_ps", "context_input", "context_vector",
             "context_ps", "P", "X"]
    firsts = [lay.regions[r][0] for r in order]
    assert firsts == sorted(firsts) and firsts[0] == 2 + lay.row_budget["temporaries"]
    assert lay.slot_row("X") + 8 == rows


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("du", [(4, 8), (8, 4)])
def test_slide_shapes_columns_and_bytes(shape, du):
    s = SHAPES[shape]
    n = n_inst_for(shape)
    assert n == 16
    d, u = du
    lay = DuLayout("fp8-e4m3", L=s["L"], G=s["G"], n_inst=n, d_s=d, u_s=u)
    L, G = s["L"], s["G"]
    assert lay.columns_per_instance == 128 * L // (d * u) == 8192
    tb = lay.transfer_bytes()
    assert tb["score_input_wr"] == n * G * 128 * L // u
    assert tb["score_ps_rd"] == n * G * 128 * L // d
    assert tb["context_input_wr"] == n * G * 128 * L // u
    assert tb["context_ps_rd"] == n * G * 128 * L // d
    assert tb["kv_append_wr"] == n * 256
    assert lay.host_adds()["score"] == n * G * L * (128 // d - 1)
    # 16 instances x 8192 columns = 2 full rank rows -> 2 Banks at k = 1.
    assert len(lay.row_sets) == 2 and lay.summary()["k_single_step"] == 1


def test_llama8b_4_8_per_kv_head_matches_deck():
    """O10 p.23 / gap §5.2: 128 KiB Q-copy writes, 256 KiB partial-sum reads."""
    lay = DuLayout("fp8-e4m3", L=2048, G=4, n_inst=1, d_s=4, u_s=8)
    tb = lay.transfer_bytes()
    assert tb["score_input_wr"] == 128 * 1024
    assert tb["score_ps_rd"] == 256 * 1024
    assert lay.host_adds()["score"] == 253_952
    assert lay.columns_per_instance == 8192
    w = DuWorkload(lay)
    assert w.programs["score"].operation_counts() == {"MUL": 32, "ADD": 24}


# O10 p.21 (GEMV [1,128]x[128,2048]) and p.23 (GEMM [4,128]x[128,2048]) data
# movement normalized to processor-only, rows u = 32 .. 1, columns d = 1 .. 16
# in the order printed on the slides (only cells with d(u+1) <= 58).
_SLIDE_U_ROWS = (32, 16, 8, 4, 2, 1)
_SLIDE_GEMV = (1.03, 1.06, 0.56, 1.13, 0.63, 0.38, 1.25, 0.75, 0.50, 0.38,
               1.50, 1.00, 0.75, 0.63, 0.56, 2.00, 1.50, 1.25, 1.13, 1.06)
_SLIDE_GEMM = (4.13, 4.25, 2.25, 4.50, 2.50, 1.50, 5.00, 3.00, 2.00, 1.50,
               6.00, 4.00, 3.00, 2.50, 2.25, 8.00, 6.00, 5.00, 4.50, 4.25)


def _slide_cells():
    cells = []
    for u in _SLIDE_U_ROWS:
        for d in (1, 2, 4, 8, 16):
            if d * (u + 1) <= 58:
                cells.append((d, u))
    return cells


def _feasible_context(d, u):
    """Smallest-row Context pair with d_c*u_c = d*u (Score bytes do not depend on it)."""
    pairs = [(dc, d * u // dc) for dc in (1, 2, 4, 8, 16, 32, 64, 128)
             if (d * u) % dc == 0 and 128 % (d * u // dc) == 0 and 2048 % dc == 0]
    return min(pairs, key=lambda p: p[0] + p[0] * p[1] + p[1])


@pytest.mark.parametrize("G, table", [(1, _SLIDE_GEMV), (4, _SLIDE_GEMM)])
def test_slide_data_movement_tables(G, table):
    cells = _slide_cells()
    assert len(cells) == len(table) == 20
    for (d, u), expected in zip(cells, table):
        d_c, u_c = _feasible_context(d, u)
        lay = DuLayout("fp8-e4m3", L=2048, G=G, n_inst=1, d_s=d, u_s=u, d_c=d_c, u_c=u_c)
        tb = lay.transfer_bytes()
        moved = tb["score_input_wr"] + tb["score_ps_rd"]
        # Exact value is G*(1/u + 1/d); the slides print it rounded half up.
        assert moved * 64 == G * (128 * 2048) * (64 // u + 64 // d), (d, u)
        assert abs(moved / (128 * 2048) - expected) <= 0.005 + 1e-12, (d, u)


def test_contiguous_transfers_are_exact_bursts():
    lay = DuLayout("fp8-e4m3", L=2048, G=4, n_inst=16, d_s=4, u_s=8, transfer_granularity="row_burst")
    for operand in ("score_input", "score_ps", "context_input", "context_ps"):
        for group in lay.transfer_groups(operand):
            assert group.useful_bytes % 64 == 0
            assert group.bursts == group.touched_bursts == group.useful_bytes // 64
            assert sum(r.count for r in group.records) == group.bursts
            # Each record stays within one Bank row.
            assert all(0 <= r.first_burst and r.first_burst + r.count <= 128 for r in group.records)


@pytest.mark.parametrize("d, u", [(4, 8), (8, 4), (1, 16), (2, 2)])
def test_kv_append_ideal_and_row_burst(d, u):
    ideal = DuLayout("fp8-e4m3", L=2048, G=4, n_inst=16, d_s=d, u_s=u)
    rowb = DuLayout("fp8-e4m3", L=2048, G=4, n_inst=16, d_s=d, u_s=u, transfer_granularity="row_burst")
    for operand, rows in (("k_append", 8 * d), ("v_append", 8 * u)):
        for gi, gr in zip(ideal.transfer_groups(operand), rowb.transfer_groups(operand)):
            assert gi.useful_bytes == gr.useful_bytes == 128
            assert gi.bursts == 2
            assert len(set(gi.local_rows)) == rows
            touched_rows = {(r.row_set, r.bank_row) for r in gr.records}
            assert len(touched_rows) == rows
            assert gr.bursts == gr.touched_bursts >= rows
            # Ideal bursts are the first touched (row, burst) pairs, ascending.
            flat = lambda g: [(r.row_set, r.bank_row, r.first_burst + i)
                              for r in g.records for i in range(r.count)]
            assert flat(gi) == flat(gr)[:2]


def test_bitline_enumeration_is_burst_major():
    lay = DuLayout("int8", L=2048, G=1, n_inst=1, d_s=1, u_s=1, k=4)
    assert lay.total_columns == 262144 and len(lay.row_sets) == 1
    seen = set()
    for burst_start in range(0, 65536, 512 * 37):
        cells = [lay.bitline(burst_start + i) for i in range(512)]
        assert len({(c["subarray"], c["burst"]) for c in cells}) == 1
        assert {(c["logical_mat"], c["column"] % 4) for c in cells} == {(m, h) for m in range(128) for h in range(4)}
    for beta in range(0, 65536):
        c = lay.bitline(beta)
        seen.add((c["logical_mat"], c["column"]))
    assert len(seen) == 65536
    assert lay.bitline(65536)["subarray"] == 1 and lay.bitline(3 * 65536 + 5)["subarray"] == 3


def test_row_set_assignment_and_k_split_reporting():
    # (1,1) at L = 2048: one instance spans 4 subarrays of one row.
    lay = DuLayout("int8", L=2048, G=4, n_inst=16, d_s=1, u_s=1, k=1)
    s = lay.summary()
    assert s["min_subarrays"] == 64 and s["row_set_count"] == 64
    assert s["sequential_row_sets_per_bank"] == 4 and s["k_single_step"] == 4
    assert [rs.flat_bank for rs in lay.row_sets[:17]] == list(range(16)) + [0]
    assert lay.row_sets[16].s0 == 1 and lay.row_sets[16].set_index == 1
    lay4 = DuLayout("int8", L=2048, G=4, n_inst=16, d_s=1, u_s=1, k=4)
    s4 = lay4.summary()
    assert s4["row_set_count"] == 16 and s4["sequential_row_sets_per_bank"] == 1
    assert s4["variant"] == "k4-page-decoder"
    assert all(rs.s0 == 0 and rs.k == 4 for rs in lay4.row_sets)
    # Smaller d means more readback and host adds, independent of k.
    assert s4["transfer_bytes"] == s["transfer_bytes"]
    assert s["transfer_bytes"]["score_ps_rd"] == 16 * 4 * 128 * 2048
    assert s["host_adds"]["score"] == 16 * 4 * 2048 * 127


@pytest.mark.parametrize("kwargs, match", [
    (dict(fmt="fp8-e4m3", L=2048, d_s=1, u_s=64), "row budget"),
    (dict(fmt="fp8-e4m3", L=2048, d_s=3, u_s=1), "power of two"),
    (dict(fmt="fp8-e4m3", L=24, d_s=1, u_s=16), "u_s"),
    (dict(fmt="fp8-e4m3", L=16, d_s=2, u_s=16, d_c=32, u_c=1), "d_c"),
    (dict(fmt="fp8-e4m3", L=2048, d_s=4, u_s=8, d_c=4, u_c=4), "share columns"),
    (dict(fmt="fp8-e4m3", L=48, d_s=1, u_s=1), "L/d_c"),
    (dict(fmt="int8", L=2048, d_s=1, u_s=1, k=16, n_inst=257), "subarray sets"),
    (dict(fmt="int8", L=2048, d_s=1, u_s=1, k=32), "ideal flag"),
    (dict(fmt="int8", L=2048, d_s=1, u_s=1, k=3), "power of two"),
    (dict(fmt="int8", L=2048, d_s=1, u_s=1, k=128, ideal_salp=True), "ideal flag"),
    (dict(fmt="int8", L=2048, d_s=1, u_s=1, transfer_granularity="exact"), "granularity"),
    (dict(fmt="mxint8", L=2048, d_s=1, u_s=1), "format"),
])
def test_rejections(kwargs, match):
    kwargs = {"G": 1, "n_inst": 1, **kwargs}
    fmt = kwargs.pop("fmt")
    with pytest.raises(LayoutError, match=match):
        DuLayout(fmt, **kwargs)


def test_admissions_at_limits():
    DuLayout("int8", L=2048, G=1, n_inst=256, d_s=1, u_s=1, k=16)
    DuLayout("int8", L=2048, G=1, n_inst=1, d_s=1, u_s=1, k=64, ideal_salp=True)
    assert variant_label(32) == "k32-ideal" and variant_label(1) == "k1-prada"


# ---- operation streams -------------------------------------------------------
@pytest.mark.parametrize("fmt", ["int8", "fp8-e4m3", "fp8-e5m2"])
def test_program_lowering_counts_and_full_row_requests(fmt):
    lay = DuLayout(fmt, L=32, G=2, n_inst=2, d_s=4, u_s=2, k=2)
    w = DuWorkload(lay)
    req = operation_requirements()
    for kind, program in w.programs.items():
        assert program.operation_counts() == {"MUL": 8, "ADD": 6}
        for o in program.operations:
            assert o.end - o.first == req[o.program]["primitive_count"]
            assert o.dst not in (o.a, o.b)
        rs = lay.row_sets[0]
        requests = program.requests(lay, rs)
        assert all(r[1:5] == rs.context and r[5:8] == (0, 127, 2) for r in requests)
        # Same-offset rows: the k = 2 stream uses the k = 1 local rows.
        lay1 = DuLayout(fmt, L=32, G=2, n_inst=2, d_s=4, u_s=2, k=1)
        assert DuWorkload(lay1).programs[kind].primitives == program.primitives
        # Last ADD of each slot writes the slot's partial sum.
        for j in range(2):
            last = [o for o in program.operations if o.slot == j][-1]
            assert last.dst == lay.slot_row(f"{kind}_ps", j)


def test_phase_list_follows_h6():
    lay = DuLayout("fp8-e4m3", L=16, G=2, n_inst=2, d_s=2, u_s=2)
    w = DuWorkload(lay)
    labels = [p.label for p in w.phases]
    expected = ["host_qkv", "transpose_wr_kv_append", "wr_kv_append"]
    for kind in ("score", "context"):
        if kind == "context":
            expected.append("host_softmax")
        for g in range(2):
            expected += [f"transpose_wr_{kind}_input_{g}", f"wr_{kind}_input_{g}", f"pud_{kind}_{g}",
                         f"rd_{kind}_ps_{g}", f"transpose_rd_{kind}_ps_{g}"]
    expected.append("host_proj")
    assert labels == expected
    assert [p.id for p in w.phases] == list(range(len(expected)))
    s = w.summary()
    total_wr = sum(p["requests_by_type"].get("Write", 0) for p in s["phases"])
    assert total_wr == s["requests_by_type"]["Write"]
    for p in w.phases:
        chains = p.chains(lay)
        if p.kind == "pud":
            assert sum(len(v) for v in chains.values()) == sum(p.requests_by_type(lay).values())
        elif p.kind in ("wr", "rd"):
            assert sum(r.count for v in chains.values() for r in v) == p.bursts
        else:
            assert chains == {}
    assert s["core_flops"]["total"] == 2 * (2 * 2 * 128 * 16 * 2)


# ---- functional replay -------------------------------------------------------
@pytest.mark.parametrize("fmt", ["int8", "fp8-e4m3"])
@pytest.mark.parametrize("L", [16, 32])
@pytest.mark.parametrize("du", [(1, 1), (2, 2), (4, 2), (2, 4)])
def test_replay_bit_exact(fmt, L, du):
    lay = DuLayout(fmt, L=L, G=2, n_inst=2, d_s=du[0], u_s=du[1])
    tensors = random_tensors(lay, seed=L + 7 * du[0] + 13 * du[1])
    assert _equal(replay_step(lay, DuWorkload(lay), tensors), reference_step(lay, tensors))


@pytest.mark.parametrize("du, k", [((2, 2), 1), ((4, 2), 2)])
def test_replay_bit_exact_e5m2(du, k):
    lay = DuLayout("fp8-e5m2", L=16, G=2, n_inst=2, d_s=du[0], u_s=du[1], k=k)
    tensors = random_tensors(lay, seed=3)
    assert _equal(replay_step(lay, DuWorkload(lay), tensors), reference_step(lay, tensors))


def test_replay_mixed_context_du():
    lay = DuLayout("fp8-e4m3", L=32, G=2, n_inst=2, d_s=2, u_s=4, d_c=4, u_c=2)
    tensors = random_tensors(lay, seed=5)
    assert _equal(replay_step(lay, DuWorkload(lay), tensors), reference_step(lay, tensors))


@pytest.mark.parametrize("fmt, L, du", [("int8", 1024, (1, 1)), ("fp8-e4m3", 2048, (2, 1))])
def test_replay_one_dot_product_workload_split_over_k2(fmt, L, du):
    """A single instance with small d needs two subarrays of columns: k = 2
    places it in one lockstep set; k = 1 in two Banks. Both are bit-exact and
    agree, and the partial-sum readback grows as 128*L/d."""
    tensors = None
    results = {}
    for k in (1, 2):
        lay = DuLayout(fmt, L=L, G=1, n_inst=1, d_s=du[0], u_s=du[1], k=k)
        assert lay.columns_per_instance == 2 * 65536
        assert len(lay.row_sets) == (2 if k == 1 else 1)
        assert lay.summary()["k_single_step"] == 1 and lay.summary()["min_subarrays"] == 2
        tensors = tensors if tensors is not None else random_tensors(lay, seed=11)
        replayed = replay_step(lay, DuWorkload(lay), tensors)
        assert _equal(replayed, reference_step(lay, tensors))
        results[k] = replayed
        if k == 2:
            assert set(replayed["memory"].rows) == {(0, 0), (0, 1)}
            assert lay.transfer_bytes()["score_ps_rd"] == 128 * L // du[0]
    assert all(np.array_equal(results[1][key], results[2][key], equal_nan=True) for key in KEYS)


def test_replay_k2_many_instances_spanning_subarrays():
    lay = DuLayout("int8", L=32, G=2, n_inst=72, d_s=2, u_s=2, k=2)
    assert len(lay.row_sets) == 1 and lay.total_columns > 65536
    tensors = random_tensors(lay, seed=9)
    assert _equal(replay_step(lay, DuWorkload(lay), tensors), reference_step(lay, tensors))


def test_int8_small_values_equal_exact_dot_products():
    """Independent check of placement + host fold: no wraparound -> exact."""
    lay = DuLayout("int8", L=32, G=2, n_inst=2, d_s=4, u_s=2)
    rng = np.random.default_rng(0)
    small = lambda *s: (rng.integers(-2, 3, size=(2, *s)) & 255).astype(np.uint8)
    tensors = dict(Q=small(2, D_HEAD), K=small(32, D_HEAD), V=small(32, D_HEAD))
    out = replay_step(lay, DuWorkload(lay), tensors)
    signed = lambda x: decode_table("int8")[x].astype(np.int64)
    exact = np.einsum("ngd,nld->ngl", signed(tensors["Q"]), signed(tensors["K"]))
    assert np.array_equal(out["scores"].astype(np.int64), exact)


# ---- W §10a: 512-row profile and split Score/Context subarrays ---------------
def test_r512_geometry_and_split_row_budget():
    from tools.pud_du_generator.layout import du_geometry
    g = du_geometry(512)
    assert g["rows_per_subarray"] == 512 and g["subarrays_per_bank"] == 128
    assert g["row_bits"] == du_geometry()["row_bits"] == 65536 and g["profile_id"].endswith("r512_v1")
    # (4,8) needs 744 rows together: infeasible at 512 unless Score and Context are split.
    with pytest.raises(LayoutError):
        DuLayout("fp8-e4m3", L=2048, G=4, n_inst=16, d_s=4, u_s=8, rows_per_subarray=512)
    lay = DuLayout("fp8-e4m3", L=2048, G=4, n_inst=16, d_s=4, u_s=8, rows_per_subarray=512, split=True)
    # Per kind: 2 constants + 22 temporaries + 8*(4 + 32 + 8 + 2) = 392 rows.
    assert lay.row_budget["kind_rows"] == dict(score=392, context=392) and lay.rows_used == 392
    assert lay.regions["score_input"][0] == lay.regions["context_input"][0] == 24
    # Row-set r: Score k-set at s0 = 2k*(r div 16), Context k-set right after it.
    lay4 = DuLayout("fp8-e4m3", L=2048, G=4, n_inst=128, d_s=4, u_s=8, k=4, rows_per_subarray=512, split=True)
    assert [rs.s0 for rs in lay4.row_sets[:2]] == [0, 0] and lay4.kind_offset("context") == 4
    beta = 3 * 65536 + 5
    assert lay4.bitline(beta)["subarray"] == 3 and lay4.bitline(beta, "context")["subarray"] == 7
    # Same bytes and bursts as the combined layout; K appends to Score rows, V to Context rows.
    ref = DuLayout("fp8-e4m3", L=2048, G=4, n_inst=16, d_s=4, u_s=8)
    assert lay.transfer_bytes() == ref.transfer_bytes()
    k_rows = {r.bank_row // 512 for g in lay.transfer_groups("k_append") for r in g.records}
    v_rows = {r.bank_row // 512 for g in lay.transfer_groups("v_append") for r in g.records}
    assert k_rows == {0} and v_rows == {1}


@pytest.mark.parametrize("fmt, du, k", [("int8", (2, 2), 1), ("fp8-e4m3", (4, 2), 2), ("fp8-e4m3", (2, 4), 1)])
def test_replay_bit_exact_r512_split(fmt, du, k):
    lay = DuLayout(fmt, L=32, G=2, n_inst=3, d_s=du[0], u_s=du[1], k=k, rows_per_subarray=512, split=True)
    tensors = random_tensors(lay, seed=17)
    out = replay_step(lay, DuWorkload(lay), tensors)
    assert _equal(out, reference_step(lay, tensors))
    assert {sub for _, sub in out["memory"].rows} == {0, k} | set(range(k)) | set(range(k, 2 * k))
    # Same functional result as the combined 1,024-row layout.
    ref = DuLayout(fmt, L=32, G=2, n_inst=3, d_s=du[0], u_s=du[1], k=k)
    assert _equal(out, replay_step(ref, DuWorkload(ref), tensors))


def test_r512_split_requests_address_their_kind_subarrays():
    lay = DuLayout("fp8-e4m3", L=2048, G=1, n_inst=16, d_s=2, u_s=4, k=2, rows_per_subarray=512, split=True)
    wl = DuWorkload(lay)
    for kind, first in (("score", 0), ("context", 2)):
        rows = {row // 512 for req in wl.programs[kind].requests(lay, lay.row_sets[0]) for row in req[8:]}
        assert rows == {first}
