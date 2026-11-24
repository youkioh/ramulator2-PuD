"""PuDEnergy plugin (decision pud-energy-power-model): constants, per-request
energy, background residency, refresh, sliding-window peak power, and the
observation-only invariant.

Hand computations use the record's own derived constants only where the test
is not about them; the constants themselves are checked against E §2.
"""
import csv
import json
import math
from pathlib import Path

import pytest

import ramulator
import tests.controller_scheduling.harness as cs
from tests.unit_tests.test_pud_request_locations import controller
from tools.pud_energy import oracle
from tools.pud_gemm_generator.generator import _generate, _write_artifacts
from tools.pud_gemv_generator.generator import placement_profile

CHIPS = 8
DYNAMIC = ("conventional_act", "conventional_pre", "rd", "wr", "io",
           "pud_wordline", "pud_sense", "pud_n", "pud_pre")
PUD = ("pud_wordline", "pud_sense", "pud_n", "pud_pre")


def make_dram():
    return ramulator.dram.DDR4_PuD_Movement(org_preset="DDR4_8Gb_x8", timing_preset="DDR4_2400R", rank=1)


def read_record(path):
    return json.loads(Path(str(path) + ".ch0").read_text())


def harness(tmp_path, refresh=None, **plugin):
    dut = cs.ControllerUnderTest.make_generic_ddr(
        make_dram(), refresh_manager=refresh or ramulator.refresh_manager.NoRefresh(),
        controller_plugins=[ramulator.controller_plugin.PuDEnergy(path=str(tmp_path / "energy.json"), **plugin)])
    return dut


def finish(dut, tmp_path, pad=0):
    for _ in range(pad):
        dut.tick()
    dut.stats()  # finalizes the plugin
    return read_record(tmp_path / "energy.json")


def pud_trace_run(tmp_path, body, name="run", **plugin):
    path = tmp_path / f"{name}.trace"
    path.write_text("PUD_TRACE\nPROFILE " + placement_profile()["name"] + "\nRANKS 1\nCHAIN 0\n" + body)
    config = controller()
    config["pud_placement_profile"] = "MIMDRAM_DDR4_8Gb_x8_v1"
    recorder = tmp_path / f"{name}.csv"
    config["controller_plugins"] = [dict(impl="CmdTraceRecorder", path=str(recorder)),
                                    dict(impl="PuDEnergy", path=str(tmp_path / f"{name}.json"), **plugin)]
    sim = ramulator.Simulation(dict(impl="PuDTrace", clock_ratio=1, path=str(path)),
                               dict(impl="GenericDRAM", clock_ratio=1,
                                    channel_mapper=dict(impl="CacheLineInterleave"), controllers=[config]))
    sim.run()
    sim.finalize()
    with open(str(recorder) + ".ch0") as stream:
        commands = list(csv.DictReader(stream))
    return read_record(tmp_path / f"{name}.json"), commands


def d(record, name):
    return record["derived"][name]["value"]


# ---------------------------------------------------------------- reference

