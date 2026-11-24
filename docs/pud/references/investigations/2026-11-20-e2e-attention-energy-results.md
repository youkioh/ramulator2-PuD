# End-to-end PuD attention on one DDR4 channel: latency, energy, and what `k` buys

Investigation date: 2026-11-20. Branch `feature/pud-energy-e2e` (Phase 5 of
the [energy/e2e plan](../../plans/completed/pud-energy-e2e-implementation-plan.md)).
This is a results snapshot, not a decision. The modeling choices it relies on
are the three Proposed decisions
([workload](../../decisions/pud-fullrow-salp-du-workload.md) **W**,
[energy](../../decisions/pud-energy-power-model.md) **E**,
[e2e host model](../../decisions/pud-e2e-attention-host-model.md) **H**).

> **Provenance.** Every number, CSV and figure is from `MODEL_VERSION
> phase5-3` (regenerated 2026-11-24): energy default `n_energy_fraction =
> 0.88` (E §2) and the calibrated host model (H §10 "Host-compute
> calibration": measured in-cache host rates, 15 µs dispatch per host phase,
> measured processor-only dot products, strict `sum` composition). The
> phase-5 assumed host model appears only in §5.6, re-simulated with the same
> simulator and energy default.

Evidence labels:

- **Verified (run)**: produced by the committed scripts in
  [`experiments/pud_e2e_results/`](../../../../experiments/pud_e2e_results/)
  (CSV in `data/`, figures in `fig/`). Every number in a table is a column of
  those CSVs or a ratio of two.
- **Assumption [A]**: a configurable modeling value (table in §2). Results
  depend on it; §8 varies the ones that could flip a conclusion.
- **Calibrated [M]**: a host-model value derived from the stage-1 kernel
  measurement (`experiments/host_kernels/`): a calibrated rate on a
  hypothetical EPYC 9335 + simulated DDR4-2400 pairing, not a measured
  end-to-end time.
- **Inferred**: reasoning from Verified material.

## 1. Summary

What the host calibration changed (§5.6, §5.7): every step got 1.4–4.9% slower,
because the measured FP8 accumulation is slower than the assumed rate and
every host phase now pays a 15 µs dispatch. The processor-only baseline got
10–23% slower, because its dot products are now charged at measured kernel
rates instead of zero. So every PuD/processor-only ratio moved toward PuD, by
5–22%. No best `(d,u)` changed at `k <= 16`. One new best point at F16
`k = 2` comes from a grid-coverage fix, not from the calibration (§10). No
`k = 1` conclusion flips. The one PuD-faster case got stronger, and it holds
across the whole host-rate axis.

1. **Without DRAM circuit changes (`k = 1`, full-row PRADA), PuD attention is
   slower than processor-only execution for every shape and load.** The best
   `(d,u)` per shape takes 1.29x (GPT-3 6.7B GEMV), 4.03x (Llama 3.1 8B GQA)
   and 4.37x (Llama 3.1 70B GQA) the simulated processor-only step time at the
   W §9 load. At 4x the load it takes 1.34x–7.0x, and at 16x 1.40x–9.0x
   (§5.1, §5.2). This holds under both compositions, from compute = 0 and
   128x the calibrated host rates down to 0.1x (`sum`) / 0.05x (`max`) of
   them. Only a host 11x or more slower than calibrated flips any `k = 1`
   point (§5.7). Verified (run).
2. **The limit is host-side data movement, not PuD compute.** At the best
   `k = 1` points PuD compute is 12–18% of the step. Partial-sum readback,
   host input writes and host accumulation are 47–71%. Without in-DRAM
   reduction, the read-back bytes are `G*128*L*(1/d_s + 1/d_c)` per instance,
   i.e. `G*(1/d_s+1/d_c)/2` times the K+V bytes a processor reads. `d = 1`
   (the only `d` whose PuD time is small) reads back `G` times K+V. Verified
   (run) + Inferred.
