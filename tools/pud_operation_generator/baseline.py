"""Baseline primitive sequence of an operation: prior-work reductions only.

``majgraph.compile_circuit`` and every existing profile are unchanged.
``compile_baseline`` runs (see docs/pud/references/pud-fused-dot-baseline-generation.md):

1. gate circuit -> MAJ3/NOT graph (``majgraph.Graph``; SIMDRAM Step 1, part 1);
2. MAJ-node reduction (``mig_opt``; SIMDRAM Step 1, part 2 = Algorithm 1 of
   Amaru et al.), on each step of the operation separately when ``blocks`` is
   given, else on the whole graph;
3. MAJ5 substitution (``majgraph.rewrite``): an XOR over the inputs of a MAJ3
   becomes PRADA's full-adder sum ``MAJ5(x, y, z, !m, !m)``; left out with
   ``maj5=False`` (3-input majority only);
4. primitive sequence in node order, every operand copied (``majgraph.emit``;
   a full adder as PRADA's RowCopy, TRA, NOT-and-copy, 5RA);
5. ``reduce_copies``: the RowCopy reductions of SIMDRAM Step 2, moved from
   SIMDRAM's six compute rows to logical rows.

``reduce_copies`` works on the primitive trace of ``majgraph.emit`` (every
operand copied to a fresh row) and applies three rewrites:

- *in-place use* (SIMDRAM Algorithm 1, case 2, with a last-use condition): a
  RowCopy whose source is a temporary row that is never referenced again is
  removed, and its destination becomes the source row itself;
- *result rows* (SIMDRAM Algorithm 1, case 2; coalescing case 2): a TRA / 5RA
  leaves its result in all three / five activated rows. A later RowCopy of that
  result takes one of the otherwise dead result rows instead of a new copy;
- *coalescing* (SIMDRAM coalescing case 1): a RowCopy is merged into the nearest
  earlier RowCopy of the same unmodified source (one multi-destination copy).

The first rewrite never lengthens a row's lifetime. The other two keep a row
alive longer, so they are applied only where the number of simultaneously live
rows stays within ``budget``, by default the peak of the trace after the first
rewrite alone: SIMDRAM coalesces inside compute rows that exist anyway and does
not ask for more rows, and the rows a program needs without any coalescing are
the rows that exist anyway here. The pass is greedy in program order (result
rows first, then the nearest earlier copy); it is not an optimal schedule.

Destination counts are not capped unless ``max_destinations`` is given
(accepted timing model: linear cost per destination, no maximum).
"""

from .core import Primitive
from .majgraph import CONST1, Graph, emit, rewrite


class _RangeMax:
    """Range add / range maximum over a fixed-length integer array."""

    def __init__(self, values):
        self.n = max(1, len(values))
        size = 1
        while size < self.n:
            size *= 2
        self.size = size
        self.mx = [0] * (2 * size)
        self.lz = [0] * (2 * size)
        self.mx[size:size + len(values)] = values
        for i in range(size - 1, 0, -1):
            self.mx[i] = max(self.mx[2 * i], self.mx[2 * i + 1])

    def _apply(self, lo, hi, value, node, left, right):
        if lo <= left and right <= hi:
            self.mx[node] += value
            self.lz[node] += value
            return
        mid = (left + right) // 2
        if lo <= mid:
            self._apply(lo, hi, value, 2 * node, left, mid)
        if hi > mid:
            self._apply(lo, hi, value, 2 * node + 1, mid + 1, right)
        self.mx[node] = max(self.mx[2 * node], self.mx[2 * node + 1]) + self.lz[node]

    def _query(self, lo, hi, node, left, right):
        if lo <= left and right <= hi:
            return self.mx[node]
        mid = (left + right) // 2
        best = -1
        if lo <= mid:
            best = self._query(lo, hi, 2 * node, left, mid)
        if hi > mid:
            best = max(best, self._query(lo, hi, 2 * node + 1, mid + 1, right))
        return best + self.lz[node]

    def add(self, lo, hi, value):
        if lo <= hi:
            self._apply(lo, hi, value, 1, 0, self.size - 1)

    def maximum(self, lo, hi):
        return self._query(lo, hi, 1, 0, self.size - 1) if lo <= hi else 0


