"""Full-row Score/Context operation streams (W §7 accumulation and lowering).

One local-row stream per kind is shared by every row-set and query: all
row-sets use the same local rows (W §7 local-row order) and each query
overwrites the same input slots. Requests of a row-set are that stream with
the row-set's Bank context, full mat range, ``k``, and Bank rows of ``s0``.
"""
from collections import Counter
from dataclasses import dataclass

from tools.pud_operation_generator import PhysicalRowLayout, lower_to_physical
from tools.pud_operation_generator.requirements import BUILDERS

OPCODES = {"TRA": "MAJ3", "5RA": "MAJ5"}
KINDS = ("score", "context")

# Keyed like tools/pud_gemv_generator/generator.py arithmetic(): programs are
# fixed per name, so the lowering depends only on the explicit layout.
_LOWERING_CACHE = {}
_PROGRAMS = {}


def _program(name):
    """Program by registry name: existing BUILDERS or an opt-in corrected FP8 variant."""
    if name not in _PROGRAMS:
        if name in BUILDERS:
            _PROGRAMS[name] = BUILDERS[name]()
        else:
            from tools.pud_operation_generator.fp8_corrected import CORRECTED_FP8_BUILDERS
            _PROGRAMS[name] = CORRECTED_FP8_BUILDERS[name]()
    return _PROGRAMS[name]


def lowered_primitives(name, a, b, dst, constants, temporaries, rows_per_subarray, bits):
    """Lowered (trace opcode, local rows) list of one MUL/ADD; cached by layout."""
    program = _program(name)
    layout = PhysicalRowLayout(
        rows_per_subarray,
        dict(zip(program.inputs, (*range(a, a + bits), *range(b, b + bits)))),
        {key: constants[key] for key in program.constants},
        dict(zip(program.outputs["R"], range(dst, dst + bits))),
        temporary_rows=temporaries,
    )
    key = (name, layout.local_row_count,
           tuple(sorted(layout.inputs.items())),
           tuple(sorted(layout.constants.items())),
           tuple(sorted(layout.outputs.items())),
           tuple(sorted(layout.work.items())), layout.temporary_rows)
    if key not in _LOWERING_CACHE:
        lowered = lower_to_physical(program, layout)
        if lowered.additional_temporary_rows != len(temporaries):
            raise AssertionError("lowering temporary rows differ from requirements")
        _LOWERING_CACHE[key] = tuple(
            (OPCODES.get(p.opcode, p.opcode), p.physical_rows) for p in lowered.primitives)
    return _LOWERING_CACHE[key]


@dataclass(frozen=True)
class Operation:
    """One lowered MUL or ADD of the stream: requests [first, end)."""
    op: str          # "MUL" or "ADD"
    program: str     # BUILDERS name
    slot: int        # tile slot j (partial-sum slot)
    step: int        # chunk position i
    a: int           # first local row of input A
    b: int           # first local row of input B
    dst: int         # first local row of the result
    first: int
    end: int


@dataclass(frozen=True)
class PuDProgram:
    kind: str
    operations: tuple
    primitives: tuple  # ((trace opcode, local rows), ...)

    def counts(self):
        return dict(Counter(op for op, _ in self.primitives))

    def operation_counts(self):
        return dict(Counter(o.op for o in self.operations))

    def requests(self, layout, row_set):
        """Full-row k-set requests of one row-set, as v3 trace tuples."""
        base = (row_set.s0 + layout.kind_offset(self.kind)) * layout.geometry["rows_per_subarray"]
        head = (*row_set.context, 0, layout.geometry["logical_mats"] - 1, row_set.k)
        return [(opcode, *head, *(base + r for r in rows)) for opcode, rows in self.primitives]


def build_program(layout, kind):
    """W §7: per tile slot j, d MULs and d-1 serial ADDs into PS[j]."""
    if kind not in KINDS:
        raise ValueError("kind must be 'score' or 'context'")
    d, u = (layout.d_s, layout.u_s) if kind == "score" else (layout.d_c, layout.u_c)
    arith, bits = layout.arith, layout.bits
    rows = layout.geometry["rows_per_subarray"]
    temporaries = layout.temporary_rows
    P, X = layout.scratch_row(kind, "P"), layout.scratch_row(kind, "X")
    operations, primitives = [], []

    def emit(op, slot, step, a, b, dst):
        name = arith["mul"] if op == "MUL" else arith["add"]
        lowered = lowered_primitives(name, a, b, dst, layout.constant_rows,
                                     temporaries[:arith["temporary_rows"][name]], rows, bits)
        first = len(primitives)
        primitives.extend(lowered)
        operations.append(Operation(op, name, slot, step, a, b, dst, first, len(primitives)))

    for j in range(u):
        ps = layout.slot_row(f"{kind}_ps", j)
        # acc_i is PS[j] when (d-1-i) is even, else X, so acc_{d-1} = PS[j].
        acc = [ps if (d - 1 - i) % 2 == 0 else X for i in range(d)]
        inp = lambda i: layout.slot_row(f"{kind}_input", i)
        vec = lambda i: layout.slot_row(f"{kind}_vector", j * d + i)
        emit("MUL", j, 0, inp(0), vec(0), acc[0])
        for i in range(1, d):
            emit("MUL", j, i, inp(i), vec(i), P)
            emit("ADD", j, i, acc[i - 1], P, acc[i])
    return PuDProgram(kind, tuple(operations), tuple(primitives))
