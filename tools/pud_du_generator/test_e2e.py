"""WU4.1/WU4.3: host model, metric formulas on synthetic stats, baseline plan, config keys."""
import math

import pytest

from tools.pud_du_generator import e2e, host_model, metrics
from tools.pud_du_generator.shapes import SHAPES
from tools.pud_du_generator.simulate import workload_for

TCK = 833


# ---- host model: AttAcc's layer formulas (H §5) --------------------------------------
def _comps(components):
    return {(c["phase"], c["component"]): c for c in components}


def test_defaults_follow_attacc_and_are_overridable():
    p = host_model.host_params()
    assert (p["max_compute_util"], p["max_off_mem_bw_util"]) == (0.8, 0.85)  # AttAcc config.py:4-5
    assert (p["c_sys"], p["bw_peak_gbps"], p["dbyte"], p["peak_tflops"]) == (8, 19.2, 1, 12.288)
    assert (p["p_idle_w"], p["p_active_w"]) == (50.0, 150.0)
    table = host_model.assumption_table(p)
    assert table["max_compute_util"]["label"] == "[AttAcc]" and "config.py:4" in table["max_compute_util"]["source"]
    assert all(entry["label"] in ("[A]", "[P]", "[AttAcc]") for entry in table.values())
    assert host_model.host_params(dict(peak_tflops=6.0))["peak_tflops"] == 6.0
    for bad in (dict(eta_mem=0.85), dict(host_overlap="sum"), dict(host_dispatch_ns=15000)):
        with pytest.raises(KeyError):  # the calibrated-model parameters are gone
            host_model.host_params(bad)
    for bad in (dict(peak_tflops=0), dict(bw_peak_gbps=-1), dict(p_idle_w=-1)):
        with pytest.raises(ValueError):
            host_model.host_params(bad)


# Golden values computed with AttAcc's own xPU (src/devices.py, c600051, DeviceType.CPU) for a device with
# the default parameters (1 device, 32 cores, 12.288 TFLOPS, 153.6 GB/s, L1 48 KiB, L2 128 MiB, L2 BW inf,
# W8A8): (type, m, n, k, numOp) -> (exec ns, off-chip bytes).
ATTACC_GOLDEN = {
    ("FC", 96, 12288, 4096, 1): (491520.0, 51904512),
    ("FC", 384, 6144, 4096, 1): (983040.0, 29097984),
    ("FC", 16, 4096, 4096, 1): (129505.882, 16908288),
    ("FC", 384, 4096, 4096, 1): (655360.0, 19922944),
    ("MATMUL", 4, 2048, 128, 3072): (6372894.118, 832045056),
    ("MATMUL", 1, 128, 2048, 3072): (6219294.118, 811991040),
    ("MATMUL", 4, 128, 2048, 128): (265537.255, 34668544),
}


def test_layer_formula_reproduces_attacc_source():
    p = host_model.host_params()
    for (kind, m, n, k, op), (ns, nbytes) in ATTACC_GOLDEN.items():
        traffic = host_model.gemm_traffic(kind, m, n, k, op, p)
        assert sum(traffic) == nbytes
        t = max(host_model.compute_ns(2 * m * n * k * op, p), host_model.socket_memory_ns(nbytes, p))
        assert t == pytest.approx(ns, rel=1e-8)
    # SOFTMAX (devices.py:109-114, model.py:37-38): 5 FLOPs and L B in + L B out per query.
    sm = host_model.softmax_layer("x", 3072 * 4, 2048, p, TCK)
    assert sm["ns"] == pytest.approx(385505.882, rel=1e-8) and sm["bound"] == "memory"
    assert sm["flops"] == 5 * 3072 * 4 * 2048 and sm["off_bytes"] == 2 * 3072 * 4 * 2048