def reference_per_cycle(record, issued, cycles, k=1, upper=False):
    """Brute-force per-cycle energy (nJ) for conventional traffic and one
    isolated PuD request: dynamic spread uniformly over its interval from the
    issue cycle; rank active while any Bank is open (decision E §3, §5, §6).
    ``issued`` is a list of (clk, command, bank, is_pud_occurrence). PuD
    commands of a ``k``-subarray request scale by ``0.496 + 0.504k`` (or ``k``
    when ``upper``) and add ``P_SALP_EXTRA*(k-1)`` while it is open (E §4)."""
    factor = k if upper else 0.496 + 0.504 * k
    tck = record["tck_ps"] / 1000.0
    pud_e = {"ACT_PUD": 0.22 * d(record, "E"), "ACT_PUD_OC": 0.22 * d(record, "E"),
             "ACT_PUD_S": d(record, "E_ACT"), "ACT_PUD_S_OC": d(record, "E_ACT"),
             "N": 0.88 * d(record, "E")}
    pud_t = {"ACT_PUD": "nPUD_ACT", "ACT_PUD_OC": "nPUD_ACT_OC", "ACT_PUD_S": "nPUD_ACT_S",
             "ACT_PUD_S_OC": "nPUD_ACT_S_OC", "N": "nPUD_N"}
    timings = cs.ControllerUnderTest.make_generic_ddr(make_dram()).timings
    dyn = [0.0] * (cycles + 2)
    ref = [0.0] * (cycles + 2)

    def spread(series, start, length, energy):
        for c in range(start, start + length):
            if c <= cycles:
                series[c] += energy / length

    open_banks, pud_live, last = set(), set(), {}
    state_changes = []
    for clk, cmd, bank, pud in issued:
        if cmd == "ACT":
            spread(dyn, clk, d(record, "nRAS"), CHIPS * d(record, "E_ACT"))
            open_banks.add(bank)
        elif cmd == "RD":
            spread(dyn, clk, d(record, "nBL"), CHIPS * d(record, "E_RD") + d(record, "E_IO"))
        elif cmd == "REFab":
            spread(ref, clk, d(record, "nRFC"), CHIPS * d(record, "E_REF"))
        elif cmd == "PREab":
            spread(dyn, clk, d(record, "nRP"), CHIPS * d(record, "E_PRE") * len(open_banks))
            open_banks.clear()
        elif cmd == "PREpb" and pud:
            spread(dyn, clk, d(record, "nRP"), CHIPS * d(record, "E_PRE") * factor)
            pud_live.discard(bank)
        elif cmd == "PREpb":
            spread(dyn, clk, d(record, "nRP"), CHIPS * d(record, "E_PRE"))
            open_banks.discard(bank)
        elif cmd in pud_e:
            spread(dyn, clk, timings[pud_t[cmd]], CHIPS * pud_e[cmd] * factor)
            pud_live.add(bank)
        else:
            raise AssertionError(cmd)
        state_changes.append((clk, bool(open_banks or pud_live), len(pud_live)))
    bg_act = CHIPS * d(record, "P_ACT_STBY") * tck / 1000.0
    bg_pre = CHIPS * d(record, "P_PRE_STBY") * tck / 1000.0
    bg_salp = CHIPS * d(record, "P_SALP_EXTRA") * tck / 1000.0 * (k - 1)
    bg = [0.0] * (cycles + 2)
    active, live = False, 0
    changes = iter(state_changes + [(cycles + 5, False, 0)])
    nxt = next(changes)
    for c in range(1, cycles + 1):
        while nxt[0] == c:
            active, live = nxt[1], nxt[2]
            nxt = next(changes)
        bg[c] = (bg_act if active else bg_pre) + live * bg_salp
    return dyn, ref, bg


def brute_peak(series, cycles, width, tck_ns):
    prefix = [0.0]
    for value in series[1:cycles + 1]:
        prefix.append(prefix[-1] + value)
    best = max(prefix[s + width] - prefix[s] for s in range(0, cycles - width + 1))
    return best / (width * tck_ns) * 1000.0


def check_peaks(record, issued, k=1):
    cycles = record["cycles"]
    tck = record["tck_ps"] / 1000.0
    for upper, suffix in ((False, ""), (True, "_upper")):
        dyn, ref, bg = reference_per_cycle(record, issued, cycles, k, upper)
        total = [a + b + c for a, b, c in zip(dyn, ref, bg)]
        for name, window in record["peak_power_mw"].items():
            assert window["full_window"]
            w = window["window_ck"]
            assert window["dynamic" + suffix] == pytest.approx(brute_peak(dyn, cycles, w, tck), rel=1e-9)
            assert window["total" + suffix] == pytest.approx(brute_peak(total, cycles, w, tck), rel=1e-9)
            if k == 1:
                assert window["dynamic_upper"] == window["dynamic"]


# ---------------------------------------------------------------- tests

def test_derived_constants_match_decision(tmp_path):
    record = finish(harness(tmp_path), tmp_path, pad=10)
    expected = dict(E_ACT=0.3119, E_PRE=0.2559, E_RD=0.3998, E_WR=0.5358, E_REF=93.6,
                    P_PRE_STBY=46.8, P_ACT_STBY=67.65, E=0.5678, P_SALP_EXTRA=0.6, E_IO=5.79)
    for name, value in expected.items():
        assert d(record, name) == pytest.approx(value, rel=1e-3), name
    assert d(record, "E_ACT_VPP_unclamped") < 0  # clamped to 0 (E §2)
    assert record["chips"] == CHIPS and record["standard"] == "DDR4_PuD_Movement"
    assert record["constants"]["wordline_increment"]["assumption"] is True
    assert record["constants"]["idd0"]["value"] == 55 and record["constants"]["idd0"]["assumption"] is False
    assert record["envelopes_mw"]["tfaw"] == pytest.approx(840 + 541.2, rel=2e-3)
    assert record["envelopes_mw"]["idd7"] == pytest.approx(2508.8, rel=1e-6)
    assert {w: v["window_ck"] for w, v in record["peak_power_mw"].items()} == {"tFAW": 26, "tRC": 55, "1us": 1201}
    assert oracle.check(record) == []


