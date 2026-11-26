"""AttAcc-following analytical CPU host model of the e2e decode step (decision H §5).

Every host operation of the phase graph is one AttAcc *layer* costed with
AttAcc's device model (``xPU`` in the AttAcc simulator, github.com/scale-snu/
attacc_simulator, commit c600051, MIT License, Copyright (c) 2024 Scalable
Computer Architecture Laboratory, Seoul National University). The formulas
are re-implemented here with attribution; nothing of the repository is
vendored. AttAcc source -> this module:

==========================================  ==========================================
AttAcc (``src/``, c600051)                  here
==========================================  ==========================================
``devices.py:194-206`` ``_exec_time``:      ``layer_cost``: ``max(compute, memory)``
``max(compute, max(mem_off, mem_L2))``
``devices.py:131-153`` ``_compute_time``:   ``compute_ns``: ``FLOPs / (peak * 0.8 * int(2/dbyte))``
``peak * MAX_COMPUTE_UTIL * int(2/dbyte)``  (CPU branch: no SM occupancy)
``devices.py:155-192`` ``_mem_time`` (CPU  ``memory``: ``off_bytes / (BW * 0.85)``; the L2 term is
branch ``:190-192``)                        ``l2_bytes / inf = 0`` (``L2_MEM_BW = inf``, ``config.py:104``)
``devices.py:32-104`` tile search,          ``_optimal_tile``, ``_tile_traffic`` (FC / MATMUL off-chip
``:116-126`` FC/MATMUL traffic              traffic from the L2 tile)
``devices.py:109-114`` SOFTMAX/ACT/NORM     ``elementwise``: off-chip traffic = tensor sizes
traffic = tensor size
``model.py:36-81`` FLOPs and sizes          FC/MATMUL ``2mnk``, SOFTMAX ``5mn``
``config.py:3-5`` constants                 ``MAX_COMPUTE_UTIL = 0.8``, ``MAX_OFF_MEM_BW_UTIL = 0.85``
``system.py:240-258`` serial sum of layers  host phase cycles = sum of its layers' cycles
==========================================  ==========================================

The one structural difference: bytes the host moves between itself and the
PuD DIMMs are simulated in Ramulator2 (WR/RD phases). For a layer that reads
such bytes (PuD partial-sum accumulation, processor-only Score/Context reading
K/V) the simulated duration ``T_sim`` of those RD phases takes the place of
their share of AttAcc's ``bytes/(0.85*BW)`` memory term, and the layer costs
``max(compute, T_sim + T_rest)`` (``T_rest`` = its other, analytical, off-chip
bytes). The RD phases already contain ``T_sim``, so the host phase after them
is charged ``max(compute - T_sim, T_rest)``; nothing is charged twice and the
rule is the same for both systems.

Layers are evaluated per socket (all ``C_sys`` channel slices at once, like
AttAcc's per-device layers); a slice's time equals the socket time because the
host processes all slices concurrently (H §1).
"""
import math
from functools import lru_cache

from .shapes import C_SYS_DEFAULT

D_HEAD = 128
# AttAcc src/config.py:3-5 (c600051).
MAX_COMPUTE_UTIL = 0.8
MAX_OFF_MEM_BW_UTIL = 0.85
_ATT = "AttAcc c600051"

# name: (default, unit, label, source/remark)
HOST_DEFAULTS = {
    "c_sys": (C_SYS_DEFAULT, "channels", "[A]", "H §1: 8-channel DDR4 server socket, one 1-rank DIMM each"),
    "bw_peak_gbps": (19.2, "GB/s per channel", "[P]",
                     "H §5: DDR4-2400 x64 channel peak; the socket's OFF_MEM_BW is c_sys x this"),
    "max_compute_util": (MAX_COMPUTE_UTIL, "1", "[AttAcc]", f"{_ATT} src/config.py:4 MAX_COMPUTE_UTIL"),
    "max_off_mem_bw_util": (MAX_OFF_MEM_BW_UTIL, "1", "[AttAcc]", f"{_ATT} src/config.py:5 MAX_OFF_MEM_BW_UTIL"),
    "peak_tflops": (12.288, "TFLOPS per socket (16-bit)", "[A]",
                    "FLOPS_PER_DEVICE of the modeled socket (EPYC 9335): 32 cores x 3.0 GHz base x 128 "
                    "FLOP/cycle (2 x 512-bit vdpbf16ps per cycle); AttAcc doubles it for 1-byte data "
                    "(devices.py:147)"),
    "num_core": (32, "cores", "[A]", "NUM_CORE of the modeled socket (EPYC 9335, 32 cores); used only by "
                                     "AttAcc's tile search (devices.py:62-70)"),
    "l1_cap_kib": (48, "KiB per core", "[A]", "L1_CAP_PER_CORE: EPYC 9335 L1d (lscpu)"),
    "l2_cap_mib": (128, "MiB per socket", "[A]",
                   "L2_CAP_PER_DEVICE: the socket's last-level cache (EPYC 9335 L3, lscpu), as AttAcc's "
                   "A100a CPU entry uses the L3 size (config.py:107)"),
    "dbyte": (1, "B/element", "[A]", "H §5: one-byte weights and activations (AttAcc W8A8, model.py:20-25)"),
    "p_idle_w": (50.0, "W/socket", "[A]", "H §8: generic server-socket idle power"),
    "p_active_w": (150.0, "W/socket", "[A]", "H §8: generic server-socket active power"),
}


