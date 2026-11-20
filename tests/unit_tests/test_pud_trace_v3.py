"""PUD_TRACE 3: phases, HOST delays, WR/RD records, subarray sets, write completion.

Authority: docs/pud/decisions/pud-e2e-attention-host-model.md §3-§4 and
pud-fullrow-salp-du-workload.md §3.
"""
import csv

import pytest
import ramulator
from tools.pud_gemv_generator.generator import placement_profile
from tools.pud_gemv_generator.targets import target_config

CTX = "0 0 0 0"  # Channel Rank BankGroup Bank
PUD_TYPES = {"2", "3", "4", "5", "6"}


def header(version=3):
    name = placement_profile("DDR4")["name"]
    first = "PUD_TRACE" if version == 1 else f"PUD_TRACE {version}"
    if version == 1:
        return f"{first}\nPROFILE {name}\nRANKS 1\n"
    return f"{first}\nPROFILE {name}\nBANK_LEVELS Channel Rank BankGroup Bank\nBANK_SIZES 1 1 4 4\n"


def timing(name):
    dram = target_config("DDR4")["dram"]
    return dram.to_config()["timing"][dram.timing_params.index(name)]


def simulation(path, recorder=None, refresh="NoRefresh", frontend=None, **params):
    c = target_config("DDR4")
    config = dict(impl="GenericDDR", dram=c["dram"].to_config(), pud_placement_profile=c["profile"],
                  scheduler=dict(impl="FRFCFS"), refresh_manager=dict(impl=refresh),
                  row_policy=dict(impl="Open"), addr_mapper=dict(impl="RoBaRaCoCh"), **params)
    if recorder:
        config["controller_plugins"] = [dict(impl="CmdTraceRecorder", path=str(recorder))]
    return ramulator.Simulation(dict(impl="PuDTrace", clock_ratio=1, path=str(path), **(frontend or {})),
                                dict(impl="GenericDRAM", clock_ratio=1,
                                     channel_mapper=dict(impl="CacheLineInterleave"),
                                     controllers=[config]))


def run(tmp_path, body, version=3, **kwargs):
    path, recorder = tmp_path / "input.trace", tmp_path / "commands.csv"
    path.write_text(header(version) + body)
    sim = simulation(path, recorder, **kwargs)
    sim.run()
    stats = sim.stats
    sim.finalize()
    with open(str(recorder) + ".ch0") as stream:
        commands = list(csv.DictReader(stream))
    controller = stats["memory_system"]["controller"]
    return stats["frontend"], controller, commands


def bank(b, bg=0):
    return f"0 0 {bg} {b}"


# ---- grammar ---------------------------------------------------------------

BAD = {
    "chain_before_phase": "CHAIN 0\n",
    "host_before_phase": "HOST 5\n",
    "record_before_phase": f"NOT {CTX} 0 127 1 10\n",
    "phase_not_zero": "PHASE 1 a\n",
    "phase_gap": "PHASE 0 a\nPHASE 2 b\n",
    "phase_repeat": "PHASE 0 a\nPHASE 0 b\n",
    "phase_non_integer": "PHASE x a\n",
    "phase_no_label": "PHASE 0\n",
    "phase_extra_token": "PHASE 0 a b\n",
    "host_twice": "PHASE 0 a\nHOST 1\nHOST 2\n",
    "host_negative": "PHASE 0 a\nHOST -1\n",
    "host_arity": "PHASE 0 a\nHOST 1 2\n",
    "host_label": "PHASE 0 a\nHOST x\n",
    "chain_scope_is_phase": f"PHASE 0 a\nCHAIN 0\nNOT {CTX} 0 127 1 10\nPHASE 1 b\nNOT {CTX} 0 127 1 11\n",
    "lc_mov": f"PHASE 0 a\nCHAIN 0\nLC-MOV {CTX} 0 0 10 0 11 0\n",
    "gb_mov": f"PHASE 0 a\nCHAIN 0\nGB-MOV {CTX} 0 1 10 0 11 0\n",
    "compute_missing_k": f"PHASE 0 a\nCHAIN 0\nNOT {CTX} 0 127 10\n",
    "compute_zero_k": f"PHASE 0 a\nCHAIN 0\nNOT {CTX} 0 127 0 10\n",
    "compute_set_outside_bank": f"PHASE 0 a\nCHAIN 0\nNOT {CTX} 0 127 2 64520\n",
    "wr_without_chain": f"PHASE 0 a\nWR {CTX} 10 0 1\n",
    "wr_zero_count": f"PHASE 0 a\nCHAIN 0\nWR {CTX} 10 0 0\n",
    "wr_negative_burst": f"PHASE 0 a\nCHAIN 0\nWR {CTX} 10 -1 2\n",
    "wr_past_row": f"PHASE 0 a\nCHAIN 0\nWR {CTX} 10 100 29\n",
    "rd_arity": f"PHASE 0 a\nCHAIN 0\nRD {CTX} 10 0\n",
    "rd_extra": f"PHASE 0 a\nCHAIN 0\nRD {CTX} 10 0 1 1\n",
    "rd_bad_row": f"PHASE 0 a\nCHAIN 0\nRD {CTX} 65536 0 1\n",
    "rd_bad_bank": "PHASE 0 a\nCHAIN 0\nRD 0 0 0 4 10 0 1\n",
    "unknown_opcode": "PHASE 0 a\nCHAIN 0\nNOP 1\n",
    "blank_line": "PHASE 0 a\n\n",
}


