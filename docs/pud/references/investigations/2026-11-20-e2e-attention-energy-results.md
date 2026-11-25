# End-to-end PuD attention on DDR4 at capacity-derived batch: latency, energy, and what `k` buys

Investigation date: 2026-11-20, headline revised 2026-11-25. Branch
`feature/pud-energy-e2e` (Phase 5 of the
[energy/e2e plan](../../plans/completed/pud-energy-e2e-implementation-plan.md)).
This is a results snapshot, not a decision. The modeling choices it relies on
are the three Proposed decisions
([workload](../../decisions/pud-fullrow-salp-du-workload.md) **W**,
[energy](../../decisions/pud-energy-power-model.md) **E**,
[e2e host model](../../decisions/pud-e2e-attention-host-model.md) **H**).

> **Provenance.** Every number, CSV and figure is from `MODEL_VERSION
> phase5-3`: energy default `n_energy_fraction = 0.88` (E §2) and the
> calibrated host model (H §10 "Host-compute calibration": measured
> in-cache host rates, 15 µs dispatch per host phase, measured
> processor-only dot products, strict `sum` composition), the modeled host
> being a measured EPYC 9335 core complex on a hypothetical pairing with the
> simulated DDR4 memory (calibrated host model, not a measured end-to-end
> time).
>
> **Headline regime (§11, 2026-11-25).** gpt3-6.7b and llama3.1-8b at the
> capacity-derived batch: every layer's KV cache resident in the 8 one-rank
> 8Gb x8 DIMMs (one per channel), model weights in separate memory, 512 rows
> per subarray (r512 profile, Score and Context in separate subarrays, W
> §10a). llama3.1-70b is excluded at the user's direction (2026-11-25); its
> earlier fixed-batch numbers remain in `data/` under the phase5-3 model.
>
> **Lighter-load regime (§5–§10).** The earlier results at the slides' batch
> (W §9 loads F1/F4/F16 = 16/64/256 instances per channel) on the 1,024-row
> v1 profile, without a capacity check. At fixed batch the 512- and
> 1,024-row geometries give identical step time and energy (§11.1); §11.4
> marks the published points that do not fit. The phase-5 assumed host model
> appears only in §5.6.

Evidence labels:

- **Verified (run)**: produced by the committed scripts in
  [`experiments/pud_e2e_results/`](../../../../experiments/pud_e2e_results/)
  (CSV in `data/`, figures in `fig/`). Every number in a table is a column of
  those CSVs or a ratio of two.
- **Assumption [A]**: a configurable modeling value (table in §2). Results
  depend on it; §8 and §11.7 vary the ones that could flip a conclusion.
- **Calibrated [M]**: a host-model value derived from the stage-1 kernel
  measurement (`experiments/host_kernels/`): a calibrated rate on a
  hypothetical EPYC 9335 + simulated DDR4-2400 pairing, not a measured
  end-to-end time.
- **Inferred**: reasoning from Verified material.

## 1. Summary

**Headline: capacity-derived batch (§11).** gpt3-6.7b (MHA) and
llama3.1-8b (GQA, `G = 4`), all layers' KV caches resident, weights in
separate memory, 512 rows per subarray, `shared-io` packing (W §10a [P]),
FP8 E4M3.

1. **Capacity sets the batch.** The 8 DIMMs hold `B_max` = 64–112
   (gpt3-6.7b) and 256–448 (llama3.1-8b) requests depending on `(d,u)`,
   16–28x the slides' batch; the processor-only horizontal layout holds
   128 / 512. The layout as implemented (one instance per column, rows
   above it unused) would hold only 2–64 / 8–256, and under it the
   slides-batch F16 points with `d*u <= 16`, including the GPT-3 PuD-faster
   point, do not fit (§11.3, §11.4). Verified (computed).
2. **`k` matters at capacity.** The best `k >= 8` point delivers 2.03–2.08x
   the throughput of the best `k = 1` point (slides batch F1: <= 2%);
   `k = 8` gets 99% of `k = 16`. The best point is the mid-capacity `(4,4)`
   (`B = 96` / 384), not the largest batch: small `d*u` holds more requests
   but is readback-bound, `d*u = 32` steps fastest but holds fewer (§11.5).
   Verified (run).
3. **GPT-3 6.7B: PuD is faster with PAGE-style `k`; GQA is not.** At equal
   batch gpt3-6.7b runs 1.42–1.43x faster than processor-only at `k = 8, 16`
   (9.1 vs 13.0 ms per step at `B = 96`; `k = 4` 1.10x; `k = 1` 0.71x), and
   delivers 1.41x the processor's throughput at the processor's own larger
   batch (128); layer+host GFLOPS/J 11.43 vs 7.14. llama3.1-8b reaches at
   most 0.39x (equal batch and own capacity) and 0.44x the GFLOPS/J: the
   partial-sum readback (`G*128*L/d` per query) and input writes dominate.
   Verified (run).
4. **Robustness (§11.7, §11.8).** The GPT-3 `k >= 8` advantage holds across
   the whole host-rate axis under both compositions (1.35–1.81x `sum`,
   1.19–1.36x `max`, compute 0 to 0.125x of the calibrated host), with a
   10-CK SALP edge penalty (1.30x) and with CPU transposition of the
   read-back (1.30–1.31x). `k = 4` is marginal (1.03x under `max`; 0.97x at
   10 CK). GQA stays at <= 0.57x everywhere. INT8, E5M2 and the corrected
   FP8 keep every conclusion (GPT-3 1.42–1.58x at `k = 8`; llama3.1-8b
   <= 0.43x). Verified (run); recomposition validated within 0.04%.
5. **Peak power** per DIMM reaches 8.8–9.8 W at `k = 8, 16` (3.5–3.9x the
   IDD7 envelope; no power cap is modeled), 4.4 W at `k = 1`.
6. **K and V do not need to share a subarray** (§11.6): nothing in DRAM
   couples Score and Context; co-location was a layout convenience. Placing
   them independently changes nothing measurable, and independent Score and
   Context `(d,u)` do not beat the uniform `(4,4)` (screened, 6–7% below).
7. **The limit is still host-side data movement without in-DRAM
   reduction**: at the best points readback + writes + host accumulation are
   66% (gpt3) and 70% (8B) of the step, PuD compute 27–29%.

**Lighter-load regime (slides batch, 1,024 rows, §5–§10).** At 16–256
instances per channel, without a capacity check:

- Without DRAM circuit changes (`k = 1`) PuD is slower than processor-only
  for both shapes and every load: 1.29x (GPT-3) / 4.03x (Llama 3.1 8B) the
  simulated processor-only time at F1, 1.34x / 4.8x at F4, 1.40x / 5.2x at
  F16, robust to the host rate down to 0.1x of calibrated (§5.1, §5.7).
- PuD compute is 12–18% of the best `k = 1` step; readback, writes and host
  accumulation 47–71% (§5.2).
- `k` gains <= 2% at F1, 1.16–1.19x at F4 and 1.70–1.81x at F16, where the
  GPT-3 GEMV becomes 1.21–1.25x faster than processor-only (`k >= 4`); GQA
  stays >= 2.9x slower (§5.2).
- Energy: PuD layer+host 3.32 vs 12.00 GFLOPS/J (llama3.1-8b F1); the GEMV
  is ahead at F16 `k = 16` (10.57 vs 6.99). Peak 4.3–4.6 W per DIMM at
  `k = 1` (1.72–1.85x IDD7) (§5.3).
- Calibration, formats and corrected FP8 change the step by <= 9% and no
  conclusion (§5.4–§5.6); a naive processor-only kernel would be a strawman
  (§8).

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
| Model weights | separate memory, not in the PuD DIMMs; H §5 read time/energy kept | [U] | §11 |
| Rows per subarray | 512 (§11) / 1,024 (§5–§10) | [U] / phase 5 | §11.1 |
| `BW_peak` | 19.2 GB/s | [P] | analytical baseline, cross-check |
| `eta_mem` (host weight phases) | 0.85 | [A] | §8 |
| weights / activations | 1 B / 1 B | [A] | host phases |
| Host dispatch + barrier per host phase | 15.0 µs (sleeping workers; spinning 2.11 µs) | [M] | §8, §5.7 |
| Host accumulation rate (Score / Context, adds/ns/socket) | E4M3 779 / 842, E5M2 781 / 835, INT8 2,250 / 2,880 | [M] | §5.7 |
| Host softmax rate (elements/ns/socket) | 201 / 199 / 209 (E4M3 / E5M2 / INT8) | [M] | §5.7 |
| Processor-only dot products (MACs/ns/socket, Score; G = 1 / 4 / 8) | E4M3 1,250 / 3,600 / 4,950; INT8 3,970 / 9,120 / 10,200 (Context similar, H §10) | [M] | §8 |
| Composition `host_overlap` | `sum` (strict phases); `max` as sensitivity | [P] | §5.7, §8 |
| Weight GEMVs | memory-bound; ISA-peak compute bound off | [P] | §8 |
| `P_idle` / `P_active` per socket | 50 / 150 W | [A] | §8 |
| Energy constants | Micron 8Gb x8 DDR4-2400 IDD maxima (E §2) | [A] | §8 |
| `+0.22E` wordline, `N` = 0.88E, `k` factor `0.496+0.504k` (upper `k`) | E §3–4 | [A] | primary/upper reported |
| I/O energy | 11.3 pJ/bit | [A] | §8 (5.5) |
| SALP local-edge penalty | 0 CK | [A] | §8 (2, 5, 10) |
| Transfer granularity / order | `ideal` / instance order | [P] | §8, §9 |
| Transposition | ideal (0 time, 0 energy) | [U] | limitation |

Processor-only baselines (H §7): *analytical* = (K + V + append + host weight
bytes)/`BW_peak`, no compute; *simulated* = the same host model (dispatch,
softmax, composition) with K and V streamed as whole-row RDs over 16 Banks
and its Score/Context dot products charged at the measured optimised-kernel
rates (INT8 VNNI, FP8→BF16). "PuD / proc" ratios use the simulated baseline
unless stated. The modeled host is the measured 32-core EPYC 9335 attached to
the simulated 8-channel DDR4-2400 memory, a hypothetical pairing; all DRAM
time and energy are simulated; host energy is modeled duration × assumed
power.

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
  below use the fixed frontend (since `MODEL_VERSION phase5-1`; these results are `phase5-3`).

## 5. Results at the slides batch (lighter-load regime, 1,024 rows)

W §9 loads (F1/F4/F16 = 16/64/256 instances per channel), v1 profile, no
capacity check; the headline capacity-derived results are §11.

### 5.1 Best `k = 1` vs processor-only, and the October slides (F1, FP8 E4M3, L0)

| shape | best (d,u) k=1 | step us | PuD | readback | host acc | writes | other host | proc-only sim us | proc-only analytical us | PuD / proc sim | PuD / proc analytical |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | (1,4) | 1,389 | 169 | 460 | 83 | 116 | 561 | 1,079 | 875 | 1.29x | 1.59x |
| llama3.1-8b | (1,4) | 3,684 | 677 | 1,840 | 330 | 462 | 375 | 914 | 714 | 4.03x | 5.16x |

The named O10 points at `k = 1`:

| shape | (d,u) k=1 | step us | PuD us | transfers us | vs proc analytical | moved MB (WR+RD) | row-sets (Banks) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | (4,8) | 5,730 | 4,913 | 234 | 6.55x | 3.15 | 2 |
| gpt3-6.7b | (8,4) | 6,342 | 5,529 | 241 | 7.25x | 3.15 | 2 |
| llama3.1-8b | (4,8) | 21,052 | 19,654 | 941 | 29.50x | 12.59 | 2 |
| llama3.1-8b | (8,4) | 23,508 | 22,121 | 971 | 32.94x | 12.59 | 2 |

