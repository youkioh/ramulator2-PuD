"""Offline oracle, prior-art, and analytical tools on synthetic records."""
import copy
import json

import pytest

from tools.pud_energy import oracle, prior_art
from tools.pud_energy.analytical import host_traffic_dram_analytical

PRESET = dict(vdd=1.2, vpp=2.5, idd0=55, ipp0=3, idd2n=39, idd3n=47, ipp3n=4.5, idd4r=147,
              idd4w=181, idd5r=49, ipp5r=5.5, idd7=228, ipp7=16, chips=8, wordline_increment=0.22,
              n_energy_fraction=0.504, oc_energy_fraction=0.0, salp_periphery_fraction=0.496,
              io_energy_pj_per_bit=11.3)
TIMING = dict(nRAS=39, nRP=16, nRC=55, nBL=4, nREFI=9364, nRFC=433, nFAW=26)
TCK = 0.833


def synthetic(counts, residency=(100, 50, 0), closed_banks=0, **overrides):
    constants = dict(PRESET, **overrides)
    record = dict(schema="pud-energy", schema_version=1, tck_ps=833, banks_per_rank=16,
                  constants={k: dict(value=v) for k, v in constants.items()},
                  derived={k: dict(value=v) for k, v in TIMING.items()},
                  command_counts=counts, pre_all_closed_banks=closed_banks,
                  residency_cycles=dict(active_standby=residency[0], precharged_standby=residency[1],
                                        salp_extra_subarray_cycles=residency[2]))
    p, u = oracle.recompute(record)
    record["energy_nj"], record["energy_upper_nj"] = p, u
    return record


# Hand values (per chip, decision E §2) with tCK = 0.833 ns.
E_ACT = 1.2 * 8 * 39 * TCK / 1000
E_PRE = 1.2 * 16 * 16 * TCK / 1000
E = E_ACT + E_PRE
E_RD = 1.2 * 100 * 4 * TCK / 1000
E_WR = 1.2 * 134 * 4 * TCK / 1000
E_REF = 1.2 * 10 * 9364 * TCK / 1000
E_IO = 11.3 * 512 / 1000


def test_derive_matches_decision_values():
    _, d = oracle.derive(synthetic({}))
    for name, value in dict(E_ACT=0.3119, E_PRE=0.2559, E_RD=0.3998, E_WR=0.5358, E_REF=93.6,
                            P_PRE_STBY=46.8, P_ACT_STBY=67.65, P_SALP_EXTRA=0.6, E_IO=5.79).items():
        assert d[name] == pytest.approx(value, rel=1e-3), name
    assert d["E_ACT_VPP_unclamped"] < 0


def test_conventional_categories_by_hand():
    counts = {"ACT": {"1": 3}, "PREpb": {"1": 2}, "RD": {"1": 5}, "WR": {"1": 4}, "RDA": {"1": 1},
              "WRA": {"1": 1}, "REFab": {"1": 2}, "PREab": {"1": 1}}
    p, u = oracle.recompute(synthetic(counts, closed_banks=3))
    assert p["conventional_act"] == pytest.approx(8 * 3 * E_ACT, rel=1e-12)
    assert p["conventional_pre"] == pytest.approx(8 * (2 + 3 + 1 + 1) * E_PRE, rel=1e-12)
    assert p["rd"] == pytest.approx(8 * 6 * E_RD, rel=1e-12)
    assert p["wr"] == pytest.approx(8 * 5 * E_WR, rel=1e-12)
    assert p["io"] == pytest.approx(11 * E_IO, rel=1e-12)
    assert p["ref"] == pytest.approx(16 * E_REF, rel=1e-12)
    assert p == u


def test_pud_categories_and_k_scaling_by_hand():
    # One MAJ3 at k = 1 and one at k = 4.
    maj3 = {"ACT_PUD_OC": {"1": 1, "4": 1}, "ACT_PUD": {"1": 1, "4": 1},
            "ACT_PUD_S": {"1": 1, "4": 1}, "PREpb_PUD": {"1": 1, "4": 1}}
    p, u = oracle.recompute(synthetic(maj3))
    dynamic_p = sum(p[c] for c in ("pud_wordline", "pud_sense", "pud_n", "pud_pre"))
    dynamic_u = sum(u[c] for c in ("pud_wordline", "pud_sense", "pud_n", "pud_pre"))
    assert dynamic_p == pytest.approx(8 * 1.44 * E * (1 + 0.496 + 0.504 * 4), rel=1e-12)
    assert dynamic_u == pytest.approx(8 * 1.44 * E * (1 + 4), rel=1e-12)
    p, _ = oracle.recompute(synthetic({"N": {"1": 2}, "ACT_PUD_S_OC": {"1": 1}}, oc_energy_fraction=0.1))
    assert p["pud_n"] == pytest.approx(8 * 2 * 0.504 * E, rel=1e-12)
    assert p["pud_sense"] == pytest.approx(8 * (E_ACT + 0.1 * E), rel=1e-12)


def test_background_from_residency():
    p, _ = oracle.recompute(synthetic({}, residency=(1000, 500, 30)))
    assert p["background_active"] == pytest.approx(8 * (1.2 * 47 + 2.5 * 4.5) * TCK / 1000 * 1000, rel=1e-12)
    assert p["background_precharged"] == pytest.approx(8 * 1.2 * 39 * TCK / 1000 * 500, rel=1e-12)
    assert p["background_salp_extra"] == pytest.approx(8 * 0.6 * TCK / 1000 * 30, rel=1e-12)


