# FP ADD Predication Cost, Masked-Write Hardware, and Kulisch-Style Accumulation — Investigation

Status: Working investigation (snapshot 2026-12-16)

- This document records exploration. Nothing here is an accepted project
  decision. The alternatives below would change the accepted decisions listed in
  [Decision gates](#15-decision-gates), and adopting them requires user approval
  first.
- Arithmetic facts come from the current generator
  ([`tools/pud_operation_generator/fp8.py`](../../../../tools/pud_operation_generator/fp8.py)).
  Primitive timing comes from the accepted
  [PRADA command and timing decision](../../decisions/pud-prada-commands-and-timing.md).
  GEMV structure comes from the accepted
  [GEMV/GEMM workload decision](../../decisions/pud-gemv-gemm-workload.md).
- Evidence classes used below:
  - **[sim]**: a Ramulator2 run with the canonical DDR4 configuration.
  - **[model]**: the analytic per-primitive CK model. It is validated against
    Ramulator: for serialized chains, simulated = analytic + 1 CK per Request.
  - **[exact]**: a bit-exact functional check by lane-parallel execution.
  - **[hyp]**: a hypothetical primitive or circuit with an assumed cost.
  - **[lit]**: external literature that is not in this repository. Figures
    marked [lit] are the authors' modeled estimates unless stated otherwise.
  - **[est]**: a parametric system-level estimate built on stated assumptions
    (Section 13). It is not a simulation.
- The prototype generators, checkers and simulation harnesses used here are
  in [`experiments/fp_accumulation/`](../../../../experiments/fp_accumulation/). Its README maps scripts to sections. They are
  exploration code: they change neither the generators nor the simulator.

## 1. Current FP ADD and its predication cost

### 1.1 Dataflow

The generator adapts PRADA's Figure 6 flow. Operands are bit-serial: one
element per bitline, bits in rows. Every row operation acts on all lanes, and
every lane has its own exponent. The steps are:

| Stage | Operation |
|---|---|
| ADD.1 | Signed exponent difference `d = eL − eR` (E+1-bit add). Build `2F+3` one-hot predicates: `d>F`, `d=F … −F`, `d<−F`. |
| ADD.2 | `case_select` the aligned significands (`F+2` bits, hidden 1 always set) and the common exponent among the `2F+3` alternatives. Shifts larger than F discard the smaller operand (bounded alignment). |
| ADD.3 | Conditional two's complement of each aligned operand by its sign. |
| ADD.4 | Signed add (`F+3` bits). |
| ADD.5 | Conditional two's complement of the sum by its sign (magnitude). |
| ADD.6 | Leading-one predicates over the magnitude. |
| ADD.7–8 | `case_select` the fraction bits (truncation, no RNE) and the exponent adjustment; add it to the common exponent; mask the exponent with a non-zero flag. |

The ADD has no subnormal, Inf or NaN handling, and the exponent wraps modulo
`2^E`. The repository validation compares it with `fp8_add_reference` on the
pairs whose result fields fit.

### 1.2 Why selection is expensive

`case_select` ANDs each alternative with its predicate and ORs the results.
With the current primitives:

- AND is `MAJ(a,b,0)` and OR is `MAJ(a,b,1)`. TRA/5RA are destructive, so
  every operand is first protected by a RowCopy.
- A multiplexer is not a threshold function, so one 2:1 select needs at
  least three MAJ operations.
- `Builder.select` (2:1 mux) costs 14 primitives per bit, 10 of them RowCopy:
  921 CK ≈ 0.77 µs per bit **[model]**.

### 1.3 Measured cost

One serialized operation on DDR4_2400R **[sim]**:

| Operation | Primitives | Latency | Predication share | Without predication |
|---|---:|---:|---:|---:|
| E2M1 ADD | 481 | 27.3 µs | 48.3 % | 14.1 µs (×1.94 slower with it) |
| E5M2 ADD | 1,045 | 58.2 µs | 65.6 % | 20.0 µs (×2.91) |
| E4M3 ADD | 1,331 | 73.5 µs | 68.9 % | 22.8 µs (×3.22) |
| E5M2 / E4M3 MUL | 326 / 318 | 18.2 / 18.1 µs | ≈0 % | — |

- "Without predication" removes the predication primitives from the simulated
  stream. It is a lower bound, not a functional adder.
- E4M3 breakdown:
  - `case_select` (ADD.2/7/8): ≈50 %, of which ADD.2 is 42 %.
  - Predicate generation: ≈19 %, of which ADD.1 is 14 %.
  - Conditional two's complements: ≈23 %.
  - Integer adds: ≈8 %.
- 696 of the 946 predication primitives are protective RowCopies.
- FP MUL is effectively predicate-free. PRADA Figure 7 handles
  overflow/underflow and zero/Inf with AND/OR masks.

### 1.4 Is predication required by PRADA?

No.

- PRADA §5.3 draws the FP ADD "using if and else statements to avoid the
  complexity in representation".
- The paper specifies behavior: bounded alignment, two's-complement add and
  case-wise normalization. It does not specify a gate-level lowering of the
  branches.
- The one-hot predicate plus `case_select` lowering is the generator's own
  derivation.
  [`tools/pud_operation_generator/README.md`](../../../../tools/pud_operation_generator/README.md)
  cites only the Figure 6 flow, and no accepted decision mandates the lowering.

Some per-lane data-dependent selection is inherent, because lanes have
different exponents under uniform control. Its cost can be reduced in three
ways:

- a different lowering (Sections 2–3);
- new hardware (Section 4);
- a different representation (Kulisch, Sections 5–10 and 12; block or shared
  exponents).

## 2. Mitigations within the current primitives (O1–O3)

All variants are bit-exact against the generated ADD over every input pair
**[exact]**. Latency is **[model]**.

- **O1: MAJ5 reductions.**
  - The generator builds multi-input OR/AND as chains of 2-input MAJ3.
  - O1 uses `OR3 = MAJ5(a,b,c,1,1)` and `AND3 = MAJ5(a,b,c,0,0)`, so each
    5RA step consumes three inputs. This applies to reductions and to the OR
    of `case_select` terms.
- **O2: log-shifter alignment.**
  - Replaces the `2F+3` one-hot predicates and the `(2F+3)`-way
    `case_select` (ADD.1–2).
  - Steps: compute `|d|` and swap once by the sign of `d`. Shift the smaller
    significand through `ceil(log2(F+1))` conditional stages. Stage `i`
    selects between "shift by `2^i`" and "keep", using bit `i` of `|d|`.
    Finally, a saturation mask zeroes the operand when the high bits of
    `|d|` are non-zero.
  - Semantics are unchanged.
- **O3: copy optimization (trace post-pass).**
  - (a) Reuse a dying temporary instead of copying it.
  - (b) Merge copies of the same source into one multi-destination RowCopy
    (`56+5k` CK instead of `61k` CK) within a 16-primitive window. The
    window bounds row pressure.

| | E4M3 ADD | E5M2 ADD |
|---|---:|---:|
| Current | 73.5 µs, peak 30 live rows | 58.2 µs, peak 25 |
| O1+O2+O3 (window 16) | 37.9 µs (−48 %), peak 27 | 34.1 µs (−41 %), peak 26 |
| O1+O2+O3 (unbounded merge) | 33.9 µs (−54 %), peak 257 | 30.5 µs (−48 %), peak 223 |

O3's gain relies on the accepted linear RowCopy destination cost (+5 CK per
destination). Physical limits on simultaneous destinations are unvalidated.

