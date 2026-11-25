"""W §10a whole-DRAM KV capacity model (tools.pud_du_generator.capacity)."""
import pytest

from tools.pud_du_generator import capacity as C
from tools.pud_du_generator import e2e
from tools.pud_du_generator.layout import DuLayout

GIB = 1 << 30


def test_dimm_geometry_both_profiles_and_4gb():
    g512, g1024 = C.dimm_geometry(512), C.dimm_geometry(1024)
    assert g512["bytes"] == g1024["bytes"] == 8 * GIB          # raw capacity is the same
    assert (g512["subarrays"], g1024["subarrays"]) == (16 * 128, 16 * 64)
    g4 = C.dimm_geometry(512, rows_per_bank=32768)              # 4Gb x8 analysis row
    assert g4["bytes"] == 4 * GIB and g4["subarrays_per_bank"] == 64


def test_column_rows_decomposition_matches_duLayout():
    col = C.column_rows("fp8-e4m3", 2048, (4, 8, 4, 8))
    assert col["rows_used"] == 744 == DuLayout("fp8-e4m3", L=2048, G=1, n_inst=1, d_s=4, u_s=8).rows_used
    assert col["rows"] == dict(constants=2, temporaries=22, replicas=64, payload=512, partial_sums=128, scratch=16)
    # Per kind (split): 2 + 22 + 8*(4 + 32 + 8) + 16 = 392.
    assert sum(col["score"].values()) == sum(col["context"].values()) == 392


def test_as_implemented_column_layout_capacity():
    # One band per column: 1,024 subarrays x 65,536 / (128*2048/(d*u)) = 256*d*u instance-layers.
    for du, B in (((4, 8), 256), ((1, 4), 32), ((4, 4), 128)):
        rec = C.capacity("llama3.1-8b", "fp8-e4m3", du, policy="column", rows_per_subarray=1024)
        assert rec["instance_layers_per_dimm_max"] == 256 * du[0] * du[1]
        assert rec["B_max"] == B
    # The published GPT-3 F16 PuD-faster point (B = 64, (4,4)) does not fit the layout as implemented.
    rec = C.capacity("gpt3-6.7b", "fp8-e4m3", (4, 4), 4, policy="column", rows_per_subarray=1024, B=64)
    assert rec["B_max"] == 32 and rec["feasible"] is False


def test_shared_io_bands_and_batch():
    rec = C.capacity("llama3.1-8b", "fp8-e4m3", (1, 4), rows_per_subarray=1024)
    # shared rows 2 + 22 + 8*(1+1) + 8*(4+4) + 16 = 120; band 8*(4+4) = 64 -> 14 bands.
    assert rec["shared_rows"] == [120] and rec["band_rows"] == [64] and rec["bands_per_subarray"] == 14
    assert rec["n_inst_max"] == 448 and rec["B_max"] == 448
    # 512 rows, split (default): per kind shared 2 + 22 + 8 + 32 + 16 = 80, band 32 -> 13 bands.
    rec = C.capacity("llama3.1-8b", "fp8-e4m3", (1, 4))
    assert rec["split"] and rec["shared_rows"] == [80, 80] and rec["bands_per_subarray"] == 13
    assert rec["B_max"] == 416
    assert C.capacity("gpt3-6.7b", "fp8-e4m3", (4, 8))["B_max"] == 64
    assert C.capacity("llama3.1-8b", "fp8-e4m3", (4, 8), split=False)["B_max"] == 0  # 744 > 512 rows


def test_capacity_does_not_depend_on_k_and_breakdown_sums_to_one():
    for du in ((1, 4), (2, 8), (4, 4)):
        values = {C.capacity("llama3.1-70b", "fp8-e4m3", du, k)["B_max"] for k in (1, 2, 4, 8, 16)}
        assert len(values) == 1
        b = C.capacity("llama3.1-70b", "fp8-e4m3", du)["breakdown_at_B_max"]
        assert sum(b[key] for key in ("payload", "replicas", "partial_sums", "workspace", "unusable",
                                      "free")) == pytest.approx(1.0)
        assert b["unusable"] >= 0 and b["free"] >= 0


def test_load_check_and_alignment():
    rec = C.capacity("llama3.1-8b", "fp8-e4m3", (4, 4), 4, B=384)
    assert rec["feasible"] and rec["instance_layers_per_dimm"] == 384 * 32
    assert rec["active_subarrays"] == 96 and rec["active_row_sets"] == 24 and rec["layer_aligned_to_k_sets"]
    assert not C.capacity("llama3.1-8b", "fp8-e4m3", (4, 4), B=385)["feasible"]
    with pytest.raises(ValueError):
        C.capacity("gpt3-6.7b", "fp8-e4m3", (4, 4), B=3, c_sys=5)


def test_processor_only_capacity_and_weights():
    assert {s: C.processor_capacity(s)["B_max"] for s in C.LAYERS} == {
        "gpt3-6.7b": 128, "llama3.1-8b": 512, "llama3.1-70b": 204}
    assert C.processor_capacity("llama3.1-8b", rows_per_bank=32768)["B_max"] == 256
    # Nominal 70B weights at 1 B/parameter exceed the 8 x 8 GiB system.
    assert C.weight_reserved_fraction("llama3.1-70b") > 1 > C.weight_reserved_fraction("llama3.1-8b")
    assert C.capacity("llama3.1-8b", "fp8-e4m3", (1, 4), reserved_fraction=0.5)["B_max"] < 416 // 2 + 1


def test_report_of_e2e_configs_and_cap_batch():
    cfg = e2e.make_config(dict(C.SHAPES["llama3.1-8b"], B=416, name="llama3.1-8b-B416"), "fp8-e4m3", (1, 4), 4)
    rec = C.report(cfg)
    assert rec["rows_per_subarray"] == 512 and rec["feasible"] and rec["B_max"] == 416
    assert C.capacity_batch("llama3.1-8b", "fp8-e4m3", (1, 4)) == 416
    old = e2e.make_config("llama3.1-8b", "fp8-e4m3", (4, 8), 1, rows_per_subarray=1024)
    assert "geometry" not in old and C.report(old)["rows_per_subarray"] == 1024
    assert C.report(dict(old, shape="custom", shape_dims=dict(old["shape_dims"]))) is None
    row = e2e.capacity_columns(cfg)
    assert row["capacity.feasible"] and row["capacity.B_max"] == 416
    with pytest.raises(KeyError):
        e2e.make_config("llama3.1-8b", capacity=dict(bogus=1))