@pytest.mark.parametrize("case", BAD)
def test_grammar_errors(case, tmp_path):
    path = tmp_path / "bad.trace"
    path.write_text(header() + BAD[case])
    with pytest.raises(RuntimeError, match="PuDTrace line|PUD_TRACE 3"):
        simulation(path)


def test_latency_chain_ids_are_rejected_in_v3(tmp_path):
    path = tmp_path / "bad.trace"
    path.write_text(header() + f"PHASE 0 a\nCHAIN 0\nNOT {CTX} 0 127 1 10\n")
    with pytest.raises(RuntimeError, match="latency_chain_ids"):
        simulation(path, frontend=dict(latency_chain_ids=[0], latency_checkpoint_requests=[1]))


@pytest.mark.parametrize("record", ["PHASE 0 a", "HOST 5", "WR 0 0 0 0 10 0 1"])
def test_v3_keywords_are_not_v2_grammar(record, tmp_path):
    path = tmp_path / "bad.trace"
    path.write_text(header(2) + "CHAIN 0\n" + record + "\n")
    with pytest.raises(RuntimeError, match="PuDTrace line"):
        simulation(path)


def test_empty_phase_list_finishes_immediately(tmp_path):
    front, controller, commands = run(tmp_path, "")
    assert "phase_ids" in front and not front["phase_ids"]  # empty vector stat
    assert controller["cycles"] == 0 and commands == []


# ---- phase semantics -------------------------------------------------------

def test_phases_are_strictly_ordered(tmp_path):
    body = (f"PHASE 0 first\nCHAIN 0\nNOT {bank(0)} 0 127 1 10\nCHAIN 1\nMAJ3 {bank(1)} 0 127 1 10 11 12\n"
            f"PHASE 1 second\nCHAIN 0\nNOT {bank(2)} 0 127 1 10\n"
            f"PHASE 2 third\nCHAIN 7\nRowCopy {bank(3)} 0 127 1 10 11\n")
    front, controller, commands = run(tmp_path, body)
    assert front["phase_ids"] == [0, 1, 2]
    starts, ends = front["phase_start_cycles"], front["phase_end_cycles"]
    assert starts[0] == 0
    assert starts[1:] == ends[:-1]  # Phase p+1 starts the tick after phase p completes.
    assert controller["cycles"] == ends[-1]
    by_bank = {}
    for row in commands:
        by_bank.setdefault(int(row["Bank"]), []).append(int(row["clock"]))
    assert max(by_bank[0] + by_bank[1]) < ends[0] < min(by_bank[2])
    assert max(by_bank[2]) < ends[1] < min(by_bank[3])
    # Each phase ends at the departure (terminal PRE + nRP) of its last request.
    assert ends[0] == max(by_bank[0] + by_bank[1]) + timing("nRP")
    assert ends[2] == max(by_bank[3]) + timing("nRP")
    assert front["physical_requests_completed"] == 4
    assert front["host_reads_completed"] == front["host_writes_completed"] == 0