3. **What `k` buys depends on whether the 16 Banks already supply the
   row-set parallelism.** At the W §9 load the best `k = 1` layout already has
   one row-set per Bank. There `k > 1` gains at most 2%, and `k >= 8` loses.
   At 4x the load `k` keeps `d = 2` with one row-set per Bank: 1.13–1.16x
   (`k = 2`) to 1.16–1.19x (`k = 4..16`). At 16x the load (256 instances)
   `k = 4..16` gains 1.70–1.81x. The GEMV then runs **1.21–1.25x faster than
   processor-only** (`k >= 4`; previously 1.10–1.14x). The GQA shapes stay
   >= 2.9x slower. `k64-ideal` is worse than `k = 16` at every load. The
   `k`-gain table is unchanged by the calibration within 0.02x (§5.6).
   Verified (run).
4. **Where the host-side cost overtakes.** For a fixed `k`, the PuD term
   falls with `d*u`. The read-back term rises as `1/d`, writes as `1/u`, and
   host accumulation as `1/d`. Every best point sits where one more halving
   of `d` or `u` would add more readback/write time than it removes PuD
   time. In this model readout volume is set by `d`, not by `k`: `k` only
   makes a smaller `(d,u)` affordable in PuD time. Verified (run) + Inferred.
5. **Energy.** PuD DRAM energy per step is 5.5x (llama3.1-8b) the
   processor-only DRAM energy at the W §9 load. It is dominated by I/O (41%,
   mostly read-back) and by background over the longer step. With host
   power, layer FLOPS/J is 3.32 vs 12.00 GFLOPS/J (processor-only; before:
   3.43 vs 13.71). The GEMV is now ahead in layer+host FLOPS/J at 4x the load
   with `k >= 4`: 6.19–6.22 vs 5.90, where it was at parity under the
   phase-5 host model (6.41 vs 6.49 at `k = 8`). At 16x the load with `k = 16` it is 10.57 vs 6.99 (1.51x; before
   1.40x). Host energy is modeled duration × assumed power. Verified (run).
6. **Peak power** in the tFAW window reaches 4.3–4.8 W per DIMM at `k = 1`.
   That is 1.72–1.90x the IDD7 envelope and 3.1–3.5x the tFAW envelope. The
   processor-only read stream itself peaks at 3.9 W. `k = 4` lowers the peak
   to 3.9 W at F1. At F16 it rises to 6.1–7.1 W at `k = 4..16` (2.5–2.8x
   IDD7).
7. **The host-model calibration is not what limits PuD.** Under `sum`
   (strict phases), host compute plus dispatch is 9–10% of the best `k = 1`
   PuD step. Under the accumulate-on-arrival `max` it is hidden behind the
   read-back. A naive
   (scalar) processor-only kernel would make every PuD point look 1.3–1.8x
   *faster* (§8), so the optimised baseline kernels are what keep the
   comparison fair.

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

## 5. Results

### 5.1 Best `k = 1` vs processor-only, and the October slides (F1, FP8 E4M3, L0)

| shape | best (d,u) k=1 | step us | PuD | readback | host acc | writes | other host | proc-only sim us | proc-only analytical us | PuD / proc sim | PuD / proc analytical |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | (1,4) | 1,389 | 169 | 460 | 83 | 116 | 561 | 1,079 | 875 | 1.29x | 1.59x |
| llama3.1-8b | (1,4) | 3,684 | 677 | 1,840 | 330 | 462 | 375 | 914 | 714 | 4.03x | 5.16x |
| llama3.1-70b | (1,4) | 7,840 | 1,357 | 3,679 | 661 | 923 | 1,220 | 1,794 | 1,427 | 4.37x | 5.49x |

The named O10 points at `k = 1`:

| shape | (d,u) k=1 | step us | PuD us | transfers us | vs proc analytical | moved MB (WR+RD) | row-sets (Banks) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | (4,8) | 5,730 | 4,913 | 234 | 6.55x | 3.15 | 2 |
| gpt3-6.7b | (8,4) | 6,342 | 5,529 | 241 | 7.25x | 3.15 | 2 |
| llama3.1-8b | (4,8) | 21,052 | 19,654 | 941 | 29.50x | 12.59 | 2 |
| llama3.1-8b | (8,4) | 23,508 | 22,121 | 971 | 32.94x | 12.59 | 2 |
| llama3.1-70b | (4,8) | 42,569 | 39,307 | 1,879 | 29.83x | 25.17 | 2 |
| llama3.1-70b | (8,4) | 47,469 | 44,241 | 1,928 | 33.27x | 25.17 | 2 |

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

