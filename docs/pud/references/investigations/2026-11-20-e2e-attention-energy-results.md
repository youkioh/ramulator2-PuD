# End-to-end PuD attention on one DDR4 channel: latency, energy, and what `k` buys

Investigation date: 2026-11-20. Branch `feature/pud-energy-e2e` (Phase 5 of
the [energy/e2e plan](../../plans/completed/pud-energy-e2e-implementation-plan.md)).
This is a results snapshot, not a decision. The modeling choices it relies on
are the three Proposed decisions
([workload](../../decisions/pud-fullrow-salp-du-workload.md) **W**,
[energy](../../decisions/pud-energy-power-model.md) **E**,
[e2e host model](../../decisions/pud-e2e-attention-host-model.md) **H**).

> **Note (2026-11-24): produced with `n_energy_fraction = 0.504`.** Every
> energy and power number in this report, its CSVs and figures was simulated
> with the old `N` energy default (`N = 0.504E`, `MODEL_VERSION phase5-1`).
> The default is now 0.88 ([E §2](../../decisions/pud-energy-power-model.md);
> tools report §9); the results have **not** been regenerated, so no table mixes
> the two settings. Size of the change, computed exactly from the cached
> per-run energy records (`pud_n` is linear in the fraction; two points
> cross-checked against full 0.88 simulations, tools §9.5): PuD dynamic energy
> +1.6–3.2% (median +1.9%) over all 2,963 runs, DRAM total +0.06–2.4%
> (median +0.4%), DRAM + host +0.01–0.75%; e.g. llama3.1-8b FP8 F1 `k = 1`
> (1,4): PuD dynamic 1,026.2 → 1,048.1 uJ, DRAM total 9,253.5 → 9,275.4 uJ;
> (4,8): 4,097.3 → 4,172.3 and 18,531.3 → 18,606.3 uJ. Latency, throughput,
> bus and data-movement columns, conventional/I/O/background/refresh/host
> energy, and the processor-only baselines are unaffected. FLOPS/J and
> average power shift by the DRAM-total ratio. Peak power is unchanged at the
> two re-simulated points (no `N` in the tFAW window) but is not guaranteed
> unchanged elsewhere, especially for the 1 us window. A refresh needs a rerun
> of `sweep --series all` and `report` (`MODEL_VERSION phase5-2` forces it);
> `calibrate` is unaffected (no PuD commands in its energy streams).

Evidence labels:

- **Verified (run)**: produced by the committed scripts in
  [`experiments/pud_e2e_results/`](../../../../experiments/pud_e2e_results/)
  (CSV in `data/`, figures in `fig/`). Every number in a table is a column of
  those CSVs or a ratio of two.
- **Assumption [A]**: a configurable modeling value (table in §2). Results
  depend on it; §8 varies the ones that could flip a conclusion.
- **Inferred**: reasoning from Verified material.

## 1. Summary

1. **Without DRAM circuit changes (`k = 1`, full-row PRADA), PuD attention is
   slower than processor-only execution for every shape and load.** The best
   `(d,u)` per shape takes 1.36x (GPT-3 6.7B GEMV), 4.53x (Llama 3.1 8B GQA)
   and 4.70x (Llama 3.1 70B GQA) the simulated processor-only step time at the
   W §9 load, 1.4x–8x at 4x the load and 1.5x–11x at 16x (§5.1, §5.2).
   Verified (run).
2. **The limit is host-side data movement, not PuD compute.** At the best
   `k = 1` points PuD compute is 13–23% of the step; partial-sum readback,
   host input writes and host accumulation are 48–75%. Without in-DRAM
   reduction, the read-back bytes are `G*128*L*(1/d_s + 1/d_c)` per instance,
   i.e. `G*(1/d_s+1/d_c)/2` times the K+V bytes a processor reads; `d = 1`
   (the only `d` whose PuD time is small) reads back `G` times K+V. Verified
   (run) + Inferred.
3. **What `k` buys depends on whether the 16 Banks already supply the
   row-set parallelism.** At the W §9 load (16 instances per channel) the
   best `k = 1` layout already has one row-set per Bank; `k > 1` gains at most
   2% (fewer commands on a 74%-busy command bus) and `k >= 8` loses because
   the same work collapses into 1–2 Banks, whose transfers run at 4.4–6.8
   CK/burst instead of 4.2. At 4x the load (64 instances, or `L = 8192`),
   `k` lets the layout keep `d = 2` with one row-set per Bank: step time
   improves 1.14x (`k = 2`) to 1.18x (`k = 4..16`), and stops there. At 16x
   the load (256 instances, a KV-cache-resident DIMM) `k = 1` needs 4
   sequential row-sets per Bank and `k = 4..16` gains 1.69–1.79x; the GEMV
   then runs **1.10–1.14x faster than processor-only** (`k >= 4`), the GQA
   shapes stay >= 3.3x slower. `k64-ideal` is worse than `k = 16` at every
   load. Verified (run).
4. **Where the host-side cost overtakes.** For a fixed `k` the PuD term falls
   with `d*u`, and the read-back term rises as `1/d`, writes as `1/u`, and host
   accumulation as `1/d`. Every best point sits where one more halving of `d`
   or `u` would add more readback/write time than it removes PuD time; at
   `k = 16` the optimum moves from `(2,4)` to `(2,2)`: PuD 1.84 ms but writes
   3.69 ms. The user's picture "split further and readout dominates" holds,
   but in this model readout volume is set by `d`, not by `k`: `k` only makes
   a smaller `(d,u)` affordable in PuD time. Verified (run) + Inferred.