@pytest.mark.parametrize("n", [0, 1, 500, 12345])
def test_host_only_phase_lasts_exactly_n_cycles(n, tmp_path):
    front, controller, commands = run(tmp_path, f"PHASE 0 host\nHOST {n}\n")
    assert (front["phase_start_cycles"], front["phase_end_cycles"]) == ([0], [n])
    assert controller["cycles"] == n and commands == []


def test_host_phases_and_zero_length_phases_compose(tmp_path):
    body = ("PHASE 0 a\nHOST 100\nPHASE 1 transpose\nPHASE 2 b\nHOST 50\n"
            f"PHASE 3 pud\nCHAIN 0\nNOT {CTX} 0 127 1 10\nPHASE 4 transpose\nPHASE 5 c\nHOST 7\n")
    front, controller, commands = run(tmp_path, body)
    starts, ends = front["phase_start_cycles"], front["phase_end_cycles"]
    assert starts == [0, 100, 100, 150, ends[3], ends[3]]
    assert ends[:3] == [100, 100, 150] and ends[4] == ends[3] and ends[5] == ends[3] + 7
    assert min(int(r["clock"]) for r in commands) > 150
    assert controller["cycles"] == ends[5]


def test_host_cycles_bound_a_phase_with_short_traffic(tmp_path):
    body = f"PHASE 0 a\nHOST 1000\nCHAIN 0\nNOT {CTX} 0 127 1 10\nPHASE 1 b\nCHAIN 0\nNOT {CTX} 0 127 1 20\n"
    front, controller, commands = run(tmp_path, body)
    assert front["phase_end_cycles"][0] - front["phase_start_cycles"][0] == 1000
    assert min(int(r["clock"]) for r in commands if r["Row"] == "20") > 1000
    # Long traffic bounds the phase instead of HOST.
    body = f"PHASE 0 a\nHOST 5\nCHAIN 0\nNOT {CTX} 0 127 1 10\n"
    front, controller, commands = run(tmp_path, body)
    assert front["phase_end_cycles"][0] == max(int(r["clock"]) for r in commands) + timing("nRP")


@pytest.mark.parametrize("opcode,command", [("WR", "WR"), ("RD", "RD")])
@pytest.mark.parametrize("first,count", [(0, 128), (5, 7), (127, 1)])
def test_burst_records_issue_one_command_per_addressed_burst(opcode, command, first, count, tmp_path):
    body = f"PHASE 0 x\nCHAIN 3\n{opcode} 0 0 2 1 4321 {first} {count}\n"
    front, controller, commands = run(tmp_path, body)
    issued = [r for r in commands if r["command"] == command]
    assert len(issued) == count
    assert sorted((r["Channel"], r["Rank"], r["BankGroup"], r["Bank"], r["Row"], int(r["Column"]))
                  for r in issued) == [("0", "0", "2", "1", "4321", b) for b in range(first, first + count)]
    key = "host_writes_completed" if opcode == "WR" else "host_reads_completed"
    assert front[key] == count and front["physical_requests_completed"] == 0
    num = "num_write_reqs" if opcode == "WR" else "num_read_reqs"
    assert controller[num] == count
    assert controller["cycles"] == front["phase_end_cycles"][0]


def test_chain_moves_past_a_burst_record_only_after_all_bursts_complete(tmp_path):
    body = (f"PHASE 0 x\nCHAIN 0\nRD {CTX} 10 0 64\nNOT {CTX} 0 127 1 2000\n"
            f"WR {CTX} 3000 0 16\n")
    front, controller, commands = run(tmp_path, body)
    reads = [int(r["clock"]) for r in commands if r["command"] == "RD"]
    writes = [int(r["clock"]) for r in commands if r["command"] == "WR"]
    # The PuD request also owns its preparatory PRE of the row left open by RD.
    pud = [int(r["clock"]) for r in commands if r["type"] in PUD_TYPES]
    read_done = max(reads) + timing("nCL") + timing("nBL")
    assert len(reads) == 64 and len(writes) == 16 and len(pud) == 4
    assert min(pud) > read_done - 1 and min(writes) > max(pud)
    assert front["host_reads_completed"] == 64 and front["host_writes_completed"] == 16


@pytest.mark.parametrize("name,rows", [("NOT", "10"), ("MAJ3", "10 11 12"), ("RowCopy", "10 11 12"),
                                       ("NOT_COPY", "10 11"), ("MAJ5", "10 11 12 13 14")])
