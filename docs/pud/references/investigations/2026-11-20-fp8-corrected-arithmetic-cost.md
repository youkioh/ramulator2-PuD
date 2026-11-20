# Corrected FP8 ADD/MUL: what correctness costs in PuD primitives

Status: Investigation snapshot, 2026-11-20. Not a decision. No Accepted or
Proposed decision changes its selected arithmetic because of this document.

Source baseline: `5677a69` (branch `feature/pud-energy-e2e`). The variants
are new opt-in code in
[`tools/pud_operation_generator/fp8_corrected.py`](../../../../tools/pud_operation_generator/fp8_corrected.py);
the existing FP8 builders in `fp8.py`, their profile names, artifacts, and
tests are unchanged. The fourteen default profiles' `--use-default-physical-layout`
output tree (61 files) and the `requirements.py` JSON/header were regenerated
before and after the change and are byte-identical (Verified, run).

Evidence labels:

- **Verified (code)**: current source in this repository.
- **Verified (run)**: produced by the code in this branch. Tables come from
  `python3 -m tools.pud_operation_generator.fp8_corrected_report`. The
  attention-like experiment (§6) used a scratch script that is not committed.
- **Recollection**: prior knowledge, not re-read here.
- **Inferred**: reasoning from verified material.

## 1. Question

The existing E4M3/E5M2 ADD and MUL (PRADA-derived, `fp8.py`) are valid only
for normal inputs whose result is normal. They insert an implicit one even when
the exponent field is 0, truncate without guard bits, and wrap the exponent on
underflow and overflow. They also have no NaN/Inf/saturation handling. How many
primitives and temporary rows does it cost to fix each of these, one at a time?

## 2. Level definitions (project exploration choices, recorded here)

Each level includes everything below it. `ftz` and `gradual` are two
alternative branches from `l2` upward.

| Level | Adds | Rounding |
|---|---|---|
| `l0` | existing `fp8.py` builders | truncation, bounded alignment |
| `l1` | Exponent field 0 with fraction 0 is a true zero. Zero is an additive identity, `x + (−x) = +0`, `−0 + −0 = −0`, and a zero operand gives a signed-zero product. Subnormal inputs, underflow, overflow, and NaN/Inf stay outside the contract, as in `l0`. | truncation |
| `l2-ftz` | Subnormal inputs read as zero of the same sign (DAZ). Results below the minimum normal flush to a signed zero (the sign of the unflushed result). No exponent wrap on underflow. | truncation |
| `l2-gradual` | Subnormal inputs and results are handled (gradual underflow). No exponent wrap on underflow. | truncation |
| `l3-*` | Overflow and special values. **E4M3** overflow saturates to ±448 (`S.1111.110`); a raw result that would encode the NaN pattern also saturates. **E5M2** overflow gives ±Inf. Inf ± finite = Inf, Inf + Inf (same sign) = Inf, Inf × nonzero = signed Inf. **NaN policy:** a NaN input, E5M2 `Inf − Inf`, or E5M2 `Inf × 0` produces the canonical `0x7F`. The input NaN payload and sign are not propagated. | truncation |
| `l4-ftz` | `l3-ftz` plus round-to-nearest-even with guard, round, and sticky bits. It rounds at F fraction bits with an unbounded exponent, then flushes results below the minimum normal. | RNE |
| `l4-gradual` | `l3-gradual` plus RNE. Equal to the exact rational result rounded RNE, with the overflow/NaN policy above. | RNE |

Format facts used (Recollection, OCP OFP8 rev. 1.0; consistent with the
encodings already in `fp8.py`): E4M3 has no infinities, its only NaN is
`S.1111.111`, and its maximum is 448. E5M2 is IEEE-like with ±Inf
(`S.11111.00`) and NaNs. The E4M3 saturating choice follows the OFP8
saturating conversion mode. The non-saturating mode would produce NaN, which
`ml_dtypes.float8_e4m3fn` uses. For E5M2, Inf is kept even at truncating
levels, so `l3` is "truncate the significand, overflow → Inf", not IEEE
round-toward-zero.