def test_constant_override_and_preset_none(tmp_path):
    record = finish(harness(tmp_path, idd0=60.0, wordline_increment=0.3), tmp_path, pad=2)
    assert record["constants"]["idd0"] == dict(value=60, unit="mA", assumption=True, source="config")
    assert d(record, "E_ACT") == pytest.approx(1.2 * 13 * 39 * 0.833 / 1000, rel=1e-12)
    with pytest.raises(Exception, match="supply every constant"):
        harness(tmp_path, preset="none")


def test_non_ddr4_standard_requires_every_constant(tmp_path):
    dram = ramulator.dram.DDR5(org_preset="DDR5_16Gb_x8", timing_preset="DDR5_3200AN", rank=1)
    with pytest.raises(Exception, match="no default"):
        cs.ControllerUnderTest.make_generic_ddr(dram, controller_plugins=[
            ramulator.controller_plugin.PuDEnergy(path=str(tmp_path / "x.json"))])


# Per-chip energy in units of E (decision E §3, k = 1).
SINGLE = {
    "RowCopy 0 0 0 0 0 127 1 2": ("RowCopy1", 1.22),
    "RowCopy 0 0 0 0 0 127 1 2 3": ("RowCopy2", 1.44),
    "MAJ3 0 0 0 0 0 127 1 2 3": ("MAJ3", 1.44),
    "MAJ5 0 0 0 0 0 127 1 2 3 4 5": ("MAJ5", 1.88),
    "NOT 0 0 0 0 0 127 1": ("NOT", 1.88),
    "NOT_COPY 0 0 0 0 0 127 1 2": ("NOT_COPY", 2.10),
}
# Tools report §8.3 values (nJ/chip); NOT uses n_energy_fraction = 0.88 (E §2, tools §9).
LITERATURE_PER_CHIP = {"RowCopy1": 0.693, "MAJ3": 0.818, "MAJ5": 1.067, "NOT": 1.067}


@pytest.mark.parametrize("line", SINGLE)
def test_single_request_energy(tmp_path, line):
    label, factor = SINGLE[line]
    record, commands = pud_trace_run(tmp_path, line + "\n", label)
    e = record["energy_nj"]
    dynamic = sum(e[c] for c in PUD)
    assert dynamic == pytest.approx(CHIPS * factor * d(record, "E"), rel=1e-12)
    if label in LITERATURE_PER_CHIP:
        assert dynamic / CHIPS == pytest.approx(LITERATURE_PER_CHIP[label], rel=1e-3)
    assert all(e[c] == 0 for c in ("conventional_act", "conventional_pre", "rd", "wr", "io", "ref"))
    assert e["pud_pre"] == pytest.approx(CHIPS * d(record, "E_PRE"), rel=1e-12)
    assert record["energy_upper_nj"] == e
    assert record["totals_nj"]["dynamic"] == pytest.approx(dynamic, rel=1e-12)
    # Every issued command is a PuD occurrence: counts equal the command trace.
    counted = {k.replace("PREpb_PUD", "PREpb"): v["1"] for k, v in record["command_counts"].items()}
    trace = {}
    for row in commands:
        trace[row["command"]] = trace.get(row["command"], 0) + 1
    assert counted == trace
    assert oracle.check(record) == []


