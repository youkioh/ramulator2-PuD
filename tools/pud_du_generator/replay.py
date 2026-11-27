"""Functional replay of one decode step and its NumPy reference (W §7, §8).

Replay: every host WR/RD goes through the layout's transfer groups, every
PuD request of every row-set is executed with
``tools.pud_operation_generator.physical_replay.execute_physical`` on each
subarray of its k-set (each bitline is independent), and the host folds the
read-back partial sums in FP32 in ascending column order.

Reference: the same serial MUL/ADD graph on logical tensors with scalar
tables from ``tools.pud_gemv_generator.validation.scalar_operations``.
Both share only the host functions below (fold, scale/softmax, S encoding).
"""
from dataclasses import replace
from functools import lru_cache
import random

import numpy as np

from tools.pud_operation_generator.fp8 import E4M3, E5M2, normal_value
from tools.pud_operation_generator.lowering import LoweredPrimitive, lower_to_physical
from tools.pud_operation_generator.lowering import make_default_physical_layout
from tools.pud_operation_generator.physical_replay import execute_physical
from tools.pud_operation_generator.requirements import BUILDERS

from .layout import D_HEAD
from .operations import OPCODES

FP8 = {"fp8-e4m3": E4M3, "fp8-e5m2": E5M2}
_TRACE_TO_PRIMITIVE = {v: k for k, v in OPCODES.items()}


# ---- scalar tables and host number formats ---------------------------------
@lru_cache(None)
def scalar_tables(fmt, variant="l0"):
    """uint8 tables MUL[a, b], ADD[a, b] of the run format's PuD arithmetic.

    "l0" uses the GEMV scalar operations; a corrected FP8 level uses that
    level's scalar reference (``fp8_corrected.corrected_reference_table``).
    """
    if variant != "l0":
        from tools.pud_operation_generator.fp8_corrected import LEVELS, corrected_reference_table
        name = fmt.removeprefix("fp8-")
        return tuple(np.array(corrected_reference_table(name, op, LEVELS[variant]),
                              dtype=np.uint8).reshape(256, 256) for op in ("mul", "add"))
    from tools.pud_gemv_generator.validation import scalar_operations
    add, mul = scalar_operations(f"MIMDRAM-InterMatFirst-{fmt}")
    values = range(256)
    mul_t = np.array([[mul(a, b) for b in values] for a in values], dtype=np.uint8)
    add_t = np.array([[add(a, b) for b in values] for a in values], dtype=np.uint8)
    return mul_t, add_t


@lru_cache(None)
def decode_table(fmt, variant="l0"):
    """Host decode of run-format bytes to float32 (refinement, W §8).

    INT8: two's complement. FP8: exponent field 0 decodes as signed zero (the
    PuD MUL flushes it); E5M2 exponent 31 is inf/NaN; E4M3 S.1111.111 is NaN;
    every other encoding is its normal value. A corrected FP8 level decodes
    OFP8 exactly (subnormals as values for gradual levels, as zero otherwise).
    """
    if variant != "l0":
        from tools.pud_operation_generator.fp8_corrected import LEVELS, exact_decode
        daz = LEVELS[variant].subnormal != "gradual"
        out = []
        for b in range(256):
            value = exact_decode(b, FP8[fmt], daz)
            if value[0] == "nan":
                out.append(np.nan)
            elif value[0] == "inf":
                out.append(-np.inf if value[1] else np.inf)
            else:
                out.append(-float(value[2]) if value[1] else float(value[2]))
        return np.array(out, dtype=np.float32)
    if fmt == "int8":
        return np.array([b - 256 if b > 127 else b for b in range(256)], dtype=np.float32)
    f = FP8[fmt]
    out = []
    for b in range(256):
        sign = -1.0 if b >> f.sign_bit else 1.0
        exponent = (b >> f.fraction_bits) & f.exponent_mask
        fraction = b & f.fraction_mask
        if exponent == 0:
            out.append(sign * 0.0)
        elif f.is_normal(b):
            out.append(float(normal_value(b, f)))
        elif not f.finite_only and fraction == 0:
            out.append(sign * np.inf)
        else:
            out.append(np.nan)
    return np.array(out, dtype=np.float32)


@lru_cache(None)
def _fp8_grid(fmt):
    f = FP8[fmt]
    grid = [(0.0, 0)] + [(float(normal_value(b, f)), b) for b in range(1 << f.sign_bit) if f.is_normal(b)]
    grid.sort()
    return np.array([v for v, _ in grid]), np.array([b for _, b in grid], dtype=np.uint8)