5. **Energy.** PuD DRAM energy per step is 5.7x (llama3.1-8b) the
   processor-only DRAM energy at the W §9 load, dominated by I/O (41%,
   mostly read-back) and background over the longer step; with host power
   the layer FLOPS/J is 3.4 vs 13.7 GFLOPS/J (processor-only). The only near-parity case
   is the GEMV at 4x load with `k = 4` (6.38 vs 6.49 GFLOPS/J, layer+host).
   Verified (run).
6. **Peak power** in the tFAW window reaches 4.3–4.8 W per DIMM at `k = 1`
   (1.7–1.9x the IDD7 envelope, 3.1–3.5x the tFAW envelope; the processor-only
   read stream itself peaks at 3.9 W, 1.55x IDD7, mostly I/O). `k = 4`
   lowers the tFAW-window peak to 3.9 W (fewer PuD commands per window);
   under the linear-`k` upper bound the wider sets reach 5.9 W (F4 `k = 4`),
   6.6 W (`k = 16`) and 12.7 W (`k64-ideal`).
7. **The frontend had an admission artifact** that starved one of two Bank
   chains (two-Bank whole-row streams at 5.2 instead of 4.2 CK/burst); it was
   fixed (§4) before the sweep. The remaining slow few-Bank transfers of the
   d/u traces are modeled DDR4 timing (row switches exposed by the
   instance-major record order and `nCCDL` for one Bank), §9.

## 2. Setup and assumptions

One DDR4-2400R channel, one 8Gb x8 1-rank DIMM (`DDR4_PuD_Movement`,
`MIMDRAM_DDR4_8Gb_x8_v1`), FRFCFS, Open row, RoBaRaCoCh, `AllBank` refresh,
`write_completion_delay = true`, `pud_subarray_set_max = 16` (`k = 64` with
the ideal flag, labeled `k64-ideal`). One decode step of one attention layer,
phases strictly sequential (H §6). Formats FP8 E4M3 (primary), INT8, FP8 E5M2;
arithmetic L0 = existing restricted-domain FP8 ADD/MUL (no FP8 accuracy is
claimed, W Open issues) or the opt-in corrected `l3-ftz` with the optimized
adder.

| Parameter | Value | Label | Effect |
| --- | --- | --- | --- |
| `C_sys` (channels; sets `n_inst = B*H_kv/C_sys`) | 8 | [A] | 16 instances/channel at W §9 |
| Shapes (H_q, H_kv, G, d_model, L, B) | W §9 (70B `B = 16` [A]) | [U]/[A] | |
| Loads | F1 = W §9; F4/F16 = batch x4/x16; L8192 | Phase 5 | §5.2 |
| `BW_peak` | 19.2 GB/s | [P] | analytical baseline, cross-check |
| `eta_mem` (host weight phases) | 0.85 | [A] | §8 |
| weights / activations | 1 B / 1 B | [A] | host phases |
| `host_accumulate_rate` | 1,024 adds/ns/socket | [A] | §8 |
| `P_idle` / `P_active` per socket | 50 / 150 W | [A] | §8 |
| Energy constants | Micron 8Gb x8 DDR4-2400 IDD maxima (E §2) | [A] | §8 |
| `+0.22E` wordline, `N` = 0.504E (old default; now 0.88E, see note above), `k` factor `0.496+0.504k` (upper `k`) | E §3–4 | [A] | primary/upper reported |
| I/O energy | 11.3 pJ/bit | [A] | §8 (5.5) |
| SALP local-edge penalty | 0 CK | [A] | §8 (2, 5, 10) |
| Transfer granularity / order | `ideal` / instance order | [P] | §8, §9 |
| Transposition | ideal (0 time, 0 energy) | [U] | limitation |

Processor-only baselines (H §7): *analytical* = (K + V + append + host weight
bytes)/`BW_peak`; *simulated* = the same host model with K and V streamed as
whole-row RDs over 16 Banks. "PuD / proc" ratios use the simulated baseline
unless stated.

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
  below use the fixed frontend (`MODEL_VERSION phase5-1`).

## 5. Results

### 5.1 Best `k = 1` vs processor-only, and the October slides (F1, FP8 E4M3, L0)

| shape | best (d,u) | step us | PuD | readback | host acc | writes | other host | proc-only sim | proc-only analytical | PuD/proc sim | PuD/proc analytical |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | (1,4) | 1,325 | 170 | 460 | 65 | 115 | 515 | 977 | 875 | 1.36x | 1.52x |
| llama3.1-8b | (1,4) | 3,566 | 678 | 1,840 | 261 | 462 | 325 | 787 | 714 | 4.53x | 5.00x |
| llama3.1-70b | (1,4) | 7,644 | 1,355 | 3,679 | 522 | 923 | 1,165 | 1,626 | 1,427 | 4.70x | 5.36x |

The named O10 points at `k = 1`:

