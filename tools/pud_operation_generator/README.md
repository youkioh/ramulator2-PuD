# PuD Operation Generator

This directory is a self-contained generator for symbolic processing-using-DRAM
(PuD) arithmetic traces and opt-in local physical-row lowering. It can be
copied into another repository without any sibling experiment directories.
Generation, lowering, and validation require only Python 3.10 or newer and the
standard library.

The package provides fourteen operation profiles:

| CLI profile | Inputs | Output | Symbolic primitives |
|---|---|---|---:|
| `uint4-add` | two UINT4 values | low 4 bits of full unsigned 5-bit sum | 25 |
| `uint4-mul` | two UINT4 values | low 4 bits of full unsigned 8-bit product | 140 |
| `int4-add` | two INT4 values | low 4 bits of full signed 5-bit sum | 30 |
| `int4-mul` | two INT4 values | low 4 bits of full signed 8-bit product | 152 |
| `uint8-add` | two UINT8 values | low 8 bits of full unsigned 9-bit sum | 49 |
| `uint8-mul` | two UINT8 values | low 8 bits of full UINT16 product | 600 |
| `int8-add` | two INT8 values | low 8 bits of full signed 9-bit sum | 54 |
| `int8-mul` | two INT8 values | low 8 bits of full INT16 product | 620 |
| `fp4-e2m1-add` | two raw E2M1 values | approximate E2M1 candidate | 485 |
| `fp4-e2m1-mul` | two raw E2M1 values | truncating E2M1 result | 126 |
| `fp8-e5m2-add` | two E5M2 bytes | approximate E5M2 candidate | 1,053 |
| `fp8-e5m2-mul` | two E5M2 bytes | truncating E5M2 result | 334 |
| `fp8-e4m3-add` | two E4M3 bytes | approximate E4M3 candidate | 1,339 |
| `fp8-e4m3-mul` | two E4M3 bytes | truncating E4M3 result | 326 |