def encode_run_format(values, fmt):
    """Host encoding of non-negative float S into the run format.

    FP8: nearest of {0, positive normals} (ties to the smaller), saturating.
    INT8: per-row scale max/127, round half to even (H/W §8 per-row scale).
    Returns (bytes, per-row float32 scale; 1 for FP8).
    """
    values = np.asarray(values, dtype=np.float32)
    if fmt == "int8":
        peak = values.max(axis=-1, keepdims=True)
        scale = np.where(peak > 0, peak / np.float32(127), np.float32(1)).astype(np.float32)
        q = np.clip(np.rint(values / scale), -128, 127).astype(np.int64)
        return (q & 255).astype(np.uint8), scale[..., 0]
    grid, codes = _fp8_grid(fmt)
    index = np.clip(np.searchsorted(grid, values), 1, len(grid) - 1)
    lower = grid[index - 1]
    upper = grid[index]
    pick = np.where(values - lower <= upper - values, index - 1, index)
    pick = np.where(values >= grid[-1], len(grid) - 1, pick)
    return codes[pick], np.ones(values.shape[:-1], dtype=np.float32)


def host_fold(partial_sums, fmt, variant="l0"):
    """W §8: FP32 accumulation over the last (column-chunk) axis, ascending."""
    dec = decode_table(fmt, variant)[partial_sums]
    acc = np.zeros(dec.shape[:-1], dtype=np.float32)
    for c in range(dec.shape[-1]):
        acc = (acc + dec[..., c]).astype(np.float32)
    return acc


def host_fold_fused(partial_sums, fmt):
    """Fused mode: fold INT32 / binary32 partial sums over the last axis, ascending.

    INT8: exact integer sum of the signed 32-bit partial sums (returned as
    float32 for the host softmax / output). FP8: float32 additions of the
    binary32 partial sums in the order of ``host_fold``.
    """
    partial_sums = np.asarray(partial_sums, dtype=np.uint32)
    if fmt == "int8":
        return partial_sums.view(np.int32).astype(np.int64).sum(axis=-1).astype(np.float32)
    dec = partial_sums.view(np.float32)
    acc = np.zeros(dec.shape[:-1], dtype=np.float32)
    for c in range(dec.shape[-1]):
        acc = (acc + dec[..., c]).astype(np.float32)
    return acc


def fold(layout, partial_sums):
    """Host fold of the layout's partial sums (``host_fold`` or, in fused mode, ``host_fold_fused``)."""
    if layout.dot == "fused":
        return host_fold_fused(partial_sums, layout.fmt)
    return host_fold(partial_sums, layout.fmt, layout.arith_variant)


def host_softmax(scores):
    """Scale by 1/sqrt(128) and softmax over keys, float32; no causal mask."""
    x = (scores * np.float32(1.0 / np.sqrt(D_HEAD))).astype(np.float32)
    x = x - x.max(axis=-1, keepdims=True)
    e = np.exp(x).astype(np.float32)
    return (e / e.sum(axis=-1, keepdims=True)).astype(np.float32)


def random_tensors(layout, seed=0):
    """Per-instance Q[G,128], K[L,128], V[L,128] in the run format.

    FP8 operands are normal finite encodings with small exponents so folded
    sums stay finite; INT8 operands are arbitrary bytes.
    """
    rng = np.random.default_rng(seed)
    shape = lambda *s: (layout.n_inst, *s)
    if layout.fmt == "int8":
        draw = lambda *s: rng.integers(0, 256, size=shape(*s), dtype=np.uint8)
    else:
        f = FP8[layout.fmt]
        bias = f.bias
        def draw(*s):
            exponent = rng.integers(bias - 2, bias + 2, size=shape(*s))
            fraction = rng.integers(0, 1 << f.fraction_bits, size=shape(*s))
            sign = rng.integers(0, 2, size=shape(*s))
            return ((sign << f.sign_bit) | (exponent << f.fraction_bits) | fraction).astype(np.uint8)
    return dict(Q=draw(layout.G, D_HEAD), K=draw(layout.L, D_HEAD), V=draw(layout.L, D_HEAD))


# ---- reference ---------------------------------------------------------------
def _serial(mul_t, add_t, inputs, vectors):
    """acc = MUL(in0, v0); acc = ADD(acc, MUL(in_i, v_i)) over the last axis."""
    acc = mul_t[inputs[..., 0], vectors[..., 0]]
    for i in range(1, inputs.shape[-1]):
        acc = add_t[acc, mul_t[inputs[..., i], vectors[..., i]]]
    return acc