@pytest.mark.parametrize("mats", ["0 127", "3 40"])
def test_v3_k1_compute_matches_v2(name, rows, mats, tmp_path):
    lines = [(f"{bank(b, b % 4)}", f"{rows}") for b in range(3)]
    v2 = "".join(f"CHAIN {i}\n{name} {ctx} {mats} {r}\n{name} {ctx} {mats} {r}\n"
                 for i, (ctx, r) in enumerate(lines))
    v3 = "PHASE 0 pud\n" + "".join(f"CHAIN {i}\n{name} {ctx} {mats} 1 {r}\n{name} {ctx} {mats} 1 {r}\n"
                                   for i, (ctx, r) in enumerate(lines))
    (tmp_path / "v2").mkdir()
    (tmp_path / "v3").mkdir()
    front2, ctrl2, commands2 = run(tmp_path / "v2", v2, version=2)
    front3, ctrl3, commands3 = run(tmp_path / "v3", v3)
    assert commands2 == commands3
    assert ctrl2["cycles"] == ctrl3["cycles"] == front3["phase_end_cycles"][0]
    for key in ("physical_requests_submitted", "physical_requests_completed",
                "physical_command_occurrences_completed", "physical_requests_peak_inflight"):
        assert front2[key] == front3[key]


def test_set_requests_need_the_cap(tmp_path):
    body = f"PHASE 0 pud\nCHAIN 0\nMAJ3 {CTX} 0 127 2 2048 2049 2050\n"
    with pytest.raises(RuntimeError, match="admission cap"):
        run(tmp_path, body)
    front, controller, commands = run(tmp_path, body, pud_subarray_set_max=2)
    assert front["physical_requests_completed"] == 1
    assert [r["command"] for r in commands] == ["ACT_PUD_OC", "ACT_PUD", "ACT_PUD_S", "PREpb"]
    assert [r["Row"] for r in commands] == ["2048", "2049", "2050", "2050"]
    # Same timing as k = 1 without a penalty.
    _, _, single = run(tmp_path, body.replace(" 2 2048", " 1 2048"))
    assert [r["clock"] for r in single] == [r["clock"] for r in commands]


def test_set_requests_in_one_bank_serialize_unless_identical_set_and_disjoint_mats(tmp_path):
    body = (f"PHASE 0 pud\nCHAIN 0\nNOT {CTX} 0 127 4 4096\n"
            f"CHAIN 1\nNOT {CTX} 0 127 4 8192\nCHAIN 2\nNOT {bank(1)} 0 127 4 4096\n")
    front, controller, commands = run(tmp_path, body, pud_subarray_set_max=4)
    first = {(r["Bank"], r["Row"]): int(r["clock"]) for r in commands if r["command"] == "ACT_PUD_S_OC"}
    pre = {(r["Bank"], r["Row"]): int(r["clock"]) for r in commands if r["command"] == "PREpb"}
    # Different Bank: concurrent. Same Bank, disjoint sets: serialized through recovery.
    assert first[("1", "4096")] < pre[("0", "4096")]
    later, earlier = sorted([("0", "4096"), ("0", "8192")], key=lambda key: first[key], reverse=True)
    assert first[later] >= pre[earlier] + timing("nRP")


# ---- write completion and refresh -----------------------------------------

def test_write_completion_delay_extends_a_write_phase_by_cwl_plus_bl(tmp_path):
    body = f"PHASE 0 wr\nCHAIN 0\nWR {CTX} 10 0 128\nCHAIN 1\nWR {bank(1)} 10 0 64\nPHASE 1 h\nHOST 3\n"
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    plain, plain_ctrl, plain_cmds = run(tmp_path / "a", body)
    delayed, delayed_ctrl, delayed_cmds = run(tmp_path / "b", body, write_completion_delay=True)
    assert plain_cmds == delayed_cmds
    shift = timing("nCWL") + timing("nBL")
    assert delayed["phase_end_cycles"][0] == plain["phase_end_cycles"][0] + shift
    assert delayed["phase_end_cycles"][1] == plain["phase_end_cycles"][1] + shift
    assert plain["phase_end_cycles"][0] == max(int(r["clock"]) for r in plain_cmds)
    assert delayed["host_writes_completed"] == plain["host_writes_completed"] == 192


