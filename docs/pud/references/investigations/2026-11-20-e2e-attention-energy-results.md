# End-to-end PuD attention on DDR4 at capacity-derived batch: latency, energy, and what `k` buys

Investigation date: 2026-11-20, headline revised 2026-11-25, host model
replaced 2026-11-26. Branch `feature/pud-energy-e2e` (Phase 5 of the
[energy/e2e plan](../../plans/completed/pud-energy-e2e-implementation-plan.md)).
This is a results snapshot, not a decision. The modeling choices it relies on
are the three Proposed decisions
([workload](../../decisions/pud-fullrow-salp-du-workload.md) **W**,
[energy](../../decisions/pud-energy-power-model.md) **E**,
[e2e host model](../../decisions/pud-e2e-attention-host-model.md) **H**).

> **Provenance.** Every number, CSV and figure is from `MODEL_VERSION
> attacc-1`: energy default `n_energy_fraction = 0.88` (E §2) and the host
> model of H §5, which follows the AttAcc simulator's layer formulation
> (per host layer `max(compute, memory)`, `MAX_COMPUTE_UTIL = 0.8`,
> `MAX_OFF_MEM_BW_UTIL = 0.85`, layers summed serially) on a CPU device
> (12.288 TFLOPS 16-bit [A], the simulated 8 x 19.2 GB/s memory); the
> host's transfers to and from the PuD DIMMs are simulated in Ramulator2.
> No number here comes from an earlier host model.
>
> **Headline regime (§11).** gpt3-6.7b and llama3.1-8b at the
> capacity-derived batch: every layer's KV cache resident in the 8 one-rank
> 8Gb x8 DIMMs (one per channel), model weights in separate memory, 512 rows
> per subarray (r512 profile, Score and Context in separate subarrays, W
> §10a). llama3.1-70b is excluded at the user's direction (2026-11-25).
>
> **Lighter-load regime (§5–§10).** The slides' batch (W §9 loads
> F1/F4/F16 = 16/64/256 instances per channel) on the 1,024-row v1 profile,
> without a capacity check. At fixed batch the 512- and 1,024-row
> geometries give identical step time and energy (§11.1).

Evidence labels:

- **Verified (run)**: produced by the committed scripts in
  [`experiments/pud_e2e_results/`](../../../../experiments/pud_e2e_results/)
  (CSV in `data/`, figures in `fig/`). Every number in a table is a column of
  those CSVs or a ratio of two.
- **Assumption [A]**: a configurable modeling value (table in §2). Results
  depend on it; §8 and §11.7 vary the ones that could flip a conclusion.
- **Inferred**: reasoning from Verified material.

## 1. Summary

**Headline: capacity-derived batch (§11).** gpt3-6.7b (MHA) and
llama3.1-8b (GQA, `G = 4`), all layers' KV caches resident, weights in
separate memory, 512 rows per subarray, `shared-io` packing (W §10a [P]),
FP8 E4M3. Host costed the AttAcc way (H §5).

| shape | k | best (d,u) | B | PuD step ms | proc step ms (same B) | PuD / proc speed | layer+host GFLOPS/J PuD / proc | DRAM-only (layer) GFLOPS/J PuD / proc |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | 1 | (1,16) | 64 | 11.14 | 8.05 | **0.723** | 6.44 / 7.61 | 40.6 / 52.7 |
| gpt3-6.7b | 4 | (4,4) | 96 | 11.52 | 11.94 | **1.037** | 10.51 / 7.70 | 50.0 / 53.6 |
| gpt3-6.7b | 8 | (4,4) | 96 | 8.88 | 11.94 | **1.344** | 11.71 / 7.70 | 54.2 / 53.6 |
| gpt3-6.7b | 16 | (4,4) | 96 | 8.81 | 11.94 | **1.355** | 11.80 / 7.70 | 55.4 / 53.6 |
| llama3.1-8b | 1 | (1,16) | 256 | 43.53 | 9.01 | **0.207** | 4.64 / 19.23 | 29.4 / 142.1 |
| llama3.1-8b | 4 | (4,4) | 384 | 45.07 | 13.52 | **0.300** | 7.59 / 19.25 | 36.0 / 143.4 |
| llama3.1-8b | 8 | (4,4) | 384 | 34.53 | 13.52 | **0.391** | 8.49 / 19.25 | 39.1 / 143.4 |
| llama3.1-8b | 16 | (4,4) | 384 | 34.22 | 13.52 | **0.395** | 8.55 / 19.25 | 40.0 / 143.4 |

1. **Capacity sets the batch.** The 8 DIMMs hold `B_max` = 64–112
   (gpt3-6.7b) and 256–448 (llama3.1-8b) requests depending on `(d,u)`,
   16–28x the slides' batch; the processor-only horizontal layout holds
   128 / 512. The layout as implemented (one instance per column, rows
   above it unused) would hold only 2–64 / 8–256 (§11.3, §11.4). Verified
   (computed).
2. **`k` matters at capacity.** The best `k >= 8` point delivers 1.88–1.91x
   the throughput of the best `k = 1` point; `k = 8` gets 99% of `k = 16`.
   The best point is the mid-capacity `(4,4)` (`B = 96` / 384): small `d*u`
   holds more requests but is readback-bound, `d*u = 32` steps fastest but
   holds fewer (§11.5). Verified (run).
3. **GPT-3 6.7B: PuD is faster with PAGE-style `k`; GQA is not.** At equal
   batch gpt3-6.7b runs 1.34–1.36x faster than processor-only at `k = 8, 16`
   (8.8 vs 11.9 ms per step at `B = 96`); `k = 4` is at parity (1.04x) and
   `k = 1` slower (0.72x). At the processor's own larger batch (128) PuD
   `k = 16` delivers 1.36x its throughput. llama3.1-8b reaches at most
   0.40x: the partial-sum readback (`G*128*L/d` per query) and input
   writes dominate. Verified (run).
4. **Energy.** Layer+host GFLOPS/J is gpt3 11.80 vs 7.70 (1.53x) (PuD vs processor,
   `k = 16`) and llama3.1-8b 8.55 vs 19.25 (0.44x). The host term is modeled duration x
   assumed power (H §8) and dominates: per channel and step gpt3 `k = 16`
   spends 134 vs 224 mJ of host energy but 36 vs 36 mJ of DRAM energy, so the ratio is essentially the step-time ratio times the assumed power. Without host energy (DRAM incl. the analytical host
   traffic) the GPT-3 ratio is 55.4 vs 53.6 GFLOPS/J (1.03x), llama3.1-8b 40.0 vs 143.4 (0.28x).
5. **Robustness (§11.7, §11.8).** A 10-CK SALP edge penalty leaves GPT-3
   `k >= 8` at 1.23x and pushes `k = 4` below parity; halving or doubling
   the assumed host peak FLOPS moves GPT-3 `k = 16` to 1.33x / 1.36x. INT8, E5M2
   and the corrected FP8 keep every conclusion (§11.8).
6. **Peak power** per DIMM reaches 8.8–9.9 W at `k = 8, 16` (3.5–3.9x the
   IDD7 envelope; no power cap is modeled), 4.3–4.5 W at `k = 1`.
7. **K and V do not need to share a subarray** (§11.6): nothing in DRAM
   couples Score and Context; co-location was a layout convenience.
8. **The limit is host-side data movement without in-DRAM reduction**: at
   the best points readback + writes + host accumulation are 63% (gpt3) and 65% (8B) of the
   step, PuD compute 28–29%.

Model statement (both systems): the host is an EPYC 9335-class CPU device
in AttAcc's formulation attached to the simulated 8-channel DDR4-2400
memory, a hypothetical pairing; transfers to and from the PuD DIMMs are
simulated; weights live in separate memory modeled with the DDR4 channel's
bandwidth and energy constants, identically in both systems; excluded:
transposition cost (ideal), cache coherence of PuD rows, host request-issue
limits, OS costs (§10).

**Lighter-load regime (slides batch, 1,024 rows, §5–§10).** At 16–256
instances per channel, without a capacity check:

- Without DRAM circuit changes (`k = 1`) PuD is slower than processor-only
  for both shapes and every load: 1.28x (GPT-3) / 4.06x (Llama 3.1 8B) the
  simulated processor-only time at F1, 1.32x / 4.7x at F4, 1.38x / 4.8x at
  F16 (§5.1, §5.2).
- PuD compute is 13–25% of the best `k = 1` step; readback, writes and host
  accumulation 46–72% (§5.2).
- `k` gains <= 2% at F1, 1.11–1.14x at F4 and 1.64–1.67x at F16, where the
  GPT-3 GEMV becomes 1.15–1.19x faster than processor-only (`k >= 4`); GQA
  stays >= 2.9x slower (§5.2).
- Energy: PuD layer+host 3.68 vs 13.18 GFLOPS/J (llama3.1-8b F1); the GEMV
  is ahead at F16 `k = 16` (11.05 vs 7.61). Peak 4.3–4.7 W per DIMM at
  `k = 1` (1.72–1.87x IDD7) (§5.3).
- Formats and corrected FP8 change the step by <= 12% and no conclusion
  (§5.4, §5.5).

## 2. Setup and assumptions

Headline (§11): `MIMDRAM_DDR4_8Gb_x8_r512_v1` (512 rows/subarray, Score and
Context in separate subarrays), batch `B = B_max(shape, d, u)` with all
layers resident and weights in separate memory ([U]); otherwise as below.
Lighter-load regime (§5–§10): one DDR4-2400R channel, one 8Gb x8 1-rank DIMM
(`DDR4_PuD_Movement`, `MIMDRAM_DDR4_8Gb_x8_v1`), FRFCFS, Open row, RoBaRaCoCh, `AllBank` refresh,
`write_completion_delay = true`, `pud_subarray_set_max = 16` (`k = 64` with
the ideal flag, labeled `k64-ideal`). One decode step of one attention layer,
phases strictly sequential (H §6). Formats FP8 E4M3 (primary), INT8, FP8 E5M2;
arithmetic L0 = existing restricted-domain FP8 ADD/MUL (no FP8 accuracy is
claimed, W Open issues) or the opt-in corrected `l3-ftz` with the optimized
adder.

| Parameter | Value | Label | Effect |
| --- | --- | --- | --- |
| `C_sys` (channels, one 1-rank DIMM each; `n_inst = B*H_kv/C_sys`) | 8 | [A]; 1 DIMM/ch [U] | 16 instances/channel at W §9 |
| Shapes (H_q, H_kv, G, d_model, L, B) | W §9: gpt3-6.7b, llama3.1-8b (llama3.1-70b excluded, [U] 2026-11-25) | [U] | |
| Loads | F1 = W §9; F4/F16 = batch x4/x16; L8192 | Phase 5 | §5.2 |
| Capacity-derived batch | `B_max(shape, d, u)`, all layers resident (32), `shared-io` packing | [P] W §10a | §11 |
| Model weights | separate memory, not in the PuD DIMMs; analytical read time/energy | [U] | §11 |
| Rows per subarray | 512 (§11) / 1,024 (§5–§10) | [U] / phase 5 | §11.1 |
| Host model | AttAcc layer formulation: per layer `max(compute, memory)`, layers summed serially (H §5) | [U] 2026-11-26 | all |
| `MAX_COMPUTE_UTIL` / `MAX_OFF_MEM_BW_UTIL` | 0.8 / 0.85 | AttAcc `config.py:4-5` | host layers |
| Host peak FLOPS (16-bit; x2 for one-byte data as AttAcc) | 12.288 TFLOPS per socket | [A] | §8, §11.7 |
| Host off-chip bandwidth | `C_sys` x 19.2 GB/s (DDR4-2400) | [P] | host layers, analytical baseline |
| Host caches (AttAcc tile search) | 32 cores, L1 48 KiB, LLC 128 MiB | [A] | FC/MATMUL traffic |
| weights / activations | 1 B / 1 B (AttAcc W8A8) | [A] | host layers |
| `P_idle` / `P_active` per socket | 50 / 150 W | [A] | §8 |
| Energy constants | Micron 8Gb x8 DDR4-2400 IDD maxima (E §2) | [A] | §8 |
| `+0.22E` wordline, `N` = 0.88E, `k` factor `0.496+0.504k` (upper `k`) | E §3–4 | [A] | primary/upper reported |
| I/O energy | 11.3 pJ/bit | [A] | §8 (5.5) |
| SALP local-edge penalty | 0 CK | [A] | §8 (2, 5, 10) |
| Transfer granularity / order | `ideal` / instance order | [P] | §8, §9 |
| Transposition | ideal (0 time, 0 energy) | [U] | limitation |

