"""Decode-step phase plan (H §6) over a d/u layout, for the PUD_TRACE 3 writer.

The serial integration unit (WU3.3) only serializes this plan: HOST cycles
come from the e2e composer (WU4.1); every other phase carries its exact
per-Bank chain content.
"""
from collections import Counter
from dataclasses import dataclass

from .layout import DuLayout
from .operations import build_program
from .shapes import attention_core_flops


@dataclass(frozen=True, eq=False)
class Phase:
    id: int
    label: str
    kind: str              # host | transpose | wr | rd | pud
    query: int = None
    groups: tuple = ()     # TransferGroups (wr/rd)
    program: object = None  # PuDProgram (pud)
    transposed_bytes: int = 0

    @property
    def bytes(self):
        if self.kind in ("wr", "rd"):
            return sum(g.useful_bytes for g in self.groups)
        return self.transposed_bytes if self.kind == "transpose" else 0

    @property
    def bursts(self):
        return sum(g.bursts for g in self.groups)

    def requests_by_type(self, layout):
        if self.kind == "wr":
            return {"Write": self.bursts}
        if self.kind == "rd":
            return {"Read": self.bursts}
        if self.kind == "pud":
            return {op: n * len(layout.row_sets) for op, n in self.program.counts().items()}
        return {}

    def chains(self, layout):
        """flat Bank -> ordered chain content (one CHAIN per Bank per phase).

        wr/rd: TransferRecords in group (instance) order, or sorted by
        ``(bank_row, first_burst)`` when ``layout.transfer_order == "row"``;
        pud: request tuples of the Bank's row-sets in row-set order. Banks
        without content are omitted.
        """
        chains = {}
        if self.kind in ("wr", "rd"):
            for group in self.groups:
                for record in group.records:
                    chains.setdefault(record.flat_bank, []).append(record)
            if layout.transfer_order == "row":
                for records in chains.values():
                    records.sort(key=lambda r: (r.bank_row, r.first_burst))
        elif self.kind == "pud":
            for row_set in layout.row_sets:
                chains.setdefault(row_set.flat_bank, []).extend(self.program.requests(layout, row_set))
        return dict(sorted(chains.items()))


class DuWorkload:
    """Layout + Score/Context programs + the H §6 phase list of one step."""

    def __init__(self, layout: DuLayout):
        self.layout = layout
        self.programs = {kind: build_program(layout, kind) for kind in ("score", "context")}
        self.phases = self._phases()

    def _phases(self):
        lay = self.layout
        phases = []

        def add(label, kind, **fields):
            phases.append(Phase(len(phases), label, kind, **fields))

        def transfer(label, kind, operands, query=None):
            groups = tuple(g for op in operands for g in lay.transfer_groups(op))
            if kind == "wr":
                add("transpose_" + label, "transpose", query=query,
                    transposed_bytes=sum(g.useful_bytes for g in groups))
            add(label, kind, query=query, groups=groups)
            if kind == "rd":
                add("transpose_" + label, "transpose", query=query,
                    transposed_bytes=sum(g.useful_bytes for g in groups))

        add("host_qkv", "host")
        transfer("wr_kv_append", "wr", ("k_append", "v_append"))
        for kind in ("score", "context"):
            if kind == "context":
                add("host_softmax", "host")
            for g in range(lay.G):
                transfer(f"wr_{kind}_input_{g}", "wr", (f"{kind}_input",), g)
                add(f"pud_{kind}_{g}", "pud", query=g, program=self.programs[kind])
                transfer(f"rd_{kind}_ps_{g}", "rd", (f"{kind}_ps",), g)
        add("host_proj", "host")
        return tuple(phases)

    def summary(self):
        lay = self.layout
        programs = {}
        for kind, program in self.programs.items():
            programs[kind] = dict(
                operations_per_query_per_row_set=program.operation_counts(),
                primitives_per_query_per_row_set=program.counts(),
                primitive_count_per_query_per_row_set=len(program.primitives))
        return {
            **lay.summary(),
            "programs": programs,
            "core_flops": attention_core_flops(lay.L, lay.G, lay.n_inst),
            "phases": [dict(id=p.id, label=p.label, kind=p.kind, query=p.query, bytes=p.bytes,
                            bursts=p.bursts, requests_by_type=p.requests_by_type(lay),
                            host_cycles=None) for p in self.phases],
            "requests_by_type": dict(sum((Counter(p.requests_by_type(lay)) for p in self.phases),
                                         Counter())),
        }
