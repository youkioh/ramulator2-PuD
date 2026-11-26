"""WU4.3 smoke: one small e2e attention layer end to end (decision H §6-§8).

L = 64, G = 2, n_inst = 2, (2,2), k in {1, 2}, FP8 E4M3, on the llama3.1-8b
shape (its host weight bytes). Every reported metric is recomputed here
independently from the raw outputs (manifest, simulator stats, PuDEnergy
record and window trace) and the configuration.
"""
import csv
import json
import math
from pathlib import Path

import numpy as np
import pytest

from experiments.pud_e2e_attention import main as runner_main
from tools.pud_du_generator import e2e, host_model
from tools.pud_du_generator.simulate import run as simulate_run
from tools.pud_energy import oracle

SIZES = dict(L=64, G=2, n_inst=2)
REL = 1e-9


def _config(k, **extra):
    return e2e.make_config("llama3.1-8b", "fp8-e4m3", (2, 2), k, **SIZES, **extra)


@pytest.fixture(scope="module")
def root(tmp_path_factory):
    return tmp_path_factory.mktemp("e2e")


@pytest.fixture(scope="module", params=[1, 2])
def result(request, root):
    return e2e.compose(_config(request.param), root, predictor=True)


def _raw(result):
    d = Path(result["directory"]) / "sim"
    rows = list(csv.DictReader(open(d / "energy_trace.csv.ch0")))
    return (json.loads((d / "manifest.json").read_text()), json.loads((d / "stats.json").read_text()),
            json.loads((d / "energy.json.ch0").read_text()), rows)


def test_phase_order_follows_h6(result):
    G = SIZES["G"]
    want = ["host_qkv", "transpose_wr_kv_append", "wr_kv_append"]
    for kind in ("score", "context"):
        if kind == "context":
            want.append("host_softmax")
        for g in range(G):
            want += [f"transpose_wr_{kind}_input_{g}", f"wr_{kind}_input_{g}", f"pud_{kind}_{g}",
                     f"rd_{kind}_ps_{g}", f"transpose_rd_{kind}_ps_{g}"]
    want.append("host_proj")
    assert [p["label"] for p in result["phases"]] == want
    phases = result["phases"]
    assert phases[0]["start_cycle"] == 0
    assert all(a["end_cycle"] == b["start_cycle"] for a, b in zip(phases, phases[1:]))
    assert sum(p["cycles"] for p in phases) == result["latency"]["cycles"]
    assert sum(result["latency"]["breakdown_cycles"].values()) == result["latency"]["cycles"]
    assert all(p["cycles"] == 0 for p in phases if p["kind"] == "transpose")


def test_latency_at_least_cross_check_terms(result):
    cross = result["cross_check"]
    assert result["latency"]["ns"] >= cross["transfer_ns"] + cross["pud_ns"]
    bw = result["config"]["host"]["bw_peak_gbps"]
    for p in result["phases"]:
        if p["kind"] in ("wr", "rd"):
            assert p["ns"] >= p["bytes"] / bw
    assert cross["total_ns"] <= result["latency"]["ns"] + 1e-6


def test_energy_record_equals_oracle(result):
    _, _, record, _ = _raw(result)
    assert oracle.check(record) == []
    base = Path(result["baselines"]["simulated"]["directory"])
    assert oracle.check(json.loads((base / "energy.json.ch0").read_text())) == []


def test_bus_utilization_in_unit_interval(result):
    assert 0 <= result["bus"]["utilization"] <= 1
    assert all(0 <= p["bus_utilization"] <= 1 for p in result["phases"] if p["cycles"] > 0)
    assert result["bus"]["flagged"] is (result["bus"]["utilization"] > 0.7 or
                                        result["bus"]["max_phase_utilization"] > 0.7)


def test_host_accumulation_is_separate_and_nonzero(result):
    b = result["latency"]["breakdown_cycles"]
    assert b["host_accumulation"] > 0 and b["host_compute"] > 0
    assert result["latency"]["headline_ns"]["host_accumulation"] == pytest.approx(
        b["host_accumulation"] * result["latency"]["tck_ps"] / 1000)


