"""Analytical CPU host model of the e2e decode step (decision H §5, §7, §8, §10).

Every parameter lives in ``HOST_DEFAULTS`` with its unit, provenance label
(``[U]`` user-fixed, ``[P]`` delegated derived decision, ``[A]`` modeling
assumption, ``[M]`` measured on the stage-1 host-kernel benchmark,
``experiments/host_kernels/``) and source; ``host_params`` merges overrides
and the e2e result exports the merged table. Times are per simulated channel
slice; a socket-rate term is ``count_slice * C_sys / rate`` (all slices run
concurrently on the socket, H §1/§10).

Host phases and components (H §5; refinements H §10):

=================  ==========================  ==========================================
phase              component                   time (``host_overlap = "sum"``)
=================  ==========================  ==========================================
``host_qkv``       ``dispatch``                ``host_dispatch_ns``
                   ``qkv_weights``             ``(h*d_model*(G+2)*128*w + B*d_model*a) / (eta*BW)``
                   ``qkv_compute_bound``       optional GEMV ISA-peak bound (``gemv_compute_bound``)
``host_softmax``   ``dispatch``                ``host_dispatch_ns``
                   ``score_accumulation``      ``score_adds * C_sys / rate_acc_score_<fmt>``
                   ``softmax_elementwise``     ``n_inst*G*L * C_sys / rate_softmax_<fmt>``
``host_proj``      ``dispatch``                ``host_dispatch_ns``
                   ``context_accumulation``    ``context_adds * C_sys / rate_acc_context_<fmt>``
                   ``projection_weights``      ``h*G*128*d_model*w / (eta*BW)``
                   ``projection_compute_bound`` optional GEMV ISA-peak bound
``transpose_rd_*`` ``dispatch`` + ``transpose`` only with ``transposition = "cpu_v2h"``:
                                               ``bytes * C_sys / rate_transpose_v2h``
``transpose_*``    ``transfer_dispatch``       only with ``transfer_dispatch = "on"``: one
                                               ``host_dispatch_ns`` per WR/RD phase, in the
                                               transpose phase before a WR / after an RD
                                               (processor-only: in the adjacent host phase)
=================  ==========================  ==========================================

``h = H_kv / C_sys``. The weight terms use the shape's dimensions (``G =
H_q/H_kv``); accumulation and softmax counts use the simulated layout. Every
compute rate is multiplied by ``host_rate_scale``; a rate of 0 (or a scale of
0) disables its term. Each component is converted to cycles with ``ceil(t /
tCK)`` separately, so the phase HOST cycles are exactly the sum of the
component cycles.

``host_overlap = "max"`` (H §10): an accumulation (or processor-only dot
product) term touches no simulated DRAM bytes beyond the read-back it
consumes, so it may overlap the RD phases that deliver its operands; its
charged time after them is ``max(0, C - tail - M) + tail``, i.e. the step
contains ``max(C - tail, M) + tail`` (``M`` = simulated duration of those RD
phases, ``tail`` = the compute of the last-arriving records, which cannot
start before they arrive). Every other term (dispatch, softmax, weights, transposition) stays
serial. The caller supplies ``M`` (``overlap``) and the tail fractions
(``tails``); see ``e2e``.
"""
import math

from .shapes import C_SYS_DEFAULT

D_HEAD = 128
FORMAT_KEYS = {"fp8-e4m3": "e4m3", "fp8-e5m2": "e5m2", "int8": "int8"}
BASELINE_G = (1, 4, 8)          # G of the measured processor-only kernels (gpt3 / 8b / 70b)
DISPATCH_SPIN_NS = 2110.0       # [M] spinning-worker dispatch + barrier (option value)
HOST_OVERLAPS = ("sum", "max")
BASELINE_COMPUTES = ("measured", "naive", "none")
TRANSPOSITIONS = ("ideal", "cpu_v2h")
TRANSFER_DISPATCHES = ("off", "on")
# Parameters stored in a configuration only when they differ from their default, so the cache keys of
# configurations that predate them are unchanged (e2e.make_config).
OMIT_WHEN_DEFAULT = ("transfer_dispatch",)
_KH = "experiments/host_kernels/data/summary.csv (stage 1, 2026-11-24; EPYC 9335, 32 pinned cores, 512-bit)"
_KH_HEAD = ("experiments/host_kernels/data/headline/summary.csv (headline-size unit, 2026-11-26; 768-3,072 "
            "instances per socket; EPYC 9335, 32 pinned cores, 512-bit)")