`l1`..`l3` keep the existing truncating datapath, so only range and
special-value behavior is corrected. Their numerical results still differ
from exact rounding (§5).

## 3. Two datapath families for ADD

- **existing**: `l1`..`l3` reproduce the `fp8.py` ADD structure verbatim and
  only add logic (Verified, code), so every primitive added is attributable to
  a feature. `l4` is the exception: RNE forces the alignment to be rebuilt
  (window F+2, width F+5, sticky). It uses grouped predicates, so the
  existing-family `l3`→`l4` step is net of an alignment saving and
  understates the cost of RNE alone.
- **optimized** (`-opt` profile names): the same semantics on a cheaper adder.
  `l0-opt` is bit-identical to the existing `l0` on all 65,536 pairs, and each
  `lN-opt` is bit-identical to `lN` (Verified, run). This family therefore
  separates the *datapath saving* (`l0` → `l0-opt`) from the *correctness
  cost* (`l0-opt` → `lN-opt`).

MUL has a single family. It follows the `fp8.py` MUL structure for
`l1`/`l2-ftz`/`l3-ftz`; the `gradual` and `l4` levels restructure it.

## 4. Cost (main result)

Verified (run). Counts are the default-layout physical lowering, the
convention of `requirements.py`, of the slides, and of the existing
"E4M3 ADD 22 temp rows / 1,331 primitives": the eight terminal export
RowCopies are removed. "Temp rows" is `additional_temporary_rows`.
"Latency" is the sequential sum of the continuous-time DDR4 PuD primitive
latencies in
[`pud-prada-commands-and-timing.md`](../../decisions/pud-prada-commands-and-timing.md):
RowCopy 50.32 ns + 4 ns per extra destination, MAJ3 54.32, MAJ5 62.32, NOT
81.32, NOT_COPY 85.32. It is an estimate, not a simulation. For `l0` E4M3 ADD
it gives 71.56 µs against the slide-quoted 72.354 µs (S9 p.37, via
[slides requirements](2026-11-20-e2e-attention-requirements-from-slides.md)),
1.1% lower. Inferred: the slide figure includes per-CK rounding and
command-bus effects. Use the ratios.

### 4.1 E4M3

