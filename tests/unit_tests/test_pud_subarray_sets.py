"""Lockstep k-subarray-set requests: validation, set-based conflicts, timing seam.

Authority: docs/pud/decisions/pud-fullrow-salp-du-workload.md §3-§5.
"""

import pytest

from ramulator._ramulator_test import _LocatedSystemUnderTest
from ramulator.dram.spec import REQUEST_TYPE_IDS
from tests.device_timings.test_pud_compute_ranges import TIMELINES, TOTALS
from tests.unit_tests.test_pud_location import dram_config, resolver
from tests.unit_tests.test_pud_request_locations import COMPUTE, controller, validate

ROWS = 1024  # rows per subarray of the DDR4 profile
FULL = (0, 127)


def operand(row, k=1, bank=0, mats=FULL, **extra):
    return dict(kind="compute", row=[0, 0, 0, bank, row], range=list(mats), subarray_count=k, **extra)


def located(r, name, subarray=0, k=1, bank=0, mats=FULL, ks=None, local=10):
    from ramulator._ramulator_test import _located_request
    count = COMPUTE[name]
    ks = ks or [k] * count
    desc = [operand(subarray * ROWS + local + i, ks[i], bank, mats) for i in range(count)]
    return _located_request(r, REQUEST_TYPE_IDS[name], desc, 64)


# ---- construction and validation -------------------------------------------