Processor-only baselines (H §7): *analytical* = (K + V + append + host weight
bytes)/`BW_peak`, no compute; *simulated* = the same host model, K and V
streamed as whole-row RDs over 16 Banks, its Score/Context costed as AttAcc
MATMUL layers whose K/V traffic is the simulated stream. "PuD / proc" ratios
use the simulated baseline unless stated. The modeled host is an EPYC
9335-class CPU device attached to the simulated 8-channel DDR4-2400 memory, a
hypothetical pairing; all DIMM time and energy are simulated; host energy is
modeled duration x assumed power.

## 3. Calibrations (WU5.1)

Verified (run), `python -m experiments.pud_e2e_results.calibrate`.

*Primitive latencies* (single request, no refresh; `k = 1` and `k = 4`
identical at penalty 0): RowCopy 62 CK (1 dst) / 67 CK (2 dst), MAJ3 67,
MAJ5 77, NOT 100, NOT_COPY 105 CK (tCK = 0.833 ns). Program sizes: E4M3 MUL
318 / ADD 1,331 primitives; E5M2 326 / 1,045; INT8 612 / 46; E4M3 `l3-ftz`
MUL 482 / optimized ADD 916.

*Streaming efficiency* (1 MiB, AllBank refresh on):

| Pattern | RD CK/burst | RD efficiency | WR CK/burst |
| --- | --- | --- | --- |
| 16 Banks, whole rows | 4.20 | 0.952 | 4.21 |
| 4 Banks (4 Bank groups) | 4.21 | 0.951 | 4.22 |
| 2 Banks (2 Bank groups) | 4.36 | 0.918 | 4.42 |
| 2 Banks (same Bank group) | 6.32 | 0.633 | 6.34 |
| 1 Bank | 6.68 | 0.599 | 6.80 |
| 2 Banks, 16-burst records, row order | 4.71 | 0.850 | 4.70 |
| 2 Banks, 16-burst records, instance order (d/u pattern) | 5.66 | 0.707 | 6.07 |

Ramulator's best streaming efficiency (0.95 with refresh, 1.00 without) is
above the `eta_mem = 0.85` used for the analytical host phases; one Bank or
one Bank group is bounded by `nCCDL = 6` CK.

*Conventional energy vs closed form*: the plugin's average power of every
stream (without I/O and refresh) is within 0.3% of the datasheet rule
`chips*(VDD*IDD3N + VPP*IPP3N) + util*chips*VDD*(IDD4x-IDD3N)` for whole-row
patterns; the instance-order patterns are 3–5% higher because they add one
ACT/PRE per 16 bursts, which the IDD4 rule does not contain.

## 4. Step-0 integration verification and the frontend fix

- Rebuild at `30d455c`; defaults byte-identical gate (32 GEMV configurations
  + GEMM, against a fresh build of `5677a69`): 289 files compared; the only
  differences are 17 `config.json` files listing the four new default
  controller parameters (`pud_salp_local_edge_penalty 0`,
  `pud_subarray_set_ideal False`, `pud_subarray_set_max 1`,
  `write_completion_delay False`); the N=516 GDDR7/HBM3 failures are the
  expected ones. `pytest tests tools`: 4,085 passed (39.7 min).
  `git diff --check 5677a69..30d455c` clean.
- **Fix (commit `b6adb24`).** The PuDTrace v3 frontend re-appended a rejected
  WR/RD burst to the back of the ready order. With a full controller queue
  the retry rotation phase-locked to the 4-CK service period, so with two
  Bank chains one chain won every freed slot while the other starved; the
  survivor's same-Bank-group RDs then ran at `nCCDL` (a two-Bank whole-row
  stream: 5.17 CK/burst; after the fix 4.18). A rejected burst now keeps its
  turn. Version-1/2 and PuD-request paths are unchanged; the G-ID matrix
  after the fix is identical to before it. Recorded in H §10. All results
  below use the fixed frontend (since `MODEL_VERSION phase5-1`; these results are `attacc-1`).

## 5. Results at the slides batch (lighter-load regime, 1,024 rows)

W §9 loads (F1/F4/F16 = 16/64/256 instances per channel), v1 profile, no
capacity check; the headline capacity-derived results are §11.

### 5.1 Best `k = 1` vs processor-only, and the October slides (F1, FP8 E4M3, L0)

| shape | best (d,u) k=1 | step us | PuD | readback | host acc | writes | other host | proc-only sim us | proc-only analytical us | PuD / proc sim | PuD / proc analytical |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | (1,4) | 1,265 | 169 | 460 | 2 | 115 | 519 | 985 | 875 | 1.28x | 1.45x |
| llama3.1-8b | (1,4) | 3,327 | 677 | 1,840 | 9 | 462 | 340 | 819 | 712 | 4.06x | 4.67x |

The named O10 points at `k = 1`:

| shape | (d,u) k=1 | step us | PuD us | transfers us | vs proc analytical | moved MB (WR+RD) | row-sets (Banks) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | (4,8) | 5,671 | 4,912 | 239 | 6.48x | 3.15 | 2 |
| gpt3-6.7b | (8,4) | 6,293 | 5,531 | 242 | 7.20x | 3.15 | 2 |
| llama3.1-8b | (4,8) | 20,949 | 19,655 | 946 | 29.42x | 12.59 | 2 |
| llama3.1-8b | (8,4) | 23,426 | 22,120 | 958 | 32.90x | 12.59 | 2 |

Comparison with the October deck (O10 p.21–28, [slides report](2026-11-20-e2e-attention-requirements-from-slides.md) §1.4, §4):

- *Data movement.* The simulated WR+RD bytes equal the deck's p.21/p.23
  tables cell by cell (`G*(1/u+1/d)` normalized to one K read; checked in
  `tools/pud_du_generator/test_du.py`). Verified.
- *Time.* The deck's minima (GEMV >= 1.06x, GEMM >= 4.26x processor-only,
  analytical baseline) and our best `k = 1` (1.45x, 4.67x; 1.28x, 4.06x vs
  the simulated baseline) agree in direction, and roughly in size for GEMM.
  The deck's named-point bars (~1.7x E4M3 GEMV `(4,8)`, ~6.8x GEMM) are far
  below ours (6.5x, 29x). Inferred reasons:
  - (a) at `(4,8)` our 16 instances fill only 2 subarrays, so 2 of 16 Banks
    run the serial `4*8` MUL/ADD chain per query, while the deck's
    per-kernel numbers assume the kernel spread over Banks/subarrays;
  - (b) our step includes host phases (QKV, projection, accumulation,
    softmax), refresh and simulated transfers;
  - (c) the deck's PuD kernel latency is per kernel, ours per decode step
    with `G` sequential queries.

  The deck's "PuD-side processing >= 65% of time" holds only at the named
  points (86–94%). At the best points PuD is 13–20%. We did not tune toward
  the deck.

### 5.2 `(d,u) x k`: the headline decomposition

Figures: [`headline-llama3.1-8b.svg`](../../../../experiments/pud_e2e_results/fig/headline-llama3.1-8b.svg)
(best `(d,u)` per `k`, stacked PuD / readback / host accumulation / writes /
other host, beside processor-only), and the full grids
[`grid-llama3.1-8b.svg`](../../../../experiments/pud_e2e_results/fig/grid-llama3.1-8b.svg)
(step time / processor-only for every simulated `(d,u)` and `k`; the other
shape has the same files). Times in µs. "Host acc" is the charged part of
the accumulation layers (their partial-sum reads are the simulated
readback); "other host" is QKV, projection and softmax; in the
processor-only bar the "host accumulation" slice is the charged part of its
Score/Context layers.

**F1 (16 instances, W §9) — llama3.1-8b**

| k | best (d,u) | row-sets | per Bank | step us | PuD | readback | host acc | writes | other host | PuD share | readback+acc+writes share | vs best k=1 | speedup vs proc sim |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| k1-prada | (1,4) | 16 | 1 | 3,327 | 677 | 1,840 | 9 | 462 | 340 | 20% | 69% | 1.00x | 0.246 |
| k2-page-decoder | (1,4) | 8 | 1 | 3,265 | 614 | 1,840 | 9 | 462 | 340 | 19% | 71% | 1.02x | 0.251 |
| k4-page-decoder | (1,4) | 4 | 1 | 3,259 | 608 | 1,840 | 9 | 463 | 340 | 19% | 71% | 1.02x | 0.251 |
| k8-page-decoder | (1,4) | 2 | 1 | 3,354 | 608 | 1,912 | 9 | 487 | 340 | 18% | 72% | 0.99x | 0.244 |
| k16-page-decoder | (1,2) | 2 | 1 | 3,530 | 304 | 1,908 | 9 | 969 | 340 | 9% | 82% | 0.94x | 0.232 |
| k64-ideal | (1,4) | 1 | 1 | 4,630 | 607 | 2,926 | 9 | 749 | 340 | 13% | 80% | 0.72x | 0.177 |

gpt3-6.7b shows the same pattern: the best `k` gain is 1.01x at `k = 4`,
and `k64-ideal` is 0.79x.

**F4 (64 instances; `L = 8192` at 16 instances gives the same numbers within
0.2%) — llama3.1-8b**

| k | best (d,u) | row-sets | per Bank | step us | PuD | readback | host acc | writes | other host | PuD share | readback+acc+writes share | vs best k=1 | speedup vs proc sim |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| k1-prada | (1,16) | 16 | 1 | 10,955 | 2,704 | 7,360 | 34 | 462 | 395 | 25% | 72% | 1.00x | 0.211 |
| k2-page-decoder | (2,4) | 16 | 1 | 10,008 | 4,054 | 3,680 | 34 | 1,846 | 395 | 41% | 56% | 1.09x | 0.231 |
| k4-page-decoder | (2,4) | 8 | 1 | 9,678 | 3,723 | 3,680 | 34 | 1,847 | 395 | 38% | 57% | 1.13x | 0.239 |
| k8-page-decoder | (2,4) | 4 | 1 | 9,639 | 3,684 | 3,679 | 34 | 1,848 | 395 | 38% | 58% | 1.14x | 0.240 |
| k16-page-decoder | (2,2) | 4 | 1 | 9,643 | 1,842 | 3,679 | 34 | 3,693 | 395 | 19% | 77% | 1.14x | 0.240 |
| k64-ideal | (1,2) | 2 | 1 | 12,206 | 304 | 7,625 | 34 | 3,848 | 395 | 2% | 94% | 0.90x | 0.189 |

gpt3-6.7b F4: best `k = 1` `(1,16)` 3,173 µs, best `k = 8` `(2,4)` 2,847 µs
(1.11x; 0.842 of processor-only).

**F16 (256 instances; grid restricted to `d*u <= 16`, `(2,16)`, and
`(4,8)`/`(8,4)` at `k <= 2`, see §10) — llama3.1-8b**

