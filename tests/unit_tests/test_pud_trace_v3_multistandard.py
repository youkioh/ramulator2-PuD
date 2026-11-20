"""PUD_TRACE 3 on multi-channel PuD standards (GDDR7, HBM3).

Phase barriers across Channel controllers, WR/RD records off Channel 0,
write completion, k-subarray-set ingress and the ideal cap, and ordering of
ordinary traffic against a live set request in one Bank.

Authority: docs/pud/decisions/pud-e2e-attention-host-model.md §3-§4 and
pud-fullrow-salp-du-workload.md §3.
"""
import csv

import pytest
import ramulator
from tools.pud_gemv_generator.generator import placement_profile
from tools.pud_gemv_generator.targets import target_config

TARGETS = ["GDDR7", "HBM3"]
PUD_TYPES = {"2", "3", "4", "5", "6"}
# Write-data end of each target's WR (its WR->PRE expression less nWR).
WRITE_LATENCY = {"GDDR7": ("nWL", "nBL"), "HBM3": ("nCWL", "nBL")}


def profile(target):
    return placement_profile(target)


def header(target):
    g = profile(target)
    return (f"PUD_TRACE 3\nPROFILE {g['name']}\nBANK_LEVELS " + " ".join(g["bank_levels"])
            + "\nBANK_SIZES " + " ".join(map(str, g["bank_sizes"])) + "\n")


def ctx(target, channel=0, bank=0):
    """Bank context: Channel, then zeros, with the innermost Bank index last."""
    levels = profile(target)["bank_levels"]
    return " ".join(map(str, [channel] + [0] * (len(levels) - 2) + [bank]))


def full_mats(target):
    return f"0 {profile(target)['mats_per_chip'] - 1}"


def subarrays(target):
    g = profile(target)
    return g["rows_per_bank"] // g["rows_per_subarray"]


def timing(target, name):
    dram = target_config(target)["dram"]
    return dram.to_config()["timing"][dram.timing_params.index(name)]


def write_latency(target):
    return sum(timing(target, name) for name in WRITE_LATENCY[target])


def run(target, tmp_path, body, **params):
    c = target_config(target)
    path, recorder = tmp_path / "input.trace", tmp_path / "commands.csv"
    path.write_text(header(target) + body)
    config = dict(impl=c["controller"], dram=c["dram"].to_config(), pud_placement_profile=c["profile"],
                  scheduler=dict(impl="FRFCFS"), refresh_manager=dict(impl="NoRefresh"),
                  row_policy=dict(impl="Open"), addr_mapper=dict(impl="RoBaRaCoCh"),
                  controller_plugins=[dict(impl="CmdTraceRecorder", path=str(recorder))], **params)
    sim = ramulator.Simulation(dict(impl="PuDTrace", clock_ratio=1, path=str(path)),
                               dict(impl="GenericDRAM", clock_ratio=1,
                                    channel_mapper=dict(impl="CacheLineInterleave", interleave_bits=0),
                                    controllers=[config] * c["channels"]))
    sim.run()
    front = sim.stats["frontend"]
    sim.finalize()
    commands = {}
    for channel in range(c["channels"]):
        with open(f"{recorder}.ch{channel}") as stream:
            commands[channel] = list(csv.DictReader(stream))
    return front, commands


def clocks(rows, *names):
    return [int(r["clock"]) for r in rows if not names or r["command"] in names]


# ---- phases across controllers, WR/RD off Channel 0 ------------------------

@pytest.mark.parametrize("target", TARGETS)
def test_phase_barrier_spans_controllers_and_bursts_reach_their_channel(target, tmp_path):
    last = profile(target)["bank_sizes"][0] - 1
    body = (f"PHASE 0 w\nCHAIN 0\nWR {ctx(target, 2)} 10 0 4\nCHAIN 1\nWR {ctx(target, last, 1)} 30 5 2\n"
            f"PHASE 1 mix\nCHAIN 0\nRD {ctx(target, 2)} 10 0 4\n"
            f"CHAIN 1\nNOT {ctx(target, 0)} {full_mats(target)} 1 20\n"
            f"CHAIN 2\nNOT {ctx(target, last)} {full_mats(target)} 1 40\n"
            "PHASE 2 h\nHOST 3\n")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    plain, plain_cmds = run(target, tmp_path / "a", body)
    delayed, delayed_cmds = run(target, tmp_path / "b", body, write_completion_delay=True)

    for front, commands in ((plain, plain_cmds), (delayed, delayed_cmds)):
        starts, ends = front["phase_start_cycles"], front["phase_end_cycles"]
        assert front["phase_ids"] == [0, 1, 2] and starts[1:] == ends[:-1]
        assert front["host_writes_completed"] == 6 and front["host_reads_completed"] == 4
        assert front["physical_requests_completed"] == 2
        # Bursts are issued only on their own Channel, at the addressed columns.
        for channel, rows in commands.items():
            assert {int(r["Channel"]) for r in rows} <= {channel}
            access = [(r["command"], r["Row"], int(r["Column"])) for r in rows if r["command"] in ("WR", "RD")]
            expected = {2: [("WR", "10", b) for b in range(4)] + [("RD", "10", b) for b in range(4)],
                        last: [("WR", "30", 5), ("WR", "30", 6)]}.get(channel, [])
            assert sorted(access) == sorted(expected)
        # Barrier: nothing of phase 1 issues on any Channel before phase 0 ends.
        assert max(clocks(commands[2], "WR") + clocks(commands[last], "WR")) <= ends[0]
        phase1 = clocks(commands[2], "RD") + clocks(commands[0]) + [
            int(r["clock"]) for r in commands[last] if r["type"] in PUD_TYPES]
        assert min(phase1) > ends[0]
        assert ends[2] == ends[1] + 3

    # Write completion delays the end of the write-only phase by the target's
    # WL + BL. Phase 0 commands are unchanged; the PuD requests, which only
    # wait for the barrier, shift by exactly that amount. (Phase 1 RDs here
    # stay bound by WR-to-RD turnaround, not by the barrier.)
    shift = write_latency(target)
    end = plain["phase_end_cycles"][0]
    assert end == max(clocks(plain_cmds[2], "WR") + clocks(plain_cmds[last], "WR"))
    assert delayed["phase_end_cycles"] == [e + shift for e in plain["phase_end_cycles"]]
    for channel, rows in plain_cmds.items():
        before = [r for r in rows if int(r["clock"]) <= end]
        assert delayed_cmds[channel][:len(before)] == before
        pud = [int(r["clock"]) + shift for r in rows if r["type"] in PUD_TYPES]
        assert [int(r["clock"]) for r in delayed_cmds[channel] if r["type"] in PUD_TYPES] == pud