| Op | Level | Datapath | Temp rows | Primitives | vs L0 | RowCopy | NOT | NOT_COPY | MAJ3 | MAJ5 | Latency (µs) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| ADD | l0 | existing | 22 | 1,331 | — | 915 | 46 | 35 | 300 | 35 | 71.56 |
| ADD | l1 | existing | 22 | 1,423 | +92 (+6.9%) | 984 | 46 | 35 | 323 | 35 | 76.28 |
| ADD | l2-ftz | existing | 22 | 1,505 | +174 (+13.1%) | 1045 | 47 | 35 | 343 | 35 | 80.52 |
| ADD | l2-gradual | existing | 22 | 1,500 | +169 (+12.7%) | 1041 | 51 | 34 | 340 | 34 | 80.32 |
| ADD | l3-ftz | existing | 24 | 1,633 | +302 (+22.7%) | 1140 | 49 | 35 | 374 | 35 | 87.15 |
| ADD | l3-gradual | existing | 24 | 1,624 | +293 (+22.0%) | 1133 | 53 | 34 | 370 | 34 | 86.75 |
| ADD | l4-ftz | existing | 26 | 1,805 | +474 (+35.6%) | 1235 | 44 | 56 | 414 | 56 | 96.96 |
| ADD | l4-gradual | existing | 27 | 1,811 | +480 (+36.1%) | 1241 | 48 | 54 | 414 | 54 | 97.28 |
| ADD | l0 | optimized | 13 | 644 | −687 (−51.6%) | 418 | 15 | 35 | 141 | 35 | 35.43 |
| ADD | l1 | optimized | 13 | 706 | −625 (−47.0%) | 464 | 16 | 35 | 156 | 35 | 38.64 |
| ADD | l2-ftz | optimized | 14 | 788 | −543 (−40.8%) | 525 | 17 | 35 | 176 | 35 | 42.88 |
| ADD | l2-gradual | optimized | 18 | 801 | −530 (−39.8%) | 534 | 22 | 34 | 177 | 34 | 43.63 |
| ADD | l3-ftz | optimized | 16 | 916 | −415 (−31.2%) | 620 | 19 | 35 | 207 | 35 | 49.50 |
| ADD | l3-gradual | optimized | 20 | 925 | −406 (−30.5%) | 626 | 24 | 34 | 207 | 34 | 50.06 |
| ADD | l4-ftz | optimized | 24 | 1,375 | +44 (+3.3%) | 912 | 21 | 66 | 310 | 66 | 74.84 |
| ADD | l4-gradual | optimized | 27 | 1,383 | +52 (+3.9%) | 919 | 26 | 64 | 310 | 64 | 75.28 |
| MUL | l0 | existing | 12 | 318 | — | 203 | 4 | 21 | 69 | 21 | 17.62 |
| MUL | l1 | existing | 12 | 330 | +12 (+3.8%) | 212 | 4 | 21 | 72 | 21 | 18.23 |
| MUL | l2-ftz | existing | 12 | 354 | +36 (+11.3%) | 230 | 4 | 21 | 78 | 21 | 19.46 |
| MUL | l2-gradual | existing | 26 | 707 | +389 (+122.3%) | 482 | 19 | 24 | 158 | 24 | 38.18 |
| MUL | l3-ftz | existing | 14 | 482 | +164 (+51.6%) | 325 | 6 | 21 | 109 | 21 | 26.09 |
| MUL | l3-gradual | existing | 28 | 815 | +497 (+156.3%) | 562 | 21 | 24 | 184 | 24 | 43.78 |
| MUL | l4-ftz | existing | 15 | 560 | +242 (+76.1%) | 366 | 10 | 30 | 124 | 30 | 30.70 |
| MUL | l4-gradual | existing | 29 | 1,024 | +706 (+222.0%) | 704 | 23 | 32 | 233 | 32 | 55.00 |

### 4.2 E5M2

