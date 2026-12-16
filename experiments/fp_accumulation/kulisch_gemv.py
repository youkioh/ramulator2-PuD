"""Convert-once Kulisch GEMV (IntraMatFirst analogue) on the repo's DDR4 GEMV path.

Per output/domain:  MUL (existing FP8 MUL) -> CONVERT (FP8 -> W0-bit two's complement)
                    -> mat-local LC-MOV + INT-ADD tree (width +1 per level) down to H residuals
                    -> forward GB-MOV + INT-ADD fold over the domain's mats.
Residuals (H per domain, W-bit integers) go to the host; host summation + FP8 normalisation
is outside the timing boundary, exactly like the current baselines' host residual folding.

Reuses repo placement, lowering, trace header and the canonical simulator configuration.
Prototype only (not an accepted project decision).
"""
import json
import random
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path
from dataclasses import replace

import _paths  # noqa: F401  (sets sys.path)

import ramulator
from tools.pud_gemv_generator.generator import (OPCODES, _output_placement, placement_profile,
                                                trace_header, write_gemv)
from tools.pud_gemv_generator.targets import target_config
from tools.pud_operation_generator import PhysicalRowLayout, lower_to_physical
from tools.pud_operation_generator.lowering import (LoweredPrimitive, make_default_physical_layout)
from tools.pud_operation_generator.physical_replay import execute_physical
from tools.pud_operation_generator.requirements import BUILDERS
from tools.pud_operation_generator.fp8 import FP8Builder, E4M3, E5M2, scalar_fp8_mul_reference
import kulisch_tree as kt

FMT = {"e4m3": E4M3, "e5m2": E5M2}
BITS = 8


# ------------------------------------------------------------------ programs
def _finish(b):
    b.constants = {b.zero: 0, b.one: 1}
    return b


def build_convert(f):
    names = [f"A{i}" for i in range(BITS)]       # LSB-first: fraction, exponent, sign
    b = FP8Builder(names + [f"B{i}" for i in range(0)])
    wm, we = f.fraction_bits, f.exponent_bits
    xs, _ = kt.convert(b, f, names[f.sign_bit], names[wm:wm + we], names[:wm])
    b.stage = "output"
    b.export("R", xs)
    return _finish(b)


def build_intadd(w):
    a, c = [f"A{i}" for i in range(w)], [f"B{i}" for i in range(w)]
    b = FP8Builder(a + c)
    out = kt.sext_add(b, a, c)
    b.stage = "output"
    b.export("R", out)
    return _finish(b)


@lru_cache(None)
def program(name):
    if name == "mul-e4m3":
        return BUILDERS["fp8-e4m3-mul"]()
    if name == "mul-e5m2":
        return BUILDERS["fp8-e5m2-mul"]()
    if name.startswith("convert-"):
        return build_convert(FMT[name.split("-")[1]])
    if name.startswith("intadd-"):
        return build_intadd(int(name.split("-")[1]))
    raise KeyError(name)


@lru_cache(None)
def requirement(name):
    p = program(name)
    low = lower_to_physical(p, make_default_physical_layout(p))
    return dict(inputs=len(low.designated_inputs), outputs=len(low.designated_outputs),
                tmp=low.additional_temporary_rows, prims=len(low.primitives))