def test_every_metric_recomputed_from_raw_outputs(result):
    manifest, stats, record, rows = _raw(result)
    config = result["config"]
    p = config["host"]
    c_sys = p["c_sys"]
    front, ctrl = stats["frontend"], stats["memory_system"]["controller"]
    tck = record["tck_ps"] / 1000
    cycles = ctrl["cycles"]
    T = cycles * tck
    lat = result["latency"]
    assert lat["cycles"] == cycles == front["phase_end_cycles"][-1] == record["cycles"]
    assert lat["ns"] == pytest.approx(T, rel=REL)

    # Host phases (H §5, AttAcc layers): HOST cycles = sum of the layers' ceil(max(compute, memory)), the
    # accumulation layers' memory term including the simulated RD phases that feed them.
    dims = config["shape_dims"]
    span = {ph["label"]: e - s for ph, s, e in zip(manifest["phases"], front["phase_start_cycles"],
                                                    front["phase_end_cycles"])}
    workload = e2e.build_workload(config)
    ctx = e2e.host_context(workload)
    overlap = {kind: sum(span[label] for label in labels) for kind, labels in ctx["rd_labels"].items()}
    comps = host_model.pud_host_components(dims, workload.layout, p, record["tck_ps"],
                                           read_bytes=ctx["read_bytes"], overlap=overlap)
    host = host_model.phase_cycles(comps)
    acc_s, acc_c = (next(c["cycles"] for c in comps if c["component"] == name)
                    for name in ("score_accumulation", "context_accumulation"))
    by_label = {ph["label"]: ph for ph in manifest["phases"]}
    for label, n in host.items():
        assert by_label[label]["host_cycles"] == n
    # Breakdown from the raw phase statistics.
    want = dict.fromkeys(lat["breakdown_cycles"], 0)
    active = 0
    for ph, s, e in zip(manifest["phases"], front["phase_start_cycles"], front["phase_end_cycles"]):
        n = e - s
        if ph["kind"] == "host":
            assert n == host[ph["label"]]
            want["host_compute"] += n
        elif ph["kind"] == "pud":
            want["pud_score" if "score" in ph["label"] else "pud_context"] += n
        else:
            want[{"wr": "write_transfer", "rd": "read_transfer", "transpose": "transpose"}[ph["kind"]]] += n
        if ph["kind"] in ("host", "wr", "rd"):
            active += n
    want["host_compute"] -= acc_s + acc_c
    want["host_accumulation"] = acc_s + acc_c
    assert lat["breakdown_cycles"] == want

    # Energy.
    E, U = record["energy_nj"], record["energy_upper_nj"]
    en = result["energy_nj"]
    pud = ("pud_wordline", "pud_sense", "pud_n", "pud_pre")
    assert en["pud_dynamic"] == pytest.approx(sum(E[c] for c in pud), rel=REL)
    assert en["pud_dynamic_upper"] == pytest.approx(sum(U[c] for c in pud), rel=REL)
    assert en["conventional"] == pytest.approx(E["conventional_act"] + E["conventional_pre"] + E["rd"] + E["wr"])
    assert en["io"] == E["io"] and en["refresh"] == E["ref"]
    assert en["dram_total"] == pytest.approx(record["totals_nj"]["total"], rel=REL)
    assert en["dram_total_upper"] == pytest.approx(record["totals_nj"]["total_upper"], rel=REL)
    d = {k: v["value"] for k, v in record["derived"].items()}
    nbytes = host_model.analytical_bytes(comps, p)
    traffic = nbytes / 64 * (8 * d["E_RD"] + d["E_IO"]) + nbytes / 8192 * 8 * d["E"]
    assert en["host_traffic_dram_analytical"] == pytest.approx(traffic, rel=1e-6)
    e_host = (p["p_idle_w"] * T + (p["p_active_w"] - p["p_idle_w"]) * active * tck) / c_sys
    assert en["host"] == pytest.approx(e_host, rel=REL)
    scopes = dict(core=record["totals_nj"]["total"], layer=record["totals_nj"]["total"] + traffic)
    scopes["core_with_host"] = scopes["core"] + e_host
    scopes["layer_with_host"] = scopes["layer"] + e_host
    for name, value in scopes.items():
        assert en["scopes"][name] == pytest.approx(value, rel=1e-6)

    # FLOPs, throughput, FLOPS/J.
    L, G, n = SIZES["L"], SIZES["G"], SIZES["n_inst"]
    core = 2 * 2 * G * 128 * L * n
    layer = core + (2 * dims["B"] * dims["d_model"] * (dims["H_q"] + 2 * dims["H_kv"]) * 128 +
                    2 * dims["B"] * dims["H_q"] * 128 * dims["d_model"]) / c_sys
    assert manifest["flops"]["core"]["total"] == core
    th = result["throughput"]
    assert th["core_flops_per_s_system"] == pytest.approx(core * c_sys / (T * 1e-9), rel=REL)
    assert th["layer_flops_per_s_system"] == pytest.approx(layer * c_sys / (T * 1e-9), rel=REL)
    assert th["tokens_per_s"] == pytest.approx(dims["B"] / (T * 1e-9), rel=REL)
    for name, value in scopes.items():
        f = core if name.startswith("core") else layer
        assert result["flops_per_j"][name] == pytest.approx(f / (value * 1e-9), rel=1e-6)

    # Power.
    pw = result["power"]
    assert pw["dimm_average_mw"] == pytest.approx(record["average_power_mw"]["total"], rel=1e-6)
    assert pw["system_average_w"] == pytest.approx(c_sys * (scopes["layer"] + e_host) / T, rel=1e-6)
    for window, peak in record["peak_power_mw"].items():
        ours = pw["peak"][window]
        assert ours["dimm_total_mw"] == peak["total"]
        assert ours["system_w"] == pytest.approx(c_sys * peak["total"] / 1000 + p["p_active_w"])
        assert ours["vs_tfaw_envelope"] == pytest.approx(peak["total"] / record["envelopes_mw"]["tfaw"])
        assert ours["vs_idd7_envelope"] == pytest.approx(peak["total"] / record["envelopes_mw"]["idd7"])

    # Command bus: overall from counts; per phase from a per-tick expansion of the window trace.
    commands = sum(sum(v.values()) for v in record["command_counts"].values())
    assert result["bus"]["commands"] == commands
    assert result["bus"]["utilization"] == pytest.approx(commands / cycles, rel=REL)
    per_tick = np.zeros(cycles)
    for r in rows:
        s, w = int(r["start_cycle"]) - 1, int(r["cycles"])
        per_tick[s:s + w] += float(r["commands"]) / w
    assert per_tick.sum() == pytest.approx(commands)
    for ph in result["phases"]:
        assert ph["commands"] == pytest.approx(per_tick[ph["start_cycle"]:ph["end_cycle"]].sum(), abs=1e-6)

    # Data movement.
    dm = result["data_movement"]
    wr = sum(ph["bytes"] for ph in manifest["phases"] if ph["kind"] == "wr")
    rd = sum(ph["bytes"] for ph in manifest["phases"] if ph["kind"] == "rd")
    assert (dm["wr_bytes"], dm["rd_bytes"]) == (wr, rd)
    assert dm["charged_bytes"] == 64 * (front["host_reads_completed"] + front["host_writes_completed"])
    assert dm["host_analytical_bytes"] == pytest.approx(nbytes)
    # Cross-check (H §6).
    pud_ns = sum(ph["cycles"] for ph in result["phases"] if ph["kind"] == "pud") * tck
    host_ns = sum(host.values()) * tck
    assert result["cross_check"]["total_ns"] == pytest.approx(host_ns + (wr + rd) / p["bw_peak_gbps"] + pud_ns)