## 3. Restructured FP ADD dataflow (no new hardware)

This dataflow has the same semantics as `_build_fp8_add` (Section 1.1). It
removes most selection instead of making selection cheaper.

| Step | Operation | What it removes |
|---|---|---|
| 1. Compare | `ge = (|L| ≥ |R|)` over the E+F magnitude bits as a carry-only chain `c ← MAJ(a, ¬b, c)`: one TRA per bit, no sum bits. | — |
| 2. Swap | Under `ge`: big/small fraction, big/small exponent, sign of the big operand. | — |
| 3. \|d\| | `e_big − e_small` (E-bit unsigned subtract, always ≥ 0). | signed `d`, `\|d\|` negation |
| 4. Align | In-place log shifter on the small operand's F+1 rows (`F.bit_length()` stages), then saturation. | one-hot predicates, ADD.2 `case_select` |
| 5. Effective op | `eff = sL ⊕ sR`. | — |
| 6. Conditional invert | `X = small ⊕ eff` (only one operand). | one of the two ADD.3 negations |
| 7. Add | `m = big + X + eff` over `F+2` bits. Because `|big| ≥ |small|`, `m ≥ 0` always. | ADD.5 negation |
| 8. Normalize by overwrite | For lead position `L = 0 … F+1` in ascending order, write that case's fraction bits, exponent delta and "zero" flag under `m[L]`. Later (higher) `L` overwrite earlier ones, so the leading one wins. | leading-one predicates, ADD.7/8 `case_select` |
| 9. Exponent | `e_big + delta` (E bits); the zero flag clears exponent and sign. | — |

**Equivalence argument.**

- If the exponents differ, the operand with the larger exponent also has the
  larger magnitude, so the swap matches the reference's alignment direction.
- If the exponents are equal, there is no shift and the sum is commutative.
- `big − trunc(small)` is zero only for exact cancellation. The reference then
  returns sign 0 and exponent 0, which step 9 reproduces.

Measured over every input pair:

- bit-exact against the generated ADD (E4M3 and E5M2: 65,536 pairs each;
  E2M1: 256) **[exact]**;
- the generated ADD itself matches `fp8_add_reference` on all `fields_fit`
  pairs.

With current primitives only, every selection becomes a MAJ mux with one
shared `¬p` per mask, and O3 is applied **[model]**. The optimized trace is
bit-exact over every input pair **[exact]**:

| | E4M3 ADD | E5M2 ADD |
|---|---:|---:|
| Current | 73.5 µs | 58.2 µs |
| O1+O2+O3 | 37.9 µs | 34.1 µs |
| Restructured, no new hardware (+O3) | **29.8 µs (×2.47)** | **26.9 µs (×2.16)** |

So the best measured result with the current primitives is 29.8 / 26.9 µs.

Correction (2026-12-15): an earlier snapshot reported 31.5 / 28.5 µs. That
trace came from a copy-optimization pass whose dead-copy renaming was not
transitive. It mis-renamed rows that the no-hardware emulation writes more than
once, so the optimized trace was not functionally correct; exactness had been
checked only before the pass. With transitive renaming, the optimized trace
is exact and slightly faster. The masked-hardware traces were always checked
after the pass and are unaffected.

## 4. Masked-write hardware **[hyp]**

### 4.1 Primitives

| Primitive | Semantics | Assumed cost |
|---|---|---|
| `LDM(src)` | per-bitline mask latch ← row `src` | 61 CK (RowCopy into the mask row) |
| `LDMN(src)` | mask ← ¬row `src` | 104 CK (NOT_COPY-like) |
| `MCOPY(src,dst)` | `dst ← src` where mask = 1; other lanes keep `dst` | M = 61 / 80 / 100 CK |

- A 2:1 select becomes `RowCopy(no→dst); MCOPY(yes→dst)`. When `no` is a dead
  temporary, it becomes `MCOPY(yes→no)` alone.
- One `LDM` is shared by every bit that uses the same predicate.
- Per bit this costs 61–161 CK instead of 921 CK.
- `MCOPY` has a single destination. A second destination would receive the
  first destination's old value in masked-off lanes.

### 4.2 Circuit sketch and operation

**Rejected: a static latch plus gating in every sense amplifier.** A
conventional BLSA has roughly 9–13 transistors: cross-coupled latch 4,
equalize/precharge 3, column select 2, isolation 2–4. About 10 more per
bitline roughly doubles the SA. It would likely not fit the bitline pitch.

**Proposed: a mask row plus column-selective precharge.**

- **Structure.**
  - One mask row per subarray, at the array edge, made of gain cells
    (2T1C/3T).
  - Each mask cell's storage node gates an extra precharge transistor that
    ties its bitline to VDD/2.
  - The mask is written like any row, so `LDM` is a RowCopy into the mask
    row.
