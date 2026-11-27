"""WU4.1/WU4.3: host model, metric formulas on synthetic stats, baseline plan, config keys."""
import math

import pytest

from tools.pud_du_generator import e2e, host_model, metrics, simulate
from tools.pud_du_generator.shapes import SHAPES
from tools.pud_du_generator.simulate import workload_for

TCK = 833


# ---- host model (H §5, §8; refinements H §10) --------------------------------------
def _comps(components):
    return {(c["phase"], c["component"]): c for c in components}


def test_defaults_are_labeled_and_overridable():
    p = host_model.host_params()
    assert (p["c_sys"], p["eta_mem"], p["bw_peak_gbps"], p["w_bytes"]) == (8, 0.85, 19.2, 1)
    assert (p["p_idle_w"], p["p_active_w"]) == (50.0, 150.0)
    assert (p["host_overlap"], p["baseline_compute"], p["gemv_compute_bound"], p["transposition"]) == (
        "sum", "measured", "off", "ideal")
    assert p["host_dispatch_ns"] == 15000.0 and p["host_rate_scale"] == 1.0
    table = host_model.assumption_table(p)
    assert all(entry["label"] in ("[A]", "[P]", "[U]", "[M]") for entry in table.values())
    assert table["eta_mem"]["label"] == "[A]" and table["rate_acc_score_e4m3"]["label"] == "[M]"
    assert all(table[n]["label"] == "[M]" for n in table if n.startswith("rate_") or n == "host_dispatch_ns")
    assert all("summary.csv" in table[n]["source"] for n in table if table[n]["label"] == "[M]")
    assert host_model.host_params(dict(eta_mem=0.5))["eta_mem"] == 0.5
    with pytest.raises(KeyError):
        host_model.host_params(dict(eta=1))
    with pytest.raises(KeyError):
        host_model.host_params(dict(host_accumulate_rate=1024))  # phase-5 name, replaced
    for bad in (dict(eta_mem=0), dict(baseline_compute="roofline"), dict(host_overlap="min"),
                dict(transposition="dtu"), dict(gemv_compute_bound="yes"), dict(host_dispatch_ns=-1),
                dict(host_rate_scale=-0.5)):
        with pytest.raises(ValueError):
            host_model.host_params(bad)


def test_measured_defaults_match_derivation():
    from experiments.host_kernels.derive_params import c_hi_rates, derive, sig3
    derived = derive()
    for name, value in derived.items():
        if name == "dispatch_spin_ns":
            assert host_model.DISPATCH_SPIN_NS == sig3(value)
            continue
        assert host_model.HOST_DEFAULTS[name][0] == sig3(value), name
    measured = {n for n, e in host_model.HOST_DEFAULTS.items() if e[2] == "[M]"}
    assert measured == set(derived) - {"dispatch_spin_ns"}
    for name, value in c_hi_rates().items():
        term, fmt = name.rsplit("_", 1)
        assert host_model.C_HI_DIAGNOSTIC[term][fmt] == sig3(value), name


# Phase-5 host cycles (tCK 833 ps) of the assumed model, recorded from MODEL_VERSION phase5-2 before the
# calibration: {(shape, format, (d,u)): [qkv_weights, score_accumulation, softmax_elementwise,
# context_accumulation, projection_weights]} and the processor-only components.
PHASE5_PUD = {
    ("llama3.1-8b", "fp8-e4m3", (4, 8)): [236217, 38109, 0, 39261, 154265],
    ("llama3.1-8b", "fp8-e4m3", (1, 4)): [236217, 156121, 0, 157273, 154265],
    ("gpt3-6.7b", "int8", (2, 2)): [463998, 19362, 0, 19650, 154265],
    ("llama3.1-70b", "fp8-e5m2", (1, 4)): [780962, 312241, 0, 314546, 617057],
}
PHASE5_BASELINE = {"gpt3-6.7b": [463998, 0, 0, 0, 154265], "llama3.1-8b": [236217, 0, 0, 0, 154265],
                   "llama3.1-70b": [780962, 0, 0, 0, 617057]}