def test_isolated_maj3_background_and_peak(tmp_path):
    record, commands = pud_trace_run(tmp_path, "MAJ3 0 0 0 0 0 127 1 2 3\n", "maj3",
                                     peak_windows_ck=[3, 26, 55])
    first, last = int(commands[0]["clock"]), int(commands[-1]["clock"])
    assert commands[-1]["command"] == "PREpb"
    cycles = record["cycles"]
    residency = record["residency_cycles"]
    assert residency["active_standby"] == last - first
    assert residency["precharged_standby"] == cycles - (last - first)
    tck = record["tck_ps"] / 1000.0
    e = record["energy_nj"]
    assert e["background_active"] == pytest.approx(CHIPS * 67.65 * tck / 1000 * (last - first), rel=1e-3)
    assert e["background_precharged"] == pytest.approx(CHIPS * 46.8 * tck / 1000 * residency["precharged_standby"],
                                                       rel=1e-3)
    assert e["background_salp_extra"] == 0
    issued = [(int(r["clock"]), r["command"], 0, True) for r in commands]
    check_peaks(record, issued)
    assert record["average_power_mw"]["total"] == pytest.approx(
        record["totals_nj"]["total"] / (cycles * tck) * 1000, rel=1e-12)


def test_read_stream_energy_and_background(tmp_path):
    dut = harness(tmp_path)
    for column in range(16):
        dut.send_request("Read", dut.addr_vec(Rank=0, BankGroup=0, Bank=0, Row=5, Column=column))
    dut.run_until_idle(256)
    record = finish(dut, tmp_path, pad=50)
    names = [h.command for h in dut.history]
    assert names == ["ACT"] + ["RD"] * 16
    act = dut.history[0].clk
    e = record["energy_nj"]
    assert e["conventional_act"] == pytest.approx(CHIPS * d(record, "E_ACT"), rel=1e-12)
    assert e["rd"] == pytest.approx(16 * CHIPS * d(record, "E_RD"), rel=1e-12)
    assert e["io"] == pytest.approx(16 * d(record, "E_IO"), rel=1e-12)
    assert e["conventional_pre"] == 0
    cycles = record["cycles"]
    assert record["residency_cycles"] == dict(active_standby=cycles - act + 1, precharged_standby=act - 1,
                                              salp_extra_subarray_cycles=0)
    assert record["totals_nj"]["dynamic_comparable"] == pytest.approx(
        record["totals_nj"]["dynamic"] - e["io"], rel=1e-12)
    assert oracle.check(record) == []


def test_isolated_read_peak_hand_computed(tmp_path):
    dut = harness(tmp_path)
    dut.send_request("Read", dut.addr_vec(Rank=0, BankGroup=0, Bank=0, Row=5, Column=0))
    dut.run_until_idle(64)
    record = finish(dut, tmp_path, pad=1400)
    a, r = dut.history[0].clk, dut.history[1].clk
    assert r - a + d(record, "nBL") <= 26  # the RD lies inside every tFAW window starting at a
    tck = record["tck_ps"] / 1000.0
    e_act, e_rd = CHIPS * d(record, "E_ACT"), CHIPS * d(record, "E_RD") + d(record, "E_IO")
    bg = CHIPS * d(record, "P_ACT_STBY") * tck / 1000.0
    peaks = record["peak_power_mw"]
    # tFAW (26 < nRAS = 39): 26/39 of the ACT plus the whole RD.
    dyn_faw = 26 / 39 * e_act + e_rd
    assert peaks["tFAW"]["dynamic"] == pytest.approx(dyn_faw / (26 * tck) * 1000, rel=1e-9)
    assert peaks["tFAW"]["total"] == pytest.approx((dyn_faw + 26 * bg) / (26 * tck) * 1000, rel=1e-9)
    assert a <= peaks["tFAW"]["start_cycle_dynamic"] <= r
    # tRC and 1 us contain the whole ACT and RD; the unique total peak starts at the ACT.
    for name, w in (("tRC", 55), ("1us", 1201)):
        assert peaks[name]["dynamic"] == pytest.approx((e_act + e_rd) / (w * tck) * 1000, rel=1e-9)
        assert peaks[name]["total"] == pytest.approx((e_act + e_rd + w * bg) / (w * tck) * 1000, rel=1e-9)
        assert peaks[name]["start_cycle"] == a
    check_peaks(record, [(h.clk, h.command, 0, False) for h in dut.history])