def host_params(overrides=None):
    """Merged parameter values; rejects unknown names and non-positive values."""
    values = {name: entry[0] for name, entry in HOST_DEFAULTS.items()}
    for name, value in (overrides or {}).items():
        if name not in values:
            raise KeyError(f"unknown host-model parameter {name!r}")
        values[name] = value
    for name, value in values.items():
        if name in ("p_idle_w", "p_active_w"):
            if not value >= 0:
                raise ValueError(f"{name} must be nonnegative")
        elif not value > 0:
            raise ValueError(f"{name} must be positive")
    return values


def assumption_table(params):
    """{name: {value, unit, label, source, default}} for the result record."""
    return {name: dict(value=params.get(name, default), unit=unit, label=label, source=source, default=default)
            for name, (default, unit, label, source) in HOST_DEFAULTS.items()}


def ns_to_cycles(ns, tck_ps):
    """``ceil(t / tCK)`` with a tolerance for binary rounding of exact multiples."""
    cycles = ns * 1000.0 / tck_ps
    return max(0, math.ceil(cycles - 1e-9))


def memory_bound_ns(nbytes, params):
    """AttAcc's off-chip memory term per channel slice: ``bytes / (0.85 * BW)`` (GB/s = B/ns)."""
    return nbytes / (params["max_off_mem_bw_util"] * params["bw_peak_gbps"])


# ---- AttAcc layer model (devices.py, model.py) ---------------------------------------
def _tile_traffic(tm, tn, m, n, k, num_op, dbyte):
    """devices.py:32-36: [A re-reads, B re-reads, output] bytes for (tm, tn) tiles."""
    return [math.ceil(n / tn) * m * k * dbyte * num_op, math.ceil(m / tm) * n * k * dbyte * num_op,
            m * n * dbyte * num_op]


@lru_cache(maxsize=None)
def _optimal_tile(kind, m, n, k, num_op, dbyte, num_core, l1_cap, l2_cap):
    """devices.py:38-104, line by line: L1 tile by L2-access cost x core under-use, then the L2 tile."""
    trange = [8, 16, 32, 64, 128, 192, 256, 320, 384, 448, 512]
    l1_tk = 32
    opt, min_cost = [0, 0], float("inf")
    for l1_tm in trange:
        for l1_tn in trange:
            l1_tm, l1_tn = min(l1_tm, m), min(l1_tn, n)
            if (l1_tm + l1_tn) * l1_tk * dbyte + l1_tm * l1_tn * dbyte > l1_cap:
                continue
            l2_access = sum(_tile_traffic(l1_tm, l1_tn, m, n, k, num_op, dbyte))
            blocks = math.ceil(m / l1_tm) * math.ceil(n / l1_tn) * num_op if kind == "FC" else num_op
            util = blocks / (math.ceil(blocks / num_core) * num_core)
            cost = l2_access * (1 / util) ** 2
            if cost < min_cost:
                min_cost, opt = cost, [l1_tm, l1_tn]
    l1_tm, l1_tn = opt
    l2_tk = k / 64
    min_access, opt = float("inf"), [0, 0]
    for l2_tm in [l1_tm * i for i in range(1, int(m / l1_tm) + 1)] + [m]:
        for l2_tn in [l1_tn * i for i in range(1, int(n / l1_tn) + 1)] + [n]:
            l2_tm, l2_tn = min(l2_tm, m), min(l2_tn, n)
            if (l2_tm + l2_tn) * l2_tk * dbyte + l2_tm * l2_tn * dbyte > l2_cap:
                if l2_tm != l1_tm or l2_tn != l1_tn:
                    continue
            access = (math.ceil(m / l2_tm) * n * k * dbyte + math.ceil(n / l2_tn) * m * k * dbyte
                      + m * n * dbyte)
            if access < min_access:
                min_access, opt = access, [l2_tm, l2_tn]
    return tuple(opt)


