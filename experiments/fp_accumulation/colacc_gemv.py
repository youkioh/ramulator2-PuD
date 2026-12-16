"""Column-internal (output-per-lane) GEMV accumulation on the DDR4 PuD model.

Layout (prototype, not a project decision):
  - one lane (bitline) = one output y_i; a request ranges over the 16 mats of one chip
    -> 16 x 512 = 8192 outputs per chain; one chain per bank (16 banks in parallel).
  - for each j: A[:, j] (8 rows, lane i holds A[i,j]) and x_j replicated in every lane (8 rows)
    are pre-placed (placement and x duplication outside timing, as for the baselines).
  - FP chains:      acc = MUL(A_0,x_0); for j>=1: acc = ADD(acc, MUL(A_j, x_j))
  - Kulisch chains: acc = 0; for j: acc += sext(CONVERT(MUL(A_j, x_j)))  (W-bit, host finalize)
  - no inter-column movement at all.
Timing: Ramulator (canonical config). Chains are a repeated per-j block, so latency is simulated
for J = 16 and 32 iterations and extrapolated linearly (checked); ADD variants are substituted as in
masked_gemv.py (timing-only stand-ins for masked primitives).
"""
import json
import math
import sys
from pathlib import Path

import _paths  # noqa: F401  (sets sys.path)
import kulisch_gemv as kg
import kulisch_tree as kt
import masked_fpadd as mf
import masked_gemv as mg
from tools.pud_gemv_generator.generator import OPCODES, placement_profile
from tools.pud_operation_generator import PhysicalRowLayout, lower_to_physical
from tools.pud_operation_generator.fp8 import FP8Builder

OUT = _paths.OUT / "colacc"
GEO = placement_profile("DDR4")
RPS = GEO["rows_per_subarray"]
TCK = 0.833


def kacc_program(w0, wacc):
    a = [f"A{i}" for i in range(wacc)]
    c = [f"B{i}" for i in range(w0)]
    b = FP8Builder(a + c)
    cx = c + [c[-1]] * (wacc - w0)
    out = b.add(a, cx)[:wacc]
    b.stage = "output"
    b.export("R", out)
    b.constants = {b.zero: 0, b.one: 1}
    return b