def test_two_overlapping_reads_peak(tmp_path):
    dut = harness(tmp_path, peak_windows_ck=[1, 4, 26, 55])
    dut.send_request("Read", dut.addr_vec(Rank=0, BankGroup=0, Bank=0, Row=5, Column=0))
    dut.send_request("Read", dut.addr_vec(Rank=0, BankGroup=1, Bank=0, Row=9, Column=0))
    dut.run_until_idle(64)
    record = finish(dut, tmp_path, pad=100)
    history = dut.history
    assert [h.command for h in history] == ["ACT", "ACT", "RD", "RD"]
    assert history[1].clk - history[0].clk < 39  # the two ACT intervals overlap
    banks = {(0, 0): 0, (1, 0): 4}
    check_peaks(record, [(h.clk, h.command, banks[(h.addr_vec[2], h.addr_vec[3])], False) for h in history])
    # Hand: 1-cycle peak is two overlapping ACT rates (plus a RD burst if aligned).
    tck = record["tck_ps"] / 1000.0
    two_act = 2 * CHIPS * d(record, "E_ACT") / 39
    assert record["peak_power_mw"]["1ck"]["dynamic"] >= two_act / tck * 1000 * (1 - 1e-12)


def test_refresh_energy_and_peak(tmp_path):
    dut = harness(tmp_path, refresh=ramulator.refresh_manager.AllBank())
    for _ in range(2 * 9364 + 600):
        dut.tick()
    record = finish(dut, tmp_path)
    refs = [h for h in dut.history if h.command == "REFab"]
    assert len(refs) == 2 and len(dut.history) == 2
    assert record["energy_nj"]["ref"] == pytest.approx(2 * CHIPS * 93.6, rel=1e-3)
    assert record["totals_nj"]["refresh"] == record["energy_nj"]["ref"]
    assert record["residency_cycles"]["active_standby"] == 0  # background continues; banks closed
    tck = record["tck_ps"] / 1000.0
    bg = CHIPS * d(record, "P_PRE_STBY") * tck / 1000.0
    ref_rate = CHIPS * d(record, "E_REF") / d(record, "nRFC")
    for name, w in (("tFAW", 26), ("tRC", 55), ("1us", 1201)):
        within = min(w, d(record, "nRFC"))
        expected = (within * ref_rate + w * bg) / (w * tck) * 1000
        assert record["peak_power_mw"][name]["total"] == pytest.approx(expected, rel=1e-9)
        assert record["peak_power_mw"][name]["dynamic"] == 0
    check_peaks(record, [(h.clk, h.command, 0, False) for h in dut.history])
    assert oracle.check(record) == []


def test_precharge_all_closes_open_banks(tmp_path):
    dut = harness(tmp_path, refresh=ramulator.refresh_manager.AllBank())
    dut.send_request("Read", dut.addr_vec(Rank=0, BankGroup=0, Bank=0, Row=5, Column=0))
    dut.send_request("Read", dut.addr_vec(Rank=0, BankGroup=2, Bank=1, Row=7, Column=0))
    for _ in range(9364 + 800):
        dut.tick()
    record = finish(dut, tmp_path)
    assert [h.command for h in dut.history] == ["ACT", "ACT", "RD", "RD", "PREab", "REFab"]
    assert record["pre_all_closed_banks"] == 2
    assert record["energy_nj"]["conventional_pre"] == pytest.approx(2 * CHIPS * d(record, "E_PRE"), rel=1e-12)
    preab = dut.history[4].clk
    assert record["residency_cycles"]["active_standby"] == preab - dut.history[0].clk
    banks = {(0, 0): 0, (2, 1): 9}
    check_peaks(record, [(h.clk, h.command, banks.get((h.addr_vec[2], h.addr_vec[3]), -1), False)
                         for h in dut.history])
    assert oracle.check(record) == []


def test_short_run_reports_partial_window(tmp_path):
    record = finish(harness(tmp_path), tmp_path, pad=10)
    window = record["peak_power_mw"]["1us"]
    assert window["full_window"] is False
    assert window["total"] == pytest.approx(46.8 * CHIPS, rel=1e-9)  # precharged standby only


@pytest.fixture(scope="module")
def gemm_runs(tmp_path_factory):
    out = tmp_path_factory.mktemp("gemm")
    layout, trace = _generate("MIMDRAM-InterMatFirst-int8", banks=(0, 1))
    path = _write_artifacts(layout, trace, out)
    runs = {}
    for energy in (False, True):
        config = controller()
        config["pud_placement_profile"] = "MIMDRAM_DDR4_8Gb_x8_v1"
        plugins = [dict(impl="CmdTraceRecorder", path=str(out / f"cmd{int(energy)}.csv"))]
        if energy:
            plugins.append(dict(impl="PuDEnergy", path=str(out / "energy.json"), trace_path=str(out / "win.csv")))
        config["controller_plugins"] = plugins
        sim = ramulator.Simulation(dict(impl="PuDTrace", clock_ratio=1, path=str(path)),
                                   dict(impl="GenericDRAM", clock_ratio=1,
                                        channel_mapper=dict(impl="CacheLineInterleave"), controllers=[config]))
        sim.run()
        stats = sim.stats
        sim.finalize()
        runs[energy] = dict(stats=stats, commands=(out / f"cmd{int(energy)}.csv.ch0").read_bytes())
    runs["record"] = read_record(out / "energy.json")
    runs["window_trace"] = list(csv.DictReader(open(str(out / "win.csv") + ".ch0")))
    runs["trace_path"] = path
    return runs