def gemm_traffic(kind, m, n, k, num_op, params):
    """Off-chip bytes [A operand, B operand, output] of an FC / MATMUL layer (devices.py:116-126)."""
    d = params["dbyte"]
    l2_tm, l2_tn = _optimal_tile(kind, m, n, k, num_op, d, params["num_core"], params["l1_cap_kib"] * 1024,
                                 params["l2_cap_mib"] * 1024 * 1024)
    return _tile_traffic(l2_tm, l2_tn, m, n, k, num_op, d)


def compute_ns(flops, params):
    """devices.py:131-153 (CPU: no occupancy): ``FLOPs / (peak * 0.8 * int(2/dbyte))``, per socket."""
    peak = params["peak_tflops"] * 1e3 * params["max_compute_util"] * int(2 / params["dbyte"])  # FLOP/ns
    return flops / peak


def socket_memory_ns(nbytes, params):
    """devices.py:190-192 (CPU): ``off_bytes / (BW * 0.85)``, socket bandwidth = c_sys x channel."""
    return nbytes / (params["max_off_mem_bw_util"] * params["bw_peak_gbps"] * params["c_sys"])


def layer_cost(phase, name, kind, flops, off_bytes, params, tck_ps, *, simulated_bytes=0, simulated_ns=None):
    """One AttAcc layer: ``max(compute, memory)`` (devices.py:194-206).

    ``simulated_bytes`` of ``off_bytes`` are read from the PuD DIMMs by
    simulated RD phases lasting ``simulated_ns`` (``None`` = not known yet:
    treated as long enough to hide the compute); the host phase is charged
    ``max(compute - T_sim, T_rest)``.
    """
    comp = compute_ns(flops, params)
    rest = socket_memory_ns(off_bytes - simulated_bytes, params)
    if simulated_bytes:
        t_sim = math.inf if simulated_ns is None else simulated_ns
        charged = max(comp - t_sim, rest)
        bound = "compute" if comp > t_sim + rest else "memory"
    else:
        t_sim = 0.0
        charged = max(comp, rest)
        bound = "compute" if comp > rest else "memory"
    return dict(phase=phase, component=name, kind=kind, ns=charged, cycles=ns_to_cycles(charged, tck_ps),
                flops=flops, off_bytes=off_bytes, simulated_bytes=simulated_bytes,
                compute_ns=comp, memory_ns=rest + (t_sim if simulated_bytes and simulated_ns is not None else 0.0),
                bound=bound)


def fc_layer(phase, name, m, n, k, params, tck_ps):
    """FC layer (model.py:51-52; traffic devices.py:116-126), all off-chip bytes analytical."""
    traffic = gemm_traffic("FC", m, n, k, 1, params)
    return layer_cost(phase, name, "fc", 2 * m * n * k, sum(traffic), params, tck_ps)


def elementwise_layer(phase, name, kind, flops, in_bytes, out_bytes, params, tck_ps, *, simulated_ns=None,
                      simulated_in=False):
    """SOFTMAX-type layer (devices.py:109-114): off-chip traffic = input + output tensors."""
    return layer_cost(phase, name, kind, flops, in_bytes + out_bytes, params, tck_ps,
                      simulated_bytes=in_bytes if simulated_in else 0, simulated_ns=simulated_ns)


def softmax_layer(phase, n_queries, L, params, tck_ps):
    """AttAcc decode softmax (model.py:183-185, 37-38, 65-70): ``5*L`` FLOPs, ``L`` B in and out per query."""
    size = n_queries * L * params["dbyte"]
    return elementwise_layer(phase, "softmax", "softmax", 5 * n_queries * L, size, size, params, tck_ps)


def _qkv_proj(shape, params, tck_ps):
    B, dm = shape["B"], shape["d_model"]
    return (fc_layer("host_qkv", "qkv", B, (shape["H_q"] + 2 * shape["H_kv"]) * D_HEAD, dm, params, tck_ps),
            fc_layer("host_proj", "proj", B, dm, shape["H_q"] * D_HEAD, params, tck_ps))


