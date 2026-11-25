"""Opt-in ``pud_activation_window`` experiment seam (not a modeling decision).

Default ``exempt`` keeps PuD activations outside nRRD/nFAW (accepted
pud-prada-commands-and-timing); other modes put PuD compute activations and
conventional ACTs into one device-level nRRD/nFAW ledger. See
docs/pud/references/investigations/2026-11-25-peak-power-and-parallelism.md.
"""
import argparse
import csv

import pytest

import ramulator
from tools.pud_du_generator.simulate import simulation_config

HEADER = ("PUD_TRACE 3\nPROFILE MIMDRAM-DDR4_8Gb_x8 modeled placement profile v1\n"
          "BANK_LEVELS Channel Rank BankGroup Bank\nBANK_SIZES 1 1 4 4\n")
PROGRAM = [("MAJ3", "10 11 12"), ("RowCopy", "1 13"), ("NOT", "13"), ("NOT_COPY", "12 14"),
           ("MAJ5", "10 11 12 13 14"), ("RowCopy", "2 15 16")]
ACTS = {"ACT_PUD", "ACT_PUD_OC", "ACT_PUD_S", "ACT_PUD_S_OC"}
SENSE = {"ACT_PUD_S", "ACT_PUD_S_OC"}
nFAW, nRRDS, nRRDL = 26, 4, 6


def run(tmp_path, mode=None, banks=16, k=1, reps=3, writes=False):
    trace = tmp_path / f"{mode}-{k}.pud"
    lines = [HEADER, "PHASE 0 pud\n"]
    for i in range(banks):
        bg, b = i % 4, i // 4
        lines.append(f"CHAIN {bg * 4 + b}\n")
        if writes:  # conventional traffic in the same phase: ACT + WR to another row
            lines += [f"WR 0 0 {bg} {b} 5000 0 4\n"]
        lines += [f"{op} 0 0 {bg} {b} 0 127 {k} {rows}\n" for _ in range(reps) for op, rows in PROGRAM]
    trace.write_text("".join(lines))
    params = {} if mode is None else dict(pud_activation_window=mode)
    frontend, memory, _ = simulation_config(trace, argparse.Namespace(ideal_salp=False), refresh=False,
                                            command_trace_path=tmp_path / f"{mode}-{k}.csv",
                                            controller_params=params)
    sim = ramulator.Simulation(frontend, memory)
    try:
        sim.run()
        cycles = sim.stats["memory_system"]["controller"]["cycles"]
    finally:
        sim.finalize()
    with open(tmp_path / f"{mode}-{k}.csv.ch0") as f:
        rows = [(int(r["clock"]), r["command"], int(r["BankGroup"]) * 4 + int(r["Bank"]), int(r["BankGroup"]))
                for r in csv.DictReader(f)]
    return cycles, rows


def activations(rows, counted, conventional=True):
    return [(c, b, g) for c, cmd, b, g in rows if cmd in counted or (conventional and cmd == "ACT")]


def max_in_window(events, weight=lambda e: 1):
    best = 0
    for i, (c, *_) in enumerate(events):
        best = max(best, sum(weight(e) for e in events[i:] if e[0] < c + nFAW))
    return best


def check_rrd(events):
    for i, (c, b, g) in enumerate(events):
        for c2, b2, g2 in events[i + 1:]:
            if c2 >= c + nRRDL:
                break
            if b2 != b:
                assert c2 - c >= (nRRDL if g2 == g else nRRDS)


def test_default_and_explicit_exempt_are_identical(tmp_path):
    base = run(tmp_path, None, writes=True)
    assert run(tmp_path, "exempt", writes=True) == base
    # The accepted exemption: PuD activations exceed four per nFAW by default.
    assert max_in_window(activations(base[1], ACTS)) > 4


@pytest.mark.parametrize("mode,counted", [("sense", SENSE), ("all", ACTS)])
def test_one_unit_modes_obey_rrd_and_faw_with_conventional_acts(tmp_path, mode, counted):
    base_cycles, _ = run(tmp_path, None, writes=True)
    cycles, rows = run(tmp_path, mode, writes=True)
    events = activations(rows, counted)
    assert any(cmd == "ACT" for _, cmd, _, _ in rows)
    assert max_in_window(events) <= 4
    check_rrd(events)
    assert cycles > base_cycles


@pytest.mark.parametrize("k", [2, 4, 8])
def test_k_unit_mode_bounds_the_subarray_activation_rate(tmp_path, k):
    cycles, rows = run(tmp_path, "all_k", banks=4, k=k)
    events = activations(rows, ACTS, conventional=False)
    if k <= 4:
        assert max_in_window(events, lambda e: k) <= 4
    # Long-run rate: at most four subarray activations per nFAW (one-window slack).
    span = events[-1][0] - events[0][0]
    assert len(events) * k <= 4 * (span // nFAW + 1) + max(k, 4)
    # Counting each command once is never slower than counting it k times.
    assert run(tmp_path, "all", banks=4, k=k)[0] <= cycles


def test_invalid_mode_is_rejected(tmp_path):
    with pytest.raises(Exception, match="pud_activation_window"):
        run(tmp_path, "bogus", banks=1, reps=1)