_AMX_TYPE = {"fp8-e4m3": "hf8", "fp8-e5m2": "bf8"}


@lru_cache(None)
def _fused_operand_table(fmt):
    """Exact integer value of every operand byte (object array of Python ints)."""
    if fmt == "int8":
        return np.array([b - 256 if b > 127 else b for b in range(256)], dtype=object)
    from tools.pud_operation_generator.amx_fp8_reference import convert_fp8_to_int64
    return np.array([convert_fp8_to_int64(b, _AMX_TYPE[fmt]) for b in range(256)], dtype=object)


def fused_dot(fmt, inputs, vectors):
    """Fused reference over the last axis: INT8 -> int32 bits; FP8 -> AMX-FP8 binary32 bits (uint32)."""
    table = _fused_operand_table(fmt)
    exact = (table[inputs] * table[vectors]).sum(axis=-1)
    if fmt == "int8":
        return np.array([int(v) & 0xFFFFFFFF for v in exact.ravel()], dtype=np.uint32).reshape(exact.shape)
    from tools.pud_operation_generator.amx_fp8_reference import convert_int128_to_fp32
    t = _AMX_TYPE[fmt]
    return np.array([convert_int128_to_fp32(int(v), t, t) for v in exact.ravel()],
                    dtype=np.uint32).reshape(exact.shape)


