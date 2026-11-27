"""Whole-DRAM KV-cache capacity of the d/u layout (W §10a, H §1a).

The simulated channel computes one layer per decode step, but every layer's
KV cache of every resident request must be stored in the ``C_sys`` DIMMs.
This module answers, from the ``DuLayout`` row budget and the placement
profile: how many (request, KV head, layer) *instance-layers* fit in one
DIMM, hence the largest batch ``B_max`` the whole system holds, and where the
cells go (K/V payload, input replicas, partial sums, workspace, unusable
rows, free).

Column of one instance (W §7): ``C`` constant rows, ``T`` temporaries,
``b*(d_s + d_c)`` input-replica rows, ``b*(d_s*u_s + d_c*u_c)`` K/V payload
rows, ``b*(u_s + u_c)`` partial-sum rows and ``2b`` scratch rows (``P``,
``X``); an instance has ``128*L/(d*u)`` columns. A *band* is the
per-instance part of a column; several bands can be stacked in one subarray
when a column needs fewer rows than the subarray has. With ``dot = "fused"``
a partial sum is 32 rows (INT32 / binary32), there is no ``P``/``X`` scratch,
and ``T`` is the fused operation's temporaries.

Packing policies:

- ``"shared-io"`` (default, [P] W §10a): bands of *different layers* share
  one copy of the constants, temporaries, input replicas, partial sums and
  ``P``/``X`` of a subarray (one layer computes at a time in a decode step and
  these rows are per-step scratch). A band holds only K/V payload.
- ``"private-io"`` (rejected alternative, reported): every band keeps its own
  input-replica and partial-sum rows; constants, temporaries and ``P``/``X``
  are shared.
- ``"column"`` (the layout as implemented by ``DuLayout``): one band per
  column; the rows above ``rows_used`` are unusable.

``split = True`` (analysis only; not simulated) places Score (K) and Context
(V) of an instance in two subarrays of one Bank (a *unit* of 2 subarrays),
each with its own constants, temporaries and ``P``/``X``; it is what a
512-row subarray needs when Score and Context do not fit together.

Placement (W §10a): the column ranges of one band slot are listed Bank-first
(column range ``c`` in Bank ``(c div 65536) mod 16``), slot-major; every layer
owns one consecutive run of ``n_inst*N_col`` columns of that list. Capacity is
therefore column-granular and independent of ``k``: a run is at most one slot
long, so it never stacks two bands of one layer in a column range, and the
active layer's row-sets are ``DuLayout``'s Bank-first row-sets up to a
rotation of Banks and subarrays (timing-equivalent). Layers may share a
``k``-set: activating it for one layer also computes on the other layer's
columns, which only reads that layer's K/V rows and writes the shared
per-step scratch rows. A run that does not start on a ``k``-set boundary
touches at most one more, partially used row-set than the aligned
``DuLayout`` placement (``layer_aligned_to_k_sets`` reports it).
"""
import math

from .layout import D_HEAD, DuLayout, LayoutError, du_geometry
from .shapes import SHAPES

POLICIES = ("shared-io", "private-io", "column")
DEFAULT_POLICY = "shared-io"
# Decoder layers per W §9 shape. Not in the repository's slide material (the decks draw
# "Decoder 0 .. Ndec-1"); public model configurations: GPT-3 6.7B 32 layers (Brown et al. 2020,
# Table 2.1), Llama 3.1 8B 32 and 70B 80 layers (Llama 3 Herd of Models 2024, Table 3).
LAYERS = {"gpt3-6.7b": 32, "llama3.1-8b": 32, "llama3.1-70b": 80}
LAYERS_SOURCE = ("public model configurations (GPT-3 paper Table 2.1; Llama 3 Herd paper Table 3); "
                 "not in the slide decks")
# Nominal parameter counts from the model names [A]: only for the weight-reservation
# sensitivity (weights at 1 B/parameter, H §5 w_bytes).
NOMINAL_PARAMETERS = {"gpt3-6.7b": 6.7e9, "llama3.1-8b": 8.0e9, "llama3.1-70b": 70.0e9}
_SHARED = {"shared-io": ("constants", "temporaries", "replicas", "partial_sums", "scratch"),
           "private-io": ("constants", "temporaries", "scratch"), "column": ()}