def _use_in_place(trace, fixed):
    """Remove a RowCopy of a temporary at its last reference; the destination takes the source row."""
    last = {}
    for index, primitive in enumerate(trace):
        for row in primitive.rows:
            last[row] = index
    rename, out, removed = {}, [], 0
    for index, primitive in enumerate(trace):
        rows = tuple(rename.get(row, row) for row in primitive.rows)
        source = primitive.rows[0]
        if primitive.op == "RowCopy" and source not in fixed and last[source] == index:
            for position in range(1, len(rows)):
                if primitive.rows[position] not in fixed:
                    rename[primitive.rows[position]] = rows[0]
                    rows = rows[:position] + rows[position + 1:]
                    removed += 1
                    break
            if len(rows) == 1:
                continue
        out.append(Primitive(primitive.op, rows, primitive.stage))
    return out, removed


def live_profile(trace, fixed):
    """Per primitive index: rows (other than ``fixed``) created at or before it and referenced at or after it."""
    first, last = {}, {}
    for index, primitive in enumerate(trace):
        for row in primitive.rows:
            if row not in fixed:
                first.setdefault(row, index)
                last[row] = index
    delta = [0] * (len(trace) + 1)
    for row, start in first.items():
        delta[start] += 1
        delta[last[row] + 1] -= 1
    profile, live = [], 0
    for index in range(len(trace)):
        live += delta[index]
        profile.append(live)
    return profile, first, last


def _coalesce(trace, fixed, outputs, budget, max_destinations):
    """Result-row reuse and copy coalescing within ``budget`` live rows. Returns (trace, counts)."""
    profile, _, last = live_profile(trace, fixed)
    limit = max(profile, default=0) if budget is None else budget
    tree = _RangeMax(profile)
    rows_at = [list(primitive.rows) for primitive in trace]
    deleted = [False] * len(trace)
    rename = {}
    version = {}          # row -> index of its last in-place write (or creation)
    spare = {}            # (row, version) -> [activation index, [dead result rows]]
    last_copy = {}        # (row, version) -> index of the nearest earlier surviving RowCopy
    counts = dict(result_rows=0, coalesced_copies=0, coalesced_destinations=0)

    for index, primitive in enumerate(trace):
        rows = [rename.get(row, row) for row in rows_at[index]]
        rows_at[index] = rows
        op = primitive.op
        if op in ("TRA", "5RA"):
            dead = [row for row in rows if last[row] == index]
            holders = [index, dead]
            for row in rows:
                version[row] = index
                if last[row] != index:
                    spare[row, index] = holders
            continue
        if op == "NOT":
            version[rows[0]] = index
            continue
        if op == "NOT_COPY":
            for row in rows:
                version[row] = index
            continue
        source = rows[0]
        key = (source, version.get(source, -1))
        destinations = rows[1:]
        if primitive.stage == "output" or any(row in outputs for row in destinations):
            for row in destinations:
                version[row] = index
            continue
        kept = []
        holders = spare.get(key)
        for row in destinations:
            if holders and holders[1]:
                start = holders[0]
                if tree.maximum(start + 1, index - 1) + 1 <= limit:
                    tree.add(start + 1, index - 1, 1)
                    holder = holders[1].pop()
                    rename[row] = holder
                    last[holder] = last[row]
                    version[holder] = start
                    counts["result_rows"] += 1
                    continue
            kept.append(row)
        earlier = last_copy.get(key)
        if kept and earlier is not None and (
                max_destinations is None or len(rows_at[earlier]) - 1 + len(kept) <= max_destinations):
            if tree.maximum(earlier, index - 1) + len(kept) <= limit:
                tree.add(earlier, index - 1, len(kept))
                rows_at[earlier].extend(kept)
                for row in kept:
                    version[row] = index
                counts["coalesced_copies"] += 1
                counts["coalesced_destinations"] += len(kept)
                deleted[index] = True
                continue
        if not kept:
            deleted[index] = True
            continue
        rows_at[index] = [source] + kept
        for row in kept:
            version[row] = index
        last_copy[key] = index
    out = [Primitive(primitive.op, tuple(rows_at[index]), primitive.stage)
           for index, primitive in enumerate(trace) if not deleted[index]]
    return out, counts, limit