_FIT = ("LS fit of t - dispatch = work/rate over the C_lo phases with >= 768 instances per socket (every shape; "
        "(4,4) for the accumulation), capped at the measured L2-block peak; " + _KH_HEAD)


def _rate_entries():
    """[M] calibrated rates (values = derive_params.derive() to 3 s.f.)."""
    values = {
        "rate_acc_score": {"e4m3": 638.0, "e5m2": 650.0, "int8": 1130.0},
        "rate_acc_context": {"e4m3": 810.0, "e5m2": 798.0, "int8": 2330.0},
        "rate_softmax": {"e4m3": 138.0, "e5m2": 134.0, "int8": 142.0},
    }
    units = {"rate_acc_score": "adds/ns/socket", "rate_acc_context": "adds/ns/socket",
             "rate_softmax": "elements/ns/socket"}
    what = {"rate_acc_score": "Score partial-sum decode + FP32 add (acc_score)",
            "rate_acc_context": "Context partial-sum decode + FP32 add (acc_context)",
            "rate_softmax": "scale, max, exp, sum, normalise, quantise to the run format (softmax)"}
    out = {}
    for term, by_fmt in values.items():
        for fmt, value in by_fmt.items():
            out[f"{term}_{fmt}"] = (value, units[term], "[M]", f"H §10 calibration: {what[term]}, {fmt}; {_FIT}")
    base = {
        "score": {"e4m3": (1050.0, 3020.0, 4950.0), "e5m2": (1040.0, 2990.0, 4930.0),
                  "int8": (2240.0, 6130.0, 10200.0)},
        "context": {"e4m3": (918.0, 2790.0, 4630.0), "e5m2": (906.0, 2790.0, 4550.0),
                    "int8": (2220.0, 7380.0, 13700.0)},
    }
    kernel = {"int8": "AVX-512 VNNI vpdpbusd", "e4m3": "FP8->BF16 decode + vdpbf16ps",
              "e5m2": "FP8->BF16 decode + vdpbf16ps"}
    for term, by_fmt in base.items():
        for fmt, by_g in by_fmt.items():
            for G, value in zip(BASELINE_G, by_g):
                rule = (f"{_FIT} (shape of that G)" if G in (1, 4) else
                        f"work/(t - dispatch) at the 128-instance llama3.1-70b shape (excluded shape), C_lo; {_KH}")
                out[f"rate_base_{term}_{fmt}_g{G}"] = (
                    value, "MACs/ns/socket", "[M]",
                    f"H §10 calibration: processor-only {term} dot products ({kernel[fmt]}), G = {G}; {rule}")
    for term, (i8, fp8) in (("score", (79.7, 82.5)), ("context", (52.5, 55.7))):
        out[f"rate_naive_{term}_int8"] = (i8, "MACs/ns/socket", "[M]",
                                          f"naive scalar {term} loop, INT8, llama3.1-8b only (applied to every G); {_KH}")
        out[f"rate_naive_{term}_fp8"] = (fp8, "MACs/ns/socket", "[M]",
                                         f"naive scalar {term} loop, E4M3 (applied to E5M2 too [A]), llama3.1-8b only; {_KH}")
    return out