def base_shape(name):
    """W §9 shape name a (possibly load-labelled) shape name derives from, or None."""
    for base in sorted(SHAPES, key=len, reverse=True):
        if name == base or name.startswith(base + "-"):
            return base
    return None


def dimm_geometry(rows_per_subarray=512, rows_per_bank=None):
    """Subarrays, columns and cells of one DIMM from the placement profile.

    ``rows_per_subarray`` groups the profile's rows per Bank into subarrays of
    that height (512 = the r512 profile, 1,024 = v1). ``rows_per_bank``
    (analysis only) replaces the profile's 65,536 rows per Bank, e.g. 32,768
    for a 4Gb x8 organization.
    """
    g = du_geometry()
    rows_per_bank = g["rows_per_subarray"] * g["subarrays_per_bank"] if rows_per_bank is None else rows_per_bank
    r = rows_per_subarray
    if r <= 0 or rows_per_bank % r:
        raise ValueError("rows_per_subarray must divide the rows per Bank")
    subarrays = g["banks"] * (rows_per_bank // r)
    cells = g["banks"] * rows_per_bank * g["row_bits"]
    return dict(banks=g["banks"], subarrays_per_bank=rows_per_bank // r, subarrays=subarrays,
                rows_per_subarray=r, columns_per_subarray=g["row_bits"], cells=cells, bytes=cells // 8,
                profile=g["name"], profile_rows_per_subarray=g["rows_per_subarray"])


def column_rows(fmt, L, du, arith_variant="l0", optimized_add=True, dot="mul-add"):
    """Rows of one instance column by category, per kind and combined.

    Uses ``DuLayout`` for every W §7 constraint (raises ``LayoutError``); the
    row budget is checked by the caller against its own subarray height.
    """
    d_s, u_s, d_c, u_c = du
    # Split 1,024-row layout: every W §7 constraint, per-kind rows only checked against 1,024.
    lay = DuLayout(fmt, L=L, G=1, n_inst=1, d_s=d_s, u_s=u_s, d_c=d_c, u_c=u_c,
                   arith_variant=arith_variant, optimized_add=optimized_add, split=True, dot=dot)
    b, p = lay.bits, lay.ps_bits
    common = dict(constants=lay.row_budget["constants"], temporaries=lay.row_budget["temporaries"],
                  scratch=0 if lay.dot == "fused" else 2 * b)
    score = dict(common, replicas=b * d_s, payload=b * d_s * u_s, partial_sums=p * u_s)
    context = dict(common, replicas=b * d_c, payload=b * d_c * u_c, partial_sums=p * u_c)
    both = dict(common, replicas=b * (d_s + d_c), payload=b * (d_s * u_s + d_c * u_c),
                partial_sums=p * (u_s + u_c))
    assert (sum(score.values()), sum(context.values())) == (lay.kind_rows["score"], lay.kind_rows["context"])
    return dict(rows=both, score=score, context=context, rows_used=sum(both.values()), bits=b,
                columns_per_instance=lay.columns_per_instance)


def _band(rows, policy, height):
    """(shared rows, band rows, bands per subarray) of one subarray holding ``rows`` columns."""
    shared = sum(rows[n] for n in _SHARED[policy])
    band = sum(rows.values()) - shared
    if policy == "column":
        return shared, band, 1 if band <= height else 0
    return shared, band, max(0, (height - shared) // band)


def capacity(shape, fmt, du, k=1, *, c_sys=8, layers=None, policy=DEFAULT_POLICY, reserved_fraction=0.0,
             rows_per_subarray=512, split=None, rows_per_bank=None, B=None, n_inst=None, arith_variant="l0",
             optimized_add=True, dot="mul-add"):
    """Capacity record of one (shape, format, (d_s,u_s,d_c,u_c), k) configuration.

    ``shape``: W §9 name or dims dict (``H_kv``, ``L``; ``name`` for the layer
    default). ``layers`` = layers resident (default: all layers of the shape).
    ``reserved_fraction`` = fraction of every DIMM's subarrays reserved for
    non-KV data (default 0, [A]). ``rows_per_subarray`` (default 512, W §10a
    [U]) and ``split`` (default: split exactly at 512) give the geometry;
    ``rows_per_bank`` is an analysis-only organization override. With ``B`` (or the per-channel ``n_inst``) the record also
    checks that load: resident instance-layers, subarrays used, feasibility.
    Infeasible row budgets give ``B_max = 0`` with ``row_budget_ok = False``.
    """
    if policy not in POLICIES:
        raise ValueError("policy must be one of " + ", ".join(POLICIES))
    if not 0.0 <= reserved_fraction < 1.0:
        raise ValueError("reserved_fraction must be in [0, 1)")
    dims = SHAPES[shape] if isinstance(shape, str) else shape
    name = shape if isinstance(shape, str) else dims.get("name", "")
    if layers is None:
        layers = LAYERS.get(base_shape(name) or "")
        if layers is None:
            raise ValueError(f"layer count of shape {name!r} unknown: pass layers")
    du = tuple(du) + (None,) * (4 - len(du))
    d_s, u_s, d_c, u_c = du
    du = (d_s, u_s, d_s if d_c is None else d_c, u_s if u_c is None else u_c)
    L, H_kv = dims["L"], dims["H_kv"]
    col = column_rows(fmt, L, du, arith_variant, optimized_add, dot)
    split = rows_per_subarray == 512 if split is None else bool(split)
    g = dimm_geometry(rows_per_subarray, rows_per_bank)
    height = g["rows_per_subarray"]
    members = (col["score"], col["context"]) if split else (col["rows"],)
    bands = [_band(rows, policy, height) for rows in members]
    s = min(b[2] for b in bands)
    unit = len(members)                      # subarrays per column range
    units = int((1.0 - reserved_fraction) * g["subarrays"]) // unit
    cols = units * g["columns_per_subarray"]  # column ranges per band slot
    # Column-granular: all layers' bands within s slots of every column range, and one layer never
    # more than one slot of a column range (no stacked bands of one layer). Layers may share a set.
    n_max = min(s * cols // layers, cols) // col["columns_per_instance"]
    B_max = _batch_for(n_max, H_kv, c_sys)
    rec = dict(
        policy=policy, split=bool(split), layers=layers, reserved_fraction=reserved_fraction, c_sys=c_sys,
        k=k, du=list(du), rows_per_subarray=height, subarrays_per_dimm=g["subarrays"],
        dimm_bytes=g["bytes"], profile=g["profile"], column_rows=dict(col["rows"]),
        rows_used=col["rows_used"], row_budget_ok=s > 0,
        shared_rows=[b[0] for b in bands], band_rows=[b[1] for b in bands], bands_per_subarray=s,
        instances_per_band=g["columns_per_subarray"] / col["columns_per_instance"],
        columns_per_instance=col["columns_per_instance"], usable_column_ranges=cols,
        n_inst_max=n_max, B_max=B_max, instance_layers_per_dimm_max=n_max * layers,
        payload_bytes_per_instance_layer=2 * D_HEAD * L * col["bits"] // 8,
        **({"dot": dot} if dot != "mul-add" else {}))
    ctx = dict(col=col, g=g, members=members, unit=unit)
    rec["breakdown_at_B_max"] = _breakdown(rec, B_max * H_kv // c_sys, ctx)
    rec["layout_efficiency"] = rec["breakdown_at_B_max"]["payload"]
    if B is not None or n_inst is not None:
        if n_inst is None:
            if (B * H_kv) % c_sys:
                raise ValueError("B*H_kv must be divisible by C_sys")
            n_inst = B * H_kv // c_sys
        used = _breakdown(rec, n_inst, ctx)
        active = n_inst * col["columns_per_instance"]
        rec.update(B=n_inst * c_sys / H_kv, n_inst=n_inst, instance_layers_per_dimm=n_inst * layers,
                   feasible=s > 0 and n_inst <= n_max,
                   active_row_sets=-(-active // (k * g["columns_per_subarray"])),
                   layer_aligned_to_k_sets=active % (k * g["columns_per_subarray"]) == 0,
                   active_subarrays=math.ceil(n_inst * col["columns_per_instance"] / g["columns_per_subarray"]),
                   subarrays_used_fraction=used["subarrays_touched"] / g["subarrays"], breakdown=used)
    return rec


def _batch_for(n_inst_max, H_kv, c_sys):
    """Largest batch whose per-channel slice ``B*H_kv/C_sys`` is an integer <= ``n_inst_max``."""
    B = n_inst_max * c_sys // H_kv
    while B > 0 and (B * H_kv) % c_sys:
        B -= 1
    return B


def _breakdown(rec, n, ctx):
    """Cell fractions of one DIMM holding ``n`` instances x ``layers`` layers (per channel).

    Slot-major fill: band slot 0 of every column range first, so the touched
    column ranges are ``min(all, band columns)``.
    """
    col, g, members, unit = ctx["col"], ctx["g"], ctx["members"], ctx["unit"]
    band_columns = n * rec["layers"] * col["columns_per_instance"]
    columns = min(rec["usable_column_ranges"], band_columns)
    cells = dict.fromkeys(("payload", "replicas", "partial_sums", "workspace"), 0)
    shared = set(_SHARED[rec["policy"]])
    for rows in members:
        for cat, names in (("payload", ("payload",)), ("replicas", ("replicas",)),
                           ("partial_sums", ("partial_sums",)),
                           ("workspace", ("constants", "temporaries", "scratch"))):
            for nm in names:
                cells[cat] += (columns if nm in shared else band_columns) * rows[nm]
    touched = -(-columns // g["columns_per_subarray"]) * unit * g["rows_per_subarray"] * g["columns_per_subarray"]
    cells["unusable"] = touched - sum(cells.values())
    cells["free"] = g["cells"] - touched
    out = {key: value / g["cells"] for key, value in cells.items()}
    out["subarrays_touched"] = touched // (g["rows_per_subarray"] * g["columns_per_subarray"])
    return out


def capacity_batch(shape, fmt, du, **kw):
    """Capacity-derived batch of one (shape, (d,u)); independent of ``k`` ([P] W §10a)."""
    return capacity(shape, fmt, du, 1, **kw)["B_max"]


def processor_capacity(shape, *, c_sys=8, layers=None, reserved_fraction=0.0, bytes_per_element=1,
                       rows_per_bank=None):
    """Horizontal (processor-only) KV layout: K+V payload only, no layout overhead."""
    dims = SHAPES[shape] if isinstance(shape, str) else shape
    name = shape if isinstance(shape, str) else dims.get("name", "")
    layers = LAYERS[base_shape(name)] if layers is None else layers
    g = dimm_geometry(512, rows_per_bank)
    per = 2 * D_HEAD * dims["L"] * bytes_per_element
    n_max = int(g["bytes"] * (1.0 - reserved_fraction)) // (per * layers)
    return dict(layers=layers, reserved_fraction=reserved_fraction, n_inst_max=n_max,
                B_max=_batch_for(n_max, dims["H_kv"], c_sys), payload_bytes_per_instance_layer=per,
                layout_efficiency=n_max * layers * per / g["bytes"])


def weight_reserved_fraction(shape, c_sys=8, w_bytes=1):
    """[A] sensitivity: fraction of every DIMM the model weights need (nominal count, 1 B each)."""
    return NOMINAL_PARAMETERS[base_shape(shape)] * w_bytes / (c_sys * dimm_geometry()["bytes"])


def report(config):
    """Capacity check of one e2e configuration (``e2e.make_config``) at its own load.

    The configuration's optional ``capacity`` entry supplies ``layers``,
    ``policy`` and ``reserved_fraction``. Returns None when the shape's layer
    count is unknown and not given, or the layout is infeasible.
    """
    opts = dict(config.get("capacity") or {})
    if opts.get("layers") is None and LAYERS.get(base_shape(config["shape"]) or "") is None:
        return None
    dims = dict(config["shape_dims"], name=config["shape"], L=config["sizes"]["L"])
    geo = config.get("geometry") or {}
    try:
        return capacity(dims, config["format"], config["du"], config["k"], c_sys=config["host"]["c_sys"],
                        rows_per_subarray=geo.get("rows_per_subarray", 1024), split=geo.get("split", False),
                        layers=opts.get("layers"), policy=opts.get("policy", DEFAULT_POLICY),
                        reserved_fraction=opts.get("reserved_fraction", 0.0), n_inst=config["sizes"]["n_inst"],
                        arith_variant=config["arith_variant"],
                        optimized_add=config["optimized_add"] if config["arith_variant"] != "l0" else True,
                        dot=config.get("dot", "mul-add"))
    except LayoutError:
        return None
