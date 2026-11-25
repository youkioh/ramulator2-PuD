"""PUD_TRACE 3 writer and e2e manifest of one d/u decode step (WU3.3).

Contract: H §3 grammar and §6 phase list; W §7 one CHAIN per Bank per phase.
``host_cycles`` is the seam through which the e2e composer (WU4.1) injects
the HOST duration of any phase, keyed by phase label or id; every phase
defaults to 0, so host and transpose phases have zero duration until then.
"""
from collections import Counter
import os

from .shapes import C_SYS_DEFAULT, SHAPES, layer_flops

SCHEMA = "pud-du-e2e"
SCHEMA_VERSION = 1
TRACE_FORMAT = "PUD_TRACE 3"
# Controller statistic names (legacy_pud_statistic_name) of the trace opcodes.
STAT_NAMES = {"RowCopy": "rowcopy", "MAJ3": "maj3", "MAJ5": "maj5", "NOT": "not",
              "NOT_COPY": "not_copy"}


def resolve_host_cycles(workload, host_cycles=None):
    """Per-phase HOST cycles from a {label or id: cycles} mapping (default 0)."""
    phases = workload.phases
    out = [0] * len(phases)
    by_label = {p.label: p.id for p in phases}
    for key, value in (host_cycles or {}).items():
        index = key if type(key) is int else by_label.get(key)
        if index is None or not 0 <= index < len(phases):
            raise KeyError(f"unknown phase {key!r}")
        if type(value) is not int or value < 0:
            raise ValueError(f"HOST cycles of phase {key!r} must be a nonnegative integer")
        out[index] = value
    return out


def _header(layout):
    g = layout.geometry
    return (f"{TRACE_FORMAT}\nPROFILE {g['name']}\nBANK_LEVELS {' '.join(g['bank_levels'])}\n"
            f"BANK_SIZES {' '.join(map(str, g['bank_sizes']))}\n")


def _pud_lines(layout, phase, flat_bank, cache):
    """Compute lines of one Bank's row-sets; local-row text cached per program."""
    rows_per = layout.geometry["rows_per_subarray"]
    mats = f"0 {layout.geometry['logical_mats'] - 1}"
    out = []
    for rs in layout.row_sets:
        if rs.flat_bank != flat_bank:
            continue
        key = (phase.program.kind, rs.s0)
        if key not in cache:
            base = (rs.s0 + layout.kind_offset(phase.program.kind)) * rows_per
            cache[key] = [(op, " ".join(str(base + r) for r in rows))
                          for op, rows in phase.program.primitives]
        head = f"{' '.join(map(str, rs.context))} {mats} {rs.k}"
        out.extend(f"{op} {head} {rows}\n" for op, rows in cache[key])
    return out


def iter_trace(workload, host_cycles=None):
    """Yield the trace text in chunks (header, then one chunk per CHAIN)."""
    layout = workload.layout
    cycles = resolve_host_cycles(workload, host_cycles)
    yield _header(layout)
    cache = {}
    for phase in workload.phases:
        head = f"PHASE {phase.id} {phase.label}\n"
        if phase.kind == "host" or cycles[phase.id]:
            head += f"HOST {cycles[phase.id]}\n"
        yield head
        if phase.kind in ("wr", "rd"):
            opcode = "WR" if phase.kind == "wr" else "RD"
            for flat_bank, records in phase.chains(layout).items():
                yield f"CHAIN {flat_bank}\n" + "".join(
                    f"{opcode} {' '.join(map(str, r.context))} {r.bank_row} {r.first_burst} {r.count}\n"
                    for r in records)
        elif phase.kind == "pud":
            for flat_bank in sorted({rs.flat_bank for rs in layout.row_sets}):
                yield f"CHAIN {flat_bank}\n" + "".join(_pud_lines(layout, phase, flat_bank, cache))


def write_trace(workload, path, host_cycles=None):
    """Write the PUD_TRACE 3 file; returns {path, bytes, lines}."""
    lines = 0
    with open(path, "w", buffering=1 << 20) as stream:
        for chunk in iter_trace(workload, host_cycles):
            lines += chunk.count("\n")
            stream.write(chunk)
    return dict(path=str(path), bytes=os.path.getsize(path), lines=lines, format=TRACE_FORMAT)


def _chain_count(workload, phase):
    layout = workload.layout
    if phase.kind == "pud":
        return len({rs.flat_bank for rs in layout.row_sets})
    if phase.kind in ("wr", "rd"):
        return len({r.flat_bank for g in phase.groups for r in g.records})
    return 0


def build_manifest(workload, *, shape=None, c_sys=C_SYS_DEFAULT, host_cycles=None, trace=None):
    """Manifest ``pud-du-e2e`` v1 from ``DuWorkload.summary()``.

    ``shape`` names a W §9 shape (or is a shape dict); its layer FLOPs and
    the excluded projection-gather bytes (H §5: ``B*d_model`` one-byte
    values per channel) are reported only then. ``expected`` holds the exact
    controller and frontend counts the simulation must reproduce.
    """
    summary = workload.summary()
    core_flops = summary.pop("core_flops")
    cycles = resolve_host_cycles(workload, host_cycles)
    phases = []
    for record, phase in zip(summary.pop("phases"), workload.phases):
        record["host_cycles"] = cycles[phase.id]
        record["chains"] = _chain_count(workload, phase)
        phases.append(record)
    layout = workload.layout
    shape_record = None
    layer = excluded = None
    if shape is not None:
        name = shape if isinstance(shape, str) else shape.get("name")
        dims = dict(SHAPES[shape]) if isinstance(shape, str) else dict(shape)
        dims.pop("name", None)
        overrides = {key: getattr(layout, key) for key in ("L", "G")
                     if dims.get(key) is not None and dims[key] != getattr(layout, key)}
        shape_record = dict(name=name, **dims, overrides=overrides)
        flops = layer_flops(dims, c_sys)
        # Core FLOPs follow the simulated layout (which may be scaled down).
        core = core_flops["total"]
        layer = dict(qkv=flops["qkv"], core=core, projection=flops["projection"],
                     layer=flops["qkv"] + core + flops["projection"])
        excluded = dict(projection_gather=dims["B"] * dims["d_model"])
    totals = summary["requests_by_type"]
    pud_requests = {op: n for op, n in totals.items() if op in STAT_NAMES}
    return {
        "schema": SCHEMA, "schema_version": SCHEMA_VERSION,
        "shape": shape_record, "c_sys": c_sys,
        **summary,
        "phases": phases,
        "flops": dict(core=core_flops, layer=layer),
        "excluded_bytes": excluded,
        "expected": dict(pud_requests=sum(pud_requests.values()),
                         pud_requests_by_type=pud_requests,
                         host_reads=totals.get("Read", 0), host_writes=totals.get("Write", 0),
                         phases=len(phases)),
        "trace": trace,
    }


def phase_totals(manifest):
    """Sum per-phase request counts (consistency helper for callers and tests)."""
    return dict(sum((Counter(p["requests_by_type"]) for p in manifest["phases"]), Counter()))