def test_write_completion_delay_does_not_change_reads_or_pud(tmp_path):
    body = f"PHASE 0 x\nCHAIN 0\nRD {CTX} 10 0 32\nNOT {CTX} 0 127 1 2000\n"
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    plain = run(tmp_path / "a", body)
    delayed = run(tmp_path / "b", body, write_completion_delay=True)
    assert plain[2] == delayed[2]
    assert plain[0]["phase_end_cycles"] == delayed[0]["phase_end_cycles"]


def test_refresh_with_phases_never_interrupts_live_pud(tmp_path):
    requests = 400
    body = "PHASE 0 wr\n" + "".join(f"CHAIN {b}\nWR {bank(b % 4, b // 4)} 30 0 32\n" for b in range(16))
    body += "PHASE 1 pud\n" + "".join(
        f"CHAIN {b}\n" + "".join(f"MAJ3 {bank(b % 4, b // 4)} 0 127 1 {10 + 3 * (i % 50)} "
                                 f"{11 + 3 * (i % 50)} {12 + 3 * (i % 50)}\n" for i in range(requests))
        for b in range(16))
    body += "PHASE 2 rd\n" + "".join(f"CHAIN {b}\nRD {bank(b % 4, b // 4)} 30 0 32\n" for b in range(16))
    body += "PHASE 3 host\nHOST 10000\n"
    front, controller, commands = run(tmp_path, body, refresh="AllBank", write_completion_delay=True)
    assert front["physical_requests_completed"] == 16 * requests
    assert front["host_writes_completed"] == front["host_reads_completed"] == 16 * 32
    nrp = timing("nRP")
    intervals, open_since = [], {}
    for row in commands:
        key = (row["BankGroup"], row["Bank"])
        if row["type"] not in PUD_TYPES:
            continue
        if row["command"].startswith("ACT_PUD"):
            open_since.setdefault(key, int(row["clock"]))
        elif row["command"] == "PREpb" and key in open_since:  # terminal, not preparatory
            intervals.append((open_since.pop(key), int(row["clock"]) + nrp))
    assert not open_since and len(intervals) == 16 * requests
    refreshes = [int(r["clock"]) for r in commands if r["command"] == "REFab"]
    pud_start, pud_end = front["phase_start_cycles"][1], front["phase_end_cycles"][1]
    assert sum(pud_start <= c <= pud_end for c in refreshes) >= 2
    assert len(refreshes) >= 3
    for clock in refreshes:
        assert not any(start <= clock < end for start, end in intervals)
    assert controller["cycles"] == front["phase_end_cycles"][-1]


# ---- synchronous completion inside burst records ---------------------------

def _counts(controller):
    return controller["num_write_reqs_coalesced"], controller["num_read_reqs_forwarded"]


def test_coalesced_writes_complete_a_whole_burst_record_inside_send(tmp_path):
    # Chain 1 buffers bursts 1-3 while chain 0 waits on burst 0; chain 0's
    # second record then coalesces into them, completing synchronously in
    # send(), and the chain advances before those bursts even issue.
    body = (f"PHASE 0 a\nCHAIN 0\nWR {CTX} 10 0 1\nWR {CTX} 10 1 3\nRD {bank(1)} 3000 0 1\n"
            f"CHAIN 1\nWR {CTX} 10 1 3\n")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    front, controller, commands = run(tmp_path / "a", body)
    assert _counts(controller) == (3, 0)
    writes = [(int(r["clock"]), int(r["Column"])) for r in commands if r["command"] == "WR"]
    assert sorted(c for _, c in writes) == [0, 1, 2, 3]
    act = next(int(r["clock"]) for r in commands if r["command"] == "ACT" and r["Row"] == "3000")
    assert act < min(clk for clk, column in writes if column > 0)
    assert front["host_writes_completed"] == 7 and front["host_reads_completed"] == 1
    # Delayed completion: burst 0 completes WL + BL after issue, so chain 0's
    # second record arrives after the buffered bursts issued and is not coalesced.
    front, controller, commands = run(tmp_path / "b", body, write_completion_delay=True)
    assert _counts(controller) == (0, 0)
    writes = [int(r["clock"]) for r in commands if r["command"] == "WR"]
    assert len(writes) == 7 and front["host_writes_completed"] == 7
    act = next(int(r["clock"]) for r in commands if r["command"] == "ACT" and r["Row"] == "3000")
    assert act >= max(writes) + timing("nCWL") + timing("nBL")