gpt3-6.7b and llama3.1-70b show the same pattern: the best `k` gain is
1.01x / 1.02x at `k = 4`, and `k64-ideal` is 0.81x / 0.75x.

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
(1.16x; 0.868 of processor-only). llama3.1-70b F4: 24,964 → 21,012 µs
(1.19x; 0.170).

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

llama3.1-70b F16: `k = 1` `(1,16)` 96,144 µs (0.111 of processor-only),
`k = 16` `(4,4)` 53,271 µs (1.80x; 0.201), `k64-ideal` `(4,2)` 61,587 µs.

F16 energy (best `k = 1` / best `k = 16`, `data/grid-e4m3-F16.csv`):
layer+host GFLOPS/J is gpt3 5.76 / **10.57** (processor 6.99), llama3.1-8b
4.21 / 8.04 (19.10), and llama3.1-70b 6.59 / 12.50 (51.70). The GEMV at
`k = 16` uses slightly less DRAM energy than processor-only (23.8 vs 24.3 mJ
per step and channel) and about 0.6x the host energy (shorter step). At
`k = 16` the GQA shapes use 3.9x (8B) and 7.5x (70B) the processor's DRAM
energy.

At F16 every `k = 1` layout needs 4 (`d*u <= 16`) or 2 (`d*u = 32`)
sequential row-sets per Bank, so `k = 1` picks `d = 1`, with 7.4 ms (GEMV) / 29.4 ms (8B) of readback. `k = 2`
already allows `(4,8)` with one row-set per Bank (1.37–1.39x). `k = 4`
removes the serialization for `(4,4)`: readback falls 4x, PuD stays at the
`k = 1` level, and the step improves 1.70–1.75x. `k = 8, 16` add 2–4%
(command-bus relief, bus 0.72 → 0.25). This is the regime where `k` is the
only source of parallel columns. It is where the **GEMV becomes 1.21–1.25x
faster than processor-only** (and 1.51x better in layer+host FLOPS/J at
`k = 16`). For GQA it remains 2.9–3.0x (8B) and 5.0–5.2x (70B) slower. Beyond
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
| llama3.1-70b | k1-prada (1,4) | 18,882.2 | 2,096.1 | 7,583.7 | 3,883.0 | 130,029.0 | 2,105.2 | 33,637.2 | 7.11 | 4.870 | 19.213 | 2,409 | 4,769 | 1.90 | 3.46 | 3,674 | 0.269 | 0.735 |
| llama3.1-70b | k4-page-decoder (1,4) | 18,000.5 | 1,316.4 | 7,583.7 | 3,826.2 | 129,202.0 | 2,105.2 | 33,637.2 | 7.46 | 4.925 | 19.213 | 2,337 | 3,871 | 1.54 | 2.81 | 3,590 | 0.177 | 0.242 |

F4 (best `k = 1` `(1,16)` / best `k = 8` `(2,4)`): layer+host GFLOPS/J is
gpt3 4.99 / 6.22 (proc 5.90), llama3.1-8b 4.11 / 5.34 (proc 17.08), and
llama3.1-70b 6.31 / 8.16 (proc 38.64). DRAM energy is 1.2–9.6x the
processor-only DRAM energy.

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
- *Peak power.* At `k = 1` the tFAW-window peak per DIMM is 4.3–4.8 W
  (1.72–1.90x IDD7, 3.1–3.5x the tFAW envelope); the 1 µs window peak is
  3.7 W. The processor-only baseline peaks at 3.9 W (tFAW) in its read
  streams. That is also above IDD7, because the peak includes I/O energy
  (`E_IO = 5.79 nJ/burst`), which the IDD envelopes exclude. System peak
  (lockstep bound) is 185–188 W for `C_sys = 8` plus 150 W host. Under the
  linear-`k` upper bound the `k = 16` peak is 6.6 W and `k64-ideal` 12.7 W
  (5.0x IDD7). No power cap is modeled (E §1).