# name: (default, unit, label, source/remark)
HOST_DEFAULTS = {
    "c_sys": (C_SYS_DEFAULT, "channels", "[A]", "H §1: 8-channel DDR4 server socket, one 1-rank DIMM each"),
    "bw_peak_gbps": (19.2, "GB/s", "[P]", "H §5: DDR4-2400 x64 channel peak (2400 MT/s * 8 B)"),
    "eta_mem": (0.85, "1", "[A]", "H §5: AttAcc off-chip efficiency precedent"),
    "w_bytes": (1, "B/weight", "[A]", "H §5: one-byte weights"),
    "act_bytes": (1, "B/activation", "[A]", "H §5: one-byte layer input"),
    "host_overlap": ("sum", "-", "[P]",
                     "H §10 calibration: 'sum' = host compute after its data arrived (strict phases); 'max' = "
                     "accumulation / processor-only dot products overlap their own RD phases: max(C-tail, M) + tail; "
                     "applied identically to PuD and processor-only"),
    "host_dispatch_ns": (15000.0, "ns/host phase", "[M]",
                         "H §10 calibration: empty 32-thread phase (futex wake + barrier), sleeping workers; "
                         f"spinning workers {DISPATCH_SPIN_NS:g} ns (option); 0 = disabled; " + _KH),
    "host_rate_scale": (1.0, "1", "[P]",
                        "multiplies every host compute rate (accumulation, softmax, baseline, GEMV bound, "
                        "transposition); 0 = compute 0 (all rate terms disabled); sensitivity axis"),
    **_rate_entries(),
    "baseline_compute": ("measured", "-", "[P]",
                         "H §7 processor-only Score/Context dot products: 'measured' (optimised kernels, "
                         "rate_base_*), 'naive' (scalar loops, rate_naive_*), 'none' (memory-bound, no compute; "
                         "the phase-5 default)"),
    "gemv_compute_bound": ("off", "-", "[P]",
                           "H §10 calibration: 'on' adds a compute bound to the QKV / projection weight GEMVs "
                           "at rate_gemv_<fmt> (composed with the memory term by host_overlap); a bound, not a "
                           "measurement"),
    "rate_gemv_int8": (14400.0, "MACs/ns/socket", "[M]",
                       "register-only vpdpbusd instruction peak (bound, not a GEMV measurement); " + _KH),
    "rate_gemv_fp8": (6910.0, "MACs/ns/socket", "[M]",
                      "register-only vdpbf16ps instruction peak, FP8 decode not charged (bound); " + _KH),
    "transfer_dispatch": ("off", "-", "[P]",
                          "H §10 calibration: 'on' charges one host_dispatch_ns per WR/RD transfer phase "
                          "(1 + 4G per PuD step, 3 per processor-only step; serial, after the RD / before the "
                          "WR); 'off' (default) leaves the host-side issue of transfers uncharged (disclosed)"),
    "transposition": ("ideal", "-", "[U]",
                      "H §2: 'ideal' (0 time, 0 energy, [U]); 'cpu_v2h' [P] sensitivity: CPU software "
                      "transposition of the read-back partial sums only (V->H measured; the H->V writes stay 0)"),
    "rate_transpose_v2h": (518.0, "B/ns/socket", "[M]",
                           "CPU bit-matrix transpose V->H (GFNI), LS fit over gpt3-6.7b and llama3.1-70b C_lo "
                           "(8b not cache-resident); " + _KH),
    "p_idle_w": (50.0, "W/socket", "[A]", "H §8: generic server-socket idle power"),
    "p_active_w": (150.0, "W/socket", "[A]", "H §8: generic server-socket active power"),
}

# C_hi (operands cold from the measuring machine's own DRAM) per term and format:
# reported diagnostic only, never composed with simulated memory time (H §10).
C_HI_DIAGNOSTIC = {
    "acc_score": {"e4m3": 147.0, "e5m2": 146.0, "int8": 148.0},
    "acc_context": {"e4m3": 167.0, "e5m2": 166.0, "int8": 168.0},
    "base_score": {"e4m3": 478.0, "e5m2": 470.0, "int8": 468.0},
    "base_context": {"e4m3": 585.0, "e5m2": 585.0, "int8": 596.0},
}
C_HI_SOURCE = ("[M] median work/t of the (1,4) phases with cold operands (C_hi, rotating >= 1 GiB pool); "
               "contains this machine's DRAM time (165 GB/s read), so it is a diagnostic and never added to "
               "simulated memory time; " + _KH)