def host_bytes(shape, params):
    """Analytical off-chip bytes per channel slice of the weight layers (QKV, projection; H §5)."""
    q = sum(gemm_traffic("FC", shape["B"], (shape["H_q"] + 2 * shape["H_kv"]) * D_HEAD, shape["d_model"], 1,
                         params)) / params["c_sys"]
    p = sum(gemm_traffic("FC", shape["B"], shape["d_model"], shape["H_q"] * D_HEAD, 1, params)) / params["c_sys"]
    return dict(qkv=q, projection=p, total=q + p)


def analytical_bytes(components, params):
    """Every analytical (not simulated) host off-chip byte of a step, per channel slice."""
    return sum(c["off_bytes"] - c["simulated_bytes"] for c in components) / params["c_sys"]


def _ns(overlap, kind, tck_ps):
    return None if overlap is None else overlap[kind] * tck_ps / 1000.0


def pud_host_components(shape, layout, params, tck_ps, *, read_bytes, overlap=None):
    """Host layers of the PuD step (H §6 phase graph).

    ``read_bytes`` = {"score", "context": partial-sum bytes per channel read
    by the RD phases}; ``overlap`` = {kind: simulated cycles of those RD
    phases} (``None`` before the first simulation).
    """
    c = params["c_sys"]
    d = params["dbyte"]
    qkv, proj = _qkv_proj(shape, params, tck_ps)
    adds = layout.host_adds()
    queries = layout.n_inst * c * layout.G
    score = elementwise_layer("host_softmax", "score_accumulation", "accumulation", adds["score"] * c,
                              read_bytes["score"] * c, queries * layout.L * d, params, tck_ps,
                              simulated_ns=_ns(overlap, "score", tck_ps), simulated_in=True)
    context = elementwise_layer("host_proj", "context_accumulation", "accumulation", adds["context"] * c,
                                read_bytes["context"] * c, queries * D_HEAD * d, params, tck_ps,
                                simulated_ns=_ns(overlap, "context", tck_ps), simulated_in=True)
    return [qkv, score, softmax_layer("host_softmax", queries, layout.L, params, tck_ps), context, proj]


def _matmul(phase, name, m, n, k, num_op, simulated_index, params, tck_ps, overlap_ns):
    """MATMUL layer (model.py:179-189): the B operand (K resp. V, index 1) is the simulated stream."""
    traffic = gemm_traffic("MATMUL", m, n, k, num_op, params)
    sim = n * k * params["dbyte"] * num_op
    assert traffic[simulated_index] >= sim
    return layer_cost(phase, name, "accumulation", 2 * m * n * k * num_op, sum(traffic), params, tck_ps,
                      simulated_bytes=sim, simulated_ns=overlap_ns)


def baseline_host_components(shape, L, G, n_inst, params, tck_ps, *, overlap=None):
    """Host layers of the processor-only step: QKV, Score MATMUL (K simulated), softmax, Context MATMUL
    (V simulated), projection. AttAcc's attention-on-CPU path (system.py:244-251, model.py:179-189)."""
    c = params["c_sys"]
    qkv, proj = _qkv_proj(shape, params, tck_ps)
    num_op = n_inst * c
    score = _matmul("host_softmax", "score_mac", G, L, D_HEAD, num_op, 1, params, tck_ps,
                    _ns(overlap, "score", tck_ps))
    context = _matmul("host_proj", "context_mac", G, D_HEAD, L, num_op, 1, params, tck_ps,
                      _ns(overlap, "context", tck_ps))
    return [qkv, score, softmax_layer("host_softmax", num_op * G, L, params, tck_ps), context, proj]


def phase_cycles(components):
    """{host phase label: HOST cycles} = sum of component cycles (AttAcc's serial sum)."""
    out = {}
    for c in components:
        out[c["phase"]] = out.get(c["phase"], 0) + c["cycles"]
    return out


def ns_by_kind(components, tck_ps):
    """Charged host time per component kind (fc, accumulation, softmax), in ns."""
    out = {}
    for c in components:
        out[c["kind"]] = out.get(c["kind"], 0.0) + c["cycles"] * tck_ps / 1000.0
    return out


def host_energy_nj(t_step_ns, t_active_ns, params):
    """H §8: ``[P_idle*T_step + (P_active - P_idle)*T_active] / C_sys`` (W*ns = nJ)."""
    p_idle, p_active = params["p_idle_w"], params["p_active_w"]
    return (p_idle * t_step_ns + (p_active - p_idle) * t_active_ns) / params["c_sys"]