| Op | Level | Datapath | Temp rows | Primitives | vs L0 | RowCopy | NOT | NOT_COPY | MAJ3 | MAJ5 | Latency (µs) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| ADD | l0 | existing | 17 | 1,045 | — | 706 | 42 | 33 | 231 | 33 | 56.66 |
| ADD | l1 | existing | 17 | 1,129 | +84 (+8.0%) | 769 | 42 | 33 | 252 | 33 | 60.97 |
| ADD | l2-ftz | existing | 17 | 1,207 | +162 (+15.5%) | 827 | 43 | 33 | 271 | 33 | 65.00 |
| ADD | l2-gradual | existing | 17 | 1,196 | +151 (+14.4%) | 818 | 48 | 32 | 266 | 32 | 64.53 |
| ADD | l3-ftz | existing | 21 | 1,351 | +306 (+29.3%) | 934 | 45 | 33 | 306 | 33 | 72.45 |
| ADD | l3-gradual | existing | 22 | 1,336 | +291 (+27.8%) | 922 | 50 | 32 | 300 | 32 | 71.77 |
| ADD | l4-ftz | existing | 27 | 1,603 | +558 (+53.4%) | 1088 | 42 | 54 | 365 | 54 | 86.43 |
| ADD | l4-gradual | existing | 29 | 1,607 | +562 (+53.8%) | 1092 | 47 | 52 | 364 | 52 | 86.67 |
| ADD | l0 | optimized | 13 | 538 | −507 (−48.5%) | 341 | 16 | 33 | 115 | 33 | 29.90 |
| ADD | l1 | optimized | 13 | 600 | −445 (−42.6%) | 387 | 17 | 33 | 130 | 33 | 33.11 |
| ADD | l2-ftz | optimized | 13 | 678 | −367 (−35.1%) | 445 | 18 | 33 | 149 | 33 | 37.15 |
| ADD | l2-gradual | optimized | 17 | 681 | −364 (−34.8%) | 446 | 24 | 32 | 147 | 32 | 37.42 |
| ADD | l3-ftz | optimized | 17 | 822 | −223 (−21.3%) | 552 | 20 | 33 | 184 | 33 | 44.59 |
| ADD | l3-gradual | optimized | 22 | 821 | −224 (−21.4%) | 550 | 26 | 32 | 181 | 32 | 44.66 |
| ADD | l4-ftz | optimized | 27 | 1,264 | +219 (+21.0%) | 828 | 22 | 66 | 282 | 66 | 69.16 |
| ADD | l4-gradual | optimized | 29 | 1,270 | +225 (+21.5%) | 833 | 28 | 64 | 281 | 64 | 69.54 |
| MUL | l0 | existing | 7 | 326 | — | 215 | 3 | 17 | 74 | 17 | 17.76 |
| MUL | l1 | existing | 7 | 334 | +8 (+2.5%) | 221 | 3 | 17 | 76 | 17 | 18.18 |
| MUL | l2-ftz | existing | 7 | 362 | +36 (+11.0%) | 242 | 3 | 17 | 83 | 17 | 19.61 |
| MUL | l2-gradual | existing | 19 | 585 | +259 (+79.4%) | 397 | 17 | 20 | 131 | 20 | 31.62 |
| MUL | l3-ftz | existing | 12 | 458 | +132 (+40.5%) | 312 | 7 | 17 | 105 | 17 | 24.66 |
| MUL | l3-gradual | existing | 23 | 653 | +327 (+100.3%) | 447 | 19 | 20 | 147 | 20 | 35.17 |
| MUL | l4-ftz | existing | 15 | 520 | +194 (+59.5%) | 341 | 11 | 26 | 116 | 26 | 28.44 |
| MUL | l4-gradual | existing | 24 | 842 | +516 (+158.3%) | 574 | 21 | 28 | 191 | 28 | 45.36 |

### 4.3 Attribution (Verified, run; differences of the rows above)

| Step | E4M3 ADD existing | E4M3 ADD optimized | E5M2 ADD optimized | E4M3 MUL | E5M2 MUL |
|---|---:|---:|---:|---:|---:|
| datapath only (`l0` → `l0-opt`) | — | −687 | −507 | — | — |
| zero (`l0` → `l1`) | +92 | +62 | +62 | +12 | +8 |
| FTZ/DAZ (`l1` → `l2-ftz`) | +82 | +82 | +78 | +24 | +28 |
| gradual (`l1` → `l2-gradual`) | +77 | +95 | +81 | +377 | +251 |
| overflow + specials (`l2` → `l3`, ftz / gradual) | +128 / +124 | +128 / +124 | +144 / +140 | +128 / +108 | +96 / +68 |
| RNE (`l3` → `l4`, ftz / gradual) | +172 / +187 | +459 / +458 | +442 / +449 | +78 / +209 | +62 / +189 |

Inferred reading:

- The existing adder is the costly part, not the corrections. Its
  per-difference alignment case-select and three conditional two's
  complements account for 687 of the 1,331 E4M3 ADD primitives. Even
  `l3-ftz-opt`, the full range and special handling, costs 916, which is 31%
  below today's 1,331.
- For ADD, RNE is the largest single step (≈ +450 at equal datapath quality).
  It widens alignment, signed addition, normalization, and adds a rounding
  incrementer. For MUL, gradual underflow is the largest step: both operands
  are pre-normalized and the result is denormalized.
- Gradual underflow is cheap for ADD (+77..+95, via a sentinel bit that clamps
  normalization at the minimum exponent) but expensive for MUL (+250..+380),
  where FTZ is only +24..+28.

## 5. Verification

All Verified (run):