| shape | (d,u) | step us | PuD us | transfers us | vs proc analytical | moved MB | row-sets |
| --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | (4,8) | 5,681 | 4,913 | 238 | 6.49x | 3.15 | 2 |
| gpt3-6.7b | (8,4) | 6,291 | 5,529 | 239 | 7.19x | 3.15 | 2 |
| llama3.1-8b | (4,8) | 20,990 | 19,657 | 944 | 29.4x | 12.59 | 2 |
| llama3.1-8b | (8,4) | 23,444 | 22,120 | 967 | 32.9x | 12.59 | 2 |
| llama3.1-70b | (4,8) | 42,472 | 39,305 | 1,874 | 29.8x | 25.17 | 2 |
| llama3.1-70b | (8,4) | 47,398 | 44,240 | 1,930 | 33.2x | 25.17 | 2 |

Comparison with the October deck (O10 p.21–28, [slides report](2026-11-20-e2e-attention-requirements-from-slides.md) §1.4, §4):

- *Data movement.* The simulated WR+RD bytes equal the deck's p.21/p.23
  tables cell by cell (`G*(1/u+1/d)` normalized to one K read; checked in
  `tools/pud_du_generator/test_du.py`). Verified.
- *Time.* The deck's minima (GEMV >= 1.06x, GEMM >= 4.26x processor-only,
  analytical baseline) and our best `k = 1` (1.52x, 5.00x; 1.36x, 4.53x vs the
  simulated baseline) agree in direction and roughly in size for GEMM. The
  deck's named-point bars (~1.7x E4M3 GEMV `(4,8)`, ~6.8x GEMM) are far below
  ours (6.5x, 29x). Inferred reasons: (a) at `(4,8)` our 16 instances fill
  only 2 subarrays, so 2 of 16 Banks run the serial `4*8` MUL/ADD chain per
  query, while the deck's per-kernel numbers assume the kernel spread over
  Banks/subarrays; (b) our step includes host phases (QKV, projection,
  accumulation), refresh and simulated transfers; (c) the deck's PuD kernel
  latency is per kernel, ours per decode step with `G` sequential queries.
  The deck's "PuD-side processing >= 65% of time" holds only at the named
  points (86–94%); at the best points PuD is 13–19%. We did not tune toward the
  deck.

### 5.2 `(d,u) x k`: the headline decomposition

Figures: [`headline-llama3.1-8b.svg`](../../../../experiments/pud_e2e_results/fig/headline-llama3.1-8b.svg)
(best `(d,u)` per `k`, stacked PuD / readback / host accumulation / writes /
other host, beside processor-only), and the full grids
[`grid-llama3.1-8b.svg`](../../../../experiments/pud_e2e_results/fig/grid-llama3.1-8b.svg)
(step time / processor-only for every feasible `(d,u)` and `k`; the other
shapes have the same files). Times in us.

**F1 (16 instances, W §9) — llama3.1-8b**

| k | best (d,u) | row-sets | step | PuD | readback | host acc | writes | other | vs k=1 | vs proc |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| k1-prada | (1,4) | 16 | 3,566 | 678 | 1,840 | 261 | 462 | 325 | 1.00x | 0.221 |
| k2-page-decoder | (1,4) | 8 | 3,503 | 615 | 1,840 | 261 | 462 | 325 | 1.02x | 0.225 |
| k4-page-decoder | (1,4) | 4 | 3,497 | 608 | 1,840 | 261 | 462 | 325 | 1.02x | 0.225 |
| k8-page-decoder | (1,4) | 2 | 3,591 | 608 | 1,909 | 261 | 488 | 325 | 0.99x | 0.219 |
| k16-page-decoder | (1,2) | 2 | 3,766 | 304 | 1,908 | 261 | 968 | 325 | 0.95x | 0.209 |
| k64-ideal | (1,4) | 1 | 4,868 | 606 | 2,927 | 261 | 748 | 325 | 0.73x | 0.162 |

gpt3-6.7b and llama3.1-70b show the same pattern (best k gain 1.01x / 1.02x
at `k = 4`; `k64-ideal` 0.80x / 0.75x).

**F4 (64 instances; `L = 8192` at 16 instances gives the same numbers within
0.2%) — llama3.1-8b**

| k | best (d,u) | row-sets | step | PuD | readback | host acc | writes | other | vs k=1 | vs proc |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| k1-prada | (1,16) | 16 | 11,906 | 2,702 | 7,360 | 1,044 | 463 | 337 | 1.00x | 0.184 |
| k2-page-decoder | (2,4) | 16 | 10,441 | 4,058 | 3,679 | 520 | 1,847 | 337 | 1.14x | 0.209 |
| k4-page-decoder | (2,4) | 8 | 10,105 | 3,722 | 3,680 | 520 | 1,846 | 337 | 1.18x | 0.216 |
| k8-page-decoder | (2,4) | 4 | 10,070 | 3,685 | 3,680 | 520 | 1,848 | 337 | 1.18x | 0.217 |
| k16-page-decoder | (2,2) | 4 | 10,070 | 1,841 | 3,679 | 520 | 3,693 | 337 | 1.18x | 0.217 |
| k64-ideal | (1,2) | 2 | 13,151 | 304 | 7,620 | 1,044 | 3,847 | 337 | 0.91x | 0.166 |

gpt3-6.7b F4: best `k = 1` `(1,16)` 3,412 us, best `k = 8` `(2,4)` 2,952 us
(1.16x; 0.80 of processor-only). llama3.1-70b F4: 24,323 -> 20,649 us
(1.18x; 0.147).

**F16 (256 instances; grid restricted to `d*u <= 16` plus `(2,16)`, see
§10) — llama3.1-8b** (processor-only 7,776 us)