class Chain:
    def __init__(self, bank=0, mats=(0, 15)):
        self.ctx = ["0", "0", str(bank // 4), str(bank % 4), str(mats[0]), str(mats[1])]
        self.lines = []
        self.next_row = 0
        self.cache = {}

    def rows(self, n):
        r = list(range(self.next_row, self.next_row + n))
        self.next_row += n
        assert self.next_row <= RPS, "subarray row capacity exceeded"
        return r

    def op(self, prog, ins, outs, consts, temps, key):
        if key not in self.cache:
            layout = PhysicalRowLayout(RPS, dict(zip(prog.inputs, ins)),
                                       {c: consts[c] for c in prog.constants},
                                       dict(zip(prog.outputs["R"], outs)), temporary_rows=tuple(temps))
            low = lower_to_physical(prog, layout)
            self.cache[key] = [" ".join([OPCODES.get(q.opcode, q.opcode), *self.ctx,
                                         *map(str, q.physical_rows)]) for q in low.primitives]
        self.lines.extend(self.cache[key])
        return len(self.cache[key])


def substitute_block(lines, new_add, ctx):
    """map an alternative ADD trace onto the physical rows of one lowered ADD block."""
    phys = sorted({int(x) for l in lines for x in l.split()[7:]})
    mapping, out = {}, []
    for p in new_add:
        rows = list(p.rows) + (["__MASK__"] if p.op in ("LDM", "LDMN") else [])
        used, phy = set(), []
        for r in rows:
            if r not in mapping:
                mapping[r] = phys[len(mapping) % len(phys)]
            v, k = mapping[r], 0
            while v in used:
                k += 1
                v = phys[(phys.index(mapping[r]) + k) % len(phys)]
            used.add(v); phy.append(v)
        out.append(" ".join([mg.STAND.get(p.op, OPCODES.get(p.op, p.op)), *ctx, *map(str, phy)]))
    return out


def fp_chain(fmt, J, add_variant=None, bank=0):
    ch = Chain(bank)
    mul = kg.program(f"mul-{fmt}")
    add = __import__("tools.pud_operation_generator.requirements", fromlist=["BUILDERS"]).BUILDERS[f"fp8-{fmt}-add"]()
    A, X, P = ch.rows(8), ch.rows(8), ch.rows(8)
    acc = [ch.rows(8), ch.rows(8)]
    consts = dict(zip([mul.zero, mul.one], ch.rows(2)))
    tm = lower_to_physical(mul, kg.make_default_physical_layout(mul)).additional_temporary_rows
    ta = lower_to_physical(add, kg.make_default_physical_layout(add)).additional_temporary_rows
    temps = ch.rows(max(tm, ta))
    n = ch.op(mul, A + X, acc[0], consts, temps[:tm], "mul0")
    checkpoint = len(ch.lines)
    cur = 0
    for j in range(1, J):
        ch.op(mul, A + X, P, consts, temps[:tm], "mul")
        start = len(ch.lines)
        ch.op(add, acc[cur] + P, acc[1 - cur], consts, temps[:ta], f"add{cur}")
        if add_variant is not None:
            block = ch.lines[start:]
            ch.lines[start:] = substitute_block(block, add_variant, ch.ctx)
        cur = 1 - cur
    return ch, checkpoint


def kulisch_chain(fmt, J, wacc, bank=0, step=None):
    ch = Chain(bank)
    f = kg.FMT[fmt]
    mul = kg.program(f"mul-{fmt}")
    conv = kg.program(f"convert-{fmt}")
    w0 = kt.mag_width(f) + 1
    kacc = kacc_program(w0, wacc)
    A, X, P = ch.rows(8), ch.rows(8), ch.rows(8)
    C = ch.rows(w0)
    acc = [ch.rows(wacc), ch.rows(wacc)]
    consts = dict(zip([mul.zero, mul.one], ch.rows(2)))
    tm = kg.requirement(f"mul-{fmt}")["tmp"]
    tc = kg.requirement(f"convert-{fmt}")["tmp"]
    ta = lower_to_physical(kacc, kg.make_default_physical_layout(kacc)).additional_temporary_rows
    temps = ch.rows(max(tm, tc, ta))
    checkpoint = None
    cur = 0
    for j in range(J):
        ch.op(mul, A + X, P, consts, temps[:tm], "mul")
        if checkpoint is None:
            checkpoint = len(ch.lines)
        s0 = len(ch.lines)
        ch.op(conv, P, C, consts, temps[:tc], "conv")
        if j == 0:   # acc = sext(conv): copy rows (counted as an accumulate for simplicity)
            ch.op(kacc, acc[1] + C, acc[0], consts, temps[:ta], "kacc-init")
        else:
            ch.op(kacc, acc[cur] + C, acc[1 - cur], consts, temps[:ta], f"kacc{cur}")
            cur = 1 - cur
        if step is not None:
            ch.lines[s0:] = substitute_block(ch.lines[s0:], step, ch.ctx)
    return ch, checkpoint


def sim(chains_ckpts, tag):
    trace, recs = [], []
    for cid, (ch, ck) in enumerate(chains_ckpts):
        first = len(trace) + 1
        trace.extend(ch.lines)
        recs.append(dict(chain_id=cid, first_request_index=first,
                         initial_mul_final_request_index=first - 1 + ck,
                         domains=[dict(completion_index=len(trace))]))
    meta = dict(schema_version=4, placement_profile=GEO["name"], ranks=1, outputs=recs)
    path = kg.write_trace(meta, trace, OUT / f"{tag}.trace")
    return kg.simulate(path, recs)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    res = {}
    for fmt in ("e4m3", "e5m2"):
        f = kg.FMT[fmt]
        av = mg.variants(f)
        mc = sum(p.op == "MCOPY" for p in av["masked HW"])
        variants = {"current ADD": None, **av}
        for name, v in variants.items():
            t = {}
            for J in (16, 32):
                ch, ck = fp_chain(fmt, J, v)
                t[J] = sim([(ch, ck)], f"{fmt}-{name.split()[0]}-{J}")["chain_max"]
            per_j = (t[32] - t[16]) / 16
            base = t[16] - 15 * per_j
            res[(fmt, name)] = dict(per_j=per_j, base=base, mcopy=mc if name == "masked HW" else 0)
            print(f"{fmt} {name:22} per-j {per_j*TCK/1e3:6.2f} us  (J=16 {t[16]*TCK/1e3:.1f} us, "
                  f"J=32 {t[32]*TCK/1e3:.1f} us)", flush=True)
        # Kulisch: W grows with log2(N); simulate with the N=2048 width (upper bound) and N=128 width
        w0 = kt.mag_width(f) + 1
        for N in (128, 2048):
            wacc = w0 + math.ceil(math.log2(N))
            t = {}
            for J in (16, 32):
                ch, ck = kulisch_chain(fmt, J, wacc)
                t[J] = sim([(ch, ck)], f"{fmt}-kulisch{N}-{J}")["chain_max"]
            per_j = (t[32] - t[16]) / 16
            res[(fmt, f"Kulisch W={wacc}")] = dict(per_j=per_j, base=t[16] - 16 * per_j, mcopy=0)
            print(f"{fmt} Kulisch W={wacc:<3}          per-j {per_j*TCK/1e3:6.2f} us", flush=True)
    # 16 banks in parallel (check that banks overlap) for one small case
    chains = [fp_chain("e4m3", 8, None, bank=b) for b in range(16)]
    r16 = sim(chains, "e4m3-16banks")
    r1 = sim([fp_chain("e4m3", 8, None, bank=0)], "e4m3-1bank")
    print(f"16-bank check (J=8): 1 chain {r1['controller_cycles']*TCK/1e3:.1f} us, "
          f"16 chains {r16['controller_cycles']*TCK/1e3:.1f} us")
    json.dump({f"{k[0]}|{k[1]}": v for k, v in res.items()}, open(OUT / "results.json", "w"), indent=1)