def reduce_copies(builder, *, budget=None, max_destinations=None, coalesce=True):
    """Apply the copy reductions to ``builder.trace`` in place; returns a record of what was done."""
    outputs = {name for names in builder.outputs.values() for name in names}
    fixed = set(builder.inputs) | {builder.zero, builder.one} | outputs
    before = len(builder.trace)
    trace, in_place = _use_in_place(builder.trace, fixed)
    protected = fixed - outputs
    reference_peak = max(live_profile(trace, protected)[0], default=0)
    record = dict(primitives_before=before, in_place=in_place, reference_peak_live_rows=reference_peak,
                  result_rows=0, coalesced_copies=0, coalesced_destinations=0)
    if coalesce:
        trace, counts, limit = _coalesce(trace, protected, outputs, budget, max_destinations)
        record.update(counts, budget=limit)
        record["peak_live_rows"] = max(live_profile(trace, protected)[0], default=0)
    builder.trace = trace
    record["primitives_after"] = len(trace)
    return record


def build_graphs(describe, *, mig=True, rounds=3, blocks=None, maj5=True):
    """(original graph, outputs, graph for ``emit``, its outputs, record). The emitted graph's
    ``origin`` maps each of its nodes to the original-graph node it was created for.

    ``blocks``: a list that ``describe`` fills with ``len(graph.nodes)`` at the end of each
    step of the operation; the MAJ-node reduction then runs on each step separately
    (``mig_opt.optimize_blocks``). Without it the whole graph is one block.
    ``maj5=False`` leaves out the MAJ5 substitution (``majgraph.rewrite``): the emitted graph
    then has 3-input majority nodes only, as in SIMDRAM."""
    graph = Graph()
    outputs = describe(graph)
    record = dict(gates=graph.count(outputs))
    current, current_outputs, origin = graph, outputs, None
    if mig:
        from . import mig_opt
        if blocks:
            current, current_outputs, stats = mig_opt.optimize_blocks(graph, outputs, blocks, rounds)
        else:
            current, current_outputs, stats = mig_opt.optimize(graph, outputs, rounds)
        origin = list(current.origin)
        record["mig"] = stats
    # rule S leaves the sum of a full adder as a 3-input node over (a, b, c), so the XOR
    # form must be tried before the plain MAJ3 of that node
    if maj5:
        new, new_outputs = rewrite(current, current_outputs, ("xor3", "maj3", "xor2", "and2"),
                                   carry="shared")
        if origin is not None:
            new.origin = [origin[node] for node in new.origin]
    else:
        new, new_outputs = current, current_outputs
        new.origin = origin if origin is not None else list(range(len(new.nodes)))
    record["nodes"] = new.count(new_outputs)
    return graph, outputs, new, new_outputs, record


def compile_baseline(describe, *, mig=True, rounds=3, budget=None, max_destinations=None, reduce=True,
                     blocks=None, maj5=True):
    """``describe(graph) -> output literals``; returns (builder, record).

    ``reduce=False`` gives the unoptimized trace of the same graph (the copy-every-operand
    sequence of ``majgraph.emit``), for comparison.
    """
    graph, outputs, new, new_outputs, record = build_graphs(describe, mig=mig, rounds=rounds, blocks=blocks, maj5=maj5)
    needs_one = any(CONST1 in new.nodes[n][1] for n in new.reachable(new_outputs)
                    if new.nodes[n][0] == "maj") or CONST1 in new_outputs
    builder = emit(new, new_outputs, constants=("zero", "one") if needs_one else ("zero",))
    record["graphs"] = (graph, outputs, new, new_outputs)
    if reduce:
        record["copies"] = reduce_copies(builder, budget=budget, max_destinations=max_destinations)
    return builder, record