| k | best (d,u) | row-sets | step | PuD | readback | host acc | writes | other | vs k=1 | vs proc |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| k1-prada | (1,16) | 64 | 46,606 | 10,754 | 29,440 | 4,177 | 1,850 | 386 | 1.00x | 0.167 |
| k2-page-decoder | (2,16) | 16 | 35,195 | 16,153 | 14,726 | 2,080 | 1,851 | 386 | 1.32x | 0.221 |
| k4-page-decoder | (4,4) | 16 | 26,958 | 10,798 | 7,360 | 1,031 | 7,384 | 386 | 1.73x | 0.288 |
| k8-page-decoder | (4,4) | 8 | 26,100 | 9,939 | 7,361 | 1,031 | 7,384 | 386 | 1.79x | 0.298 |
| k16-page-decoder | (4,4) | 4 | 26,004 | 9,838 | 7,360 | 1,031 | 7,390 | 386 | 1.79x | 0.299 |
| k64-ideal | (2,4) | 2 | 29,912 | 3,681 | 15,776 | 2,080 | 7,991 | 386 | 1.56x | 0.260 |

**F16 — gpt3-6.7b (GEMV)** (processor-only 7,920 us)

| k | best (d,u) | row-sets | step | PuD | readback | host acc | writes | other | vs k=1 | vs proc |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| k1-prada | (1,16) | 64 | 12,091 | 2,691 | 7,360 | 1,044 | 466 | 530 | 1.00x | 0.655 |
| k2-page-decoder | (2,16) | 16 | 9,232 | 4,035 | 3,681 | 520 | 466 | 530 | 1.31x | 0.858 |
| k4-page-decoder | (4,4) | 16 | 7,172 | 2,695 | 1,840 | 258 | 1,849 | 530 | 1.69x | **1.104** |
| k8-page-decoder | (4,4) | 8 | 6,963 | 2,484 | 1,840 | 258 | 1,851 | 530 | 1.74x | **1.137** |
| k16-page-decoder | (4,4) | 4 | 6,942 | 2,459 | 1,840 | 258 | 1,855 | 530 | 1.74x | **1.141** |
| k64-ideal | (2,4) | 2 | 7,979 | 920 | 3,994 | 520 | 2,015 | 530 | 1.52x | 0.993 |

llama3.1-70b F16: `k = 1` `(1,16)` 93,725 us (0.093 of processor-only),
`k = 16` `(4,4)` 52,513 us (1.78x; 0.165), `k64-ideal` `(2,4)` 60,494 us.

F16 energy (best `k = 1` / best `k = 16`, `data/grid-e4m3-F16.csv`):
layer+host GFLOPS/J gpt3 5.93 / **10.80** (processor 7.73), llama3.1-8b
4.33 / 8.19 (22.04), llama3.1-70b 6.76 / 12.71 (62.21). The GEMV at
`k = 16` uses slightly less DRAM energy than processor-only (23.6 vs 23.9 mJ
per step and channel) and half the host energy (shorter step); the GQA
shapes use 3.9–7.7x the processor's DRAM energy.

At F16 every `k = 1` layout needs 4 sequential row-sets per Bank (row-set
count `1024/(d*u)` and `d*u >= 64` is infeasible in 1,024 rows), so `k = 1`
must pick `d = 1` with 7.4 ms (GEMV) / 29.4 ms (8B) of readback. `k = 4`
removes the serialization for `(4,4)`: readback falls 4x and PuD stays at
the `k = 1` level, and the step improves 1.69–1.73x; `k = 8, 16` add 2–4%
(command-bus relief, bus 0.72 -> 0.25). This is the regime where `k` is the
only source of parallel columns, and it is where the **GEMV becomes 1.10–1.14x
faster than processor-only** (and 1.40x better in layer+host FLOPS/J: 10.8 vs
7.7 GFLOPS/J at `k = 16`). For GQA it remains 3.3x slower. Beyond `k = 16`
(`k64-ideal`) the work packs into 2 Banks and the optimum falls back to
`(2,4)`: readback doubles, writes rise, transfers lose Bank parallelism.
The cost: the tFAW-window peak per DIMM rises with `k` under the primary
energy rule (4.4 W at `k = 1`, 5.8 W at `k = 4`, 7.1 W at `k = 16`; 2.8x
IDD7) and to 8.9–12.6 W under the linear upper bound.

Mechanism (Verified (run) from the grids; Inferred where stated):

- At F1, `R(d,u) = 64/(d*u)` row-sets at `k = 1`. `(1,4)` has exactly one
  row-set per Bank; its PuD phases run at 0.74 command-bus utilization
  (flagged, H §1). `k = 2..4` halves/quarters the commands of the same work and
  frees the bus (PuD 678 -> 608 us) but cannot reduce readback (`d = 1`
  already) or writes (set by `u`). Smaller `(d,u)` would need more columns,
  i.e. more row-sets per Bank at `k = 1`, which `k` removes — but at F1 the
  smaller `(1,2)`/`(1,1)` only add writes (`1/u`), so they lose.
- `k >= 8` at F1 places the 16 instances in 1–2 Banks: transfers slow from
  4.2 to 4.4–6.8 CK/burst (§3, §9) and the PuD phase does not shrink further
  (one row-set per Bank already). This is the "packing into fewer Banks"
  effect seen in Phase 4.
