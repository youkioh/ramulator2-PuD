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


# ---- token (per-rail ACT-equivalent) budget -----------------------------------

WEIGHT_ORDER = ("ACT_PUD", "ACT_PUD_OC", "ACT_PUD_S", "ACT_PUD_S_OC", "N", "PREpb")


def run_token(tmp_path, weights, mode="token", banks=4, k=1, reps=3):
    trace = tmp_path / f"tok-{weights}-{k}.pud"
    lines = [HEADER, "PHASE 0 pud\n"]
    for i in range(banks):
        bg, b = i % 4, i // 4
        lines.append(f"CHAIN {bg * 4 + b}\n")
        lines += [f"{op} 0 0 {bg} {b} 0 127 {k} {rows}\n" for _ in range(reps) for op, rows in PROGRAM]
    trace.write_text("".join(lines))
    params = dict(pud_activation_window=mode, pud_activation_weights=weights)
    frontend, memory, _ = simulation_config(trace, argparse.Namespace(ideal_salp=False), refresh=False,
                                            command_trace_path=tmp_path / f"tok-{k}.csv", controller_params=params)
    sim = ramulator.Simulation(frontend, memory)
    try:
        sim.run()
        cycles = sim.stats["memory_system"]["controller"]["cycles"]
    finally:
        sim.finalize()
    with open(tmp_path / f"tok-{k}.csv.ch0") as f:
        rows = [(int(r["clock"]), r["command"]) for r in csv.DictReader(f)]
    return cycles, rows


@pytest.mark.parametrize("weights", ["1,1,1,1,0,0", "0.2,0.2,1,1,1,0", "0.5,0.5,0.5,0.5,0.5,0.5"])
@pytest.mark.parametrize("k", [1, 2])
def test_token_budget_bounds_weighted_units_per_window(tmp_path, weights, k):
    w = dict(zip(WEIGHT_ORDER, map(float, weights.split(","))))
    cycles, rows = run_token(tmp_path, weights, k=k)
    # The terminal PREpb of each request carries the PRE weight (no conventional PREs here).
    events = [(c, w[cmd] * k) for c, cmd in rows if cmd in w and w[cmd] > 0]
    worst = max(sum(u for c2, u in events[i:] if c2 < c + nFAW) for i, (c, _) in enumerate(events))
    assert worst <= 4 + 1e-9
    assert cycles >= run(tmp_path, None, banks=4)[0]


def test_token_vpp_weights_never_beat_all_k_by_more_than_rrd(tmp_path):
    # Same weighted window as all_k; only nRRD differs (tokens omit it).
    tok, _ = run_token(tmp_path, "1,1,1,1,0,0", banks=4, k=2)
    allk, _ = run(tmp_path, "all_k", banks=4, k=2)
    assert tok <= allk


@pytest.mark.parametrize("weights", ["1,1,1", "1,1,1,1,0,x", "1,1,1,1,0,-1"])
def test_invalid_token_weights_are_rejected(tmp_path, weights):
    with pytest.raises(Exception, match="pud_activation_weights"):
        run_token(tmp_path, weights, banks=1, reps=1)


# ---- per-primitive accounting (one charge per compute Request, weight k^alpha) ----

FIRST = {"ACT_PUD_OC", "ACT_PUD_S_OC"}  # occurrence 0 of every compute Request


def run_primitive(tmp_path, mode="primitive", alpha=None, banks=16, k=1, reps=3, writes=False):
    trace = tmp_path / f"prim-{mode}-{alpha}-{k}.pud"
    lines = [HEADER, "PHASE 0 pud\n"]
    for i in range(banks):
        bg, b = i % 4, i // 4
        lines.append(f"CHAIN {bg * 4 + b}\n")
        if writes:
            lines += [f"WR 0 0 {bg} {b} 5000 0 4\n"]
        lines += [f"{op} 0 0 {bg} {b} 0 127 {k} {rows}\n" for _ in range(reps) for op, rows in PROGRAM]
    trace.write_text("".join(lines))
    params = dict(pud_activation_window=mode)
    if alpha is not None:
        params["pud_activation_k_exponent"] = alpha
    out = tmp_path / f"prim-{mode}-{alpha}-{k}.csv"
    frontend, memory, _ = simulation_config(trace, argparse.Namespace(ideal_salp=False), refresh=False,
                                            command_trace_path=out, controller_params=params)
    sim = ramulator.Simulation(frontend, memory)
    try:
        sim.run()
        cycles = sim.stats["memory_system"]["controller"]["cycles"]
    finally:
        sim.finalize()
    with open(f"{out}.ch0") as f:
        rows = [(int(r["clock"]), r["command"], int(r["BankGroup"]) * 4 + int(r["Bank"]), int(r["BankGroup"]))
                for r in csv.DictReader(f)]
    return cycles, rows