| k | best (d,u) | row-sets | per Bank | step us | PuD | readback | host acc | writes | other host | PuD share | readback+acc+writes share | vs best k=1 | speedup vs proc sim |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| k1-prada | (1,16) | 64 | 4 | 43,526 | 10,750 | 29,440 | 137 | 1,851 | 1,349 | 25% | 72% | 1.00x | 0.207 |
| k2-page-decoder | (4,8) | 16 | 1 | 34,072 | 21,530 | 7,363 | 137 | 3,694 | 1,349 | 63% | 33% | 1.28x | 0.264 |
| k4-page-decoder | (4,4) | 16 | 1 | 27,013 | 10,783 | 7,360 | 137 | 7,384 | 1,349 | 40% | 55% | 1.61x | 0.334 |
| k8-page-decoder | (4,4) | 8 | 1 | 26,170 | 9,939 | 7,360 | 137 | 7,384 | 1,349 | 38% | 57% | 1.66x | 0.344 |
| k16-page-decoder | (4,4) | 4 | 1 | 26,078 | 9,843 | 7,360 | 137 | 7,388 | 1,349 | 38% | 57% | 1.67x | 0.346 |
| k64-ideal | (2,4) | 2 | 1 | 28,932 | 3,681 | 15,748 | 137 | 8,017 | 1,349 | 13% | 83% | 1.50x | 0.311 |

**F16 — gpt3-6.7b (GEMV)**

| k | best (d,u) | row-sets | per Bank | step us | PuD | readback | host acc | writes | other host | PuD share | readback+acc+writes share | vs best k=1 | speedup vs proc sim |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| k1-prada | (1,16) | 64 | 4 | 11,138 | 2,688 | 7,360 | 34 | 466 | 590 | 24% | 71% | 1.00x | 0.723 |
| k2-page-decoder | (4,8) | 16 | 1 | 8,769 | 5,376 | 1,841 | 34 | 927 | 590 | 61% | 32% | 1.27x | 0.918 |
| k4-page-decoder | (4,4) | 16 | 1 | 7,013 | 2,700 | 1,840 | 34 | 1,849 | 590 | 38% | 53% | 1.59x | 1.148 |
| k8-page-decoder | (4,4) | 8 | 1 | 6,799 | 2,484 | 1,840 | 34 | 1,851 | 590 | 37% | 55% | 1.64x | 1.184 |
| k16-page-decoder | (4,4) | 4 | 1 | 6,779 | 2,460 | 1,840 | 34 | 1,855 | 590 | 36% | 55% | 1.64x | 1.187 |
| k64-ideal | (2,4) | 2 | 1 | 7,496 | 920 | 3,937 | 34 | 2,015 | 590 | 12% | 80% | 1.49x | 1.074 |

F16 energy (best `k = 1` / best `k = 16`, `data/grid-e4m3-F16.csv`):
layer+host GFLOPS/J is gpt3 6.44 / **11.05** (processor 7.61) and
llama3.1-8b 4.64 / 8.14 (19.23). The GEMV at `k = 16` uses slightly less
DRAM energy than processor-only (23.7 vs 24.0 mJ per step and channel) and
about 0.64x the host energy (shorter step). At `k = 16` the GQA shape uses
3.9x the processor's DRAM energy.

At F16 every `k = 1` layout needs 4 (`d*u <= 16`) or 2 (`d*u = 32`)
sequential row-sets per Bank, so `k = 1` picks `d = 1`, with 7.4 ms (GEMV) /
29.4 ms (8B) of readback. `k = 2` already allows `(4,8)` with one row-set per
Bank (1.27–1.28x). `k = 4` removes the serialization for `(4,4)`: readback
falls 4x, PuD stays at the `k = 1` level, and the step improves 1.59–1.61x.
`k = 8, 16` add 3–4% (command-bus relief). This is the regime where `k` is the
only source of parallel columns, and where the **GEMV becomes 1.15–1.19x
faster than processor-only** (and 1.45x better in layer+host FLOPS/J at
`k = 16`). For GQA it remains 2.9–3.0x slower. Beyond `k = 16`
(`k64-ideal`) the work packs into 2 Banks: readback and writes rise, and
transfers lose Bank parallelism. The tFAW-window peak per DIMM rises with
`k` (§5.3).

Mechanism (Verified (run) from the grids; Inferred where stated):

- At F1, `R(d,u) = 64/(d*u)` row-sets at `k = 1`. `(1,4)` has exactly one
  row-set per Bank, and its PuD phases run at 0.74 command-bus utilization
  (flagged, H §1). `k = 2..4` halves/quarters the commands of the same work and
  frees the bus (PuD 677 → 608 µs), but cannot reduce readback (`d = 1`
  already) or writes (set by `u`).
- `k >= 8` at F1 places the 16 instances in 1–2 Banks. Transfers slow from
  4.2 to 4.4–6.8 CK/burst (§3, §9), and the PuD phase does not shrink further.
- At F4, `k = 1` must choose between `(1,16)` (one row-set per Bank, readback
  7.4 ms) and `(2,8)`/`(2,4)` (2–4 row-sets per Bank). `k = 2..8` runs
  `(2,4)` with one row-set per Bank: PuD 3.7–4.1 ms and readback halved
  (3.7 ms). Beyond `k = 8` nothing improves. Host-side cost (readback +
  accumulation + writes) is 56–77% of the step at every `k`.
- Readback at `d = 1` is `2*G*128*L` bytes per instance (Score + Context),
  i.e. `G` times the processor's K+V volume. It is the floor of every `d = 1`
  point and the reason GQA (`G = 4`) is much worse than MHA (`G = 1`).
- Host layers (AttAcc): the accumulation layers are memory-bound and hidden
  under their simulated readback except for their output traffic (2–137 µs);
  QKV and projection dominate "other host" (F1: memory-bound, 515 / 324 µs
  for gpt3 / 8B; compute-bound only from llama3.1-8b F16, `B = 256`),
  identical in both systems.

### 5.3 Energy, FLOPS/J, average and peak power (F1)

Energy per step and channel (µJ); FLOPS/J per channel; powers per DIMM.

| shape | config | DRAM uJ | PuD dyn uJ | I/O uJ | backgr uJ | host uJ | proc DRAM uJ | proc host uJ | core GFLOPS/J | layer+host GFLOPS/J | proc layer+host GFLOPS/J | DIMM avg mW | DIMM peak tFAW mW | peak/IDD7 | peak/tFAW env | DIMM peak 1us mW | bus util | max phase util |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | k1-prada (1,4) | 2,496.2 | 262.0 | 948.3 | 593.3 | 21,611.8 | 1,725.4 | 18,470.0 | 6.72 | 3.315 | 3.920 | 1,973 | 4,326 | 1.72 | 3.13 | 3,656 | 0.209 | 0.735 |
| gpt3-6.7b | k4-page-decoder (1,4) | 2,386.3 | 164.5 | 948.3 | 586.3 | 21,523.6 | 1,725.4 | 18,470.0 | 7.03 | 3.341 | 3.920 | 1,910 | 3,862 | 1.54 | 2.80 | 3,585 | 0.136 | 0.242 |
| llama3.1-8b | k1-prada (1,4) | 9,162.0 | 1,048.0 | 3,792.0 | 1,719.0 | 53,918.4 | 1,646.4 | 15,353.1 | 7.32 | 3.677 | 13.181 | 2,754 | 4,695 | 1.87 | 3.40 | 3,669 | 0.317 | 0.739 |
| llama3.1-8b | k4-page-decoder (1,4) | 8,726.3 | 658.2 | 3,792.0 | 1,696.0 | 53,509.1 | 1,646.4 | 15,353.1 | 7.69 | 3.726 | 13.181 | 2,677 | 3,862 | 1.54 | 2.80 | 3,587 | 0.209 | 0.242 |

F4 (best `k = 1` `(1,16)` / best `k = 8` `(2,4)`): layer+host GFLOPS/J is
gpt3 5.56 / 6.66 (proc 6.40) and llama3.1-8b 4.60 / 5.73 (proc 18.60).

- *Scopes.* `core` = simulated DRAM energy; `layer` adds the analytical DRAM
  energy of the host's analytical traffic (weights, activations,
  intermediates); `*_with_host` adds `E_host` (H §8). Host energy is 85–89%
  of the PuD layer+host energy at F1: the host is idle-but-on during the
  longer PuD step (`P_idle/C_sys = 6.25 W` per channel). Host energy is
  modeled duration x assumed power, not measured.
- *`k` scaling.* With the primary rule the PuD dynamic energy of a `k`-set
  request is `0.496+0.504k` times a `k = 1` request (llama3.1-8b PuD dynamic
  1,048 → 658 µJ at `k = 4`). With the linear upper bound it is unchanged.

| shape | config | PuD dyn primary uJ | PuD dyn upper uJ | core GFLOPS/J primary | core GFLOPS/J upper | peak tFAW primary mW | peak tFAW upper mW | CACTI prior-art PuD uJ |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | k2-page-decoder (1,4) | 197.0 | 262.0 | 6.92 | 6.74 | 4,183 | 4,183 | 39.3 |
| gpt3-6.7b | k4-page-decoder (1,4) | 164.5 | 262.0 | 7.03 | 6.75 | 3,862 | 3,862 | 39.3 |
| gpt3-6.7b | k16-page-decoder (1,2) | 140.2 | 262.0 | 6.12 | 5.86 | 3,838 | 6,578 | 39.3 |
| gpt3-6.7b | k64-ideal (1,4) | 536.3 | 1,048.0 | 5.60 | 4.78 | 6,888 | 12,655 | 157.3 |
| llama3.1-8b | k2-page-decoder (1,4) | 788.1 | 1,048.0 | 7.57 | 7.35 | 4,183 | 4,183 | 157.3 |
| llama3.1-8b | k4-page-decoder (1,4) | 658.2 | 1,048.0 | 7.69 | 7.36 | 3,862 | 3,862 | 157.3 |
| llama3.1-8b | k16-page-decoder (1,2) | 560.7 | 1,048.0 | 6.63 | 6.32 | 3,838 | 6,578 | 157.3 |
| llama3.1-8b | k64-ideal (1,4) | 2,145.4 | 4,192.2 | 6.02 | 5.08 | 6,888 | 12,655 | 629.3 |

- *Prior-art comparison.* The CACTI-constant (pLUTo) total for the PuD
  requests of llama3.1-8b F1 `k = 1` is 157 µJ, vs the plugin's 1,048 µJ PuD
  dynamic (6.7x, the known IDD-vs-CACTI gap, E §9). PuD dynamic energy is
  11% of DRAM energy here.
- *Peak power.* At `k = 1` the tFAW-window peak per DIMM is 4.3–4.7 W
  (1.72–1.87x IDD7, 3.1–3.4x the tFAW envelope). The processor-only baseline
  also exceeds IDD7 in its read streams, because the peak includes I/O energy
  (`E_IO = 5.79 nJ/burst`), which the IDD envelopes exclude. At F16 `k = 16`
  the peak is 7.1 W (2.8x IDD7). No power cap is modeled (E §1).

### 5.4 Corrected FP8 (opt-in `l3-ftz`, optimized adder) vs L0

| shape | k | L0 best (d,u) us | l3-ftz best (d,u) us | step ratio | PuD time ratio | DRAM energy ratio |
| --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | 1 | (1,4) 1,265 | (1,4) 1,346 | 1.06x | 1.47x | 1.07x |
| gpt3-6.7b | 4 | (1,4) 1,249 | (1,4) 1,322 | 1.06x | 1.48x | 1.05x |
| gpt3-6.7b | 16 | (1,2) 1,318 | (1,2) 1,354 | 1.03x | 1.48x | 1.03x |
| llama3.1-8b | 1 | (1,4) 3,327 | (1,4) 3,649 | 1.10x | 1.48x | 1.08x |
| llama3.1-8b | 4 | (1,4) 3,259 | (1,4) 3,551 | 1.09x | 1.48x | 1.06x |
| llama3.1-8b | 16 | (1,2) 3,530 | (1,2) 3,675 | 1.04x | 1.48x | 1.04x |

llama3.1-8b F4:

