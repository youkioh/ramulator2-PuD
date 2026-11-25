"""DDR4 8Gb x8 r512 placement profile (512 rows/subarray, 128 subarrays/Bank).

Authority: docs/pud/decisions/pud-fullrow-salp-du-workload.md §10a. The v1
profile (1,024 rows/subarray) and its outputs are unchanged.
"""
import json
from types import SimpleNamespace

import pytest

import ramulator
from ramulator._ramulator import pud_placement_profile
from tools.pud_du_generator.layout import DU_PROFILES, DuLayout, du_dram_config, du_geometry
from tools.pud_du_generator.simulate import run, simulation_config
from tools.pud_du_generator.trace import _header
from tools.pud_du_generator.workload import DuWorkload


def test_profile_export_and_row_subdivision_check():
    p = pud_placement_profile(du_dram_config(512), DU_PROFILES[512], 1)
    v1 = pud_placement_profile(du_dram_config(1024), DU_PROFILES[1024], 1)
    assert p["rows_per_subarray"] == 512 and v1["rows_per_subarray"] == 1024
    assert p["capacity_bytes"] == v1["capacity_bytes"] == 8 << 30
    assert {k: v for k, v in p.items() if k not in ("name", "rows_per_subarray")} == \
        {k: v for k, v in v1.items() if k not in ("name", "rows_per_subarray")}
    with pytest.raises(Exception, match="row subdivision mismatch"):
        pud_placement_profile(du_dram_config(1024), DU_PROFILES[512], 1)
    with pytest.raises(Exception, match="row subdivision mismatch"):
        pud_placement_profile(du_dram_config(512), DU_PROFILES[1024], 1)


def _run_requests(tmp_path, rows, lines, **controller):
    """Simulate one phase of full-row MAJ3 requests on Bank 0 under the given profile."""
    g = du_geometry(rows)
    layout = SimpleNamespace(geometry=g, ideal_salp=controller.pop("ideal", False))
    trace = tmp_path / "t.pud"
    body = "".join(f"MAJ3 0 0 0 0 0 127 {k} {s * rows} {s * rows + 1} {s * rows + 2}\n" for s, k in lines)
    trace.write_text(_header(layout) + "PHASE 0 p\nCHAIN 0\n" + body)
    front, memory, _ = simulation_config(trace, layout, refresh=False, controller_params=controller or None)
    sim = ramulator.Simulation(front, memory)
    try:
        sim.run()
        return sim.stats["frontend"]["physical_requests_completed"]
    finally:
        sim.finalize()


def test_k_sets_span_128_subarrays(tmp_path):
    # Last aligned 16-set (112..127) and subarray 127 exist only with 512-row subarrays.
    assert _run_requests(tmp_path, 512, [(112, 16), (127, 1), (64, 8)]) == 3
    with pytest.raises(Exception):
        _run_requests(tmp_path, 1024, [(112, 16)])


@pytest.mark.parametrize("subarray,k", [(120, 16), (127, 2)])
def test_k_set_alignment_and_bank_bounds(tmp_path, subarray, k):
    with pytest.raises(Exception):
        _run_requests(tmp_path, 512, [(subarray, k)])


def test_subarray_set_cap_semantics(tmp_path):
    # pud_subarray_set_max keeps its 1..16 meaning; the ideal flag's cap is the profile's 128.
    with pytest.raises(Exception, match="admission cap"):
        _run_requests(tmp_path, 512, [(0, 32)])
    assert _run_requests(tmp_path, 512, [(0, 128)], ideal=True) == 1
    with pytest.raises(Exception):
        _run_requests(tmp_path, 1024, [(0, 128)], ideal=True)


def test_r512_split_du_step_simulates_and_matches_its_manifest(tmp_path):
    lay = DuLayout("fp8-e4m3", L=64, G=2, n_inst=40, d_s=2, u_s=4, k=2, rows_per_subarray=512, split=True)
    run(DuWorkload(lay), tmp_path, energy=True)   # run() raises on any count mismatch
    assert (tmp_path / "trace.pud").read_text().splitlines()[1] == f"PROFILE {du_geometry(512)['name']}"
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert manifest["rows_per_subarray"] == 512 and manifest["split"] is True


def test_processor_only_stream_does_not_depend_on_subarray_grouping(tmp_path):
    """e2e.baseline_config drops the PuD geometry: ordinary RD/WR timing and energy are the same."""
    from tools.pud_du_generator import e2e
    cfg = e2e.make_config(dict(e2e.SHAPES["llama3.1-8b"], B=4, name="t"), "fp8-e4m3", (1, 4), 1)
    plan = e2e._BaselinePlan(cfg)
    out = {}
    for rows in (512, 1024):
        g = du_geometry(rows)
        text = plan.trace(plan.phases({"host_qkv": 100}))
        text = text.replace(f"PROFILE {du_geometry(1024)['name']}", f"PROFILE {g['name']}")
        trace = tmp_path / f"b{rows}.pud"
        trace.write_text(text)
        front, memory, _ = simulation_config(trace, SimpleNamespace(geometry=g, ideal_salp=False),
                                             energy_path=tmp_path / f"e{rows}.json")
        sim = ramulator.Simulation(front, memory)
        try:
            sim.run()
            stats = sim.stats
        finally:
            sim.finalize()
        energy = json.loads((tmp_path / f"e{rows}.json.ch0").read_text())["totals_nj"]
        out[rows] = (stats["frontend"]["phase_end_cycles"], stats["memory_system"]["controller"]["cycles"], energy)
    assert out[512] == out[1024]