def test_every_compute_request_starts_with_exactly_one_first_command(tmp_path):
    _, rows = run(tmp_path, None, banks=2)
    starts = [r for r in rows if r[1] in FIRST]
    assert len(starts) == 2 * 3 * len(PROGRAM)


@pytest.mark.parametrize("mode", ["primitive", "primitive_rrd"])
def test_primitive_mode_allows_four_primitives_per_faw(tmp_path, mode):
    base_cycles, base = run(tmp_path, None)
    assert max_in_window(activations(base, FIRST, conventional=False)) > 4
    cycles, rows = run_primitive(tmp_path, mode, alpha=0.0, writes=True)
    events = activations(rows, FIRST)  # conventional ACTs share the window
    assert any(cmd == "ACT" for _, cmd, _, _ in rows)
    assert max_in_window(events) <= 4
    if mode == "primitive_rrd":
        check_rrd(events)
    assert cycles > base_cycles


def test_only_primitive_rrd_spaces_primitives_by_rrd(tmp_path):
    # Greedy scheduling is not monotonic in constraints, so compare spacing, not cycles.
    _, rows = run_primitive(tmp_path, "primitive", alpha=0.0)
    starts = activations(rows, FIRST, conventional=False)
    assert any(c2 - c < nRRDS for (c, b, _), (c2, b2, _) in zip(starts, starts[1:]) if b2 != b)


def test_primitive_weight_one_ignores_k(tmp_path):
    # k-weight 1 (alpha = 0): a k-subarray primitive counts once; timing equals k = 1.
    assert run_primitive(tmp_path, alpha=0.0, banks=16, k=4)[0] == run_primitive(tmp_path, alpha=0.0, banks=16, k=1)[0]


@pytest.mark.parametrize("k,alpha", [(2, 1.0), (4, 1.0), (2, 0.5), (8, 0.515)])
def test_primitive_weight_holds_a_slot_for_w_times_faw(tmp_path, k, alpha):
    cycles, rows = run_primitive(tmp_path, alpha=alpha, banks=16, k=k)
    span = -(-nFAW * k ** alpha // 1)  # ceil(w x nFAW)
    starts = [c for c, cmd, _, _ in rows if cmd in FIRST]
    for i, c in enumerate(starts):
        assert sum(1 for c2 in starts[i:] if c2 < c + span) <= 4
    # ... and the bound is reached (the window, not the Banks, binds at 16 Banks).
    assert max(sum(1 for c2 in starts[i:] if c2 < c + span) for i, c in enumerate(starts)) == 4
    assert cycles > run_primitive(tmp_path, alpha=0.0, banks=16, k=k)[0]


def test_primitive_default_exponent_is_linear(tmp_path):
    assert run_primitive(tmp_path, alpha=None, banks=4, k=4)[0] == run_primitive(tmp_path, alpha=1.0, banks=4, k=4)[0]


@pytest.mark.parametrize("alpha", [-0.5, 5.0])
def test_invalid_k_exponent_is_rejected(tmp_path, alpha):
    with pytest.raises(Exception, match="pud_activation_k_exponent"):
        run_primitive(tmp_path, alpha=alpha, banks=1, reps=1)


@pytest.mark.parametrize("mode", ["primitive_strict", "primitive_strict_rrd"])
@pytest.mark.parametrize("k,alpha", [(2, 1.0), (4, 1.0), (8, 0.515), (16, 0.5), (4, 0.0)])
def test_strict_primitive_weight_fits_in_remaining_budget(tmp_path, mode, k, alpha):
    cycles, rows = run_primitive(tmp_path, mode, alpha=alpha, banks=16, k=k)
    w = k ** alpha
    starts = activations(rows, FIRST, conventional=False)
    for i, (c, *_) in enumerate(starts):
        assert sum(w for c2, *_ in starts[i:] if c2 < c + nFAW) <= 4 + 1e-9
    if mode == "primitive_strict_rrd":
        check_rrd(starts)


@pytest.mark.parametrize("k,alpha", [(8, 1.0), (16, 0.6)])
def test_strict_primitive_weight_above_four_never_issues(tmp_path, k, alpha):
    with pytest.raises(Exception, match="never fits"):
        run_primitive(tmp_path, "primitive_strict", alpha=alpha, banks=1, k=k, reps=1)


def test_strict_and_amortised_agree_at_weight_one(tmp_path):
    assert (run_primitive(tmp_path, "primitive_strict", alpha=0.0, k=2) ==
            run_primitive(tmp_path, "primitive", alpha=0.0, k=2))
