# Validity of a scaled-down (1 DIMM) evaluation for the e2e PuD attention layer

Investigation date: 2026-11-20. Repository baseline: `bf97dd2`.

This is an exploratory investigation snapshot. Nothing here is an Accepted
project decision. It asks whether results from **one DDR4-2400R DIMM (8Gb x8,
1 rank, 1 channel)** with a scaled workload can be claimed representative of
a scaled-out system (many channels/DIMMs/ranks, full model and batch). It
builds the argument for that claim and identifies where the claim fails.

Evidence labels:

- **Verified (paper)**: read in the paper text during this investigation
  (PDFs in `Papers/`, page = PDF page).
- **Verified (code)**: current source or documents of this repository,
  file:line.
- **Verified (run)**: a small simulation run during this investigation
  (§3.3). Scripts and outputs are in the session scratchpad and are not
  committed.
- **Verified (prior)**: established in an earlier investigation in this
  directory, which is cited.
- **Recollection**: prior knowledge, not re-read here. Check it before citing
  it in a paper.
- **Inferred**: reasoning from verified material.
- **Unknown**: could not be established.

Related snapshots (not repeated here):
[slides requirements](2026-11-20-e2e-attention-requirements-from-slides.md),
[host+PuD methodology survey](2026-11-20-e2e-host-pud-methodology-survey.md),
[prior PuD energy models](2026-11-20-energy-prior-pud-simulators.md),
[energy/e2e simulator audit](2026-11-20-energy-e2e-simulator-audit.md).

---

## 1. Summary of the argument

1. **The natural replication unit is one channel with one DIMM, not one
   DIMM on a shared channel.** In the simulator, each channel is a separate
   controller with its own DRAM device and command bus. Nothing is shared
   across channels. One-channel results therefore scale exactly by the
   channel count C, by construction of the model. Host↔memory bandwidth also
   scales with C. If the workload partitions into independent per-channel
   slices, then "1 channel/1 DIMM running 1/C of the work" equals 1/C of the
   system for every **work-normalized** metric.
2. **Ranks and DIMMs on the same channel do not scale linearly.** All ranks
   on a channel share the command bus, which issues one command per CK. The
   current FP8 E4M3 score GEMM already keeps that bus 73.8% busy with one rank
   (16 banks). A second rank on the same channel can raise PuD throughput by
   at most **1.35×** (E4M3) or **1.34×** (INT8), not 2×. Host bandwidth does
   not grow at all. A 1-rank result is therefore **not** representative of a
   2-rank or 2-DIMM-per-channel system. It also implies that the slides'
   "×2 ranks" and "×64 SALP" projections exceed the modeled command-bus
   ceiling (§3.4).
3. **The workload is embarrassingly parallel at (request, KV head, layer)
   granularity** for Score and Context. A KV head's GEMM touches only its own
   K/V and its own Q group, and outputs are reduced on the host. So the
   slices are independent, provided that no slice spans channels and the
   slices are balanced.
4. **Metric classes:**
   - **Scale-invariant under conditions (C1–C7):** GFLOPS per channel,
     speedup versus a processor-only run on the same channels, DRAM/PuD
     dynamic energy per FLOP, and per-DIMM peak power.
   - **Need a stated scaling rule:** system GFLOPS (×C), system average
     power, system peak power, and FLOPS/J, because they depend on host
     static power attribution.
   - **Break or are biased:** latency/TPOT at full model scale (it depends
     on instances per DIMM, which capacity fixes), multi-rank or 2DPC
     configurations, and power caps.

---

## 2. Literature precedent

### 2.1 PuD papers: evaluate one channel/rank/bank, sweep parallelism

