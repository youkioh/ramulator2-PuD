"""WU3.3: PUD_TRACE 3 writer, manifest and simulator integration (H §3, §6; W §7)."""
from collections import Counter
import json

import numpy as np
import pytest
import ramulator

from tools.pud_du_generator.__main__ import main
from tools.pud_du_generator.replay import reference_step, random_tensors, replay_step
from tools.pud_du_generator.simulate import run, simulation_config, workload_for
from tools.pud_du_generator.trace import (
    STAT_NAMES, _header, build_manifest, iter_trace, phase_totals, resolve_host_cycles,
)
from tools.pud_gemv_generator.targets import target_config

KEYS = ("score_ps", "scores", "S", "S_scale", "context_ps", "context")


def timing(name):
    dram = target_config("DDR4")["dram"]
    return dram.to_config()["timing"][dram.timing_params.index(name)]


def parse(text):
    """Trace text -> header lines and [(id, label, host, {chain: [records]})]."""
    lines = text.splitlines()
    header, phases = lines[:4], []
    chain = None
    for line in lines[4:]:
        fields = line.split()
        if fields[0] == "PHASE":
            phases.append(dict(id=int(fields[1]), label=fields[2], host=None, chains={}))
            chain = None
        elif fields[0] == "HOST":
            assert phases[-1]["host"] is None
            phases[-1]["host"] = int(fields[1])
        elif fields[0] == "CHAIN":
            chain = int(fields[1])
            assert chain not in phases[-1]["chains"], "one CHAIN per Bank per phase"
            phases[-1]["chains"][chain] = []
        else:
            phases[-1]["chains"][chain].append(fields)
    return header, phases


# ---- writer and manifest (no simulation) -------------------------------------
@pytest.mark.parametrize("fmt, du, k, n_inst, L", [
    ("fp8-e4m3", (2, 2), 1, 2, 16), ("int8", (2, 2), 1, 72, 32), ("int8", (2, 2), 2, 72, 32),
])
def test_trace_follows_workload_phases_chains_and_counts(fmt, du, k, n_inst, L):
    w = workload_for(fmt, *du, L=L, G=2, n_inst=n_inst, k=k)
    lay = w.layout
    header, phases = parse("".join(iter_trace(w)))
    assert header == ["PUD_TRACE 3", f"PROFILE {lay.geometry['name']}",
                      "BANK_LEVELS Channel Rank BankGroup Bank", "BANK_SIZES 1 1 4 4"]
    m = build_manifest(w)
    assert [(p["id"], p["label"]) for p in phases] == [(p.id, p.label) for p in w.phases]
    assert [p["label"] for p in m["phases"]] == [p.label for p in w.phases]
    for parsed, phase, record in zip(phases, w.phases, m["phases"]):
        assert parsed["host"] == (0 if phase.kind == "host" else None)
        assert record["host_cycles"] == 0
        assert len(parsed["chains"]) == record["chains"]
        counts = Counter()
        for flat_bank, records in parsed["chains"].items():
            ctx = tuple(map(str, lay.bank_context(flat_bank)))
            for fields in records:
                assert tuple(fields[1:5]) == ctx  # the CHAIN id is the flat Bank
                if fields[0] in ("WR", "RD"):
                    counts["Write" if fields[0] == "WR" else "Read"] += int(fields[7])
                else:
                    assert fields[5:8] == ["0", "127", str(k)]  # full row, k-set
                    counts[fields[0]] += 1
        assert dict(counts) == record["requests_by_type"]
        if phase.kind in ("host", "transpose"):
            assert parsed["chains"] == {}
    totals = phase_totals(m)
    assert totals == m["requests_by_type"]
    assert m["expected"]["pud_requests"] == sum(totals[op] for op in STAT_NAMES if op in totals)