# ------------------------------------------------------------------ generator
def generate_kulisch(fmt, m, n):
    f = FMT[fmt]
    geometry = placement_profile("DDR4")
    width, h = geometry["cells_per_mat_row"], geometry["hffs_per_mat"]
    domain_elements = width * geometry["mats_per_chip"]
    if n % h or n > domain_elements:
        raise ValueError("prototype: one domain per output, N divisible by H")
    k = (n + width - 1) // width
    if k > 1 and n % width:
        raise ValueError("prototype: multi-mat N must fill whole mats (equal local widths)")
    local = min(n, width)
    levels = 0
    v = local
    if v & (v - 1):
        levels, v = 1, 1 << (v.bit_length() - 1)
    while v > h:
        v //= 2
        levels += 1
    W0 = kt.mag_width(f) + 1
    Wmax = W0 + levels + (k - 1)
    names = [f"mul-{fmt}", f"convert-{fmt}"] + [f"intadd-{w}" for w in range(W0, Wmax)]
    op_rows = max(requirement(x)["tmp"] for x in names)
    consts = [program(names[0]).zero, program(names[0]).one]
    footprint = 2 * BITS + BITS + 3 * Wmax + len(consts) + op_rows
    rows_per_subarray = geometry["rows_per_subarray"]
    _output_placement(geometry, k, footprint, m - 1)     # capacity check

    trace, outputs, counts = [], [], Counter()
    cache = {}

    def emit(opcode, context, first, last, *operands):
        trace.append((opcode, *context, first, last, *operands))

    for output in range(m):
        context, subarray, base, mats = _output_placement(geometry, k, footprint, output)
        ext = subarray * rows_per_subarray
        a_row, x_row, prod = base, base + BITS, base + 2 * BITS
        bufs = [base + 3 * BITS + i * Wmax for i in range(3)]      # cur/alt/movement
        const_rows = {c: base + 3 * BITS + 3 * Wmax + i for i, c in enumerate(consts)}
        temporary = tuple(range(base + 3 * BITS + 3 * Wmax + len(consts), base + footprint))

        def arithmetic(name, ins, dst, first, last):
            p = program(name)
            r = requirement(name)
            nin = len(p.inputs)
            in_rows = [row for start, cnt in ins for row in range(start, start + cnt)]
            assert len(in_rows) == nin, (name, len(in_rows), nin)
            layout = PhysicalRowLayout(
                rows_per_subarray, dict(zip(p.inputs, in_rows)),
                {c: const_rows[c] for c in p.constants},
                dict(zip(p.outputs["R"], range(dst, dst + len(p.outputs["R"])))),
                temporary_rows=temporary[:r["tmp"]])
            key = (name, tuple(in_rows), dst, ext)
            if key not in cache:
                low = lower_to_physical(p, layout)
                cache[key] = [(OPCODES.get(q.opcode, q.opcode), tuple(ext + x for x in q.physical_rows))
                              for q in low.primitives]
            counts[name] += 1
            trace.extend([(op, *context, first, last, *rows) for op, rows in cache[key]])

        def move(src, dst, rows, src_mat, dst_mat, src_off, dst_off, count, local_last=None):
            opcode = "LC-MOV" if src_mat == dst_mat else "GB-MOV"
            for bit in range(rows):
                for off in range(0, count, h):
                    emit(opcode, context, src_mat, dst_mat if local_last is None else local_last,
                         ext + src + bit, (src_off + off) // h, ext + dst + bit, (dst_off + off) // h)

        record = dict(chain_id=output, first_request_index=len(trace) + 1, context=context,
                      input_rows=[[ext + a_row, ext + x_row]])
        arithmetic(f"mul-{fmt}", [(a_row, BITS), (x_row, BITS)], prod, mats[0], mats[-1])
        record["initial_mul_final_request_index"] = len(trace)
        arithmetic(f"convert-{fmt}", [(prod, BITS)], bufs[0], mats[0], mats[-1])
        cur, alt, mv, w = bufs[0], bufs[1], bufs[2], W0
        first, last = mats[0], mats[-1]
        valid = local
        if valid & (valid - 1):
            target = 1 << (valid.bit_length() - 1)
            extra = valid - target
            move(cur, mv, w, first, first, target, 0, extra, local_last=last)
            # lanes [extra, target) have no partner: add zero by copying is not needed for
            # correctness of valid lanes because partner lanes beyond `extra` read poison;
            # mirror the baseline: move the unpaired lanes to the result buffer afterwards.
            arithmetic(f"intadd-{w}", [(cur, w), (mv, w)], alt, first, last)
            w += 1
            if target > extra:
                # sign-extend not needed: copy w-1 low rows and the sign row twice is not
                # expressible with one LC-MOV per row; copy the w rows of the w-1-bit value
                move(cur, alt, w - 1, first, first, extra, extra, target - extra, local_last=last)
                move(cur + w - 2, alt + w - 1, 1, first, first, extra, extra, target - extra,
                     local_last=last)
            cur, alt, valid = alt, cur, target
        while valid > h:
            half = valid // 2
            move(cur, mv, w, first, first, half, 0, half, local_last=last)
            arithmetic(f"intadd-{w}", [(cur, w), (mv, w)], alt, first, last)
            w += 1
            cur, alt, valid = alt, cur, half
        for i in range(1, k):                    # forward fold of H residuals (IntraMatFirst)
            move(cur, mv, w, mats[i - 1], mats[i], 0, 0, valid)
            arithmetic(f"intadd-{w}", [(cur, w), (mv, w)], alt, mats[i], mats[i])
            w += 1
            cur, alt = alt, cur
        record["domains"] = [dict(elements=n, mat_begin=mats[0], mat_count=k, sink_mat=mats[-1],
                                  result_rows=list(range(ext + cur, ext + cur + w)),
                                  residual_count=valid, completion_index=len(trace))]
        record["const_rows"] = {c: ext + r for c, r in const_rows.items()}
        record["workspace_rows"] = [ext + r for r in range(base + 2 * BITS, base + footprint)]
        outputs.append(record)
    trace = [" ".join(map(str, r)) for r in trace]
    meta = dict(schema_version=4, macro_profile=f"Kulisch-IntraMatFirst-fp8-{fmt}", M=m, N=n,
                placement_profile=geometry["name"], ranks=1, outputs=outputs,
                rows_per_output_per_mat=footprint, W0=W0, W_final=Wmax,
                operation_counts=dict(counts),
                requirements={x: requirement(x) for x in names},
                request_counts=dict(Counter(line.split()[0] for line in trace)),
                request_count=len(trace))
    return meta, trace


def write_trace(meta, trace, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as s:
        s.write(trace_header(meta))
        start = 0
        for r in meta["outputs"]:
            end = r["domains"][-1]["completion_index"]
            s.write(f"CHAIN {r['chain_id']}\n" + "\n".join(trace[start:end]) + "\n")
            start = end
    path.with_suffix(".layout.json").write_text(json.dumps(meta, indent=1))
    return path


# ------------------------------------------------------------------ simulation (canonical config)
def simulate(path, records):
    sel = target_config("DDR4")
    ctrl = getattr(ramulator.controller, sel["controller"])(
        dram=sel["dram"], pud_buffer_size=32, pud_placement_profile=sel["profile"],
        scheduler=ramulator.scheduler.FRFCFS(),
        refresh_manager=getattr(ramulator.refresh_manager, sel["refresh"])(),
        row_policy=ramulator.row_policy.Open(), addr_mapper=ramulator.addr_mapper.RoBaRaCoCh())
    ms = ramulator.memory_system.GenericDRAM(clock_ratio=1, controllers=[ctrl],
                                             channel_mapper=ramulator.channel_mapper.CacheLineInterleave())
    fe = ramulator.frontend.PuDTrace(
        clock_ratio=1, path=str(path), latency_chain_ids=[r["chain_id"] for r in records],
        latency_checkpoint_requests=[r["initial_mul_final_request_index"] - r["first_request_index"] + 1
                                     for r in records])
    sim = ramulator.Simulation(fe, ms)
    try:
        sim.run()
        st = sim.stats
    finally:
        sim.finalize()
    front = st["frontend"]
    c = st["memory_system"]["controller"]
    c = c[0] if isinstance(c, list) else c
    rows = [dict(mul=m_ - f_, red=fi - m_, chain=fi - f_) for f_, m_, fi in
            zip(front["first_submit_cycles"], front["checkpoint_complete_cycles"],
                front["final_complete_cycles"])]
    assert front["physical_requests_submitted"] == front["physical_requests_completed"]
    return dict(controller_cycles=c["cycles"], requests=front["physical_requests_completed"],
                mul_mean=sum(r["mul"] for r in rows) / len(rows),
                red_mean=sum(r["red"] for r in rows) / len(rows),
                red_max=max(r["red"] for r in rows),
                chain_max=max(r["chain"] for r in rows))


# ------------------------------------------------------------------ functional replay
def replay(meta, trace, matrix, vector, fmt, poison=0xA5):
    f = FMT[fmt]
    geometry = placement_profile("DDR4")
    width, h = geometry["cells_per_mat_row"], geometry["hffs_per_mat"]
    columns = geometry["group_position_to_column"]
    mask = (1 << width) - 1
    memory = {}
    mul = program(f"mul-{fmt}")
    for out, rec in enumerate(meta["outputs"]):
        ctx = tuple(rec["context"])
        d = rec["domains"][0]
        a_row, x_row = rec["input_rows"][0]
        for lm in range(d["mat_count"]):
            mat = d["mat_begin"] + lm
            rows = memory.setdefault((*ctx, mat), {})
            for r in rec["workspace_rows"]:
                rows.setdefault(r, mask if (poison >> (r % 8)) & 1 else 0)
            for name, r in rec["const_rows"].items():
                rows[r] = mask if name == mul.one else 0
            valid = min(width, d["elements"] - lm * width)
            for first, values in ((a_row, matrix[out]), (x_row, vector)):
                for bit in range(BITS):
                    word = mask if (poison >> bit) & 1 else 0
                    for lane in range(valid):
                        pos = columns[lane]
                        word = (word & ~(1 << pos)) | (((values[lm * width + lane] >> bit) & 1) << pos)
                    rows[first + bit] = word
    template = replace(lower_to_physical(mul, make_default_physical_layout(mul)),
                       designated_inputs=(), designated_constants=(), result_bindings=(),
                       local_row_count=geometry["rows_per_bank"])
    for idx, line in enumerate(trace, 1):
        op, *vals = line.split()
        vals = list(map(int, vals))
        ctx, (first, last), operands = tuple(vals[:4]), vals[4:6], vals[6:]
        if op in ("LC-MOV", "GB-MOV"):
            src, sg, dst, dg = operands
            pairs = ((x, x) for x in range(first, last + 1)) if op == "LC-MOV" else ((first, last),)
            for sm, dm in pairs:
                s, dmem = memory[(*ctx, sm)], memory[(*ctx, dm)]
                old, word = s[src], dmem.get(dst, 0)
                for sc, dc in zip(columns[sg * h:(sg + 1) * h], columns[dg * h:(dg + 1) * h]):
                    word = (word & ~(1 << dc)) | (((old >> sc) & 1) << dc)
                dmem[dst] = word
        else:
            prim = LoweredPrimitive({"MAJ3": "TRA", "MAJ5": "5RA"}.get(op, op), tuple(operands), (),
                                    idx, "replay")
            low = replace(template, primitives=(prim,))
            for mat in range(first, last + 1):
                memory[(*ctx, mat)] = execute_physical(low, memory[(*ctx, mat)], width)
    sums = []
    for rec in meta["outputs"]:
        d = rec["domains"][0]
        rows = memory[(*tuple(rec["context"]), d["sink_mat"])]
        W = len(d["result_rows"])
        tot = 0
        for lane in range(d["residual_count"]):
            v = sum(((rows[r] >> columns[lane]) & 1) << b for b, r in enumerate(d["result_rows"]))
            tot += v - (1 << W) if v >> (W - 1) else v
        sums.append(tot)
    return sums


def reference_sum(row, vector, f):
    tot = 0
    for a, x in zip(row, vector):
        p = scalar_fp8_mul_reference(a, x, f)
        s, e, mfr = kt.fields(p, f)
        special = (e == f.exponent_mask) if not f.finite_only else ((p & 0x7F) == 0x7F and f.has_nan)
        tot += 0 if special else kt.to_fixed(p, f)
    return tot


def random_fp8(f):
    while True:
        x = random.randrange(256)
        if f.is_normal(x & 0x7F):
            return x


# ------------------------------------------------------------------ main
if __name__ == "__main__":
    out = _paths.OUT / "kgemv"
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    if mode in ("verify", "all"):
        print("== functional replay of generated Kulisch GEMV traces (exact integer residual sums) ==")
        random.seed(5)
        for fmt in ("e4m3", "e5m2"):
            f = FMT[fmt]
            for n in (128, 200, 1024):
                m = 2
                meta, trace = generate_kulisch(fmt, m, n)
                A = [[random_fp8(f) for _ in range(n)] for _ in range(m)]
                x = [random_fp8(f) for _ in range(n)]
                got = replay(meta, trace, A, x, fmt)
                exp = [reference_sum(A[i], x, f) for i in range(m)]
                print(f"  {fmt} N={n:5} M={m}: residual sums == exact: {got == exp}  "
                      f"(W0={meta['W0']}, W_final={meta['W_final']}, rows/output/mat="
                      f"{meta['rows_per_output_per_mat']}, requests={meta['request_count']})")
    if mode in ("sim", "all"):
        print("\n== Ramulator: canonical DDR4 GEMV config, IntraMatFirst baseline vs Kulisch ==")
        results = []
        for fmt in ("e4m3", "e5m2"):
            for n in (128, 512, 2048):
                for m in (1, 16):
                    prof = f"MIMDRAM-IntraMatFirst-fp8-{fmt}"
                    bmeta, bpath = write_gemv(prof, m, n, out / "base")
                    b = simulate(bpath, bmeta["outputs"])
                    kmeta, ktrace = generate_kulisch(fmt, m, n)
                    kpath = write_trace(kmeta, ktrace, out / "kulisch" / f"K-{fmt}-{m}-{n}.trace")
                    k = simulate(kpath, kmeta["outputs"])
                    r = dict(fmt=fmt, N=n, M=m, base=b, kulisch=k,
                             base_requests=bmeta["request_counts"], kulisch_requests=kmeta["request_counts"],
                             base_rows=bmeta["rows_per_output_per_mat"], k_rows=kmeta["rows_per_output_per_mat"])
                    results.append(r)
                    us = lambda c: c * 0.833 / 1000
                    print(f"  {fmt} N={n:5} M={m:3} | reduction (after MUL) base {us(b['red_mean']):7.1f} us"
                          f" -> Kulisch {us(k['red_mean']):7.1f} us (x{k['red_mean']/b['red_mean']:.2f}) | "
                          f"total controller {us(b['controller_cycles']):7.1f} -> "
                          f"{us(k['controller_cycles']):7.1f} us (x{k['controller_cycles']/b['controller_cycles']:.2f})"
                          f" | MOV reqs {b['requests'] and bmeta['request_counts'].get('LC-MOV',0)+bmeta['request_counts'].get('GB-MOV',0)}"
                          f"->{kmeta['request_counts'].get('LC-MOV',0)+kmeta['request_counts'].get('GB-MOV',0)}"
                          f" | rows/out/mat {bmeta['rows_per_output_per_mat']}->{kmeta['rows_per_output_per_mat']}")
        (out / "results.json").write_text(json.dumps(results, indent=1))