def test_llama_pud_host_layers_by_hand():
    p = host_model.host_params()
    shape = SHAPES["llama3.1-8b"]
    w = workload_for("fp8-e4m3", 4, 8, shape="llama3.1-8b")
    ctx = e2e.host_context(w)
    assert ctx["read_bytes"]["score"] == 16 * 4 * 2048 * 128 // 4 and ctx["rd_labels"]["score"][0] == "rd_score_ps_0"
    comps = _comps(host_model.pud_host_components(shape, w.layout, p, TCK, read_bytes=ctx["read_bytes"]))
    peak = 12.288e3 * 0.8 * 2  # FLOP/ns: AttAcc doubles the 16-bit peak for 1-byte data
    bw = 0.85 * 19.2 * 8       # B/ns per socket
    qkv = comps["host_qkv", "qkv"]
    traffic = 16 * 4096 + 6144 * 4096 + 16 * 6144  # whole-matrix L2 tile: input, weights, output
    assert qkv["off_bytes"] == traffic
    assert qkv["ns"] == pytest.approx(max(2 * 16 * 4096 * 6144 / peak, traffic / bw))
    # Score accumulation: its partial-sum input is the simulated RD; before the first simulation only the
    # analytical output (one byte per score) is charged; with a short RD the compute excess is charged.
    acc = comps["host_softmax", "score_accumulation"]
    adds = w.layout.host_adds()["score"] * 8
    out = 16 * 8 * 4 * 2048
    assert acc["simulated_bytes"] == ctx["read_bytes"]["score"] * 8 and acc["off_bytes"] == acc["simulated_bytes"] + out
    assert acc["ns"] == pytest.approx(out / bw) and acc["compute_ns"] == pytest.approx(adds / peak)
    short = _comps(host_model.pud_host_components(shape, w.layout, p, TCK, read_bytes=ctx["read_bytes"],
                                                  overlap=dict(score=1, context=1)))
    assert short["host_softmax", "score_accumulation"]["ns"] == pytest.approx(
        max(adds / peak - TCK / 1000, out / bw))
    sm = comps["host_softmax", "softmax"]
    assert sm["ns"] == pytest.approx(max(5 * 16 * 8 * 4 * 2048 / peak, 2 * 16 * 8 * 4 * 2048 / bw))
    cycles = host_model.phase_cycles(comps.values())
    assert cycles["host_softmax"] == acc["cycles"] + sm["cycles"]
    assert set(cycles) == {"host_qkv", "host_softmax", "host_proj"}
    assert host_model.ns_to_cycles(0.833, 833) == 1 and host_model.ns_to_cycles(0.834, 833) == 2


def test_baseline_layers_use_attacc_matmul_with_simulated_kv():
    p = host_model.host_params()
    shape = SHAPES["llama3.1-8b"]
    peak = 12.288e3 * 0.8 * 2
    bw = 0.85 * 19.2 * 8
    comps = _comps(host_model.baseline_host_components(shape, 2048, 4, 16, p, TCK))
    s = comps["host_softmax", "score_mac"]
    traffic = host_model.gemm_traffic("MATMUL", 4, 2048, 128, 128, p)
    assert s["simulated_bytes"] == 128 * 2048 * 128 == traffic[1]  # K, streamed by rd_k
    assert s["off_bytes"] == sum(traffic)
    assert s["ns"] == pytest.approx((sum(traffic) - s["simulated_bytes"]) / bw)
    exposed = _comps(host_model.baseline_host_components(shape, 2048, 4, 16, p, TCK, overlap=dict(score=0, context=0)))
    assert exposed["host_softmax", "score_mac"]["ns"] == pytest.approx(
        max(2 * 4 * 2048 * 128 * 128 / peak, (sum(traffic) - s["simulated_bytes"]) / bw))
    c = comps["host_proj", "context_mac"]
    assert c["simulated_bytes"] == 128 * 128 * 2048  # V, streamed by rd_v
    pud = _comps(host_model.pud_host_components(shape, workload_for("fp8-e4m3", 4, 8, shape="llama3.1-8b").layout,
                                                p, TCK, read_bytes=dict(score=1, context=1)))
    for key in (("host_qkv", "qkv"), ("host_proj", "proj"), ("host_softmax", "softmax")):
        assert comps[key]["cycles"] == pud[key]["cycles"]  # shared layers are identical in both systems


