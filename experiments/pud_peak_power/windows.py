"""Offline per-cycle reconstruction of the PuDEnergy power model from a command trace.

Reproduces the plugin's spreading rule (decision E §6: each event's energy is
spread uniformly over its interval from its issue cycle; background is
piecewise constant from the issue cycle) per energy component, so that a peak
window can be decomposed (which commands, how much background) and so that
peaks can be restricted to a phase kind (PuD vs transfer). ``validate``
checks the reconstruction against the plugin's own sliding-window peaks.

Input: a ``CmdTraceRecorder`` text trace (``clock,command,Channel,Rank,
BankGroup,Bank,Row,Column,type,source``) and the plugin's ``energy.json``
record of the same run. ``k`` is the subarray-set size of every PuD request
(the e2e and synthetic traces use one ``k`` per run).
"""
import csv
import json

import numpy as np

PUD_TYPES = {2, 3, 4, 5, 6}  # RowCopy, MAJ3, MAJ5, NOT, NOT_COPY (request.h)
PUD_ROLES = ("ACT_PUD", "ACT_PUD_OC", "ACT_PUD_S", "ACT_PUD_S_OC", "N", "PREpb_PUD")
# PuD energy as a multiple of the per-chip E or E_ACT / E_PRE (decision E §3).
PUD_INTERVAL = {"ACT_PUD": "nPUD_ACT", "ACT_PUD_OC": "nPUD_ACT_OC", "ACT_PUD_S": "nPUD_ACT_S",
                "ACT_PUD_S_OC": "nPUD_ACT_S_OC", "N": "nPUD_N"}
PUD_TIMING_CK = {"nPUD_ACT_OC": 11, "nPUD_ACT": 5, "nPUD_ACT_S_OC": 40, "nPUD_ACT_S": 34, "nPUD_N": 43}
COMPONENTS = ("conv_actpre", "array_rdwr", "io", "ref", "pud", "pud_upper", "bg")


def load_trace(path):
    with open(path) as stream:
        reader = csv.reader(stream)
        header = next(reader)
        col = {name: i for i, name in enumerate(header)}
        rows = [(int(r[col["clock"]]), r[col["command"]], int(r[col["BankGroup"]]), int(r[col["Bank"]]),
                 int(r[col["type"]])) for r in reader]
    return rows


PUD_GROUPS = {"ACT_PUD": "wordline", "ACT_PUD_OC": "wordline", "ACT_PUD_S": "sense", "ACT_PUD_S_OC": "sense",
              "N": "n", "PREpb_PUD": "pre"}