def test_legacy_parameters_reproduce_phase5_host_model():
    names = ["qkv_weights", "score_accumulation", "softmax_elementwise", "context_accumulation",
             "projection_weights"]
    for (shape, fmt, du), want in PHASE5_PUD.items():
        p = host_model.host_params(host_model.legacy_overrides(fmt))
        config = e2e.make_config(shape, fmt, du, 1, host=host_model.legacy_overrides(fmt))
        w = e2e.build_workload(config)
        comps = host_model.pud_host_components(SHAPES[shape], w.layout, p, TCK)
        by = {c["component"]: c["cycles"] for c in comps}
        assert [by[n] for n in names] == want, (shape, fmt, du)
        assert by["dispatch"] == 0 and len(comps) == 8  # 3 zero dispatch components, nothing else
        phase5 = dict(host_qkv=want[0], host_softmax=want[1] + want[2], host_proj=want[3] + want[4])
        assert host_model.phase_cycles(comps) == phase5
    bnames = ["qkv_weights", "score_mac", "softmax_elementwise", "context_mac", "projection_weights"]
    for shape, want in PHASE5_BASELINE.items():
        s = SHAPES[shape]
        p = host_model.host_params(host_model.legacy_overrides("fp8-e4m3"))
        comps = host_model.baseline_host_components(s, s["L"], s["G"], 16, p, TCK, fmt="fp8-e4m3")
        by = {c["component"]: c["cycles"] for c in comps}
        assert [by[n] for n in bnames] == want


def test_llama_host_bytes_and_cycles_by_hand():
    p = host_model.host_params()
    shape = SHAPES["llama3.1-8b"]
    b = host_model.host_bytes(shape, p)
    # h = 8/8 = 1 KV head per channel, G = 4.
    assert b["qkv_weights"] == 4096 * 6 * 128 and b["qkv_input"] == 16 * 4096
    assert b["projection"] == 4 * 128 * 4096
    w = workload_for("fp8-e4m3", 4, 8, shape="llama3.1-8b")
    comps = _comps(host_model.pud_host_components(shape, w.layout, p, TCK))
    qkv_ns = (4096 * 6 * 128 + 16 * 4096) / (0.85 * 19.2)
    assert comps["host_qkv", "qkv_weights"]["ns"] == pytest.approx(qkv_ns)
    assert comps["host_qkv", "qkv_weights"]["cycles"] == math.ceil(qkv_ns * 1000 / TCK)
    adds = w.layout.host_adds()
    assert adds["score"] == 16 * 4 * 2048 * 31 and adds["context"] == 16 * 4 * 128 * 511
    # Calibrated E4M3 rates (adds/ns per socket), one dispatch per host phase.
    assert comps["host_softmax", "score_accumulation"]["ns"] == pytest.approx(adds["score"] * 8 / 779.0)
    assert comps["host_proj", "context_accumulation"]["ns"] == pytest.approx(adds["context"] * 8 / 842.0)
    assert comps["host_softmax", "softmax_elementwise"]["ns"] == pytest.approx(16 * 4 * 2048 * 8 / 201.0)
    for phase in ("host_qkv", "host_softmax", "host_proj"):
        assert comps[phase, "dispatch"]["ns"] == 15000.0 and comps[phase, "dispatch"]["kind"] == "dispatch"
    cycles = host_model.phase_cycles(comps.values())
    assert cycles["host_softmax"] == sum(comps["host_softmax", n]["cycles"]
                                         for n in ("dispatch", "score_accumulation", "softmax_elementwise"))
    assert cycles["host_proj"] == sum(comps["host_proj", n]["cycles"]
                                      for n in ("dispatch", "context_accumulation", "projection_weights"))
    by_kind = host_model.ns_by_kind(comps.values(), TCK)
    assert by_kind["dispatch"] == pytest.approx(3 * math.ceil(15000 * 1000 / TCK) * TCK / 1000)
    # The accumulation term grows as d shrinks (the k / (d,u) trade-off the sweep studies).
    small = workload_for("fp8-e4m3", 1, 8, 1, 8, shape="llama3.1-8b", k=4)
    assert small.layout.host_adds()["total"] > 3 * adds["total"]