@pytest.mark.parametrize("delayed", [False, True])
def test_forwarded_reads_complete_a_burst_record(delayed, tmp_path):
    body = (f"PHASE 0 a\nCHAIN 0\nWR {CTX} 10 0 1\nRD {CTX} 10 1 3\nRD {bank(1)} 3000 0 1\n"
            f"CHAIN 1\nWR {CTX} 10 1 3\n")
    front, controller, commands = run(tmp_path, body, write_completion_delay=delayed)
    coalesced, forwarded = _counts(controller)
    reads = [r for r in commands if r["command"] == "RD" and r["Row"] == "10"]
    assert coalesced == 0 and forwarded + len(reads) == 3
    assert front["host_writes_completed"] == 4 and front["host_reads_completed"] == 4
    act = next(int(r["clock"]) for r in commands if r["command"] == "ACT" and r["Row"] == "3000")
    writes = [int(r["clock"]) for r in commands if r["command"] == "WR" and r["Column"] != "0"]
    if not delayed:
        # All three bursts forward from the write buffer before those writes issue.
        assert forwarded == 3 and act < min(writes)
    else:
        assert act > max(int(r["clock"]) for r in reads)


# ---- ordinary traffic against a live set request in one Bank ---------------

@pytest.mark.parametrize("pud_first", [True, False])
def test_ordinary_traffic_never_enters_a_live_set_request(pud_first, tmp_path):
    pud = f"CHAIN 0\nNOT {CTX} 0 127 2 20\n"
    # Row 1030 lies in subarray 1, inside the set {0, 1}; row 3000 outside it.
    host = f"CHAIN 1\nRD {CTX} 1030 0 4\nCHAIN 2\nWR {CTX} 3000 0 4\n"
    body = "PHASE 0 a\n" + (pud + host if pud_first else host + pud)
    front, controller, commands = run(tmp_path, body, pud_subarray_set_max=2, write_completion_delay=True)
    assert front["physical_requests_completed"] == 1
    assert front["host_reads_completed"] == front["host_writes_completed"] == 4
    live = False
    for row in commands:
        if row["type"] in PUD_TYPES and row["command"].startswith("ACT_PUD"):
            live = True
        elif row["type"] in PUD_TYPES and row["command"] == "PREpb" and live:
            live = False
        else:
            assert not (live and row["command"] in ("RD", "WR", "ACT")), row
    assert not live
    pud_clocks = [int(r["clock"]) for r in commands if r["type"] in PUD_TYPES]
    first_act = min(int(r["clock"]) for r in commands if r["command"].startswith("ACT_PUD"))
    access = [int(r["clock"]) for r in commands if r["command"] in ("RD", "WR")]
    assert len(access) == 8
    assert all(c < first_act or c > max(pud_clocks) for c in access)


# ---- fair burst admission (Phase 5) -----------------------------------------
def test_rejected_bursts_keep_their_turn_two_bank_stream(tmp_path):
    """Two Bank chains (different Bank groups) streaming whole rows alternate.

    With backpressure from a full read queue, a rejected burst keeps its
    chain's turn; re-appending it phase-locked the retry rotation to the
    4-CK service period, so one chain won every freed slot and the other
    starved (same-Bank-group RDs back to back at nCCDL, ~5.2 CK/burst).
    """
    rows = 8
    body = "PHASE 0 s\n"
    for b in (0, 1):
        body += f"CHAIN {b}\n" + "".join(f"RD {bank(0, bg=b)} {100 + r} 0 128\n" for r in range(rows))
    front, controller, commands = run(tmp_path, body)
    reads = [c for c in commands if c["command"] == "RD"]
    assert len(reads) == 2 * rows * 128 == front["host_reads_completed"]
    same_bg = sum(a["BankGroup"] == b["BankGroup"] for a, b in zip(reads, reads[1:]))
    assert same_bg <= 4 * rows  # only around row switches
    assert controller["cycles"] <= len(reads) * timing("nBL") * 1.06