- At F4, `k = 1` must choose between `(1,16)` (one row-set per Bank, readback
  7.4 ms) and `(2,8)`/`(2,4)` (2–4 row-sets per Bank, PuD 8.1 ms). `k = 2..8`
  runs `(2,4)` with one row-set per Bank: PuD 3.7–4.1 ms and readback halved
  (3.7 ms). Beyond `k = 8` nothing improves: the best point moves to `(2,2)`
  where PuD halves again but writes double (1.8 -> 3.7 ms); `d = 1` doubles
  readback. Host-side cost (readback + accumulation + writes) is 58–78% of the
  step at every `k`.
- Readback at `d = 1` is `2*G*128*L` bytes per instance (Score + Context),
  i.e. `G` times the processor's K+V volume; it is the floor of every `d = 1`
  point and the reason GQA (`G = 4, 8`) is much worse than MHA (`G = 1`).

### 5.3 Energy, FLOPS/J, average and peak power (F1)

Energy per step and channel (uJ); FLOPS/J per channel; powers per DIMM.

| shape | config | DRAM | PuD dyn | I/O | backgr. | host | proc DRAM | proc host | core GFLOPS/J | layer+host GFLOPS/J | proc layer+host | DIMM avg mW | DIMM peak tFAW mW | /IDD7 | /tFAW env | peak 1 us mW | bus util | max phase util |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | k1 (1,4) | 2,519 | 257 | 948 | 616 | 22,734 | 1,720 | 18,316 | 6.66 | 3.17 | 3.95 | 1,900 | 4,326 | 1.72 | 3.13 | 3,656 | 0.199 | 0.734 |
| gpt3-6.7b | k4 (1,4) | 2,411 | 161 | 948 | 609 | 22,642 | 1,720 | 18,316 | 6.96 | 3.20 | 3.95 | 1,842 | 3,862 | 1.54 | 2.80 | 3,585 | 0.130 | 0.241 |
| llama3.1-8b | k1 (1,4) | 9,254 | 1,026 | 3,792 | 1,809 | 58,387 | 1,631 | 14,758 | 7.25 | 3.43 | 13.71 | 2,595 | 4,769 | 1.90 | 3.46 | 3,674 | 0.296 | 0.740 |
| llama3.1-8b | k4 (1,4) | 8,821 | 644 | 3,792 | 1,781 | 57,967 | 1,631 | 14,758 | 7.61 | 3.48 | 13.71 | 2,522 | 3,862 | 1.54 | 2.80 | 3,585 | 0.195 | 0.242 |
| llama3.1-70b | k1 (1,4) | 18,746 | 2,052 | 7,584 | 3,809 | 126,390 | 2,026 | 30,494 | 7.16 | 4.99 | 20.97 | 2,452 | 4,701 | 1.87 | 3.41 | 3,669 | 0.276 | 0.737 |
| llama3.1-70b | k4 (1,4) | 17,882 | 1,289 | 7,584 | 3,754 | 125,571 | 2,026 | 30,494 | 7.51 | 5.05 | 20.97 | 2,382 | 3,868 | 1.54 | 2.80 | 3,590 | 0.181 | 0.242 |

F4 (best `k = 1` `(1,16)` / best `k = 4` `(2,4)`): layer+host GFLOPS/J
gpt3 5.17 / 6.38 (proc 6.49), llama3.1-8b 4.23 / 5.44 (proc 19.65),
llama3.1-70b 6.48 / 8.28 (proc 44.65); DRAM energy 1.2–9.9x the
processor-only DRAM energy.

- *Scopes.* `core` = simulated DRAM energy; `layer` adds the analytical DRAM
  energy of the host weight traffic; `*_with_host` adds `E_host` (H §8). Host
  energy is about 85–90% of the PuD layer+host energy at F1: the host is idle-but-on
  during the longer PuD step (`P_idle/C_sys = 6.25 W` per channel).
- *`k` scaling.* With the primary rule the PuD dynamic energy of a `k`-set
  request is `0.496+0.504k` times a `k = 1` request, so fewer, wider requests
  save energy (llama3.1-8b PuD dynamic 1,026 -> 644 uJ at `k = 4`); with the
  linear upper bound it is unchanged (1,026 uJ at every `k`), and core
  GFLOPS/J at `k = 4` drops from 7.61 to 7.29. `k64-ideal` doubles PuD
  energy under the primary rule (2,101 uJ) and quadruples it under the upper
  bound (4,105 uJ), because the 4-subarray-wide workload is spread over 64
  subarrays with most columns empty (full-row requests cost the same
  regardless of fill).
- *Prior-art comparison.* The CACTI-constant (pLUTo) total for the PuD
  requests of llama3.1-8b F1 `k = 1` is 157 uJ vs the plugin's 1,026 uJ PuD
  dynamic (6.5x, the known IDD-vs-CACTI gap, E §9); the conclusions of §5.3
  do not depend on PuD dynamic energy, which is 11% of DRAM energy.
- *Peak power.* At `k = 1` the tFAW-window peak per DIMM is 4.3–4.8 W
  (1.72–1.90x IDD7, 3.1–3.5x the tFAW envelope); the 1 us window peak is
  3.7 W. The processor-only baseline peaks at 3.9 W (tFAW) in its read
  streams, also above IDD7, because the peak includes I/O energy
  (`E_IO = 5.79 nJ/burst`) that the IDD envelopes exclude. System peak
  (lockstep bound) 185–188 W for `C_sys = 8` plus 150 W host. Under the
  linear-`k` upper bound the `k = 16` peak is 6.6 W and `k64-ideal` 12.7 W
  (5.0x IDD7). No power cap is modeled (E §1).