def legacy_overrides(fmt):
    """Overrides that reproduce the phase-5 assumed host model (``MODEL_VERSION`` <= phase5-2).

    1,024 adds/ns accumulation for both terms, softmax off, no dispatch, no
    processor-only compute, strict sum.
    """
    f = FORMAT_KEYS[fmt]
    return {f"rate_acc_score_{f}": 1024.0, f"rate_acc_context_{f}": 1024.0, f"rate_softmax_{f}": 0.0,
            "host_dispatch_ns": 0.0, "baseline_compute": "none", "host_overlap": "sum"}


_CHOICES = dict(host_overlap=HOST_OVERLAPS, baseline_compute=BASELINE_COMPUTES,
                gemv_compute_bound=("off", "on"), transposition=TRANSPOSITIONS,
                transfer_dispatch=TRANSFER_DISPATCHES)


def host_params(overrides=None):
    """Merged parameter values; rejects unknown names and invalid values."""
    values = {name: entry[0] for name, entry in HOST_DEFAULTS.items()}
    for name, value in (overrides or {}).items():
        if name not in values:
            raise KeyError(f"unknown host-model parameter {name!r}")
        values[name] = value
    for name in ("c_sys", "bw_peak_gbps", "eta_mem"):
        if not values[name] > 0:
            raise ValueError(f"{name} must be positive")
    for name, value in values.items():
        if name in _CHOICES:
            if value not in _CHOICES[name]:
                raise ValueError(f"{name} must be one of {_CHOICES[name]}")
        elif name not in ("c_sys", "bw_peak_gbps", "eta_mem") and not value >= 0:
            raise ValueError(f"{name} must be nonnegative")
    return values


def assumption_table(params):
    """{name: {value, unit, label, source, default}} for the result record."""
    return {name: dict(value=params.get(name, default), unit=unit, label=label, source=source, default=default)
            for name, (default, unit, label, source) in HOST_DEFAULTS.items()}


def stored_params(params):
    """``params`` without the ``OMIT_WHEN_DEFAULT`` entries that equal their default (configuration form)."""
    return {name: value for name, value in params.items()
            if not (name in OMIT_WHEN_DEFAULT and value == HOST_DEFAULTS[name][0])}


def memory_bound_ns(nbytes, params):
    """H §5: ``bytes / (eta_mem * BW_peak)`` in ns (GB/s = B/ns)."""
    return nbytes / (params["eta_mem"] * params["bw_peak_gbps"])


def rate_ns(count, rate, params):
    """Socket-rate term for one channel slice: ``count * C_sys / (rate * scale)`` (0 if disabled)."""
    r = rate * params["host_rate_scale"]
    return count * params["c_sys"] / r if r > 0 else 0.0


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


def gemv_macs(shape, params):
    """Weight-GEMV MACs per channel slice: QKV ``B*d_model*(H_q+2H_kv)*128 / C_sys``, projection."""
    c = params["c_sys"]
    qkv = shape["B"] * shape["d_model"] * (shape["H_q"] + 2 * shape["H_kv"]) * D_HEAD / c
    proj = shape["B"] * shape["H_q"] * D_HEAD * shape["d_model"] / c
    return dict(qkv=qkv, projection=proj)


def _component(phase, name, ns, tck_ps, **detail):
    return dict(phase=phase, component=name, ns=ns, cycles=ns_to_cycles(ns, tck_ps), **detail)


def _fmt(fmt):
    if fmt not in FORMAT_KEYS:
        raise ValueError(f"no host-model rates for format {fmt!r}")
    return FORMAT_KEYS[fmt]


def _overlapped(phase, name, work, rate, params, tck_ps, operand, overlap, tails):
    """An accumulation-type term, serial (sum) or overlapped with its RD phases (max)."""
    full = rate_ns(work, rate, params)
    if not rate * params["host_rate_scale"] > 0:
        work = 0  # term disabled: no work is charged (nor reported)
    if params["host_overlap"] == "sum":
        return _component(phase, name, full, tck_ps, kind="accumulation", adds=work, compute_ns=full)
    if overlap is None or tails is None:
        raise ValueError("host_overlap = 'max' needs the overlapped RD durations and tail fractions")
    m_ns = overlap[operand] * tck_ps / 1000.0
    tail = rate_ns(work * tails[operand], rate, params)
    # T = max(C - tail, M) + tail: all but the last-arriving records' compute overlaps the RD phases.
    charged = max(0.0, full - tail - m_ns) + tail
    return _component(phase, name, charged, tck_ps, kind="accumulation", adds=work, compute_ns=full,
                      overlap_ns=m_ns, tail_ns=tail, hidden_ns=full - charged)


