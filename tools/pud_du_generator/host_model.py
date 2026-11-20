"""Analytical memory-bound CPU host model of the e2e decode step (decision H §5, §8).

Every parameter lives in ``HOST_DEFAULTS`` with its unit, provenance label
(``[U]`` user-fixed, ``[P]`` delegated derived decision, ``[A]`` modeling
assumption) and source; ``host_params`` merges overrides and the e2e result
exports the merged table. Times are per simulated channel slice.

Host phases and components (H §5; refinement H §10 "host accumulation"):

=================  ==========================  =====================================
phase              component                   time
=================  ==========================  =====================================
``host_qkv``       ``qkv_weights``             ``(h*d_model*(G+2)*128*w + B*d_model*a) / (eta*BW)``
``host_softmax``   ``score_accumulation``      ``score_adds * C_sys / host_accumulate_rate``
                   ``softmax_elementwise``     ``n_inst*G*L * C_sys / host_elementwise_rate``
``host_proj``      ``context_accumulation``    ``context_adds * C_sys / host_accumulate_rate``
                   ``projection_weights``      ``h*G*128*d_model*w / (eta*BW)``
=================  ==========================  =====================================

``h = H_kv / C_sys``. The weight terms use the shape's dimensions (``G =
H_q/H_kv``); the accumulation and softmax counts use the simulated layout
(scaled-down ``L``, ``G``, ``n_inst``). A rate of 0 disables its term. Each
component is converted to cycles with ``ceil(t / tCK)`` separately, so the
phase HOST cycles are exactly the sum of the component cycles.
"""
import math

from .shapes import C_SYS_DEFAULT

D_HEAD = 128

# name: (default, unit, label, source/remark)
HOST_DEFAULTS = {
    "c_sys": (C_SYS_DEFAULT, "channels", "[A]", "H §1: 8-channel DDR4 server socket, one 1-rank DIMM each"),
    "bw_peak_gbps": (19.2, "GB/s", "[P]", "H §5: DDR4-2400 x64 channel peak (2400 MT/s * 8 B)"),
    "eta_mem": (0.85, "1", "[A]", "H §5: AttAcc off-chip efficiency precedent"),
    "w_bytes": (1, "B/weight", "[A]", "H §5: one-byte weights"),
    "act_bytes": (1, "B/activation", "[A]", "H §5: one-byte layer input"),
    "host_elementwise_rate": (0.0, "elements/ns/socket", "[P]",
                              "H §5: optional scale+softmax compute term; 0 = disabled"),
    "host_accumulate_rate": (1024.0, "adds/ns/socket", "[A]",
                             "H §10 refinement: FP32 partial-sum accumulation incl. FP8 decode, "
                             "32 cores x 2 GHz x one 16-lane add per cycle; 0 = disabled"),
    "p_idle_w": (50.0, "W/socket", "[A]", "H §8: generic server-socket idle power"),
    "p_active_w": (150.0, "W/socket", "[A]", "H §8: generic server-socket active power"),
    "baseline_compute": ("none", "-", "[P]",
                         "H §7: processor-only host compute; 'none' (memory-bound, H §7) or "
                         "'accumulate_rate' (charge its Score/Context MACs at host_accumulate_rate)"),
}


def host_params(overrides=None):
    """Merged parameter values; rejects unknown names."""
    values = {name: entry[0] for name, entry in HOST_DEFAULTS.items()}
    for name, value in (overrides or {}).items():
        if name not in values:
            raise KeyError(f"unknown host-model parameter {name!r}")
        values[name] = value
    for name in ("c_sys", "bw_peak_gbps", "eta_mem"):
        if not values[name] > 0:
            raise ValueError(f"{name} must be positive")
    for name in ("w_bytes", "act_bytes", "host_elementwise_rate", "host_accumulate_rate",
                 "p_idle_w", "p_active_w"):
        if values[name] < 0:
            raise ValueError(f"{name} must be nonnegative")
    if values["baseline_compute"] not in ("none", "accumulate_rate"):
        raise ValueError("baseline_compute must be 'none' or 'accumulate_rate'")
    return values


def assumption_table(params):
    """{name: {value, unit, label, source, default}} for the result record."""
    return {name: dict(value=params[name], unit=unit, label=label, source=source, default=default)
            for name, (default, unit, label, source) in HOST_DEFAULTS.items()}


def memory_bound_ns(nbytes, params):
    """H §5: ``bytes / (eta_mem * BW_peak)`` in ns (GB/s = B/ns)."""
    return nbytes / (params["eta_mem"] * params["bw_peak_gbps"])


def rate_ns(count, rate, params):
    """Socket-rate term for one channel slice: ``count * C_sys / rate`` (0 if disabled)."""
    return count * params["c_sys"] / rate if rate > 0 else 0.0