Comparison with the October deck (O10 p.21–28, [slides report](2026-11-20-e2e-attention-requirements-from-slides.md) §1.4, §4):

- *Data movement.* The simulated WR+RD bytes equal the deck's p.21/p.23
  tables cell by cell (`G*(1/u+1/d)` normalized to one K read; checked in
  `tools/pud_du_generator/test_du.py`). Verified.
- *Time.* The deck's minima (GEMV >= 1.06x, GEMM >= 4.26x processor-only,
  analytical baseline) and our best `k = 1` (1.59x, 5.16x; 1.29x, 4.03x vs
  the simulated baseline) agree in direction, and roughly in size for GEMM.
  The deck's named-point bars (~1.7x E4M3 GEMV `(4,8)`, ~6.8x GEMM) are far
  below ours (6.6x, 30x). Inferred reasons:
  - (a) at `(4,8)` our 16 instances fill only 2 subarrays, so 2 of 16 Banks
    run the serial `4*8` MUL/ADD chain per query, while the deck's
    per-kernel numbers assume the kernel spread over Banks/subarrays;
  - (b) our step includes host phases (QKV, projection, accumulation,
    dispatch), refresh and simulated transfers;
  - (c) the deck's PuD kernel latency is per kernel, ours per decode step
    with `G` sequential queries.

  The deck's "PuD-side processing >= 65% of time" holds only at the named
  points (86–94%). At the best points PuD is 12–18%. We did not tune toward
  the deck.

### 5.2 `(d,u) x k`: the headline decomposition

Figures: [`headline-llama3.1-8b.svg`](../../../../experiments/pud_e2e_results/fig/headline-llama3.1-8b.svg)
(best `(d,u)` per `k`, stacked PuD / readback / host accumulation / writes /
other host, beside processor-only), and the full grids
[`grid-llama3.1-8b.svg`](../../../../experiments/pud_e2e_results/fig/grid-llama3.1-8b.svg)
(step time / processor-only for every simulated `(d,u)` and `k`; the other
shapes have the same files). Times in µs. "Other host" is the weight GEMVs,
dispatch (3 x 15 µs) and softmax; in the processor-only bar the "host
accumulation" slice is its dot products.

**F1 (16 instances, W §9) — llama3.1-8b**

| k | best (d,u) | row-sets | per Bank | step us | PuD | readback | host acc | writes | other host | PuD share | readback+acc+writes share | vs best k=1 | speedup vs proc sim |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| k1-prada | (1,4) | 16 | 1 | 3,684 | 677 | 1,840 | 330 | 462 | 375 | 18% | 71% | 1.00x | 0.248 |
| k2-page-decoder | (1,4) | 8 | 1 | 3,622 | 614 | 1,840 | 330 | 462 | 375 | 17% | 73% | 1.02x | 0.252 |
| k4-page-decoder | (1,4) | 4 | 1 | 3,616 | 608 | 1,840 | 330 | 462 | 375 | 17% | 73% | 1.02x | 0.253 |
| k8-page-decoder | (1,4) | 2 | 1 | 3,710 | 606 | 1,911 | 330 | 488 | 375 | 16% | 74% | 0.99x | 0.246 |
| k16-page-decoder | (1,2) | 2 | 1 | 3,885 | 304 | 1,909 | 330 | 966 | 375 | 8% | 83% | 0.95x | 0.235 |
| k64-ideal | (1,4) | 1 | 1 | 4,987 | 607 | 2,927 | 330 | 748 | 375 | 12% | 80% | 0.74x | 0.183 |

gpt3-6.7b shows the same pattern: the best `k` gain is 1.01x at `k = 4`,
and `k64-ideal` is 0.81x.

**F4 (64 instances; `L = 8192` at 16 instances gives the same numbers within
0.2%) — llama3.1-8b**

| k | best (d,u) | row-sets | per Bank | step us | PuD | readback | host acc | writes | other host | PuD share | readback+acc+writes share | vs best k=1 | speedup vs proc sim |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| k1-prada | (1,16) | 16 | 1 | 12,246 | 2,700 | 7,360 | 1,321 | 463 | 403 | 22% | 75% | 1.00x | 0.209 |
| k2-page-decoder | (2,4) | 16 | 1 | 10,642 | 4,056 | 3,679 | 658 | 1,846 | 403 | 38% | 58% | 1.15x | 0.241 |
| k4-page-decoder | (2,4) | 8 | 1 | 10,311 | 3,724 | 3,679 | 658 | 1,846 | 403 | 36% | 60% | 1.19x | 0.248 |
| k8-page-decoder | (2,4) | 4 | 1 | 10,272 | 3,683 | 3,680 | 658 | 1,848 | 403 | 36% | 60% | 1.19x | 0.249 |
| k16-page-decoder | (2,2) | 4 | 1 | 10,274 | 1,841 | 3,680 | 658 | 3,693 | 403 | 18% | 78% | 1.19x | 0.249 |
| k64-ideal | (2,1) | 2 | 1 | 13,484 | 919 | 3,824 | 658 | 7,680 | 403 | 7% | 90% | 0.91x | 0.190 |

gpt3-6.7b F4: best `k = 1` `(1,16)` 3,530 µs, best `k = 8` `(2,4)` 3,037 µs
(1.16x; 0.868 of processor-only).

**F16 (256 instances; grid restricted to `d*u <= 16`, `(2,16)`, and
`(4,8)`/`(8,4)` at `k <= 2`, see §10) — llama3.1-8b** (processor-only
9,140 µs)

| k | best (d,u) | row-sets | per Bank | step us | PuD | readback | host acc | writes | other host | PuD share | readback+acc+writes share | vs best k=1 | speedup vs proc sim |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| k1-prada | (1,16) | 64 | 4 | 47,847 | 10,758 | 29,440 | 5,284 | 1,850 | 514 | 22% | 76% | 1.00x | 0.191 |
| k2-page-decoder | (4,8) | 16 | 1 | 34,392 | 21,516 | 7,363 | 1,304 | 3,694 | 514 | 63% | 36% | 1.39x | 0.266 |
| k4-page-decoder | (4,4) | 16 | 1 | 27,361 | 10,799 | 7,359 | 1,304 | 7,384 | 514 | 39% | 59% | 1.75x | 0.334 |
| k8-page-decoder | (4,4) | 8 | 1 | 26,500 | 9,937 | 7,361 | 1,304 | 7,385 | 514 | 37% | 61% | 1.81x | 0.345 |
| k16-page-decoder | (4,4) | 4 | 1 | 26,411 | 9,845 | 7,360 | 1,304 | 7,388 | 514 | 37% | 61% | 1.81x | 0.346 |
| k64-ideal | (4,2) | 2 | 1 | 30,610 | 4,915 | 7,932 | 1,304 | 15,945 | 514 | 16% | 82% | 1.56x | 0.299 |

**F16 — gpt3-6.7b (GEMV)** (processor-only 8,871 µs)

| k | best (d,u) | row-sets | per Bank | step us | PuD | readback | host acc | writes | other host | PuD share | readback+acc+writes share | vs best k=1 | speedup vs proc sim |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| k1-prada | (1,16) | 64 | 4 | 12,430 | 2,688 | 7,359 | 1,321 | 466 | 596 | 22% | 74% | 1.00x | 0.714 |
| k2-page-decoder | (4,8) | 16 | 1 | 9,075 | 5,385 | 1,841 | 326 | 927 | 596 | 59% | 34% | 1.37x | 0.977 |
| k4-page-decoder | (4,4) | 16 | 1 | 7,310 | 2,698 | 1,840 | 326 | 1,849 | 596 | 37% | 55% | 1.70x | 1.214 |
| k8-page-decoder | (4,4) | 8 | 1 | 7,097 | 2,485 | 1,840 | 326 | 1,850 | 596 | 35% | 57% | 1.75x | 1.250 |
| k16-page-decoder | (4,4) | 4 | 1 | 7,076 | 2,460 | 1,840 | 326 | 1,854 | 596 | 35% | 57% | 1.76x | 1.254 |
| k64-ideal | (2,4) | 2 | 1 | 8,126 | 920 | 3,937 | 658 | 2,015 | 596 | 11% | 81% | 1.53x | 1.092 |

F16 energy (best `k = 1` / best `k = 16`, `data/grid-e4m3-F16.csv`):
layer+host GFLOPS/J is gpt3 5.76 / **10.57** (processor 6.99) and
llama3.1-8b 4.21 / 8.04 (19.10). The GEMV at
`k = 16` uses slightly less DRAM energy than processor-only (23.8 vs 24.3 mJ
per step and channel) and about 0.6x the host energy (shorter step). At
`k = 16` the GQA shape uses 3.9x the processor's DRAM energy.

At F16 every `k = 1` layout needs 4 (`d*u <= 16`) or 2 (`d*u = 32`)
sequential row-sets per Bank, so `k = 1` picks `d = 1`, with 7.4 ms (GEMV) / 29.4 ms (8B) of readback. `k = 2`
already allows `(4,8)` with one row-set per Bank (1.37–1.39x). `k = 4`
removes the serialization for `(4,4)`: readback falls 4x, PuD stays at the
`k = 1` level, and the step improves 1.70–1.75x. `k = 8, 16` add 2–4%
(command-bus relief, bus 0.72 → 0.25). This is the regime where `k` is the
only source of parallel columns. It is where the **GEMV becomes 1.21–1.25x
faster than processor-only** (and 1.51x better in layer+host FLOPS/J at
`k = 16`). For GQA it remains 2.9–3.0x slower. Beyond
`k = 16` (`k64-ideal`) the work packs into 2 Banks: readback and writes rise,
and transfers lose Bank parallelism. The cost: the tFAW-window peak per DIMM
rises with `k` under the primary energy rule (4.3–4.7 W at `k = 1`, 6.1–6.2 W
at `k = 4`, 7.1 W at `k = 16`; 2.8x IDD7), and to 9.4–12.6 W under the linear
upper bound.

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
  accumulation + writes) is 58–78% of the step at every `k`.
- Readback at `d = 1` is `2*G*128*L` bytes per instance (Score + Context),
  i.e. `G` times the processor's K+V volume. It is the floor of every `d = 1`
  point and the reason GQA (`G = 4, 8`) is much worse than MHA (`G = 1`).

### 5.3 Energy, FLOPS/J, average and peak power (F1)

Energy per step and channel (µJ); FLOPS/J per channel; powers per DIMM.

| shape | config | DRAM uJ | PuD dyn uJ | I/O uJ | backgr uJ | host uJ | proc DRAM uJ | proc host uJ | core GFLOPS/J | layer+host GFLOPS/J | proc layer+host GFLOPS/J | DIMM avg mW | DIMM peak tFAW mW | peak/IDD7 | peak/tFAW env | DIMM peak 1us mW | bus util | max phase util |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | k1-prada (1,4) | 2,554.7 | 262.0 | 948.3 | 639.8 | 23,925.1 | 1,769.8 | 20,227.7 | 6.57 | 3.032 | 3.619 | 1,839 | 4,326 | 1.72 | 3.13 | 3,651 | 0.190 | 0.734 |
| gpt3-6.7b | k4-page-decoder (1,4) | 2,445.4 | 164.5 | 948.3 | 634.2 | 23,835.6 | 1,769.8 | 20,227.7 | 6.86 | 3.054 | 3.619 | 1,782 | 3,862 | 1.54 | 2.80 | 3,585 | 0.124 | 0.241 |
| llama3.1-8b | k1-prada (1,4) | 9,331.5 | 1,048.0 | 3,792.0 | 1,854.2 | 60,616.9 | 1,690.9 | 17,140.3 | 7.19 | 3.322 | 11.996 | 2,533 | 4,636 | 1.85 | 3.36 | 3,669 | 0.286 | 0.738 |
| llama3.1-8b | k4-page-decoder (1,4) | 8,889.2 | 658.2 | 3,792.0 | 1,824.5 | 60,203.1 | 1,690.9 | 17,140.3 | 7.55 | 3.363 | 11.996 | 2,458 | 3,862 | 1.54 | 2.80 | 3,585 | 0.188 | 0.242 |

