"""E2E attention-layer composer (WU4.1; decision H §1, §5-§8).

``compose(config, root)`` builds the d/u decode step, computes the analytical
host-phase cycles (``host_model``), injects them through the WU3.3
``host_cycles`` seam, simulates with the PuDEnergy plugin and its window
trace, checks the energy record against the offline oracle, and assembles the
``pud-e2e-result`` record: metrics (``metrics.step_metrics``), the H §6
phase-sum cross-check, the H §6a predictor (optional), the prior-art energy
total, the H §7 processor-only baselines, and the H §1 system scaling.

Results are cached per configuration: ``config_key(config)`` hashes the
canonical configuration (plus ``MODEL_VERSION``); a run directory whose
``result.json`` carries the same key is reused unless ``force``.
"""
from collections import Counter
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
from types import SimpleNamespace

import ramulator
from tools.pud_energy import oracle, prior_art

from . import capacity as capacity_model
from . import host_model, metrics
from .layout import D_HEAD, DuLayout, LayoutError, du_geometry
from .shapes import SHAPES, attention_core_flops, layer_flops
from .simulate import run as simulate_run
from .simulate import simulation_config
from .trace import _header
from .workload import DuWorkload

RESULT_SCHEMA = "pud-e2e-result"
RESULT_SCHEMA_VERSION = 1
MODEL_VERSION = "phase5-4"   # bump when a change alters cached results (phase5-1: fair v3 burst admission;
                             # phase5-2: PuDEnergy n_energy_fraction default 0.504 -> 0.88;
                             # phase5-3: calibrated host model, H §10 "Host-compute calibration";
                             # phase5-4: host rates refitted at the headline size (768-3,072 instances))
TRACE_WINDOW_CK_DEFAULT = 256  # [P] energy window trace for per-phase attribution
BASELINES = ("none", "analytical", "simulated")
MAX_OVERLAP_PASSES = 4  # host_overlap = "max": simulate until the injected HOST cycles are consistent
# Controller parameters a configuration may set (sensitivity only; W §5 seam).
CONTROLLER_PARAMS = {"pud_salp_local_edge_penalty": 0}


# ---- configuration -------------------------------------------------------------
def shape_dims(shape):
    """(name, dims) of a W §9 shape name or an explicit shape dict (needs ``name``)."""
    if isinstance(shape, str):
        return shape, dict(SHAPES[shape])
    dims = dict(shape)
    name = dims.pop("name")
    for key in ("H_q", "H_kv", "G", "d_model", "d_head", "L", "B"):
        if key not in dims:
            raise ValueError(f"shape dict lacks {key}")
    dims.setdefault("variant", "custom")
    return name, dims