def test_host_energy_formula():
    p = host_model.host_params()
    assert host_model.host_energy_nj(1000.0, 400.0, p) == pytest.approx((50 * 1000 + 100 * 400) / 8)


# ---- metrics on synthetic stats --------------------------------------------------------
def _record(cycles, counts, energy, upper=None, trace_peak=1000.0):
    upper = upper or energy
    total = sum(energy.values())
    return dict(
        tck_ps=TCK, cycles=cycles, chips=8, command_counts=counts, energy_nj=energy,
        energy_upper_nj=upper,
        totals_nj=dict(total=total, total_upper=sum(upper.values()), dynamic_comparable=0.0,
                       dynamic_comparable_upper=0.0),
        constants=dict(chips=dict(value=8), io_energy_pj_per_bit=dict(value=11.3), vdd=dict(value=1.2),
                       vpp=dict(value=2.5), idd0=dict(value=55), ipp0=dict(value=3), idd2n=dict(value=39),
                       idd3n=dict(value=47), ipp3n=dict(value=4.5), idd4r=dict(value=147),
                       idd4w=dict(value=181), idd5r=dict(value=49)),
        derived={k: dict(value=v) for k, v in dict(nRAS=39, nRP=16, nRC=55, nBL=4, nREFI=9364, nRFC=433,
                                                    nFAW=26).items()},
        banks_per_rank=16,
        peak_power_mw={"tFAW": dict(window_ck=26, full_window=True, total=trace_peak, total_upper=trace_peak,
                                    dynamic=trace_peak / 2, dynamic_upper=trace_peak / 2, start_cycle=5)},
        envelopes_mw=dict(tfaw=1380.0, idd7=2508.8))


ENERGY = dict(conventional_act=1.0, conventional_pre=2.0, rd=3.0, wr=4.0, io=5.0, ref=6.0,
              pud_wordline=7.0, pud_sense=8.0, pud_n=9.0, pud_pre=10.0, background_active=11.0,
              background_precharged=12.0, background_salp_extra=13.0)


def _synthetic():
    # host(100) -> wr(50) -> pud(200) -> rd(50) -> host(100); 500 cycles.
    phases = [dict(id=0, label="host_qkv", kind="host", bytes=0, bursts=0, host_cycles=100),
              dict(id=1, label="wr_x", kind="wr", bytes=640, bursts=10, host_cycles=0),
              dict(id=2, label="pud_score_0", kind="pud", bytes=0, bursts=0, host_cycles=0),
              dict(id=3, label="rd_x", kind="rd", bytes=1280, bursts=20, host_cycles=0),
              dict(id=4, label="host_softmax", kind="host", bytes=0, bursts=0, host_cycles=100)]
    stats = dict(frontend=dict(phase_ids=[0, 1, 2, 3, 4], phase_start_cycles=[0, 100, 150, 350, 400],
                               phase_end_cycles=[100, 150, 350, 400, 500],
                               host_reads_completed=20, host_writes_completed=10),
                 memory_system=dict(controller=dict(cycles=500)))
    # Windows of 100 ticks: [s-1, s-1+100).
    rows = [dict(start_cycle=1 + 100 * i, cycles=100, dynamic_nj=10.0 * (i + 1), dynamic_upper_nj=20.0 * (i + 1),
                 background_nj=1.0, refresh_nj=0.0, io_nj=0.5, commands=40.0) for i in range(5)]
    comps = [dict(phase="host_qkv", component="qkv_weights", kind="memory", cycles=100, ns=83.3),
             dict(phase="host_softmax", component="score_accumulation", kind="accumulation", cycles=30, ns=25.0),
             dict(phase="host_softmax", component="softmax_elementwise", kind="elementwise", cycles=70, ns=58.0)]
    counts = {"ACT": {"1": 50}, "RD": {"1": 20}, "WR": {"1": 10}, "ACT_PUD": {"1": 120}}
    return phases, stats, _record(500, counts, ENERGY), rows, comps