| shape | k | L0 best (d,u) us | l3-ftz best (d,u) us | step ratio | PuD time ratio | DRAM energy ratio |
| --- | --- | --- | --- | --- | --- | --- |
| llama3.1-8b | 1 | (1,16) 10,955 | (1,16) 12,233 | 1.12x | 1.47x | 1.09x |
| llama3.1-8b | 4 | (2,4) 9,678 | (2,4) 9,500 | 0.98x | 0.95x | 0.98x |
| llama3.1-8b | 16 | (2,2) 9,643 | (2,2) 9,554 | 0.99x | 0.95x | 0.99x |

At `d = 1` the programs contain only MULs, so the corrected MUL (482 vs 318
primitives) sets the 1.47x PuD time. The corrected optimized ADD is cheaper
than L0's (916 vs 1,331), so `d > 1` points are relatively favored (F4
`k >= 4`: 0.98–0.99x). Correct FP8 arithmetic changes the step by 2–12% and
no conclusion.

### 5.5 Formats (F1; best `k = 1` / best overall, step µs)

| shape | E4M3 L0: best k=1 / best overall (us) | INT8: best k=1 / best overall (us) | E5M2 L0: best k=1 / best overall (us) | E4M3 l3-ftz: best k=1 / best overall (us) |
| --- | --- | --- | --- | --- |
| gpt3-6.7b | (1,4) 1,265 / k4 (1,4) 1,249 | (2,2) 1,333 / k4 (2,2) 1,298 | (1,4) 1,266 / k4 (1,4) 1,250 | (1,4) 1,346 / k4 (1,4) 1,322 |
| llama3.1-8b | (1,4) 3,327 / k4 (1,4) 3,259 | (2,2) 3,599 / k4 (2,2) 3,452 | (1,4) 3,332 / k4 (1,4) 3,264 | (1,4) 3,649 / k4 (1,4) 3,551 |

INT8's bit-serial MUL is 612 primitives (E4M3 318), so its optimum uses
`d = 2` (cheap 46-primitive ADD) and pays more PuD and readback time: at F1
it is 5–8% slower than E4M3. The host model charges every format the same
(AttAcc's one-byte data type).

### 5.6 Host terms and a supporting check

Charged host time per step at the best `k = 1` points (F1, µs):

| shape | best (d,u) k=1 | PuD QKV+proj | PuD accumulation (charged) | PuD softmax | proc QKV+proj | proc dot products (charged) | proc softmax |
| --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | (1,4) | 515 | 2 | 4 | 515 | 4 | 4 |
| llama3.1-8b | (1,4) | 324 | 9 | 16 | 324 | 17 | 16 |

Supporting check (not a model input): the host-kernel measurements on this
machine's EPYC 9335 ([methodology report](2026-11-24-host-compute-measurement-methodology.md),
`experiments/host_kernels/`, incl. 3,072-instance phases) show that the
accumulation, softmax and processor-only dot-product kernels are
memory-bound at the modeled DDR4 bandwidth, as AttAcc's formula also finds
for these layers here.

## 6. Validations (slides batch)

- **V1 (row-set weak scaling)**, llama3.1-8b `(4,8)` `k = 1`, 8 instances per
  row-set, 1→16 row-sets on distinct Banks: PuD time 19,643 / 19,655 /
  19,674 / 19,875 / 21,533 µs for 1/2/4/8/16 row-sets (+1.2% at 8, +9.6% at
  16). Max phase bus utilization is 0.12 / 0.21 / 0.27 / 0.39 / 0.72.
  Per-Bank independence holds to 8 Banks; at 16 the command bus (0.72) costs
  9.6%. Figure [`v1-v4-scaling.svg`](../../../../experiments/pud_e2e_results/fig/v1-v4-scaling.svg).
- **V2 (multi-channel)** is not run: the DDR4 d/u binding has one channel by
  construction (`MIMDRAM_DDR4_8Gb_x8_v1`, Channel 0), the simulator shares no
  resource across channels, and the scale-down rule multiplies one channel
  (H §1). Argued, not measured.
- **V4 (units per DIMM / sequence length)**: beyond 16 row-sets the PuD time
  is linear in sequential row-sets per Bank (32 and 64 row-sets: 1.99x and
  3.98x the 16-row-set time). Transfers are linear in bytes once >= 4 Banks
  are used. `L = 4096/8192/16384` at 16 instances equals 32/64/128 instances
  within 0.8% (21,431 vs 21,432 µs; 23,061 vs 23,070; 27,594 vs 27,803). The
  `(1,4)` series at 16/64/256 instances: 3.33 / 12.33 / 49.05 ms (3.71x,
  3.98x per 4x).
- **V5 (refresh)**: refresh adds 4.7% (`(1,4)` k1), 4.8% (`(4,8)` k1) and
  5.1% (F4 `(1,4)` k4) to the step, and 4–14% to DRAM energy (426–2,685
  REFab per step). NoRefresh would bias ms-scale e2e results; refresh stays
  on.
- **V6 (bus utilization)** is in every CSV row (`bus.utilization`,
  `bus.max_phase_utilization`, `bus.flagged`). Every `k = 1` point with 16
  busy Banks has PuD phases at 0.72–0.74 (flagged: outside the
  per-Bank-independence regime, consistent with V1).
- **Cross-check (H §6)**: simulated/phase-sum ratio 1.02–1.04 at the best
  `k = 1` points; achieved transfer efficiency vs `BW_peak` 0.949.
- **AttAcc port**: `tools/pud_du_generator/test_e2e.py` pins the host-layer
  formula and tile search to values produced by AttAcc's own `xPU` code
  (c600051) for the decode shapes used here.

## 7. Where the problems are (slides batch; see §11 for the capacity-derived batch)

Without circuit changes (`k = 1`, full-row PRADA):

1. **No in-DRAM reduction makes the host read back more than a processor
   reads.** Read-back volume is `G*(1/d_s+1/d_c)/2` of K+V. Small `d` keeps
   PuD fast but multiplies readback; large `d` shrinks readback, but the
   serial full-row ADD chain (E4M3 ADD = 1,331 primitives, ~70 µs)
   dominates. For GQA (`G = 4`) no `(d,u)` reaches processor-only time.
   For MHA the best `k = 1` point is 1.28x (F1), 1.32x (F4) and 1.38x (F16)
   slower.
2. **Input replication writes** (`128*L/u` per query) are the second host
   term. Large `u` lowers writes, but lengthens each column's serial chain.
3. **Full-row granularity wastes Banks at realistic per-channel loads.** With
   16 instances and `(4,8)`, the whole step fits 2 subarrays: 2 of 16 Banks
   compute, and transfers to 2 Banks run at 5.6–6.1 CK/burst.
4. **The command bus** is 74% busy when 16 Banks run PuD (V1), so Bank
   parallelism beyond 8 already costs ~10%.
5. **Host energy and background** dominate energy, because the PuD step is
   longer than the processor-only step. DRAM I/O of the readback is the
   largest DRAM term.
6. **Peak power** of PuD phases exceeds the IDD7 envelope by 1.7–1.9x per
   DIMM (tFAW window), with no activation-window limit for PuD ACTs.

What PAGE-style `k` (decoder-only change) buys:

7. **Nothing at the W §9 load** (<= 2%): 16 Banks already provide the
   row-set parallelism, and `k >= 8` hurts by concentrating transfers on 1–2
   Banks.
8. **Up to 1.14x when row-sets exceed the Banks** (4x load or `L = 8192`):
   `k` keeps `d = 2` in one row-set per Bank, halving readback. At 16x load
   (256 instances) the gain is 1.64–1.67x and makes the MHA GEMV faster than
   processor-only (1.19x at `k = 16`). It saturates at `k = 8`.
9. Even with `k`, GQA PuD stays 4.2x (F4) and 2.9x (F16) slower than
   processor-only (llama3.1-8b). The `k` gain at F4 shrinks with a 10-CK SALP
   penalty (1.13x → 0.99x at `k = 4`).
10. **`k` raises peak power** where it helps most (F16 `k = 16`: 7.1 W per
    DIMM, 2.8x IDD7). The timing model does not enforce this.

## 8. Sensitivities (slides batch; capacity-derived batch: §11.7)

Verified (run), `data/sensitivity.csv`, llama3.1-8b at the best points: step
change vs default / speedup vs processor-only (sim). Host parameters apply to
both systems.

| parameter | F1 k1 (1,4) | F1 k4 (1,4) | F4 k1 (1,16) | F4 k4 (2,4) |
| --- | --- | --- | --- | --- |
| default step us / speedup | 3,327 / 0.246 | 3,259 / 0.251 | 10,955 / 0.211 | 9,678 / 0.239 |
| host_power=25/75 | +0.0% / 0.246 | +0.0% / 0.251 | +0.0% / 0.211 | +0.0% / 0.239 |
| host_power=100/300 | +0.0% / 0.246 | +0.0% / 0.251 | +0.0% / 0.211 | +0.0% / 0.239 |
| peak_tflops=6.144 | +0.0% / 0.246 | +0.0% / 0.251 | +1.9% / 0.226 | +2.2% / 0.255 |
| peak_tflops=24.576 | +0.0% / 0.246 | +0.0% / 0.251 | +0.0% / 0.211 | +0.0% / 0.239 |
| io_energy_pj_per_bit=5.5 | +0.0% / 0.246 | +0.0% / 0.251 | +0.0% / 0.211 | +0.0% / 0.239 |
| transfer_granularity=row_burst | +1.7% / 0.242 | +2.1% / 0.246 | +2.1% / 0.207 | +2.4% / 0.233 |
| transfer_order=row | +0.0% / 0.246 | +0.0% / 0.251 | -0.1% / 0.211 | -0.0% / 0.239 |
| salp_penalty=2 | - | +1.4% / 0.248 | - | +2.9% / 0.232 |
| salp_penalty=5 | - | +3.6% / 0.242 | - | +6.9% / 0.223 |
| salp_penalty=10 | - | +7.3% / 0.234 | - | +14.0% / 0.209 |

- *Host peak FLOPS* (0.5x / 2x of 12.288 TFLOPS): no effect at F1 or at 2x
  (QKV and projection are memory-bound at `B <= 64`); at 0.5x the F4
  (`B = 64`) QKV/projection layers become compute-bound (+1.9–2.2%), more so
  in the shorter processor-only step, so the speedup rises slightly.
- *Host power* changes only energy. The layer+host GFLOPS/J ratio PuD/proc
  stays 0.27–0.28 across 25/75–100/300 W (F1 `k = 1`).
- *Transfer granularity* (`row_burst`) costs 1.7–2.4%; *row-order* transfers
  change the best points by <= 0.1% (§9).
- *SALP local-edge penalty* 2 / 5 / 10 CK: +1.4–2.9% / +3.6–6.9% / +7.3–14.0%.

No sensitivity in this set makes PuD faster than processor-only for
llama3.1-8b or turns the F1 `k` gain into more than 2%.

## 9. The slow few-Bank transfers (Phase-3/4 observation)

Command traces of llama3.1-8b `(4,8)` `k = 1` (2 row-sets on Banks 0 and 1,
different Bank groups) and the §3 streams give:

1. **Admission artifact (fixed, §4).** Two-Bank whole-row streams ran at
   5.17 CK/burst because one chain starved; they now run at 4.18 (4.36 with
   refresh).
2. **Modeled DDR4 timing (kept).** In the d/u traces each 8 KiB row holds the
   columns of 8 instances. The writer emits records in instance order
   (H §10), so each row is opened 8 times, for 16 bursts each, and a record
   ends only when all its bursts complete. With 2 Banks switching rows
   together, `tRP + tRCD` (+ `tWR` for writes) is exposed every 32 bursts:
   5.59 (RD) and 6.06 (WR) CK/burst in the e2e run. Row-sorted records give
   4.71–4.75. With one Bank (`k >= 8` at F1) every burst is same-Bank-group
   (`nCCDL = 6`): 6.7–7.4 CK/burst. With >= 4 Banks the switches overlap:
   4.21–4.23.