| Work | Evaluated unit | Scaling claim | Evidence |
| --- | --- | --- | --- |
| SIMDRAM (ASPLOS'21, `Papers/2105.12839v2.pdf`) | DDR4-2400, **1 channel, 1 rank, 16 banks**; SIMDRAM:1/4/16 bank configs | *"banks in the same channel can operate in parallel, just like conventional banks"*; the controller issues *"commands to different banks (one-per-cycle) on the same channel"*; *"since both SIMDRAM's throughput and power consumption increase proportionally to the number of banks, the Throughput per Watt for SIMDRAM 1-, 4-, and 16-bank configurations is the same"* | Verified (paper) p.11 Table 1, p.12 §6 and §7.1 |
| MIMDRAM (HPCA'24, `Papers/2402.19080v2.pdf`) | DDR4-2400, **1 channel, 8 chips, 4 ranks**, 16 banks/rank | §8.4 sensitivity sweep with *"multiple DRAM subarrays (1–64 per bank) and DRAM banks (1–16 per rank)"*; the 13.2× CPU result assumes 64 subarrays × 16 banks | Verified (paper) p.12 Table 2, p.14 §8.4 |
| PipeDRAM (2026, `Papers/Oliveira et al. - 2026 - PipeDRAM…pdf`) | DDR5-5200, **1 channel, 1 rank, 16 banks**, *"32 DRAM subarrays in a single bank"* | Headline results are stated *"Using a single DRAM rank"*; application results are normalized at 32 subarrays × 16 banks | Verified (paper) p.2, p.11 Table 2, p.11 §6.2 |
| PRADA (Shin et al. 2024, `Papers/Shin et al. - 2024 …pdf`) | *"a single 16-bank 8Gb DDR4 chip for all technologies"*; *"a regular DDR4 DRAM module with 16 banks"*; *"initial data is stored in DRAM"* | Argues that PuD activations are *"free from"* tRRD/tFAW because no RD/WR accompanies them (§5.6). That claim matters for the power-limit discussion in §4.5 | Verified (paper) p.7 §5.6, p.8 §6.2 |
| PAGE (DAC'26, `Papers/3770743.3803970.pdf`, SK hynix co-authors) | Table 1: **1 DRAM chip**, x8, 16 banks | *"the parallelism is constrained by the output offloading time, which is limited by the DRAM I/O bandwidth"*; *"both power and throughput scale almost linearly according to our customized DRAM power model"*; e2e includes *"activation loading and result offloading"* | Verified (paper) p.6 §5.1, p.7 §5.3.2 |

Observations (**Inferred**):

- The PuD literature routinely reports **per-channel, per-rank, or even
  per-chip** results. It treats bank/subarray counts as a sensitivity axis
  and treats throughput per watt as invariant to the number of active banks.
  None of these papers (as read) models a per-channel command-bus limit on
  that scaling. SIMDRAM states the one-per-cycle issue rule, but it does not
  check whether bus demand exceeds it. This repository's model does enforce
  it (§3), so our scaling claims must be stricter than this precedent.
- PAGE is the closest precedent to our e2e setting (GEMV, host xPU, SK hynix
  DIMM). It explicitly notes that I/O bandwidth (result offload) bounds the
  benefit of extra parallelism. That is the same coupling as our term T_io
  (§4.2).

### 2.2 PIM/LLM system papers: simulate one device, multiply

- **AttAcc (ASPLOS'24)**: simulates **one HBM stack's** command trace in
  Ramulator2 and scales it by `num_hbm`. It sums per-layer times
  sequentially. Verified (prior, code): survey §3.1,
  `src/ramulator_wrapper.py:157–215` of the AttAcc artifact.
- **NeuPIMs, CENT, PAPI**: per-channel/per-device simulators composed at
  system level. Verified (prior): survey §2. In detail, CENT and PAPI model
  systems with many devices but derive device behavior from per-channel
  simulation (Recollection; not re-read).

### 2.3 Real-PIM scaling studies: weak vs strong scaling

- **PrIM / UPMEM** (Gómez-Luna et al., IEEE Access 2022, arXiv 2105.03814;
  saved as `Papers/Gomez-Luna et al. - 2022 - Benchmarking a New Paradigm UPMEM PrIM (IEEE Access, arXiv 2105.03814).pdf`):
  - Defines strong scaling (*"fixed problem size"*) and weak scaling
    (*"fixed problem size per processor"*). Verified (paper) p.2 fn. 3–4.
  - Key Observation 17: *"Equally-sized problems assigned to different
    DRAM Processing Units (DPUs) and little/no inter-DPU synchronization
    lead to linear weak scaling of the execution time spent on the DPUs"*.
    Verified (paper) p.25 §5.1.2.
  - However, host↔PIM transfer bandwidth *"increase[s] with DPU count"* only
    **sublinearly**. Verified (paper) p.14.
  - **Inferred:** this is the cleanest empirical precedent for our claim.
    Linear weak scaling of the in-memory part holds when slices are
    independent and balanced. The host-transfer part needs separate
    treatment.
- **Extrapolation in PuD artifacts**: PipeDRAM/Proteus extrapolate some CPU
  baselines by regression and multiply GPU energy measured at a smaller size
  by 512 for O(n³) kernels. Verified (prior): energy-prior-simulators §1.4.
  This precedent is weak and should not be imitated without a stated model.
- **Sampled simulation** (SMARTS, SimPoint) samples **time**, not **space**
  (Recollection). It is not directly applicable. Our argument is spatial
  replication (weak scaling), which rests on independence, not on
  statistical sampling.

---

## 3. What the simulator models (scaling-relevant facts)

### 3.1 Independence and sharing

| Resource | Scope in the model | Evidence |
| --- | --- | --- |
| Channel | One controller per channel; *"DRAM config lives inside each controller"*; each controller ticks independently | Verified (code) `src/ramulator/memory_system/impl/generic_dram_system.cpp:36–44, 165–167` |
| Frontend issue | PuDTrace makes one send attempt **per channel** per tick, independently per channel | Verified (code) `src/ramulator/frontend/impl/memory_trace/pud_trace.cpp:211–226` |
| Command bus (DDR4) | One combined C/A bus per channel, shared by all ranks/banks: `command_resources` returns resource 0 with `command_cycles` occupancy; the controller issues at most one candidate per tick | Verified (code) `src/ramulator/dram/pud_binding_ddr4.cpp:53–56`; `src/ramulator/controller/impl/generic_ddr_controller.cpp:59–80` |
| PuD command occupancy | *"Each PuD command occupies the command bus for one CK"* | Verified (code/doc) `docs/pud/decisions/pud-prada-commands-and-timing.md:118` (project assumption, not vendor-validated: same file `:199–201`) |
| Bank | Independent progress across banks; *"Unrelated banks receive no additional PuD timing restriction beyond the existing shared command bus"* | Verified `pud-prada-commands-and-timing.md:122–124`; `pud-gemv-gemm-workload.md:466–468` |
| Activation power window | *"PuD activations do not participate in tRRD or tFAW"*; PuD ACTs do not publish nRRD/nFAW | Verified `pud-prada-commands-and-timing.md:121`; `pud_binding_ddr4.cpp:57–62` |
| Subarray | Static capacity only. Same-bank cross-subarray execution is serialized (no SALP) | Verified `pud-gemv-gemm-workload.md:236–238` |
| Rank | The DDR4 placement profile supports rank counts {1, 4} (no 2); four ranks repeat the per-rank placement | Verified (code) `src/ramulator/dram/pud_location_ddr4.cpp:52, 169–170`; `docs/pud/decisions/mimdram-geometry-and-placement.md:112` |
| Channel count in placement | Any power-of-two channel count | Verified (code) `pud_location_ddr4.cpp:111` |

**Recollection (standard DDR4 module practice):** all ranks and DIMMs on a
DDR4 channel share the C/A bus and are selected by per-rank CS_n. So the
model's "one bus per channel" structure is physically correct across
ranks/DIMMs. The **one-CK-per-PuD-command occupancy** is a project
assumption.

### 3.2 Current GEMM tool limits

- The GEMM generator accepts only the one-rank, one-channel geometry
  (`tools/pud_gemm_generator/generator.py:41–45`). It fixes the context to
  `[0, 0, bank//4, bank%4]` (`:70`) and subarray 0. The runner reads only
  `.ch0` commands and rejects any other channel
  (`experiments/pud_gemm.py:61–64`). It uses `NoRefresh`
  (`experiments/pud_gemm.py:25`). Verified (code).
- The GEMV DDR4 target uses `channels=1, rank=1`
  (`tools/pud_gemv_generator/targets.py:9–13`). GDDR7 and HBM3 targets are
  multi-channel (4 and 16). Verified (code).

### 3.3 Sanity run: bank-count weak scaling on one channel (Verified (run))

Method: use the internal generator fixture `_generate(profile, banks=range(n))`
(`generator.py:34`) with the unchanged `experiments/pud_gemm.py::_simulate`.
Each bank holds 128 outputs per chip (1,024 per bank). The work is
proportional to n. The 16-bank points reproduce the committed results
exactly (1,285,787 and 398,563 ticks).

| Profile | Banks | Commands | Ticks | Ticks vs 1 bank | Bus utilization (commands/tick) |
| --- | --- | --- | --- | --- | --- |
| IntraMatFirst INT8 | 1 | 18,636 | 381,528 | 1.000 | 0.049 |
| | 2 | 37,272 | 381,529 | 1.000 | 0.098 |
| | 4 | 74,544 | 381,531 | 1.000 | 0.195 |
| | 8 | 149,088 | 381,594 | 1.000 | 0.391 |
| | 16 | 298,176 | 398,563 | **1.045** | **0.748** |
| IntraMatFirst FP8 E4M3 | 1 | 59,342 | 1,185,236 | 1.000 | 0.050 |
| | 4 | 237,368 | 1,185,239 | 1.000 | 0.200 |
| | 8 | 474,736 | 1,188,824 | 1.003 | 0.399 |
| | 16 | 949,472 | 1,285,787 | **1.085** | **0.738** |

Findings:

- Weak scaling across banks is essentially perfect up to 8 banks (≤0.3%).
  It degrades by 4.5% (INT8) and 8.5% (E4M3) at 16 banks. That is
  command-bus queueing at about 74% utilization.
- Per-bank bus demand is ρ_b ≈ 0.049–0.050 commands/CK. This value is a
  property of the lowering and timing. It does not depend on how many banks
  run.

### 3.4 Derived saturation condition (Inferred from 3.1 and 3.3)

For one DDR4 channel with k concurrently active PuD contexts (banks, or
banks × subarrays if SALP were added), each issuing at rate ρ_b when
unblocked:

```text
utilization U(k) = k · ρ_b ,    bus-bound when U(k) → 1
k_sat ≈ 1 / ρ_b ≈ 20 contexts per channel          (INT8 and FP8 E4M3 GEMM)
T_channel ≥ max( T_chain,  N_cmd,total · t_cmd )    with t_cmd = 1 CK
GFLOPS_channel ≤ FLOPs / (N_cmd · tCK)
```

The table below applies this bound to the score GEMM `[8,128]×[128,2048]`,
FLOPs = 2·8·128·2048 = 4,194,304:

| Format | Simulated 1 rank | Bus-bound ceiling per channel | Max gain from adding ranks/DIMMs/SALP on the same channel |
| --- | --- | --- | --- |
| FP8 E4M3 | 1,071.06 µs → 3.92 GFLOPS | 949,472 × 0.833 ns = 790.9 µs → **5.30 GFLOPS** | **1.35×** |
| INT8 | 332.0 µs → 12.6 GFLOPS | 298,176 × 0.833 ns = 248.4 µs → **16.9 GFLOPS** | **1.34×** |

Consequences (**Inferred**, under the current command model):

- **2 ranks or 2 DIMMs on one channel**: at most 1.35× PuD throughput, while
  capacity doubles. A 1-rank result is not 1/2 of a 2-rank channel.
- **The slides' FP p.40 projection** (3.916 GFLOPS × 64 SALP × 2 ranks =
  501.25 GFLOPS) and **O10 p.54** (×64 SALP = 250.4 GFLOPS) require
  128× and 64× the command-bus capacity of one DDR4 channel under the
  one-CK-per-command, per-bank-addressed model. Those projections only hold
  with multi-bank/multi-subarray broadcast commands, or some other
  command-count reduction. Such commands are explicitly *not* assumed today
  (`pud-gemv-gemm-workload.md:466–468`, *"Simultaneous multi-bank broadcast
  is not required, and no new command or timing behavior is assumed"*). This
  is an open research lever, not a fact.
- **Channels scale linearly**: there is no shared resource across channels
  (§3.1).
- The ceiling depends on project assumptions: one CK per command; every
  PuD primitive issued as separate per-bank commands (ACT_PUD/PREpb/N/…);
  no tFAW. Vendor command encoding could change ρ_b in either direction.

---

## 4. First-principles decomposition for this system

Let one decode step of one attention layer be a set of independent
**instances** i = (request, KV head, layer). Each instance is one Score
GEMM `[G,d]×[d,Lseq]` plus one Context GEMM. For each channel c:

```text
T_c   = Σ_{i∈c} [ T_wr(i) + T_PuD,score(i) + T_rd(i) + T_host(i) + T_wrS(i) + T_PuD,ctx(i) + T_rd2(i) ]
        (minus any overlap between instances; a composition decision)
T_sys = max_c T_c          (independent channels; host gather/projection excluded or added)
```

### 4.1 PuD compute

| Axis | Effect | Label |
| --- | --- | --- |
| Banks (≤16, same rank) | Linear up to ~8; 4.5–8.5% loss at 16 (bus queueing) | Verified (run) |
| Ranks / DIMMs per channel | Sublinear, ≤1.35× total (bus-bound) | Inferred (§3.4) |
| Channels | Exactly linear in the model | Verified (code) / Inferred |
| SALP | Excluded; would be bus-bound at ~1.35× per channel | Verified (decision) / Inferred |
| Lseq | One instance fills 16 banks × 128 keys/chip = 2048 keys. Lseq = 2048·m → m serialized subarray sets (no SALP), time ∝ Lseq; partial fills leave banks idle (quantization) | Inferred from `pud-gemv-gemm-workload.md:393–402` |
| Batch, KV heads, layers | Add instances; per-channel time ∝ instances per channel | Inferred |
| GQA group G | Maps to chips (chip h ↔ query h, 8 chips). Different G changes per-instance utilization, not scaling across DIMMs. Only G = 8 (Llama 70B shape) is implemented | Verified (decision) `pud-gemv-gemm-workload.md:393–396` |

### 4.2 Host↔memory movement (Q, new K/V, S writes; partial-sum readout)

- Bytes are proportional to instances. Time per channel is bytes_c /
  (η·BW_channel). Both PuD work and transfer bytes scale with instances per
  channel, so their **ratio is channel-count invariant** (Inferred).
- Ranks/DIMMs on the same channel add PuD capacity but **no** data bus
  bandwidth. The ratio changes, and transfer time can dominate (Inferred).
  PAGE reports the same coupling (§2.1).
- Condition: each instance's inputs and outputs live in its own channel.
  The placement decision already fixes Channel = 0 for PuD rows
  (`mimdram-geometry-and-placement.md:112, 132`), and the host must not
  rely on cache-line channel interleaving for PuD rows (Inferred).
- PrIM measured sublinear host↔PIM bandwidth growth on real hardware
  (§2.3). An analytical BW×C model is optimistic for the host side at large
  C, unless η is calibrated (Inferred).

### 4.3 Host compute (softmax, partial-sum folding, scale/mask)

- It is memory-bound by assumption (user). Time ∝ bytes / (η·BW_channel·C),
  so it scales with channels like 4.2 (Inferred).
- It breaks when the host stops being memory-bound at large C. A fixed core
  count, LLC, or on-chip fabric caps aggregate bandwidth (Recollection:
  typical server CPUs sustain well below peak across all channels). The bias
  is optimistic for the full system if η measured at 1 channel is reused
  (Inferred).
- The cross-head gather and projection after Context need all heads. That
  work stays on the host and is outside the per-channel slice. It must be
  added explicitly or excluded explicitly (Inferred).

### 4.4 Energy

```text
E_sys = Σ_c [ E_PuD,dyn,c + E_DRAM,conv,c + E_io,c + P_bg,DIMM · N_rank,c · T_sys ]
        + P_host,static · T_sys + E_host,dyn
```

| Term | Scaling | Scale-invariant per FLOP? |
| --- | --- | --- |
| PuD/conventional command energy | ∝ commands ∝ work | Yes (same lowering per instance) |
| I/O energy | ∝ bytes ∝ work | Yes |
| DRAM background/refresh | ∝ #ranks × wall time | Yes per channel **if** every rank computes for the whole T; **No** for capacity-only DIMMs or bus-bound extra ranks (more background per FLOP) |
| Host dynamic | ∝ bytes/FLOPs processed | Yes |
| Host static/idle (socket, uncore, fans/VRs) | **Fixed per socket**, does not scale with C | **No.** It needs an attribution rule |

Host-static scaling rule (**Inferred**; a choice for the user):
charge P_host,static / C_sys per channel, where C_sys is the target
system's channel count (e.g., 8 or 12 for a server socket).

Bias directions (**Inferred**):

- **Charging the full host static power to a 1-DIMM system** inflates the
  host term by C_sys. PuD runs longer than the processor-only baseline
  (1.06×–4.26× in O10), so this penalizes PuD more than the baseline. The
  result is conservative against PuD and understates FLOPS/J.
- **Omitting host static power** (AttAcc-style) favors the slower system
  (PuD) and overstates its FLOPS/J.
- Report both bounds, or adopt the 1/C_sys rule and state C_sys.

**Average power** of the system = C × per-channel memory power + host
power. It is not invariant. Report per-DIMM average power (invariant) and
system power under a stated C and host rule.

### 4.5 Peak power

- Instances run the same command sequence in lockstep (SIMD replication).
  Peaks therefore align across channels. System peak ≈ C × per-channel peak
  + host peak. This is accurate for lockstep execution and an upper bound
  otherwise (Inferred).
- Within a channel, command-bus serialization already limits concurrent
  activations. The model has **no** tFAW/power-delivery limit for PuD ACTs
  (PRADA §5.6 argues it is unnecessary; this is a project assumption).
  Per-DIMM peak power is therefore invariant across C but may exceed a real
  DIMM power or VR budget. Any system power cap (socket + DIMMs) is a
  non-linear constraint that a 1-DIMM run cannot reveal (Inferred).

### 4.6 Capacity

Inferred estimate for the implemented layout:

- `rows_per_band_per_mat = 64`, with 2 bands per instance, gives 128 rows of
  the 1,024-row subarray per instance (Verified (run): layout JSON). With 64
  subarrays/bank (65,536 rows/bank ÷ 1,024 rows/subarray,
  `pud_location_ddr4.cpp:46, 51`; O10 p.11), one DIMM holds at
  most about 64 × 8 = **512 score instances**, before V/Context storage and
  any shared constants.
- K payload per instance is 128 × 2048 B = 256 KiB, so 512 instances hold
  128 MiB of K in an 8 GiB DIMM. Layout efficiency is about 1.6%. Workspace
  dominates.
- Llama 3.1 70B, Lseq 2048: 8 KV heads × 80 layers = 640 score instances
  per request. **One request's full KV cache does not fit one DIMM in PuD
  layout**, even before V.
- Therefore: (a) the full-system DIMM count is set by capacity (instances
  per DIMM ≤ ~512, or less with V). (b) Each DIMM executes its resident
  instances **serially**, because same-bank subarrays serialize. So the
  per-DIMM step latency is n_inst/DIMM × T_instance.
- Throughput per DIMM is invariant. **Latency/TPOT is not**: it is set by
  n_inst/DIMM, which the scaled-down run must state, not inherit.

### 4.7 Precise conditions for "1 DIMM ≙ 1/C of the system"

The claim holds for work-normalized metrics (GFLOPS per channel, speedup vs
processor-only on the same channels, energy per FLOP excluding host static,
per-DIMM average and peak power) when all of the following are true:

- **C1** The scale-out axis is **channels with 1 DIMM, 1 rank each** (1DPC,
  1R). Extra ranks or DIMMs per channel break the claim (§3.4).
- **C2** Work partitions into instances that never span channels. Each
  channel gets ⌈N_inst/C⌉ or ⌊N_inst/C⌋ instances. Imbalance adds
  max-over-channels error ≤ 1 instance.
- **C3** No inter-channel PuD communication. All reductions across
  instances happen on the host, and the host gather/projection is
  accounted separately.
- **C4** Host bandwidth and host compute scale with C (memory-bound host,
  η independent of C). This is optimistic at large C (§4.3).
- **C5** The 1-DIMM run uses the **same instances per DIMM** as the target
  system, or reports per-instance results and states the multiplication
  rule. Lseq is a multiple of 2048 to avoid bank-fill quantization.
- **C6** Host static power is attributed by a stated rule (1/C_sys), or
  both bounds are reported.
- **C7** There is no system/DIMM power cap that binds, and tFAW-style
  limits stay absent for PuD ACTs (assumption).

When C1 fails (2R or 2DPC), the bias is **optimistic** if 1-rank results
are doubled (true gain ≤1.35×). When C4 fails, the bias is optimistic for
both host and baseline. The processor-only baseline is affected the same
way (both are bandwidth-bound), so speedup is less biased than absolute
time. When C6 is ignored (full host power charged to 1 DIMM), the bias is
pessimistic for PuD energy efficiency.

---

## 5. Validation experiments

| # | Experiment | Supports | Simulator status | Cost |
| --- | --- | --- | --- | --- |
| V1 | Bank-count weak scaling (1→16 banks) with bus-utilization report | Per-bank independence; locates bus saturation | **Done (§3.3)** with the internal fixture `_generate(banks=…)` (`generator.py:34`) | Seconds |
| V2 | 1 vs 2 vs 4 DDR4 channels, same instance per channel | Linear channel scaling (C1–C3) | Needs small tool work: channel index in GEMM context (`generator.py:70`), `GenericDRAM(controllers=[…]×C)` and placement channel count (`pud_location_ddr4.cpp:111` allows it), runner reads `.ch*` (`pud_gemm.py:61–64`). Expected exactly C× by construction; still worth running as a regression check | Small |
| V3 | 1 vs 4 ranks on one channel | Quantifies the C1 failure (predicted ≤1.35×) | Placement supports rank 4 only (`pud_location_ddr4.cpp:52`); the GEMM generator rejects rank ≠ 1 (`generator.py:41–45`); needs a rank coordinate in the trace | Medium |
| V4 | Two workload sizes on one DIMM (Lseq 2048 vs 4096 = 2 subarray sets; or 2 instances) | Linear weak scaling in instances per DIMM (C5) | Needs a subarray/instance index in the GEMM generator (subarray 0 fixed today) | Small–medium |
| V5 | Refresh on vs off for a multi-instance run | That NoRefresh does not bias ms-scale e2e runs | `AllBank` refresh exists for other targets; refresh during PuD is unsupported (`pud-prada-commands-and-timing.md:132–134`), so this needs a decision | Decision first |
| V6 | Report `commands/ticks` per channel in every result | Guard: when U > ~0.7, per-channel scaling across ranks/SALP is invalid | Computable from existing `issued_command_occurrences` and `pud_in_memory_phase_ticks` | Trivial |
| V7 | Host-side bandwidth η vs active channel count (measured on a real CPU, STREAM-like) | C4 | Outside the simulator | Small (needs hardware) |

---

## 6. Draft methodology paragraph (for adaptation; not a decision)

> We simulate one DDR4-2400 channel populated with a single 8 Gb ×8,
> single-rank DIMM, and we evaluate a workload slice of B′ requests ×
> H′ KV heads at L = 2048. Attention for distinct (request, KV-head, layer)
> instances shares no operands and no intermediate results: Q×Kᵀ and S×V for
> one KV head read only that head's K/V and Q group, and all cross-instance
> reductions run on the host. We therefore map instances to channels without
> any cross-channel PuD communication. Memory channels share no command,
> data, or bank resources, and the host-side operations we model are
> bandwidth-bound per channel. A C-channel system that runs C times the
> slice thus has the same per-channel time, GFLOPS per channel, speedup
> over processor-only execution, and DRAM energy per FLOP as our simulated
> channel, i.e., weak scaling in the sense of [PrIM]. This follows common
> practice of evaluating one channel/rank [SIMDRAM, PipeDRAM] or one device
> and scaling by device count [AttAcc]. We do not extrapolate across ranks
> or DIMMs sharing a channel. PuD commands share the channel's
> command/address bus, and our kernels already occupy 74% of its issue
> slots with one rank. We attribute 1/C_sys of host static power to each
> channel and report system-level power for C_sys = ⟨N⟩. System latency is
> reported for the stated number of resident instances per DIMM, which
> DIMM capacity in PuD layout determines.

---

## 7. Assumptions the user must confirm

1. Target scale-out axis: channels with 1DPC/1R (C1), and the target
   C_sys (e.g., 8/12-channel server CPU). Or is 2R/2DPC intended? (If so,
   V3 is required.)
2. Partitioning unit: (request, KV head, layer) instances, never split
   across channels. Is Lseq always a multiple of 2048, and is Lseq > 2048
   handled by serializing subarray sets?
3. Instances per DIMM in the reported system configuration, i.e., which
   model and batch fix the DIMM count (capacity, §4.6).
4. Host model: memory-bound with η independent of C, and how the host
   gather/projection is treated (included or excluded).
5. Host static power attribution rule (1/C_sys, or both bounds) and the
   host power numbers.
6. No power cap or tFAW limit on PuD activations (current modeling
   assumption), and whether peak power is reported per DIMM or per system
   (lockstep sum).
7. Whether the slides' ×2-rank / ×64-SALP projections should be restated
   under the command-bus ceiling (§3.4), or whether broadcast/multi-bank
   PuD commands become a research direction. That would be a new modeling
   decision.
8. Whether the 1-CK-per-command bus occupancy (project assumption,
   `pud-prada-commands-and-timing.md:118`) is acceptable as the basis for
   the scaling ceiling.

## 8. Sources

- `Papers/2105.12839v2.pdf` (SIMDRAM), `Papers/2402.19080v2.pdf` (MIMDRAM),
  `Papers/Oliveira et al. - 2026 - PipeDRAM….pdf`,
  `Papers/Shin et al. - 2024 - A Processing-using-Memory Architecture….pdf`
  (PRADA), `Papers/3770743.3803970.pdf` (PAGE, DAC'26),
  `Papers/Gomez-Luna et al. - 2022 - Benchmarking a New Paradigm UPMEM PrIM (IEEE Access, arXiv 2105.03814).pdf`
  (downloaded from arxiv.org/pdf/2105.03814 during this investigation).
- Prior snapshots in this directory (AttAcc/NeuPIMs/CENT/PAPI code facts).
- Repository source and decisions cited inline. Sanity-run script:
  session scratchpad `bank_sweep.py` (not committed). It imports
  `tools.pud_gemm_generator.generator._generate` and
  `experiments.pud_gemm._simulate`.