- *Average power.* DIMM 1.8–2.5 W; system 154–159 W with host, 22 W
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
| llama3.1-70b | 1 | (1,4) 7,840 | (1,4) 8,482 | 1.08x | 1.47x | 1.07x |
| llama3.1-70b | 4 | (1,4) 7,701 | (1,4) 8,286 | 1.08x | 1.48x | 1.06x |
| llama3.1-70b | 16 | (1,2) 8,240 | (1,2) 8,530 | 1.04x | 1.48x | 1.03x |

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
| llama3.1-70b | (1,4) 7,840 / k4 (1,4) 7,701 | (2,2) 7,824 / k4 (2,2) 7,534 | (1,4) 7,846 / k4 (1,4) 7,713 | (1,4) 8,482 / k4 (1,4) 8,286 |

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
| llama3.1-70b | F1 | 1 | (1,4) 7,644 | 1,626 | 0.213 | (1,4) 7,840 | 1,794 | 0.229 | 1.026 | 4.99 / 20.97 | 4.87 / 19.21 |
| llama3.1-70b | F1 | 4 | (1,4) 7,508 | 1,626 | 0.217 | (1,4) 7,701 | 1,794 | 0.233 | 1.026 | 5.05 / 20.97 | 4.93 / 19.21 |
| llama3.1-70b | F4 | 1 | (1,16) 24,323 | 3,036 | 0.125 | (1,16) 24,964 | 3,572 | 0.143 | 1.026 | 6.48 / 44.65 | 6.31 / 38.64 |
| llama3.1-70b | F4 | 8 | (2,4) 20,649 | 3,036 | 0.147 | (2,4) 21,012 | 3,572 | 0.170 | 1.018 | 8.32 / 44.65 | 8.16 / 38.64 |
| llama3.1-70b | F16 | 1 | (1,16) 93,725 | 8,675 | 0.093 | (1,16) 96,144 | 10,682 | 0.111 | 1.026 | 6.76 / 62.21 | 6.59 / 51.70 |
| llama3.1-70b | F16 | 16 | (4,4) 52,513 | 8,675 | 0.165 | (4,4) 53,271 | 10,682 | 0.201 | 1.014 | 12.70 / 62.21 | 12.50 / 51.70 |

| shape | load | best-k gain, phase-5 host model | best-k gain, calibrated |
| --- | --- | --- | --- |
| gpt3-6.7b | F1 | 1.01x (k=4 (1,4)) | 1.01x (k=4 (1,4)) |
| gpt3-6.7b | F4 | 1.16x (k=8 (2,4)) | 1.16x (k=8 (2,4)) |
| gpt3-6.7b | F16 | 1.74x (k=16 (4,4)) | 1.76x (k=16 (4,4)) |
| llama3.1-8b | F1 | 1.02x (k=4 (1,4)) | 1.02x (k=4 (1,4)) |
| llama3.1-8b | F4 | 1.18x (k=8 (2,4)) | 1.19x (k=8 (2,4)) |
| llama3.1-8b | F16 | 1.79x (k=16 (4,4)) | 1.81x (k=16 (4,4)) |
| llama3.1-70b | F1 | 1.02x (k=4 (1,4)) | 1.02x (k=4 (1,4)) |
| llama3.1-70b | F4 | 1.18x (k=8 (2,4)) | 1.19x (k=8 (2,4)) |
| llama3.1-70b | F16 | 1.78x (k=16 (4,4)) | 1.80x (k=16 (4,4)) |

Host terms at the calibrated best `k = 1` points (charged µs per step):