def test_plugin_is_observation_only_on_gemm(gemm_runs):
    assert gemm_runs[True]["commands"] == gemm_runs[False]["commands"]
    # Statistics differ only in the listed plugin components.
    def strip(stats):
        if isinstance(stats, dict):
            return {k: strip(v) for k, v in stats.items() if k != "controller_plugin"}
        return stats
    with_plugin, without = gemm_runs[True]["stats"], gemm_runs[False]["stats"]
    assert strip(with_plugin) == strip(without)
    assert strip(with_plugin) != with_plugin
    assert gemm_runs["record"]["cycles"] == gemm_runs[False]["stats"]["memory_system"]["controller"]["cycles"]


def test_gemm_record_matches_oracle_and_counts(gemm_runs):
    record = gemm_runs["record"]
    assert oracle.check(record) == []
    rows = list(csv.DictReader(gemm_runs[True]["commands"].decode().splitlines()))
    issued = sum(sum(v.values()) for v in record["command_counts"].values())
    assert issued == len(rows)
    mov = sum(sum(record["command_counts"].get(k, {}).values())
              for k in ("ACT_MOV", "RD_MOV", "WR_MOV", "PREpb_MOV"))
    assert record["unmodelled_commands"] == mov > 0
    totals = record["totals_nj"]
    assert totals["total"] == pytest.approx(totals["dynamic"] + totals["background"] + totals["refresh"], rel=1e-12)
    assert record["residency_cycles"]["active_standby"] + record["residency_cycles"]["precharged_standby"] == \
        record["cycles"]
    for window in record["peak_power_mw"].values():
        assert window["dynamic"] <= window["total"]
        assert window["total"] <= record["envelopes_mw"]["idd7"]


def test_gemm_window_trace_sums(gemm_runs):
    record, rows = gemm_runs["record"], gemm_runs["window_trace"]
    assert sum(int(r["cycles"]) for r in rows) == record["cycles"]
    assert all(int(r["cycles"]) == 1201 for r in rows[:-1])
    assert sum(int(r["commands"]) for r in rows) == sum(sum(v.values()) for v in record["command_counts"].values())
    totals = record["totals_nj"]
    assert sum(float(r["background_nj"]) for r in rows) == pytest.approx(totals["background"], rel=1e-9)
    # Spread energy of the last events may extend past the final cycle.
    assert sum(float(r["dynamic_nj"]) for r in rows) == pytest.approx(totals["dynamic"], rel=1e-4)
    assert sum(float(r["dynamic_nj"]) for r in rows) <= totals["dynamic"] * (1 + 1e-12)


# ---------------------------------------------------------------- k scaling (E §4)

CTX = "0 0 0 0"  # Channel Rank BankGroup Bank


def v3_run(tmp_path, body, name="run", set_max=1, energy=True, **plugin):
    """Run a PUD_TRACE 3 body; return (record or None, issued command rows)."""
    path = tmp_path / f"{name}.trace"
    path.write_text("PUD_TRACE 3\nPROFILE " + placement_profile()["name"] +
                    "\nBANK_LEVELS Channel Rank BankGroup Bank\nBANK_SIZES 1 1 4 4\n" + body)
    config = controller()
    config["pud_placement_profile"] = "MIMDRAM_DDR4_8Gb_x8_v1"
    config["pud_subarray_set_max"] = set_max
    recorder = tmp_path / f"{name}.csv"
    config["controller_plugins"] = [dict(impl="CmdTraceRecorder", path=str(recorder))]
    if energy:
        config["controller_plugins"].append(dict(impl="PuDEnergy", path=str(tmp_path / f"{name}.json"), **plugin))
    sim = ramulator.Simulation(dict(impl="PuDTrace", clock_ratio=1, path=str(path)),
                               dict(impl="GenericDRAM", clock_ratio=1,
                                    channel_mapper=dict(impl="CacheLineInterleave"), controllers=[config]))
    sim.run()
    sim.finalize()
    with open(str(recorder) + ".ch0") as stream:
        commands = list(csv.DictReader(stream))
    return (read_record(tmp_path / f"{name}.json") if energy else None), commands