# ---- k-subarray sets: ingress validation and the ideal cap -----------------

@pytest.mark.parametrize("target", TARGETS)
def test_set_ingress_validation(target, tmp_path):
    rows = profile(target)["rows_per_subarray"]
    mats, n = full_mats(target), subarrays(target)
    good = f"PHASE 0 p\nCHAIN 0\nNOT {ctx(target, 1)} {mats} 2 {2 * rows + 7}\n"
    with pytest.raises(RuntimeError, match="admission cap"):
        run(target, tmp_path, good)
    front, commands = run(target, tmp_path, good, pud_subarray_set_max=2)
    assert front["physical_requests_completed"] == 1
    assert {r["Row"] for r in commands[1] if r["type"] in PUD_TYPES} == {str(2 * rows + 7)}
    bad = {
        "above_cap": (f"NOT {ctx(target, 1)} {mats} 4 {4 * rows}", "admission cap"),
        "misaligned": (f"NOT {ctx(target, 1)} {mats} 2 {rows + 7}", "not aligned to its size 2"),
        "outside_bank": (f"NOT {ctx(target, 1)} {mats} 2 {(n - 1) * rows}", "subarray set exceeds the Bank"),
        "partial_mats": (f"NOT {ctx(target, 1)} 0 3 2 {2 * rows}", "full logical mat range"),
        "operands_disagree": (f"RowCopy {ctx(target, 1)} {mats} 2 {2 * rows} {4 * rows}", "share Bank and subarray context"),
    }
    for case, (record, message) in bad.items():
        (tmp_path / case).mkdir()
        with pytest.raises(RuntimeError, match=message):
            run(target, tmp_path / case, f"PHASE 0 p\nCHAIN 0\n{record}\n", pud_subarray_set_max=2)


@pytest.mark.parametrize("target", TARGETS)
def test_ideal_flag_admits_whole_bank_sets(target, tmp_path):
    n, mats = subarrays(target), full_mats(target)
    body = f"PHASE 0 p\nCHAIN 0\nMAJ3 {ctx(target, 3)} {mats} {n} 10 11 12\n"
    single = f"PHASE 0 p\nCHAIN 0\nMAJ3 {ctx(target, 3)} {mats} 1 10 11 12\n"
    (tmp_path / "ideal").mkdir()
    (tmp_path / "single").mkdir()
    front, commands = run(target, tmp_path / "ideal", body, pud_subarray_set_ideal=True)
    _, reference = run(target, tmp_path / "single", single)
    assert front["physical_requests_completed"] == 1
    assert commands[3] == reference[3]  # Same timing as k = 1 without a penalty.
    if n > 16:
        with pytest.raises(RuntimeError, match="exceeds the admission cap 16"):
            run(target, tmp_path, body, pud_subarray_set_max=16)
    else:
        front, commands = run(target, tmp_path, body, pud_subarray_set_max=16)
        assert commands[3] == reference[3]


# ---- ordinary traffic and a live set request in one Bank -------------------

def assert_no_access_inside_live_pud(rows):
    live = False
    for row in rows:
        if row["type"] in PUD_TYPES and row["command"].startswith("ACT_PUD"):
            live = True
        elif row["type"] in PUD_TYPES and row["command"] == "PREpb" and live:
            live = False  # terminal PRE closes the live context
        else:
            assert not (live and row["command"] in ("RD", "WR", "ACT")), row
    assert not live


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("pud_first", [True, False])
def test_ordinary_traffic_never_enters_a_live_set_request(target, pud_first, tmp_path):
    rows, mats = profile(target)["rows_per_subarray"], full_mats(target)
    pud = f"CHAIN 0\nNOT {ctx(target, 1)} {mats} 2 20\n"
    host = f"CHAIN 1\nRD {ctx(target, 1)} {rows + 6} 0 4\nCHAIN 2\nWR {ctx(target, 1)} {5 * rows} 0 4\n"
    body = "PHASE 0 a\n" + (pud + host if pud_first else host + pud)
    front, commands = run(target, tmp_path, body, pud_subarray_set_max=2, write_completion_delay=True)
    assert front["physical_requests_completed"] == 1
    assert front["host_reads_completed"] == front["host_writes_completed"] == 4
    bank = [r for r in commands[1] if r["Bank"] == "0"]
    assert_no_access_inside_live_pud(bank)
    pud_clocks = [int(r["clock"]) for r in bank if r["type"] in PUD_TYPES and r["command"] != "PREpb"]
    access = clocks(bank, "RD", "WR")
    assert len(access) == 8
    # The set covers the RD row's subarray; all accesses lie outside its context.
    terminal = max(int(r["clock"]) for r in bank if r["type"] in PUD_TYPES)
    assert all(c < min(pud_clocks) or c > terminal for c in access)
