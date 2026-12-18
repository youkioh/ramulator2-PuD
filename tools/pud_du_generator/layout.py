"""d/u layout allocator: feasibility, local rows, bitlines, row-sets, transfers.

Contract: W §3, §7, §9, §10 and H §2 (transfer sets and burst rule). Pure
placement; arithmetic lowering lives in ``operations``.
"""
from dataclasses import dataclass
from functools import lru_cache
import math

import numpy as np

from tools.pud_operation_generator.requirements import BUILDERS, operation_requirements

D_HEAD = 128
FORMATS = {
    "int8": ("int8-add", "int8-mul"),
    "fp8-e4m3": ("fp8-e4m3-add", "fp8-e4m3-mul"),
    "fp8-e5m2": ("fp8-e5m2-add", "fp8-e5m2-mul"),
}
TRANSFER_GRANULARITIES = ("ideal", "row_burst")
# Order of a WR/RD chain's records: "instance" (H §10 writer: group order, the
# default) or "row" (sorted by Bank row and burst, so each row opens once).
TRANSFER_ORDERS = ("instance", "row")
# Per-slot arithmetic: "mul-add" (default; d MULs and d-1 serial ADDs with P/X scratch, 8-row
# partial sums) or "fused" (opt-in; one fused dot-product operation per slot writing a 32-row
# INT32 / binary32 partial sum, no scratch; tools.pud_operation_generator.majgraph).
DOT_MODES = ("mul-add", "fused")
FUSED_FORMATS = ("int8", "fp8-e4m3", "fp8-e5m2")
FUSED_PS_BITS = 32
# Primitive sequence of the fused dot product: "unoptimized" (majgraph.compile_circuit, default)
# or "baseline" (tools.pud_operation_generator.baseline: prior-work copy reductions). Set before
# the first layout is built; the fused builders are cached.
FUSED_PIPELINE = "unoptimized"
# W §3: pud_subarray_set_max permits these; larger powers of two need the ideal flag.
PAGE_K = (1, 2, 4, 8, 16)
BURST_BYTES = 64


class LayoutError(ValueError):
    """A (shape, format, d/u, k) configuration the d/u family rejects."""


def variant_label(k):
    """W §1 label carried by every result record."""
    if k == 1:
        return "k1-prada"
    if k in PAGE_K:
        return f"k{k}-page-decoder"
    return f"k{k}-ideal"


def _pow2(value):
    return type(value) is int and value > 0 and not value & (value - 1)


# Placement profiles of the d/u path by rows per subarray (W §10a). 1,024 is the frozen DDR4
# profile of the MIMDRAM workloads and the phase-5 e2e results; 512 (128 subarrays/Bank, the
# O10 deck's MAT height) is the r512 profile, identical otherwise.
DU_PROFILES = {1024: "MIMDRAM_DDR4_8Gb_x8_v1", 512: "MIMDRAM_DDR4_8Gb_x8_r512_v1"}


def du_dram_config(rows_per_subarray=1024):
    """DDR4_PuD_Movement 8Gb x8 configuration dict with the profile's row subdivision."""
    from tools.pud_gemv_generator.targets import target_config
    dram = target_config("DDR4")["dram"].to_config()
    if rows_per_subarray != 1024:
        dram["geometry"] = dict(dram.get("geometry", {}), rows_per_subarray=rows_per_subarray)
    return dram