def set_cycles(cmds, k_of):
    """Sum of (k-1) * (terminal PREpb clock - first occurrence clock) over the
    PuD requests of ``cmds`` (no preparatory PRE); ``k_of(i, bank)`` gives the
    k of the i-th request of a Bank."""
    total, start, index = 0, {}, {}
    for row in cmds:
        bank, clk = (row["BankGroup"], row["Bank"]), int(row["clock"])
        start.setdefault(bank, clk)
        if row["command"] == "PREpb":
            i = index.get(bank, 0)
            total += (k_of(i, bank) - 1) * (clk - start.pop(bank))
            index[bank] = i + 1
    return total


# Rows 4096.. lie in subarray 4 (1024 rows per subarray), aligned for k <= 4.
K_REQUESTS = {"MAJ3": "MAJ3 {ctx} 0 127 {k} 4096 4097 4098",
              "NOT": "NOT {ctx} 0 127 {k} 4096",
              "RowCopy": "RowCopy {ctx} 0 127 {k} 4096 4097 4098"}


@pytest.mark.parametrize("op", K_REQUESTS)
def test_k4_request_scales_primary_and_upper(tmp_path, op):
    line = K_REQUESTS[op]
    body = "PHASE 0 pud\nCHAIN 0\n{}\n"
    one, cmds1 = v3_run(tmp_path, body.format(line.format(ctx=CTX, k=1)), "k1", peak_windows_ck=[3, 26, 55])
    four, cmds4 = v3_run(tmp_path, body.format(line.format(ctx=CTX, k=4)), "k4", set_max=4,
                         peak_windows_ck=[3, 26, 55])
    assert four["subarray_count_source"] == "request_operands"
    assert [r["clock"] for r in cmds1] == [r["clock"] for r in cmds4]  # no edge penalty by default
    assert four["cycles"] == one["cycles"]
    primary = 0.496 + 0.504 * 4
    assert sum(one["energy_nj"][c] for c in PUD) > 0
    for c in PUD:
        assert four["energy_nj"][c] == pytest.approx(primary * one["energy_nj"][c], rel=1e-12), c
        assert four["energy_upper_nj"][c] == pytest.approx(4 * one["energy_nj"][c], rel=1e-12), c
    assert four["totals_nj"]["dynamic"] == pytest.approx(primary * one["totals_nj"]["dynamic"], rel=1e-12)
    assert four["totals_nj"]["dynamic_upper"] == pytest.approx(4 * one["totals_nj"]["dynamic"], rel=1e-12)
    # Every PuD-phase role is counted under k = 4.
    assert all(list(v) == ["4"] for v in four["command_counts"].values())
    assert {r: v["4"] for r, v in four["command_counts"].items()} == \
        {r: v["1"] for r, v in one["command_counts"].items()}
    # SALP term: (k-1) extra open subarrays from the first occurrence to the terminal PRE.
    first, last = int(cmds4[0]["clock"]), int(cmds4[-1]["clock"])
    assert four["residency_cycles"]["salp_extra_subarray_cycles"] == 3 * (last - first)
    assert one["residency_cycles"]["salp_extra_subarray_cycles"] == 0
    tck = four["tck_ps"] / 1000.0
    assert four["energy_nj"]["background_salp_extra"] == pytest.approx(
        CHIPS * d(four, "P_SALP_EXTRA") * tck / 1000 * 3 * (last - first), rel=1e-12)
    for c in ("background_active", "background_precharged"):
        assert four["energy_nj"][c] == one["energy_nj"][c]
    assert four["totals_nj"]["background"] == pytest.approx(
        one["totals_nj"]["background"] + four["energy_nj"]["background_salp_extra"], rel=1e-12)
    issued = [(int(r["clock"]), r["command"], 0, True) for r in cmds4]
    check_peaks(four, issued, k=4)
    check_peaks(one, issued, k=1)
    assert oracle.check(four) == [] and oracle.check(one) == []