def test_step_metrics_synthetic_by_hand():
    phases, stats, record, rows, comps = _synthetic()
    p = host_model.host_params()
    m = metrics.step_metrics(phases, stats, record, rows, comps, dict(core=1e6, layer=2e6, batch=16), 8192, p)
    b = m["latency"]["breakdown_cycles"]
    assert b == dict(host_compute=170, host_accumulation=30, write_transfer=50, pud_score=200, pud_context=0,
                     read_transfer=50, transpose=0)
    t = 500 * 0.833
    assert m["latency"]["ns"] == pytest.approx(t)
    assert m["latency"]["host_active_ns"] == pytest.approx(300 * 0.833)  # host + wr + rd
    e = m["energy_nj"]
    assert e["pud_dynamic"] == 34 and e["conventional"] == 10 and e["background"] == 36
    assert e["io"] == 5 and e["refresh"] == 6 and e["dram_total"] == sum(ENERGY.values())
    host = (50 * t + 100 * 300 * 0.833) / 8
    assert e["host"] == pytest.approx(host)
    assert e["scopes"]["core_with_host"] == pytest.approx(sum(ENERGY.values()) + host)
    assert e["scopes"]["layer"] == pytest.approx(sum(ENERGY.values()) + e["host_traffic_dram_analytical"])
    assert m["flops_per_j"]["core"] == pytest.approx(1e6 / (sum(ENERGY.values()) * 1e-9))
    assert m["flops_per_j"]["layer_with_host"] == pytest.approx(2e6 / (e["scopes"]["layer_with_host"] * 1e-9))
    assert m["throughput"]["core_flops_per_s_system"] == pytest.approx(8e6 / (t * 1e-9))
    assert m["throughput"]["tokens_per_s"] == pytest.approx(16 / (t * 1e-9))
    assert m["power"]["dimm_average_mw"] == pytest.approx(sum(ENERGY.values()) / t * 1000)
    peak = m["power"]["peak"]["tFAW"]
    assert peak["system_w"] == pytest.approx(8 * 1.0 + 150) and peak["vs_tfaw_envelope"] == pytest.approx(1000 / 1380)
    assert m["bus"]["commands"] == 200 and m["bus"]["utilization"] == pytest.approx(0.4)
    # Per-phase attribution: window 1 (ticks 100..199) splits 50/50 between wr and pud.
    by = {ph["label"]: ph for ph in m["phases"]}
    assert by["wr_x"]["commands"] == pytest.approx(20.0) and by["wr_x"]["bus_utilization"] == pytest.approx(0.4)
    # pud spans ticks [150, 350): half of window 1 (20), all of window 2 (30), half of window 3 (40).
    assert by["pud_score_0"]["energy_nj"]["dynamic"] == pytest.approx(10 + 30 + 20)
    assert sum(ph["commands"] for ph in m["phases"]) == pytest.approx(200)
    assert sum(ph["energy_nj"]["dynamic"] for ph in m["phases"]) == pytest.approx(150)
    assert m["cross_check"]["transfer_ns"] == pytest.approx(1920 / 19.2)
    assert m["cross_check"]["total_ns"] == pytest.approx((200 + 200) * 0.833 + 100)
    assert m["data_movement"]["charged_bytes"] == 64 * 30 and m["data_movement"]["simulated_bytes"] == 1920
    assert not m["bus"]["flagged"]