- *Average power.* DIMM 1.8–2.6 W; system 150–160 W with host, 22 W
  without (8 DIMMs).

### 5.4 Corrected FP8 (opt-in `l3-ftz`, optimized adder) vs L0

| shape | k | L0 best (d,u) step us | l3-ftz best (d,u) step us | step ratio | PuD time ratio | DRAM energy ratio |
| --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | 1 | (1,4) 1,325 | (1,4) 1,405 | 1.06x | 1.47x | 1.07x |
| gpt3-6.7b | 4 | (1,4) 1,309 | (1,4) 1,381 | 1.06x | 1.48x | 1.05x |
| llama3.1-8b | 1 | (1,4) 3,566 | (1,4) 3,885 | 1.09x | 1.47x | 1.07x |
| llama3.1-8b | 4 | (1,4) 3,497 | (1,4) 3,789 | 1.08x | 1.48x | 1.06x |
| llama3.1-70b | 1 | (1,4) 7,644 | (1,4) 8,287 | 1.08x | 1.47x | 1.07x |
| llama3.1-70b | 4 | (1,4) 7,508 | (1,4) 8,092 | 1.08x | 1.48x | 1.06x |

At `d = 1` the programs contain only MULs, so the corrected MUL (482 vs 318
primitives) sets the 1.47x PuD time; the corrected optimized ADD is cheaper
than L0's (916 vs 1,331), so `d > 1` points are relatively favored. The step
changes by 3–9% because PuD is a minor share. At F4 (llama3.1-8b) the
`k = 1` optimum `(1,16)` is MUL-only (step 1.11x, 13,180 us), but the `k = 4`
and `k = 16` optima use `d = 2`, where the cheaper corrected adder wins: step
0.98x / 0.99x (9,929 / 9,983 us), PuD time 0.95x. Correct (`l3-ftz`) FP8
arithmetic therefore does not change any conclusion; it slightly enlarges the
`k` gain at F4 (1.33x vs its own `k = 1`).

### 5.5 Formats (F1; best `k = 1` / best overall, step us)

| shape | E4M3 L0 | INT8 | E5M2 L0 | E4M3 l3-ftz |
| --- | --- | --- | --- | --- |
| gpt3-6.7b | (1,4) 1,325 / k4 1,309 | (2,2) 1,361 / k4 1,324 | (1,4) 1,327 / k4 1,310 | (1,4) 1,405 / k4 1,381 |
| llama3.1-8b | (1,4) 3,566 / k4 3,497 | (2,2) 3,707 / k4 3,561 | (1,4) 3,568 / k4 3,503 | (1,4) 3,885 / k4 3,789 |
| llama3.1-70b | (1,4) 7,644 / k4 7,508 | (2,2) 7,925 / k4 7,632 | (1,4) 7,652 / k4 7,518 | (1,4) 8,287 / k4 8,092 |

INT8 is not faster: its bit-serial MUL is 612 primitives (FP8 E4M3 318), so
its optimum uses `d = 2` (cheap 46-primitive ADD) and pays more PuD time.
The format changes the step by at most 4% because transfers dominate.

## 6. Validations

- **V1 (row-set weak scaling)**, llama3.1-8b `(4,8)` `k = 1`, 8 instances per
  row-set, 1->16 row-sets on distinct Banks: PuD time 19,642 / 19,657 /
  19,687 / 19,874 / 21,517 us for 1/2/4/8/16 row-sets (+1.2% at 8, +9.5% at
  16; max phase bus utilization 0.12 / 0.20 / 0.27 / 0.39 / 0.72). Per-Bank
  independence holds to 8 Banks; at 16 the command bus (0.72) costs 9.5%.
  Figure [`v1-v4-scaling.svg`](../../../../experiments/pud_e2e_results/fig/v1-v4-scaling.svg).
- **V2 (multi-channel)** is not run: the DDR4 d/u binding has one channel by
  construction (`MIMDRAM_DDR4_8Gb_x8_v1`, Channel 0), the simulator shares no
  resource across channels, and the scale-down rule multiplies one channel
  (H §1). Argued, not measured.
- **V4 (units per DIMM / sequence length)**: beyond 16 row-sets the PuD time
  is linear in sequential row-sets per Bank (32 and 64 row-sets: 2.00x and
  3.98x the 16-row-set time); transfers are linear in bytes once >= 4 Banks
  are used (4.21–4.23 CK/burst). `L = 4096/8192/16384` at 16 instances
  equals 32/64/128 instances within 0.1% (21,515 vs 21,529 us; 23,225 vs
  23,235; 27,906 vs 27,916). The `(1,4)` series at 16/64/256 instances:
  3.57 / 13.28 / 52.14 ms (3.72x, 3.92x per 4x).
- **V5 (refresh)**: refresh adds 4.4% (`(1,4)` k1), 4.8% (`(4,8)` k1) and
  4.7% (F4 `(1,4)` k4) to the step and 4–14% to DRAM energy (457–2,690
  REFab per step). NoRefresh would bias ms-scale e2e results; refresh stays
  on.