def test_rates_are_format_keyed_scaled_and_disabled():
    shape = SHAPES["llama3.1-8b"]
    w8 = workload_for("int8", 2, 2, L=16, G=1, n_inst=2)
    p = host_model.host_params()
    c = _comps(host_model.pud_host_components(shape, w8.layout, p, TCK))
    adds = w8.layout.host_adds()
    assert c["host_softmax", "score_accumulation"]["ns"] == pytest.approx(adds["score"] * 8 / 2250.0)
    assert c["host_proj", "context_accumulation"]["ns"] == pytest.approx(adds["context"] * 8 / 2880.0)
    assert c["host_softmax", "softmax_elementwise"]["ns"] == pytest.approx(2 * 16 * 8 / 209.0)
    w5 = workload_for("fp8-e5m2", 2, 2, L=16, G=1, n_inst=2)
    c5 = _comps(host_model.pud_host_components(shape, w5.layout, p, TCK))
    assert c5["host_softmax", "score_accumulation"]["ns"] == pytest.approx(w5.layout.host_adds()["score"] * 8 / 781.0)
    # host_rate_scale multiplies every rate; 0 disables every compute term but not the dispatch.
    half = _comps(host_model.pud_host_components(shape, w8.layout, host_model.host_params(dict(host_rate_scale=0.5)),
                                                 TCK))
    assert half["host_softmax", "score_accumulation"]["ns"] == pytest.approx(
        2 * c["host_softmax", "score_accumulation"]["ns"])
    zero = _comps(host_model.pud_host_components(shape, w8.layout, host_model.host_params(dict(host_rate_scale=0)),
                                                 TCK))
    assert all(zero[k]["cycles"] == 0 for k in zero if zero[k]["kind"] in ("accumulation", "elementwise"))
    assert zero["host_proj", "dispatch"]["ns"] == 15000.0 and zero["host_proj", "context_accumulation"]["adds"] == 0
    # A single rate set to 0 disables its term; dispatch 0 removes the per-phase constant.
    off = host_model.host_params(dict(rate_acc_context_int8=0, host_dispatch_ns=0))
    co = _comps(host_model.pud_host_components(shape, w8.layout, off, TCK))
    assert co["host_proj", "context_accumulation"]["cycles"] == 0 and co["host_proj", "dispatch"]["cycles"] == 0
    assert co["host_softmax", "score_accumulation"]["cycles"] == c["host_softmax", "score_accumulation"]["cycles"]
    assert host_model.ns_to_cycles(0.833, 833) == 1 and host_model.ns_to_cycles(0.834, 833) == 2


def test_max_overlap_charges_excess_plus_tail():
    shape = SHAPES["llama3.1-8b"]
    w = workload_for("fp8-e4m3", 1, 4, shape="llama3.1-8b")
    adds = w.layout.host_adds()
    p = host_model.host_params(dict(host_overlap="max"))
    tails = dict(score=0.01, context=0.02)
    full_s = adds["score"] * 8 / 779.0
    full_c = adds["context"] * 8 / 842.0
    # M (cycles) far above C: only the tail is charged.
    hidden = _comps(host_model.pud_host_components(shape, w.layout, p, TCK, overlap=dict(score=1e9, context=1e9),
                                                   tails=tails))
    s = hidden["host_softmax", "score_accumulation"]
    assert s["ns"] == pytest.approx(0.01 * full_s) and s["compute_ns"] == pytest.approx(full_s)
    assert s["hidden_ns"] == pytest.approx(0.99 * full_s)
    # M below C - tail: max(C - tail, M) + tail - M = C - M.
    m_cyc = 1000
    exposed = _comps(host_model.pud_host_components(shape, w.layout, p, TCK, overlap=dict(score=m_cyc, context=0),
                                                    tails=tails))
    assert exposed["host_softmax", "score_accumulation"]["ns"] == pytest.approx(full_s - m_cyc * TCK / 1000)
    assert exposed["host_proj", "context_accumulation"]["ns"] == pytest.approx(full_c)  # M = 0: nothing hidden
    # max never charges more than sum (the tail is part of C, not added to it).
    huge_tail = _comps(host_model.pud_host_components(shape, w.layout, p, TCK, overlap=dict(score=10, context=10),
                                                      tails=dict(score=0.5, context=0.5)))
    assert huge_tail["host_softmax", "score_accumulation"]["ns"] <= full_s
    # Serial terms are identical under both rules.
    summed = _comps(host_model.pud_host_components(shape, w.layout, host_model.host_params(), TCK))
    for key in (("host_softmax", "softmax_elementwise"), ("host_qkv", "qkv_weights"), ("host_proj", "dispatch")):
        assert exposed[key]["cycles"] == summed[key]["cycles"]
    assert summed["host_softmax", "score_accumulation"]["ns"] == pytest.approx(full_s)
    with pytest.raises(ValueError, match="max"):
        host_model.pud_host_components(shape, w.layout, p, TCK)