def test_salp_term_over_overlapping_set_contexts(tmp_path):
    # Two k = 4 contexts in different Banks overlap; a k = 2 NOT follows in Bank 0.
    body = ("PHASE 0 pud\nCHAIN 0\nMAJ3 0 0 0 0 0 127 4 4096 4097 4098\nNOT 0 0 0 0 0 127 2 8192\n"
            "CHAIN 1\nMAJ3 0 0 1 0 0 127 4 4096 4097 4098\n")
    record, cmds = v3_run(tmp_path, body, "overlap", set_max=4)
    expected = set_cycles(cmds, lambda i, bank: 2 if i == 1 else 4)
    assert record["residency_cycles"]["salp_extra_subarray_cycles"] == expected
    starts = [int(r["clock"]) for r in cmds if r["command"] == "ACT_PUD_OC"]
    pres = [int(r["clock"]) for r in cmds if r["command"] == "PREpb"]
    assert sorted(starts)[1] < min(pres)  # the two MAJ3 contexts are open at the same time
    counts = record["command_counts"]
    assert counts["PREpb_PUD"] == {"2": 1, "4": 2} and counts["N"] == {"2": 1}
    assert oracle.check(record) == []


def test_set_request_plugin_is_observation_only(tmp_path):
    body = ("PHASE 0 pud\n" + "".join(f"CHAIN {b}\nMAJ3 0 0 {b} 0 0 127 4 4096 4097 4098\n"
                                      f"NOT 0 0 {b} 0 0 127 4 8192\n" for b in range(4)))
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    _, without = v3_run(tmp_path / "a", body, set_max=4, energy=False)
    record, with_plugin = v3_run(tmp_path / "b", body, set_max=4)
    assert without == with_plugin
    assert oracle.check(record) == []


def test_v3_host_traffic_read_write_and_io_energy(tmp_path):
    # WR then RD bursts to one row, then a k = 4 NOT in the same Bank: the NOT
    # needs a preparatory PRE of the open row (conventional, counted at k = 1).
    body = f"PHASE 0 x\nCHAIN 0\nWR {CTX} 10 0 16\nRD {CTX} 10 0 24\nNOT {CTX} 0 127 4 4096\n"
    record, cmds = v3_run(tmp_path, body, "host", set_max=4)
    names = [r["command"] for r in cmds]
    assert names.count("WR") == 16 and names.count("RD") == 24 and names.count("ACT") == 1
    e, counts = record["energy_nj"], record["command_counts"]
    assert counts["WR"] == {"1": 16} and counts["RD"] == {"1": 24} and counts["ACT"] == {"1": 1}
    assert counts["PREpb"] == {"1": 1} and counts["PREpb_PUD"] == {"4": 1}
    assert e["wr"] == pytest.approx(16 * CHIPS * d(record, "E_WR"), rel=1e-12)
    assert e["rd"] == pytest.approx(24 * CHIPS * d(record, "E_RD"), rel=1e-12)
    assert e["io"] == pytest.approx(40 * d(record, "E_IO"), rel=1e-12)
    assert d(record, "E_IO") == pytest.approx(11.3 * 512 / 1000, rel=1e-12)
    assert e["conventional_act"] == pytest.approx(CHIPS * d(record, "E_ACT"), rel=1e-12)
    assert e["conventional_pre"] == pytest.approx(CHIPS * d(record, "E_PRE"), rel=1e-12)
    for c in ("conventional_act", "conventional_pre", "rd", "wr", "io"):
        assert record["energy_upper_nj"][c] == e[c]  # conventional energy is not k-scaled
    assert e["pud_pre"] == pytest.approx((0.496 + 0.504 * 4) * CHIPS * d(record, "E_PRE"), rel=1e-12)
    totals = record["totals_nj"]
    assert totals["io"] == e["io"]
    assert totals["dynamic_comparable"] == pytest.approx(totals["dynamic"] - e["io"], rel=1e-12)
    # The preparatory PRE is a prerequisite, not occurrence 0: the SALP term
    # runs from the first PuD occurrence to the terminal PRE.
    first = next(int(r["clock"]) for r in cmds if r["command"].startswith("ACT_PUD"))
    assert record["residency_cycles"]["salp_extra_subarray_cycles"] == 3 * (int(cmds[-1]["clock"]) - first)
    assert oracle.check(record) == []