- **V6 (bus utilization)** is in every CSV row (`bus.utilization`,
  `bus.max_phase_utilization`, `bus.flagged`). Every `k = 1` point with 16
  busy Banks has PuD phases at 0.72–0.74 (flagged: outside the
  per-Bank-independence regime, consistent with V1); `k >= 2` best points are
  at 0.23–0.41, except where they again fill 16 Banks (F16 `k = 2, 4`: 0.72).
  Overall step utilization is 0.10–0.33 at F1/F4.
- **Cross-check (H §6)**: simulated/phase-sum ratio 1.02–1.04 at the best
  `k = 1` points; achieved transfer efficiency vs `BW_peak` 0.949.

## 7. Where the problems are (problems exposed)

Without circuit changes (`k = 1`, full-row PRADA):

1. **No in-DRAM reduction makes the host read back more than a processor
   reads.** Read-back volume is `G*(1/d_s+1/d_c)/2` of K+V; small `d` keeps
   PuD fast but multiplies readback, large `d` shrinks readback but the
   serial full-row ADD chain (E4M3 ADD = 1,331 primitives, ~70 us) dominates.
   For GQA (`G = 4, 8`) no `(d,u)` reaches processor-only time; for MHA the
   best `k = 1` point is 1.36x (F1), 1.44x (F4) and 1.53x (F16) slower.
2. **Input replication writes** (`128*L/u` per query) are the second host
   term; `u` large lowers writes but lengthens each column's serial chain.
3. **Full-row granularity wastes Banks at realistic per-channel loads.** With
   16 instances and `(4,8)`, the whole step fits 2 subarrays: 2 of 16 Banks
   compute, and transfers to 2 Banks run at 5.7–6.1 CK/burst.
4. **The command bus** is 74% busy when 16 Banks run PuD (V1), so Bank
   parallelism beyond 8 already costs ~10%; ranks/DIMMs per channel could add
   at most ~1.35x (scale-down report §3.4).
5. **Host energy and background** dominate energy because the PuD step is
   longer than the processor-only step; DRAM I/O of the readback is the
   largest DRAM term.
6. **Peak power** of PuD phases exceeds the IDD7 envelope by 1.7–1.9x per
   DIMM (tFAW window) with no activation-window limit for PuD ACTs.

What PAGE-style `k` (decoder-only change) buys:

7. **Nothing at the W §9 load** (<= 2%): 16 Banks already provide the row-set
   parallelism; `k >= 8` hurts by concentrating transfers on 1–2 Banks.
8. **Up to 1.18x when row-sets exceed the Banks** (4x load or `L = 8192`):
   `k` keeps `d = 2` in one row-set per Bank, halving readback. The gain stops
   at `k = 8`; further splitting would only allow smaller `(d,u)` whose extra
   readback (`d = 1`) or writes (`u <= 2`) cost more than the PuD time saved.
   At 16x load (256 instances) the gain is 1.69–1.79x and makes the MHA GEMV
   faster than processor-only (1.14x at `k = 16`); it saturates at `k = 8`
   (+2–4% beyond `k = 4`, from command-bus relief only).
10. **`k` raises peak power** where it helps most: at F16 the per-DIMM
   tFAW-window peak grows from 4.4 W (`k = 1`) to 7.1 W (`k = 16`, 2.8x
   IDD7) with the primary energy rule and 12.6 W with the linear bound —
   a power-delivery question the timing model does not enforce.
9. Even with `k`, GQA PuD stays 4.6x (F4) and 3.3x (F16) slower than
   processor-only (llama3.1-8b); the `k` gain at F4 survives a 10-CK SALP
   penalty only partially (1.18x -> 1.04x).

## 8. Sensitivities

Verified (run), `data/sensitivity.csv`, llama3.1-8b at the best points; step
change vs default, and the speedup vs processor-only (sim).

| Parameter | F1 k1 (1,4) | F1 k4 (1,4) | F4 k1 (1,16) | F4 k4 (2,4) |
| --- | --- | --- | --- | --- |
| default step (us) / speedup | 3,566 / 0.221 | 3,497 / 0.225 | 11,906 / 0.184 | 10,105 / 0.216 |
| `host_accumulate_rate` 256 | +22.0% | +22.4% | +26.3% | +15.4% |
| `host_accumulate_rate` 4096 | -5.5% | -5.6% | -6.6% | -3.9% |
| `host_accumulate_rate` 0 (off) | -7.3% | -7.5% | -8.8% | -5.1% |
| `eta_mem` 0.6 / 1.0 | +3.8% / -1.4% | +3.9% / -1.4% | +1.2% / -0.4% | +1.4% / -0.5% |
| `transfer_granularity = row_burst` | +1.6% | +1.9% | +1.9% | +2.4% |
| `transfer_order = row` | 0.0% | 0.0% | 0.0% | 0.0% |
| SALP penalty 2 / 5 / 10 CK | — | +1.4 / +3.4 / +6.8% | — | +2.8 / +6.6 / +13.4% |

- *Host power* changes only energy: layer+host GFLOPS/J (PuD vs processor)
  at F1 k1: 6.0 vs 24.1 (25/75 W), 3.4 vs 13.7 (50/150 W), 1.9 vs 7.4
  (100/300 W), 2.2 vs 8.7 (50/250 W). The ratio stays ~4x.
- *I/O energy* 5.5 pJ/bit raises core GFLOPS/J from 7.25 to 9.18 (F1 k1); the
  processor-only layer+host value moves 13.7 -> 14.2.