def test_baselines_and_comparison(result):
    base = result["baselines"]
    assert [p["label"] for p in base["simulated"]["phases"]] == [
        "host_qkv", "wr_kv_append", "rd_k", "host_softmax", "rd_v", "host_proj"]
    sim = base["simulated"]
    # Processor-only: host active throughout; same host weight phases as the PuD step.
    assert sim["latency"]["host_active_ns"] == pytest.approx(sim["latency"]["ns"])
    ours = {c["component"]: c["cycles"] for c in result["latency"]["host_components"]}
    theirs = {c["component"]: c["cycles"] for c in sim["latency"]["host_components"]}
    assert ours["qkv"] == theirs["qkv"] and ours["proj"] == theirs["proj"] and ours["softmax"] == theirs["softmax"]
    kv = SIZES["n_inst"] * SIZES["L"] * 128
    assert sim["data_movement"]["rd_bytes"] == 2 * kv
    cmp = result["comparison"]
    assert cmp["speedup_vs_simulated"] == pytest.approx(sim["latency"]["ns"] / result["latency"]["ns"])
    assert cmp["speedup_vs_analytical"] == pytest.approx(base["analytical"]["ns"] / result["latency"]["ns"])
    assert result["prior_art"]["total_nj"] > 0 and result["predictor"]["total_ns"] > 0