def _dispatch(phase, params, tck_ps):
    return _component(phase, "dispatch", params["host_dispatch_ns"], tck_ps, kind="dispatch")


def _transfer_dispatches(labels, params, tck_ps):
    """``transfer_dispatch = "on"``: one dispatch per WR/RD phase, charged in the phase ``labels`` names."""
    if params.get("transfer_dispatch", "off") != "on":
        return []
    return [_component(label, "transfer_dispatch", params["host_dispatch_ns"], tck_ps, kind="dispatch")
            for label in labels]


def _weights(phase, name, shape, nbytes, macs, fmt, params, tck_ps):
    """Weight-GEMV memory term (H §5) and the optional compute bound composed by host_overlap."""
    mem = memory_bound_ns(nbytes, params)
    out = [_component(phase, f"{name}_weights", mem, tck_ps, kind="memory", bytes=nbytes)]
    if params["gemv_compute_bound"] == "on":
        rate = params["rate_gemv_int8" if fmt == "int8" else "rate_gemv_fp8"]
        comp = rate_ns(macs, rate, params)
        extra = comp if params["host_overlap"] == "sum" else max(0.0, comp - mem)
        out.append(_component(phase, f"{name}_compute_bound", extra, tck_ps, kind="gemv_compute",
                              macs=macs, compute_ns=comp))
    return out


def pud_host_components(shape, layout, params, tck_ps, *, overlap=None, tails=None, transposes=None,
                        transfers=None):
    """Host components of the PuD step (list of dicts with phase, component, kind, ns, cycles).

    ``overlap`` = {"score", "context": cycles of the RD phases the term may
    overlap} and ``tails`` = {"score", "context": fraction of the term's work
    in the last-arriving records} are needed for ``host_overlap = "max"``;
    ``transposes`` = {transpose-phase label: bytes} of the read-back
    transposes for ``transposition = "cpu_v2h"``; ``transfers`` = the
    transpose-phase labels adjacent to every WR/RD phase (one per transfer
    phase) for ``transfer_dispatch = "on"``.
    """
    f = _fmt(layout.fmt)
    nb = host_bytes(shape, params)
    macs = gemv_macs(shape, params)
    adds = layout.host_adds()
    softmax_elems = layout.n_inst * layout.G * layout.L
    out = [_dispatch("host_qkv", params, tck_ps)]
    out += _weights("host_qkv", "qkv", shape, nb["qkv"], macs["qkv"], layout.fmt, params, tck_ps)
    out += [_dispatch("host_softmax", params, tck_ps),
            _overlapped("host_softmax", "score_accumulation", adds["score"], params[f"rate_acc_score_{f}"],
                        params, tck_ps, "score", overlap, tails),
            _component("host_softmax", "softmax_elementwise",
                       rate_ns(softmax_elems, params[f"rate_softmax_{f}"], params), tck_ps,
                       kind="elementwise", elements=softmax_elems),
            _dispatch("host_proj", params, tck_ps),
            _overlapped("host_proj", "context_accumulation", adds["context"], params[f"rate_acc_context_{f}"],
                        params, tck_ps, "context", overlap, tails)]
    out += _weights("host_proj", "projection", shape, nb["projection"], macs["projection"], layout.fmt,
                    params, tck_ps)
    if params["transposition"] == "cpu_v2h":
        if transposes is None:
            raise ValueError("transposition = 'cpu_v2h' needs the read-back transpose bytes")
        for label, nbytes in transposes.items():
            out += [_dispatch(label, params, tck_ps),
                    _component(label, "transpose", rate_ns(nbytes, params["rate_transpose_v2h"], params),
                               tck_ps, kind="transpose", bytes=nbytes)]
    if params.get("transfer_dispatch", "off") == "on":
        if transfers is None:
            raise ValueError("transfer_dispatch = 'on' needs the transfer phases' transpose labels")
        out += _transfer_dispatches(transfers, params, tck_ps)
    return out