These profiles include no round-to-nearest-even (RNE) extension; separately
named opt-in corrected FP8 variants are described under
[Opt-in corrected FP8 variants](#opt-in-corrected-fp8-variants).

All UINT8, INT8, and FP8 ADD/MUL profiles consume two 8-bit values and expose
exactly `R0..R7`. Future GEMV uses the existing MUL and ADD PuD operations; no
separate FMA PuD operation is introduced. GEMV itself is not implemented here.
The standalone UINT4 and INT4 profiles consume two 4-bit values and expose
exactly `R0..R3`. They support symbolic generation and physical lowering but
are not yet GEMV profiles; packed storage and GEMV placement are outside this
addition.
The standalone FP4-E2M1 profiles also expose `R0..R3`. They operate on raw
E2M1 elements without MXFP4/NVFP4 block scales and are not GEMV profiles.

The symbolic `Builder` trace remains the golden arithmetic program. Physical
lowering preserves its arithmetic-core order, removes only validated terminal
output-export RowCopies, and maps all remaining identities to integer local
physical rows.

## Algorithm provenance

The UINT8 and FP8 arithmetic structures are based on PRADA:

> Hoon Shin, Rihae Park, and Jae W. Lee, “A Processing-using-Memory
> Architecture for Commodity DRAM Devices with Enhanced Compatibility and
> Reliability,” ICCAD 2024, DOI
> [`10.1145/3676536.3676771`](https://doi.org/10.1145/3676536.3676771).

The relationship to PRADA is:

- UINT8 addition uses the majority-based sum/carry structure described in
  Section 5.2 and Table 2. The generator retains the final carry in its exact
  9-bit internal result and exports the low eight bits.
- UINT8 multiplication extends the partial-product and column-compression
  structure in Section 5.4 and Table 3 from the illustrated width to eight-bit
  operands.
- UINT4 ADD and MUL are width adaptations of those integer constructions.
- E5M2 addition follows the bounded exponent alignment, signed significand
  addition, and normalization flow in Figure 6.
- E5M2 multiplication follows the implicit-one significand product, exponent
  adjustment, and output field selection in Figure 7.
- E4M3 ADD and MUL are width adaptations made in this package. They apply the
  same PRADA dataflow to a three-bit fraction and four-bit exponent; they are
  not claimed to be E4M3 sequences printed by the paper.
- E2M1 ADD and MUL apply the same bounded-alignment and truncating dataflow at
  FP4 widths; they are not claimed to be FP4 sequences printed by PRADA.

Figure identifiers are used here for provenance only. Python identifiers,
trace stages, manifests, and generated filenames use operation-based names.

## How signed integer arithmetic is derived

PRADA's unsigned arithmetic structure does not by itself specify the signed
microprogram used here. The INT4 and INT8 profiles are explicit two's-complement
derivations built on the same Boolean primitives. The discussion below uses
INT8 widths; INT4 applies the same construction at width four.

### INT8 addition

Each eight-bit operand is sign-extended to nine bits, then passed through the
same ripple adder as UINT8. The full nine-bit internal sum represents the exact
range `-256..254`; the carry beyond bit 8 is retained only as a diagnostic.
The operation exports only bits 0..7. Bit 8 remains in the `full_result`
diagnostic tap, without becoming an `R8` output or a physical live-out.

For example, adding `-1 + 0` requires sign extension:

```text
A = 11111111 -> 111111111
B = 00000000 -> 000000000
internal sum = 111111111  (-1 as signed 9-bit)
R0..R7      =  11111111  (-1 as signed 8-bit)
```

Using the unsigned carry as the signed result bit would incorrectly encode this
case as `+255`.

### INT8 multiplication

For two's-complement operands, a partial product has a negative coefficient
when it contains exactly one of the two sign bits. There are 14 such cross
terms: `A7 AND B0..B6` and `A0..A6 AND B7`. The generator:

1. Complements those 14 partial products.
2. Adds a constant one at bit positions 8 and 15.
3. Compresses the resulting columns with the same full-adder structure used by
   UINT8 multiplication.

For a Boolean partial product `p`, the identity `-p = (1 - p) - 1` explains the
complement. Complementing all cross terms adds the weighted offset
`2^15 - 2^8`; the two correction bits add `2^15 + 2^8`. Their total is `2^16`.
The transformed unsigned accumulation is therefore:

```text
transformed_sum = signed_product + 2^16
```

The low 16 bits are exactly the signed INT8 product, and the generated trace's
extra carry is exhaustively checked against this identity. This construction is
a derivation in this package, not a claim about an unpublished PRADA signed
sequence.

INT8 MUL generates and reduces columns 0..15 in LSB-to-MSB order. For each
column it generates only that column's partial products, inserts the signed
correction if needed, and compresses them together with incoming carries.
The compressor operand order is preserved. It computes all 64 partial
products and all 16 product bits, including bits 8..15, before the terminal
export block selects only bits 0..7. This is full internal product computation
plus a fixed-width 8-bit visible result, not a low-half-only optimization.
UINT8 MUL uses the same column-streaming loop through columns 0..15, without
signed complements or correction terms. It retains the exact full UINT16
internal product; column 15 is the carry arriving from column 14 and requires
no additional arithmetic primitive. Like UINT8 ADD, it exports only the low
eight bits. The shared FP8 `Builder.multiply()` sequences are unchanged.

All integer profiles expose their full arithmetic result through the LSB-first
`diagnostic_taps.full_result` manifest field (input width plus one for ADD and
twice the input width for MUL). Exhaustive validation independently checks the
full result and fixed-width visible result, including the signed MUL
correction-carry identity. These taps do not
keep discarded values live at operation exit. Physical tests observe the full
result at lifetime endpoints, before rows are reused. Truncation is only the
choice of exported bits: there is no `TRUNC_LO8` primitive or extra copy
sequence.

## Floating-point formats and numerical scope

The FP8 field encodings follow the
[OCP 8-bit Floating Point Specification, revision 1.0](https://www.opencompute.org/documents/ocp-8-bit-floating-point-specification-ofp8-revision-1-0-2023-06-20-pdf).
E2M1 follows the element encoding in the
[OCP Microscaling Formats specification](https://www.opencompute.org/documents/ocp-microscaling-formats-mx-v1-0-spec-final-pdf),
but the generator does not model its block scale:

| Format | Encoding | Bias | Minimum normal | Maximum normal | Special values |
|---|---|---:|---:|---:|---|
| E2M1 | `SEEM` | 1 | 1 | 6 | finite-only; signed zero and subnormal 0.5 |
| E5M2 | `SEEEEEMM` | 15 | `2^-14` | 57,344 | infinities and NaNs |
| E4M3 | `SEEEEMMM` | 7 | `2^-6` | 448 | finite-only; `S.1111.111` is NaN |

The generators reproduce or adapt PRADA's bounded-alignment and truncating
arithmetic, not complete IEEE-style or microscaling arithmetic units:

- ADD aligns only as far as the stored fraction width: one position for E2M1,
  two for E5M2, and three for E4M3. Smaller operands are discarded outside
  that window. The aligned signed significands are added and normalized
  without rounding.
- MUL multiplies the implicit-one significands, normalizes the product, adjusts
  the exponent, and truncates discarded fraction bits.
- ADD validation compares normal inputs whose output is normal or exact
  cancellation. Its row manifest includes a widened signed exponent diagnostic
  because an exported value is only a candidate outside that domain.
- MUL validation compares normal inputs whose exact product remains between the
  format's minimum and maximum normal magnitudes.
- Subnormal arithmetic, complete infinity/NaN propagation, and every
  overflow/underflow policy are outside the contract.

Optional comparison with NumPy and `ml_dtypes.float8_e5m2` or
`ml_dtypes.float8_e4m3fn` is diagnostic only. Differences are expected because
these traces truncate and do not implement RNE.

### Opt-in corrected FP8 variants

`fp8_corrected.py` adds separately named E4M3/E5M2 ADD and MUL profiles with
incremental correctness levels. They are an exploration artifact: they are
never selected by default, and the fourteen profiles above, their traces, and
their artifacts are unchanged.

| Level | Adds |
|---|---|
| `l1` | exact zero (exponent 0, fraction 0), zero as additive identity, `-0 + -0 = -0`, zero products |
| `l2-ftz` / `l2-gradual` | subnormals as signed zero (DAZ/FTZ) / gradual underflow; no underflow exponent wrap |
| `l3-ftz` / `l3-gradual` | E4M3 overflow saturates to ±448, E5M2 overflow gives ±Inf, E5M2 Inf rules, NaN input or invalid operation gives `0x7F` |
| `l4-ftz` / `l4-gradual` | round-to-nearest-even with guard/round/sticky; `l4-gradual` equals the exact rational RNE result |

Profile names are `fp8-<e4m3|e5m2>-<add|mul>-<level>`. Names ending in `-opt`
(ADD only, including `-l0-opt`, which is bit-identical to the existing adder)
use an optimized adder datapath. Levels `l1`..`l3` keep truncation. Select a
variant with `--only`, for example
`python3 -m tools.pud_operation_generator --only fp8-e4m3-add-l3-ftz-opt`, or
in Python substitute the GEMV profile builders with
`requirements.operation_requirements({**BUILDERS, **fp8_variant_builders("l3-ftz")})`.
`python3 -m tools.pud_operation_generator.fp8_corrected_report` prints the cost
table. Costs and the definitions are in
[the cost investigation](../../docs/pud/references/investigations/2026-11-20-fp8-corrected-arithmetic-cost.md).

## Generate and validate traces

Run the module from the Ramulator2 repository root:

```bash
python3 -m tools.pud_operation_generator
```

Generate selected profiles or choose another output directory:

```bash
python3 -m tools.pud_operation_generator \
  --only uint8-add int8-mul fp8-e4m3-add fp8-e4m3-mul \
  --out build/pud-operation-generator

python3 -m tools.pud_operation_generator --out build/pud-traces
```

### Opt-in physical lowering

Physical lowering has two opt-in layout paths. With `--physical-layout`, the
tool requires an explicit JSON layout for every selected profile and treats
the designated input, constant, and output rows as fixed caller constraints.
For example, `uint8-add-layout.json` can contain:

```json
{
  "uint8-add": {
    "local_row_count": 1024,
    "inputs": {
      "A0": 0, "A1": 1, "A2": 2, "A3": 3,
      "A4": 4, "A5": 5, "A6": 6, "A7": 7,
      "B0": 8, "B1": 9, "B2": 10, "B3": 11,
      "B4": 12, "B5": 13, "B6": 14, "B7": 15
    },
    "constants": {"CONST_ZERO": 16},
    "outputs": {
      "R0": 17, "R1": 18, "R2": 19, "R3": 20, "R4": 21,
      "R5": 22, "R6": 23, "R7": 24, "R8": 25
    }
  }
}
```

Run lowering and exhaustive symbolic/physical validation with:

```bash
python3 -m tools.pud_operation_generator \
  --only uint8-add \
  --physical-layout uint8-add-layout.json \
  --out build/pud-operation-generator
```

This additionally emits `<profile>.physical.json`. Its primitive operands are
integer local-row IDs, while provenance retains the symbolic names, original
indices, and stages. These IDs are local to a caller-selected execution
context. They are not complete canonical Ramulator addresses or request
fragments; a later resolver-aware adapter must combine them with the selected
Bank, subarray, and explicit `MatRange`.

Alternatively, generate deterministic default designations and lower with:

```bash
python3 -m tools.pud_operation_generator \
  --only uint8-add \
  --use-default-physical-layout \
  --out build/pud-operation-generator
```

For each profile, `--use-default-physical-layout` assigns inputs in existing
input order, then declared constants, then outputs in output order, using
consecutive local rows beginning at zero. It assigns no work rows; the existing
`lower_to_physical()` allocator still chooses all temporary rows. Its default
capacity of 1,024 local rows is the current DDR4/MIMDRAM model default, not a
universal DRAM property.

For INT8 ADD the defaults designate `R0..R7` at rows 17..24; INT8 MUL uses
rows 18..25 because it declares both constants. Old INT8 layouts containing
`R8` or higher are rejected.

The standalone 4-bit and fixed-width integer baselines are:

| Profile | Retained physical primitives | Work peak | Designated rows | Additional temporary rows | Footprint / total peak |
|---|---:|---:|---:|---:|---:|
| `uint4-add` | 21 | 9 | 13 | 5 | 18 |
| `uint4-mul` | 136 | 14 | 13 | 10 | 23 |
| `int4-add` | 26 | 10 | 13 | 6 | 19 |
| `int4-mul` | 148 | 14 | 14 | 10 | 24 |
| `fp4-e2m1-add` | 481 | 16 | 14 | 12 | 26 |
| `fp4-e2m1-mul` | 122 | 11 | 14 | 7 | 21 |
| `uint8-add` | 41 | 13 | 25 | 5 | 30 |
| `uint8-mul` | 592 | 26 | 25 | 18 | 43 |
| `int8-add` | 46 | 14 | 25 | 6 | 31 |
| `int8-mul` | 612 | 26 | 26 | 18 | 44 |

UINT8 ADD and MUL emit 49 and 600 symbolic primitives respectively, and
physical lowering removes eight terminal exports from each. UINT8 MUL's
column-streaming arithmetic remains unchanged and still computes the exact
full product; selecting the byte-wide public result changes only its export
suffix and the lifetime of diagnostic high bits.

Physical lowering removes exactly the input width's terminal exports in every
integer case. Most discarded MUL high bits actually reuse rows during later columns;
the final high bits and ADD bit 8 are likewise not live-outs even when no later
identity reuses their row. Each ADD footprint is unchanged: removing a
designation moves one row into the PuD micro-operation-level temporary-row
count. Counts are for the fixed emitted sequence, not a global optimum over
different arithmetic schedules.

The generated `default-physical-layout.json` uses exactly the same reusable
per-profile `local_row_count`, `inputs`, `constants`, and `outputs` structure
shown above. Passing that file later through `--physical-layout` reproduces the
same fixed designations. Physical artifacts and validation results identify
the layout provenance as `default_generated` or `caller_provided`.

For an editable round trip, first run the default command above, edit only the
designated rows or capacity in its JSON, then reuse it directly:

```bash
python3 -m tools.pud_operation_generator \
  --only uint8-add \
  --physical-layout build/pud-operation-generator/default-physical-layout.json \
  --out build/pud-operation-generator-edited
```

A caller-provided JSON is the actual micro-operation-level local physical-row
placement. The generated layout is only a built-in default placement for easy
validation and use. Both become the same `PhysicalRowLayout` and feed the same
`lower_to_physical()` implementation. Bank, subarray, and `MatRange` selection
remain outside this package, and local row IDs are not complete DRAM addresses.
A future GEMV layout planner may construct the same `PhysicalRowLayout` after
choosing its Bank, subarray, `MatRange`, and operand/result placement; that
planner is not implemented here.

If both physical-layout options are supplied,
`--use-default-physical-layout` takes precedence and `--physical-layout` is
ignored, including its file contents. Without either option, generation
remains symbolic-only.

The default output directory is `build/pud-operation-generator/`, following
the repository convention for untracked generated artifacts.

Every selected profile is checked exhaustively: 4-bit profiles cover all 256
input pairs and 8-bit profiles cover all 65,536 pairs. A successful run reports
`reference/replay PASS`.

The CLI summary includes primitive count, input rows, output rows, and
`temporary rows`. With physical lowering enabled, it reports the retained
physical primitive count alongside the symbolic count, for example:

```text
int8-mul: 612 primitives (physical; 620 symbolic), input rows: 16, output rows: 8, temporary rows: 18, 65,536 pairs, reference/symbolic/physical PASS
```

`temporary rows` counts additional physical rows beyond the designated input,
constant, and output rows. Input rows exclude constants. Without a physical
layout option, the CLI reports symbolic primitives and derives the required
temporary-row count from interval depth, labeling it `required for physical
lowering`; it still emits only symbolic artifacts.

The live Python allocation/program field and serialized allocation metric are
`additional_temporary_rows`. They count **PuD micro-operation-level temporary rows**
beyond the designated input, constant, and output rows; the count does not
include **PuD macro-operation-level temporary rows** holding values across operations.
Symbolic work-row identities and output rows reused during an operation do not
introduce another temporary-row category.

Physical program artifacts use schema version 2 with this metric name.
Regenerate older physical artifacts with the current generator; the reader
rejects schema version 1. Symbolic artifacts and arithmetic are unchanged.
The [GPU-PuD programming-model specification](../../docs/pud/references/gpu-pud-gemv-programming-model.md)
defines the GEMV interface and the two temporary-row ownership scopes.

Each profile produces:

- `<profile>.primitives.txt`: ordered symbolic primitive trace
- `<profile>.rows.json`: input, constant, output, work-row, and cost metadata
- `<profile>.requests.inc`: symbolic C++ request fragment
- `validation.json`: reference and serialized-trace replay results

With either physical-layout option, each profile also gets
`<profile>.physical.json`, and its validation record gains a separately named
`physical_lowering` result.

FP8 ADD also produces `<profile>-domain-counts.csv`.

Rows in `.requests.inc` are symbolic. An integrating simulator or runtime must
map them to legal physical rows or operands. The primitive order must be
preserved because the trace models destructive row semantics.

## Python API

Generate the six GEMV operation requirements without repeating exhaustive
arithmetic validation:

```bash
python3 -m tools.pud_operation_generator.requirements --out build/pud-gemv/generated
```

This emits `pud_operation_requirements.json` and
`pud_operation_requirements.h` from actual physical lowering. Each profile
reports input/output/constant rows, `additional_temporary_rows`, and retained
primitive count. The header exposes the corresponding `PUD_*_TMP_ROWS` values.

`PhysicalRowLayout(..., temporary_rows=(...))` optionally supplies the exact statically
selected PuD micro-operation-level temporary rows. The ordered
list must contain distinct in-range rows disjoint from all designations;
its length must equal `additional_temporary_rows`. Both insufficient and excess
rows are rejected. Without it, existing ascending-row allocation is
unchanged. The optional `temporary_rows` field is retained in physical artifacts
and accepted in caller layout JSON, so validation reproduces the same allocation.
This is static placement, not a runtime allocator.

Copy this directory to another repository root and import it directly:

```python
from pud_operation_generator import (
    build_uint8_add,
    build_uint8_mul,
    build_int8_add,
    build_int8_mul,
    build_e5m2_add,
    build_e5m2_mul,
    build_e4m3_add,
    build_e4m3_mul,
)

program = build_e4m3_mul()
print(len(program.trace))
print(program.inputs)
print(program.outputs["R"])
```

The physical API accepts the same builder or a separately analyzed normalized
program:

```python
from pud_operation_generator import (
    PhysicalRowLayout,
    analyze_physical_lowering,
    execute_physical,
    extract_physical_results,
    lower_to_physical,
    make_default_physical_layout,
)

normalized = analyze_physical_lowering(program)
constant_base = len(program.inputs)
output_base = constant_base + len(program.constants)
layout = PhysicalRowLayout(
    local_row_count=1024,
    inputs={name: row for row, name in enumerate(program.inputs)},
    constants={
        name: constant_base + index
        for index, name in enumerate(program.constants)
    },
    outputs={
        name: output_base + bit
        for bit, name in enumerate(program.outputs["R"])
    },
)
lowered = lower_to_physical(normalized, layout)

# Or use consecutive model-default designations; work rows remain unassigned
# until lower_to_physical() runs.
default_layout = make_default_physical_layout(program)
default_lowered = lower_to_physical(program, default_layout)
```

`execute_physical(lowered, initial_physical_rows, lanes)` accepts and returns
integer-keyed local-row storage. Use
`extract_physical_results(lowered, final_physical_rows)` to read outputs from
their designated result rows.

The included interpreter can execute a generated trace for selected lanes:

```python
from pud_operation_generator import build_int8_add
from pud_operation_generator.core import execute, pack, signed_value, unpack

program = build_int8_add()
a = [-128, -7, 127]
b = [-1, 13, 127]
lanes = len(a)

initial = dict(zip(
    program.inputs,
    pack([value & 0xFF for value in a], 8)
    + pack([value & 0xFF for value in b], 8),
))
initial.update({
    row: (1 << lanes) - 1 if value else 0
    for row, value in program.constants.items()
})

rows = execute(program.trace, initial, lanes)
raw = unpack([rows[row] for row in program.outputs["R"]], lanes)
result = [signed_value(value, 8) for value in raw]
print(result)  # [127, 6, -2]
full_raw = unpack([rows[row] for row in program.taps["full_result"]], lanes)
print([signed_value(value, 9) for value in full_raw])  # [-129, 6, 254]
```

## Optional library comparison

```bash
python3 -m pip install -r tools/pud_operation_generator/requirements-check.txt
python3 -m tools.pud_operation_generator --library-check
```

## Fused dot-product operation and baseline pipeline

The fused dot product is defined in
[`docs/pud/decisions/pud-gemv-gemm-workload.md`](../../docs/pud/decisions/pud-gemv-gemm-workload.md)
("Fused dot-product operation"). It is separate from the fourteen
element-wise profiles above, which are unchanged. It is not yet used by the
GEMV or GEMM generators; the d/u generator uses it only in its opt-in fused
mode (`dot="fused"`, `tools/pud_du_generator`).

| Module | Contents |
|---|---|
| `majgraph.py` | Baseline pipeline: gate circuit -> MAJ3/NOT graph -> MAJ5 substitution -> primitive sequence. `int8_dot_product(d)` and `fp8_dot_product(format, d)` build a whole dot product; `int_add`, `int_multiply`, `accumulate`, `fp8_mul_fixed`, `fixed_to_fp32` build its parts. |
| `amx_fp8_reference.py` | Scalar transcription of the Intel AMX-FP8 pseudocode, used as the FP8 reference. |
| `widening.py`, `widening_fp8.py` | Accumulator widths and the hand-written Builder versions of the same operations (kept for comparison). |
| `widening_fp32.py` | Chained binary32 accumulation with the existing `l4-gradual` adder (comparison only; about 7x slower). |
| `widening_report.py` | Cost tables. |
| `nvfp4_reference.py`, `nvfp4_dot.py`, `nvfp4_report.py` | Exploratory NVFP4 fused dot product as Blackwell Tensor Cores compute it (MMA-Sim GST-FDPA): exact reference, circuits for the baseline pipeline (`nvfp4_block_dot`, `nvfp4_scaled_block`, `nvfp4_gst_fdpa`), and their cost table next to the INT8/FP8 fused operations (`python3 -m tools.pud_operation_generator.nvfp4_report`). Not an accepted modeling decision. |

```python
from tools.pud_operation_generator import majgraph as mg
from tools.pud_operation_generator.fp8 import E4M3
from tools.pud_operation_generator.lowering import lower_to_physical, make_default_physical_layout

builder, _ = mg.compile_circuit(mg.fp8_dot_product(E4M3, 8))   # or mg.int8_dot_product(8)
lowered = lower_to_physical(builder, make_default_physical_layout(builder))
# inputs Q{i}_{bit}, K{i}_{bit}; outputs R0..R31; lowered.additional_temporary_rows
```

`builder` is an ordinary `Builder`, so the existing lowering, physical
replay, and validation apply. `compile_circuit(..., full_adder=False)`,
`rewrite_graph=False`, and `share_inverted=False` switch off the PRADA
full-adder sequence, the graph rewrite, and the shared inverted value.

```bash
python3 -m tools.pud_operation_generator.widening_report      # cost tables
python3 -m pytest tools/pud_operation_generator/tests/test_majgraph.py \
    tools/pud_operation_generator/tests/test_widening.py \
    tools/pud_operation_generator/tests/test_widening_fp8.py \
    tools/pud_operation_generator/tests/test_widening_fp32.py
```

The default 1,024-row layout holds the inputs of up to `d = 32` pairs; pass a
larger `local_row_count` to `make_default_physical_layout` to count rows for
larger `d`.

## Tests

From the Ramulator2 repository root:

```bash
python3 -m unittest discover -s tools/pud_operation_generator/tests -v
```

Or, from inside `tools/pud_operation_generator/`:

```bash
python3 -m unittest discover -s tests -v
```

The tests cover the fourteen-profile public surface, primitive counts, selected
UINT4/INT4 and UINT8/INT8 values, exhaustive full-result and visible-result validation,
column scheduling, discarded-bit corruption detection, serialized replay,
physical lifetime reuse and optimality, both layout CLI paths, and execution
after copying the directory into an isolated temporary repository. Existing
FP8 exhaustive validation and numerical policies are unchanged.

## Primitive semantics

- `RowCopy(src, dst, ...)` preserves the source and copies it to each destination.
- `NOT_COPY(src, dst, ...)` leaves the source and destinations with the inverted value.
- `NOT(row)` inverts a row in place.
- `TRA(a, b, c)` writes the majority of the previous values to all three rows.
- `5RA(a, b, c, d, e)` writes the majority of the previous values to all five rows.

Do not reorder requests or merge distinct symbolic rows without revalidating the
destructive dataflow.