@pytest.mark.parametrize("name", COMPUTE)
@pytest.mark.parametrize("k", [2, 4, 8, 16])
def test_set_region_spans_k_subarrays_and_is_admitted_up_to_the_cap(name, k):
    r = resolver()
    req = located(r, name, subarray=2 * k, k=k)
    for item in req.snapshot()["locations"]:
        assert item["subarray_count"] == k
        assert item["cell_count"] == k * 65536
    assert validate(r, req, subarray_set_cap=k) == dict(route=0)
    with pytest.raises(RuntimeError, match="exceeds the admission cap"):
        validate(r, req, subarray_set_cap=k // 2)


def test_set_cells_are_same_offset_and_subarray_major():
    r = resolver()
    (item,) = located(r, "NOT", subarray=6, k=2, local=77).snapshot(cells=True)["locations"]
    single = located(r, "NOT", subarray=6, k=1, local=77).snapshot(cells=True)["locations"][0]["cells"]
    # Subarray-major enumeration over {6, 7}; each half is the k = 1 row.
    assert [cell[4] for cell in item["cells"]] == [6 + i // 65536 for i in range(2 * 65536)]
    assert {cell[5] for cell in item["cells"]} == {77}
    assert item["cells"][:65536] == single
    assert [c[:4] + [7] + c[5:] for c in single] == item["cells"][65536:]


def test_k1_default_is_the_unchanged_region():
    r = resolver()
    explicit = located(r, "MAJ3", subarray=5, k=1).snapshot()
    assert all(item["subarray_count"] == 1 and item["cell_count"] == 65536 for item in explicit["locations"])
    assert validate(r, located(r, "MAJ3", subarray=5, k=1)) == dict(route=0)


@pytest.mark.parametrize("k", [3, 6, 12])
def test_set_size_must_be_a_power_of_two(k):
    r = resolver()
    with pytest.raises(RuntimeError, match="not a power of two"):
        validate(r, located(r, "MAJ3", subarray=0, k=k), subarray_set_cap=16)


@pytest.mark.parametrize("subarray,k", [(1, 2), (2, 4), (4, 8), (8, 16), (6, 4)])
def test_set_start_must_be_aligned(subarray, k):
    r = resolver()
    with pytest.raises(RuntimeError, match="not aligned"):
        validate(r, located(r, "NOT", subarray=subarray, k=k), subarray_set_cap=16)


@pytest.mark.parametrize("subarray,k", [(63, 2), (62, 4), (64, 1), (0, 65), (0, 0), (0, -1)])
def test_set_must_stay_inside_the_bank(subarray, k):
    r = resolver()
    with pytest.raises(ValueError):
        located(r, "NOT", subarray=subarray, k=k)


def test_operands_must_share_the_set():
    r = resolver()
    with pytest.raises(RuntimeError, match="share Bank and subarray context"):
        validate(r, located(r, "MAJ3", subarray=0, ks=[2, 2, 1]), subarray_set_cap=2)
    with pytest.raises(RuntimeError, match="share Bank and subarray context"):
        validate(r, located(r, "RowCopy", subarray=0, ks=[4, 2]), subarray_set_cap=4)


@pytest.mark.parametrize("mats", [(0, 0), (0, 126), (1, 127), (16, 31)])
def test_sets_require_the_full_logical_mat_range(mats):
    r = resolver()
    with pytest.raises(RuntimeError, match="full logical mat range"):
        validate(r, located(r, "NOT", k=2, mats=mats), subarray_set_cap=2)
    # The same partial range remains legal at k = 1.
    assert validate(r, located(r, "NOT", k=1, mats=mats)) == dict(route=0)


@pytest.mark.parametrize("name", ["LC-MOV", "GB-MOV"])
def test_sets_are_only_defined_for_compute(name):
    from ramulator._ramulator_test import _located_request
    r = resolver()
    mats = [(8, 8), (9, 9)] if name == "GB-MOV" else [(8, 8), (8, 8)]
    desc = [dict(kind="group", row=[0, 0, 0, 0, 20 + i], range=list(mats[i]), group=3,
                 subarray_count=2) for i in range(2)]
    req = _located_request(r, REQUEST_TYPE_IDS[name], desc, -1)
    with pytest.raises(RuntimeError, match="only defined for compute"):
        validate(r, req, subarray_set_cap=2)


def test_full_mat_target_accepts_a_set():
    from ramulator._ramulator_test import _located_request
    r = resolver()
    desc = [dict(kind="compute", row=[0, 0, 0, 0, 2048 + i], target="FULL_MAT", subarray_count=2)
            for i in range(3)]
    req = _located_request(r, REQUEST_TYPE_IDS["MAJ3"], desc, 64)
    assert validate(r, req, subarray_set_cap=2) == dict(route=0)
    assert req.snapshot() == located(r, "MAJ3", subarray=2, k=2, local=0).snapshot()


# ---- set-based conflict rule ------------------------------------------------

def _pair(bank_b, set_a, set_b, mats_a, mats_b):
    r = resolver()
    a = located(r, "NOT", subarray=set_a[0], k=set_a[1], mats=mats_a)
    b = located(r, "NOT", subarray=set_b[0], k=set_b[1], mats=mats_b, bank=bank_b, local=500)
    return a, b


SETS = {
    "equal": ((4, 4), (4, 4)),
    "equal_k1": ((7, 1), (7, 1)),
    "overlapping_nested": ((0, 8), (4, 4)),
    "overlapping_k1_inside": ((4, 4), (5, 1)),
    "disjoint": ((0, 4), (4, 4)),
    "disjoint_k1": ((0, 1), (1, 1)),
    "different_size_same_start": ((0, 2), (0, 4)),
}


@pytest.mark.parametrize("bank_b", [0, 1])
@pytest.mark.parametrize("sets", SETS)
@pytest.mark.parametrize("mats", ["same", "disjoint"])
def test_conflict_matrix(bank_b, sets, mats):
    set_a, set_b = SETS[sets]
    mats_a, mats_b = ((0, 15), (0, 15)) if mats == "same" else ((0, 15), (16, 31))
    a, b = _pair(bank_b, set_a, set_b, mats_a, mats_b)
    if bank_b != 0:
        expected = False  # Different Banks never conflict.
    elif set_a == set_b:
        expected = mats == "same"  # Identical (s0, k): mat-intersection rule.
    else:
        expected = True  # Any other set relation in one Bank conflicts.
    assert a.conflicts(b) is expected
    assert b.conflicts(a) is expected


# ---- controller admission and timing seam ----------------------------------

def system(**params):
    config = controller(dram_config())
    config.update(params)
    return _LocatedSystemUnderTest(config, resolver())


def run_one(name, k=1, subarray=0, **params):
    d = system(**params)
    r = resolver()
    req = d.request(REQUEST_TYPE_IDS[name], [operand(subarray * ROWS + 10 + i, k)
                                             for i in range(COMPUTE[name])], 64)
    assert d.submit(req, 0)
    d.advance(400)
    (done,) = d.completions()
    issued = [e["clk"] for e in d.issued()]
    return done["depart"] - done["arrive"], [c - issued[0] for c in issued]


@pytest.mark.parametrize("name", COMPUTE)
def test_k2_has_the_k1_latency_without_penalty(name):
    base, timeline = run_one(name)
    assert timeline == TIMELINES[name]
    latency, set_timeline = run_one(name, k=2, subarray=4, pud_subarray_set_max=2)
    assert (latency, set_timeline) == (base, timeline)


@pytest.mark.parametrize("name", COMPUTE)
@pytest.mark.parametrize("penalty", [1, 3, 10])
def test_penalty_is_added_to_every_local_edge_of_a_set(name, penalty):
    base, timeline = run_one(name)
    edges = len(TIMELINES[name]) - 1
    latency, set_timeline = run_one(name, k=4, subarray=8, pud_subarray_set_max=4,
                                    pud_salp_local_edge_penalty=penalty)
    assert latency == base + penalty * edges
    assert set_timeline == [t + i * penalty for i, t in enumerate(timeline)]
    # The penalty never applies to k = 1.
    assert run_one(name, pud_salp_local_edge_penalty=penalty) == (base, timeline)


def test_maj3_set_latency_is_66_plus_penalty_times_edges():
    # Arrival-to-first-ACT queueing is constant; first ACT to departure is the
    # 66 CK primitive latency of the Accepted PRADA timing.
    base, _ = run_one("MAJ3")
    queueing = base - TOTALS["MAJ3"]
    for penalty in (0, 5):
        latency, timeline = run_one("MAJ3", k=2, pud_subarray_set_max=2, pud_salp_local_edge_penalty=penalty)
        assert latency - queueing == 66 + penalty * 3
        assert timeline == [0, 11 + penalty, 16 + 2 * penalty, 50 + 3 * penalty]


@pytest.mark.parametrize("k,subarray", [(32, 0), (32, 32), (64, 0)])
def test_ideal_flag_admits_whole_bank_sets(k, subarray):
    latency, timeline = run_one("MAJ3", k=k, subarray=subarray, pud_subarray_set_ideal=True)
    assert timeline == TIMELINES["MAJ3"]
    d = system(pud_subarray_set_max=16)
    req = d.request(REQUEST_TYPE_IDS["MAJ3"], [operand(subarray * ROWS + i, k) for i in range(3)], 64)
    with pytest.raises(RuntimeError, match="exceeds the admission cap 16"):
        d.submit(req, 0)


@pytest.mark.parametrize("cap", [1, 2, 4, 8, 16])
def test_cap_rejects_larger_sets_at_ingress(cap):
    d = system(pud_subarray_set_max=cap)
    k = 2 * cap
    req = d.request(REQUEST_TYPE_IDS["NOT"], [operand(10, k)], 64)
    with pytest.raises(RuntimeError, match="exceeds the admission cap"):
        d.submit(req, 0)
    assert d.pending == 0
    ok = d.request(REQUEST_TYPE_IDS["NOT"], [operand(10, cap)], 64)
    assert d.submit(ok, 0)


@pytest.mark.parametrize("params", [dict(pud_subarray_set_max=3), dict(pud_subarray_set_max=32),
                                    dict(pud_subarray_set_max=0), dict(pud_salp_local_edge_penalty=-1)])
def test_invalid_parameters_are_rejected(params):
    with pytest.raises(RuntimeError):
        system(**params)


def test_controller_serializes_different_sets_of_one_bank():
    def two(set_b, mats_b):
        d = system(pud_subarray_set_max=4)
        a = d.request(REQUEST_TYPE_IDS["NOT"], [operand(10, 4, mats=(0, 127))], 64)
        b = d.request(REQUEST_TYPE_IDS["NOT"], [operand(set_b * ROWS + 600, 4 if set_b % 4 == 0 else 1,
                                                        mats=mats_b)], 64)
        assert d.submit(a, 0) and d.submit(b, 0)
        d.advance(600)
        return sorted(e["depart"] for e in d.completions())
    serialized = two(4, (0, 127))  # Disjoint set in the same Bank conflicts.
    assert serialized[1] - serialized[0] >= TOTALS["NOT"] - 1
    nested = two(1, (0, 127))  # A k = 1 request inside the set conflicts too.
    assert nested[1] - nested[0] >= TOTALS["NOT"] - 1