def baseline_rate(params, term, fmt, G):
    """Processor-only dot-product rate (MACs/ns/socket) of ``baseline_compute`` (0 = none).

    ``measured`` rates are keyed by format and ``G`` (K/V reuse); an
    unmeasured ``G`` uses the next measured ``G`` above it (faster baseline,
    conservative for PuD), capped at the largest measured ``G``.
    """
    mode = params["baseline_compute"]
    if mode == "none":
        return 0.0
    if mode == "naive":
        return params[f"rate_naive_{term}_{'int8' if fmt == 'int8' else 'fp8'}"]
    g = next((g for g in BASELINE_G if g >= G), BASELINE_G[-1])
    return params[f"rate_base_{term}_{_fmt(fmt)}_g{g}"]


def baseline_host_components(shape, L, G, n_inst, params, tck_ps, *, fmt, overlap=None, tails=None):
    """Host components of the processor-only baseline (H §7: same host model).

    Its Score / Context dot products (``n_inst*G*L*128`` MACs each) are
    charged at ``baseline_rate`` (0 for ``baseline_compute = "none"``) and,
    under ``host_overlap = "max"``, overlap the ``rd_k`` / ``rd_v`` streams
    (``overlap``/``tails`` keyed "score"/"context" as for the PuD step).
    """
    f = _fmt(fmt)
    nb = host_bytes(shape, params)
    macs = n_inst * G * L * D_HEAD
    gmacs = gemv_macs(shape, params)
    softmax_elems = n_inst * G * L
    out = [_dispatch("host_qkv", params, tck_ps)]
    out += _weights("host_qkv", "qkv", shape, nb["qkv"], gmacs["qkv"], fmt, params, tck_ps)
    out += [_dispatch("host_softmax", params, tck_ps),
            _overlapped("host_softmax", "score_mac", macs, baseline_rate(params, "score", fmt, G),
                        params, tck_ps, "score", overlap, tails),
            _component("host_softmax", "softmax_elementwise",
                       rate_ns(softmax_elems, params[f"rate_softmax_{f}"], params), tck_ps,
                       kind="elementwise", elements=softmax_elems),
            _dispatch("host_proj", params, tck_ps),
            _overlapped("host_proj", "context_mac", macs, baseline_rate(params, "context", fmt, G),
                        params, tck_ps, "context", overlap, tails)]
    out += _weights("host_proj", "projection", shape, nb["projection"], gmacs["projection"], fmt,
                    params, tck_ps)
    # wr_kv_append follows host_qkv; rd_k / rd_v precede host_softmax / host_proj.
    out += _transfer_dispatches(("host_qkv", "host_softmax", "host_proj"), params, tck_ps)
    return out


def phase_cycles(components):
    """{host phase label: HOST cycles} = sum of component cycles."""
    out = {}
    for c in components:
        out[c["phase"]] = out.get(c["phase"], 0) + c["cycles"]
    return out


def ns_by_kind(components, tck_ps):
    """Charged host time per component kind (memory, dispatch, accumulation, ...), in ns."""
    out = {}
    for c in components:
        out[c["kind"]] = out.get(c["kind"], 0.0) + c["cycles"] * tck_ps / 1000.0
    return out


def c_hi_diagnostic(components, fmt, params):
    """C_hi time of the accumulation / dot-product terms (diagnostic only, never composed)."""
    f = _fmt(fmt)
    names = {"score_accumulation": "acc_score", "context_accumulation": "acc_context",
             "score_mac": "base_score", "context_mac": "base_context"}
    out = {}
    for c in components:
        if c["component"] in names and c.get("adds"):
            out[c["component"]] = c["adds"] * params["c_sys"] / C_HI_DIAGNOSTIC[names[c["component"]]][f]
    return out


def host_energy_nj(t_step_ns, t_active_ns, params):
    """H §8: ``[P_idle*T_step + (P_active - P_idle)*T_active] / C_sys`` (W*ns = nJ)."""
    p_idle, p_active = params["p_idle_w"], params["p_active_w"]
    return (p_idle * t_step_ns + (p_active - p_idle) * t_active_ns) / params["c_sys"]