def test_step_metrics_processor_only_and_flags():
    phases, stats, record, rows, comps = _synthetic()
    rows[2]["commands"] = 150.0  # pud phase: (20 + 150 + 20) / 200 > 0.7
    p = host_model.host_params()
    m = metrics.step_metrics(phases, stats, record, rows, comps, dict(core=1.0, layer=None), 0, p,
                             processor_only=True)
    assert m["latency"]["host_active_ns"] == pytest.approx(500 * 0.833)
    assert m["bus"]["flagged"] and m["flops_per_j"]["layer"] is None


def test_step_metrics_rejects_inconsistent_inputs():
    phases, stats, record, rows, comps = _synthetic()
    p = host_model.host_params()
    bad = [dict(ph) for ph in phases]
    bad[0]["host_cycles"] = 99
    with pytest.raises(ValueError, match="host phase"):
        metrics.step_metrics(bad, stats, record, rows, comps, dict(core=1, layer=1), 0, p)
    record["cycles"] = 499
    with pytest.raises(ValueError, match="disagree"):
        metrics.step_metrics(phases, stats, record, rows, comps, dict(core=1, layer=1), 0, p)


def test_window_attribution_is_exact_proration():
    rows = [dict(start_cycle=1, cycles=10, commands=10.0, dynamic_nj=1.0, dynamic_upper_nj=1.0,
                 background_nj=1.0, refresh_nj=0.0, io_nj=0.0),
            dict(start_cycle=11, cycles=5, commands=5.0, dynamic_nj=1.0, dynamic_upper_nj=1.0,
                 background_nj=1.0, refresh_nj=0.0, io_nj=0.0)]
    out = metrics.attribute_windows(rows, [(0, 3), (3, 3), (3, 12), (12, 15)])
    assert [o["commands"] for o in out] == pytest.approx([3, 0, 7 + 2, 3])
    assert out[2]["boundary_commands"] == pytest.approx(9)


# ---- configuration and baseline plan -----------------------------------------------------
def test_config_key_covers_every_field():
    a = e2e.make_config("llama3.1-8b", "fp8-e4m3", (4, 8), 1)
    assert a["du"] == [4, 8, 4, 8] and a["sizes"] == dict(L=2048, G=4, n_inst=16) and a["overrides"] == {}
    keys = {e2e.config_key(a)}
    for change in (dict(k=2), dict(du=(8, 4)), dict(arith_variant="l3-ftz"), dict(fmt="int8"),
                   dict(host=dict(peak_tflops=6.0)), dict(refresh=False), dict(trace_window_ck=128),
                   dict(L=1024), dict(energy=dict(io_energy_pj_per_bit=5.5))):
        args = dict(shape="llama3.1-8b", fmt="fp8-e4m3", du=(4, 8), k=1)
        args.update(change)
        keys.add(e2e.config_key(e2e.make_config(**args)))
    assert len(keys) == 10
    assert e2e.config_key(a) == e2e.config_key(e2e.make_config("llama3.1-8b", du=(4, 8, 4, 8)))
    assert e2e.make_config("llama3.1-8b", arith_variant="l3-ftz")["optimized_add"] is True
    assert e2e.make_config("llama3.1-8b", optimized_add=True)["optimized_add"] is False  # l0 ignores it


def test_baseline_config_depends_on_format_not_du():
    a = e2e.make_config("llama3.1-8b", "fp8-e4m3", (4, 8), 1)
    assert e2e.baseline_config(a) == e2e.baseline_config(e2e.make_config("llama3.1-8b", "fp8-e4m3", (1, 4), 4))
    assert e2e.baseline_config(a) != e2e.baseline_config(e2e.make_config("llama3.1-8b", "int8", (4, 8), 1))
    assert "format" in e2e.baseline_config(a) and "du" not in e2e.baseline_config(a)