def test_baseline_compute_modes():
    shape = SHAPES["llama3.1-8b"]
    macs = 16 * 4 * 2048 * 128

    def comps(fmt, G=4, **over):
        return _comps(host_model.baseline_host_components(shape, 2048, G, 16, host_model.host_params(over), TCK,
                                                          fmt=fmt))
    m = comps("int8")
    assert m["host_softmax", "score_mac"]["ns"] == pytest.approx(macs * 8 / 9120.0)
    assert m["host_proj", "context_mac"]["ns"] == pytest.approx(macs * 8 / 10400.0)
    assert m["host_softmax", "softmax_elementwise"]["ns"] == pytest.approx(16 * 4 * 2048 * 8 / 209.0)
    assert comps("fp8-e4m3", G=1)["host_softmax", "score_mac"]["ns"] == pytest.approx(macs / 4 * 8 / 1250.0)
    assert comps("fp8-e5m2", G=8)["host_proj", "context_mac"]["ns"] == pytest.approx(2 * macs * 8 / 4550.0)
    # Unmeasured G: the next measured G above it (G = 2 -> the G = 4 rate).
    assert host_model.baseline_rate(host_model.host_params(), "score", "int8", 2) == 9120.0
    assert host_model.baseline_rate(host_model.host_params(), "score", "int8", 16) == 10200.0
    naive = comps("fp8-e4m3", baseline_compute="naive")
    assert naive["host_softmax", "score_mac"]["ns"] == pytest.approx(macs * 8 / 82.5)
    assert naive["host_proj", "context_mac"]["ns"] == pytest.approx(macs * 8 / 55.7)
    none = comps("int8", baseline_compute="none")
    assert none["host_softmax", "score_mac"]["cycles"] == none["host_proj", "context_mac"]["cycles"] == 0
    assert none["host_softmax", "dispatch"]["ns"] == 15000.0  # same dispatch rule as the PuD step
    diag = host_model.c_hi_diagnostic(m.values(), "int8", host_model.host_params())
    assert diag["score_mac"] == pytest.approx(macs * 8 / 468.0)


def test_gemv_compute_bound_and_transposition():
    shape = SHAPES["gpt3-6.7b"]
    w = workload_for("int8", 2, 2, shape="gpt3-6.7b")
    macs = host_model.gemv_macs(shape, host_model.host_params())
    assert macs["qkv"] == 4 * 4096 * 96 * 128 / 8 and macs["projection"] == 4 * 32 * 128 * 4096 / 8
    on = _comps(host_model.pud_host_components(shape, w.layout, host_model.host_params(dict(gemv_compute_bound="on")),
                                               TCK))
    comp = macs["qkv"] * 8 / 14600.0
    assert on["host_qkv", "qkv_compute_bound"]["ns"] == pytest.approx(comp)
    assert on["host_qkv", "qkv_compute_bound"]["kind"] == "gemv_compute"
    mem = on["host_qkv", "qkv_weights"]["ns"]
    assert comp < mem  # the GEMV stays memory-bound
    mx = _comps(host_model.pud_host_components(
        shape, w.layout, host_model.host_params(dict(gemv_compute_bound="on", host_overlap="max")), TCK,
        overlap=dict(score=0, context=0), tails=dict(score=0, context=0)))
    assert mx["host_qkv", "qkv_compute_bound"]["ns"] == 0.0  # max(mem, comp) = mem
    fp8 = workload_for("fp8-e4m3", 2, 2, shape="gpt3-6.7b")
    on8 = _comps(host_model.pud_host_components(shape, fp8.layout,
                                                host_model.host_params(dict(gemv_compute_bound="on")), TCK))
    assert on8["host_proj", "projection_compute_bound"]["ns"] == pytest.approx(macs["projection"] * 8 / 7430.0)
    # CPU transposition (V -> H) of the read-back only, one dispatch per transpose phase.
    ctx = e2e.host_context(w)
    assert set(ctx["transposes"]) == {"transpose_rd_score_ps_0", "transpose_rd_context_ps_0"}
    tp = host_model.host_params(dict(transposition="cpu_v2h"))
    c = _comps(host_model.pud_host_components(shape, w.layout, tp, TCK, transposes=ctx["transposes"]))
    nbytes = ctx["transposes"]["transpose_rd_score_ps_0"]
    assert c["transpose_rd_score_ps_0", "transpose"]["ns"] == pytest.approx(nbytes * 8 / 518.0)
    assert c["transpose_rd_score_ps_0", "dispatch"]["ns"] == 15000.0
    assert not any(k[0].startswith("transpose_wr") for k in c)
    with pytest.raises(ValueError, match="transpose"):
        host_model.pud_host_components(shape, w.layout, tp, TCK)