F4 (best `k = 1` `(1,16)` / best `k = 8` `(2,4)`): layer+host GFLOPS/J is
gpt3 4.99 / 6.22 (proc 5.90) and llama3.1-8b 4.11 / 5.34 (proc 17.08).

- *Scopes.* `core` = simulated DRAM energy; `layer` adds the analytical DRAM
  energy of the host weight traffic; `*_with_host` adds `E_host` (H §8). Host
  energy is about 86% of the PuD layer+host energy at F1: the host is
  idle-but-on during the longer PuD step (`P_idle/C_sys = 6.25 W` per
  channel). Host energy is modeled duration × assumed power, not measured.
- *`k` scaling.* With the primary rule the PuD dynamic energy of a `k`-set
  request is `0.496+0.504k` times a `k = 1` request, so fewer, wider requests
  save energy (llama3.1-8b PuD dynamic 1,048 → 658 µJ at `k = 4`). With the
  linear upper bound it is unchanged (1,048 µJ at every `k`), and core
  GFLOPS/J at `k = 4` drops from 7.55 to 7.23. `k64-ideal` doubles PuD
  energy under the primary rule (2,145 µJ) and quadruples it under the upper
  bound (4,192 µJ).
- *Prior-art comparison.* The CACTI-constant (pLUTo) total for the PuD
  requests of llama3.1-8b F1 `k = 1` is 157 µJ, vs the plugin's 1,048 µJ PuD
  dynamic (6.7x, the known IDD-vs-CACTI gap, E §9). The conclusions of §5.3
  do not depend on PuD dynamic energy, which is 10–11% of DRAM energy.
- *Peak power.* At `k = 1` the tFAW-window peak per DIMM is 4.3–4.6 W
  (1.72–1.85x IDD7, 3.1–3.4x the tFAW envelope); the 1 µs window peak is
  3.7 W. The processor-only baseline peaks at 3.9 W (tFAW) in its read
  streams. That is also above IDD7, because the peak includes I/O energy
  (`E_IO = 5.79 nJ/burst`), which the IDD envelopes exclude. System peak
  (lockstep bound) is 185–187 W for `C_sys = 8` plus 150 W host. Under the
  linear-`k` upper bound the `k = 16` peak is 6.6 W and `k64-ideal` 12.7 W
  (5.0x IDD7). No power cap is modeled (E §1).
- *Average power.* DIMM 1.8–2.5 W; system 154–160 W with host, 22 W
  without (8 DIMMs).

### 5.4 Corrected FP8 (opt-in `l3-ftz`, optimized adder) vs L0

| shape | k | L0 best (d,u) us | l3-ftz best (d,u) us | step ratio | PuD time ratio | DRAM energy ratio |
| --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | 1 | (1,4) 1,389 | (1,4) 1,469 | 1.06x | 1.47x | 1.07x |
| gpt3-6.7b | 4 | (1,4) 1,373 | (1,4) 1,445 | 1.05x | 1.48x | 1.05x |
| gpt3-6.7b | 16 | (1,2) 1,440 | (1,2) 1,475 | 1.02x | 1.49x | 1.03x |
| llama3.1-8b | 1 | (1,4) 3,684 | (1,4) 4,004 | 1.09x | 1.47x | 1.07x |
| llama3.1-8b | 4 | (1,4) 3,616 | (1,4) 3,909 | 1.08x | 1.48x | 1.06x |
| llama3.1-8b | 16 | (1,2) 3,885 | (1,2) 4,033 | 1.04x | 1.48x | 1.04x |

At `d = 1` the programs contain only MULs, so the corrected MUL (482 vs 318
primitives) sets the 1.47x PuD time. The corrected optimized ADD is cheaper
than L0's (916 vs 1,331), so `d > 1` points are relatively favored. The step
changes by 2–9% because PuD is a minor share. At F4 (llama3.1-8b) the
`k = 1` optimum moves from `(1,16)` to `(2,8)` (step 1.09x, 13,397 µs). The
`k = 4` and `k = 16` optima use `d = 2`, where the cheaper corrected adder
wins: step 0.98x / 0.99x. Correct (`l3-ftz`) FP8 arithmetic therefore does
not change any conclusion.

### 5.5 Formats (F1; best `k = 1` / best overall, step µs)

| shape | E4M3 L0: best k=1 / best overall (us) | INT8: best k=1 / best overall (us) | E5M2 L0: best k=1 / best overall (us) | E4M3 l3-ftz: best k=1 / best overall (us) |
| --- | --- | --- | --- | --- |
| gpt3-6.7b | (1,4) 1,389 / k4 (1,4) 1,373 | (2,2) 1,387 / k4 (2,2) 1,351 | (1,4) 1,391 / k4 (1,4) 1,374 | (1,4) 1,469 / k4 (1,4) 1,445 |
| llama3.1-8b | (1,4) 3,684 / k4 (1,4) 3,616 | (2,2) 3,681 / k4 (2,2) 3,534 | (1,4) 3,689 / k4 (1,4) 3,623 | (1,4) 4,004 / k4 (1,4) 3,909 |

INT8 is now level with E4M3 at `k = 1` (within 0.2%) and 1.6–2.3% faster at
`k = 4`. Before the calibration it was 1–4% slower. Its bit-serial MUL is 612
primitives (E4M3 318), so its optimum uses `d = 2` (cheap 46-primitive ADD)
and pays more PuD time. The calibrated host accumulation, though, is 2.9x
faster for INT8 than for FP8 (decode-bound), which offsets that. The format
changes the step by at most 3%.

### 5.6 Calibration effect: phase-5 assumed host model vs calibrated