- **`MCOPY(src, dst)` sequence.**
  1. `ACT_s(src)`: the SAs latch `src`.
  2. Disable the BLSAs. This is the existing global control; no per-column SA
     control is needed. Bitlines keep their rail values on C_BL.
  3. Pulse a global MASKPRE. Mask-0 columns are precharged to VDD/2. Mask-1
     columns keep their rail values.
  4. `ACT(dst)` and re-enable the SAs.
     - Mask-1 columns: C_BL ≫ C_cell, so the rail value dominates and is
       written into `dst`.
     - Mask-0 columns: a normal activation that senses and restores the old
       `dst`.
  5. `PRE`.

**Relation to PRADA (§4.1, Figures 4–5).**

- PRADA's NOT already disables the BLSA and precharges the bitline on one
  side. The reference bitline keeps its inverted value while floating.
  PRADA also splits the EQ control into separate BL and BL-bar signals.
- So the floating, SA-disabled state used here is the same state PRADA
  relies on.
- The new element is extending PRADA's split precharge from per-side to
  per-column control.

**Open circuit risks.**

1. **Mixed neighbor states.** Columns in the same subarray are in different
   states: a floating rail next to a precharged column that senses a small
   (~VDD/10) signal. PRADA's precharged and floating bitlines lie in
   different subarrays. PuDGhost reports column-to-column interference in
   PuD on real chips.
2. **Offset cancellation.** Mask-0 columns re-sense the small `dst` signal.
   PRADA requires offset cancellation for such first activations. However,
   OC disturbs bitline voltages, which may corrupt the floating mask-1
   columns.
3. **Layout and supply.** The mask cell needs a VDD/2 supply inside the array
   and breaks the regular array pattern. This is more invasive than
   Ambit's DCC or the migration cells.
4. **Latency.** The extra steps make `MCOPY` longer than a RowCopy. Because
   the sequence resembles NOT_COPY, M = 80–100 CK is the more realistic range.

### 4.3 Comparison with prior cell/array modifications **[lit]**