- **Level references, exhaustive.** All 44 opt-in variants (2 formats ×
  {7 MUL, 7 ADD, 8 ADD-opt}), 65,536 ordered pairs each, go through the same
  path as the existing profile tests: `write_program` serializes the trace,
  `verify()` re-reads it, checks structure and serialized replay, and compares
  with the level reference. Result: 0 mismatches. For `l1`..`l3` the
  reference is a scalar transcription of the datapath; for `l4-*` it is the
  exact rational reference itself.
- **Top level vs exact rational RNE.** `l4-gradual` ADD, ADD-opt, and MUL for
  both formats differ from the independent exact-rational RNE reference on 0
  of 65,536 pairs, including NaN/Inf and signed zeros, with the §2 policy.
  `l4-ftz` also matches its FTZ exact reference with 0 mismatches. No residue
  remains.
- **Exact reference cross-check.** The exact reference was compared with an
  independently written reference from an earlier session (OFP8 decode, RNE
  grid search). They agree on all pairs except the deliberate policy
  differences: E4M3 overflow saturates instead of giving NaN (436 ADD and
  10,120 MUL pairs), and NaN encodings differ (canonical `0x7F` vs any NaN).
  That earlier reference skipped Inf inputs (996 E5M2 pairs per op); the Inf
  rules are covered by unit spot tests. `ml_dtypes` is not installed in this
  environment, so no library comparison was run.
- **Optimized ≡ existing.** `l0-opt` equals the existing `fp8.py` adder on all
  pairs (both formats), and every `lN-opt` equals `lN`.
- **Physical lowering.** Variants lower through `lower_to_physical()` and pass
  symbolic/physical replay, for example with
  `--only fp8-e4m3-add-l3-ftz-opt --use-default-physical-layout`.
- **Tests.** New `tools/pud_operation_generator/tests/test_fp8_corrected.py`
  (10 tests, about 22 s, including the exhaustive checks; no slow marker,
  following the existing exhaustive tests). Full `pytest tools`: 372 passed,
  1 skipped (baseline before the change: 362 passed, 1 skipped).

**Residual error of the truncating levels** (Verified, run). The table counts
pairs whose output differs from exact RNE with gradual underflow, over all
pairs with finite (non-NaN, non-Inf) inputs: 64,516 for E4M3 and 61,504 for
E5M2.

| Format | Op | l0 | l1 | l2-ftz | l2-gradual | l3-ftz | l3-gradual | l4-ftz | l4-gradual |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| E4M3 | ADD | 24.9% | 25.2% | 25.2% | 23.1% | 24.6% | 22.5% | 3.1% | 0 |
| E4M3 | MUL | 49.5% | 46.3% | 46.2% | 37.6% | 31.7% | 23.1% | 14.3% | 0 |
| E5M2 | ADD | 11.0% | 11.0% | 11.0% | 10.6% | 11.0% | 10.6% | 0.6% | 0 |
| E5M2 | MUL | 31.6% | 29.1% | 25.1% | 21.3% | 15.4% | 11.6% | 6.4% | 0 |

`l4-ftz` differs only by the flush. For `l3-gradual` MUL, every difference
is within one code (truncation). `l3-gradual` E4M3 ADD still has 1,272 pairs
off by more than one code. Inferred cause: the inherited datapath has no guard
bit, so the bit the subtrahend loses when shifted by d = 1 is amplified by the
cancellation's left normalization. Only `l4` removes this.

## 6. Effect on one dot-product workload

Convention: one Llama-3.1-8B `(d,u) = (4,8)` row-set issues 32 full-row MUL
and 24 full-row ADD per query
([circuit-change-free gap §5.2](2026-11-20-circuit-change-free-pud-gap.md)).
Rows per row-set use the fixed formula `2 + 8·(44+44+2) + T`, with T the
larger of the ADD and MUL temporary rows
([`pud-fullrow-salp-du-workload.md`](../../decisions/pud-fullrow-salp-du-workload.md)).
All values are Verified (run) arithmetic on §4.