def reference_step(layout, tensors):
    """Logical NumPy reference of Score, host softmax, Context (per instance)."""
    if layout.dot == "fused":
        return _reference_step_fused(layout, tensors)
    mul_t, add_t = scalar_tables(layout.fmt, layout.arith_variant)
    L, G, d_s, d_c = layout.L, layout.G, layout.d_s, layout.d_c
    Q, K, V = tensors["Q"], tensors["K"], tensors["V"]
    n = layout.n_inst
    # Score PS[inst, g, key, chunk]
    q = Q.reshape(n, G, 1, D_HEAD // d_s, d_s)
    k = K.reshape(n, 1, L, D_HEAD // d_s, d_s)
    q, k = np.broadcast_arrays(q, k)
    score_ps = _serial(mul_t, add_t, q, k)
    scores = host_fold(score_ps, layout.fmt, layout.arith_variant)
    S, scale = encode_run_format(host_softmax(scores), layout.fmt)
    # Context PS[inst, g, channel, chunk]
    s = S.reshape(n, G, 1, L // d_c, d_c)
    v = V.reshape(n, 1, L // d_c, d_c, D_HEAD).transpose(0, 1, 4, 2, 3)
    s, v = np.broadcast_arrays(s, v)
    context_ps = _serial(mul_t, add_t, s, v)
    context = host_fold(context_ps, layout.fmt, layout.arith_variant) * scale[..., None]
    return dict(score_ps=score_ps, scores=scores, S=S, S_scale=scale,
                context_ps=context_ps, context=context.astype(np.float32))


def _reference_step_fused(layout, tensors):
    """Fused-mode reference: one exact dot product per (output, chunk), then the fused host fold."""
    L, G, d_s, d_c = layout.L, layout.G, layout.d_s, layout.d_c
    Q, K, V = tensors["Q"], tensors["K"], tensors["V"]
    n = layout.n_inst
    q = Q.reshape(n, G, 1, D_HEAD // d_s, d_s)
    k = K.reshape(n, 1, L, D_HEAD // d_s, d_s)
    q, k = np.broadcast_arrays(q, k)
    score_ps = fused_dot(layout.fmt, q, k)
    scores = fold(layout, score_ps)
    S, scale = encode_run_format(host_softmax(scores), layout.fmt)
    s = S.reshape(n, G, 1, L // d_c, d_c)
    v = V.reshape(n, 1, L // d_c, d_c, D_HEAD).transpose(0, 1, 4, 2, 3)
    s, v = np.broadcast_arrays(s, v)
    context_ps = fused_dot(layout.fmt, s, v)
    context = fold(layout, context_ps) * scale[..., None]
    return dict(score_ps=score_ps, scores=scores, S=S, S_scale=scale,
                context_ps=context_ps, context=context.astype(np.float32))


# ---- physical replay ---------------------------------------------------------
class PhysicalMemory:
    """Local rows of every (flat Bank, subarray) of the layout's row-sets."""

    def __init__(self, layout, seed=0):
        self.layout = layout
        g = layout.geometry
        self.lanes = g["row_bits"]
        self.mask = (1 << self.lanes) - 1
        poison = random.Random(seed)
        one = layout.arith["one"]
        self.rows = {}
        kinds = ("score", "context") if layout.split else ("score",)
        for rs in layout.row_sets:
            for sub in (s for kind in kinds for s in range(rs.s0 + layout.kind_offset(kind),
                                                            rs.s0 + layout.kind_offset(kind) + rs.k)):
                rows = {r: poison.getrandbits(self.lanes) for r in range(layout.rows_used)}
                for name, row in layout.constant_rows.items():
                    rows[row] = self.mask if name == one else 0
                self.rows[rs.flat_bank, sub] = rows

    def _segments(self, betas, kind):
        """Split global bitlines into (flat Bank, subarray of ``kind``) -> (positions, rho)."""
        g, lay = self.layout.geometry, self.layout
        r, local = np.divmod(betas, lay.k * g["row_bits"])
        sub, rho = np.divmod(local, g["row_bits"])
        out = {}
        for key in sorted(set(zip(r.tolist(), sub.tolist()))):
            sel = np.nonzero((r == key[0]) & (sub == key[1]))[0]
            rs = lay.row_sets[key[0]]
            out[rs.flat_bank, rs.s0 + lay.kind_offset(kind) + key[1]] = (sel, rho[sel])
        return out

    def _word(self, rho, bits):
        plane = np.zeros(self.lanes, dtype=np.uint8)
        plane[rho] = bits
        return int.from_bytes(np.packbits(plane, bitorder="little").tobytes(), "little")

    def write(self, first_row, betas, values, kind="score", bits=None):
        """Write ``values`` (one per beta) into one slot (``bits`` rows, default the layout's 8) of ``kind``'s subarrays."""
        bits = self.layout.bits if bits is None else bits
        values = np.asarray(values, dtype=np.uint8 if bits <= 8 else np.uint64)
        for key, (sel, rho) in self._segments(betas, kind).items():
            rows = self.rows[key]
            region = self._word(rho, 1)
            for bit in range(bits):
                word = self._word(rho, (values[sel] >> bit) & 1)
                rows[first_row + bit] = (rows[first_row + bit] & ~region) | word

    def read(self, first_row, betas, kind="score", bits=None):
        """Read one slot of ``bits`` rows (default the layout's 8): uint8 words, or uint32 above 8 bits."""
        bits = self.layout.bits if bits is None else bits
        dtype = np.uint8 if bits <= 8 else np.uint32
        out = np.zeros(len(betas), dtype=dtype)
        for key, (sel, rho) in self._segments(betas, kind).items():
            rows = self.rows[key]
            for bit in range(bits):
                plane = np.unpackbits(np.frombuffer(
                    rows[first_row + bit].to_bytes(self.lanes // 8, "little"), dtype=np.uint8),
                    bitorder="little")
                if dtype is np.uint8:
                    out[sel] |= (plane[rho] << bit).astype(np.uint8)
                else:
                    out[sel] |= plane[rho].astype(np.uint32) << np.uint32(bit)
        return out


@lru_cache(None)
def _template(rows_per_subarray):
    program = BUILDERS["int8-add"]()
    return replace(lower_to_physical(program, make_default_physical_layout(program)),
                   designated_inputs=(), designated_constants=(), result_bindings=(),
                   local_row_count=rows_per_subarray)


def execute_pud_phase(memory, layout, program):
    """Execute every row-set's k-set requests, one lowered operation at a time.

    Requests are taken from the serialized row-set stream; each request's Bank
    rows are converted to the same local offset in every subarray of its set.
    """
    rows_per = layout.geometry["rows_per_subarray"]
    template = _template(rows_per)
    depth = len(layout.geometry["bank_levels"])
    offset = layout.kind_offset(program.kind)
    for rs in layout.row_sets:
        s0 = rs.s0 + offset
        requests = program.requests(layout, rs)
        for operation in program.operations:
            primitives = []
            for index in range(operation.first, operation.end):
                opcode, *fields = requests[index]
                context, (first_mat, last_mat, k), bank_rows = (
                    tuple(fields[:depth]), fields[depth:depth + 3], fields[depth + 3:])
                if (context != rs.context or first_mat != 0 or
                        last_mat != layout.geometry["logical_mats"] - 1 or k != rs.k):
                    raise AssertionError("request is not a full-row request of its row-set")
                local = tuple(row - s0 * rows_per for row in bank_rows)
                if any(not 0 <= row < rows_per for row in local):
                    raise AssertionError("request row outside the first subarray of the set")
                primitives.append(LoweredPrimitive(_TRACE_TO_PRIMITIVE.get(opcode, opcode),
                                                   local, (), index, "d/u replay"))
            lowered = replace(template, primitives=tuple(primitives))
            for sub in range(s0, s0 + rs.k):
                key = (rs.flat_bank, sub)
                memory.rows[key] = execute_physical(lowered, memory.rows[key], memory.lanes)


def _protected_rows(layout, kind):
    rows = list(layout.constant_rows.values())
    for region in (f"{kind}_input", f"{kind}_vector"):
        first, count = layout.regions[region]
        rows.extend(range(first, first + layout.bits * count))
    return rows


def _vector_values(layout, operand_region, slot, cols, tensors, instance):
    """Logical value of one resident vector slot at instance columns."""
    if operand_region == "score_vector":
        j, i = divmod(slot, layout.d_s)
        t, c = layout.score_column(cols)
        return tensors["K"][instance, t * layout.u_s + j, c * layout.d_s + i]
    j, i = divmod(slot, layout.d_c)
    t, c = layout.context_column(cols)
    return tensors["V"][instance, c * layout.d_c + i, t * layout.u_c + j]


def replay_step(layout, workload, tensors, seed=0):
    """Physical replay of one decode step; returns the same keys as the reference."""
    memory = PhysicalMemory(layout, seed)
    L, G, n = layout.L, layout.G, layout.n_inst
    cols = np.arange(layout.columns_per_instance)
    # Resident KV history (untimed setup, W §10): tokens 0..L-2.
    for region in ("score_vector", "context_vector"):
        first, count = layout.regions[region]
        for inst in range(n):
            for slot in range(count):
                values = _vector_values(layout, region, slot, cols, tensors, inst)
                if region == "score_vector":
                    t, _ = layout.score_column(cols)
                    keep = t * layout.u_s + slot // layout.d_s != L - 1
                else:
                    _, c = layout.context_column(cols)
                    keep = c * layout.d_c + slot % layout.d_c != L - 1
                memory.write(first + layout.bits * slot,
                             inst * layout.columns_per_instance + cols[keep], values[keep],
                             layout.region_kind(region))
    # wr_kv_append: token L-1 through its transfer groups.
    for operand, region in (("k_append", "score_vector"), ("v_append", "context_vector")):
        for group in layout.transfer_groups(operand):
            local_cols = group.betas - group.instance * layout.columns_per_instance
            for name, slot in group.slots:
                values = _vector_values(layout, name, slot, local_cols, tensors, group.instance)
                memory.write(layout.slot_row(name, slot), group.betas, values, layout.region_kind(name))

    def run_kind(kind, inputs):
        """inputs[inst, g, element] in the run format; returns PS[inst, g, m, chunk]."""
        d, u = (layout.d_s, layout.u_s) if kind == "score" else (layout.d_c, layout.u_c)
        m = L if kind == "score" else D_HEAD
        chunks = D_HEAD // d if kind == "score" else L // d
        split = layout.score_column if kind == "score" else layout.context_column
        ps_bits = layout.region_stride(f"{kind}_ps")
        out = np.zeros((n, G, m, chunks), dtype=np.uint8 if ps_bits <= 8 else np.uint32)
        protected = _protected_rows(layout, kind)
        program = workload.programs[kind]
        for g in range(G):
            for group in layout.transfer_groups(f"{kind}_input"):
                _, c = split(group.betas - group.instance * layout.columns_per_instance)
                for name, i in group.slots:
                    memory.write(layout.slot_row(name, i), group.betas,
                                 inputs[group.instance, g, c * d + i], kind)
            before = {key: [rows[r] for r in protected] for key, rows in memory.rows.items()}
            execute_pud_phase(memory, layout, program)
            if any([rows[r] for r in protected] != before[key] for key, rows in memory.rows.items()):
                raise AssertionError("PuD phase changed protected input/vector/constant rows")
            for group in layout.transfer_groups(f"{kind}_ps"):
                t, c = split(group.betas - group.instance * layout.columns_per_instance)
                for name, j in group.slots:
                    out[group.instance, g, t * u + j, c] = memory.read(layout.slot_row(name, j), group.betas,
                                                                       kind, ps_bits)
        return out

    score_ps = run_kind("score", tensors["Q"])
    scores = fold(layout, score_ps)
    S, scale = encode_run_format(host_softmax(scores), layout.fmt)
    context_ps = run_kind("context", S)
    context = fold(layout, context_ps) * scale[..., None]
    return dict(score_ps=score_ps, scores=scores, S=S, S_scale=scale,
                context_ps=context_ps, context=context.astype(np.float32), memory=memory)