def test_baseline_plan_layout():
    config = e2e.make_config("llama3.1-8b")
    plan = e2e._BaselinePlan(config)
    phases = plan.phases(dict(host_qkv=7))
    assert [p["label"] for p in phases] == ["host_qkv", "wr_kv_append", "rd_k", "host_softmax", "rd_v",
                                            "host_proj"]
    kv = 16 * 2048 * 128
    by = {p["label"]: p for p in phases}
    assert by["rd_k"]["bytes"] == by["rd_v"]["bytes"] == kv and by["rd_k"]["bursts"] == kv // 64
    assert by["wr_kv_append"]["bursts"] == 2 * 16 * 2
    assert all(r[3] == 128 and r[2] == 0 for r in by["rd_k"]["records"])  # whole rows
    banks = [r[0] for r in by["rd_k"]["records"]]
    assert banks[:17] == list(range(16)) + [0]  # consecutive rows interleave over Banks
    assert by["host_qkv"]["host_cycles"] == 7
    text = plan.trace(phases)
    assert text.startswith("PUD_TRACE 3\n") and "HOST 7\n" in text and "RD 0 0 0 0 0 0 128\n" in text
    a = e2e.baseline_analytical(config)
    assert a["total_bytes"] == 2 * kv + 2 * 16 * 128 + host_model.host_bytes(SHAPES["llama3.1-8b"],
                                                                            config["host"])["total"]
    assert host_model.host_bytes(SHAPES["llama3.1-8b"], config["host"])["qkv"] == (
        16 * 4096 + 6144 * 4096 + 16 * 6144) / 8
    assert a["ns"] == pytest.approx(a["total_bytes"] / 19.2)


def test_prior_art_requests_match_trace_parse(tmp_path):
    from tools.pud_du_generator.trace import write_trace
    from tools.pud_energy import prior_art
    w = workload_for("fp8-e4m3", 2, 2, L=16, G=2, n_inst=2, k=2)
    write_trace(w, tmp_path / "t.pud")
    assert e2e.prior_art_requests(w) == prior_art.requests_from_pud_trace(tmp_path / "t.pud")


def test_flat_row_is_scalar_only():
    result = dict(key="x", config=e2e.make_config("llama3.1-8b"),
                  manifest=dict(variant="k1-prada", row_set_count=2, sequential_row_sets_per_bank=1,
                                host_adds=dict(total=5)),
                  latency=dict(ns=1.0, breakdown_ns=dict(pud_score=0.5), host_components=[1]),
                  energy_nj=dict(dram_total=2.0, categories=dict(rd=1)), prior_art=dict(total_nj=3.0),
                  assumptions=dict(host=host_model.assumption_table(host_model.host_params())))
    row = e2e.flat_row(result)
    assert row["latency.ns"] == 1.0 and row["latency.breakdown_ns.pud_score"] == 0.5
    assert "energy_nj.categories.rd" not in row and row["host.max_off_mem_bw_util"] == 0.85
    assert all(not isinstance(v, (dict, list)) for v in row.values())


# ---- Phase-5 sensitivity options ---------------------------------------------------------
def test_sensitivity_options_leave_default_configs_unchanged():
    a = e2e.make_config("llama3.1-8b")
    b = e2e.make_config("llama3.1-8b", transfer_order="instance",
                        controller=dict(pud_salp_local_edge_penalty=0))
    assert a == b and "transfer_order" not in a and "controller" not in a
    c = e2e.make_config("llama3.1-8b", transfer_order="row", controller=dict(pud_salp_local_edge_penalty=3))
    assert c["transfer_order"] == "row" and c["controller"] == {"pud_salp_local_edge_penalty": 3}
    assert len({e2e.config_key(x) for x in (a, c, e2e.make_config("llama3.1-8b", transfer_order="row"))}) == 3
    assert e2e.build_workload(c).layout.transfer_order == "row"
    with pytest.raises(KeyError):
        e2e.make_config("llama3.1-8b", controller=dict(nRCD=1))
    with pytest.raises(ValueError):
        e2e.make_config("llama3.1-8b", controller=dict(pud_salp_local_edge_penalty=-1))
