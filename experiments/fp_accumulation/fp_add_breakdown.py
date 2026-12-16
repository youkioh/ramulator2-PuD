"""Attribute FP ADD primitives/latency to predication vs. core arithmetic."""
import sys
from collections import defaultdict
from functools import wraps

import _paths  # noqa: F401  (sets sys.path)
import pud_operation_generator.fp8 as fp8
from pud_operation_generator import integer  # noqa: F401
from pud_operation_generator.core import Builder

TCK = 0.833  # ns, DDR4_2400R


def prim_ck(p):
    if p.op == "RowCopy":
        return 56 + 5 * (len(p.rows) - 1)  # S_OC ->40-> ACT_PUD*k ->5-> PRE ->16
    if p.op == "NOT_COPY":
        return 104  # S_OC ->40-> N ->43-> ACT_PUD ->5-> PRE ->16
    return {"TRA": 66, "5RA": 76, "NOT": 99}[p.op]


# --- tag each emitted primitive with the outermost helper that produced it ---
TAG = []


def tagged(name, fn):
    @wraps(fn)
    def w(*a, **k):
        TAG.append(name)
        try:
            return fn(*a, **k)
        finally:
            TAG.pop()
    return w


orig_emit = Builder.emit


def emit(self, op, *rows):
    orig_emit(self, op, *rows)
    self.trace[-1] = self.trace[-1].__class__(
        op, tuple(rows), f"{self.stage}||{TAG[0] if TAG else 'misc'}")


Builder.emit = emit
fp8.FP8Builder.case_select = tagged("case_select", fp8.FP8Builder.case_select)
fp8.FP8Builder.conditional_twos_complement = tagged(
    "cond_2s_compl", fp8.FP8Builder.conditional_twos_complement)
Builder.add = tagged("add", Builder.add)
Builder.multiply = tagged("multiply", Builder.multiply)
fp8._alignment_predicates = tagged("align_predicates", fp8._alignment_predicates)
fp8._leading_bit_predicates = tagged("leading_bit_predicates", fp8._leading_bit_predicates)

PRED = {"align_predicates", "case_select", "leading_bit_predicates"}


def classify(stage, tag):
    if "output" in stage:
        return "export"
    if tag in PRED:
        return "predication"
    if "ADD.8" in stage and tag == "misc":
        return "predication"  # nonzero = NOT(magnitude_zero) mask on exponent
    return "core"


def analyze(name, build):
    b = build()
    rows = defaultdict(lambda: [0, 0])
    cls = defaultdict(lambda: [0, 0])
    ops = defaultdict(lambda: defaultdict(int))
    for p in b.trace:
        stage, tag = p.stage.split("||")
        st = stage.split(":")[0].split()[-1] if "output" not in stage else "export"
        c = classify(stage, tag)
        ck = prim_ck(p)
        rows[(st, tag, c)][0] += 1
        rows[(st, tag, c)][1] += ck
        cls[c][0] += 1
        cls[c][1] += ck
        ops[c][p.op] += 1
    tot_n = sum(v[0] for v in cls.values())
    tot_ck = sum(v[1] for v in cls.values())
    print(f"\n=== {name}: {tot_n} primitives, {tot_ck} CK = {tot_ck*TCK/1000:.2f} us ===")
    print(f"{'stage':8} {'helper':24} {'class':12} {'#prim':>6} {'CK':>7} {'%lat':>6}")
    for (st, tag, c), (n, ck) in rows.items():
        print(f"{st:8} {tag:24} {c:12} {n:6} {ck:7} {100*ck/tot_ck:5.1f}%")
    for c, (n, ck) in sorted(cls.items()):
        print(f"  {c:12} {n:5} prim ({100*n/tot_n:4.1f}%)  {ck:6} CK "
              f"({100*ck/tot_ck:4.1f}%)  ops={dict(ops[c])}")
    lowered = tot_ck - cls["export"][1]
    print(f"  excl. export (physical lowering drops it): {lowered} CK = "
          f"{lowered*TCK/1000:.2f} us; predication share "
          f"{100*cls['predication'][1]/lowered:.1f}%; "
          f"core-only {cls['core'][1]} CK -> slowdown x{lowered/cls['core'][1]:.2f}")
    return b


if __name__ == "__main__":
  for n in ("e2m1", "e5m2", "e4m3"):
    analyze(f"{n.upper()} ADD", getattr(fp8, f"build_{n}_add"))
    analyze(f"{n.upper()} MUL", getattr(fp8, f"build_{n}_mul"))