def test_tail_fractions_from_the_phase_plan():
    w = workload_for("fp8-e4m3", 1, 4, shape="llama3.1-8b")
    ctx = e2e.host_context(w)
    assert ctx["rd_labels"]["score"] == [f"rd_score_ps_{g}" for g in range(4)]
    last = [p for p in w.phases if p.label == "rd_score_ps_3"][0]
    chains = last.chains(w.layout)
    total = sum(r.count for recs in chains.values() for r in recs)
    want = sum(recs[-1].count for recs in chains.values()) / total / 4
    assert ctx["tails"]["score"] == pytest.approx(want) and 0 < want < 0.25
    plan = e2e._BaselinePlan(e2e.make_config("llama3.1-8b"))
    t = plan.tails()
    # 16 instances * 2048 * 128 B of K = 512 rows over 16 Banks: the last row of each Bank = 16/512.
    assert t["score"] == pytest.approx(16 / 512) and t["context"] == pytest.approx(16 / 512)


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
                   dict(host=dict(eta_mem=0.8)), dict(refresh=False), dict(trace_window_ck=128),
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
    assert "energy_nj.categories.rd" not in row and row["host.eta_mem"] == 0.85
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


def test_activation_window_controller_options():
    a = e2e.make_config("gpt3-6.7b")
    b = e2e.make_config("gpt3-6.7b", controller=dict(pud_activation_window="exempt", pud_activation_k_exponent=1,
                                                     pud_activation_weights="1,1,1,1,0,0"))
    assert a == b and "controller" not in b and e2e.config_key(a) == e2e.config_key(b)
    c = e2e.make_config("gpt3-6.7b", controller=dict(pud_activation_window="primitive_strict"))
    assert c["controller"] == {"pud_activation_window": "primitive_strict"}
    d = e2e.make_config("gpt3-6.7b", controller=dict(pud_activation_window="primitive", pud_activation_k_exponent=0.5))
    assert d["controller"] == {"pud_activation_window": "primitive", "pud_activation_k_exponent": 0.5}
    assert len({e2e.config_key(x) for x in (a, c, d)}) == 3
    with pytest.raises(ValueError):
        e2e.make_config("gpt3-6.7b", controller=dict(pud_activation_window=""))
    with pytest.raises(ValueError):
        e2e.make_config("gpt3-6.7b", controller=dict(pud_activation_k_exponent=-1))
    # The override reaches the controller configuration of the simulation.
    workload = e2e.build_workload(e2e.make_config("gpt3-6.7b", L=64, n_inst=1, du=(1, 1)))
    _, memory, _ = simulate.simulation_config("t.pud", workload.layout, controller_params=c["controller"])
    assert memory["controllers"][0]["pud_activation_window"] == "primitive_strict"


def test_activation_window_strict_e2e_is_tfaw_bound(tmp_path):
    """Case B (primitive_strict) never starts more than four subarray-primitives per tFAW window."""
    import numpy as np
    from experiments.pud_peak_power import windows as W
    config = e2e.make_config("gpt3-6.7b", L=64, n_inst=128, du=(1, 1), k=1, refresh=False,
                             controller=dict(pud_activation_window="primitive_strict"))
    workload = e2e.build_workload(config)
    assert len({rs.flat_bank for rs in workload.layout.row_sets}) == 16
    out = tmp_path / "sim"
    simulate.run(workload, out, host_cycles={}, refresh=False, command_trace=True,
                 controller_params=config["controller"])
    starts = np.array(sorted(clk for clk, cmd, _, _, typ in W.load_trace(out / "commands.csv.ch0")
                             if cmd in ("ACT_PUD_OC", "ACT_PUD_S_OC")))
    assert len(starts) > 8
    assert max(np.searchsorted(starts, s + 26, side="left") - i for i, s in enumerate(starts)) <= 4