def make_config(shape, fmt="fp8-e4m3", du=(4, 8), k=1, *, arith_variant="l0", optimized_add=True,
                ideal_salp=False, transfer_granularity="ideal", refresh=True, L=None, G=None,
                n_inst=None, host=None, energy=None, trace_window_ck=TRACE_WINDOW_CK_DEFAULT,
                transfer_order="instance", controller=None, capacity=None, rows_per_subarray=512,
                split=None):
    """Canonical e2e configuration (JSON-serializable; the cache key covers all of it).

    ``transfer_order`` and ``controller`` (``CONTROLLER_PARAMS`` overrides)
    are Phase-5 sensitivity options; they enter the configuration only when
    they differ from their defaults, so default configurations and their
    cache keys are unchanged. ``capacity`` (``layers``, ``policy``,
    ``reserved_fraction``) sets the W §10a capacity check's parameters; it
    does not change the simulation and enters only when given.
    ``rows_per_subarray`` selects the placement profile (W §10a [U]: 512, the
    r512 profile, by default; 1,024 = the frozen v1 profile of the phase-5
    results) and ``split`` places Score and Context in separate subarrays
    (default: split exactly when 512). The ``geometry`` entry is recorded only
    when it differs from the phase-5 (1,024, combined) geometry, so phase-5
    configurations and their cache keys are unchanged.
    """
    name, dims = shape_dims(shape)
    params = host_model.host_params(host)
    du = list(du) + [None] * (4 - len(du))
    d_s, u_s, d_c, u_c = du
    d_c = d_s if d_c is None else d_c
    u_c = u_s if u_c is None else u_c
    total = dims["B"] * dims["H_kv"]
    if n_inst is None and total % params["c_sys"]:
        raise ValueError("B*H_kv must be divisible by C_sys")
    sizes = dict(L=dims["L"] if L is None else L, G=dims["G"] if G is None else G,
                 n_inst=total // params["c_sys"] if n_inst is None else n_inst)
    controller = {param: int(value) for param, value in (controller or {}).items()}
    for param, value in controller.items():
        if param not in CONTROLLER_PARAMS:
            raise KeyError(f"unknown controller parameter {param!r}")
        if value < 0:
            raise ValueError(f"{param} must be nonnegative")
    controller = {n: v for n, v in controller.items() if v != CONTROLLER_PARAMS[n]}
    optional = {}
    if transfer_order != "instance":
        optional["transfer_order"] = transfer_order
    if controller:
        optional["controller"] = controller
    split = rows_per_subarray == 512 if split is None else bool(split)
    if (rows_per_subarray, split) != (1024, False):
        optional["geometry"] = dict(rows_per_subarray=int(rows_per_subarray), split=split)
    if capacity:
        unknown = set(capacity) - {"layers", "policy", "reserved_fraction"}
        if unknown:
            raise KeyError(f"unknown capacity parameters {sorted(unknown)}")
        optional["capacity"] = dict(capacity)
    return dict(
        shape=name, shape_dims=dims, sizes=sizes,
        overrides={key: v for key, v in sizes.items()
                   if v != (dims[key] if key != "n_inst" else total // params["c_sys"])},
        format=fmt, du=[d_s, u_s, d_c, u_c], k=k, ideal_salp=bool(ideal_salp),
        arith_variant=arith_variant,
        optimized_add=bool(optimized_add) if arith_variant != "l0" else False,
        transfer_granularity=transfer_granularity, refresh=bool(refresh),
        host=host_model.stored_params(params), energy=dict(energy or {}), trace_window_ck=int(trace_window_ck),
        **optional)


def _canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def config_key(config, extra=None):
    payload = dict(config=config, schema=RESULT_SCHEMA, schema_version=RESULT_SCHEMA_VERSION,
                   model=MODEL_VERSION, extra=extra)
    return hashlib.sha256(_canonical(payload).encode()).hexdigest()[:16]


def run_name(config):
    d_s, u_s, d_c, u_c = config["du"]
    du = f"{d_s}x{u_s}" + ("" if (d_c, u_c) == (d_s, u_s) else f"-{d_c}x{u_c}")
    geo = geometry_kwargs(config)
    tag = "" if geo == dict(rows_per_subarray=1024, split=False) else \
        f"-r{geo['rows_per_subarray']}{'s' if geo['split'] else ''}"
    return f"{config['shape']}-{config['format']}-{config['arith_variant']}-du{du}-k{config['k']}{tag}"


def build_workload(config):
    s = config["sizes"]
    d_s, u_s, d_c, u_c = config["du"]
    return DuWorkload(DuLayout(
        config["format"], L=s["L"], G=s["G"], n_inst=s["n_inst"], d_s=d_s, u_s=u_s, d_c=d_c, u_c=u_c,
        k=config["k"], ideal_salp=config["ideal_salp"],
        transfer_granularity=config["transfer_granularity"], arith_variant=config["arith_variant"],
        optimized_add=config["optimized_add"] if config["arith_variant"] != "l0" else True,
        transfer_order=config.get("transfer_order", "instance"), **geometry_kwargs(config)))


def geometry_kwargs(config):
    """``DuLayout`` geometry arguments of a configuration (phase-5 default: 1,024 rows, combined)."""
    geo = config.get("geometry") or {}
    return dict(rows_per_subarray=geo.get("rows_per_subarray", 1024), split=geo.get("split", False))


def _tck_ps():
    _, _, tick = simulation_config("unused", SimpleNamespace(ideal_salp=False))
    return tick


def _flops(config):
    s, dims = config["sizes"], config["shape_dims"]
    core = attention_core_flops(s["L"], s["G"], s["n_inst"])["total"]
    layer = layer_flops(dims, config["host"]["c_sys"])
    return dict(core=core, layer=layer["qkv"] + core + layer["projection"], qkv=layer["qkv"],
                projection=layer["projection"], batch=dims["B"])


def _energy_params(config):
    return dict(config["energy"], trace_window_ck=config["trace_window_ck"])


def _load_sim(directory):
    d = Path(directory)
    record = json.loads((d / "energy.json.ch0").read_text())
    bad = oracle.check(record)
    if bad:
        raise RuntimeError(f"PuDEnergy record differs from the offline oracle: {bad}")
    return (json.loads((d / "stats.json").read_text()), record,
            metrics.read_energy_trace(d / "energy_trace.csv.ch0"))


def _energy_assumptions(record):
    return dict(preset=record["preset"], constants=record["constants"],
                derived={k: v for k, v in record["derived"].items()})


def prior_art_requests(workload):
    """``(type, k, destinations)`` request counts of the step, from the programs."""
    lay = workload.layout
    counts = Counter()
    per_query = len(lay.row_sets) * lay.G
    for program in workload.programs.values():
        for op, rows in program.primitives:
            counts[(op, lay.k, len(rows) - 1 if op == "RowCopy" else None)] += per_query
    return counts


# ---- host-model inputs from the phase plan (H §10 calibration) ------------------
def _tail_fraction(chains):
    """Fraction of a phase's charged bursts in the last record of every Bank chain."""
    total = sum(r[-1] if isinstance(r, tuple) else r.count for recs in chains.values() for r in recs)
    last = sum(recs[-1][-1] if isinstance(recs[-1], tuple) else recs[-1].count for recs in chains.values())
    return last / total if total else 0.0


def host_context(workload):
    """Phase-plan inputs of the host model: RD labels per operand, tails, read-back transposes.

    ``tails[kind]`` = fraction of the term's work in the last-arriving records:
    the last record of every Bank chain of the final round's RD phase, times
    ``1/G`` (one round of ``G``). ``transposes`` = {transpose label: bytes} of
    the read-back (vertical -> horizontal) transposes.
    """
    lay = workload.layout
    rd_labels, tails = {}, {}
    for kind in ("score", "context"):
        phases = [p for p in workload.phases if p.kind == "rd" and p.label.startswith(f"rd_{kind}_ps_")]
        rd_labels[kind] = [p.label for p in phases]
        tails[kind] = _tail_fraction(phases[-1].chains(lay)) / len(phases)
    transposes = {p.label: p.bytes for p in workload.phases
                  if p.kind == "transpose" and p.label.startswith("transpose_rd_")}
    # The transpose phase before every WR and after every RD (transfer_dispatch = "on").
    transfers = ["transpose_" + p.label for p in workload.phases if p.kind in ("wr", "rd")]
    return dict(rd_labels=rd_labels, tails=tails, transposes=transposes, transfers=transfers)


def _measured_overlap(labels_by_kind, phase_records, stats):
    """{kind: simulated cycles of the RD phases in ``labels_by_kind[kind]``}."""
    front = stats["frontend"]
    cycles = {p["label"]: e - s for p, s, e in zip(phase_records, front["phase_start_cycles"],
                                                    front["phase_end_cycles"])}
    return {kind: sum(cycles[label] for label in labels) for kind, labels in labels_by_kind.items()}


# ---- H §6a predictor ------------------------------------------------------------
def primitive_costs(workload, cache_path=None):
    """Isolated single-request latency and command count per (opcode, rows, k).

    Each distinct request shape of the programs is simulated alone (no
    refresh) on row-set 0; results are cached in ``cache_path`` (JSON).
    """
    lay = workload.layout
    cache = {}
    if cache_path is not None and Path(cache_path).exists():
        cache = json.loads(Path(cache_path).read_text())
    rs = lay.row_sets[0]
    changed = False
    for program in workload.programs.values():
        for request in program.requests(lay, rs):
            key = f"{lay.geometry['name']}|{request[0]}|{len(request)}|k{lay.k}|ideal{int(lay.ideal_salp)}"
            if key in cache:
                continue
            scratch = Path(cache_path).parent if cache_path else Path(".")
            path = scratch / f"primitive_probe.{os.getpid()}.pud"
            path.write_text(_header(lay) + "PHASE 0 probe\nCHAIN 0\n" + " ".join(map(str, request)) + "\n")
            energy = scratch / f"primitive_probe_energy.{os.getpid()}.json"
            front, memory, _ = simulation_config(path, lay, refresh=False, energy_path=energy)
            sim = ramulator.Simulation(front, memory)
            try:
                sim.run()
                cycles = sim.stats["frontend"]["phase_end_cycles"][0]
            finally:
                sim.finalize()
            record = json.loads(Path(f"{energy}.ch0").read_text())
            commands = sum(sum(v.values()) for v in record["command_counts"].values())
            cache[key] = dict(cycles=cycles, commands=commands)
            changed = True
    if changed and cache_path is not None:
        # Atomic replace: parallel sweep workers may share the cache file.
        tmp = Path(f"{cache_path}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(cache, indent=2, sort_keys=True) + "\n")
        os.replace(tmp, cache_path)
    return cache


def predict(workload, host_cycles, params, costs, tck_ps):
    """H §6a analytical step estimate (reported beside the simulation, not a result)."""
    lay = workload.layout
    per_bank = Counter(rs.flat_bank for rs in lay.row_sets)
    pud = {}
    for kind, program in workload.programs.items():
        latency = commands = 0
        for request in program.requests(lay, lay.row_sets[0]):
            c = costs[f"{lay.geometry['name']}|{request[0]}|{len(request)}|k{lay.k}|ideal{int(lay.ideal_salp)}"]
            latency += c["cycles"]
            commands += c["commands"]
        pud[kind] = max(max(per_bank.values()) * latency, len(lay.row_sets) * commands)
    cycles = dict.fromkeys(("host", "transfer", "pud_score", "pud_context"), 0.0)
    for phase in workload.phases:
        if phase.kind == "host":
            cycles["host"] += host_cycles.get(phase.label, 0)
        elif phase.kind in ("wr", "rd"):
            cycles["transfer"] += host_model.memory_bound_ns(phase.bytes, params) * 1000.0 / tck_ps
        elif phase.kind == "pud":
            cycles["pud_" + phase.program.kind] += pud[phase.program.kind]
    total = sum(cycles.values())
    return dict(cycles=cycles, total_cycles=total, total_ns=total * tck_ps / 1000.0,
                pud_phase_cycles=pud)


def candidates(config_template, d_values=(1, 2, 4, 8, 16, 32, 64, 128),
               u_values=(1, 2, 4, 8, 16, 32, 64, 128)):
    """Feasible ``(d,u)`` (with ``(d_c,u_c) = (d_s,u_s)``) of a config template (W §7 L2)."""
    out = []
    for d in d_values:
        for u in u_values:
            config = dict(config_template, du=[d, u, d, u])
            try:
                build_workload(config)
            except LayoutError:
                continue
            out.append((d, u))
    return out


def predict_candidates(config_template, cache_path):
    """Predictor estimate of every feasible ``(d,u)``, ascending (H §6a selection input).

    Under ``host_overlap = "max"`` the overlapped RD durations are the
    predictor's own transfer estimate ``bytes / (eta_mem * BW_peak)``.
    """
    tck_ps, params = _tck_ps(), config_template["host"]
    out = []
    for d, u in candidates(config_template):
        workload = build_workload(dict(config_template, du=[d, u, d, u]))
        ctx = host_context(workload)
        predicted_rd = {kind: sum(host_model.memory_bound_ns(p.bytes, params) for p in workload.phases
                                  if p.label in labels) * 1000.0 / tck_ps
                        for kind, labels in ctx["rd_labels"].items()}
        components = host_model.pud_host_components(config_template["shape_dims"], workload.layout,
                                                     params, tck_ps, overlap=predicted_rd, tails=ctx["tails"],
                                                     transposes=ctx["transposes"], transfers=ctx["transfers"])
        pred = predict(workload, host_model.phase_cycles(components), params,
                       primitive_costs(workload, cache_path), tck_ps)
        out.append(dict(d=d, u=u, rows=workload.layout.row_budget["rows"],
                        row_sets=len(workload.layout.row_sets), total_ns=pred["total_ns"],
                        cycles=pred["cycles"]))
    return sorted(out, key=lambda e: e["total_ns"])


# ---- H §7 processor-only baselines -------------------------------------------------
def baseline_analytical(config):
    """O10 p.26 style: ``(K + V read + K/V append + host weight bytes) / BW_peak``."""
    s, params = config["sizes"], config["host"]
    kv = s["n_inst"] * s["L"] * D_HEAD
    append = 2 * s["n_inst"] * D_HEAD
    weights = host_model.host_bytes(config["shape_dims"], params)["total"]
    total = 2 * kv + append + weights
    return dict(k_bytes=kv, v_bytes=kv, append_bytes=append, host_bytes=weights, total_bytes=total,
                ns=total / params["bw_peak_gbps"])


class _BaselinePlan:
    """Processor-only v3 phase plan: horizontal K/V, whole-row RD streams (H §7)."""

    def __init__(self, config):
        g = self.geometry = du_geometry()
        s = config["sizes"]
        self.n_inst, self.L = s["n_inst"], s["L"]
        self.row_bytes = g["row_bits"] // 8
        self.burst_bytes = g["burst_bits"] // 8
        self.kv_bytes = self.n_inst * self.L * D_HEAD
        self.k_chunks = -(-self.kv_bytes // self.row_bytes)
        self.v_base = self.k_chunks * self.row_bytes

    def locate(self, offset):
        """Byte offset -> (flat Bank, Bank row, burst): rows interleave over 16 Banks."""
        chunk, within = divmod(offset, self.row_bytes)
        banks = self.geometry["banks"]
        return chunk % banks, chunk // banks, within // self.burst_bytes

    def stream(self, base, nbytes):
        """Whole-row RD records of ``nbytes`` starting at row-aligned ``base``."""
        records = []
        for start in range(base, base + nbytes, self.row_bytes):
            n = min(self.row_bytes, base + nbytes - start)
            bank, row, burst = self.locate(start)
            records.append((bank, row, burst, -(-n // self.burst_bytes)))
        return records

    def appends(self):
        records = []
        for base in (0, self.v_base):
            for i in range(self.n_inst):
                bank, row, burst = self.locate(base + (i * self.L + self.L - 1) * D_HEAD)
                records.append((bank, row, burst, D_HEAD // self.burst_bytes))
        return records

    def phases(self, host_cycles):
        plan = [("host_qkv", "host", []), ("wr_kv_append", "wr", self.appends()),
                ("rd_k", "rd", self.stream(0, self.kv_bytes)), ("host_softmax", "host", []),
                ("rd_v", "rd", self.stream(self.v_base, self.kv_bytes)), ("host_proj", "host", [])]
        out = []
        for i, (label, kind, records) in enumerate(plan):
            useful = {"wr_kv_append": 2 * self.n_inst * D_HEAD, "rd_k": self.kv_bytes,
                      "rd_v": self.kv_bytes}.get(label, 0)
            bursts = sum(r[3] for r in records)
            req = {"wr": {"Write": bursts}, "rd": {"Read": bursts}}.get(kind, {})
            out.append(dict(id=i, label=label, kind=kind, query=None, bytes=useful, bursts=bursts,
                            requests_by_type=req, host_cycles=host_cycles.get(label, 0),
                            records=records))
        return out

    @staticmethod
    def chains(records):
        """flat Bank -> records in trace order (the CHAIN content of one RD/WR phase)."""
        chains = {}
        for bank, row, burst, count in records:
            chains.setdefault(bank, []).append((row, burst, count))
        return {bank: sorted(chains[bank]) for bank in sorted(chains)}

    def tails(self):
        """H §10 tails: fraction of the K (Score) / V (Context) stream in each chain's last record."""
        return dict(score=_tail_fraction(self.chains(self.stream(0, self.kv_bytes))),
                    context=_tail_fraction(self.chains(self.stream(self.v_base, self.kv_bytes))))

    def trace(self, phases):
        g = self.geometry
        text = io.StringIO()
        text.write(_header(SimpleNamespace(geometry=g)))
        for p in phases:
            text.write(f"PHASE {p['id']} {p['label']}\n")
            if p["kind"] == "host" or p["host_cycles"]:
                text.write(f"HOST {p['host_cycles']}\n")
            if p["kind"] in ("wr", "rd"):
                op = "WR" if p["kind"] == "wr" else "RD"
                for bank, records in self.chains(p["records"]).items():
                    ctx = " ".join(map(str, (0, 0, bank % g["bank_groups"], bank // g["bank_groups"])))
                    text.write(f"CHAIN {bank}\n")
                    for row, burst, count in records:
                        text.write(f"{op} {ctx} {row} {burst} {count}\n")
        return text.getvalue()


def _baseline_components(config, params, tck_ps, plan, overlap):
    s = config["sizes"]
    return host_model.baseline_host_components(
        config["shape_dims"], s["L"], s["G"], s["n_inst"], params, tck_ps, fmt=config["format"],
        overlap=overlap, tails=plan.tails())


def _run_baseline_sim(config, out, plan, phases):
    (out / "trace.pud").write_text(plan.trace(phases))
    records = [{k: v for k, v in p.items() if k != "records"} for p in phases]
    frontend, memory, _ = simulation_config(
        out / "trace.pud", SimpleNamespace(ideal_salp=False), refresh=config["refresh"],
        energy_path=out / "energy.json", energy_trace_path=out / "energy_trace.csv",
        energy_params=_energy_params(config))
    (out / "config.json").write_text(json.dumps(dict(frontend=frontend, memory_system=memory), indent=2) + "\n")
    (out / "manifest.json").write_text(json.dumps(dict(schema="pud-e2e-baseline", schema_version=1,
                                                       phases=records), indent=2) + "\n")
    sim = ramulator.Simulation(frontend, memory)
    try:
        sim.run()
        stats = sim.stats
    finally:
        sim.finalize()
    (out / "stats.json").write_text(json.dumps(stats, indent=2) + "\n")
    front = stats["frontend"]
    reads = sum(p["bursts"] for p in records if p["kind"] == "rd")
    writes = sum(p["bursts"] for p in records if p["kind"] == "wr")
    if (front["host_reads_completed"], front["host_writes_completed"]) != (reads, writes):
        raise RuntimeError("baseline transfer counts differ from its plan")
    return records, stats


def _simulate_baseline(config, out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    params, tck_ps = config["host"], _tck_ps()
    plan = _BaselinePlan(config)
    rd = dict(score=["rd_k"], context=["rd_v"])
    # host_overlap = "max": first assume full overlap, then iterate on the simulated RD durations
    # (an RD phase precedes the host phase it feeds, so each pass fixes one more host phase).
    overlap = None if params["host_overlap"] == "sum" else dict(score=math.inf, context=math.inf)
    components = _baseline_components(config, params, tck_ps, plan, overlap)
    for _ in range(MAX_OVERLAP_PASSES):
        injected = host_model.phase_cycles(components)
        records, stats = _run_baseline_sim(config, out, plan, plan.phases(injected))
        if overlap is None:
            break
        components = _baseline_components(config, params, tck_ps, plan, _measured_overlap(rd, records, stats))
        if host_model.phase_cycles(components) == injected:
            break
    else:
        raise RuntimeError("host_overlap = 'max': baseline HOST cycles did not converge")
    stats, record, rows = _load_sim(out)
    flops = _flops(config)
    nbytes = host_model.host_bytes(config["shape_dims"], params)["total"]
    m = metrics.step_metrics(records, stats, record, rows, components, flops, nbytes, params,
                             processor_only=True)
    m["host_diagnostics"] = dict(c_hi_ns=host_model.c_hi_diagnostic(components, config["format"], params),
                                 label="[M] C_hi diagnostic only, never composed")
    return dict(kind="simulated", directory=str(out), phases_plan=[p["label"] for p in records], **m)


def baseline_config(config):
    """The configuration part a processor-only baseline depends on (its cache key).

    Since the calibrated host model it depends on the format (format-keyed
    dot-product and softmax rates) but not on ``(d,u)``, ``k`` or the PuD
    arithmetic. Nor on the PuD ``geometry`` or ``capacity`` options: the
    baseline has no PuD request, so the grouping of a Bank's rows into
    subarrays does not enter its timing or energy (checked by a test), and it
    is simulated on the v1 profile.
    """
    return {k: v for k, v in config.items()
            if k not in ("du", "k", "ideal_salp", "arith_variant", "optimized_add", "transfer_granularity",
                         "transfer_order", "controller", "geometry", "capacity")}


def baseline(config, root, mode="simulated", force=False):
    """H §7 baselines (analytical always cheap; simulated cached by its own key)."""
    if mode == "none":
        return None
    out = dict(analytical=baseline_analytical(config))
    if mode == "simulated":
        bconfig = baseline_config(config)
        key = config_key(bconfig, extra="baseline")
        directory = Path(root) / f"baseline-{config['shape']}-{key}"
        cached = directory / "baseline.json"
        if not force and cached.exists() and json.loads(cached.read_text()).get("key") == key:
            out["simulated"] = json.loads(cached.read_text())["result"]
        else:
            result = _simulate_baseline(config, directory)
            cached.write_text(json.dumps(dict(key=key, config=bconfig, result=result), indent=2) + "\n")
            out["simulated"] = result
    return out


def _comparison(ours, base):
    if not base:
        return None
    cmp = dict(analytical_ns=base["analytical"]["ns"],
               speedup_vs_analytical=base["analytical"]["ns"] / ours["latency"]["ns"])
    sim = base.get("simulated")
    if sim:
        cmp["simulated_ns"] = sim["latency"]["ns"]
        cmp["speedup_vs_simulated"] = sim["latency"]["ns"] / ours["latency"]["ns"]
        cmp["energy_ratio_vs_simulated"] = {
            scope: ours["energy_nj"]["scopes"][scope] / sim["energy_nj"]["scopes"][scope]
            for scope in ours["energy_nj"]["scopes"]}
        cmp["flops_per_j_ratio_vs_simulated"] = {
            scope: (ours["flops_per_j"][scope] / sim["flops_per_j"][scope]
                    if ours["flops_per_j"][scope] and sim["flops_per_j"][scope] else None)
            for scope in ours["flops_per_j"]}
    return cmp


# ---- composer ------------------------------------------------------------------
def compose(config, root, *, baseline_mode="simulated", predictor=False, force=False,
            force_baseline=None, keep_trace=False, host_cycles_override=None):
    """Run (or reuse) one e2e configuration under ``root``; return the result record.

    ``host_cycles_override`` replaces the host model's HOST cycles (a
    ``{label: cycles}`` mapping, unspecified phases 0); it exists for the
    zero-host equivalence check and is part of the cache key.
    ``force_baseline`` (default: ``force``) reruns the shared baseline.
    """
    force_baseline = force if force_baseline is None else force_baseline
    root = Path(root)
    key = config_key(config, extra=dict(baseline=baseline_mode, predictor=predictor,
                                        host_cycles_override=host_cycles_override))
    out = root / f"{run_name(config)}-{key}"
    cached = out / "result.json"
    if not force and cached.exists():
        result = json.loads(cached.read_text())
        if result.get("key") == key:
            result["cached"] = True
            return result
    workload = build_workload(config)
    params, tck_ps = config["host"], _tck_ps()
    ctx = host_context(workload)

    def host(overlap):
        return host_model.pud_host_components(config["shape_dims"], workload.layout, params, tck_ps,
                                              overlap=overlap, tails=ctx["tails"], transposes=ctx["transposes"],
                                              transfers=ctx["transfers"])

    shape_arg = dict(config["shape_dims"], name=config["shape"])

    def simulate(injected):
        result = simulate_run(workload, out / "sim", shape=shape_arg, c_sys=params["c_sys"],
                              host_cycles=injected, refresh=config["refresh"], energy=True, energy_trace=True,
                              energy_params=_energy_params(config), controller_params=config.get("controller"))
        return result, json.loads((out / "sim" / "manifest.json").read_text())

    # host_overlap = "max" (H §10): the accumulation terms overlap the RD phases that feed them. Pass 1
    # assumes full overlap; each further pass uses the simulated RD durations. An RD phase precedes the
    # host phase it feeds, so a pass leaves every earlier phase unchanged and the loop converges.
    overlap = None if params["host_overlap"] == "sum" or host_cycles_override is not None \
        else dict(score=math.inf, context=math.inf)
    components = host(overlap)
    for passes in range(1, MAX_OVERLAP_PASSES + 1):
        if host_cycles_override is not None:
            components = [dict(c, cycles=0, ns=0.0) for c in components]
            injected = dict(host_cycles_override)
        else:
            injected = host_model.phase_cycles(components)
        sim, manifest = simulate(injected)
        if overlap is None:
            break
        stats = json.loads((out / "sim" / "stats.json").read_text())
        components = host(_measured_overlap(ctx["rd_labels"], manifest["phases"], stats))
        if host_model.phase_cycles(components) == injected:
            break
    else:
        raise RuntimeError("host_overlap = 'max': HOST cycles did not converge")
    stats, record, rows = _load_sim(out / "sim")
    if not keep_trace:
        (out / "sim" / "trace.pud").unlink()
    flops = _flops(config)
    nbytes = host_model.host_bytes(config["shape_dims"], params)
    m = metrics.step_metrics(manifest["phases"], stats, record, rows, components, flops, nbytes["total"],
                             params)
    pa = prior_art.prior_art_totals(prior_art_requests(workload))
    predicted = None
    if predictor:
        costs = primitive_costs(workload, root / "primitive_costs.json")
        predicted = predict(workload, injected, params, costs, tck_ps)
    base = baseline(config, root, baseline_mode, force=force_baseline)
    c_sys = params["c_sys"]
    result = dict(
        schema=RESULT_SCHEMA, schema_version=RESULT_SCHEMA_VERSION, model_version=MODEL_VERSION,
        key=key, cached=False, directory=str(out), config=config,
        manifest=dict(file=str(out / "sim" / "manifest.json"),
                      **{k: manifest[k] for k in (
                          "shape", "c_sys", "format", "arithmetic", "L", "G", "n_inst", "d_s", "u_s",
                          "d_c", "u_c", "k", "ideal_salp", "variant", "transfer_granularity",
                          "row_budget", "columns_per_instance", "total_columns", "min_subarrays",
                          "k_single_step", "row_set_count", "banks_used", "sequential_row_sets_per_bank",
                          "transfer_bytes", "host_adds", "programs", "flops", "excluded_bytes",
                          "expected", "requests_by_type")}),
        assumptions=dict(host=host_model.assumption_table(params),
                         host_c_hi_diagnostic=dict(values=host_model.C_HI_DIAGNOSTIC, unit="work/ns/socket",
                                                   label="[M]", source=host_model.C_HI_SOURCE),
                         energy=_energy_assumptions(record),
                         trace_window_ck=dict(value=config["trace_window_ck"], label="[P]",
                                              source="per-phase energy/command attribution window"),
                         scale_down="H §1 conditions C1-C7 adopted as stated assumptions"),
        host_bytes=nbytes, host_cycles=injected, **m,
        host_diagnostics=dict(c_hi_ns=host_model.c_hi_diagnostic(components, config["format"], params),
                              label="[M] C_hi diagnostic only, never composed with simulated memory time"),
        predictor=predicted,
        prior_art=dict(total_nj=pa["total_nj"], energy_nj_by_type=pa["energy_nj_by_type"],
                       requests=pa["requests"], constants=pa["constants"],
                       plugin_pud_dynamic_nj=m["energy_nj"]["pud_dynamic"],
                       plugin_pud_dynamic_upper_nj=m["energy_nj"]["pud_dynamic_upper"],
                       plugin_dynamic_comparable_nj=record["totals_nj"]["dynamic_comparable"],
                       plugin_dynamic_comparable_upper_nj=record["totals_nj"]["dynamic_comparable_upper"]),
        baselines=base, comparison=_comparison(m, base),
        capacity=capacity_model.report(config),
        system=dict(c_sys=c_sys, rule="latency = channel latency; throughput, FLOPs and power x C_sys; "
                    "FLOPS/J and per-DIMM power per channel; system peak = C_sys x DIMM peak + P_active",
                    latency_ns=m["latency"]["ns"], core_flops=flops["core"] * c_sys,
                    layer_flops=flops["layer"] * c_sys),
        simulation=dict(wall_seconds=sim["simulation_wall_seconds"],
                        trace_generation_seconds=sim["trace_generation_seconds"],
                        trace_bytes=sim["trace_bytes"], trace_kept=bool(keep_trace), passes=passes))
    cached.write_text(json.dumps(result, indent=2) + "\n")
    row = flat_row(result)
    with open(out / "result.csv", "w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(row))
        writer.writeheader()
        writer.writerow(row)
    return result


# ---- W §10a capacity check (derived from the configuration, not simulated) ----
CAPACITY_COLUMNS = ("policy", "layers", "reserved_fraction", "bands_per_subarray", "n_inst_max", "B_max",
                    "instance_layers_per_dimm", "subarrays_used_fraction", "layout_efficiency", "feasible",
                    "active_row_sets", "layer_aligned_to_k_sets")


def capacity_columns(config):
    """``capacity.*`` CSV columns of a configuration, plus the as-implemented (column) layout's check."""
    rec = capacity_model.report(config)
    if rec is None:
        return {}
    out = {f"capacity.{name}": rec[name] for name in CAPACITY_COLUMNS}
    column = capacity_model.report(dict(config, capacity=dict(config.get("capacity") or {}, policy="column")))
    out["capacity.feasible_column_layout"] = column["feasible"]
    out["capacity.B_max_column_layout"] = column["B_max"]
    return out


# ---- flat CSV row ----------------------------------------------------------------
_SKIP = {"categories", "categories_upper", "host_components", "phases", "phases_plan", "programs",
         "row_sets", "constants", "derived", "envelopes_mw"}


def _flatten(prefix, value, out):
    if isinstance(value, dict):
        for k, v in value.items():
            if k in _SKIP:
                continue
            _flatten(f"{prefix}.{k}" if prefix else str(k), v, out)
    elif isinstance(value, (list, tuple)):
        return
    else:
        out[prefix] = value


def flat_row(result):
    """One flat ``{column: scalar}`` row for sweeps (Phase 5)."""
    c = result["config"]
    d_s, u_s, d_c, u_c = c["du"]
    row = dict(key=result["key"], shape=c["shape"], format=c["format"], arith_variant=c["arith_variant"],
               optimized_add=c["optimized_add"], d_s=d_s, u_s=u_s, d_c=d_c, u_c=u_c, k=c["k"],
               variant=result["manifest"]["variant"], ideal_salp=c["ideal_salp"],
               transfer_granularity=c["transfer_granularity"],
               transfer_order=c.get("transfer_order", "instance"),
               salp_local_edge_penalty=c.get("controller", {}).get("pud_salp_local_edge_penalty", 0),
               refresh=c["refresh"], rows_per_subarray=geometry_kwargs(c)["rows_per_subarray"],
               split=geometry_kwargs(c)["split"],
               L=c["sizes"]["L"], G=c["sizes"]["G"], n_inst=c["sizes"]["n_inst"], c_sys=c["host"]["c_sys"],
               row_set_count=result["manifest"]["row_set_count"],
               sequential_row_sets_per_bank=result["manifest"]["sequential_row_sets_per_bank"],
               host_adds=result["manifest"]["host_adds"]["total"])
    for section in ("latency", "throughput", "energy_nj", "flops_per_j", "power", "bus", "data_movement",
                    "cross_check", "comparison"):
        _flatten(section, result.get(section), row)
    if result.get("predictor"):
        row["predictor.total_ns"] = result["predictor"]["total_ns"]
    row.update(capacity_columns(c))
    row["prior_art.total_nj"] = result["prior_art"]["total_nj"]
    for name, entry in result["assumptions"]["host"].items():
        row[f"host.{name}"] = entry["value"]
    return row