3. **Effect on the results** (`data/order-row.csv`, llama3.1-8b, F1 and F4,
   `k <= 16`, 190 points). Row order leaves every best `(d,u)` per `k`
   unchanged, and changes the best step times by at most 0.06%. It helps
   only points whose transfers use 1–2 Banks: up to −8.6% (F4 `(1,16)`
   `k = 16`). The 2-Bank named point `(4,8)` `k = 1` loses its row-switch
   penalty: transfers fall from 946 to 772 µs of a 21 ms step. No point gets
   slower by more than 0.05%. The instance order remains the default.

## 10. Limitations

- **FP8 restricted domain (L0)**: no FP8 accuracy is claimed; timing and
  energy are data-independent. The corrected `l3-ftz` series bounds the cost
  of correctness (2–9% on the step).
- **Energy constants**: datasheet IDD maxima, the DDR3-era `+0.22E` rule, the
  SALP split for `k`, and `E_IO` of unknown provenance. PuD dynamic energy is
  ~6.7x the CACTI-based prior-art estimate. Envelopes exclude I/O.
- **No power cap and no tFAW for PuD ACTs**: the reported peaks are not
  enforced.
- **Analytical host (AttAcc formulation, H §5)**: one `max(compute,
  memory)` per layer with AttAcc's 0.8 / 0.85 utilization constants, an
  assumed CPU peak (12.288 TFLOPS 16-bit, doubled for one-byte data as
  AttAcc does, although Zen 5 has no FP8 arithmetic) and the simulated DDR4
  bandwidth. Not modeled: CPU transposition (ideal), cache coherence/flushes
  of PuD rows, PuD-row memory mapping (cacheability), host request-issue
  limits, OS/driver costs, cross-phase pipelining.
- **Single channel, one rank**: system numbers use the `C_sys = 8`
  multiplication rule (H §1); ranks per channel are not evaluated.
- **Ideal transposition** (0 time/energy) and ideal transfer volume.
- **`k` timing/energy**: same-offset activation timing equals `k = 1` at
  penalty 0, and the energy factor is an assumption. `k64-ideal` exceeds the
  admitted PAGE range.
- **Loads beyond W §9** are modeled as larger batches with full-size weight
  phases; the cross-slice projection gather is excluded (H §5).
- **Capacity (§5–§10)**: the slides-batch results do not check capacity;
  §11 does, with the `shared-io` packing and the column-granular placement
  of W §10a (both [P]) and layer counts [A].
- **F16 grid restriction**: at 256 instances the simulations of `d*u >= 32`
  need 10–30 GB each. The F16 grid covers `d*u <= 16`, `(2,16)`, and
  `(4,8)`/`(8,4)` at `k <= 2`. Before this regeneration, the H §6a predictor
  (under an earlier host model) checked the excluded points. It placed `(4,8)` and
  `(8,4)` *below* the simulated best at `k = 2` and within 4% at `k = 1`, so
  they were added. Simulated, `(4,8)` is the new F16 `k = 2` best for every
  shape, 1.04x faster than `(2,16)`. That `k = 2` cell of the phase-5
  report was therefore not the optimum; the `k >= 4` conclusions are
  unaffected. The other `d*u >= 32` points the predictor checked
  (`(16,2)`, `(4,16)`, `(8,8)` at `k = 1, 4, 16`; `(4,8)`, `(8,4)` at
  `k >= 4`) are predicted >= 10% slower than the best; the predictor is not
  a simulation, so this restriction remains an assumption.

## 11. Capacity-derived evaluation (headline; 2026-11-25)