@lru_cache(None)
def du_geometry(rows_per_subarray=1024):
    """DDR4 8Gb x8 one-rank geometry from the C++ placement profile (1,024 or 512 rows/subarray)."""
    if rows_per_subarray not in DU_PROFILES:
        raise LayoutError("rows_per_subarray must be one of " + ", ".join(map(str, DU_PROFILES)))
    if rows_per_subarray == 1024:
        from tools.pud_gemv_generator.generator import placement_profile
        p = placement_profile("DDR4-packed")
    else:
        from ramulator._ramulator import pud_placement_profile
        p = pud_placement_profile(du_dram_config(rows_per_subarray), DU_PROFILES[rows_per_subarray], 1)
    if (p["bank_levels"] != ["Channel", "Rank", "BankGroup", "Bank"] or
            p["bank_sizes"] != [1, 1, 4, 4] or p["chips"] != 8 or p["mats_per_chip"] != 16 or
            p["cells_per_mat_row"] != 512 or p["hffs_per_mat"] != 4 or
            p["rows_per_subarray"] != rows_per_subarray or p["rows_per_bank"] != 65536):
        raise LayoutError("d/u layout requires the one-rank DDR4 8Gb x8 profile")
    logical_mats = p["chips"] * p["mats_per_chip"]
    row_bits = logical_mats * p["cells_per_mat_row"]
    burst_bits = BURST_BYTES * 8
    # W §7 L4: one burst = one Group of H positions in every logical mat
    # (profile burst_to_group and bit_to_slot are identities).
    if burst_bits != logical_mats * p["hffs_per_mat"]:
        raise LayoutError("burst does not cover one Group in every logical mat")
    return dict(
        name=p["name"], bank_levels=tuple(p["bank_levels"]), bank_sizes=tuple(p["bank_sizes"]),
        bank_groups=p["bank_groups"], banks=p["bank_groups"] * p["banks_per_group"],
        rows_per_subarray=p["rows_per_subarray"],
        subarrays_per_bank=p["rows_per_bank"] // p["rows_per_subarray"],
        logical_mats=logical_mats, cells_per_mat_row=p["cells_per_mat_row"],
        hffs_per_mat=p["hffs_per_mat"], row_bits=row_bits, burst_bits=burst_bits,
        bursts_per_row=row_bits // burst_bits,
        group_position_to_column=tuple(p["group_position_to_column"]),
        profile_id=DU_PROFILES[rows_per_subarray],
    )


def arithmetic_builders(fmt, variant="l0", optimized_add=True):
    """(add name, mul name, {name: factory}) of the run format's ADD/MUL.

    ``variant`` "l0" (default) is the existing ``BUILDERS`` arithmetic. Any
    level of ``tools.pud_operation_generator.fp8_corrected.LEVELS`` selects the
    opt-in corrected FP8 ADD/MUL under their registry names (e.g.
    ``fp8-e4m3-add-l3-ftz-opt``); ``optimized_add`` picks the optimized ADD
    datapath and is ignored for "l0".
    """
    if fmt not in FORMATS:
        raise LayoutError("format must be one of " + ", ".join(FORMATS))
    if variant == "l0":
        add, mul = FORMATS[fmt]
        return add, mul, {add: BUILDERS[add], mul: BUILDERS[mul]}
    from tools.pud_operation_generator.fp8_corrected import CORRECTED_FP8_BUILDERS, LEVELS
    if not fmt.startswith("fp8-"):
        raise LayoutError("corrected arithmetic variants exist only for FP8 formats")
    if variant not in LEVELS:
        raise LayoutError("arithmetic variant must be 'l0' or one of " + ", ".join(LEVELS))
    add = f"{fmt}-add-{variant}" + ("-opt" if optimized_add else "")
    mul = f"{fmt}-mul-{variant}"
    return add, mul, {add: CORRECTED_FP8_BUILDERS[add], mul: CORRECTED_FP8_BUILDERS[mul]}


@lru_cache(None)
def arithmetic_requirements(fmt, variant="l0", optimized_add=True):
    """Constants, bits and shared temporary rows of the run format's ADD/MUL."""
    add, mul, builders = arithmetic_builders(fmt, variant, optimized_add)
    requirements = operation_requirements() if variant == "l0" else operation_requirements(builders)
    bits = requirements[mul]["output_rows"]
    if any(requirements[n]["input_rows"] != 2 * bits or requirements[n]["output_rows"] != bits
           for n in (add, mul)):
        raise LayoutError("d/u requires fixed-width two-input ADD/MUL programs")
    programs = {name: builders[name]() for name in (add, mul)}
    constants = tuple(sorted(set().union(*(p.constants for p in programs.values()))))
    temporaries = max(requirements[n]["additional_temporary_rows"] for n in (add, mul))
    one = {p.one for p in programs.values()}
    if len(one) != 1:
        raise LayoutError("ADD/MUL disagree on the constant-one name")
    return dict(add=add, mul=mul, variant=variant,
                optimized_add=bool(optimized_add) if variant != "l0" else False,
                bits=bits, constants=constants, one=one.pop(),
                temporaries=temporaries,
                temporary_rows={n: requirements[n]["additional_temporary_rows"] for n in (add, mul)},
                primitive_count={n: requirements[n]["primitive_count"] for n in (add, mul)})