def test_manifest_schema_bytes_and_flops():
    w = workload_for("fp8-e4m3", 4, 8, shape="llama3.1-8b")
    m = build_manifest(w, shape="llama3.1-8b")
    assert (m["schema"], m["schema_version"]) == ("pud-du-e2e", 1)
    assert (m["format"], m["k"], m["variant"], m["n_inst"]) == ("fp8-e4m3", 1, "k1-prada", 16)
    assert (m["d_s"], m["u_s"], m["d_c"], m["u_c"]) == (4, 8, 4, 8)
    assert m["arithmetic"] == dict(variant="l0", optimized_add=False, add="fp8-e4m3-add", mul="fp8-e4m3-mul")
    assert m["row_budget"]["rows"] == 744 and m["row_set_count"] == 2 and m["min_subarrays"] == 2
    assert m["shape"]["name"] == "llama3.1-8b" and m["shape"]["overrides"] == {}
    n, L, G = 16, 2048, 4
    by_label = {p["label"]: p for p in m["phases"]}
    # H §2 bytes; every contiguous transfer is bytes/64 bursts.
    assert by_label["wr_kv_append"]["bytes"] == n * 256 and by_label["wr_kv_append"]["bursts"] == n * 4
    for g in range(G):
        for name, want in ((f"wr_score_input_{g}", n * 128 * L // 8), (f"rd_score_ps_{g}", n * 128 * L // 4),
                           (f"wr_context_input_{g}", n * 128 * L // 8), (f"rd_context_ps_{g}", n * 128 * L // 4)):
            assert by_label[name]["bytes"] == want and by_label[name]["bursts"] == want // 64
            assert by_label["transpose_" + name]["bytes"] == want
    tb = m["transfer_bytes"]
    assert sum(p["bytes"] for p in m["phases"] if p["kind"] in ("wr", "rd")) == sum(tb.values())
    assert m["flops"]["core"]["total"] == 2 * 2 * G * 128 * L * n
    assert m["flops"]["layer"]["qkv"] == 2 * 16 * 4096 * (32 + 16) * 128 / 8
    assert m["flops"]["layer"]["layer"] == sum(m["flops"]["layer"][k] for k in ("qkv", "core", "projection"))
    assert m["excluded_bytes"] == {"projection_gather": 16 * 4096}
    assert m["host_adds"]["score"] == n * G * L * 31
    assert m["expected"]["host_writes"] == m["requests_by_type"]["Write"] == sum(
        p["bursts"] for p in m["phases"] if p["kind"] == "wr")
    json.dumps(m)  # serializable


def test_host_cycles_hook():
    w = workload_for("int8", 2, 2, L=16, G=1, n_inst=2)
    cycles = resolve_host_cycles(w, {"host_qkv": 100, "host_softmax": 50, len(w.phases) - 1: 7,
                                     "transpose_wr_kv_append": 3})
    labels = [p.label for p in w.phases]
    assert cycles[labels.index("host_qkv")] == 100 and cycles[-1] == 7
    assert cycles[labels.index("transpose_wr_kv_append")] == 3
    assert sum(cycles) == 160
    with pytest.raises(KeyError):
        resolve_host_cycles(w, {"host_lunch": 1})
    with pytest.raises(ValueError):
        resolve_host_cycles(w, {"host_qkv": -1})


# ---- simulation ------------------------------------------------------------------
def _additive(result):
    phases = result["phases"]
    assert phases[0]["start_cycle"] == 0
    assert all(a["end_cycle"] == b["start_cycle"] for a, b in zip(phases, phases[1:]))
    assert sum(p["cycles"] for p in phases) == result["cycles"] == sum(result["breakdown_cycles"].values())


@pytest.mark.parametrize("fmt, du, k, n_inst, L", [
    ("int8", (2, 2), 1, 2, 16),
    ("fp8-e4m3", (2, 2), 1, 2, 16),
    ("int8", (2, 2), 2, 72, 32),      # one k = 2 row-set spanning two subarrays
    ("fp8-e4m3", (4, 2), 4, 2, 16),   # a k = 4 set, partially filled
    ("int8", (1, 1), 2, 1, 1024),     # one instance split across a k = 2 set
])
def test_simulation_matches_manifest(fmt, du, k, n_inst, L, tmp_path):
    w = workload_for(fmt, *du, L=L, G=2, n_inst=n_inst, k=k)
    host = {"host_qkv": 300, "host_softmax": 200, "host_proj": 100}
    result = run(w, tmp_path, host_cycles=host)  # raises on any count mismatch
    m = json.loads((tmp_path / "manifest.json").read_text())
    stats = json.loads((tmp_path / "stats.json").read_text())
    controller, front = stats["memory_system"]["controller"], stats["frontend"]
    for op, stat in STAT_NAMES.items():
        assert controller[f"num_pud_{stat}_reqs_completed"] == m["requests_by_type"].get(op, 0)
    assert front["host_reads_completed"] == controller["num_read_reqs"] == m["requests_by_type"]["Read"]
    assert front["host_writes_completed"] == controller["num_write_reqs"] == m["requests_by_type"]["Write"]
    assert front["phase_ids"] == [p["id"] for p in m["phases"]]
    assert [p["label"] for p in result["phases"]] == [p.label for p in w.phases]
    _additive(result)
    by = {p["label"]: p for p in result["phases"]}
    assert all(by[label]["cycles"] == n for label, n in host.items())  # host-only phases
    assert all(p["cycles"] == 0 for p in result["phases"] if p["kind"] == "transpose")
    assert all(p["cycles"] > 0 for p in result["phases"] if p["kind"] in ("wr", "rd", "pud"))
    assert result["variant"] == m["variant"] and m["k"] == k
    config = json.loads((tmp_path / "config.json").read_text())
    ctrl = config["memory_system"]["controllers"][0]
    assert ctrl["refresh_manager"] == {"impl": "AllBank"} and ctrl["write_completion_delay"] is True
    assert ctrl["pud_subarray_set_max"] == 16


def _isolated_latency(lay, request, path):
    path.write_text(_header(lay) + "PHASE 0 x\nCHAIN 0\n" + " ".join(map(str, request)) + "\n")
    front, memory, _ = simulation_config(path, lay, refresh=False)
    sim = ramulator.Simulation(front, memory)
    sim.run()
    end = sim.stats["frontend"]["phase_end_cycles"][0]
    sim.finalize()
    return end


@pytest.mark.parametrize("fmt", ["int8", "fp8-e4m3"])
def test_k1_pud_phase_equals_sum_of_primitive_latencies(fmt, tmp_path):
    """Sanity: one Bank's serial chain costs the sum of isolated request latencies
    plus at most the recovery of the row the preceding WR phase left open."""
    w = workload_for(fmt, 2, 2, L=16, G=1, n_inst=2, k=1)
    lay = w.layout
    result = run(w, tmp_path / "run", refresh=False)
    _additive(result)
    slack = timing("nCWL") + timing("nBL") + timing("nWR") + timing("nRP")
    for kind in ("score", "context"):
        requests = w.programs[kind].requests(lay, lay.row_sets[0])
        shapes = Counter((r[0], len(r)) for r in requests)
        latency = {}
        for i, key in enumerate(shapes):
            request = next(r for r in requests if (r[0], len(r)) == key)
            latency[key] = _isolated_latency(lay, request, tmp_path / f"{kind}{i}.pud")
        expected = sum(latency[key] * n for key, n in shapes.items())
        (phase,) = [p for p in result["phases"] if p["label"] == f"pud_{kind}_0"]
        assert 0 <= phase["cycles"] - expected <= slack, (kind, phase["cycles"], expected)
    # Transfers stream no faster than the data bus: nBL per burst.
    for p in result["phases"]:
        if p["kind"] in ("wr", "rd"):
            assert p["cycles"] >= p["bursts"] * timing("nBL")


def test_k_set_runs_fewer_sequential_row_sets(tmp_path):
    """k = 2 holds the 2-subarray instance in one Bank's set; k = 1 uses two Banks."""
    results = {}
    for k in (1, 2):
        w = workload_for("int8", 1, 1, L=1024, G=1, n_inst=1, k=k)
        results[k] = run(w, tmp_path / f"k{k}", refresh=False)
        m = json.loads((tmp_path / f"k{k}" / "manifest.json").read_text())
        assert m["row_set_count"] == (2 if k == 1 else 1)
    # Same request count per row-set; k = 2 issues half the requests (one set).
    one, two = (sum(results[k]["pud_requests_by_type"].values()) for k in (1, 2))
    assert one == 2 * two
    pud = lambda r: [p["cycles"] for p in r["phases"] if p["kind"] == "pud"]
    # k = 1: two Banks in parallel; k = 2: one set with the k = 1 timing (penalty 0).
    for a, b in zip(pud(results[1]), pud(results[2])):
        assert b <= a


# ---- corrected FP8 arithmetic variant ------------------------------------------------
def test_corrected_variant_replay_bit_exact():
    w = workload_for("fp8-e4m3", 2, 2, L=16, G=2, n_inst=2, arith_variant="l3-ftz")
    lay = w.layout
    assert lay.arith["add"] == "fp8-e4m3-add-l3-ftz-opt" and lay.arith["mul"] == "fp8-e4m3-mul-l3-ftz"
    tensors = random_tensors(lay, seed=21)
    replayed, reference = replay_step(lay, w, tensors), reference_step(lay, tensors)
    assert all(np.array_equal(replayed[k], reference[k], equal_nan=True) for k in KEYS)
    # FTZ: S values below the minimum normal encode to 0x00, which the corrected
    # MUL treats as zero; the fold stays finite.
    assert np.isfinite(reference["context"]).all()


def test_corrected_variant_trace_and_simulation(tmp_path):
    base = workload_for("fp8-e4m3", 2, 2, L=16, G=1, n_inst=2)
    corrected = workload_for("fp8-e4m3", 2, 2, L=16, G=1, n_inst=2, arith_variant="l3-ftz")
    result = run(corrected, tmp_path, refresh=False)
    m = json.loads((tmp_path / "manifest.json").read_text())
    assert m["arithmetic"] == dict(variant="l3-ftz", optimized_add=True, add="fp8-e4m3-add-l3-ftz-opt",
                                   mul="fp8-e4m3-mul-l3-ftz")
    assert m["row_budget"]["temporaries"] == 16
    assert result["pud_requests_by_type"] == {op: m["requests_by_type"].get(op, 0) for op in STAT_NAMES}
    assert m["requests_by_type"] != build_manifest(base)["requests_by_type"]
    _additive(result)


def test_default_arithmetic_is_unchanged():
    w = workload_for("fp8-e4m3", 2, 2, L=16, G=1, n_inst=2)
    assert w.layout.arith["add"] == "fp8-e4m3-add" and w.layout.arith_variant == "l0"
    with pytest.raises(ValueError, match="FP8"):
        workload_for("int8", 2, 2, L=16, G=1, n_inst=2, arith_variant="l3-ftz")
    with pytest.raises(ValueError, match="variant"):
        workload_for("fp8-e4m3", 2, 2, L=16, G=1, n_inst=2, arith_variant="l9")


# ---- runner -------------------------------------------------------------------------
def test_cli_generate_only_and_energy_plugin(tmp_path, capsys):
    main(["--shape", "llama3.1-8b", "--du", "4,8", "--generate-only", "--out", str(tmp_path / "gen")])
    m = json.loads((tmp_path / "gen" / "manifest.json").read_text())
    assert m["trace"]["bytes"] == (tmp_path / "gen" / "trace.pud").stat().st_size
    assert m["shape"]["name"] == "llama3.1-8b" and not (tmp_path / "gen" / "stats.json").exists()
    assert "trace" in capsys.readouterr().out
    main(["--L", "16", "--G", "1", "--n-inst", "2", "--du", "2,2", "--k", "2", "--energy",
          "--host", "host_qkv=40", "--out", str(tmp_path / "sim")])
    result = json.loads((tmp_path / "sim" / "result.json").read_text())
    assert result["energy"] and (tmp_path / "sim" / result["energy"][0]).exists()
    assert result["phases"][0]["cycles"] == 40


# ---- Phase-5 sensitivity options ---------------------------------------------------------
def test_row_transfer_order_sorts_each_chain_and_keeps_totals(tmp_path):
    """``transfer_order="row"`` only reorders a Bank chain's WR/RD records."""
    kw = dict(L=64, G=1, n_inst=4, k=1)
    base = workload_for("int8", 2, 2, **kw)
    row = workload_for("int8", 2, 2, transfer_order="row", **kw)
    for a, b in zip(base.phases, row.phases):
        ca, cb = a.chains(base.layout), b.chains(row.layout)
        if a.kind not in ("wr", "rd"):
            assert ca == cb
            continue
        assert ca.keys() == cb.keys()
        for bank in ca:
            assert sorted(ca[bank], key=lambda r: (r.bank_row, r.first_burst)) == cb[bank]
    assert any(a.chains(base.layout) != b.chains(row.layout) for a, b in zip(base.phases, row.phases))
    assert row.summary()["transfer_order"] == "row" and base.summary()["transfer_order"] == "instance"
    run(row, tmp_path, refresh=False)  # raises on any count mismatch


def test_salp_penalty_reaches_the_controller_and_lengthens_k_sets(tmp_path):
    w = workload_for("int8", 1, 1, L=1024, G=1, n_inst=1, k=2)
    plain = run(w, tmp_path / "p0", refresh=False)
    slow = run(w, tmp_path / "p4", refresh=False, controller_params=dict(pud_salp_local_edge_penalty=4))
    ctrl = json.loads((tmp_path / "p4" / "config.json").read_text())["memory_system"]["controllers"][0]
    assert ctrl["pud_salp_local_edge_penalty"] == 4
    pud = lambda r: sum(p["cycles"] for p in r["phases"] if p["kind"] == "pud")
    assert pud(slow) > pud(plain)