| Format | Level | ADD datapath | ADD | MUL | Primitives / query | vs L0 | Latency / query (µs) | vs L0 | T | Rows |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| E4M3 | l0 | existing | 1,331 | 318 | 42,120 | — | 2,281.2 | — | 22 | 744 |
| E4M3 | l1 | existing | 1,423 | 330 | 44,712 | +6.2% | 2,414.2 | +5.8% | 22 | 744 |
| E4M3 | l2-ftz | existing | 1,505 | 354 | 47,448 | +12.6% | 2,555.3 | +12.0% | 22 | 744 |
| E4M3 | l3-ftz | existing | 1,633 | 482 | 54,616 | +29.7% | 2,926.4 | +28.3% | 24 | 746 |
| E4M3 | l3-gradual | existing | 1,624 | 815 | 65,056 | +54.5% | 3,482.8 | +52.7% | 28 | 750 |
| E4M3 | l4-ftz | existing | 1,805 | 560 | 61,240 | +45.4% | 3,309.5 | +45.1% | 26 | 748 |
| E4M3 | l4-gradual | existing | 1,811 | 1,024 | 76,232 | +81.0% | 4,094.6 | +79.5% | 29 | 751 |
| E4M3 | l0 | optimized | 644 | 318 | 25,632 | −39.1% | 1,414.0 | −38.0% | 13 | 735 |
| E4M3 | l3-ftz | optimized | 916 | 482 | 37,408 | −11.2% | 2,023.0 | −11.3% | 16 | 738 |
| E4M3 | l3-gradual | optimized | 925 | 815 | 48,280 | +14.6% | 2,602.2 | +14.1% | 28 | 750 |
| E4M3 | l4-ftz | optimized | 1,375 | 560 | 50,920 | +20.9% | 2,778.4 | +21.8% | 24 | 746 |
| E4M3 | l4-gradual | optimized | 1,383 | 1,024 | 65,960 | +56.6% | 3,566.7 | +56.4% | 29 | 751 |
| E5M2 | l0 | existing | 1,045 | 326 | 35,512 | — | 1,928.2 | — | 17 | 739 |
| E5M2 | l3-ftz | existing | 1,351 | 458 | 47,080 | +32.6% | 2,527.7 | +31.1% | 21 | 743 |
| E5M2 | l4-gradual | existing | 1,607 | 842 | 65,512 | +84.5% | 3,531.8 | +83.2% | 29 | 751 |
| E5M2 | l0 | optimized | 538 | 326 | 23,344 | −34.3% | 1,286.1 | −33.3% | 13 | 735 |
| E5M2 | l3-ftz | optimized | 822 | 458 | 34,384 | −3.2% | 1,859.2 | −3.6% | 17 | 739 |
| E5M2 | l3-gradual | optimized | 821 | 653 | 40,600 | +14.3% | 2,197.4 | +14.0% | 23 | 745 |
| E5M2 | l4-gradual | optimized | 1,270 | 842 | 57,424 | +61.7% | 3,120.6 | +61.8% | 29 | 751 |

The report CLI prints every level. Rows stay within 744..751 of the 1,024-row
subarray, so the temporary-row growth (at most +7) does not change `(4,8)`
feasibility (Inferred from the formula).

**Attention-like numerical check** (Verified, run, scratch script; 20
trials). Context `S·V` with L = 2,048: softmax of N(0,2²) scores and V ~
N(0,1), both RNE-encoded, then a pairwise FP8 tree of products, using each
level's bit-exact reference tables. The error is measured against the exact
dot product of the encoded inputs.

| Format | Median \|true\| | l0 | l1 | l2-ftz | l2-gradual | l3-ftz | l3-gradual | l4-ftz | l4-gradual |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| E4M3 median \|err\| | 0.065 | 128 | 256 | 0.050 | 0.017 | 0.050 | 0.017 | 0.050 | 0.0087 |
| E5M2 median \|err\| | 0.049 | 0.12 (max Inf) | Inf | 0.019 | 0.017 | 0.019 | 0.017 | 0.011 | 0.014 |