- *Processor-only host compute* (`baseline_compute = accumulate_rate`,
  charging its MACs at the same rate): speedup llama3.1-8b 0.221 -> 0.294,
  gpt3 0.737 -> 0.786 (F1 k1). PuD remains slower.
- *k scaling primary vs upper*: §5.3.
- *Accumulation rate x full grid* (`data/grid-acc-rate.csv`, llama3.1-8b):
  the best `(d,u)` per `k` is the same at 256, 1,024 and 4,096 adds/ns. At F1
  the `k` gain stays <= 2% at every rate; at F4 it is 1.29x (256), 1.18x
  (1,024) and 1.15x (4,096) at `k = 4..16` — a slower host makes `k` more
  useful because `k` lets the layout use `d = 2` (half the adds).
- *Row-order transfers on the whole grid*: §9 (best points unchanged).

No sensitivity in this set makes PuD faster than processor-only or turns the
F1 `k` gain into more than 2%. The `k` gain at F4 shrinks with the SALP
penalty (1.18x at 0 CK, 1.04x at 10 CK, vs `k = 1`).

## 9. The slow few-Bank transfers (Phase-3/4 observation)

Command traces of llama3.1-8b `(4,8)` `k = 1` (2 row-sets on Banks 0 and 1,
different Bank groups) and the §3 streams give:

1. **Admission artifact (fixed, §4).** Two-Bank whole-row streams ran at
   5.17 CK/burst because one chain starved; now 4.18 (4.36 with refresh).
2. **Modeled DDR4 timing (kept).** In the d/u traces each 8 KiB row holds the
   columns of 8 instances; the writer emits records in instance order
   (H §10), so each row is opened 8 times for 16 bursts each, and a record
   ends only when all its bursts complete. With 2 Banks switching rows
   together, `tRP + tRCD` (+ `tWR` for writes) is exposed every 32 bursts
   (gap 62 CK for WR, 49 CK for RD): 5.65 (RD) and 5.99 (WR) CK/burst in the
   e2e run; row-sorted records give 4.50–4.71. With one Bank (`k >= 8` at F1)
   every burst is same-Bank-group (`nCCDL = 6`): 6.7–7.4 CK/burst. With >= 4
   Banks the switches overlap: 4.21–4.23.
3. **Effect on the results** (`data/order-row.csv`, llama3.1-8b, F1 and F4,
   `k <= 16`, 190 points). Row order leaves every best `(d,u)` per `k`
   unchanged and changes the best step times by at most 0.05%; it helps only
   points whose transfers use 1–2 Banks: up to -8.2% (F4 `(1,16)` `k = 16`),
   and the 2-Bank named point `(4,8)` `k = 1` loses its
   row-switch penalty: transfers 944 -> 774 us of a 21 ms step (5.65/5.99 -> 4.72/4.72
   CK/burst). No point gets slower by more than 0.08%. A single Bank stays at
   6.7–7.0 CK/burst (`nCCDL`). The instance order remains the default;
   `transfer_order = row` is an opt-in sensitivity, and the `k` conclusions
   do not depend on it.

## 10. Limitations

- **FP8 restricted domain (L0)**: no FP8 accuracy is claimed; timing and
  energy are data-independent. The corrected `l3-ftz` series bounds the cost
  of correctness (3–9% on the step).
- **Energy constants**: datasheet IDD maxima, the DDR3-era `+0.22E` rule, the
  SALP split for `k`, and `E_IO` of unknown provenance; PuD dynamic energy is
  ~6.5x the CACTI-based prior-art estimate. Envelopes exclude I/O.
- **No power cap and no tFAW for PuD ACTs**: the reported peaks are not
  enforced.
- **Analytical host**: memory-bound weight phases and a fixed accumulation
  rate; no caches, no overlap of host work with transfers or PuD (strict
  phases), no host-side contention.
- **Single channel, one rank**: system numbers use the `C_sys = 8`
  multiplication rule (H §1); ranks per channel are not evaluated.
- **Ideal transposition** (0 time/energy) and ideal transfer volume.
- **`k` timing/energy**: same-offset activation timing equals `k = 1` at
  penalty 0 and the energy factor is an assumption; `k64-ideal` exceeds the
  admitted PAGE range.
- **Loads beyond W §9** are modeled as larger batches with full-size weight
  phases; the cross-slice projection gather is excluded (H §5).
- **F16 grid restriction**: at 256 instances the simulations of `d*u >= 32`
  need 10–20 GB each; the F16 grid covers `d*u <= 16` plus `(2,16)` (the best
  `d*u = 32` point at F1 and F4, where it was 1.6–5x slower than the best).
  Larger-`d` points were never within 1.5x of the best at F1/F4.

## 11. Reproduce

```text
./build.sh
python -m experiments.pud_e2e_results.sweep --series all --jobs 48   # ~3 h on 56 cores; cached under build/pud-e2e/p5
python -m experiments.pud_e2e_results.calibrate
python -m experiments.pud_e2e_results.report                        # figures + tables
python -m experiments.pud_e2e_attention --shape llama3.1-8b --du 1,4 --k 1 4 \
    --host-param baseline_compute=accumulate_rate --out build/pud-e2e/p5   # §8 baseline-compute row
```

Raw per-run records (`result.json`, energy records, window traces) stay under
`build/pud-e2e/p5/` and are not committed.