The phase-5 assumed host model (`host_model.legacy_overrides`: 1,024 adds/ns,
no softmax, no dispatch, zero processor-only compute) was re-simulated with
the same simulator and energy default (`data/calibration-legacy.csv`). Its
step and processor-only times reproduce the published phase-5 values exactly
(to the CSVs' 6 significant digits) at all 59 of its 62 points that the
phase-5 grids contain; the other 3 are the F16 `(4,8)` `k = 2` points, which
were not simulated then. Rows: `k = 1` and the best
`k` per (shape, load).

| shape | load | k | phase-5 model: best (d,u) step us | proc us | speedup | calibrated: best (d,u) step us | proc us | speedup | step new/old | layer+host GFLOPS/J PuD / proc (phase-5) | (calibrated) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | F1 | 1 | (1,4) 1,325 | 977 | 0.737 | (1,4) 1,389 | 1,079 | 0.777 | 1.048 | 3.17 / 3.95 | 3.03 / 3.62 |
| gpt3-6.7b | F1 | 4 | (1,4) 1,309 | 977 | 0.746 | (1,4) 1,373 | 1,079 | 0.786 | 1.049 | 3.20 / 3.95 | 3.05 / 3.62 |
| gpt3-6.7b | F4 | 1 | (1,16) 3,412 | 2,366 | 0.693 | (1,16) 3,530 | 2,637 | 0.747 | 1.035 | 5.17 / 6.49 | 4.99 / 5.90 |
| gpt3-6.7b | F4 | 8 | (2,4) 2,952 | 2,366 | 0.801 | (2,4) 3,037 | 2,637 | 0.868 | 1.029 | 6.41 / 6.49 | 6.22 / 5.90 |
| gpt3-6.7b | F16 | 1 | (1,16) 12,091 | 7,920 | 0.655 | (1,16) 12,430 | 8,871 | 0.714 | 1.028 | 5.93 / 7.73 | 5.76 / 6.99 |
| gpt3-6.7b | F16 | 16 | (4,4) 6,942 | 7,920 | 1.141 | (4,4) 7,076 | 8,871 | 1.254 | 1.019 | 10.79 / 7.73 | 10.57 / 6.99 |
| llama3.1-8b | F1 | 1 | (1,4) 3,566 | 787 | 0.221 | (1,4) 3,684 | 914 | 0.248 | 1.033 | 3.43 / 13.71 | 3.32 / 12.00 |
| llama3.1-8b | F1 | 4 | (1,4) 3,497 | 787 | 0.225 | (1,4) 3,616 | 914 | 0.253 | 1.034 | 3.48 / 13.71 | 3.36 / 12.00 |
| llama3.1-8b | F4 | 1 | (1,16) 11,906 | 2,185 | 0.184 | (1,16) 12,246 | 2,560 | 0.209 | 1.029 | 4.23 / 19.65 | 4.11 / 17.08 |
| llama3.1-8b | F4 | 8 | (2,4) 10,070 | 2,185 | 0.217 | (2,4) 10,272 | 2,560 | 0.249 | 1.020 | 5.47 / 19.65 | 5.34 / 17.08 |
| llama3.1-8b | F16 | 1 | (1,16) 46,606 | 7,776 | 0.167 | (1,16) 47,847 | 9,140 | 0.191 | 1.027 | 4.33 / 22.04 | 4.21 / 19.10 |
| llama3.1-8b | F16 | 16 | (4,4) 26,004 | 7,776 | 0.299 | (4,4) 26,411 | 9,140 | 0.346 | 1.016 | 8.17 / 22.04 | 8.04 / 19.10 |

| shape | load | best-k gain, phase-5 host model | best-k gain, calibrated |
| --- | --- | --- | --- |
| gpt3-6.7b | F1 | 1.01x (k=4 (1,4)) | 1.01x (k=4 (1,4)) |
| gpt3-6.7b | F4 | 1.16x (k=8 (2,4)) | 1.16x (k=8 (2,4)) |
| gpt3-6.7b | F16 | 1.74x (k=16 (4,4)) | 1.76x (k=16 (4,4)) |
| llama3.1-8b | F1 | 1.02x (k=4 (1,4)) | 1.02x (k=4 (1,4)) |
| llama3.1-8b | F4 | 1.18x (k=8 (2,4)) | 1.19x (k=8 (2,4)) |
| llama3.1-8b | F16 | 1.79x (k=16 (4,4)) | 1.81x (k=16 (4,4)) |

Host terms at the calibrated best `k = 1` points (charged µs per step):

| shape | best (d,u) k=1 | PuD dispatch | PuD weights (memory) | PuD accumulation | PuD softmax | proc dispatch | proc dot products | proc softmax |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | (1,4) | 45 | 515 | 83 | 1 | 45 | 55 | 1 |
| llama3.1-8b | (1,4) | 45 | 325 | 330 | 5 | 45 | 77 | 5 |

- The step grows 1.4–4.9%: FP8 accumulation is 0.76–0.82x the assumed rate,
  the 15 µs dispatch is charged on 3 host phases (45 µs), and softmax adds
  1–10 µs.
- The processor-only step grows 10–23%. Its dot products now cost 55–112 µs
  at F1 and 0.9–1.8 ms at F16, plus the same 45 µs dispatch. That is why
  every ratio moves toward PuD.
- No best `(d,u)` at `k <= 16` and no `k`-gain conclusion changed through
  the calibration. At `k64-ideal` the best moves from `(1,2)` to `(2,1)` at
  F4 and from `(2,4)` to `(4,2)` at F16 GQA (<1% apart under either model).
  The F16 `k = 2` best `(4,8)` is a grid-coverage fix: it is also the best
  under the phase-5 model (8,939 vs 9,232 µs for gpt3), but it was not
  simulated then (§10).

### 5.7 Host-rate axis and break-even (review R8)

Method: `breakeven.py` recomposes the host phases of every simulated E4M3
grid point (770 points in 42 (shape, load, k) cases, `k64-ideal`
included; the summary table below uses `k <= 16`). The non-host phases keep
their simulated durations. Under `max`, the overlapped RD durations are the
simulated ones. Each host term is
scaled by a factor `s` (1/128 … 128, plus compute 0), and the best `(d,u)` is
re-chosen at every axis value. Recomposition vs re-simulation at the
non-default host runs: 528 runs, PuD step within 0.72% (median 0.007%),
processor-only within 0.09%; the residual is the refresh-alignment shift.

GPT-3 6.7B GEMV at 256 instances (speedup vs processor-only, simulated at
each point; last column: best `(d,u)`/`k <= 16` over the F16 grid,
recomposed):

| rule | host rate | k=1 (1,16) | k=2 (4,8) | k=4 (4,4) | k=8 (4,4) | k=16 (4,4) | best over grid (recomposed) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| sum | compute 0 | 0.718 | 0.913 | 1.143 | 1.180 | 1.184 | 1.184 (k=16 (4,4)) |
| sum | 0.25x | 0.704 | 1.145 | 1.387 | 1.424 | 1.427 | 1.427 (k=16 (4,4)) |
| sum | 0.5x | 0.710 | 1.036 | 1.277 | 1.313 | 1.317 | 1.317 (k=16 (4,4)) |
| sum | 1x | 0.714 | 0.977 | 1.214 | 1.250 | 1.254 | 1.254 (k=16 (4,4)) |
| sum | 2x | 0.716 | 0.945 | 1.179 | 1.216 | 1.219 | 1.219 (k=16 (4,4)) |
| sum | 4x | 0.717 | 0.930 | 1.162 | 1.198 | 1.202 | 1.202 (k=16 (4,4)) |
| max | compute 0 | 0.718 | 0.913 | 1.143 | 1.180 | 1.184 | 1.184 (k=16 (4,4)) |
| max | 0.25x | 0.721 | 0.914 | 1.143 | 1.179 | 1.183 | 1.182 (k=16 (4,4)) |
| max | 0.5x | 0.719 | 0.912 | 1.144 | 1.179 | 1.183 | 1.183 (k=16 (4,4)) |
| max | 1x | 0.719 | 0.913 | 1.144 | 1.180 | 1.183 | 1.183 (k=16 (4,4)) |
| max | 2x | 0.719 | 0.913 | 1.144 | 1.180 | 1.184 | 1.183 (k=16 (4,4)) |
| max | 4x | 0.718 | 0.912 | 1.144 | 1.180 | 1.183 | 1.184 (k=16 (4,4)) |

- The PuD-faster result holds at every host rate from compute 0 to 4x under
  both rules, and at the slow end (0.25x).
- Under `sum`, a slower host *favors* PuD here. At `G = 1` the
  processor-only dot products (1,250 MACs/ns, about 1 MAC per K byte) cost
  more host time than PuD's accumulation at `d = 4`. The review's expectation
  that a fast host favors PuD holds only for the accumulation term alone (the
  next table).
- Under `max` the host compute is hidden in both systems (1.14–1.18x at
  every rate).

Nearest break-even over all E4M3 cases with `k <= 16`, as a factor on the
calibrated rate (`s < 1` = slower host). The calibrated point is `s = 1`; the
full per-case table is `data/breakeven.csv`:

| term | rule | criterion | nearest slower/cheaper | nearest faster/costlier |
| --- | --- | --- | --- | --- |
| all | sum | best_du_changes | 0.354x (gpt3-6.7b F16 k1) | none |
| all | sum | ratio_moves_5pct | 0.595x (llama3.1-8b F16 k2) | 2x (llama3.1-8b F16 k2) |
| all | sum | pud_faster_flips | 0.707x (gpt3-6.7b F16 k2) | none |
| all | max | best_du_changes | 0.105x (gpt3-6.7b F1 k16) | none |
| all | max | ratio_moves_5pct | 0.149x (gpt3-6.7b F1 k1) | none |
| all | max | pud_faster_flips | 0.0884x (gpt3-6.7b F16 k2) | none |
| accumulation | sum | best_du_changes | 0.354x (gpt3-6.7b F16 k1) | none |
| accumulation | sum | ratio_moves_5pct | 0.595x (gpt3-6.7b F16 k1) | 2x (gpt3-6.7b F16 k1) |
| accumulation | sum | pud_faster_flips | 0.149x (gpt3-6.7b F16 k4) | 2.83x (gpt3-6.7b F16 k2) |
| accumulation | max | best_du_changes | 0.105x (gpt3-6.7b F1 k16) | none |
| accumulation | max | ratio_moves_5pct | 0.149x (gpt3-6.7b F1 k1) | none |
| accumulation | max | pud_faster_flips | 0.105x (gpt3-6.7b F16 k4) | none |
| softmax | sum | best_du_changes | none | none |
| softmax | sum | ratio_moves_5pct | 0.125x (llama3.1-8b F16 k1) | none |
| softmax | sum | pud_faster_flips | none | none |
| softmax | max | best_du_changes | none | none |
| softmax | max | ratio_moves_5pct | 0.125x (llama3.1-8b F16 k1) | none |
| softmax | max | pud_faster_flips | none | none |
| baseline | sum | best_du_changes | none | none |
| baseline | sum | ratio_moves_5pct | 0.707x (llama3.1-8b F16 k1) | 1.68x (llama3.1-8b F16 k1) |
| baseline | sum | pud_faster_flips | 0.707x (gpt3-6.7b F16 k2) | none |
| baseline | max | best_du_changes | none | none |
| baseline | max | ratio_moves_5pct | 0.149x (llama3.1-8b F1 k1) | none |
| baseline | max | pud_faster_flips | 0.105x (gpt3-6.7b F16 k2) | none |
| dispatch | sum | best_du_changes | none | none |
| dispatch | sum | ratio_moves_5pct | none | 38.1 us (llama3.1-8b F1 k1) |
| dispatch | sum | pud_faster_flips | none | none |
| dispatch | max | best_du_changes | none | none |
| dispatch | max | ratio_moves_5pct | none | 38.1 us (llama3.1-8b F1 k1) |
| dispatch | max | pud_faster_flips | none | none |

Reading the table:

- *Best `(d,u)`.* It changes only at a host 2.8x slower than calibrated
  (`sum`; GPT-3 F16 `k = 1` moves from `(1,16)` to `(2,16)`), or 9.5x slower
  (`max`; to `(4,8)`). It never changes for a faster host or at compute 0.
  Softmax, baseline and dispatch never change it.
- *PuD/processor-only ratio, 5%.* The nearest is 0.59x / 2x of all host
  rates under `sum` (llama3.1-8b F16 `k = 2`). Accumulation alone moves the
  ratio 5% at 0.59x / 2x (GPT-3 F16 `k = 1`). Dispatch moves it at
  38 µs per phase (2.5x the measured sleeping-worker cost; llama3.1-8b F1).
  Under `max` only a host >= 6.7x slower moves any ratio by 5%.
- *PuD-faster flips.*
  - No `k = 1` point becomes PuD-faster at any host rate >= 0.1x of
    calibrated, nor at compute 0. Under `sum` the first flip (GPT-3 F16,
    then F4, then F1) needs a host 11–23x slower, where the processor-only
    dot products dominate. Under `max` it needs 23–90x slower.
  - GPT-3 F16 `k = 4..16` stays PuD-faster unless the *accumulation* rate
    alone drops to 0.149x (`sum`) / 0.105x (`max`). That is 116 / 82 adds/ns
    for E4M3 Score, below the cold-cache `C_hi` rate (147).
  - GPT-3 F16 `k = 2` `(4,8)` (0.977x at the calibrated point) becomes
    PuD-faster at 0.71x of all host rates (`sum`), or with 2.8x faster
    accumulation.

## 6. Validations (slides batch)

- **V1 (row-set weak scaling)**, llama3.1-8b `(4,8)` `k = 1`, 8 instances per
  row-set, 1→16 row-sets on distinct Banks: PuD time 19,643 / 19,654 /
  19,683 / 19,877 / 21,533 µs for 1/2/4/8/16 row-sets (+1.2% at 8, +9.6% at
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
  within 0.1% (21,615 vs 21,614 µs; 23,356 vs 23,371; 28,127 vs 28,155). The
  `(1,4)` series at 16/64/256 instances: 3.68 / 13.63 / 53.36 ms (3.70x,
  3.92x per 4x).
- **V5 (refresh)**: refresh adds 4.2% (`(1,4)` k1), 4.7% (`(4,8)` k1) and
  4.5% (F4 `(1,4)` k4) to the step, and 3–14% to DRAM energy (472–2,698
  REFab per step). NoRefresh would bias ms-scale e2e results; refresh stays
  on.
- **V6 (bus utilization)** is in every CSV row (`bus.utilization`,
  `bus.max_phase_utilization`, `bus.flagged`). Every `k = 1` point with 16
  busy Banks has PuD phases at 0.72–0.74 (flagged: outside the
  per-Bank-independence regime, consistent with V1). The `k >= 2` best points
  are at 0.24–0.39, except where they again fill 16 Banks (F16 `k = 2, 4`:
  0.72).
- **Cross-check (H §6)**: simulated/phase-sum ratio 1.02–1.03 at the best
  `k = 1` points; achieved transfer efficiency vs `BW_peak` 0.949.
- **Phase-5 reproduction**: the legacy host parameters reproduce every
  published phase-5 step and processor-only time at the 59 re-simulated
  points the phase-5 grids contain (to the CSVs' 6 significant digits; §5.6).

## 7. Where the problems are (slides batch; see §11 for the capacity-derived batch)

Without circuit changes (`k = 1`, full-row PRADA):

1. **No in-DRAM reduction makes the host read back more than a processor
   reads.** Read-back volume is `G*(1/d_s+1/d_c)/2` of K+V. Small `d` keeps
   PuD fast but multiplies readback; large `d` shrinks readback, but the
   serial full-row ADD chain (E4M3 ADD = 1,331 primitives, ~70 µs)
   dominates. For GQA (`G = 4`) no `(d,u)` reaches processor-only time.
   For MHA the best `k = 1` point is 1.29x (F1), 1.34x (F4) and 1.40x (F16)
   slower.
2. **Input replication writes** (`128*L/u` per query) are the second host
   term. Large `u` lowers writes, but lengthens each column's serial chain.
3. **Full-row granularity wastes Banks at realistic per-channel loads.** With
   16 instances and `(4,8)`, the whole step fits 2 subarrays: 2 of 16 Banks
   compute, and transfers to 2 Banks run at 5.6–6.1 CK/burst.
4. **The command bus** is 74% busy when 16 Banks run PuD (V1), so Bank
   parallelism beyond 8 already costs ~10%. Ranks/DIMMs per channel could add
   at most ~1.35x (scale-down report §3.4).
5. **Host energy and background** dominate energy, because the PuD step is
   longer than the processor-only step. DRAM I/O of the readback is the
   largest DRAM term.
6. **Peak power** of PuD phases exceeds the IDD7 envelope by 1.7–1.9x per
   DIMM (tFAW window), with no activation-window limit for PuD ACTs.
7. **The PuD host phases are short and many.** Each costs a fixed dispatch
   (15 µs measured with sleeping workers). The `1 + 4G` WR/RD transfer phases
   of a PuD step would add the same per phase if they were host-dispatched
   loops: 255 µs at `G = 4`, vs 45 µs for the processor-only step. This cost
   is not charged (§10).

What PAGE-style `k` (decoder-only change) buys:

8. **Nothing at the W §9 load** (<= 2%): 16 Banks already provide the
   row-set parallelism, and `k >= 8` hurts by concentrating transfers on 1–2
   Banks.
9. **Up to 1.19x when row-sets exceed the Banks** (4x load or `L = 8192`):
   `k` keeps `d = 2` in one row-set per Bank, halving readback. The gain stops
   at `k = 8`. At 16x load (256 instances) the gain is 1.70–1.81x, and it makes
   the MHA GEMV faster than processor-only (1.25x at `k = 16`). It saturates
   at `k = 8`.
10. Even with `k`, GQA PuD stays 4.0x (F4) and 2.9x (F16) slower than
    processor-only (llama3.1-8b). The `k` gain at F4 survives a 10-CK SALP
    penalty only partially (1.19x → 1.05x).
11. **`k` raises peak power** where it helps most. At F16 the per-DIMM
    tFAW-window peak grows from 4.3–4.7 W (`k = 1`) to 7.1 W (`k = 16`, 2.8x
    IDD7) with the primary energy rule, and to 12.6 W with the linear bound.
    The timing model does not enforce this; it is a power-delivery question.

## 8. Sensitivities (slides batch; capacity-derived batch: §11.7)

Verified (run), `data/sensitivity.csv`, llama3.1-8b at the best points: step
change vs default / speedup vs processor-only (sim). Host-rate scales apply to
both systems.

| parameter | F1 k1 (1,4) | F1 k4 (1,4) | F4 k1 (1,16) | F4 k4 (2,4) |
| --- | --- | --- | --- | --- |
| default step us / speedup | 3,684 / 0.248 | 3,616 / 0.253 | 12,246 / 0.209 | 10,311 / 0.248 |
| host_power=25/75 | +0.0% / 0.248 | +0.0% / 0.253 | +0.0% / 0.209 | +0.0% / 0.248 |
| host_power=100/300 | +0.0% / 0.248 | +0.0% / 0.253 | +0.0% / 0.209 | +0.0% / 0.248 |
| host_power=50/250 | +0.0% / 0.248 | +0.0% / 0.253 | +0.0% / 0.209 | +0.0% / 0.248 |
| host_power=50/210(TDP-unverified) | +0.0% / 0.248 | +0.0% / 0.253 | +0.0% / 0.209 | +0.0% / 0.248 |
| host_rate_scale=0.25 | +27.3% / 0.248 | +27.8% / 0.251 | +32.9% / 0.218 | +19.7% / 0.287 |
| host_rate_scale=4 | -6.8% / 0.248 | -6.9% / 0.253 | -8.2% / 0.206 | -4.9% / 0.236 |
| host_rate_scale=0 | -9.1% / 0.248 | -9.3% / 0.254 | -11.0% / 0.204 | -6.6% / 0.232 |
| host_dispatch_ns=2110(spin) | -1.1% / 0.240 | -1.0% / 0.245 | -0.3% / 0.206 | -0.4% / 0.245 |
| host_dispatch_ns=0 | -1.2% / 0.239 | -1.2% / 0.243 | -0.4% / 0.206 | -0.4% / 0.245 |
| compute=0,dispatch=0 | -10.3% / 0.238 | -10.5% / 0.243 | -11.3% / 0.201 | -7.0% / 0.228 |
| host_overlap=max | -8.9% / 0.250 | -9.1% / 0.256 | -10.8% / 0.206 | -6.4% / 0.233 |
| host_overlap=max,host_rate_scale=0.25 | -8.2% / 0.255 | -8.6% / 0.261 | -10.3% / 0.211 | -5.7% / 0.239 |
| baseline_compute=none | +0.0% / 0.227 | +0.0% / 0.231 | +0.0% / 0.184 | +0.0% / 0.218 |
| baseline_compute=naive | +0.0% / 1.323 | +0.0% / 1.348 | +0.0% / 1.502 | +0.0% / 1.784 |
| gemv_compute_bound=on | +2.4% / 0.266 | +2.5% / 0.271 | +3.0% / 0.232 | +3.5% / 0.274 |
| transposition=cpu_v2h | +17.3% / 0.211 | +17.7% / 0.215 | +17.9% / 0.177 | +11.2% / 0.223 |
| phase5-host | -3.2% / 0.221 | -3.3% / 0.225 | -2.8% / 0.184 | -2.0% / 0.216 |
| eta_mem=0.6 | +3.7% / 0.275 | +3.8% / 0.280 | +1.2% / 0.218 | +1.4% / 0.258 |
| eta_mem=1.0 | -1.3% / 0.238 | -1.3% / 0.243 | -0.4% / 0.206 | -0.5% / 0.245 |
| io_energy_pj_per_bit=5.5 | +0.0% / 0.248 | +0.0% / 0.253 | +0.0% / 0.209 | +0.0% / 0.248 |
| transfer_granularity=row_burst | +1.6% / 0.244 | +1.9% / 0.248 | +1.9% / 0.205 | +2.3% / 0.243 |
| transfer_order=row | +0.0% / 0.248 | +0.0% / 0.253 | -0.0% / 0.209 | -0.0% / 0.248 |
| salp_penalty=2 | - | +1.3% / 0.250 | - | +2.7% / 0.242 |
| salp_penalty=5 | - | +3.3% / 0.245 | - | +6.4% / 0.233 |
| salp_penalty=10 | - | +6.6% / 0.237 | - | +13.0% / 0.220 |

- *Host compute rate.* 0.25x / 4x / 0 change the PuD step by +20% to +33% /
  −5% to −8% / −7% to −11%. They move the speedup by at most 0.04, because
  the baseline scales too. Under `max`, even the 0.25x host leaves the step at
  −6% to −10% of the `sum` default.
- *Dispatch* (spinning workers 2.1 µs, or 0) changes the step by ≤ 1.2%.
- *Processor-only kernel quality.* `baseline_compute = none` (the phase-5
  baseline) lowers the speedup by 0.02–0.03. The naive scalar kernels make
  PuD look 1.3–1.8x *faster*: a strawman, not a baseline.
- *GEMV compute bound* (ISA peak, a bound, not a measurement) adds 2.4–3.5% to
  PuD and more to processor-only (its step is shorter).
- *CPU transposition* of the read-back partial sums (V→H, 518 B/ns measured;
  the H→V replica direction is not measured and stays 0) adds 11–18% to the
  PuD step. This is the largest host-side sensitivity; ideal transposition
  remains a [U] assumption.
- *Host power* changes only energy. Layer+host GFLOPS/J (PuD vs processor) at
  F1 k1: 5.82 vs 21.33 (25/75 W), 3.32 vs 12.00 (50/150 W), 1.79 vs 6.40
  (100/300 W), 2.17 vs 7.58 (50/250 W), and 2.52 vs 8.89 at 50/210 W. 210 W
  is the EPYC 9335 TDP from a Supermicro table: unverified against the AMD
  datasheet, and a package design limit, not a measured power. The ratio
  stays 3.5–3.7x.
- *Host rate x full grid* (`data/grid-rate-scale.csv`, llama3.1-8b,
  `k <= 16`, all host rates scaled): at 4x the best `(d,u)` per `k` is
  unchanged. At 0.25x it moves to larger `d`: F4 `k = 1` `(1,16)` → `(2,8)`,
  F4 `k = 4, 8` `(2,4)` → `(4,2)`, F1 `k = 16` `(1,2)` → `(2,1)`. (This
  changed: before the calibration the best points were the same at 256,
  1,024 and 4,096 adds/ns.) At F1 the `k` gain stays <= 2% at every rate. At
  F4 it is 1.28–1.29x (0.25x), 1.19x (1x) and 1.15x (4x) at `k = 4..16`: a
  slower host makes `k` more useful, because `k` lets the layout use a larger
  `d` (fewer adds).
- *Row-order transfers on the whole grid*: §9 (best points unchanged).

No sensitivity in this set makes PuD faster than processor-only, except the
naive-kernel strawman, or turns the F1 `k` gain into more than 2%. The `k`
gain at F4 shrinks with the SALP penalty (1.19x at 0 CK, 1.05x at 10 CK, vs
`k = 1`).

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
   unchanged, and changes the best step times by at most 0.04%. It helps
   only points whose transfers use 1–2 Banks: up to −8.0% (F4 `(1,16)`
   `k = 16`). The 2-Bank named point `(4,8)` `k = 1` loses its row-switch
   penalty: transfers fall from 941 to 776 µs of a 21 ms step. No point gets
   slower by more than 0.07%. The instance order remains the default.

## 10. Limitations

- **FP8 restricted domain (L0)**: no FP8 accuracy is claimed; timing and
  energy are data-independent. The corrected `l3-ftz` series bounds the cost
  of correctness (2–9% on the step).
- **Energy constants**: datasheet IDD maxima, the DDR3-era `+0.22E` rule, the
  SALP split for `k`, and `E_IO` of unknown provenance. PuD dynamic energy is
  ~6.7x the CACTI-based prior-art estimate. Envelopes exclude I/O.
- **No power cap and no tFAW for PuD ACTs**: the reported peaks are not
  enforced.
- **Calibrated analytical host**: memory-bound weight phases; in-cache host
  rates measured on one machine (shared, BIOS power settings not
  observable) and paired with a memory system it does not have; one
  dispatch per host phase. Excluded from the model (review R9): CPU
  transposition (ideal; §8 shows the V→H cost), cache coherence/flushes of
  PuD rows, PuD-row memory mapping (cacheability), host request-issue
  limits, OS/driver costs, host-side dispatch of the WR/RD transfer phases,
  cross-phase pipelining. `sum` and `max` bracket only the composition of
  the modeled terms, not these.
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
  (calibrated host model) checked the excluded points. It placed `(4,8)` and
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
> (W §10a). Model `phase5-3`, calibrated host model, `sum` composition,
> E4M3 L0 unless stated, refresh on. Capacity: `shared-io` packing, all
> layers resident; model weights live in separate memory, so the PuD DIMMs
> hold KV caches only ([U] 2026-11-25). Shapes: gpt3-6.7b and llama3.1-8b
> (llama3.1-70b is excluded at the user's direction, 2026-11-25; its earlier
> fixed-batch numbers remain in `data/` under the phase5-3 model). §5–§10 are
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
  host's analytical weight-read time and energy (H §5) stay as before for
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
channel; peak is the tFAW-window peak per DIMM. Figure:
[`capacity-throughput.svg`](../../../../experiments/pud_e2e_results/fig/capacity-throughput.svg).
Verified (run).

**gpt3-6.7b, best `(d,u)` per `k`:**

| k | best (d,u) by tokens/s | B | n_inst | row-sets/Bank | step us | PuD | readback | host acc | writes | other host | tokens/s (layer) | vs best k=1 | proc step us (same B) | proc tokens/s (same B) | PuD/proc speed | PuD layer+host GFLOPS/J | proc GFLOPS/J | DIMM peak tFAW W |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| k1-prada | (1,16) | 64 | 256 | 4 | 12,430 | 2,688 | 7,359 | 1,321 | 466 | 596 | 5,149 | 1.00x | 8,871 | 7,215 | 0.714 | 5.76 | 6.99 | 4.33 |
| k2-page-decoder | (4,8) | 64 | 256 | 1 | 9,075 | 5,385 | 1,841 | 326 | 927 | 596 | 7,052 | 1.37x | 8,871 | 7,215 | 0.977 | 10.32 | 6.99 | 4.40 |
| k4-page-decoder | (4,4) | 96 | 384 | 2 | 11,818 | 5,180 | 2,760 | 489 | 2,774 | 614 | 8,123 | 1.58x | 13,026 | 7,370 | 1.102 | 10.22 | 7.14 | 6.12 |
| k8-page-decoder | (4,4) | 96 | 384 | 1 | 9,186 | 2,549 | 2,760 | 489 | 2,774 | 614 | 10,450 | 2.03x | 13,026 | 7,370 | 1.418 | 11.35 | 7.14 | 8.86 |
| k16-page-decoder | (4,4) | 96 | 384 | 1 | 9,109 | 2,468 | 2,760 | 489 | 2,777 | 614 | 10,539 | 2.05x | 13,026 | 7,370 | 1.430 | 11.43 | 7.14 | 9.77 |

**llama3.1-8b, best `(d,u)` per `k`:**

| k | best (d,u) by tokens/s | B | n_inst | row-sets/Bank | step us | PuD | readback | host acc | writes | other host | tokens/s (layer) | vs best k=1 | proc step us (same B) | proc tokens/s (same B) | PuD/proc speed | PuD layer+host GFLOPS/J | proc GFLOPS/J | DIMM peak tFAW W |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| k1-prada | (1,16) | 256 | 256 | 4 | 47,847 | 10,758 | 29,440 | 5,284 | 1,850 | 514 | 5,350 | 1.00x | 9,140 | 28,010 | 0.191 | 4.21 | 19.10 | 4.39 |
| k2-page-decoder | (4,8) | 256 | 256 | 1 | 34,392 | 21,516 | 7,363 | 1,304 | 3,694 | 514 | 7,444 | 1.39x | 9,140 | 28,010 | 0.266 | 7.83 | 19.10 | 4.39 |
| k4-page-decoder | (4,4) | 384 | 384 | 2 | 45,387 | 20,729 | 11,040 | 1,956 | 11,075 | 588 | 8,460 | 1.58x | 13,526 | 28,389 | 0.298 | 7.54 | 19.36 | 6.19 |
| k8-page-decoder | (4,4) | 384 | 384 | 1 | 34,841 | 10,182 | 11,040 | 1,956 | 11,075 | 588 | 11,022 | 2.06x | 13,526 | 28,389 | 0.388 | 8.43 | 19.36 | 8.83 |
| k16-page-decoder | (4,4) | 384 | 384 | 1 | 34,536 | 9,873 | 11,040 | 1,956 | 11,079 | 588 | 11,119 | 2.08x | 13,526 | 28,389 | 0.392 | 8.49 | 19.36 | 9.82 |

**Every `(d,u)` at its own `B_max`** (`k = 1` and the best `k <= 16`),
gpt3-6.7b:

| (d,u) | B = B_max | k=1 step us | k=1 tokens/s | best k | step us | tokens/s | k gain | PuD/proc speed (same B) | PuD GFLOPS/J | proc GFLOPS/J |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| (1,1) | 64 | 19,348 | 3,308 | 16 | 16,827 | 3,803 | 1.15x | 0.527 | 3.65 | 6.99 |
| (1,2) | 112 | 26,968 | 4,153 | 16 | 22,607 | 4,954 | 1.19x | 0.668 | 4.79 | 7.19 |
| (2,1) | 112 | 35,202 | 3,182 | 16 | 22,126 | 5,062 | 1.59x | 0.683 | 4.86 | 7.19 |
| (1,4) | 104 | 22,086 | 4,709 | 16 | 18,053 | 5,761 | 1.22x | 0.779 | 5.59 | 7.17 |
| (2,2) | 104 | 26,741 | 3,889 | 16 | 14,646 | 7,101 | 1.83x | 0.960 | 6.88 | 7.17 |
| (4,1) | 104 | 33,558 | 3,099 | 16 | 17,440 | 5,963 | 1.92x | 0.806 | 5.73 | 7.17 |
| (1,8) | 96 | 19,047 | 5,040 | 16 | 15,340 | 6,258 | 1.24x | 0.849 | 6.10 | 7.14 |
| (2,4) | 96 | 21,975 | 4,369 | 16 | 10,848 | 8,850 | 2.03x | 1.201 | 8.67 | 7.14 |
| (4,2) | 96 | 25,479 | 3,768 | 16 | 10,676 | 8,992 | 2.39x | 1.220 | 8.78 | 7.14 |
| (8,1) | 96 | 31,405 | 3,057 | 16 | 14,741 | 6,512 | 2.13x | 0.884 | 6.28 | 7.14 |
| (1,16) | 64 | 12,430 | 5,149 | 16 | 10,354 | 6,181 | 1.20x | 0.857 | 6.19 | 6.99 |
| (2,8) | 96 | 20,584 | 4,664 | 16 | 10,364 | 9,263 | 1.99x | 1.257 | 9.69 | 7.14 |
| (4,4) | 96 | 22,716 | 4,226 | 16 | 9,109 | 10,539 | 2.49x | 1.430 | 11.43 | 7.14 |
| (8,2) | 96 | 25,879 | 3,710 | 16 | 10,556 | 9,094 | 2.45x | 1.234 | 9.75 | 7.14 |
| (16,1) | 64 | 21,266 | 3,010 | 16 | 11,444 | 5,593 | 1.86x | 0.775 | 6.10 | 6.99 |
| (2,16) | 64 | 13,477 | 4,749 | 8 | 9,090 | 7,041 | 1.48x | 0.976 | 8.97 | 6.99 |
| (4,8) | 64 | 14,423 | 4,437 | 8 | 8,611 | 7,432 | 1.67x | 1.030 | 10.84 | 6.99 |
| (8,4) | 64 | 15,591 | 4,105 | 8 | 9,072 | 7,054 | 1.72x | 0.978 | 10.60 | 6.99 |
| (16,2) | 64 | 17,562 | 3,644 | 8 | 10,680 | 5,993 | 1.64x | 0.831 | 8.46 | 6.99 |

llama3.1-8b:

| (d,u) | B = B_max | k=1 step us | k=1 tokens/s | best k | step us | tokens/s | k gain | PuD/proc speed (same B) | PuD GFLOPS/J | proc GFLOPS/J |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| (1,1) | 256 | 75,496 | 3,391 | 16 | 65,424 | 3,913 | 1.15x | 0.140 | 2.63 | 19.10 |
| (1,2) | 448 | 105,980 | 4,227 | 16 | 88,530 | 5,060 | 1.20x | 0.178 | 3.42 | 19.43 |
| (2,1) | 448 | 138,901 | 3,225 | 16 | 86,608 | 5,173 | 1.60x | 0.181 | 3.47 | 19.43 |
| (1,4) | 416 | 86,445 | 4,812 | 16 | 70,314 | 5,916 | 1.23x | 0.208 | 4.02 | 19.40 |
| (2,2) | 416 | 105,001 | 3,962 | 16 | 56,695 | 7,337 | 1.85x | 0.258 | 4.98 | 19.40 |
| (4,1) | 416 | 132,311 | 3,144 | 16 | 67,867 | 6,130 | 1.95x | 0.215 | 4.12 | 19.40 |
| (1,8) | 384 | 74,299 | 5,168 | 16 | 59,472 | 6,457 | 1.25x | 0.227 | 4.40 | 19.36 |
| (2,4) | 384 | 85,953 | 4,468 | 16 | 41,502 | 9,252 | 2.07x | 0.326 | 6.35 | 19.36 |
| (4,2) | 384 | 100,066 | 3,837 | 16 | 40,818 | 9,408 | 2.45x | 0.331 | 6.43 | 19.36 |
| (8,1) | 384 | 123,702 | 3,104 | 16 | 57,077 | 6,728 | 2.17x | 0.237 | 4.54 | 19.36 |
| (1,16) | 256 | 47,847 | 5,350 | 16 | 39,518 | 6,478 | 1.21x | 0.231 | 4.55 | 19.10 |
| (2,8) | 384 | 80,403 | 4,776 | 16 | 39,555 | 9,708 | 2.03x | 0.342 | 7.13 | 19.36 |
| (4,4) | 384 | 88,989 | 4,315 | 16 | 34,536 | 11,119 | 2.58x | 0.392 | 8.49 | 19.36 |
| (8,2) | 384 | 101,535 | 3,782 | 16 | 40,330 | 9,521 | 2.52x | 0.335 | 7.17 | 19.36 |
| (16,1) | 256 | 83,134 | 3,079 | 16 | 43,877 | 5,834 | 1.89x | 0.208 | 4.47 | 19.10 |
| (2,16) | 256 | 51,945 | 4,928 | 8 | 34,461 | 7,429 | 1.51x | 0.265 | 6.74 | 19.10 |
| (4,8) | 256 | 55,812 | 4,587 | 8 | 32,564 | 7,861 | 1.71x | 0.281 | 8.26 | 19.10 |
| (8,4) | 256 | 60,510 | 4,231 | 8 | 34,381 | 7,446 | 1.76x | 0.266 | 8.07 | 19.10 |
| (16,2) | 256 | 68,416 | 3,742 | 8 | 40,824 | 6,271 | 1.68x | 0.224 | 6.32 | 19.10 |

**Each system at its own capacity-limited batch** (processor-only stores
only K+V, so it holds the larger batch):

| shape | PuD best | PuD B | PuD step us | PuD tokens/s | PuD GFLOPS/J | proc own B_max | proc step us | proc tokens/s | proc GFLOPS/J | PuD/proc throughput |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | k=1 (1,16) | 64 | 12,430 | 5,149 | 5.76 | 128 | 17,181 | 7,450 | 7.22 | 0.691 |
| gpt3-6.7b | k=16 (4,4) | 96 | 9,109 | 10,539 | 11.43 | 128 | 17,181 | 7,450 | 7.22 | 1.415 |
| llama3.1-8b | k=1 (1,16) | 256 | 47,847 | 5,350 | 4.21 | 512 | 17,913 | 28,582 | 19.49 | 0.187 |
| llama3.1-8b | k=16 (4,4) | 384 | 34,536 | 11,119 | 8.49 | 512 | 17,913 | 28,582 | 19.49 | 0.389 |

What the capacity-derived batch shows:

1. **The capacity-filled load is the F16 regime or beyond, not F1.** One
   layer's active instances (256–448 per channel) occupy 32 (`d*u = 32`) to
   896 (`(1,2)`) of the 1,024 subarray pairs, i.e. 2–56 row-sets per Bank at
   `k = 1` (`(4,4)` at `B = 384`: 96 pairs, 6 per Bank). So the slides-batch
   conclusion "16 Banks already supply the row-set parallelism, `k` buys
   <= 2%" (§5.2) does not describe a capacity-filled DIMM.
2. **`k` matters for both shapes.** The best throughput at `k >= 8` is
   2.03–2.08x the best `k = 1` (gpt3 10,539 vs 5,149 tokens/s; llama3.1-8b
   11,119 vs 5,350); `k = 2` gives 1.37–1.39x and `k = 4` 1.58x. `k = 8`
   captures 99% of the `k = 16` throughput. Per `(d,u)`, `k` gains
   1.15–1.25x at `d = 1` (PuD is a small share) and 1.5–2.6x at `d >= 2`.
3. **The capacity vs per-step-time trade-off.** At `k = 1` throughput is
   nearly flat in `(d,u)` (3.0–5.4 k tokens/s): a larger `B` (small `d*u`)
   is paid for by proportionally more row-sets per Bank and more readback,
   and the best `k = 1` point is the *smallest* batch at `d = 1`
   (`(1,16)`, `B = 64`/256: least readback per instance). With `k >= 8` the
   row-sets of a mid-size `d*u = 16` layer run one per Bank, and `(4,4)` at
   `B = 96`/384 wins: it is neither the largest batch (`(1,2)`/`(2,1)`:
   112/448, 4.9–5.2 k tokens/s, readback-bound) nor the fastest step
   (`(4,8)`, `B = 64`/256: 8.6 ms / 32.6 ms but 1.5x fewer tokens per step).
4. **PuD vs processor-only at equal batch.** gpt3-6.7b (MHA, `G = 1`):
   `k = 1` stays slower (best 0.714x at `B = 64`; 0.98x at `(4,8)` `k = 2`),
   `k = 4` reaches 1.10x and `k = 8, 16` **1.42–1.43x** at `B = 96` (9.1 vs
   13.0 ms per step). 6 of 19 `(d,u)` are faster than processor-only at
   their best `k`. llama3.1-8b (GQA `G = 4`): 0.19x at `k = 1`, at most
   **0.39x** at `k = 16`; readback (`G*128*L/d` per query) and writes stay
   11 ms each per step. The slides-batch GPT-3 F16 PuD-faster result (1.25x,
   `B = 64`) survives and grows at the larger capacity-filled batch, but
   only in the `shared-io` packing.
5. **Against processor-only at its own capacity** (it holds 128 / 512
   requests): gpt3-6.7b PuD `k = 16` `(4,4)` delivers 1.41x the processor's
   throughput (10,539 vs 7,450 tokens/s) with 25% fewer requests resident;
   at `k = 1` 0.69x. llama3.1-8b PuD delivers 0.39x (`k = 16`) / 0.19x
   (`k = 1`) of the processor's 28,582 tokens/s.
6. **Energy.** Layer+host GFLOPS/J at equal batch: gpt3-6.7b 11.43 (`k = 16`)
   vs 7.14 (1.60x; 5.76 at `k = 1`), llama3.1-8b 8.49 vs 19.36 (0.44x). PuD
   DRAM energy per step at gpt3 `(4,4)` `k = 16` is 34.9 vs 36.4 mJ
   (processor-only) per channel; host energy (duration x assumed power)
   140 vs 244 mJ. llama3.1-8b `(4,4)` `k = 16`: 139 vs 37 mJ DRAM.
7. **Peak power** per DIMM (tFAW window) rises with `k` at these loads:
   4.4 W (`k = 1`, 1.75x IDD7) to 8.8–9.8 W at `k = 8, 16` for `(4,4)`
   (3.5–3.9x IDD7; 14.9–17.7 W under the linear-`k` upper bound). The
   `d*u = 32` points peak lower (3.8–4.4 W) because fewer row-sets run.
   No power cap is modeled (E §1): the `k`-gain points are the ones a power
   or tFAW limit on PuD ACTs would cut first.
8. **Geometry.** Because fixed-batch timing and energy are identical at 512
   and 1,024 rows (§11.1) and `B_max` of the best point `(4,4)` is the same
   (96 / 384) in both, the headline numbers of this section are the same
   under 1,024-row `shared-io` capacity (Inferred from Verified parts). The
   geometry choice matters for the small-`d*u`, capacity-maximal points
   (+7–8% `B` at 1,024) and for which `(d,u)` exist at all without the
   split.
9. **Checks**: all 190 runs are capacity-feasible, their active layer is
   aligned to its `k`-sets (`capacity.layer_aligned_to_k_sets`), all
   resident layers together touch 100% of the subarrays, and the simulated
   placement is the Bank-first one of W §10a. 102 of the 190 runs have a
   PuD phase above 0.7 command-bus utilization (flagged, H §1), mostly
   `k <= 2` with many row-sets; the `k = 16` best points are at 0.29.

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
  limited by their sum) was screened at the capacity-derived batch for all
  19 x 19 pairs and `k <= 16`: each kind's transfer and accumulation time
  scaled linearly with the batch and its PuD time with its sequential
  row-sets per Bank (V4), from the uniform runs (this reproduces the 190
  uniform points within 0.5%). No mixed pair beats the uniform best: the
  best mixed pairs (`(4,4)` with `(2,8)` or `(8,2)`) reach 9,869 (gpt3) and
  10,377 (llama3.1-8b) tokens/s, 6–7% below `(4,4)/(4,4)`. Score and Context
  cost the same functions of `(d,u)` (same programs, readback `128*L/d`,
  writes `128*L/u`, row-sets `N_col/65536`), and capacity depends on both
  through a sum, so the uniform optimum is also the joint one. Generator
  support for unequal pairs was therefore not added (W §10a). Screen,
  not simulation: Inferred from Verified runs.

### 11.7 Host-rate, composition, SALP-penalty and transposition sensitivity

**Host-rate axis** (`breakeven.py --cap`: every one of the 190 points
recomposed with all host rates scaled, best `(d,u)` re-chosen by throughput
at every value, processor-only at the same batch; validated against 32
re-simulated points within 0.04%, `data/breakeven-cap-validation.csv`).
Speed vs processor-only (best `(d,u)`):

| shape | rule | host rate | k=1 | k=4 | k=8 | k=16 |
| --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | sum | compute 0 | 0.718 (1,16) | 1.033 (4,4) | 1.346 (4,4) | 1.359 (4,4) |
| gpt3-6.7b | sum | 4x | 0.717 (1,16) | 1.051 (4,4) | 1.365 (4,4) | 1.377 (4,4) |
| gpt3-6.7b | sum | 2x | 0.716 (1,16) | 1.068 (4,4) | 1.383 (4,4) | 1.395 (4,4) |
| gpt3-6.7b | sum | 1x | 0.714 (1,16) | 1.102 (4,4) | 1.418 (4,4) | 1.430 (4,4) |
| gpt3-6.7b | sum | 0.5x | 0.710 (1,16) | 1.166 (4,4) | 1.482 (4,4) | 1.494 (4,4) |
| gpt3-6.7b | sum | 0.25x | 0.749 (4,8) | 1.278 (4,4) | 1.591 (4,4) | 1.603 (4,4) |
| gpt3-6.7b | sum | 0.125x | 0.902 (4,8) | 1.457 (4,4) | 1.797 (8,2) | 1.809 (8,2) |
| gpt3-6.7b | max | compute 0 | 0.718 (1,16) | 1.033 (4,4) | 1.346 (4,4) | 1.359 (4,4) |
| gpt3-6.7b | max | 4x | 0.719 (1,16) | 1.033 (4,4) | 1.346 (4,4) | 1.358 (4,4) |
| gpt3-6.7b | max | 2x | 0.719 (1,16) | 1.033 (4,4) | 1.346 (4,4) | 1.358 (4,4) |
| gpt3-6.7b | max | 1x | 0.719 (1,16) | 1.033 (4,4) | 1.345 (4,4) | 1.357 (4,4) |
| gpt3-6.7b | max | 0.5x | 0.720 (1,16) | 1.033 (4,4) | 1.344 (4,4) | 1.356 (4,4) |
| gpt3-6.7b | max | 0.25x | 0.721 (1,16) | 1.033 (4,4) | 1.342 (4,4) | 1.354 (4,4) |
| gpt3-6.7b | max | 0.125x | 0.563 (1,16) | 0.940 (4,4) | 1.185 (4,4) | 1.194 (4,4) |
| llama3.1-8b | sum | compute 0 | 0.184 (1,16) | 0.267 (4,4) | 0.352 (4,4) | 0.356 (4,4) |
| llama3.1-8b | sum | 4x | 0.186 (1,16) | 0.275 (4,4) | 0.362 (4,4) | 0.365 (4,4) |
| llama3.1-8b | sum | 2x | 0.188 (1,16) | 0.283 (4,4) | 0.371 (4,4) | 0.374 (4,4) |
| llama3.1-8b | sum | 1x | 0.191 (1,16) | 0.298 (4,4) | 0.388 (4,4) | 0.392 (4,4) |
| llama3.1-8b | sum | 0.5x | 0.197 (1,16) | 0.327 (4,4) | 0.420 (4,4) | 0.423 (4,4) |
| llama3.1-8b | sum | 0.25x | 0.218 (4,8) | 0.377 (4,4) | 0.474 (4,4) | 0.477 (4,4) |
| llama3.1-8b | sum | 0.125x | 0.280 (4,8) | 0.463 (8,4) | 0.567 (8,2) | 0.571 (8,2) |
| llama3.1-8b | max | compute 0 | 0.184 (1,16) | 0.267 (4,4) | 0.352 (4,4) | 0.356 (4,4) |
| llama3.1-8b | max | 4x | 0.185 (1,16) | 0.267 (4,4) | 0.353 (4,4) | 0.356 (4,4) |
| llama3.1-8b | max | 2x | 0.185 (1,16) | 0.268 (4,4) | 0.354 (4,4) | 0.357 (4,4) |
| llama3.1-8b | max | 1x | 0.186 (1,16) | 0.269 (4,4) | 0.355 (4,4) | 0.358 (4,4) |
| llama3.1-8b | max | 0.5x | 0.187 (1,16) | 0.271 (4,4) | 0.358 (4,4) | 0.361 (4,4) |
| llama3.1-8b | max | 0.25x | 0.191 (1,16) | 0.275 (4,4) | 0.363 (4,4) | 0.366 (4,4) |
| llama3.1-8b | max | 0.125x | 0.197 (1,16) | 0.334 (4,4) | 0.426 (4,4) | 0.429 (4,4) |

Nearest break-even over the two shapes (`k <= 16`, `data/breakeven-cap.csv`):

| term | rule | criterion | nearest slower/cheaper | nearest faster/costlier |
| --- | --- | --- | --- | --- |
| all | sum | best_du_changes | 0.354x (gpt3-6.7b Cap k1) | none |
| all | sum | ratio_moves_5pct | 0.595x (llama3.1-8b Cap k2) | 2x (llama3.1-8b Cap k2) |
| all | sum | pud_faster_flips | 0.707x (gpt3-6.7b Cap k2) | none |
| all | max | best_du_changes | 0.105x (gpt3-6.7b Cap k1) | none |
| all | max | ratio_moves_5pct | 0.149x (gpt3-6.7b Cap k1) | none |
| all | max | pud_faster_flips | 0.149x (gpt3-6.7b Cap k4) | none |
| accumulation | sum | best_du_changes | 0.354x (gpt3-6.7b Cap k1) | none |
| accumulation | sum | ratio_moves_5pct | 0.595x (gpt3-6.7b Cap k1) | 2x (gpt3-6.7b Cap k1) |
| accumulation | sum | pud_faster_flips | 0.25x (gpt3-6.7b Cap k4) | 2.83x (gpt3-6.7b Cap k2) |
| accumulation | max | best_du_changes | 0.105x (gpt3-6.7b Cap k1) | none |
| accumulation | max | ratio_moves_5pct | 0.149x (gpt3-6.7b Cap k1) | none |
| accumulation | max | pud_faster_flips | 0.149x (gpt3-6.7b Cap k4) | none |
| softmax | sum | best_du_changes | none | none |
| softmax | sum | ratio_moves_5pct | 0.125x (llama3.1-8b Cap k1) | none |
| softmax | sum | pud_faster_flips | none | none |
| softmax | max | best_du_changes | none | none |
| softmax | max | ratio_moves_5pct | 0.125x (llama3.1-8b Cap k1) | none |
| softmax | max | pud_faster_flips | none | none |
| baseline | sum | best_du_changes | none | none |
| baseline | sum | ratio_moves_5pct | 0.707x (llama3.1-8b Cap k1) | 1.68x (llama3.1-8b Cap k1) |
| baseline | sum | pud_faster_flips | 0.707x (gpt3-6.7b Cap k2) | 11.3x (gpt3-6.7b Cap k4) |
| baseline | max | best_du_changes | none | none |
| baseline | max | ratio_moves_5pct | 0.149x (llama3.1-8b Cap k1) | none |
| baseline | max | pud_faster_flips | 0.105x (gpt3-6.7b Cap k2) | none |
| dispatch | sum | best_du_changes | none | 304.4 us (gpt3-6.7b Cap k1) |
| dispatch | sum | ratio_moves_5pct | none | 215.3 us (llama3.1-8b Cap k1) |
| dispatch | sum | pud_faster_flips | none | none |
| dispatch | max | best_du_changes | none | 304.4 us (gpt3-6.7b Cap k1) |
| dispatch | max | ratio_moves_5pct | none | 181.0 us (llama3.1-8b Cap k1) |
| dispatch | max | pud_faster_flips | none | none |

- **GPT-3 at `k >= 8` stays PuD-faster across the whole axis** under both
  compositions: 1.35–1.81x (`sum`) and 1.19–1.36x (`max`) from compute 0 to
  0.125x of the calibrated host. No all-term host rate in 1/128–128x flips
  it; only the accumulation rate alone at <= 0.088x (`sum`) / 0.074x
  (`max`) does, below the cold-cache `C_hi` rate. At `k = 4` the margin is
  thin: 1.03x under `max` and at compute 0, flipping at 0.149x (`max`).
  `k = 1` is never PuD-faster.
- **GQA stays behind everywhere**: llama3.1-8b at most 0.57x (`k = 16`,
  0.125x host under `sum`, where the processor's dot products dominate) and
  0.36–0.43x under `max`.
- Under `sum` a slower host favors PuD (the processor-only dot products,
  ~1 MAC per K byte at `G = 1`, cost more than PuD's accumulation at
  `d = 4`); under `max` both hide their compute and the ratio is flat.

**Simulated sensitivities at the best points** (step change vs default /
speed vs processor-only at the same batch, `data/cap-sens-r512.csv`):

| parameter | gpt3 (1,16) k=1 | gpt3 (4,4) k=4 | gpt3 (4,4) k=8 | gpt3 (4,4) k=16 | 8B (1,16) k=1 | 8B (4,4) k=4 | 8B (4,4) k=8 | 8B (4,4) k=16 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| default | 12,430 us / 0.714 | 11,818 us / 1.102 | 9,186 us / 1.418 | 9,109 us / 1.430 | 47,847 us / 0.191 | 45,387 us / 0.298 | 34,841 us / 0.388 | 34,536 us / 0.392 |
| salp_penalty=2 | - | +2.6% / 1.074 | +1.7% / 1.394 | +2.0% / 1.401 | - | +2.7% / 0.290 | +1.9% / 0.381 | +2.1% / 0.383 |
| salp_penalty=5 | - | +6.7% / 1.033 | +4.8% / 1.354 | +5.0% / 1.363 | - | +7.0% / 0.279 | +5.1% / 0.369 | +5.2% / 0.372 |
| salp_penalty=10 | - | +14.0% / 0.967 | +9.3% / 1.297 | +9.9% / 1.302 | - | +14.6% / 0.260 | +9.9% / 0.353 | +10.5% / 0.355 |
| transposition=cpu_v2h | +16.9% / 0.610 | +6.9% / 1.032 | +8.8% / 1.304 | +8.9% / 1.314 | +17.6% / 0.162 | +7.1% / 0.278 | +9.3% / 0.355 | +9.3% / 0.358 |
| host_overlap=max | -10.6% / 0.719 | -4.1% / 1.033 | -5.3% / 1.346 | -5.4% / 1.357 | -11.0% / 0.186 | -4.3% / 0.269 | -5.6% / 0.355 | -5.7% / 0.358 |
| host_rate_scale=0,host_overlap=sum | -10.8% / 0.718 | - | - | -5.7% / 1.359 | -11.2% / 0.184 | - | - | -6.0% / 0.356 |
| host_rate_scale=0,host_overlap=max | -10.8% / 0.718 | - | - | -5.7% / 1.359 | -11.2% / 0.184 | - | - | -6.0% / 0.356 |
| host_rate_scale=0.25,host_overlap=sum | +32.4% / 0.704 | - | - | +17.1% / 1.603 | +33.6% / 0.205 | - | - | +18.1% / 0.477 |
| host_rate_scale=0.25,host_overlap=max | -10.1% / 0.721 | - | - | -4.3% / 1.354 | -10.5% / 0.191 | - | - | -4.6% / 0.366 |
| host_rate_scale=4,host_overlap=sum | -8.1% / 0.717 | - | - | -4.3% / 1.377 | -8.4% / 0.186 | - | - | -4.5% / 0.365 |
| host_rate_scale=4,host_overlap=max | -10.7% / 0.718 | - | - | -5.6% / 1.358 | -11.2% / 0.185 | - | - | -5.9% / 0.356 |

- *SALP local-edge penalty* (W §5, per `k > 1` PuD edge): 2 / 5 / 10 CK
  cost +1.7–2.7% / +4.8–7.0% / +9.3–14.6%. GPT-3 `k >= 8` stays 1.30x
  faster at 10 CK; `k = 4` drops below parity (0.97x) at 10 CK.
- *CPU transposition* of the read-back partial sums (V→H, H §10): +6.9–9.3%
  at the `k >= 4` best points, +17–18% at `k = 1`; GPT-3 `k >= 8` stays
  1.30–1.31x, `k = 4` 1.03x.
- *`host_overlap = max`*: −4% to −11% on the PuD step; the ratio moves
  toward parity for both systems (GPT-3 1.35–1.36x at `k >= 8`).
- The re-simulated host-rate points match the recomposed axis above
  (e.g. GPT-3 `k = 16` 0.25x `sum`: 1.603 both).

### 11.8 Formats and corrected FP8 at the capacity-derived batch

`data/cap-formats-r512.csv`: INT8, FP8 E5M2 (L0) and the corrected FP8 E4M3
(`l3-ftz`, optimized adder) at their own capacity-derived batch (the row
budget depends on the format's temporaries; `B` of the best points is the
same 96 / 384), every `(d,u)` with `d*u >= 4`, `k = 1` and `k = 8`. Best
`(d,u)` by throughput, tokens/s / speed vs processor-only at the same batch
and format:

| shape | k | E4M3 L0: best (d,u), B, tokens/s / speed vs proc | INT8: best (d,u), B, tokens/s / speed vs proc | E5M2 L0: best (d,u), B, tokens/s / speed vs proc | E4M3 l3-ftz: best (d,u), B, tokens/s / speed vs proc |
| --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | 1 | (1,16) B=64 5,149 / 0.714 | (8,4) B=64 7,010 / 0.902 | (2,16) B=64 5,181 / 0.720 | (2,16) B=64 4,887 / 0.677 |
| gpt3-6.7b | 8 | (4,4) B=96 10,450 / 1.418 | (4,4) B=96 12,560 / 1.580 | (4,4) B=96 10,921 / 1.486 | (4,4) B=96 10,788 / 1.464 |
| llama3.1-8b | 1 | (1,16) B=256 5,350 / 0.191 | (4,8) B=256 7,392 / 0.241 | (2,16) B=256 5,387 / 0.193 | (2,16) B=256 5,068 / 0.181 |
| llama3.1-8b | 8 | (4,4) B=384 11,022 / 0.388 | (4,4) B=384 13,390 / 0.430 | (4,4) B=384 11,541 / 0.408 | (4,4) B=384 11,395 / 0.401 |

- No conclusion changes. `(4,4)` stays the best `k = 8` point in every
  format; `k = 8` gains 1.8–2.3x over `k = 1` in every format.
- INT8 is the fastest (the bit-serial INT8 ADD is 46 primitives, and the
  host's INT8 accumulation is 2.9x faster than FP8 decode-bound): GPT-3
  1.58x processor-only at `k = 8` (processor-only also uses INT8 VNNI
  kernels), llama3.1-8b 0.43x; at `k = 1` GPT-3 reaches 0.90x but stays
  slower.
- The corrected FP8 (`l3-ftz`) costs 5% at `k = 1` (`d = 2` points, MUL
  482 vs 318 primitives) and is 3% *faster* at `k = 8` (`d = 4`: its
  optimized ADD is 916 vs 1,331 primitives): correct FP8 arithmetic does not
  weaken the GPT-3 result (1.46x). E5M2 is within 5% of E4M3.
- 32 of the 64 runs per format are bus-flagged (> 0.7 in a PuD phase), all
  at `k = 1`.


### 11.9 Assumptions, what was not done

- Layer counts (32, 32) are public model configurations, not in the decks
  [A]. Weights live in separate memory ([U]); their analytical read time and
  energy are those of H §5 for both systems.
- llama3.1-70b is excluded ([U] 2026-11-25).
- Same-layer stacking (where `s > layers`, `(1,1)`) and partial `k`-set
  alignment are not simulated; the `(1,1)` points are capped at one band of
  a layer per column range.
- The capacity-derived runs use the `shared-io` packing, which is a W §10a
  [P] proposal: the layout as implemented stores far fewer requests (§11.3).
  Its correctness rests on the replay's check that a PuD phase leaves input,
  vector and constant rows unchanged; a non-active layer sharing a lockstep
  set is only read.
- Unequal Score/Context `(d,u)` were screened, not simulated (§11.6).
- The 4Gb x8 (64 x 512) alternative is analysis only (no 4Gb profile or IDD
  constants).
- Not at the capacity-derived batch: `k64-ideal`, transfer granularity and
  order, energy-constant sensitivities, host power; the secondary formats
  and the corrected FP8 variant at `k = 1, 8` and `d*u >= 4` only.

## 12. Reproduce

```text
./build.sh
python -m experiments.pud_e2e_results.sweep --series all --exclude grid-e4m3-F16 calibration-legacy gpt3-f16-axis --jobs 56
python -m experiments.pud_e2e_results.sweep --series grid-e4m3-F16 calibration-legacy gpt3-f16-axis --jobs 6   # 10-20 GB per F16 run
python -m experiments.pud_e2e_results.calibrate
python -m experiments.pud_e2e_results.breakeven                     # §5.7: recomposed host-rate axis
python -m experiments.pud_e2e_results.report                        # figures + tables
python3 experiments/host_kernels/derive_params.py                   # [M] host parameters and fit residuals
# §11 (r512 geometry, capacity-derived batch; 10-23 GB per k <= 2 run, use <= 10 jobs on 251 GiB)
python -m experiments.pud_e2e_results.sweep --series cap-e4m3-r512 --jobs 10
python -m experiments.pud_e2e_results.sweep --series cap-proc fixed-r512 --jobs 8
python -m experiments.pud_e2e_results.sweep --series cap-sens-r512 cap-formats-r512 --jobs 8
python -m experiments.pud_e2e_results.breakeven --cap               # §11.7: rate-axis-cap, breakeven-cap(-validation)
python -m experiments.pud_e2e_results.capacity_report               # data/capacity.csv, §11 tables, figure
```

Raw per-run records (`result.json`, energy records, window traces) stay under
`build/pud-e2e/p5/` and are not committed.