Inferred:

- `l0`/`l1` are meaningless for this workload. In `l1`, zeros are right but
  underflowing products still wrap to huge values.
- `l2` (no wrap) is the step that makes results meaningful.
- In E4M3, 37,120 of 40,960 S values are already 0 after encoding.
- FTZ also loses everything below 2^−6 = 0.0156 in E4M3. That is why E4M3
  FTZ errors are about 3× gradual, while in E5M2 (minimum normal 2^−14) FTZ
  costs little.
- Even exact RNE leaves an error that is a sizable fraction of the result.
  This is FP8-only accumulation, independent of PuD.

## 7. Optimizations applied, and what a smarter design could still save

Applied (Verified, code):

- **Constant folding and cached complements** in all new logic. The existing
  helpers emit a gate even for a constant operand.
- **Grouped alignment** (`-opt`). The unshifted operand uses one predicate
  (`d ≥ 0` or `d ≤ 0`) instead of the existing one AND/OR per difference
  value. This is the main source of the −687.
- **Effective-operation addition** (`-opt`). The smaller operand is XORed
  once with `sA ⊕ sB` and the sum gets one conditional negation. The existing
  datapath uses three conditional two's complements.
- **XOR from the existing full-adder sequence** (RowCopy×3, MAJ3, NOT_COPY,
  MAJ5): 6 primitives instead of the 14 of `bit_xor`.
- **RNE alignment with swap and |d| decode** (`l4-*-opt`). One sticky shifter
  decoded from E-bit |d|. This saves 131 (E4M3) and 80 (E5M2). For the
  truncating levels the swap measured +23 to +58 worse than the second
  shifter it removes, so they keep grouped alignment.
- **Gradual ADD by a sentinel bit.** The minimum-exponent clamp is ORed into
  the magnitude before the existing leading-one detector, so no second
  shifter is needed.
- **Rounding in one incrementer** over `{fraction, exponent}`. Mantissa
  carry-out, subnormal→normal, and E5M2 overflow into the Inf code fall out
  for free.
- **Specials with one combined force flag per field**, and the sign of −0 as
  `MAJ3(sum sign, sA, sB)`.

Further savings not attempted (Inferred estimates):

- 3-input AND/OR as one MAJ5 with two constant rows (`AND3 = MAJ5(a,b,c,0,0)`,
  6 primitives instead of 8). This applies to the NaN/all-ones detectors and
  the reduction trees, ≈ 5–10% of the special and predicate logic.
- MUL gradual: only one operand can be subnormal in a product that does not
  underflow to zero (subnormal × subnormal → 0 in both formats). Normalizing
  one swapped operand instead of both could save part of the +250..+380, at
  the cost of a significand swap.
- Applying the optimized-datapath ideas (shared complements in `select`,
  6-primitive XOR) to MUL saves about 10–20 primitives per MUL.
- Temporary rows come from the fixed emitted order (lifetime coloring, not a
  scheduler). Reordering could lower T, but T is not binding at `(4,8)`.

## 8. Selecting a variant

- CLI: `python3 -m tools.pud_operation_generator --only fp8-e4m3-add-l3-ftz-opt fp8-e4m3-mul-l3-ftz`.
  Default selection is unchanged.
- Python: `CORRECTED_FP8_BUILDERS[name]` or `build_corrected(format, op, level, optimized)`.
  For workload generators, `operation_requirements({**BUILDERS, **fp8_variant_builders("l3-ftz")})`
  in `requirements.py` substitutes the four FP8 profiles under their existing
  names. No workload generator is switched by this change.
- Cost table: `python3 -m tools.pud_operation_generator.fp8_corrected_report [--json]`.

Open (not decided here): which level, if any, the e2e attention workload
should use. Based on §4 and §6, the trade-off is FTZ vs gradual for E4M3 S
values, MUL gradual at +250..+380 primitives, and RNE for ADD at ≈ +450. That
choice is a project modeling decision for the user.