def reconstruct(trace_rows, record, k=1, cycles=None, wordline=0.22, n_fraction=0.88, periphery=0.496,
                oc_fraction=0.0, shared_roles=None, split=False):
    """Per-cycle energy (nJ per cycle per DIMM) of each component, as numpy arrays.

    ``pud`` uses the plugin's primary rule E*(periphery + (1-periphery)*k) for
    every PuD role; ``pud_upper`` the linear rule E*k. ``shared_roles`` (a set
    of roles) adds the offline-only ``pud_sense`` series, which applies the
    periphery share to the E_ACT part of those roles only and E*k elsewhere
    (sensitivity rule, not a plugin rule). ``split`` adds ``pud_upper_<group>``
    (wordline, sense, n, pre: the linear-rule PuD energy by command group).
    """
    d = {name: v["value"] for name, v in record["derived"].items()}
    chips = record["chips"]
    cycles = record["cycles"] if cycles is None else cycles
    bpg = record["banks_per_rank"] // 4
    tck_ns = record["tck_ps"] / 1000.0
    nRAS, nRP, nBL, nRFC = (int(d[n]) for n in ("nRAS", "nRP", "nBL", "nRFC"))
    E, E_ACT, E_PRE = d["E"], d["E_ACT"], d["E_PRE"]
    e_pud = {"ACT_PUD": wordline * E, "ACT_PUD_OC": (wordline + oc_fraction) * E,
             "ACT_PUD_S": E_ACT, "ACT_PUD_S_OC": E_ACT + oc_fraction * E, "N": n_fraction * E,
             "PREpb_PUD": E_PRE}
    span = cycles + 2048
    diff = {c: np.zeros(span + 1) for c in COMPONENTS if c != "bg"}
    if shared_roles is not None:
        diff["pud_sense"] = np.zeros(span + 1)
    if split:
        for g in set(PUD_GROUPS.values()):
            diff[f"pud_upper_{g}"] = np.zeros(span + 1)

    def add(comp, start, interval, energy):
        r = energy / interval
        diff[comp][start] += r
        diff[comp][start + interval] -= r

    conv_open = [0] * 16
    pud_live = [0] * 16
    # background state changes: (clock, active?, salp_units)
    bg_changes = []
    open_banks = 0
    salp = 0
    prim = periphery + (1.0 - periphery) * k

    def refresh(bank, clk):
        nonlocal open_banks
        is_open = conv_open[bank] or pud_live[bank] > 0
        if is_open != bank_open[bank]:
            bank_open[bank] = is_open
            open_banks += 1 if is_open else -1
        bg_changes.append((clk, open_banks > 0, salp))

    bank_open = [False] * 16
    counts = {}
    for clk, cmd, bg, bank, typ in trace_rows:
        b = bg * bpg + bank if bank >= 0 and bg >= 0 else 0
        pud = typ in PUD_TYPES
        role = cmd
        if cmd == "PREpb" and pud and pud_live[b] > 0:
            role = "PREpb_PUD"
        counts[role] = counts.get(role, 0) + 1
        if cmd in ("ACT_PUD_OC", "ACT_PUD_S_OC"):  # occurrence 0 of every compute request
            pud_live[b] += 1
            salp += k - 1
            refresh(b, clk)
        if role == "ACT":
            conv_open[b] = 1
            refresh(b, clk)
            add("conv_actpre", clk, nRAS, chips * E_ACT)
        elif role == "PREpb":
            conv_open[b] = 0
            refresh(b, clk)
            add("conv_actpre", clk, nRP, chips * E_PRE)
        elif role == "PREab":
            closed = sum(conv_open)
            conv_open = [0] * 16
            for i in range(16):
                refresh(i, clk)
            if closed:
                add("conv_actpre", clk, nRP, closed * chips * E_PRE)
        elif role in ("RD", "WR", "RDA", "WRA"):
            e = d["E_RD"] if role.startswith("RD") else d["E_WR"]
            add("array_rdwr", clk, nBL, chips * e)
            add("io", clk, nBL, d["E_IO"])
            if role in ("RDA", "WRA"):
                conv_open[b] = 0
                refresh(b, clk)
                add("conv_actpre", clk + nBL, nRP, chips * E_PRE)
        elif role == "REFab":
            add("ref", clk, nRFC, chips * d["E_REF"])
        elif role in PUD_ROLES:
            interval = nRP if role == "PREpb_PUD" else PUD_TIMING_CK[PUD_INTERVAL[role]]
            add("pud", clk, interval, chips * e_pud[role] * prim)
            add("pud_upper", clk, interval, chips * e_pud[role] * k)
            if split:
                add(f"pud_upper_{PUD_GROUPS[role]}", clk, interval, chips * e_pud[role] * k)
            if shared_roles is not None:
                e = chips * e_pud[role] * k
                if role in shared_roles:
                    e -= chips * periphery * E_ACT * (k - 1)
                add("pud_sense", clk, interval, e)
        if role == "PREpb_PUD":
            pud_live[b] -= 1
            salp -= k - 1
            refresh(b, clk)
    out = {c: np.cumsum(v)[:cycles] for c, v in diff.items()}
    # background per cycle
    bg = np.empty(cycles)
    act_c = chips * d["P_ACT_STBY"] * tck_ns / 1000.0
    pre_c = chips * d["P_PRE_STBY"] * tck_ns / 1000.0
    salp_c = chips * d["P_SALP_EXTRA"] * tck_ns / 1000.0
    state_active, state_salp, last = False, 0, 0
    for clk, active, s in bg_changes:
        if clk > last:
            bg[last:clk] = (act_c if state_active else pre_c) + state_salp * salp_c
            last = clk
        state_active, state_salp = active, s
    bg[last:] = (act_c if state_active else pre_c) + state_salp * salp_c
    out["bg"] = bg
    out["counts"] = counts
    return out


def series(rec, upper=False, dynamic_only=False, rule=None):
    """rule: None/'primary', 'upper' (linear) or 'sense' (needs shared_roles)."""
    rule = rule or ("upper" if upper else "primary")
    pud = rec[{"primary": "pud", "upper": "pud_upper", "sense": "pud_sense"}[rule]]
    dyn = rec["conv_actpre"] + rec["array_rdwr"] + rec["io"] + pud
    return dyn if dynamic_only else dyn + rec["ref"] + rec["bg"]


def window_sums(x, w):
    c = np.concatenate(([0.0], np.cumsum(x)))
    return c[w:] - c[:-w]  # index i = window starting at cycle i


def peak(x, w, tck_ns, mask=None):
    """(peak mW, start cycle) over sliding windows of w cycles; mask selects allowed window starts."""
    s = window_sums(x, w)
    if mask is not None:
        s = np.where(mask[: len(s)], s, -np.inf)
    i = int(np.argmax(s))
    return s[i] / (w * tck_ns) * 1000.0, i


def phase_masks(phases, cycles, w):
    """Window-start masks: a window belongs to a phase kind when it lies entirely inside phases of that kind."""
    kind = np.empty(cycles, dtype=object)
    for p in phases:
        kind[p["start_cycle"]:p["end_cycle"]] = p["kind"]
    groups = {"pud": {"pud"}, "transfer": {"wr", "rd"}, "host": {"host", "transpose"}}
    masks = {}
    for g, kinds in groups.items():
        inside = np.isin(kind, list(kinds)).astype(np.int64)
        full = window_sums(inside, w) == w
        masks[g] = full
    return masks


def validate(rec, record, tol=1e-6):
    tck_ns = record["tck_ps"] / 1000.0
    bad = []
    for name, p in record["peak_power_mw"].items():
        w = p["window_ck"]
        for key, upper, dyn in (("total", False, False), ("total_upper", True, False),
                                ("dynamic", False, True), ("dynamic_upper", True, True)):
            got, _ = peak(series(rec, upper, dyn), w, tck_ns)
            if abs(got - p[key]) > tol * max(1.0, p[key]):
                bad.append((name, key, got, p[key]))
    return bad


def load_record(path):
    return json.loads(open(path).read())