| Work | Modification | Reported area | Relevance |
|---|---|---|---|
| Ambit (MICRO'17) | few 2T1C DCC rows per subarray | ~1 % of chip (author estimate) | closest structural analogue: special rows |
| Shifting in-DRAM (arXiv 2602.24269, 2026) | migration-cell rows at subarray top/bottom | <1–2 % (inconsistent within the paper) | row-based modification; LTSPICE Monte Carlo shift failure 0.5 % at ±5 % variation, 14 % at ±10 % |
| ELP2IM (HPCA'20) | pseudo-precharge state regulated by the SA; no cell change | small (control) | precedent for non-standard precharge states (global, not per column) |
| pLUTo (MICRO'22) | per-bitline matchline-gated switch: a real masked/conditional copy | GSA 10.2 %, BSA (switch+FF) 16.7 %, GMC (2T1C) 23.1 % of chip | the only per-column masked-write design found; implemented in the SA region |
| DRISA (MICRO'17) | 3T1C cells / SA logic + latch | 1T1C variants quoted as 34–60 %; 3T1C quoted as ~6.8 % "vs 8Gb DRAM" | per-bitline logic is costly; the baseline (chip vs SA, iso-capacity vs iso-area) is not verified because the original paper was not accessible, and the 6.8 % figure conflicts with a ~5× cell area |
| LISA (HPCA'16) | globally controlled isolation transistor per bitline | 0.8 % of die | per-bitline transistors are cheap when control is global |
| MIMDRAM | mat isolation transistors, latches, mat selectors | 1.11 % of chip | mat-granular control is cheap but needs uniform predicates per mat |
| SIMDRAM (ASPLOS'21) | none; if-then-else from MAJ/NOT | — | same approach as the current generator |

**Observations.**

- Area is driven by per-column *state and control*, not by per-bitline
  transistors. LISA and MIMDRAM stay at ~1 % because their control is global.
  pLUTo and DRISA reach 10–60 % because they keep per-column state or logic.
- SA-resident alternatives, derived from pLUTo Table 5 (SA 11.40 mm²; chip
  ≈ 68.7 mm² back-computed from BSA 16.7 %), with match logic dropped because
  the mask comes from a row:
  - switch + flip-flop: ≈ 6.8 mm² ≈ 10 % of chip;
  - switch only (dynamic latch): ≈ 2.3 mm² ≈ 3–4 %.
- The mask-row design would plausibly cost about 1–3 % (estimate), similar to
  Ambit and migration-cell rows. No prior work was found that implements a
  masked write with a mask row and column-selective precharge, so it has no
  circuit precedent.

Feasibility ranking:

1. Mat-level branching: proven, but only for uniform predicates.
2. Mask row + selective precharge: plausible area; needs SPICE-level margin,
   coupling and OC validation.
3. SA-resident switch/latch: 3–10 % of chip.
4. Per-bitline logic: 34–60 %.

### 4.4 Effect on FP ADD

**Replacing only the selects of the current dataflow** **[model]**, with all
new operations at 62 CK:

| | Select part | Total ADD |
|---|---|---|
| E4M3 | 36.7 → 8.8 µs | 73.5 → 45.6 µs (×1.6) |
| E5M2 | 25.7 → 6.8 µs | 58.2 → 39.2 µs |

The gain is far below the per-mux ×7–15 for three reasons:

- Selection is only half of the ADD (Amdahl).
- `case_select` terms are often cheaper than a full mux, because constant-1
  and constant-0 terms are simplified.
- Each case adds an `LDM` and a zero-initialization.
- Predicate decoding and the conditional two's complements, which are
  multiplexers in disguise, remain.

**Restructured dataflow (Section 3) on masked hardware.** All results are
bit-exact over every input pair **[exact]**. Latency is **[model]**, after the
O3 pass:

| | M = 61 CK | M = 80 CK | M = 100 CK | Peak live rows |
|---|---:|---:|---:|---:|
| E4M3 ADD (current 73.5 µs) | 12.4 µs (×5.95) | 13.5 µs (×5.43) | 14.8 µs (×4.98) | 22 |
| E5M2 ADD (current 58.2 µs) | 12.3 µs (×4.74) | 13.3 µs (×4.38) | 14.4 µs (×4.05) | 22 |
| E2M1 ADD (current 27.3 µs) | 5.7 µs (×4.78) | 6.2 µs (×4.43) | 6.6 µs (×4.12) | 15 |

- **Ramulator cross-check (M = 61).** The trace was replayed with
  `MCOPY`/`LDM` issued as RowCopy and `LDMN` as NOT_COPY, which is timing
  only. E4M3: 12.35 µs analytic vs 12.42 µs simulated. E5M2: 12.26 vs
  12.33 µs. The difference is the usual +1 CK per Request. Row identifiers
  were symbolic; the repository's physical lowering was not applied.
- **Attribution for E4M3.**
  - 73.5 → 29.8 µs comes from restructuring alone (Section 3, no new
    hardware).
  - 29.8 → 13.5 µs (M = 80) comes from the masked write, a further ×2.2.
- **Remaining E4M3 time at M = 80.**
  - Normalize 19 %, compare 13 %, swap 13 %, |d| 12 %, significand add 12 %,
    exponent add 12 %, align 10 %.
  - About half is ripple-carry addition or comparison. That is the next
    bottleneck, and it is H3's target (Section 10).

## 5. Review of the original Kulisch superaccumulator proposal

The proposal kept a W-bit carry-save accumulator per bitline. For each
operand, it iterated over exponent values `k`, built `M_k = (E == k)`, masked
the significand and performed a 3:2 CSA only on the `(w_M+1)`-bit slice at
`offset(k)`.

- **Incorrect as stated [exact].**
  - The slice's top carry-out overwrites a pending carry in
    `ACC_Carry[offset+w_M+1]`. E4M3 with 16 operands gives 228/300 wrong sums
    with positive operands only and 300/300 with mixed signs.
  - Two's-complement sign extension must also reach bit W−1, which
    contradicts slice-local updates.
  - Propagating to W−1 makes it correct (0/300).
- **CSA gives no benefit in bit-serial PuD.** Bits are processed serially
  anyway; CSA doubles the accumulator rows and adds a final W-bit addition.
- **Cost scales with |K| = 2^w_E per operand [model].** Corrected variants
  cost E4M3 86–139 µs and E5M2 148–336 µs per operand, versus 72 / 57 µs for
  the current ADD.
- `K_eff` (skipping unused exponents) needs data-dependent control that the
  data-oblivious controller does not have.
- **Other gaps:**
  - subnormal offset: `k=0` must use `offset(1)`;
  - W must include the sign and `ceil(log2 N)` guard bits;
  - E5M2 Inf/NaN and E4M3 NaN handling;
  - an unspecified final rounding mode.

## 6. E2M1 observations

- Accumulating in E2M1 itself is not meaningful.
  - With N=16 uniform random codes, 63 % of exact sums exceed the E2M1
    maximum (6).
  - Even ideal RNE saturating FP4 accumulation is exact in only 2.9 % of
    lanes.
  - The current E2M1 ADD treats 0 and the subnormal 0.5 as normals, which is
    outside its comparison contract.
- E2M1 decodes combinationally to a 4-bit integer in units of 0.5, so a
  fixed-point accumulator needs no exponent loop **[model]**, and the result
  is exact **[exact]**:
  - 8.9 µs per operand (N=128), versus 27.3 µs for E2M1 ADD;
  - a fused decode-multiply-accumulate costs 23.8 µs, versus 34.3 µs for
    MUL+ADD.

## 7. Convert-once Kulisch design

This keeps the numeric idea of Kulisch (exact fixed-point accumulation, one
rounding) and restructures it for the current GEMV dataflow:

1. **Convert, once per element, all lanes in parallel.**
   - FP8 → exact two's-complement fixed point with `W0 = w_M + k_max + 1`
     bits (E4M3 19, E5M2 33).
   - The value is `X = sig << (e'−1)` with `e' = max(e,1)`. It is implemented
     as a `w_E`-stage log shifter whose stage selects are the exponent rows,
     so each bitline shifts by its own exponent with no per-`k` loop.
   - Subnormals are exact. Inf/NaN are masked to zero with a sticky flag.
   - From then on, the exponent is represented only by bit position.
2. **Reduce.** This is the existing IntraMatFirst structure: an LC-MOV + ADD
   halving tree down to H residuals, then a forward GB-MOV fold. The FP ADD
   is replaced by a two's-complement integer ADD whose width grows by one bit
   per level. No alignment, normalization or predication occurs during
   reduction.
3. **Finalize, once per output.**
   - Steps: |x|, a log-stage leading-zero count
     (`field = (W_n − w_M) − lz`), FP8 truncation, FTZ below the minimum
     normal, and saturation above the maximum.
   - Under the current boundary, the host receives the H residuals as W-bit
     integers and finalizes them.
   - The PuD circuit variant costs E4M3 ≈110–130 µs and E5M2 ≈190–215 µs
     **[model]**.

**Correctness.**

- Convert + 16-leaf integer tree + finalize is bit-exact against a scalar
  reference for E4M3 and E5M2 (4,096 random lanes each) **[exact]**.
- The generated GEMV traces (Section 8) reproduce the exact integer sum of the
  PuD MUL products for N = 128, 200 (non-power-of-two) and 1024 (multi-mat)
  **[exact]**.

**Accuracy** versus the exact sum, with values `FP8(N(0,1))` and N=128
(relative error, median / p95):

| | E4M3 | E5M2 |
|---|---|---|
| Current tree | 0.126 / 1.000 | 0.227 / 1.543 |
| Convert-once Kulisch | 0.042 / 0.093 | 0.079 / 0.171 |

The current tree loses small operands outside its bounded alignment window.
Kulisch error comes only from the final FP8 truncation.

## 8. Ramulator evaluation of convert-once Kulisch

**Method.**

- The prototype generator reuses the repository's DDR4 output placement,
  operation lowering, trace format and the canonical configuration in
  [`experiments/pud_gemv_baseline.py`](../../../../experiments/pud_gemv_baseline.py).
- The harness reproduces that runner's controller and reduction cycles exactly
  for the baseline.
- Latency covers the PuD in-memory phase only. As for the baselines, GPU x
  duplication, readout and host residual folding are outside the timing
  boundary. Kulisch residuals are W-bit (24–41 rows) instead of 8.

Reduction phase (after MUL) and total controller time, IntraMatFirst baseline
→ convert-once Kulisch **[sim]**:

| Format | N | M | Reduction | Total | MOV requests | Rows / output / mat |
|---|---:|---:|---|---|---|---|
| E4M3 | 128 | 1 | 394 → 143 µs (×0.36) | ×0.39 | 248 → 615 | 64 → 110 |
| E4M3 | 128 | 16 | 434 → 153 µs (×0.35) | ×0.38 | 3,968 → 9,840 | 64 → 110 |
| E4M3 | 512 | 1 | 625 → 369 µs (×0.59) | ×0.60 | 1,016 → 2,533 | 64 → 116 |
| E4M3 | 512 | 16 | 681 → 383 µs (×0.56) | ×0.58 | | |
| E4M3 | 2048 | 1 | 847 → 401 µs (×0.47) | ×0.48 | 1,040 → 2,614 | 64 → 125 |
| E4M3 | 2048 | 16 | 927 → 419 µs (×0.45) | ×0.46 | | |
| E5M2 | 128 | 1 | 318 → 236 µs (×0.74) | ×0.76 | 248 → 1,049 | 59 → 147 |
| E5M2 | 128 | 16 | 348 → 252 µs (×0.72) | ×0.74 | | |
| E5M2 | 512 | 1 | 518 → 618 µs (×1.19) | ×1.19 | 1,016 → 4,311 | 59 → 153 |
| E5M2 | 512 | 16 | 561 → 641 µs (×1.14) | ×1.14 | | |
| E5M2 | 2048 | 1 | 694 → 666 µs (×0.96) | ×0.96 | 1,040 → 4,434 | 59 → 162 |
| E5M2 | 2048 | 16 | 753 → 695 µs (×0.92) | ×0.92 | | |

Findings:

- E4M3 improves by ×0.35–0.59 in reduction latency. Each tree level replaces
  a 73.5 µs FP ADD with a ≈6–8 µs integer ADD; the convert costs ≈40 µs once.
- Movement becomes the dominant Kulisch cost.
  - One movement Request moves one bit of H = 4 positions, so moving an
    L-element fragment costs `(L/H)·w` Requests.
  - Kulisch moves 19–41 rows instead of 8.
  - Wide early levels (N = 512 in one mat) therefore benefit least.
- E5M2 (W0 = 33) gains only at N = 128 and loses at N = 512.
- Footprint grows from 59–64 to 110–162 rows per output per mat (three W-row
  workspaces), which reduces placement capacity.

## 9. Kulisch with an LNS front end (LogFlex)

- LNS makes MUL a fixed-point add: 3.4 µs, versus 18.1 µs for FP8 MUL
  **[model]**.
- Direct LNS ADD needs a Gaussian-logarithm lookup. In SIMD PuD, a lookup
  becomes a minterm decode plus OR, which is again predication:
  - 202 µs with the paper's LUT sizes;
  - 73.9 µs with reduced LUTs;
  - a direct LNS GEMV tree is ×2.53 of the current tree.
- The hybrid, LNS MUL + linear Kulisch accumulation, reaches ×0.40, about the
  same as FP Kulisch (×0.39). LNS therefore does not remove the FP-accumulation
  problem.

## 10. Hypothetical circuit changes for convert-once Kulisch **[hyp]**

Breakdown of convert-once Kulisch with current primitives (E4M3):

- convert 40.5 µs (RowCopy 65 %, inside multiplexers 34 %);
- integer ADD 6.4 µs per level;
- PuD finalize 118 µs (RowCopy 68 %, multiplexers 56 %);
- movement 67 µs for N=128.

Each new operation is costed as one single-destination RowCopy (61 CK). These
costs and physical feasibility are unvalidated assumptions.

| Change | Targets | E4M3 N=128, host finalize | E5M2 N=128, host finalize |
|---|---|---:|---:|
| none | — | 143 µs (×0.36 vs current tree) | 235 µs (×0.74) |
| H1 non-destructive MAJ/NOT | protective RowCopies | ×0.27 | ×0.56 |
| H2 masked RowCopy (Section 4) | multiplexers | ×0.33 | ×0.69 |
| H3 carry-latch bit-serial add | integer ADD | ×0.29 | ×0.59 |
| H4 row-buffer column shift | movement | ×0.21 | ×0.41 |
| H1+H2+H4 | | ×0.11 | ×0.23 |

- H1 and H2 also accelerate the FP ADD baseline (Section 4.4 for H2), so the
  like-for-like gaps are smaller than shown.
- H4 favors the wider Kulisch data. It assumes a 2^k-column shift in one
  operation. Neighbor-only shifting needs a neighbor-first pairing order and up
  to 31 shifts per row for N=128.
- H1 is the most invasive. Charge sharing destroys the source cells by
  principle, so a non-destructive MAJ needs cell or isolation changes.

## 11. Tree GEMV with the improved FP ADD

**Method.**

- These runs use the same DDR4 IntraMatFirst GEMV traces as Section 8. That
  reduction is the accepted inter-column tree: partial sums move between
  bitlines (LC-MOV) and between mats (GB-MOV), and each tree level runs one
  FP ADD.
- Each FP ADD block is replaced by a variant from Sections 2–4. Everything
  else is unchanged: placement, MUL and movement.
- Masked primitives are issued to Ramulator as timing-only stand-ins:
  `MCOPY`/`LDM` as RowCopy (61 CK) and `LDMN` as NOT_COPY. The MCOPY = 80 and
  100 CK points add `(MCOPY − 61)` CK per `MCOPY` on the critical chain
  analytically.
- Two metrics are reported:
  - *Reduction* is the time after MUL until the residuals are final.
  - *Controller total* is the whole PuD trace, including MUL. MUL is
    unchanged: 18.1 µs at M = 1 and 20.3 µs at M = 16.

Reduction latency in µs and its ratio to the baseline **[sim]**:

| Format | N | M | Baseline | O1+O2+O3 | Restructured, no new HW | Masked, MCOPY = 61 / 80 / 100 CK | Controller total, masked (61) |
|---|---:|---:|---:|---:|---:|---:|---:|
| E4M3 | 128 | 1 | 394 | 217 (×0.55) | 176 (×0.45) | 89 / 95 / 101 (×0.23–0.26) | ×0.26 |
| E4M3 | 128 | 16 | 433 | 235 (×0.54) | 190 (×0.44) | 96 / 102 / 108 (×0.22–0.25) | ×0.26 |
| E4M3 | 512 | 1 | 625 | 376 (×0.60) | 319 (×0.51) | 198 / 206 / 215 (×0.32–0.34) | ×0.34 |
| E4M3 | 512 | 16 | 681 | 403 (×0.59) | 339 (×0.50) | 209 / 217 / 226 (×0.31–0.33) | ×0.33 |
| E4M3 | 2048 | 1 | 847 | 492 (×0.58) | 410 (×0.48) | 237 / 248 / 261 (×0.28–0.31) | ×0.29 |
| E4M3 | 2048 | 16 | 927 | 529 (×0.57) | 438 (×0.47) | 252 / 264 / 276 (×0.27–0.30) | ×0.29 |
| E5M2 | 128 | 1 | 318 | 197 (×0.62) | 161 (×0.51) | 89 / 94 / 99 (×0.28–0.31) | ×0.32 |
| E5M2 | 128 | 16 | 348 | 213 (×0.61) | 174 (×0.50) | 96 / 102 / 107 (×0.28–0.31) | ×0.32 |
| E5M2 | 512 | 1 | 518 | 349 (×0.67) | 299 (×0.58) | 197 / 204 / 212 (×0.38–0.41) | ×0.40 |
| E5M2 | 512 | 16 | 561 | 373 (×0.66) | 318 (×0.57) | 209 / 217 / 224 (×0.37–0.40) | ×0.40 |
| E5M2 | 2048 | 1 | 694 | 453 (×0.65) | 381 (×0.55) | 236 / 246 / 257 (×0.34–0.37) | ×0.36 |
| E5M2 | 2048 | 16 | 753 | 485 (×0.64) | 407 (×0.54) | 252 / 263 / 274 (×0.34–0.36) | ×0.35 |

Findings:

- The tree gains less than one FP ADD gains (×5–6, Section 4.4).
  - Movement and the fold do not change.
  - With the masked ADD, the ADDs on the critical chain explain only about
    40–70 % of the reduction. The rest, mostly movement, is about 30–60 %, and
    its share grows with N.
- Compared with convert-once Kulisch on current primitives (Section 8), the
  masked FP tree is faster: E4M3 N = 128 reduction 89–101 µs versus 143 µs.
  It keeps FP8 tree numerics, which are less accurate (Section 7).
- The restructured no-hardware rows were rerun after the copy-optimization
  correction of Section 3, and the optimized ADD trace is exact.

## 12. Column-internal accumulation

Section 11 keeps the accepted inter-column tree. This section evaluates the
alternative in which each bitline accumulates one output over the whole dot
product. This alternative is not an accepted placement (Section 15).

**Method (prototype layout, not a project decision).**

- Lane `i` holds output `y_i`. For each `j`, row group `A[:, j]` holds
  `A[i, j]` in lane `i`, and `x_j` is replicated in every lane. Both are
  pre-placed. As for the baselines, placement and x duplication are outside
  the timing boundary.
- One Request ranges over the 16 mats of a chip, so a chain has
  16 × 512 = 8,192 lanes per chip. One chain runs per bank.
- Chains:
  - FP: `acc = MUL(A_0, x_0)`, then `acc = ADD(acc, MUL(A_j, x_j))` for
    `j ≥ 1`.
  - Kulisch: `acc += sext(CONVERT(MUL(A_j, x_j)))` with a W-bit accumulator.
    `W = w_mag + 1 + ceil(log2 N)`, which is 26 / 30 for E4M3 and 40 / 44 for
    E5M2 at N = 128 / 2048. The host finalizes the result.
- There is no inter-column movement and no residual fold.
- Timing comes from Ramulator with the canonical configuration. A chain is a
  repeated per-`j` block, so J = 16 and J = 32 were simulated and the per-`j`
  cost was taken from their difference. Linearity was checked.
- Parallelism: 16 banks in parallel add about 10 % over one bank
  (command-bus contention). The chips of a rank receive the same commands and
  overlap fully. A rank therefore advances 8 chips × 8,192 × 16 banks =
  1,048,576 lanes per wave.
- **Masked Kulisch step.**
  - The convert uses the masked log shifter.
  - The two's-complement `+1` of a negative product is fused into the
    accumulate add as its carry-in.
  - The step is bit-exact over all 256 product bytes × 64 random accumulator
    values per W **[exact]**.

Per-`j` cost (MUL + accumulate), µs per `j` **[sim]** (masked: stand-ins plus
analytic MCOPY cost):

| Accumulation | E4M3 | E5M2 |
|---|---:|---:|
| FP, current ADD | 91.6 | 76.4 |
| FP, O1+O2+O3 | 56.0 | 52.3 |
| FP, restructured (no new HW) | 47.9 | 45.1 |
| FP, masked, MCOPY = 61 / 80 / 100 CK | 30.5 / 31.7 / 32.9 | 30.6 / 31.6 / 32.7 |
| Kulisch, current primitives (W range) | 67.0–68.3 | 95.2–96.4 |
| Kulisch, restructured (no new HW) | 54.2–55.3 | 74.4–75.6 |
| Kulisch, masked, MCOPY = 61 CK | 34.0–35.1 | 42.6–43.7 |
| Kulisch, masked, MCOPY = 80 CK | 35.2–36.3 | 44.5–45.6 |
| Kulisch, masked, MCOPY = 100 CK | 36.5–37.6 | 46.4–47.6 |

**Accuracy of sequential FP accumulation** versus the exact sum, with values
`FP8(N(0,1))` and N = 128 (relative error, median / p95) **[exact]**
functional execution of the generated ADD:

| | E4M3 | E5M2 |
|---|---|---|
| Sequential FP (column-internal) | 0.282 / 2.457 | 0.447 / 5.465 |
| Current tree (Section 7) | 0.126 / 1.000 | 0.227 / 1.543 |
| Convert-once Kulisch (Section 7) | 0.042 / 0.093 | 0.079 / 0.171 |

Findings:

- Column-internal accumulation removes movement. Latency is then `N × t_j` per
  wave, with about one million outputs per rank in parallel. It is a
  throughput layout, not a latency layout.
- Sequential FP8 accumulation is the least accurate option. Once the
  accumulator is large, later small products fall outside the bounded
  alignment window and are lost.
- Masked Kulisch is within about 10 % of masked FP for E4M3 (34.0 versus
  30.5 µs per `j`) and is exact up to the final rounding. For E5M2 it costs
  about 40 % more because W is 40–44 bits.
- Without new hardware, the restructured FP chain (47.9 µs) is the fastest.
  Kulisch is then 13–15 % slower for E4M3.

## 13. System-level estimate versus CPU and GPU **[est]**

This section estimates whether the column-internal masked designs can compete
with a host processor on FP8 GEMV. It is a parametric model
(`experiments/fp_accumulation/ridge.py`). Only the DDR4 `t_j` values come from
Ramulator.

**Assumptions.**

- **PuD throughput per device** = lanes × command-bus factor /
  (`t_j` × 1.19). The factor 1.19 is the cost of generating the replicated x
  rows in DRAM with constant RowCopies.

  | Device | Lanes | Command-bus factor | `t_j` (masked Kulisch, E4M3) |
  |---|---:|---:|---|
  | DDR4-2400 rank (1 channel) | 1.05 M | 0.91 (measured: the 16-bank +10 %) | 34.0 µs **[sim]** |
  | GDDR7 x32 device (4 channels) | 1.05 M | 0.95 (assumed) | 36.7 µs (DDR4 × 1.08) |
  | HBM3 8-high stack (16 channels) | 8.4 M | 0.30 (inferred: one row-command bus shared by 64 banks sustains about 19 busy banks) | 35.7 µs (DDR4 × 1.05) |

  - The GDDR7/HBM3 `t_j` values scale the DDR4 value by the ratio of
    per-primitive latency under the accepted timing bindings. They were not
    simulated.
- **Energy** is 0.122 pJ per bit-activation, derived from DDR4 IDD0 and used
  for every standard (±2× uncertain).
  - This gives 116 pJ/MAC for masked Kulisch, 105 for masked FP and 309 for
    the current FP ADD.
  - This is not an accepted energy model.
- **Power.**
  - Background power per device: DDR4 rank 0.4 W, GDDR7 device 0.3 W, HBM3
    stack 2.0 W.
  - Optional power caps per device: 2.4 / 2.5 / 20 W. Results are given
    without a cap ("nocap") and with it ("cap").
  - A PuD system includes a 50 W orchestration host.
- **Comparison systems.** FP8 GEMV is memory-bound, so throughput is taken as
  effective bandwidth × 1 MAC/byte:

  | System | Throughput | Power |
  |---|---:|---:|
  | CPU, 8 × DDR4-2400 channels (80 % of peak) | 123 GMAC/s | 280 W |
  | CPU, 12 × DDR5-4800 channels (80 % of peak) | 369 GMAC/s | 400 W |
  | RTX 5090, GDDR7 (85 % of peak) | 1,523 GMAC/s | 450 W |
  | H100 SXM, HBM3 (85 % of peak) | 2,848 GMAC/s | 600 W |

**Per device, masked Kulisch.** The last column compares with a host reading
the same device at 80 % of its external bandwidth (1 MAC/byte):

| Device | PuD throughput (nocap / cap) | Power | Host reading the same device | PuD / host |
|---|---:|---:|---:|---:|
| DDR4 rank | 23.6 / 17.2 GMAC/s | 3.14 / 2.40 W | 15.4 GMAC/s | ×1.54 / ×1.12 |
| GDDR7 device | 22.8 / 18.9 GMAC/s | 2.95 / 2.50 W | 102 GMAC/s | ×0.22 / ×0.18 |
| HBM3 stack | 59.2 GMAC/s (under the cap) | 8.88 W | 655 GMAC/s | ×0.09 |

- PuD throughput per device is about the same across standards. Primitive
  latencies in ns are nearly equal, and lanes per device are about 1 M. HBM3
  has 8.4 M lanes but can drive only 30 % of them.
- Host throughput scales with external bandwidth per device. PuD leads only
  on DDR4, where that bandwidth is lowest.
- Adding channels or devices scales PuD and host alike, so **the iso-memory
  ratio does not depend on channel count. It depends on the DRAM standard.**
- Iso-memory example: CPU with 8 DDR4 channels and one rank each. PuD reaches
  138–189 GMAC/s, ×1.1–1.5 the CPU's throughput. Including the 50 W host, its
  efficiency is 2.0–2.5 GMAC/J, ×4.5–5.7 the CPU's.

**Ridge ① — iso-memory parity.** This is the largest `t_j` at which PuD
matches a host that reads the same devices:

| Base DRAM | Required `t_j` | Masked Kulisch `t_j` | Gap |
|---|---:|---:|---|
| DDR4 | ≤ 52.2 µs | 34.0 µs | met; the current FP chain (91.6 µs) is not |
| GDDR7 | ≤ 8.2 µs | 36.7 µs | ×4.5 |
| HBM3 | ≤ 3.2 µs (10.8 µs with a command-bus factor of 1.0) | 35.7 µs | ×11 (×3.3) |

So on GDDR7 or HBM3, PuD needs a 4–11× shorter per-`j` operation or relief
from HBM3's shared command bus, for example multi-bank broadcast commands.

**Ridge ② — devices needed to match a fixed system** (masked Kulisch, E4M3,
nocap / cap):

| Target | DDR4 ranks | GDDR7 devices | HBM3 stacks | Devices the target actually has |
|---|---:|---:|---:|---|
| CPU, 8 × DDR4 | 5.2 / 7.1 | 5.4 / 6.5 | 2.1 | 8–16 ranks |
| CPU, 12 × DDR5 | 15.6 / 21.4 | 16.2 / 19.5 | 6.2 | — |
| RTX 5090 | 65 / 89 | 67 / 80 | 26 | 16 GDDR7 devices (PuD ×0.20–0.24) |
| H100 | 121 / 165 | 125 / 150 | 48 | 5 HBM3 stacks (PuD ×0.10) |

**Ridge ③ — energy efficiency.**

- With N devices, system efficiency is
  `N·T_dev / (N·P_dev + P_host)`.
- As N grows, the host's share vanishes and efficiency approaches the
  asymptote `T_dev / P_dev`. P_dev includes background power.
- PuD can beat a target's efficiency only if this asymptote lies above the
  target's efficiency. If it lies below, adding devices never suffices.

| Design (DDR4 rank, nocap) | Dynamic energy | Asymptote `T_dev / P_dev` | Ranks to match CPU 8ch / RTX 5090 / H100 |
|---|---:|---:|---|
| Masked Kulisch | 116 pJ/MAC | 7.5 GMAC/J (≈133 pJ/MAC) | 1.0 / 13 / 27 (cap: 1.4 / 19 / 41) |
| Masked FP | 105 pJ/MAC | 8.3 GMAC/J | 0.9 / 11 / 21 |
| Current FP ADD | 309 pJ/MAC | 2.8 GMAC/J | 3.0 / never / never |

- Reference efficiencies: CPU 8 × DDR4 0.44 GMAC/J, CPU 12 × DDR5
  0.92 GMAC/J, RTX 5090 3.38 GMAC/J, H100 4.75 GMAC/J.
- Other asymptotes for masked Kulisch: GDDR7 7.7 and HBM3 6.7 GMAC/J. The
  devices needed to match efficiency are GDDR7 13–16 versus the RTX 5090, and
  HBM3 14 versus the H100.

**Ridge ④ — latency of a single 4096 × 4096 GEMV** (DDR4, masked Kulisch;
the CPU has the same channel count):

| Channels C | 1 | 2 | 4 | 8 | 16 | 32 | 64 |
|---|---:|---:|---:|---:|---:|---:|---:|
| PuD (ms) | 0.90 | 0.54 | 0.36 | 0.26 | 0.18 | 0.13 | 0.09 |
| CPU (ms) | 1.09 | 0.55 | 0.27 | 0.14 | 0.07 | 0.03 | 0.02 |
| PuD speedup | ×1.21 | ×1.01 | ×0.75 | ×0.53 | ×0.37 | ×0.27 | ×0.19 |

- 4,096 outputs fill only a small part of a rank's 1 M lanes. To use more
  lanes, N is split into S slices whose W-bit partial sums are read out and
  folded by the host.
- Readout then dominates. The best S balances compute against readout, so
  PuD latency scales as 1/√C, while the CPU's scales as 1/C.
- The ridge is about 2 channels. Moving it would require reducing the partial
  sums in DRAM before readout.

**Summary.**

- PuD competes on DDR-class memory with low external bandwidth, for
  throughput workloads with enough independent outputs to fill the lanes.
- Reaching GPU-class throughput needs about 120–165 DDR4 ranks.
- Moving the base DRAM to GDDR7 or HBM3 makes the host much faster while PuD
  stays the same, so it helps only if the per-`j` operation also becomes
  4–11× shorter.

## 14. Fidelity limits and open issues

- **Simulation coverage.**
  - Only DDR4 was simulated: IntraMatFirst trees (Sections 8 and 11) and the
    column-internal chains (Section 12). InterMatFirst, GDDR7/HBM3 and packed
    placements were not.
  - Column-internal per-`j` costs are extrapolated linearly from J = 16 and
    J = 32 chains. Lanes and parallelism assume full rows in all 16 banks.
  - Multi-mat Kulisch traces require whole mats per domain (equal local
    widths). Multi-domain outputs (N > 8,192) were not generated.
  - End-to-end GEMV latency (x duplication, readout of wider residuals, host
    finalization) is not modeled, consistent with the accepted boundary.
- **Masked-write results (Sections 4.4, 11 and 12).**
  - The `MCOPY`/`LDM`/`LDMN` costs are assumptions.
  - Ramulator saw them only as RowCopy/NOT_COPY stand-ins.
  - Physical row allocation was not checked.
  - The circuit in Section 4.2 has no SPICE or silicon validation.
- **System estimate (Section 13).**
  - The GDDR7/HBM3 `t_j` values are scaled from DDR4, not simulated.
  - The HBM3 command-bus factor 0.30 is inferred from timing rules. With
    1.0, the HBM3 PuD/host ratio rises to about ×0.3.
  - Energy per bit-activation (±2×), background power, power caps and tFAW
    are assumptions. No accepted PuD energy model exists.
  - CPU/GPU throughputs assume ideal memory-bound streaming.
  - These items are ordered by how strongly they move the results.
- **Literature.** The [lit] area figures are modeled estimates. The DRISA
  baseline is unverified.
- **Numeric format.** E5M2 range reduction (a per-tensor exponent window) and
  the final output format (FP8 versus wider) are open.

## 15. Decision gates

Adopting any alternative requires explicit decisions that would change
accepted authority:

- **O1, O2 and the restructured dataflow (Section 3)** change the golden FP ADD
  program and its PRADA provenance. They use only existing primitives.
- **O3** conflicts with the
  [physical lowering decision](../../decisions/pud-operation-physical-lowering.md),
  which allows removing only terminal export RowCopies.
- **Convert-once Kulisch** conflicts with the
  [GEMV/GEMM workload decision](../../decisions/pud-gemv-gemm-workload.md)
  ("GEMV composes the existing MUL and ADD"):
  - it changes GEMV numerics (exact accumulation, one truncation);
  - it adds operation profiles (convert, W-bit integer ADD, finalize);
  - it widens residual readout.
- **Column-internal accumulation (Section 12)** is a different GEMV placement
  and reduction structure. The accepted
  [GEMV/GEMM workload decision](../../decisions/pud-gemv-gemm-workload.md)
  defines InterMatFirst/IntraMatFirst inter-column trees. Adopting it requires
  a placement and x-replication decision, and a decision on the readout and
  finalization boundary for W-bit Kulisch results.
- **Energy and system comparison (Section 13)** rely on an energy model that
  is not decided.
- **Masked write (`LDM`/`LDMN`/`MCOPY`) and H1, H3, H4** are new PuD commands
  with new timing. They require reference material, circuit-level validation
  and a new modeling decision.
