"""E2E metrics from raw simulation outputs (decision H §1, §6, §8; E §6, §7).

``step_metrics`` is a pure function of a phase plan (manifest phase records),
the simulator statistics, the PuDEnergy record and window trace, the host
model components, FLOP counts, and the host-model parameters. The PuD step and
the processor-only baseline share it, so their metrics have one definition.

Units: cycles are memory cycles (tCK from the energy record), times in ns,
energies in nJ per channel slice (one DIMM), powers in mW per DIMM or W per
system, FLOPS in FLOP/s. ``*_upper`` values use the linear ``k`` scaling
(E §4); unsuffixed values the primary scaling.
"""
import csv

from tools.pud_energy.analytical import host_traffic_dram_analytical

from .host_model import host_energy_nj, ns_by_kind

PUD_DYNAMIC = ("pud_wordline", "pud_sense", "pud_n", "pud_pre")
CONVENTIONAL = ("conventional_act", "conventional_pre", "rd", "wr")
BACKGROUND = ("background_active", "background_precharged", "background_salp_extra")
BUS_FLAG = 0.7  # H §1: above this the per-Bank-independence regime is left
CATEGORIES = ("host_compute", "host_accumulation", "write_transfer", "pud_score", "pud_context",
              "read_transfer", "transpose")
TRACE_FIELDS = ("dynamic_nj", "dynamic_upper_nj", "background_nj", "refresh_nj", "io_nj", "commands")


def phase_category(phase):
    """H §6 latency category of a phase record (host phases are split separately)."""
    kind = phase["kind"]
    if kind == "pud":
        return "pud_score" if phase["label"].startswith("pud_score") else "pud_context"
    return {"host": "host_compute", "wr": "write_transfer", "rd": "read_transfer",
            "transpose": "transpose"}[kind]


def read_energy_trace(path):
    """PuDEnergy window trace CSV -> list of {start_cycle, cycles, <TRACE_FIELDS>}."""
    with open(path, newline="") as stream:
        return [dict(start_cycle=int(r["start_cycle"]), cycles=int(r["cycles"]),
                     **{f: float(r[f]) for f in TRACE_FIELDS}) for r in csv.DictReader(stream)]


def attribute_windows(rows, spans):
    """Prorate window-trace sums onto ``spans`` = [(begin, end)] 0-based tick ranges.

    The plugin's window with ``start_cycle s`` and ``n`` cycles covers ticks
    ``[s-1, s-1+n)`` (its first post-schedule sees ``m_clk = 1``). A window is
    split by overlap length; ``boundary`` sums the commands of windows that
    straddle a span edge (the attribution uncertainty, H §8).
    """
    out = [dict.fromkeys(TRACE_FIELDS + ("boundary_commands",), 0.0) for _ in spans]
    j = 0
    for row in rows:
        lo, hi = row["start_cycle"] - 1, row["start_cycle"] - 1 + row["cycles"]
        while j < len(spans) and spans[j][1] <= lo:
            j += 1
        i = j
        while i < len(spans) and spans[i][0] < hi:
            b, e = spans[i]
            overlap = min(hi, e) - max(lo, b)
            if overlap > 0:
                share = overlap / row["cycles"]
                for f in TRACE_FIELDS:
                    out[i][f] += row[f] * share
                if overlap < row["cycles"]:
                    out[i]["boundary_commands"] += row["commands"] * share
            i += 1
    return out


def _sum(mapping, names):
    return sum(mapping[n] for n in names)


def _ratio(a, b):
    return a / b if b else None


def energy_breakdown(record, host_dram_nj, host_nj):
    """DRAM categories (primary and upper), analytical host traffic, host."""
    p, u = record["energy_nj"], record["energy_upper_nj"]
    out = {}
    for suffix, e in (("", p), ("_upper", u)):
        out["pud_dynamic" + suffix] = _sum(e, PUD_DYNAMIC)
        out["conventional" + suffix] = _sum(e, CONVENTIONAL)
        out["background" + suffix] = _sum(e, BACKGROUND)
    out["io"] = p["io"]
    out["refresh"] = p["ref"]
    out["dram_total"] = out["pud_dynamic"] + out["conventional"] + out["io"] + out["background"] + out["refresh"]
    out["dram_total_upper"] = (out["pud_dynamic_upper"] + out["conventional_upper"] + out["io"] +
                               out["background_upper"] + out["refresh"])
    out["host_traffic_dram_analytical"] = host_dram_nj
    out["host"] = host_nj
    out["categories"] = dict(p)
    out["categories_upper"] = dict(u)
    return out