def test_check_detects_tampering():
    record = synthetic({"ACT": {"1": 2}, "N": {"2": 1}})
    assert oracle.check(record) == []
    bad = copy.deepcopy(record)
    bad["energy_upper_nj"]["pud_n"] *= 1.000001
    assert [(m[0], m[1]) for m in oracle.check(bad)] == [("energy_upper_nj", "pud_n")]


def test_oracle_cli(tmp_path, capsys):
    path = tmp_path / "r.json"
    path.write_text(json.dumps(synthetic({"ACT": {"1": 1}})))
    assert oracle.main([str(path)]) == 0
    assert "oracle: OK" in capsys.readouterr().out


def test_prior_art_formulas():
    act, pre = 0.207, 0.458
    assert prior_art.request_energy_nj("RowCopy", 1) == pytest.approx(2 * act + pre)
    assert prior_art.request_energy_nj("RowCopy", 3) == pytest.approx(4 * act + pre)
    assert prior_art.request_energy_nj("MAJ3") == pytest.approx((act + pre) * 1.44)
    assert prior_art.request_energy_nj("MAJ5") == pytest.approx((act + pre) * 1.88)
    assert prior_art.request_energy_nj("NOT") == pytest.approx(2 * act + pre)
    assert prior_art.request_energy_nj("NOT_COPY") == pytest.approx(3 * act + pre)
    assert prior_art.request_energy_nj("MAJ3", k=4) == pytest.approx(4 * (act + pre) * 1.44)
    with pytest.raises(ValueError):
        prior_art.request_energy_nj("LC-MOV")


def test_prior_art_totals_and_trace_parsing(tmp_path):
    v2 = tmp_path / "v2.trace"
    v2.write_text("PUD_TRACE 2\nPROFILE p\nBANK_LEVELS Channel Rank BankGroup Bank\nBANK_SIZES 1 1 4 4\n"
                  "CHAIN 0\nRowCopy 0 0 0 0 0 127 1 2\nRowCopy 0 0 0 0 0 127 1 2 3\nMAJ3 0 0 0 0 0 127 1 2 3\n"
                  "LC-MOV 0 0 0 0 0 127 1 0 2 0\n")
    counts = prior_art.requests_from_pud_trace(v2)
    assert counts == {("RowCopy", 1, 1): 1, ("RowCopy", 1, 2): 1, ("MAJ3", 1, None): 1, ("LC-MOV", 1, None): 1}
    result = prior_art.prior_art_totals(counts)
    assert result["total_nj"] == pytest.approx(0.872 + 1.079 + 0.665 * 1.44)
    assert result["unmodelled_requests"] == {"LC-MOV": 1}
    v1 = tmp_path / "v1.trace"
    v1.write_text("PUD_TRACE\nPROFILE p\nRANKS 1\nCHAIN 0\nNOT 0 0 0 0 0 127 1\nRowCopy 0 0 0 0 0 127 1 2\n")
    assert prior_art.requests_from_pud_trace(v1) == {("NOT", 1, None): 1, ("RowCopy", 1, 1): 1}
    v3 = tmp_path / "v3.trace"
    v3.write_text("PUD_TRACE 3\nPROFILE p\nBANK_LEVELS Channel Rank BankGroup Bank\nBANK_SIZES 1 1 4 4\n"
                  "PHASE 0 x\nCHAIN 0\nMAJ3 0 0 0 0 0 127 4 8 9 10\nRowCopy 0 0 0 0 0 127 2 8 9 10\n"
                  "WR 0 0 0 0 8 0 128\n")
    counts = prior_art.requests_from_pud_trace(v3)
    assert counts == {("MAJ3", 4, None): 1, ("RowCopy", 2, 2): 1}
    assert prior_art.prior_art_totals(counts)["total_nj"] == pytest.approx(
        4 * 0.665 * 1.44 + 2 * (3 * 0.207 + 0.458))


def test_prior_art_from_controller_stats():
    stats = {"num_pud_maj3_reqs_completed": 3, "num_pud_rowcopy_reqs_completed": 2,
             "num_pud_lcmov_reqs_completed": 5}
    with pytest.raises(ValueError):
        prior_art.requests_from_controller_stats(stats)
    counts = prior_art.requests_from_controller_stats(stats, rowcopy_destinations={1: 2})
    assert counts == {("MAJ3", 1, None): 3, ("RowCopy", 1, 1): 2, ("LC-MOV", 1, None): 5}
    assert prior_art.normalize({"MAJ3": 2, "RowCopy": {1: 1}}) == {("MAJ3", 1, None): 2, ("RowCopy", 1, 1): 1}


def test_host_traffic_dram_analytical():
    record = synthetic({})
    expected = 128 * (8 * E_RD + E_IO) + 1 * 8 * E
    assert host_traffic_dram_analytical(8192, record) == pytest.approx(expected, rel=1e-12)
    assert host_traffic_dram_analytical(0, record) == 0
    with pytest.raises(ValueError):
        host_traffic_dram_analytical(-1, record)