def test_zero_host_cycles_equal_plain_du_run(root, tmp_path):
    config = _config(1)
    zero = e2e.compose(config, root, baseline_mode="none", host_cycles_override={})
    workload = e2e.build_workload(config)
    plain = simulate_run(workload, tmp_path / "plain", shape=dict(config["shape_dims"], name=config["shape"]),
                         c_sys=8, energy=True, energy_trace=True,
                         energy_params=dict(trace_window_ck=config["trace_window_ck"]))
    zdir = Path(zero["directory"]) / "sim"
    for name in ("stats.json", "energy.json.ch0", "energy_trace.csv.ch0"):
        assert (zdir / name).read_text() == (tmp_path / "plain" / name).read_text(), name
    assert zero["latency"]["cycles"] == plain["cycles"]
    assert zero["latency"]["breakdown_cycles"]["host_compute"] == 0
    assert zero["latency"]["breakdown_cycles"]["host_accumulation"] == 0
    for category, cycles in plain["breakdown_cycles"].items():
        assert zero["latency"]["breakdown_cycles"][category] == cycles


def test_cache_and_runner_csv(root, tmp_path, capsys):
    for k in (1, 2):  # no-ops when the module fixture already ran them
        e2e.compose(_config(k), root, predictor=True)
    first = e2e.compose(_config(1), root, predictor=True)
    assert first["cached"] is True
    csv_path = tmp_path / "rows.csv"
    args = ["--shape", "llama3.1-8b", "--L", "64", "--G", "2", "--n-inst", "2", "--du", "2,2", "3,2",
            "--k", "1", "2", "--predictor", "--out", str(root), "--csv", str(csv_path)]
    assert runner_main(args) == 0
    out = capsys.readouterr()
    assert out.out.count("[cached]") == 2 and "skip du=(3, 2)" in out.err
    rows = list(csv.DictReader(open(csv_path)))
    assert [(r["k"], r["variant"]) for r in rows] == [("1", "k1-prada"), ("2", "k2-page-decoder")]
    assert float(rows[0]["latency.headline_ns.host_accumulation"]) > 0
    assert float(rows[0]["latency.ns"]) == pytest.approx(first["latency"]["ns"])


# ---- AttAcc layer cost with a simulated memory term (H §5) ---------------------------------
def test_accumulation_charges_max_of_compute_and_memory(root):
    res = e2e.compose(_config(1), root)
    tck = res["latency"]["tck_ps"]
    span = {ph["label"]: ph["cycles"] for ph in res["phases"]}
    p = res["config"]["host"]
    for c in res["latency"]["host_components"]:
        if c["component"] in ("score_accumulation", "context_accumulation"):
            kind = c["component"].split("_")[0]
            t_sim = sum(span[f"rd_{kind}_ps_{g}"] for g in range(SIZES["G"])) * tck / 1000
            rest = host_model.socket_memory_ns(c["off_bytes"] - c["simulated_bytes"], p)
            assert c["ns"] == pytest.approx(max(c["compute_ns"] - t_sim, rest))
    base = res["baselines"]["simulated"]
    bspan = {ph["label"]: ph["cycles"] for ph in base["phases"]}
    for c in base["latency"]["host_components"]:
        if c["component"] in ("score_mac", "context_mac"):
            t_sim = bspan["rd_k" if c["component"] == "score_mac" else "rd_v"] * tck / 1000
            rest = host_model.socket_memory_ns(c["off_bytes"] - c["simulated_bytes"], p)
            assert c["ns"] == pytest.approx(max(c["compute_ns"] - t_sim, rest))