def step_metrics(phases, stats, record, trace_rows, components, flops, host_bytes, params, *,
                 processor_only=False):
    """Complete metric record of one simulated step (see module docstring)."""
    front = stats["frontend"]
    controller = stats["memory_system"]["controller"]
    tck_ps = record["tck_ps"]
    tck_ns = tck_ps / 1000.0
    c_sys = params["c_sys"]
    starts, ends = front["phase_start_cycles"], front["phase_end_cycles"]
    if [p["id"] for p in phases] != list(front["phase_ids"]):
        raise ValueError("phase plan and simulator phase ids differ")
    cycles = controller["cycles"]
    if record["cycles"] != cycles or ends[-1] != cycles:
        raise ValueError("energy record, phase ends and controller cycles disagree")

    # ---- latency breakdown ------------------------------------------------
    acc_cycles = {}
    for c in components:
        if c["kind"] == "accumulation":
            acc_cycles[c["phase"]] = acc_cycles.get(c["phase"], 0) + c["cycles"]
    rows = attribute_windows(trace_rows, list(zip(starts, ends)))
    breakdown = dict.fromkeys(CATEGORIES, 0)
    phase_records = []
    active_cycles = 0
    for p, s, e, w in zip(phases, starts, ends, rows):
        n = e - s
        category = phase_category(p)
        if p["kind"] == "host":
            acc = acc_cycles.get(p["label"], 0)
            if n != p["host_cycles"] or acc > n:
                raise ValueError(f"host phase {p['label']} lasts {n}, HOST {p['host_cycles']}")
            breakdown["host_accumulation"] += acc
            breakdown["host_compute"] += n - acc
        else:
            breakdown[category] += n
        # The host is active in host, WR, RD and (non-ideal, H §10) transpose phases.
        if processor_only or p["kind"] in ("host", "wr", "rd", "transpose"):
            active_cycles += n
        dyn, dyn_u = w["dynamic_nj"], w["dynamic_upper_nj"]
        phase_records.append(dict(
            id=p["id"], label=p["label"], kind=p["kind"], category=category, query=p.get("query"),
            start_cycle=s, end_cycle=e, cycles=n, ns=n * tck_ns, host_cycles=p["host_cycles"],
            bytes=p["bytes"], bursts=p["bursts"],
            commands=w["commands"], bus_utilization=_ratio(w["commands"], n),
            attribution_boundary_commands=w["boundary_commands"],
            energy_nj=dict(dynamic=dyn, dynamic_upper=dyn_u, io=w["io_nj"], background=w["background_nj"],
                           refresh=w["refresh_nj"],
                           total=dyn + w["background_nj"] + w["refresh_nj"],
                           total_upper=dyn_u + w["background_nj"] + w["refresh_nj"])))
    if sum(breakdown.values()) != cycles:
        raise AssertionError("phase durations are not additive")
    t_step = cycles * tck_ns
    t_active = active_cycles * tck_ns
    latency = dict(
        cycles=cycles, ns=t_step, tck_ps=tck_ps,
        breakdown_cycles=breakdown, breakdown_ns={k: v * tck_ns for k, v in breakdown.items()},
        # Headline split (user intent): PuD vs readback vs host accumulation vs the rest.
        headline_ns=dict(pud=(breakdown["pud_score"] + breakdown["pud_context"]) * tck_ns,
                         readback=breakdown["read_transfer"] * tck_ns,
                         host_accumulation=breakdown["host_accumulation"] * tck_ns,
                         write=breakdown["write_transfer"] * tck_ns,
                         host_other=breakdown["host_compute"] * tck_ns),
        host_components=[dict(c) for c in components],
        host_ns_by_kind=ns_by_kind(components, tck_ps),
        host_active_ns=t_active)

    # ---- energy ---------------------------------------------------------
    host_dram = host_traffic_dram_analytical(host_bytes, record)
    e_host = host_energy_nj(t_step, t_active, params)
    energy = energy_breakdown(record, host_dram, e_host)
    scopes = {}
    for suffix in ("", "_upper"):
        core = energy["dram_total" + suffix]
        layer = core + host_dram
        scopes["core" + suffix] = core
        scopes["core_with_host" + suffix] = core + e_host
        scopes["layer" + suffix] = layer
        scopes["layer_with_host" + suffix] = layer + e_host
    energy["scopes"] = scopes

    # ---- throughput and efficiency -------------------------------------
    t_s = t_step * 1e-9
    core_flops, layer_flops = flops["core"], flops.get("layer")
    throughput = dict(
        core_flops_per_channel=core_flops, layer_flops_per_channel=layer_flops,
        core_flops_per_s_channel=core_flops / t_s,
        core_flops_per_s_system=core_flops * c_sys / t_s,
        layer_flops_per_s_channel=layer_flops / t_s if layer_flops is not None else None,
        layer_flops_per_s_system=layer_flops * c_sys / t_s if layer_flops is not None else None,
        tokens_per_s=flops["batch"] / t_s if flops.get("batch") else None)
    flops_per_j = {}
    for name, value in scopes.items():
        f = core_flops if name.startswith("core") else layer_flops
        flops_per_j[name] = f / (value * 1e-9) if f is not None and value > 0 else None

    # ---- power ------------------------------------------------------------
    dimm_avg = energy["dram_total"] / t_step * 1000.0          # nJ/ns = W -> mW
    dimm_avg_upper = energy["dram_total_upper"] / t_step * 1000.0
    power = dict(
        dimm_average_mw=dimm_avg, dimm_average_upper_mw=dimm_avg_upper,
        system_average_w=c_sys * (energy["dram_total"] + host_dram + e_host) / t_step,
        system_average_without_host_w=c_sys * (energy["dram_total"] + host_dram) / t_step,
        envelopes_mw=dict(record["envelopes_mw"]), peak={})
    env = record["envelopes_mw"]
    for window, peak in record["peak_power_mw"].items():
        power["peak"][window] = dict(
            window_ck=peak["window_ck"], full_window=peak["full_window"],
            dimm_total_mw=peak["total"], dimm_total_upper_mw=peak["total_upper"],
            dimm_dynamic_mw=peak["dynamic"], dimm_dynamic_upper_mw=peak["dynamic_upper"],
            start_cycle=peak["start_cycle"],
            # H §1: lockstep upper bound of the system peak.
            system_w=c_sys * peak["total"] / 1000.0 + params["p_active_w"],
            system_upper_w=c_sys * peak["total_upper"] / 1000.0 + params["p_active_w"],
            vs_tfaw_envelope=peak["total"] / env["tfaw"], vs_idd7_envelope=peak["total"] / env["idd7"],
            vs_tfaw_envelope_upper=peak["total_upper"] / env["tfaw"],
            vs_idd7_envelope_upper=peak["total_upper"] / env["idd7"])

    # ---- command bus and data movement ----------------------------------
    commands = sum(sum(by_k.values()) for by_k in record["command_counts"].values())
    by_phase = [p["bus_utilization"] for p in phase_records if p["cycles"] > 0]
    bus = dict(commands=commands, utilization=commands / cycles if cycles else None,
               max_phase_utilization=max(by_phase) if by_phase else None,
               flag_threshold=BUS_FLAG,
               flagged=bool((commands / cycles if cycles else 0) > BUS_FLAG or
                            any(u > BUS_FLAG for u in by_phase)))
    moved = dict(
        wr_bytes=sum(p["bytes"] for p in phases if p["kind"] == "wr"),
        rd_bytes=sum(p["bytes"] for p in phases if p["kind"] == "rd"),
        wr_bursts=sum(p["bursts"] for p in phases if p["kind"] == "wr"),
        rd_bursts=sum(p["bursts"] for p in phases if p["kind"] == "rd"),
        transposed_bytes=sum(p["bytes"] for p in phases if p["kind"] == "transpose"),
        host_reads_completed=front["host_reads_completed"],
        host_writes_completed=front["host_writes_completed"],
        host_analytical_bytes=host_bytes)
    moved["simulated_bytes"] = moved["wr_bytes"] + moved["rd_bytes"]
    moved["charged_bytes"] = 64 * (moved["wr_bursts"] + moved["rd_bursts"])

    # ---- phase-sum cross-check (H §6) --------------------------------------
    host_ns = sum(p["cycles"] for p in phase_records if p["kind"] == "host") * tck_ns
    pud_ns = sum(p["cycles"] for p in phase_records if p["kind"] == "pud") * tck_ns
    transfer_ns = moved["simulated_bytes"] / params["bw_peak_gbps"]
    cross = dict(host_ns=host_ns, transfer_ns=transfer_ns, pud_ns=pud_ns,
                 total_ns=host_ns + transfer_ns + pud_ns,
                 simulated_transfer_ns=sum(p["ns"] for p in phase_records if p["kind"] in ("wr", "rd")))
    cross["simulated_over_cross"] = t_step / cross["total_ns"] if cross["total_ns"] else None
    cross["transfer_efficiency"] = _ratio(transfer_ns, cross["simulated_transfer_ns"])

    return dict(latency=latency, phases=phase_records, energy_nj=energy, throughput=throughput,
                flops_per_j=flops_per_j, power=power, bus=bus, data_movement=moved,
                cross_check=cross, refreshes=record["command_counts"].get("REFab", {}).get("1", 0))