def fused_program_name(fmt, d):
    """Registry-style name of the fused ``d``-pair dot product of ``fmt``."""
    return f"{fmt}-dot{d}"


@lru_cache(None)
def fused_dot_builder(fmt, d):
    """``Builder`` of the fused dot product: inputs Q{i}_{bit}, K{i}_{bit}; outputs R0..R31."""
    if fmt not in FUSED_FORMATS:
        raise LayoutError("fused dot product exists only for " + ", ".join(FUSED_FORMATS))
    from tools.pud_operation_generator import majgraph
    from tools.pud_operation_generator.fp8 import E4M3, E5M2
    if fmt == "int8":
        describe = majgraph.int8_dot_product(d)
    else:
        describe = majgraph.fp8_dot_product({"fp8-e4m3": E4M3, "fp8-e5m2": E5M2}[fmt], d)
    if FUSED_PIPELINE == "baseline":
        from tools.pud_operation_generator import baseline
        blocks = []
        if fmt != "int8":       # MAJ-node reduction per step of the floating-point operation
            describe = majgraph.fp8_dot_product({"fp8-e4m3": E4M3, "fp8-e5m2": E5M2}[fmt], d,
                                                lambda graph, step: blocks.append(len(graph.nodes)))
        builder, _ = baseline.compile_baseline(describe, blocks=blocks)
    else:
        builder, _ = majgraph.compile_circuit(describe)
    expected = {f"{op}{i}_{bit}" for op in "QK" for i in range(d) for bit in range(8)}
    if set(builder.inputs) != expected or len(builder.outputs["R"]) != FUSED_PS_BITS:
        raise LayoutError("fused dot product does not have the Q/K inputs and 32 result rows")
    return builder


@lru_cache(None)
def fused_dot_requirements(fmt, d):
    """Constants, temporary rows and primitive count of one fused ``d``-pair dot product."""
    from tools.pud_operation_generator.lowering import lower_to_physical, make_default_physical_layout
    builder = fused_dot_builder(fmt, d)
    rows = len(builder.inputs) + len(builder.constants) + FUSED_PS_BITS + 4096
    lowered = lower_to_physical(builder, make_default_physical_layout(builder, rows))
    return dict(name=fused_program_name(fmt, d), constants=tuple(sorted(builder.constants)),
                one=builder.one, temporaries=lowered.additional_temporary_rows,
                primitive_count=len(lowered.primitives))


def fused_arithmetic(fmt, d_values):
    """``arith`` record of the fused mode: the kinds' dot products share constants and temporaries."""
    reqs = [fused_dot_requirements(fmt, d) for d in sorted(set(d_values))]
    return dict(dot="fused", variant="l0", optimized_add=False, bits=8, ps_bits=FUSED_PS_BITS,
                constants=tuple(sorted(set().union(*(r["constants"] for r in reqs)))),
                one=reqs[0]["one"], temporaries=max(r["temporaries"] for r in reqs),
                temporary_rows={r["name"]: r["temporaries"] for r in reqs},
                primitive_count={r["name"]: r["primitive_count"] for r in reqs})


@dataclass(frozen=True)
class RowSet:
    """W §7 execution unit: one Bank and one aligned k-subarray set."""
    index: int
    flat_bank: int
    context: tuple
    set_index: int
    s0: int
    k: int
    beta_begin: int   # first global bitline of the row-set's capacity
    used_columns: int  # bitlines of this row-set holding instance columns


@dataclass(frozen=True)
class TransferRecord:
    """One serializable WR/RD record: bursts first_burst..first_burst+count-1."""
    row_set: int
    flat_bank: int
    context: tuple
    bank_row: int
    first_burst: int
    count: int