def ns_to_cycles(ns, tck_ps):
    """``ceil(t / tCK)`` with a tolerance for binary rounding of exact multiples."""
    cycles = ns * 1000.0 / tck_ps
    return max(0, math.ceil(cycles - 1e-9))


def host_bytes(shape, params):
    """Extra host DRAM bytes per channel slice (H §5): QKV and projection.

    Uses the shape's own ``G = H_q/H_kv`` (not a scaled-down layout ``G``), so
    the bytes match the manifest's layer FLOPs of the same shape.
    """
    h = shape["H_kv"] / params["c_sys"]
    G = shape["G"]
    qkv_w = h * shape["d_model"] * (G + 2) * D_HEAD * params["w_bytes"]
    qkv_in = shape["B"] * shape["d_model"] * params["act_bytes"]
    proj = h * G * D_HEAD * shape["d_model"] * params["w_bytes"]
    return dict(qkv_weights=qkv_w, qkv_input=qkv_in, qkv=qkv_w + qkv_in, projection=proj,
                total=qkv_w + qkv_in + proj)


def _component(phase, name, ns, tck_ps, **detail):
    return dict(phase=phase, component=name, ns=ns, cycles=ns_to_cycles(ns, tck_ps), **detail)


def pud_host_components(shape, layout, params, tck_ps):
    """Host components of the PuD step (list of dicts with phase, component, ns, cycles)."""
    nb = host_bytes(shape, params)
    adds = layout.host_adds()
    softmax_elems = layout.n_inst * layout.G * layout.L
    acc_rate, elem_rate = params["host_accumulate_rate"], params["host_elementwise_rate"]
    return [
        _component("host_qkv", "qkv_weights", memory_bound_ns(nb["qkv"], params), tck_ps,
                   kind="memory", bytes=nb["qkv"]),
        _component("host_softmax", "score_accumulation", rate_ns(adds["score"], acc_rate, params), tck_ps,
                   kind="accumulation", adds=adds["score"]),
        _component("host_softmax", "softmax_elementwise", rate_ns(softmax_elems, elem_rate, params), tck_ps,
                   kind="elementwise", elements=softmax_elems),
        _component("host_proj", "context_accumulation", rate_ns(adds["context"], acc_rate, params), tck_ps,
                   kind="accumulation", adds=adds["context"]),
        _component("host_proj", "projection_weights", memory_bound_ns(nb["projection"], params), tck_ps,
                   kind="memory", bytes=nb["projection"]),
    ]


def baseline_host_components(shape, L, G, n_inst, params, tck_ps):
    """Host components of the processor-only baseline (H §7: same host model).

    Its dot products are memory-bound (no compute) unless ``baseline_compute``
    is ``accumulate_rate``, which charges its Score and Context MACs
    (``n_inst*G*L*128`` each) at ``host_accumulate_rate``.
    """
    nb = host_bytes(shape, params)
    macs = n_inst * G * L * D_HEAD
    charge = params["baseline_compute"] == "accumulate_rate"
    acc_rate, elem_rate = params["host_accumulate_rate"], params["host_elementwise_rate"]
    softmax_elems = n_inst * G * L
    return [
        _component("host_qkv", "qkv_weights", memory_bound_ns(nb["qkv"], params), tck_ps,
                   kind="memory", bytes=nb["qkv"]),
        _component("host_softmax", "score_mac", rate_ns(macs, acc_rate, params) if charge else 0.0, tck_ps,
                   kind="accumulation", adds=macs if charge else 0),
        _component("host_softmax", "softmax_elementwise", rate_ns(softmax_elems, elem_rate, params), tck_ps,
                   kind="elementwise", elements=softmax_elems),
        _component("host_proj", "context_mac", rate_ns(macs, acc_rate, params) if charge else 0.0, tck_ps,
                   kind="accumulation", adds=macs if charge else 0),
        _component("host_proj", "projection_weights", memory_bound_ns(nb["projection"], params), tck_ps,
                   kind="memory", bytes=nb["projection"]),
    ]


def phase_cycles(components):
    """{host phase label: HOST cycles} = sum of component cycles."""
    out = {}
    for c in components:
        out[c["phase"]] = out.get(c["phase"], 0) + c["cycles"]
    return out


def host_energy_nj(t_step_ns, t_active_ns, params):
    """H §8: ``[P_idle*T_step + (P_active - P_idle)*T_active] / C_sys`` (W*ns = nJ)."""
    p_idle, p_active = params["p_idle_w"], params["p_active_w"]
    return (p_idle * t_step_ns + (p_active - p_idle) * t_active_ns) / params["c_sys"]