| shape | best (d,u) k=1 | PuD dispatch | PuD weights (memory) | PuD accumulation | PuD softmax | proc dispatch | proc dot products | proc softmax |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | (1,4) | 45 | 515 | 83 | 1 | 45 | 55 | 1 |
| llama3.1-8b | (1,4) | 45 | 325 | 330 | 5 | 45 | 77 | 5 |
| llama3.1-70b | (1,4) | 45 | 1,165 | 661 | 10 | 45 | 112 | 10 |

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
grid point (1,098 points in 60 (shape, load, k) cases, `k64-ideal`
included; the summary table below uses `k <= 16`). The non-host phases keep
their simulated durations. Under `max`, the overlapped RD durations are the
simulated ones. Each host term is
scaled by a factor `s` (1/128 … 128, plus compute 0), and the best `(d,u)` is
re-chosen at every axis value. Recomposition vs re-simulation at the
non-default host runs: 549 runs, PuD step within 0.72% (median 0.007%),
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
| all | sum | ratio_moves_5pct | 0.707x (llama3.1-70b F16 k2) | 1.68x (llama3.1-70b F16 k2) |
| all | sum | pud_faster_flips | 0.707x (gpt3-6.7b F16 k2) | none |
| all | max | best_du_changes | 0.105x (gpt3-6.7b F1 k16) | none |
| all | max | ratio_moves_5pct | 0.25x (llama3.1-70b F16 k1) | none |
| all | max | pud_faster_flips | 0.0884x (gpt3-6.7b F16 k2) | none |
| accumulation | sum | best_du_changes | 0.354x (gpt3-6.7b F16 k1) | none |
| accumulation | sum | ratio_moves_5pct | 0.595x (gpt3-6.7b F16 k1) | 2x (gpt3-6.7b F16 k1) |
| accumulation | sum | pud_faster_flips | 0.149x (gpt3-6.7b F16 k4) | 2.83x (gpt3-6.7b F16 k2) |
| accumulation | max | best_du_changes | 0.105x (gpt3-6.7b F1 k16) | none |
| accumulation | max | ratio_moves_5pct | 0.149x (gpt3-6.7b F1 k1) | none |
| accumulation | max | pud_faster_flips | 0.105x (gpt3-6.7b F16 k4) | none |
| softmax | sum | best_du_changes | none | none |
| softmax | sum | ratio_moves_5pct | 0.21x (llama3.1-70b F16 k1) | none |
| softmax | sum | pud_faster_flips | none | none |
| softmax | max | best_du_changes | none | none |
| softmax | max | ratio_moves_5pct | 0.25x (llama3.1-70b F16 k1) | none |
| softmax | max | pud_faster_flips | none | none |
| baseline | sum | best_du_changes | none | none |
| baseline | sum | ratio_moves_5pct | 0.707x (llama3.1-70b F16 k1) | 1.68x (llama3.1-70b F16 k1) |
| baseline | sum | pud_faster_flips | 0.707x (gpt3-6.7b F16 k2) | none |
| baseline | max | best_du_changes | none | none |
| baseline | max | ratio_moves_5pct | 0.21x (llama3.1-70b F16 k1) | none |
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
- *PuD/processor-only ratio, 5%.* The nearest is 0.71x / 1.68x of all host
  rates under `sum` (llama3.1-70b F16 `k = 2`). Accumulation alone moves the
  ratio 5% at 0.59x / 2x (GPT-3 F16 `k = 1`). Dispatch moves it at
  38 µs per phase (2.5x the measured sleeping-worker cost; llama3.1-8b F1).
  Under `max` only a host >= 4x slower moves any ratio by 5%.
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

## 6. Validations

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

## 7. Where the problems are (problems exposed)

Without circuit changes (`k = 1`, full-row PRADA):

1. **No in-DRAM reduction makes the host read back more than a processor
   reads.** Read-back volume is `G*(1/d_s+1/d_c)/2` of K+V. Small `d` keeps
   PuD fast but multiplies readback; large `d` shrinks readback, but the
   serial full-row ADD chain (E4M3 ADD = 1,331 primitives, ~70 µs)
   dominates. For GQA (`G = 4, 8`) no `(d,u)` reaches processor-only time.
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

## 8. Sensitivities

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

## 11. Reproduce

```text
./build.sh
python -m experiments.pud_e2e_results.sweep --series all --exclude grid-e4m3-F16 calibration-legacy gpt3-f16-axis --jobs 56
python -m experiments.pud_e2e_results.sweep --series grid-e4m3-F16 calibration-legacy gpt3-f16-axis --jobs 6   # 10-20 GB per F16 run
python -m experiments.pud_e2e_results.calibrate
python -m experiments.pud_e2e_results.breakeven                     # §5.7: recomposed host-rate axis
python -m experiments.pud_e2e_results.report                        # figures + tables
python3 experiments/host_kernels/derive_params.py                   # [M] host parameters and fit residuals
```

Raw per-run records (`result.json`, energy records, window traces) stay under
`build/pud-e2e/p5/` and are not committed.