> **Provenance of this section.** Geometry: r512 profile
> (`MIMDRAM_DDR4_8Gb_x8_r512_v1`, 512 rows/subarray, 128 subarrays/Bank,
> 8Gb x8, one rank, 8 GiB/DIMM), Score and Context in separate subarrays
> (W §10a). Model `attacc-1` (host costed the AttAcc way, H §5),
> E4M3 L0 unless stated, refresh on. Capacity: `shared-io` packing, all
> layers resident; model weights live in separate memory, so the PuD DIMMs
> hold KV caches only ([U] 2026-11-25). Shapes: gpt3-6.7b and llama3.1-8b
> (llama3.1-70b is excluded at the user's direction, 2026-11-25). §5–§10 are
> the slides-batch (lighter-load), 1,024-row results; they are not mixed into
> the tables of this section except where a row is labelled "1,024".

### 11.0 What the slides-batch results (§5–§10) did and did not account for

- The batch was taken from the slides (W §9), not from memory capacity, and
  the simulated channel held one layer only: 16 instances = `B*H_kv/C_sys`
  (request, KV head) pairs of the layer being computed. The other 31
  layers' KV caches were not stored anywhere in the simulated DIMM and no
  capacity check existed. F4/F16 multiplied the batch without one either.
- With every layer resident, one DIMM must hold `layers * n_inst` instance
  layers. The fixed loads use 1/32 of that, so the capacity question was
  open, not answered.
- What residency costs: the idle layers' KV caches occupy rows but are
  neither read nor computed in a step (one layer computes at a time; layers
  are data-dependent). Background and refresh energy were already charged for
  the whole DIMM. Residency does not change Bank availability for the active
  layer under the W §10a placement, which keeps the active layer's row-sets
  Bank-first.
- Weights: [U] they live in separate memory, not in the PuD DIMMs. The
  host's analytical weight-read time and energy (H §5) are the same for
  both systems.

### 11.1 Geometry: 512 rows per subarray and what the sources say

The user fixed 512 rows per subarray on 8Gb x8 (W §10a [U]). Raw capacity is
unchanged: an 8Gb x8 chip has 16 Banks x 65,536 rows x 1,024 columns x 8 DQ
regardless of how rows group into subarrays. A Bank now has 128 subarrays of
512 rows instead of 64 of 1,024, with the same 65,536 bitlines per DIMM row.
What changes is the PuD-usable capacity: the row budget per subarray halves,
the subarray count doubles, `k`-sets span `k` of 128 subarrays, and the
feasible `(d,u)` set changes.

| source | density | rows per subarray | subarrays per Bank | measured or assumed |
| --- | --- | --- | --- | --- |
| O10 deck (`PPT/PuD_2610미팅_발표본.pdf` p.11, p.20, p.52, p.54) | 8Gb x8 | 512 (MAT 512 x 512) | 64 ("Subarray 0 … 63"; "64 subarrays per bank", p.54) | assumed; 64 x 512 = 32,768 rows is a 4Gb x8 Bank, so the three values are inconsistent for 8Gb x8 |
| SALP (ISCA'12) | DDR3 2Gb (illustration) | 512 | 64 in Fig. 1; 8 in the evaluation | assumed |
| SiMRA (DSN'24) Table 1 | SK hynix 4Gb x8 | 512 or 640 | not stated | measured (reverse-engineered) |
| SiMRA Table 1 | Micron 16Gb x16 | 1,024 | not stated | measured |
| SiMRA §7.1 | SK hynix 4Gb DDR4 | 512 | 128 (2^16 rows/Bank) | decoder-circuit hypothesis |
| HiRA (MICRO'22) | 4Gb/8Gb x8 chips | up to 1,024 | 128 | assumed (cost analysis) |
| SIMDRAM | DDR4 | 1,024 ("typical") | not stated | assumed |
| MIMDRAM | DDR4-2400 | 1K rows/mat (range 512–1,024) | 64 | assumed (simulation) |
| PRADA primer, Fig. 1 | 8Gb | 1K | 64 | illustration |
| Micron 8Gb DDR4 datasheet | 8Gb x8 | not specified | not specified | rows/columns/Banks only |

"64 subarrays per Bank" is a common modeling assumption in this line of work,
not a JEDEC or datasheet figure. No repository source establishes 128 x 512
for 8Gb x8; the 512-row height is supported by the deck and by SiMRA's
4Gb measurements, 1,024 by SiMRA's 16Gb measurement and most simulators.
PRADA's `C_BL = 4C_C` estimate (energy-tools report) is a capacitance ratio
and implies no row count. Verified (read); full extraction in W §10a
Evidence.

*Layout at 512 rows.* The combined Score+Context column of §7 does not fit
for `d*u >= 32` (E4M3 `(4,8)` needs 744 rows). Score and Context therefore
live in separate subarrays of one Bank (paired aligned `k`-sets, W §10a). A
kind's subarray holds constants, temporaries, its input, vector and `u` PS
slots and `P`/`X`: `d*(u+1) + u <= 59` for E4M3 L0. The deck's rule is
`d*(u+1) <= 58` with one PS slot (O10 p.20); ours keeps `u` PS slots (W §7
per-query readout), so `(1,32)` is feasible in the deck and not here, while
`(4,8)`, `(8,4)`, `(2,16)` fit both. 19 `(d,u)` are feasible (all `d*u <= 32`
except `(1,32)`, `(32,1)`; no `d*u = 64`).

*Fixed-batch check.* The split r512 layout has the same row-sets, commands,
transfer bytes and bursts as the combined 1,024-row layout. Re-simulated at
the 16 published best points of gpt3-6.7b and llama3.1-8b (F1/F4/F16,
`data/fixed-r512.csv`), step time and DRAM energy equal the 1,024-row values
to the CSVs' 6 significant digits. **At fixed batch the geometry changes no
timing or energy result; it acts only through capacity and the feasible
`(d,u)` set.** Verified (run).

*4Gb x8 alternative (analysis only).* 64 subarrays x 512 rows per Bank is a
4Gb x8 chip (4 GiB DIMM): every `B_max` below halves (table column
"4Gb x8"). Ramulator2 has a `DDR4_4Gb_x8` organization preset (32K rows per
Bank), but there is no 4Gb PuD placement profile and no 4Gb IDD constant set
in the repository (the energy preset is Micron 8Gb Rev H; the only 4Gb IDD
values are second-hand in a PipeDRAM source comment). Not implemented.

### 11.2 Capacity model

Per instance column (W §7): constants `C`, temporaries `T`, input replicas
`b*d`, K or V payload `b*d*u`, partial sums `b*u`, scratch `2b` rows per kind;
`N_col = 128*L/(d*u)` columns per instance. What scales with what:

- K+V payload is fixed: `2*128*L` bytes per instance-layer (512 KiB at
  `L = 2048`), independent of `d` and `u`.
- Per instance, input replicas scale as `1/u` and partial-sum slots as `1/d`
  (`N_col` columns times `b*d` or `b*u` rows); constants, temporaries and
  scratch scale as `1/(d*u)`.
- `d` alone does not change the operand volume; with `u` it sets the band
  height `b*d*u` and so how well 512 rows fill.

The layout as implemented (`column`: one instance per column, rows above it
unused) stores K/V in only `16*d*u` of 1,024 rows: 6% at `(1,4)`, 50% at
`(4,8)`. Bands of *different layers* can share a subarray because only one
layer computes at a time and the replica, PS, scratch, temporary and constant
rows are per-step scratch (`shared-io`, W §10a [P]). Then the per-subarray
overhead is shared and capacity depends on `d`, `u` only through the shared
rows `C+T+b*(d+u+2)` and the band height `b*d*u`.

- A layer never holds two bands of one column range (no same-layer stacking),
  so the active layer stays in distinct subarrays and its row-sets keep the
  Bank-first placement of §7 up to a rotation: the simulated placement of the
  first row-sets is timing-equivalent. Capacity is column-granular and does
  not depend on `k`.
- Stacked bands of *one* layer would compute sequentially. They are only
  needed where `s > layers` (`(1,1)`: 57 bands for 32 layers), and are not
  modeled; that point is capacity-capped at one subarray-pair band per
  layer.

### 11.3 Capacity per shape and `(d,u)` (E4M3 L0, all layers resident)

`B_max` is over the whole 8-DIMM system; `n_inst` per channel and layer.
The cell shares are of the whole DIMM at `B_max`; the last columns are the
same model under another geometry or packing (`data/capacity.csv`).

**llama3.1-8b** (32 layers, `H_kv = 8`: `B = n_inst`):

| (d,u) | rows/kind (512) | bands/subarray | n_inst/channel | B_max (8 ch) | K/V payload share | replicas / PS / workspace / unusable | 512 combined | 1024 combined (shared-io) | 1024 as implemented (column) | 512 private-io | 4Gb x8 (512 x 64) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| (1,1) | 64 | 57 | 256 | 256 | 0.500 | 0.016 / 0.016 / 0.078 / 0.391 | 432 | 256 | 8 | 152 | 128 |
| (1,2) | 80 | 28 | 448 | 448 | 0.875 | 0.016 / 0.031 / 0.078 / 0.000 | 416 | 464 | 16 | 176 | 224 |
| (1,4) | 112 | 13 | 416 | 416 | 0.812 | 0.016 / 0.062 / 0.078 / 0.031 | 384 | 448 | 32 | 192 | 208 |
| (1,8) | 176 | 6 | 384 | 384 | 0.750 | 0.016 / 0.125 / 0.078 / 0.031 | 256 | 384 | 64 | 192 | 192 |
| (1,16) | 304 | 2 | 256 | 256 | 0.500 | 0.016 / 0.250 / 0.078 / 0.156 | 0 | 256 | 128 | 128 | 128 |
| (2,1) | 80 | 28 | 448 | 448 | 0.875 | 0.031 / 0.016 / 0.078 / 0.000 | 416 | 464 | 16 | 176 | 224 |
| (2,2) | 104 | 13 | 416 | 416 | 0.812 | 0.031 / 0.031 / 0.078 / 0.047 | 384 | 448 | 32 | 224 | 208 |
| (2,4) | 152 | 6 | 384 | 384 | 0.750 | 0.031 / 0.062 / 0.078 / 0.078 | 256 | 384 | 64 | 256 | 192 |
| (2,8) | 248 | 3 | 384 | 384 | 0.750 | 0.031 / 0.125 / 0.078 / 0.016 | 256 | 384 | 128 | 256 | 192 |
| (2,16) | 440 | 1 | 256 | 256 | 0.500 | 0.031 / 0.250 / 0.078 / 0.141 | 0 | 256 | 256 | 256 | 128 |
| (4,1) | 112 | 13 | 416 | 416 | 0.812 | 0.062 / 0.016 / 0.078 / 0.031 | 384 | 448 | 32 | 192 | 208 |
| (4,2) | 152 | 6 | 384 | 384 | 0.750 | 0.062 / 0.031 / 0.078 / 0.078 | 256 | 384 | 64 | 256 | 192 |
| (4,4) | 232 | 3 | 384 | 384 | 0.750 | 0.062 / 0.062 / 0.078 / 0.047 | 256 | 384 | 128 | 256 | 192 |
| (4,8) | 392 | 1 | 256 | 256 | 0.500 | 0.062 / 0.125 / 0.078 / 0.234 | 0 | 256 | 256 | 256 | 128 |
| (8,1) | 176 | 6 | 384 | 384 | 0.750 | 0.125 / 0.016 / 0.078 / 0.031 | 256 | 384 | 64 | 192 | 192 |
| (8,2) | 248 | 3 | 384 | 384 | 0.750 | 0.125 / 0.031 / 0.078 / 0.016 | 256 | 384 | 128 | 256 | 192 |
| (8,4) | 392 | 1 | 256 | 256 | 0.500 | 0.125 / 0.062 / 0.078 / 0.234 | 0 | 256 | 256 | 256 | 128 |
| (16,1) | 304 | 2 | 256 | 256 | 0.500 | 0.250 / 0.016 / 0.078 / 0.156 | 0 | 256 | 128 | 128 | 128 |
| (16,2) | 440 | 1 | 256 | 256 | 0.500 | 0.250 / 0.031 / 0.078 / 0.141 | 0 | 256 | 256 | 256 | 128 |
| processor-only (horizontal) | - | - | 512 | 512 | 1.000 | 0 / 0 / 0 / 0 | - | - | - | - | 256 |

Columns: "rows/kind" = rows of one Score (= Context) subarray column; cell
shares are replicas / partial sums / constants+temporaries+scratch / unusable
(rows left over below a band, or the second half of the `(1,1)` subarray
pairs that the no-same-layer-stacking rule cannot fill). Verified (computed,
`data/capacity.csv`).

**gpt3-6.7b** (32 layers, `H_kv = 32`: `B = n_inst/4`; per-`(d,u)` `n_inst`
equals llama3.1-8b's):

| (d,u) | n_inst/channel | B_max (8 ch) | K/V payload share | as implemented (1024, column) |
| --- | --- | --- | --- | --- |
| (1,1) | 256 | 64 | 0.500 | 2 |
| (1,2) | 448 | 112 | 0.875 | 4 |
| (1,4) | 416 | 104 | 0.812 | 8 |
| (1,8) | 384 | 96 | 0.750 | 16 |
| (1,16) | 256 | 64 | 0.500 | 32 |
| (2,1) | 448 | 112 | 0.875 | 4 |
| (2,2) | 416 | 104 | 0.812 | 8 |
| (2,4) | 384 | 96 | 0.750 | 16 |
| (2,8) | 384 | 96 | 0.750 | 32 |
| (2,16) | 256 | 64 | 0.500 | 64 |
| (4,1) | 416 | 104 | 0.812 | 8 |
| (4,2) | 384 | 96 | 0.750 | 16 |
| (4,4) | 384 | 96 | 0.750 | 32 |
| (4,8) | 256 | 64 | 0.500 | 64 |
| (8,1) | 384 | 96 | 0.750 | 16 |
| (8,2) | 384 | 96 | 0.750 | 32 |
| (8,4) | 256 | 64 | 0.500 | 64 |
| (16,1) | 256 | 64 | 0.500 | 32 |
| (16,2) | 256 | 64 | 0.500 | 64 |
| processor-only | 512 | 128 | 1.000 | - |

Reading the tables:

- **Whole-DRAM `B_max` (8 DIMMs, r512, `shared-io`)**: gpt3-6.7b 64–112 and
  llama3.1-8b 256–448, against the slides' 4 and 16 (16–28x). The
  processor-only horizontal layout holds 128 / 512: PuD holds 50–87.5% of
  that.
- **The `u` and `d` effects** are symmetric under `shared-io`: `(1,4)` and
  `(4,1)` store the same. Replica (`b*d`) and PS (`b*u`) rows are shared per
  subarray, so what matters is how many `8*d*u`-row bands fit in the
  `512 - C - T - 8*(d+u+2)` rows left. Small `d*u` packs many bands with
  little waste (87.5% payload at `(1,2)`); `d*u = 32` fits one band per
  subarray (50%). Under the layout as implemented (`column`), by contrast,
  capacity is `256*d*u` instance-layers per DIMM and grows with `d*u`: there
  the larger `u` (fewer replicas per column) and `d` (fewer PS) are what
  saves cells, as the per-instance replica `1/u` and PS `1/d` scaling says.
- **Where the bytes go at `B_max`**: 50–87.5% K/V payload, 1.6–25%
  replicas, 1.6–25% partial sums, 7.8% constants+temporaries+scratch, 0–39%
  unusable.
- **`k` does not change capacity** (column-granular placement, W §10a).
- **512 vs 1,024 rows**: with `shared-io` the two geometries hold within
  8% of each other (`(1,4)`: 416 vs 448; `(4,4)`: 384 both); 512 rows
  without the Score/Context split loses up to 33% (`(1,8)`) and every point
  with `d*u = 32` and `(1,16)`, `(16,1)`.

### 11.4 Which published (slides-batch) points fit

All layers resident, `shared-io` unless stated; "d*u >= n" = the feasible
`(d,u)` are those with `d*u >= n`.

| shape | load | B | r512 split shared-io (default) | 1024 as implemented (column) | 1024 shared-io |
| --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | F1 | 4 | all 19 | 18 of 19 (d*u >= 2) | all 19 |
| gpt3-6.7b | F4 | 16 | all 19 | 13 of 19 (d*u >= 8) | all 19 |
| gpt3-6.7b | F16 | 64 | all 19 | 4 of 19 (d*u >= 32) | all 19 |
| llama3.1-8b | F1 | 16 | all 19 | 18 of 19 (d*u >= 2) | all 19 |
| llama3.1-8b | F4 | 64 | all 19 | 13 of 19 (d*u >= 8) | all 19 |
| llama3.1-8b | F16 | 256 | all 19 | 4 of 19 (d*u >= 32) | all 19 |

- Under the packing the code implements (`column`), these published points
  are **capacity-infeasible** with all layers resident: every F16 point with
  `d*u <= 16`, i.e. the F16 `k = 1` best `(1,16)` and the published
  PuD-faster GPT-3 point `(4,4)` at `k = 4..16` (1.21–1.25x, §5.2;
  `B = 64` needs twice the DIMMs at `(4,4)` as implemented). The F16
  `k = 2` best `(4,8)` and the F4 bests (`d*u >= 8`) fit. With the
  `shared-io` packing of W §10a every F1/F4/F16 point fits, at either
  geometry.

### 11.5 Results at the capacity-derived batch

`data/cap-e4m3-r512.csv` (190 runs: every feasible `(d,u)` x `k <= 16` at
`B = B_max(shape, d, u)`), processor-only at the same `B` and at its own
`B_max` (`data/cap-proc.csv`). Throughput is layer tokens/s `= B/T_step`
(system, 8 channels); the step latency is per channel. "Best" is by
throughput, because `B` differs between `(d,u)`. FLOPS/J is layer+host per
channel; peak is the tFAW-window peak per DIMM. "Host acc" is the charged
part of the accumulation layers (their partial-sum reads are the simulated
readback, H §5); "other host" is QKV, projection and softmax. Figure:
[`capacity-throughput.svg`](../../../../experiments/pud_e2e_results/fig/capacity-throughput.svg)
(host costed the AttAcc way, H §5; hypothetical EPYC 9335-class host on
simulated DDR4-2400). Verified (run).

**gpt3-6.7b, best `(d,u)` per `k`:**

| k | best (d,u) by tokens/s | B | n_inst | row-sets/Bank | step us | PuD | readback | host acc | writes | other host | tokens/s (layer) | vs best k=1 | proc step us (same B) | proc tokens/s (same B) | PuD/proc speed | PuD layer+host GFLOPS/J | proc GFLOPS/J | DIMM peak tFAW W |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| k1-prada | (1,16) | 64 | 256 | 4 | 11,138 | 2,688 | 7,360 | 34 | 466 | 590 | 5,746 | 1.00x | 8,049 | 7,952 | 0.723 | 6.44 | 7.61 | 4.33 |
| k2-page-decoder | (4,8) | 64 | 256 | 1 | 8,769 | 5,376 | 1,841 | 34 | 927 | 590 | 7,299 | 1.27x | 8,049 | 7,952 | 0.918 | 10.78 | 7.61 | 4.40 |
| k4-page-decoder | (4,4) | 96 | 384 | 2 | 11,516 | 5,180 | 2,760 | 51 | 2,774 | 752 | 8,336 | 1.45x | 11,939 | 8,041 | 1.037 | 10.51 | 7.70 | 6.07 |
| k8-page-decoder | (4,4) | 96 | 384 | 1 | 8,882 | 2,545 | 2,760 | 51 | 2,774 | 752 | 10,808 | 1.88x | 11,939 | 8,041 | 1.344 | 11.71 | 7.70 | 8.76 |
| k16-page-decoder | (4,4) | 96 | 384 | 1 | 8,808 | 2,468 | 2,759 | 51 | 2,777 | 752 | 10,899 | 1.90x | 11,939 | 8,041 | 1.355 | 11.80 | 7.70 | 9.74 |

**llama3.1-8b, best `(d,u)` per `k`:**

| k | best (d,u) by tokens/s | B | n_inst | row-sets/Bank | step us | PuD | readback | host acc | writes | other host | tokens/s (layer) | vs best k=1 | proc step us (same B) | proc tokens/s (same B) | PuD/proc speed | PuD layer+host GFLOPS/J | proc GFLOPS/J | DIMM peak tFAW W |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| k1-prada | (1,16) | 256 | 256 | 4 | 43,526 | 10,750 | 29,440 | 137 | 1,851 | 1,349 | 5,882 | 1.00x | 9,012 | 28,406 | 0.207 | 4.64 | 19.23 | 4.50 |
| k2-page-decoder | (4,8) | 256 | 256 | 1 | 34,072 | 21,530 | 7,363 | 137 | 3,694 | 1,349 | 7,513 | 1.28x | 9,012 | 28,406 | 0.264 | 7.92 | 19.23 | 4.40 |
| k4-page-decoder | (4,4) | 384 | 384 | 2 | 45,067 | 20,723 | 11,040 | 205 | 11,075 | 2,024 | 8,521 | 1.45x | 13,518 | 28,406 | 0.300 | 7.59 | 19.25 | 6.12 |
| k8-page-decoder | (4,4) | 384 | 384 | 1 | 34,533 | 10,188 | 11,040 | 205 | 11,075 | 2,024 | 11,120 | 1.89x | 13,518 | 28,406 | 0.391 | 8.49 | 19.25 | 8.86 |
| k16-page-decoder | (4,4) | 384 | 384 | 1 | 34,222 | 9,876 | 11,039 | 205 | 11,079 | 2,024 | 11,221 | 1.91x | 13,518 | 28,406 | 0.395 | 8.55 | 19.25 | 9.91 |

**Every `(d,u)` at its own `B_max`** (`k = 1` and the best `k <= 16`),
gpt3-6.7b:

| (d,u) | B = B_max | k=1 step us | k=1 tokens/s | best k | step us | tokens/s | k gain | PuD/proc speed (same B) | PuD GFLOPS/J | proc GFLOPS/J |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| (1,1) | 64 | 18,054 | 3,545 | 16 | 15,534 | 4,120 | 1.16x | 0.518 | 3.91 | 7.61 |
| (1,2) | 112 | 24,970 | 4,485 | 16 | 20,607 | 5,435 | 1.21x | 0.676 | 5.19 | 7.71 |
| (2,1) | 112 | 34,352 | 3,260 | 16 | 21,289 | 5,261 | 1.61x | 0.654 | 5.02 | 7.71 |
| (1,4) | 104 | 20,191 | 5,151 | 16 | 16,156 | 6,437 | 1.25x | 0.801 | 6.16 | 7.70 |
| (2,2) | 104 | 25,930 | 4,011 | 16 | 13,828 | 7,521 | 1.88x | 0.935 | 7.24 | 7.70 |
| (4,1) | 104 | 33,250 | 3,128 | 16 | 17,161 | 6,060 | 1.94x | 0.754 | 5.81 | 7.70 |
| (1,8) | 96 | 17,258 | 5,563 | 16 | 13,548 | 7,086 | 1.27x | 0.881 | 6.80 | 7.70 |
| (2,4) | 96 | 21,157 | 4,538 | 16 | 10,050 | 9,552 | 2.11x | 1.188 | 9.27 | 7.70 |
| (4,2) | 96 | 25,191 | 3,811 | 16 | 10,378 | 9,250 | 2.43x | 1.150 | 8.99 | 7.70 |
| (8,1) | 96 | 31,337 | 3,063 | 16 | 14,689 | 6,536 | 2.13x | 0.813 | 6.30 | 7.70 |
| (1,16) | 64 | 11,138 | 5,746 | 16 | 9,062 | 7,062 | 1.23x | 0.888 | 6.98 | 7.61 |
| (2,8) | 96 | 19,773 | 4,855 | 16 | 9,566 | 10,036 | 2.07x | 1.248 | 10.45 | 7.70 |
| (4,4) | 96 | 22,400 | 4,286 | 16 | 8,808 | 10,899 | 2.54x | 1.355 | 11.80 | 7.70 |
| (8,2) | 96 | 25,804 | 3,720 | 16 | 10,506 | 9,138 | 2.46x | 1.136 | 9.78 | 7.70 |
| (16,1) | 64 | 21,230 | 3,015 | 16 | 11,396 | 5,616 | 1.86x | 0.706 | 6.12 | 7.61 |
| (2,16) | 64 | 12,830 | 4,988 | 8 | 8,462 | 7,563 | 1.52x | 0.951 | 9.75 | 7.61 |
| (4,8) | 64 | 14,141 | 4,526 | 8 | 8,312 | 7,699 | 1.70x | 0.968 | 11.34 | 7.61 |
| (8,4) | 64 | 15,470 | 4,137 | 8 | 8,939 | 7,160 | 1.73x | 0.900 | 10.80 | 7.61 |
| (16,2) | 64 | 17,524 | 3,652 | 8 | 10,633 | 6,019 | 1.65x | 0.757 | 8.49 | 7.61 |

llama3.1-8b:

| (d,u) | B = B_max | k=1 step us | k=1 tokens/s | best k | step us | tokens/s | k gain | PuD/proc speed (same B) | PuD GFLOPS/J | proc GFLOPS/J |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| (1,1) | 256 | 71,180 | 3,596 | 16 | 61,111 | 4,189 | 1.16x | 0.147 | 2.79 | 19.23 |
| (1,2) | 448 | 98,709 | 4,539 | 16 | 81,258 | 5,513 | 1.21x | 0.194 | 3.69 | 19.26 |
| (2,1) | 448 | 136,303 | 3,287 | 16 | 83,981 | 5,335 | 1.62x | 0.188 | 3.57 | 19.26 |
| (1,4) | 416 | 79,681 | 5,221 | 16 | 63,536 | 6,548 | 1.25x | 0.231 | 4.39 | 19.26 |
| (2,2) | 416 | 102,587 | 4,055 | 16 | 54,230 | 7,671 | 1.89x | 0.270 | 5.17 | 19.26 |
| (4,1) | 416 | 132,007 | 3,151 | 16 | 67,555 | 6,158 | 1.95x | 0.217 | 4.14 | 19.26 |
| (1,8) | 384 | 68,025 | 5,645 | 16 | 53,185 | 7,220 | 1.28x | 0.254 | 4.85 | 19.25 |
| (2,4) | 384 | 83,628 | 4,592 | 16 | 39,196 | 9,797 | 2.13x | 0.345 | 6.67 | 19.25 |
| (4,2) | 384 | 99,705 | 3,851 | 16 | 40,503 | 9,481 | 2.46x | 0.334 | 6.46 | 19.25 |
| (8,1) | 384 | 124,321 | 3,089 | 16 | 57,758 | 6,648 | 2.15x | 0.234 | 4.49 | 19.25 |
| (1,16) | 256 | 43,526 | 5,882 | 16 | 35,209 | 7,271 | 1.24x | 0.256 | 5.05 | 19.23 |
| (2,8) | 384 | 78,119 | 4,916 | 16 | 37,248 | 10,309 | 2.10x | 0.363 | 7.54 | 19.25 |
| (4,4) | 384 | 88,674 | 4,330 | 16 | 34,222 | 11,221 | 2.59x | 0.395 | 8.55 | 19.25 |
| (8,2) | 384 | 102,196 | 3,757 | 16 | 41,010 | 9,364 | 2.49x | 0.330 | 7.05 | 19.25 |
| (16,1) | 256 | 83,853 | 3,053 | 16 | 44,534 | 5,748 | 1.88x | 0.202 | 4.40 | 19.23 |
| (2,16) | 256 | 50,314 | 5,088 | 8 | 32,810 | 7,802 | 1.53x | 0.275 | 7.13 | 19.23 |
| (4,8) | 256 | 55,499 | 4,613 | 8 | 32,229 | 7,943 | 1.72x | 0.280 | 8.36 | 19.23 |
| (8,4) | 256 | 60,862 | 4,206 | 8 | 34,718 | 7,374 | 1.75x | 0.260 | 7.95 | 19.23 |
| (16,2) | 256 | 69,040 | 3,708 | 8 | 41,492 | 6,170 | 1.66x | 0.217 | 6.18 | 19.23 |

**Each system at its own capacity-limited batch** (processor-only stores
only K+V, so it holds the larger batch):

| shape | PuD best | PuD B | PuD step us | PuD tokens/s | PuD GFLOPS/J | proc own B_max | proc step us | proc tokens/s | proc GFLOPS/J | PuD/proc throughput |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | k=1 (1,16) | 64 | 11,138 | 5,746 | 6.44 | 128 | 15,919 | 8,041 | 7.71 | 0.715 |
| gpt3-6.7b | k=16 (4,4) | 96 | 8,808 | 10,899 | 11.80 | 128 | 15,919 | 8,041 | 7.71 | 1.355 |
| llama3.1-8b | k=1 (1,16) | 256 | 43,526 | 5,882 | 4.64 | 512 | 18,024 | 28,406 | 19.27 | 0.207 |
| llama3.1-8b | k=16 (4,4) | 384 | 34,222 | 11,221 | 8.55 | 512 | 18,024 | 28,406 | 19.27 | 0.395 |

**Energy per channel and step** (DRAM = simulated DIMM energy plus the
analytical host traffic for PuD, simulated DIMM energy for processor-only;
host = modeled duration x assumed power, H §8):

| shape | k | (d,u) | PuD DRAM mJ (layer) | PuD host mJ | proc DRAM mJ (core) | proc host mJ |
| --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | 1 | (1,16) | 33.1 | 175.2 | 24.0 | 150.9 |
| gpt3-6.7b | 16 | (4,4) | 36.4 | 134.3 | 35.9 | 223.9 |
| llama3.1-8b | 1 | (1,16) | 127.9 | 681.7 | 24.4 | 169.0 |
| llama3.1-8b | 16 | (4,4) | 140.9 | 518.2 | 36.6 | 253.5 |

What the capacity-derived batch shows:

1. **The capacity-filled load is the F16 regime or beyond, not F1.** One
   layer's active instances (256–448 per channel) occupy 32 (`d*u = 32`) to
   896 (`(1,2)`) of the 1,024 subarray pairs, i.e. 2–56 row-sets per Bank at
   `k = 1`. So the slides-batch observation that 16 Banks already supply the
   row-set parallelism (§5.2) does not describe a capacity-filled DIMM.
2. **`k` matters for both shapes.** The best throughput at `k >= 8` is
   1.88–1.91x the best `k = 1` (gpt3 10,899 vs 5,746 tokens/s; llama3.1-8b
   11,221 vs 5,882); `k = 2` gives 1.27–1.28x and `k = 4` 1.45x; `k = 8`
   captures 99% of `k = 16`. Per `(d,u)`, `k` gains 1.16–1.28x at `d = 1`
   and 1.5–2.6x at `d >= 2`.
3. **The capacity vs per-step-time trade-off.** At `k = 1` throughput is
   nearly flat in `(d,u)` (3.0–5.9 k tokens/s) and the best `k = 1` point is
   the smallest batch at `d = 1` (`(1,16)`). With `k >= 8`, `(4,4)` at
   `B = 96`/384 wins: neither the largest batch (`(1,2)`/`(2,1)`) nor the
   fastest step (`(4,8)`, 1.5x fewer tokens per step).
4. **PuD vs processor-only at equal batch.** gpt3-6.7b: `k = 1` 0.72x,
   `k = 2` 0.92x, `k = 4` 1.04x, `k = 8, 16` **1.34–1.36x** at `B = 96`
   (8.8 vs 11.9 ms per step); 5 of 19 `(d,u)` are faster than
   processor-only at their best `k`. llama3.1-8b: 0.21x at `k = 1`, at most
   **0.40x** at `k = 16`; readback and writes are 11 ms each per step.
5. **Against processor-only at its own capacity** (128 / 512 requests):
   gpt3-6.7b PuD `k = 16` `(4,4)` delivers 1.36x the processor's throughput
   with 25% fewer requests resident; `k = 1` 0.72x. llama3.1-8b 0.40x /
   0.21x.
6. **Energy.** Layer+host GFLOPS/J at equal batch: gpt3-6.7b 11.80
   (`k = 16`) vs 7.70 (1.53x; 6.44 at `k = 1`), llama3.1-8b 8.55 vs 19.25
   (0.44x). The ratio is set by the modeled host energy, i.e. by the step
   time ratio times the assumed power (gpt3 `k = 16`: host 134 vs 224 mJ,
   DRAM 36 vs 36 mJ per channel). Without host energy (layer scope) the
   GPT-3 ratio is 55.4 vs 53.6 GFLOPS/J (1.03x) and llama3.1-8b 40.0 vs
   143.4 (0.28x).
7. **Host terms.** For PuD the accumulation layers are memory-bound and their
   partial-sum reads are the simulated readback, so only their analytical
   score/context output is charged (51 / 205 µs per step at the `k = 16`
   best points); the QKV and projection layers are compute-bound at these
   batches under AttAcc's 0.8 x peak (gpt3 491 + 164 µs, llama3.1-8b 983 +
   655 µs), and softmax is memory-bound (96 / 386 µs). The processor-only
   Score/Context MATMULs are hidden under their simulated K/V streams except
   for their analytical Q/output traffic (102 / 410 µs). The same QKV,
   projection and softmax layers are charged in both systems.
8. **Peak power** per DIMM (tFAW window) rises with `k`: 4.3–4.5 W
   (`k = 1`) to 8.8–9.9 W at `k = 8, 16` for `(4,4)` (3.5–4.0x IDD7). No
   power cap is modeled (E §1).
9. **Geometry.** Fixed-batch timing and energy are identical at 512 and
   1,024 rows (§11.1, `data/fixed-r512.csv`), and `B_max` of `(4,4)` is the
   same (96 / 384) in both, so the headline numbers hold under 1,024-row
   `shared-io` capacity (Inferred from Verified parts).
10. **Checks**: all 190 runs are capacity-feasible and aligned to their
   `k`-sets; the `k = 16` best points are at 0.29 command-bus utilization
   (102 of 190 runs, mostly `k <= 2`, have a PuD phase above 0.7, flagged).

### 11.6 Do K and V need the same subarray? (independent Score/Context)

From the layout and programs (`layout.py`, `operations.py`, `workload.py`):

- **Nothing functional couples them.** The Score program reads only the q
  replica and K vector slots and writes Score PS; the Context program reads
  only the S replica and V slots and writes Context PS. S reaches DRAM only
  through the host (PS readout, softmax, replica write), and the two PuD
  phases are sequential. The 1,024-row layout put both in one column range
  (W §7 `d_s*u_s = d_c*u_c`) for convenience: one row-set list for both
  phases and one shared copy of constants, temporaries and `P`/`X`.
- **The 512-row pairing (Context `k`-set right after the Score `k`-set in
  the same Bank) is not required either.** Requests, `k`-set alignment and
  transfer records are per kind; an independently Bank-first placed Context
  set gives the same per-Bank row-set counts, so the phases' timing is the
  same; with equal `(d,u)` the paired and independent K/V pools hold the
  same `B_max`. Decoupling the placement alone therefore changes nothing
  measurable, and the pairing is kept.
- **K and V bands in one subarray.** Under `shared-io` a subarray holds K
  bands *or* V bands (of different layers); that is what the capacity
  numbers assume. Mixing K and V bands needs both kinds' replica and PS rows
  in that subarray: the "512 combined" column of §11.3, up to 33% lower.
- **Independent `(d_s,u_s) != (d_c,u_c)`** (separate K and V pools, batch
  limited by their sum): Score and Context cost the same functions of
  `(d,u)` (same programs, readback `128*L/d`, writes `128*L/u`, row-sets
  `N_col/65536`), and capacity depends on both through a sum, so the uniform
  optimum is also the joint one (Inferred). A screen of all 19 x 19 pairs
  under the earlier host model found no mixed pair above the uniform `(4,4)`;
  it was not repeated under the AttAcc host model, whose host terms do not
  depend on the pairing beyond the same per-kind byte counts. Generator
  support for unequal pairs was not added (W §10a).

### 11.7 SALP-penalty and host-parameter sensitivity

`data/cap-sens-r512.csv`, step change vs default / speed vs processor-only at
the same batch:

| parameter | gpt3 (1,16) k=1 | gpt3 (4,4) k=4 | gpt3 (4,4) k=8 | gpt3 (4,4) k=16 | 8B (1,16) k=1 | 8B (4,4) k=4 | 8B (4,4) k=8 | 8B (4,4) k=16 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| default | 11,138 us / 0.723 | 11,516 us / 1.037 | 8,882 us / 1.344 | 8,808 us / 1.355 | 43,526 us / 0.207 | 45,067 us / 0.300 | 34,533 us / 0.391 | 34,222 us / 0.395 |
| salp_penalty=2 | - | +2.7% / 1.010 | +1.9% / 1.320 | +2.0% / 1.328 | - | +2.7% / 0.292 | +1.9% / 0.384 | +2.1% / 0.387 |
| salp_penalty=5 | - | +6.9% / 0.969 | +5.0% / 1.280 | +5.1% / 1.289 | - | +7.1% / 0.280 | +5.1% / 0.372 | +5.3% / 0.375 |
| salp_penalty=10 | - | +14.4% / 0.906 | +9.8% / 1.225 | +10.3% / 1.229 | - | +14.7% / 0.261 | +10.0% / 0.356 | +10.6% / 0.357 |
| host_power=25/75 | +0.0% / 0.723 | - | - | +0.0% / 1.355 | +0.0% / 0.207 | - | - | +0.0% / 0.395 |
| host_power=100/300 | +0.0% / 0.723 | - | - | +0.0% / 1.355 | +0.0% / 0.207 | - | - | +0.0% / 0.395 |
| peak_tflops=6.144 | +3.1% / 0.731 | - | - | +7.4% / 1.331 | +2.5% / 0.226 | - | - | +4.8% / 0.423 |
| peak_tflops=24.576 | +0.0% / 0.723 | - | - | -1.4% / 1.360 | -1.3% / 0.197 | - | - | -2.4% / 0.380 |

- *SALP local-edge penalty* (W §5, per `k > 1` PuD edge): 2 / 5 / 10 CK cost
  +1.9–2.7% / +5.0–7.1% / +9.8–14.7%. GPT-3 `k >= 8` stays 1.23x faster at
  10 CK; `k = 4` falls below parity from 5 CK.
- *Host peak FLOPS* (default 12.288 TFLOPS, 0.5x / 2x): the compute-bound
  QKV and projection layers scale, in both systems. GPT-3 `k = 16` 1.33x /
  1.36x; llama3.1-8b 0.42x / 0.38x.
- *Host power* changes only energy.

### 11.8 Formats and corrected FP8 at the capacity-derived batch

`data/cap-formats-r512.csv`: INT8, FP8 E5M2 (L0) and the corrected FP8 E4M3
(`l3-ftz`, optimized adder) at their own capacity-derived batch, every
`(d,u)` with `d*u >= 4`, `k = 1` and `k = 8`. Best `(d,u)` by throughput,
tokens/s / speed vs processor-only at the same batch and format:

| shape | k | E4M3 L0: best (d,u), B, tokens/s / speed vs proc | INT8: best (d,u), B, tokens/s / speed vs proc | E5M2 L0: best (d,u), B, tokens/s / speed vs proc | E4M3 l3-ftz: best (d,u), B, tokens/s / speed vs proc |
| --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | 1 | (1,16) B=64 5,746 / 0.723 | (4,8) B=64 7,071 / 0.889 | (1,16) B=64 5,739 / 0.722 | (1,16) B=64 5,157 / 0.649 |
| gpt3-6.7b | 8 | (4,4) B=96 10,808 / 1.344 | (4,4) B=96 12,507 / 1.555 | (4,4) B=96 11,312 / 1.407 | (4,4) B=96 11,168 / 1.389 |
| llama3.1-8b | 1 | (1,16) B=256 5,882 / 0.207 | (4,8) B=256 7,277 / 0.256 | (1,16) B=256 5,872 / 0.207 | (1,16) B=256 5,263 / 0.185 |
| llama3.1-8b | 8 | (4,4) B=384 11,120 / 0.391 | (4,4) B=384 12,929 / 0.455 | (4,4) B=384 11,654 / 0.410 | (4,4) B=384 11,502 / 0.405 |

- No conclusion changes: `(4,4)` stays the best `k = 8` point in every
  format, and `k = 8` gains 1.8–2.2x over `k = 1`.
- INT8 is the fastest PuD format (its bit-serial ADD is 46 primitives):
  GPT-3 1.56x processor-only at `k = 8`, llama3.1-8b 0.46x; `k = 1` GPT-3
  0.89x. The host model charges every format the same (AttAcc's one-byte
  data type).
- The corrected FP8 (`l3-ftz`) costs 10% at `k = 1` (MUL 482 vs 318
  primitives at `d = 1`) and is 3% faster at `k = 8` (its optimized ADD is
  916 vs 1,331 primitives); E5M2 is within 5% of E4M3.

### 11.9 Assumptions, what was not done

- Layer counts (32, 32) are public model configurations, not in the decks
  [A]. Weights live in separate memory ([U]); their analytical read time and
  energy are AttAcc's analytical memory term (H §5) for both systems.
- llama3.1-70b is excluded ([U] 2026-11-25).
- Same-layer stacking (where `s > layers`, `(1,1)`) and partial `k`-set
  alignment are not simulated; the `(1,1)` points are capped at one band of
  a layer per column range.
- The capacity-derived runs use the `shared-io` packing, which is a W §10a
  [P] proposal: the layout as implemented stores far fewer requests (§11.3).
  Its correctness rests on the replay's check that a PuD phase leaves input,
  vector and constant rows unchanged; a non-active layer sharing a lockstep
  set is only read.
- Unequal Score/Context `(d,u)` were not simulated (§11.6).
- The 4Gb x8 (64 x 512) alternative is analysis only (no 4Gb profile or IDD
  constants).
- Not at the capacity-derived batch: `k64-ideal`, transfer granularity and
  order, energy-constant sensitivities; the secondary formats and the
  corrected FP8 variant at `k = 1, 8` and `d*u >= 4` only.

## 12. Reproduce

```text
./build.sh
python -m experiments.pud_e2e_results.sweep --series all --exclude grid-e4m3-F16 cap-e4m3-r512 cap-proc cap-sens-r512 cap-formats-r512 fixed-r512 --jobs 48
python -m experiments.pud_e2e_results.sweep --series grid-e4m3-F16 --jobs 6   # 10-20 GB per F16 run
python -m experiments.pud_e2e_results.calibrate
python -m experiments.pud_e2e_results.report                        # figures + tables (§5-§8)
# §11 (r512 geometry, capacity-derived batch; 10-23 GB per k <= 2 run, use <= 10 jobs on 251 GiB)
python -m experiments.pud_e2e_results.sweep --series cap-e4m3-r512 --jobs 10
python -m experiments.pud_e2e_results.sweep --series cap-proc cap-sens-r512 cap-formats-r512 fixed-r512 --jobs 8
python -m experiments.pud_e2e_results.capacity_report               # data/capacity.csv, §11 tables, figure
```

Raw per-run records (`result.json`, energy records, window traces) stay under
`build/pud-e2e/p5/` and are not committed.