@dataclass(frozen=True, eq=False)
class TransferGroup:
    """H §2: one operand of one instance in one transfer phase.

    Cells are ``slots`` x ``betas`` (every bit row of each slot at each global
    bitline). ``bursts`` is the charged count; ``records`` place exactly that
    many bursts on the touched rows in ascending (row-set, Bank row, burst)
    order.
    """
    operand: str
    direction: str
    instance: int
    slots: tuple
    local_rows: tuple
    betas: np.ndarray
    useful_bytes: int
    touched_bursts: int
    bursts: int
    records: tuple


class DuLayout:
    """One (format, L, G, n_inst, d/u, k) placement of Score and Context."""

    def __init__(self, fmt, *, L, G, n_inst, d_s, u_s, d_c=None, u_c=None, k=1,
                 ideal_salp=False, transfer_granularity="ideal", arith_variant="l0",
                 optimized_add=True, transfer_order="instance", rows_per_subarray=1024, split=False,
                 dot="mul-add"):
        g = self.geometry = du_geometry(rows_per_subarray)
        # W §10a: split = Score (K) and Context (V) in two adjacent aligned k-sets of one Bank.
        self.split = bool(split)
        if dot not in DOT_MODES:
            raise LayoutError("dot must be 'mul-add' or 'fused'")
        self.dot = dot
        if dot == "fused":
            if fmt not in FUSED_FORMATS:
                raise LayoutError("fused dot product: format must be one of " + ", ".join(FUSED_FORMATS))
            if arith_variant != "l0":
                raise LayoutError("fused dot product has no corrected-FP8 arithmetic variant "
                                  "(arith_variant / optimized_add); use 'l0'")
        else:
            self.arith = arithmetic_requirements(fmt, arith_variant,
                                                 bool(optimized_add) if arith_variant != "l0" else True)
        self.fmt = fmt
        self.arith_variant = arith_variant
        for name, value in (("L", L), ("G", G), ("n_inst", n_inst)):
            if type(value) is not int or value <= 0:
                raise LayoutError(f"{name} must be a positive integer")
        d_c = d_s if d_c is None else d_c
        u_c = u_s if u_c is None else u_c
        for name, value in (("d_s", d_s), ("u_s", u_s), ("d_c", d_c), ("u_c", u_c)):
            if not _pow2(value):
                raise LayoutError(f"{name} must be a power of two")
        if D_HEAD % d_s or L % u_s:
            raise LayoutError("Score requires d_s | 128 and u_s | L")
        if L % d_c or D_HEAD % u_c:
            raise LayoutError("Context requires d_c | L and u_c | 128 (no tail handling)")
        if d_s * u_s != d_c * u_c:
            raise LayoutError("Score and Context must share columns: d_s*u_s == d_c*u_c")
        self.L, self.G, self.n_inst = L, G, n_inst
        self.d_s, self.u_s, self.d_c, self.u_c = d_s, u_s, d_c, u_c
        self.score_tile_width = D_HEAD // d_s
        self.context_tile_width = L // d_c
        # Refinement: a Context tile must not straddle a subarray (W §7 Packing).
        if g["row_bits"] % self.context_tile_width:
            raise LayoutError("L/d_c must divide the subarray row width")
        if not _pow2(k):
            raise LayoutError("k must be a power of two")
        if k not in PAGE_K and not (ideal_salp and k <= g["subarrays_per_bank"]):
            raise LayoutError("k above 16 requires the ideal flag and k <= subarrays per Bank")
        self.k, self.ideal_salp = k, ideal_salp
        self.variant = variant_label(k)
        if transfer_granularity not in TRANSFER_GRANULARITIES:
            raise LayoutError("transfer_granularity must be 'ideal' or 'row_burst'")
        self.transfer_granularity = transfer_granularity
        if transfer_order not in TRANSFER_ORDERS:
            raise LayoutError("transfer_order must be 'instance' or 'row'")
        self.transfer_order = transfer_order

        # W §7 row budget and fixed local-row order.
        if dot == "fused":
            self.arith = fused_arithmetic(fmt, (d_s, d_c))
        bits = self.bits = self.arith["bits"]
        # Rows per partial-sum slot (fused: 32; mul-add: the element width).
        self.ps_bits = self.arith.get("ps_bits", bits)
        scratch = () if dot == "fused" else (("P", 1), ("X", 1))
        C, T = len(self.arith["constants"]), self.arith["temporaries"]
        self.constant_rows = {name: i for i, name in enumerate(self.arith["constants"])}
        self.temporary_rows = tuple(range(C, C + T))
        self.regions = {}
        per_kind = dict(score=(("score_input", d_s), ("score_vector", d_s * u_s), ("score_ps", u_s)),
                        context=(("context_input", d_c), ("context_vector", d_c * u_c), ("context_ps", u_c)))
        if not self.split:
            regions = per_kind["score"] + per_kind["context"] + scratch
            row = C + T
            for name, count in regions:
                self.regions[name] = (row, count)
                row += self.region_stride(name) * count
            self.kind_rows = None
        else:
            # Each kind's subarray: constants, temporaries, {input, vector, PS}, P, X.
            regions, self.kind_rows = (), {}
            for kind, own in per_kind.items():
                row = C + T
                own_scratch = tuple((f"{kind}_{name}", count) for name, count in scratch)
                for name, count in own + own_scratch:
                    self.regions[name] = (row, count)
                    row += self.region_stride(name) * count
                regions += own + own_scratch
                self.kind_rows[kind] = row
            row = max(self.kind_rows.values())
        self.rows_used = row
        slots = sum(count for _, count in regions)
        self.row_budget = dict(constants=C, temporaries=T, slots=slots, bits=bits,
                               rows=row, rows_per_subarray=g["rows_per_subarray"])
        if self.split:
            self.row_budget["kind_rows"] = dict(self.kind_rows)
        if dot == "fused":
            self.row_budget.update(dot="fused", partial_sum_bits=self.ps_bits)
        if row > g["rows_per_subarray"]:
            raise LayoutError(f"row budget {row} exceeds {g['rows_per_subarray']} rows per subarray")

        # W §7 columns, packing and Bank-first row-set assignment.
        self.columns_per_instance = D_HEAD * L // (d_s * u_s)
        self.total_columns = n_inst * self.columns_per_instance
        capacity = k * g["row_bits"]
        count = -(-self.total_columns // capacity)
        banks = g["banks"]
        span = k * (2 if self.split else 1)  # subarrays of one row-set (both kinds when split)
        if ((count - 1) // banks + 1) * span > g["subarrays_per_bank"]:
            raise LayoutError("row-sets exceed the subarray sets of 16 Banks")
        self.row_sets = tuple(
            RowSet(r, r % banks, self.bank_context(r % banks), r // banks, (r // banks) * span, k,
                   r * capacity, min(capacity, self.total_columns - r * capacity))
            for r in range(count))
        self._groups = {}

    # ---- placement queries -------------------------------------------------
    def bank_context(self, flat_bank):
        """Refinement: flat Bank f -> (Channel 0, Rank 0, BankGroup f%4, Bank f//4)."""
        groups = self.geometry["bank_groups"]
        return (0, 0, flat_bank % groups, flat_bank // groups)

    OPERAND_KIND = {"k_append": "score", "v_append": "context", "score_input": "score", "score_ps": "score",
                    "context_input": "context", "context_ps": "context"}

    def kind_offset(self, kind):
        """Subarray offset of ``kind``'s k-set from the row-set's ``s0`` (``k`` for split Context)."""
        if kind not in ("score", "context"):
            raise KeyError(kind)
        return self.k if self.split and kind == "context" else 0

    @staticmethod
    def region_kind(region):
        return "context" if region.startswith("context") else "score"

    def scratch_row(self, kind, name):
        """Local row of scratch slot ``name`` ("P" or "X") used by ``kind``'s program."""
        return self.slot_row(f"{kind}_{name}" if self.split else name)

    def region_stride(self, region):
        """Rows per slot of ``region``: ``ps_bits`` for partial sums, ``bits`` otherwise."""
        return self.ps_bits if region.endswith("_ps") else self.bits

    def slot_row(self, region, index=0):
        first, count = self.regions[region]
        if not 0 <= index < count:
            raise IndexError(f"{region} slot {index} outside [0, {count})")
        return first + self.region_stride(region) * index

    def bitline(self, beta, kind="score"):
        """W §7 L4: global bitline -> row-set, subarray (of ``kind``), rho, burst, mat, column."""
        g = self.geometry
        if not 0 <= beta < self.total_columns:
            raise IndexError("bitline outside the instance columns")
        r, local = divmod(beta, self.k * g["row_bits"])
        sub, rho = divmod(local, g["row_bits"])
        burst, within = divmod(rho, g["burst_bits"])
        mat, h = divmod(within, g["hffs_per_mat"])
        column = g["group_position_to_column"][burst * g["hffs_per_mat"] + h]
        return dict(row_set=r, flat_bank=self.row_sets[r].flat_bank,
                    subarray=self.row_sets[r].s0 + self.kind_offset(kind) + sub, rho=rho, burst=burst,
                    logical_mat=mat, column=column)

    def score_column(self, cols):
        """Instance column -> (Score tile, chunk); keys t*u_s+j, dims c*d_s+i."""
        return np.divmod(cols, self.score_tile_width)

    def context_column(self, cols):
        """Instance column -> (Context tile, chunk); channels t*u_c+j, tokens c*d_c+i."""
        return np.divmod(cols, self.context_tile_width)

    # ---- transfer sets (H §2) ---------------------------------------------
    def transfer_groups(self, operand):
        """Per-instance groups of one operand; identical for every query."""
        if operand not in self._groups:
            self._groups[operand] = tuple(self._make_group(operand, i) for i in range(self.n_inst))
        return self._groups[operand]

    OPERANDS = {"k_append": "WR", "v_append": "WR", "score_input": "WR", "score_ps": "RD",
                "context_input": "WR", "context_ps": "RD"}

    def _operand_cells(self, operand):
        d_s, u_s, d_c, u_c, L = self.d_s, self.u_s, self.d_c, self.u_c, self.L
        n = self.columns_per_instance
        if operand == "k_append":
            t, j = divmod(L - 1, u_s)
            return ([("score_vector", j * d_s + i) for i in range(d_s)],
                    t * self.score_tile_width + np.arange(self.score_tile_width))
        if operand == "v_append":
            c, i = divmod(L - 1, d_c)
            return ([("context_vector", j * d_c + i) for j in range(u_c)],
                    np.arange(D_HEAD // u_c) * self.context_tile_width + c)
        if operand in ("score_input", "context_input"):
            count = d_s if operand == "score_input" else d_c
            return [(operand, i) for i in range(count)], np.arange(n)
        if operand in ("score_ps", "context_ps"):
            count = u_s if operand == "score_ps" else u_c
            return [(operand, j) for j in range(count)], np.arange(n)
        raise KeyError(operand)

    def _make_group(self, operand, instance):
        g = self.geometry
        slots, cols = self._operand_cells(operand)
        betas = (instance * self.columns_per_instance + cols).astype(np.int64)
        width = self.region_stride(slots[0][0])
        local_rows = tuple(self.slot_row(*slot) + bit for slot in slots for bit in range(width))
        useful = len(slots) * len(cols) * width // 8
        bursts_per_set = self.k * g["bursts_per_row"]
        touched = []
        for global_burst in np.unique(betas // g["burst_bits"]).tolist():
            r, rem = divmod(global_burst, bursts_per_set)
            sub, burst = divmod(rem, g["bursts_per_row"])
            base = (self.row_sets[r].s0 + self.kind_offset(self.OPERAND_KIND[operand]) + sub) * g["rows_per_subarray"]
            touched.extend((r, base + row, burst) for row in local_rows)
        touched.sort()
        charged = -(-useful // BURST_BYTES) if self.transfer_granularity == "ideal" else len(touched)
        records = []
        for r, bank_row, burst in touched[:charged]:
            last = records[-1] if records else None
            if last and last[0] == r and last[1] == bank_row and last[2] + last[3] == burst:
                last[3] += 1
            else:
                records.append([r, bank_row, burst, 1])
        records = tuple(TransferRecord(r, self.row_sets[r].flat_bank, self.row_sets[r].context,
                                       row, first, count) for r, row, first, count in records)
        return TransferGroup(operand, self.OPERANDS[operand], instance, tuple(slots), local_rows,
                             betas, useful, len(touched), charged, records)

    # ---- reporting ---------------------------------------------------------
    def k_single_step(self):
        """Smallest power-of-two k for which every Bank runs at most one row-set."""
        g = self.geometry
        k = 1
        while k <= g["subarrays_per_bank"]:
            if -(-self.total_columns // (k * g["row_bits"])) <= g["banks"] and \
                    k * (2 if self.split else 1) <= g["subarrays_per_bank"]:
                return k
            k *= 2
        return None

    def transfer_bytes(self):
        """H §2 per-step bytes (all instances), from the transfer groups."""
        per = {op: sum(gr.useful_bytes for gr in self.transfer_groups(op)) for op in self.OPERANDS}
        bursts = {op: sum(gr.bursts for gr in self.transfer_groups(op)) for op in self.OPERANDS}
        G = self.G
        return {
            "kv_append_wr": per["k_append"] + per["v_append"],
            "score_input_wr": G * per["score_input"], "score_ps_rd": G * per["score_ps"],
            "context_input_wr": G * per["context_input"], "context_ps_rd": G * per["context_ps"],
            "per_query": per, "bursts_per_query": bursts,
        }

    def host_adds(self):
        """FP32 host-accumulation adds per step (all instances), W §8."""
        score = self.G * self.L * (D_HEAD // self.d_s - 1)
        context = self.G * D_HEAD * (self.L // self.d_c - 1)
        return {"score": score * self.n_inst, "context": context * self.n_inst,
                "total": (score + context) * self.n_inst}

    def summary(self):
        g = self.geometry
        banks = g["banks"]
        per_bank = {}
        for rs in self.row_sets:
            per_bank[rs.flat_bank] = per_bank.get(rs.flat_bank, 0) + 1
        return {
            "format": self.fmt,
            "arithmetic": ({"variant": self.arith_variant, "optimized_add": self.arith["optimized_add"],
                            "add": self.arith["add"], "mul": self.arith["mul"]} if self.dot == "mul-add" else
                           {"variant": self.arith_variant, "optimized_add": False, "dot": "fused",
                            "programs": {kind: fused_program_name(self.fmt, d)
                                         for kind, d in (("score", self.d_s), ("context", self.d_c))}}),
            **({"dot": self.dot} if self.dot != "mul-add" else {}),
            "L": self.L, "G": self.G, "n_inst": self.n_inst,
            "d_s": self.d_s, "u_s": self.u_s, "d_c": self.d_c, "u_c": self.u_c,
            "k": self.k, "ideal_salp": self.ideal_salp, "variant": self.variant,
            "transfer_granularity": self.transfer_granularity,
            "transfer_order": self.transfer_order,
            "placement_profile": g["name"], "row_budget": dict(self.row_budget),
            **({} if g["rows_per_subarray"] == 1024 and not self.split else
               {"rows_per_subarray": g["rows_per_subarray"], "split": self.split}),
            "columns_per_instance": self.columns_per_instance, "total_columns": self.total_columns,
            "min_subarrays": -(-self.total_columns // g["row_bits"]) * (2 if self.split else 1),
            "k_single_step": self.k_single_step(),
            "row_set_count": len(self.row_sets), "banks_used": min(len(self.row_sets), banks),
            "sequential_row_sets_per_bank": max(per_bank.values()),
            "row_sets": [dict(index=rs.index, flat_bank=rs.flat_bank, context=list(rs.context),
                              s0=rs.s0, k=rs.k, used_columns=rs.used_columns)
                         for rs in self.row_sets],
            "transfer_bytes": {key: value for key, value in self.transfer_bytes().items()
                               if not isinstance(value, dict)},
            "host_adds": self.host_adds(),
        }
