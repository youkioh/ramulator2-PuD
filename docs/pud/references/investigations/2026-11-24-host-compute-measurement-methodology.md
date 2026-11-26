# Host-compute measurement methodology: real-CPU kernels + simulated DRAM

> **2026-11-26:** the e2e host model no longer uses this calibration as input;
> it follows AttAcc's formulation ([decision H §5](../../decisions/pud-e2e-attention-host-model.md)).
> This report and `experiments/host_kernels/` (incl. the 3,072-instance
> headline-size unit, `data/headline/`) remain a dated investigation and a
> supporting check.

Investigation date: 2026-11-24. Repository baseline: `8299bdd` (plus the
uncommitted energy edits on `feature/pud-energy-e2e`).

This is an exploratory snapshot. Nothing here is an Accepted project
decision. It asks whether replacing the assumed host-compute parameters of the
[e2e host model](../../decisions/pud-e2e-attention-host-model.md) (§5, §7, §8,
§10 "host accumulation") with kernel times measured on this container's CPU,
composed with the Ramulator2-simulated DRAM timeline, is publishable and
sound, and how it would be done. It extends, and does not repeat, the
[methodology survey](2026-11-20-e2e-host-pud-methodology-survey.md) (§2 table)
and the [results report](2026-11-20-e2e-attention-energy-results.md) (§5.1,
§8).

Labels: **Verified (paper)** = read in the paper text during this
investigation (section/page given); **Verified (machine)** = probed on this
machine on 2026-11-24; **Verified (repo)** = current source/documents;
**Vendor** = read from a third-party spec table, not the manufacturer
datasheet; **Unverified** = not established; **Inferred** = my analysis;
**Proposal** = for the user to decide.

## 0. Verdict

**Inferred.** Defensible, *as a calibration of the host-compute parameters*,
under these conditions; not defensible as "measure the host on a real machine
and add it to the simulation" without them:

1. Only the **compute part** of each host kernel is measured, with its
   operands resident in on-chip caches (or with the memory term removed by
   construction); every DRAM byte stays in the simulated/analytical memory
   model. A measured time that includes the real machine's own DDR5 traffic
   must not be added to simulated DDR4 traffic (double count, and wrong
   memory system).
2. The **composition rule** is stated and applied identically to PuD and the
   processor-only baseline: `max(compute, memory)` for a streaming kernel that
   overlaps the two, sum only where the modeled schedule actually serializes
   them (the strict-phase barrier). Both are reported (sum = no-overlap upper
   bound).
3. The **processor-only baseline gets the same treatment**: its dot products
   are measured with a state-of-the-art kernel (AVX-512 VNNI/BF16 class), not
   charged zero and not charged a naive loop.
4. The modeled host is declared as **"the measured CPU (AMD EPYC 9335, Zen 5,
   32 cores) attached to the simulated 8-channel DDR4-2400 memory"**, a
   hypothetical pairing, and the measured rates are reported as socket-level,
   multi-threaded, frequency-recorded numbers with run-to-run statistics.
5. **Power stays parametric** (RAPL is not readable here, §3.4); measured time
   × assumed power is disclosed as such, with the CPU's published TDP as the
   active-power anchor and a sensitivity range.

What it buys is limited: on the current results the host accumulation is
65–522 µs of 1.3–7.6 ms steps and its rate sensitivity is −7% to +22%
(results §5.1, §8). The measurement removes an `[A]` label from one
parameter; it does not change the conclusion that PuD is slower than the
processor-only baseline at the best points (results §8).

No PuD paper read does this hybrid; the closest precedents are RecNMP
(measured host operators + simulated offload, combined as a weighted
speedup), Accelerometer (analytical offload model with measured
parameters), LLMServingSim (profiled op tables + modeled PIM) and AttAcc's
A100-fitted terms (§1.2–§1.3). Framing the measurement as *parameter
calibration of the analytical host model* matches these; framing it as
"measured host time" does not.

## 1. Precedent

### 1.1 Papers in `Papers/` (Verified (paper), text extracted with pymupdf)

| Work | PuD/PIM-system host time | Baseline time | Host/baseline energy | Memory side | Measured + simulated summed? |
| --- | --- | --- | --- | --- | --- |
| SIMDRAM (ASPLOS'21, arXiv 2105.12839v2) | gem5 SE, 1 OoO x86 core 4 GHz, DDR4-2400 1ch/1rank (§6, Table 2, p.11) | Real Skylake 16 cores, "CPU code is optimized to leverage AVX-512"; timers `sys/time.h`; real Titan V via cudaEvents, "kernel execution time that excludes data initialization/transfer time"; "average of five runs ... each with a warmup phase" (§6, p.11) | CPU: Intel RAPL; GPU: nvml (§6, p.11) | CACTI + 22%/extra activated row (§7.2, p.12) | No. Throughput and energy efficiency normalized to the CPU (§7.1–7.3, Fig. 10–11) |
| MIMDRAM (HPCA'24, arXiv 2402.19080v2) | gem5 SE, 1 core 4 GHz, DDR4-2400 1ch (§7, Table 2, p.11); 12 apps "end-to-end in our evaluations" (§7, p.11) | Real Skylake 16 cores, AVX-512; real A100, kernel time excluding init/transfer (§7, p.11) | RAPL; nvml (§7, p.11) | CACTI + 22% (§7, p.11) | No. Ratios to CPU (Fig. 9–11) |
| PipeDRAM (Oliveira et al. 2026) | In-house cycle-level simulator validated against gem5 SIMDRAM/MIMDRAM; 1 OoO core "only for instruction offloading" (§5, Table 2, p.10) | CPU and GPU numbers **reused from a prior artifact**: "These CPU and GPU measurements are not collected in this work; instead, we obtain them from the publicly available open-source artifact of prior work" with "the same workloads, compilation settings, and input datasets" (§5, p.10) | Reused RAPL/GPU measurements: "CPU RAPL and GPU measurements are immutable paper inputs and are not remeasured because they depend on the original evaluation platforms" (Appendix A.3.2) | CACTI + 22% (§5, p.10) | No. Ratios |
| PAGE (SK hynix/Cornell, `Papers/3770743.3803970.pdf`) | gem5-based in-house PuD simulator, validated against DRAM Bender measurements "<1.6%" latency difference (§5.1, p.5); host xPU runs "compute-intensive GEMM and non-linear operations" (§4, p.3) but is not timed | None (prior PuD designs, emulated in gem5) (§5.1) | None | Modified DRAMPower, undisclosed power model (§5.1, p.6) | No host in the number |
| PRADA (Shin et al. 2024, `Papers/Shin...`) | In-house simulator; "Vector ADD and GEMV time in application level is measured using PrIM benchmark suite" (§6.3, p.7) | Ambit (simulated) | None | SPICE + simulator | No |
| UPMEM PrIM (Gómez-Luna et al., IEEE Access 2022) | Real UPMEM system; DPU time + inter-DPU sync included (§5.2, p.27) | Real Xeon E3-1225 v6 and Titan V; "we include only the kernel times" (§5.2, p.27) | RAPL on CPU, NVIDIA SMI on GPU, DIMM energy for PIM "which can be done in x86 sockets" (§5.2, p.27) | Real hardware | No (all measured; ratios) |
| FCDRAM (HPCA'24), SiMRA (DSN'24) | Real-chip characterization with DRAM Bender (FCDRAM §3 Fig. 4; SiMRA §3 Fig. 2) | — | — | Measured on chips | SiMRA §8 (p.11): measured per-operation latency on chips, then "We analytically model the execution time of the arithmetic and logic microbenchmarks using the highest throughput values" — measured primitive costs composed analytically, DRAM side only |

### 1.2 Papers fetched from the web (Verified (paper) unless marked)

| Work | PuD/PIM-system host time | Baseline | Host/baseline energy | Memory side | Hybrid sum? |
| --- | --- | --- | --- | --- | --- |
| Ambit (MICRO'17, people.inf.ethz.ch PDF) | §8 apps in gem5 full-system, "Our simulations take into account the cost of maintaining coherence" (p.11); host bitcount included in "end-to-end query execution time" (§8.1, p.11) | §7 raw throughput vs Skylake, GTX 745, HMC 2.0 (p.10; real hardware implied, not stated); §8 baseline simulated in gem5 with 128-bit SIMD (p.11) | "Our energy numbers include only the DRAM and channel energy, and not the energy consumed by the processor" (§7, p.10) | Rambus power model, +22%/wordline (§7, p.10) | No (single simulated system) |
| pLUTo (MICRO'22, arXiv 2104.07699) | Custom command-level simulator (§7.1, p.11) | "real system ... Intel Xeon Gold 5118 CPU and an NVIDIA GeForce RTX 3080 Ti", SSE2/SSE4 (§7.1, p.11) | Not stated (Unverified) | CACTI 7 per command (§7.1, pp.11–12) | No; ratios. Host serial CRC reduction noted (§8.2, p.12), how it is timed is Unverified |
| Proteus (ICS'25, arXiv 2501.17466v2) | In-house cycle-level simulator validated against gem5 SIMDRAM/MIMDRAM (§6, p.11) | Real Comet Lake 16 cores AVX-512; real A100 (CUDA, tensor cores), kernel time excludes init/transfer (§6, p.11) | RAPL; nvml (§6, p.11) | CACTI 7 + 22% (§6, p.11) | No; ratios (Fig. 11–12). Whether non-offloaded code is in the Proteus number: Unverified |
| DaPPA (arXiv 2310.10168 v3) | SIMDRAM time from the MIMDRAM gem5-based cost model; PNM from uPIMulator (§5.1, p.6) | Other PIM frameworks, all simulated (§4, p.5) | None | — | Simulated + **analytical** transfer ("calibrated against published characterization", §5.1, p.6), no measured part |

| Work | PIM-system host time | Baseline | Host/baseline energy | Memory side | Hybrid sum? |
| --- | --- | --- | --- | --- | --- |
| DAMOV (IEEE Access'21, arXiv 2105.03725) | ZSim + Ramulator; real hardware "cannot be performed practically" (§2.1, p.4) | Host also ZSim (Table 1, p.7); real Xeon E3-1240 + VTune only to *select* functions (§2.2, §3.1) | Per-event pJ on simulator counts (Table 1, p.7); no McPAT/RAPL | Ramulator (HMC) | No |
| AttAcc (ASPLOS'24, ACM open copy) | In-house simulator "by modifying Ramulator", GPU analytical from peak FLOPS/BW (§7.1 p.12, §2 p.5) | DGX A100 simulated; real DGX A100 used only for validation (no error figure given) | Synthesized units, FinCACTI, HBM per-access energy (§7.1) | Ramulator 2 | No (validation only). Earlier survey §3.1 (Verified code): ACT/NORM times are linear fits to real A100 data, summed with simulated PIM time — measured-calibrated analytical terms |
| NeuPIMs (ASPLOS'24, arXiv 2403.00579) | ONNXim + DRAMsim3 cycle co-simulation (§8.1, p.10) | GPU-only = real A100 + PyTorch (§8.1, p.10) | None for NPU; memory power only, energy inferred from power × speedup (p.12) | DRAMsim3, 4× read power for PIM | No |
| Newton (MICRO'20) | Modified DRAMsim2 (§IV, p.9) | "Ideal Non-PIM" analytical (DRAM transfer time); GPU in GPGPU-Sim + CUTLASS | None: "Ideal Non-PIM would incur compute power which we ignore" | DRAMsim2 | No |
| IANUS (ASPLOS'24, arXiv 2410.15008) | In-house NPU+PIM simulator, validated "within a 5% error margin" (§6.1, p.8) | Real A100, PyTorch 2.0, `torch.cuda.Event` (p.9) | Dynamic only; "Static energy consumption was not incorporated" (p.10); A100 TDP 400 W used for cost (p.13) | AiM-like model | No |
| PIM-GPT (arXiv 2310.09385) | Event-driven cycle simulator (§5.1, p.8) | Real T4 (`torch.cuda.Event`) and Xeon Gold 6154 (`time.time()`) (pp.8–9) | GPU pynvml; CPU via the `s-tui` power monitor | IDD × latency × VDD; 5.5 pJ/bit I/O | No |
| CENT (ASPLOS'25, arXiv 2502.07578) | Ramulator2 GDDR6-PIM + analytical CXL (§6, pp.9–10); a "Host CPU" segment in Fig. 14c whose source is not stated (Unverified) | Real 4×A100 + vLLM | nvidia-smi at 100 ms (§7.2, p.12) | Activity-based power model | No |
| PAPI (ASPLOS'25, arXiv 2502.15470) | Simulator "based on Ramulator2 and AttAcc", GPU included (§7.1, p.9) | Simulated | Simulated | Ramulator2/AttAcc | No |
| Samsung HBM-PIM (ISCA'21) | Unverified (not read) | | | | |

Hybrid-methodology precedents outside the list (Verified (paper)):

- **RecNMP (Ke et al., ISCA'20, arXiv 1912.12953)**: "Our experimental setup
  combines real-system evaluations with cycle-level memory simulations"
  (§IV, p.8). Non-offloaded operators (FC) are measured on an 18-core Skylake
  (incl. a measured 12–30% FC improvement from reduced cache contention,
  §V.B); offloaded SLS operators are simulated (Ramulator, CACTI, synthesis).
  End to end: "we calculate the total speedup by weighting the speedup of both
  SLS and non-SLS operators" (§V.C, p.10). This is the closest PIM precedent:
  an Amdahl-weighted *ratio*, not a sum of absolute seconds; energy is memory
  only.
- **Accelerometer (Sriraman & Dhanotia, ASPLOS'20)**: analytical offload
  model (LogCA extension), e.g. sync speedup
  `1 / [(1−α) + α/A + (n/C)(o0 + L + Q)]` (§3, pp.8–10); parameters measured
  with "micro-benchmarks that measure execution time on the host and the
  accelerator" and spec-sheet rooflines (§4, pp.10–11); validated in
  production "with ≤ 3.7% error". Time only.
- **TensorDIMM (Kwon et al., MICRO'19, arXiv 1908.03072)**: "hybrid
  evaluation methodology that utilizes both cycle-level simulation and a
  proof-of-concept prototype" (§5, p.9); end-to-end time measured on a real
  DGX with one GPU emulating the near-memory node, Ramulator used to show the
  emulation is bandwidth-faithful. Simulated time is not added to measured
  time.
- **LLMServingSim** (earlier survey §2.1, Verified README/code, not re-read
  here): per-operator latency tables profiled on real GPUs drive an
  event-driven serving simulation in which PIM attention latency comes from a
  fit to simulation — measured host op latencies and modeled PIM latencies on
  one timeline. Not a peer-reviewed paper claim checked here.
- Context only: GenZ (arXiv 2406.01698, §III p.5) uses
  `T_op = max(C_op/(FLOPS·Eff_C), M_op/(BW_mem·Eff_mem))` with efficiencies
  "derived from profiling real NPUs"; LLMCompass (arXiv 2312.03134, §III-C
  p.5) measures kernel-launch overhead on the real GPU and validates against
  real hardware. Boroumand et al. (ASPLOS'18) drive an energy model with
  counters measured on a real Chromebook (§3.1, p.3) but evaluate PIM fully in
  gem5 (§9, p.11). UPMEM ML training (arXiv 2207.07886, §5) is fully measured.

### 1.3 Patterns

- **Common**: simulated PuD/PIM (gem5, in-house cycle simulator, Ramulator,
  DRAMsim) compared as a **ratio** against a **real-machine** CPU/GPU
  baseline (SIMDRAM, MIMDRAM, Proteus, pLUTo, PrIM, NeuPIMs, IANUS, PIM-GPT,
  CENT). The SAFARI PuD line uses AVX-512-optimized CPU code, RAPL and NVML,
  repeated runs with warm-up (SIMDRAM §6). GPU kernel time usually excludes
  data initialization/transfer.
- **Common**: host and PIM both simulated or analytical (Ambit §8, DAMOV,
  AttAcc, PAPI, Newton, DaPPA), with real hardware used only to validate or to
  select kernels.
- **Common**: energy is partial — DRAM/PIM only (Ambit, NeuPIMs, Newton) or
  dynamic only (IANUS, AttAcc); measured host power appears only where the
  host *is* the real baseline.
- **Rare**: measured host behavior combined with simulated offload into one
  end-to-end figure — RecNMP (weighted speedup), Accelerometer (analytical
  model with measured parameters), LLMServingSim (profiled tables + modeled
  PIM), AttAcc's A100-fitted ACT/NORM terms. Reusing measurements from a prior
  artifact (PipeDRAM) is accepted at MICRO/ISCA-tier venues when disclosed.
- **No precedent found**: summing absolute measured host *energy* with
  simulated DRAM energy; measuring host kernels on a CPU whose memory system
  differs from the simulated one and adding the times without a stated
  decomposition. The closest accepted forms are "measured per-op cost as a
  model parameter" (Accelerometer, GenZ-style calibration, LLMServingSim) —
  which is the framing recommended here (§0).

## 2. Soundness analysis (hostile-reviewer view)

### 2.1 Machine mismatch and what may be measured

Facts that set the problem (Verified (machine), §3): the measured CPU is a
32-core Zen 5 EPYC 9335 with AVX-512 (incl. VNNI, BF16, VBMI), 1 MiB L2 per
core, 4 × 32 MiB L3, and its own DDR5 memory (12 channels on this socket per
Vendor tables); the modeled host is "an 8-channel DDR4-2400 server socket"
(H §1, `C_sys = 8` [A]) whose host compute is today a rate parameter.

- **Inferred. The only quantity that transfers between the two machines is
  the core-side compute cost of a kernel whose data are already on chip.**
  Any time the real machine spends waiting for its own DRAM reflects DDR5-6400
  ×12 (≈ 400+ GB/s nominal, Vendor) rather than the simulated 8 × 19.2 GB/s,
  and the same bytes are already charged in the simulated model (partial-sum
  RD phases, §2 of H) or the analytical weight term (H §5). Adding a
  DRAM-streaming measurement would double-count them, and with the wrong
  bandwidth.
- **Decomposition** per host kernel `k`: `T_k = compose(C_k, M_k)` with
  `C_k` = measured in-cache compute time on the measured socket (all cores),
  `M_k` = simulated (RD phases) or analytical (`bytes/(eta*BW)`) memory time
  on the modeled memory. `C_k` is measured on operand blocks sized to stay in
  L2 (per core ≤ ~512 KiB working set), repeated over the full logical size,
  so the measurement contains no DRAM time by construction. A second,
  streaming variant (working set ≫ L3) is measured only as a diagnostic to
  show the kernel is compute- or memory-bound on the real machine; it is not
  composed.
- **Composition — roofline argument.** For a kernel that streams operands
  and computes on them with hardware prefetch, `max(C, M)` is the standard
  roofline bound (AttAcc uses `max(compute, memory)` per layer, survey §3.1,
  Verified code); `C + M` is the no-overlap bound. In this model the two cases
  correspond to schedules, not to the kernel:
  - *Processor-only baseline*: K/V are streamed and consumed by dot products;
    a real CPU overlaps these. `max` is the defensible default; `sum` is
    pessimistic for the baseline (and so optimistic for PuD).
  - *PuD system*: the current phase graph puts `rd_score_ps[g]` and the
    accumulation in different phases with a global barrier (H §6), which is a
    project modeling choice that makes `sum` the consistent composition. A
    reviewer will ask why the host cannot accumulate while partial sums
    arrive; the honest answer is "strict phases are a modeled simplification",
    and the `max` (accumulate-on-arrival) variant must be shown beside it.
  - Using `max` for the baseline and `sum` for PuD is defensible only if the
    paper states that the asymmetry comes from the modeled PuD schedule; the
    safer presentation reports both systems under both rules.
- **Inferred. Under the accepted numbers the composition rule matters more
  than the measured rate.** For llama3.1-8b at `(1,4)` the readback is
  1,840 µs and host accumulation 261 µs (results §5.1). Any accumulation rate
  above `adds / readback time` (≈ 133 M score adds per socket per 0.87 ms ≈
  150 adds/ns, §4.1) makes the accumulation fully hidden under `max`.
- **Reviewer objection: "mixed-era system".** A 2024 Zen 5 compute socket
  with 2014-era DDR4-2400 is not a product. Mitigation: the PuD substrate is
  DDR4 by project choice (H §1); state the host as a hypothetical "modern
  32-core host on the PuD DDR4 channels", give the measured socket rate as one
  point, and show the sensitivity over 0.25×–4× of it (which covers older/
  smaller sockets) so no conclusion depends on the pairing.

### 2.2 What the measured kernels must be

The kernels must perform exactly the host work the model assumes, on data in
the format the model delivers (H §2, §5; W §6–§7, §12). Transposition is
ideal (H §2), so the host receives horizontal one-byte elements: the
measured kernels **include FP8 decode but no bit-serial→value conversion**;
any vertical-to-horizontal cost belongs to the (zero) transpose phase and must
not be measured on the CPU (doing so would contradict the ideal-transposition
assumption, and a CPU bit-matrix transpose is not what a DTU would cost).

| Host work (model term) | Measured kernel (exact) | Notes |
| --- | --- | --- |
| Score accumulation (`score_accumulation`, H §10) | For each instance, query and dot product: decode `128/d_s` FP8 E4M3 (or INT8) partial sums and add them in FP32 in ascending column order (W §12), write one FP32 score | Count = `G*L*(128/d_s-1)` adds per instance (H §10). Decode via 256-entry LUT (`vpermi2ps`/`vpermb` class) or bit manipulation; no native FP8 conversion instructions exist on Zen 5 (Inferred from the absence of AVX10.2 flags; Unverified that no faster path exists). INT8: sign-extend + add (or `vpdpbusd` with ones). The FP32-in-ascending-order rule forbids reassociation only if bit-exactness is claimed; for timing, a reassociated SIMD reduction is the realistic kernel and must be stated |
| Scale + softmax (`softmax_elementwise`, currently 0) | Per (instance, query): scale `L` FP32 scores, max, `exp`, sum, normalize, quantize S to the run format (W §12: FP8 RNE-saturating / INT8 per-row scale) | `n_inst*G*L` elements per slice. Use a vectorized `exp` (e.g. SLEEF-class polynomial); quantization to FP8 is part of the kernel because the model writes S as FP8 |
| Context accumulation (`context_accumulation`) | Decode and add `L/d_c` partial sums per output element, `G*128` outputs per instance | Count = `G*128*(L/d_c-1)` |
| QKV generation, output projection (`qkv_weights`, `projection_weights`) | INT8/FP8-weight GEMV/skinny GEMM with `B` rows (B = 4 or 16), `d_model×(H_q+2H_kv)*128` and `H_q*128×d_model` per layer | Memory-bound by ≥ 100× (§4.1); measure in-cache compute only to *show* `C ≪ M`, keep the memory term. An optimized library (oneDNN INT8 / BF16) is expected |
| Processor-only baseline dot products (`baseline_compute`, today `none`) | Score `q·K` (G queries share one K, i.e. a `G×128×L` GEMM per instance) and Context `S·V`, on one-byte K/V, plus the same softmax and the same projection GEMVs | Must be the best available CPU kernel for the format: INT8 via AVX-512 VNNI (`vpdpbusd`), FP8 via decode-to-BF16 + `vdpbf16ps` (avx512_bf16 present) or oneDNN; compare against a naive loop to show the gap. A zero-compute or scalar baseline is a strawman in either direction |

- **Reviewer expectation (Inferred, consistent with SIMDRAM/MIMDRAM/Proteus
  §6 "optimized to leverage AVX-512", Verified (paper)).** The baseline CPU
  kernels must be vectorized with the widest relevant ISA and, where a
  library exists, a library kernel. For this machine: OpenBLAS in numpy uses
  the `SkylakeX` kernel set (FP32/FP64 only; no INT8/FP8 GEMV) — not
  sufficient for one-byte data. A hand-written AVX-512 kernel is acceptable
  if it is shown to reach a stated fraction of the core's theoretical peak
  (e.g. ≥ 50–70% of FADD or VNNI port throughput in cache).
- **Both systems use the same kernel family** for shared work (softmax,
  projections, FP8 decode), so the comparison does not depend on code quality
  differences.

### 2.3 Scaling one measured machine to the modeled socket

- The model charges socket-level time per slice as
  `count_slice * C_sys / rate_socket` (H §10). The measured quantity is
  therefore `rate_socket` = total work / wall time with **all cores of the
  measured socket** running the kernel on independent instances
  (instances never span channels, H §1). Single-thread rate × cores is not
  acceptable: all-core frequency is lower than single-core boost (single-core
  probe ≈ 4.4 GHz, §3.3; all-core value not measured), L3 is shared per CCD,
  and SMT siblings share ports.
- Report: threads used (32 physical, SMT off/unused, one thread per core,
  pinned), achieved frequency (from a calibrated dependent-add loop, since
  `scaling_cur_freq` reports only P-states here, §3.3), compiler and flags,
  kernel source hash, input sizes.
- Per-channel slice: the slice's host time is not "1/C_sys of the cores";
  because the host processes all slices concurrently, the slice time equals
  the socket time for the whole socket's work (current H §1/§10 rule). The
  measured rate keeps this rule unchanged.
- NUMA: one NUMA node on this machine (Verified (machine)); in-cache kernels
  make NUMA immaterial. If a modeled socket has a different core count,
  scale `rate_socket` linearly only as a labeled assumption; prefer reporting
  the measured 32-core value and the sensitivity.

### 2.4 Measurement validity in this container

- Verified (machine): bare metal (no `hypervisor` flag; steal 0 in
  `/proc/stat`), cgroup v2 with `cpu.max = max` and cpuset `0-63`, so no
  quota or steal. But the machine is shared: during probing 4 Python
  simulation workers ran at 100% each (load ≈ 4.2 on 64 CPUs).
- Frequency is not controllable from the container (no `CAP_SYS_ADMIN`;
  governor `ondemand`, `acpi-cpufreq`, boost on). Turbo makes results depend
  on how many cores are busy, including other tenants'. Mitigation: record
  effective frequency per run; run the all-core measurement when the sweep is
  not running; report min/median/p95 and the frequency.
- Timing: `clock_gettime(CLOCK_MONOTONIC_RAW)` around a kernel invocation
  ≥ ~100 µs (timer overhead negligible) or `rdtsc` with `constant_tsc`/
  `nonstop_tsc` (present); warm-up iterations discarded; ≥ 30 independent
  process runs × ≥ 100 repetitions; report the median and a bootstrap 95% CI
  of the median, plus min. The quick probe (§3.3) shows a stable median with
  rare 10× outliers, so mean-based statistics are inappropriate.
- Counters are unavailable (§3.2), so "compute-bound in cache" must be
  demonstrated by size sweeps (time per element flat across in-L1/L2 sizes,
  rising past L3), not by cache-miss counters.

### 2.5 Energy

- Verified (machine): RAPL is **not readable** — no `intel-rapl` powercap
  zone, no `/dev/cpu/*/msr`, and `perf_event_open` on the `power/energy-pkg`
  PMU is denied even under `sudo` (`perf_event_paranoid = 4`, no
  `CAP_PERFMON`/`CAP_SYS_ADMIN`/`CAP_SYS_RAWIO` in the container bounding
  set). Even if readable, AMD package energy is socket-wide (other tenants'
  load included) and would describe Zen 5 + its DDR5 I/O, not the modeled
  host; it would also not include DRAM (AMD exposes no DRAM RAPL domain —
  Unverified).
- Defensible options (Inferred):
  1. Keep the two-state model (H §8) with measured `T_active`; set
     `P_active` from the CPU's published TDP (210 W, Vendor; verify on the
     AMD datasheet before citing) as an upper anchor and `P_idle` from a
     cited idle measurement of the same part (none found; Unverified), and
     sweep both. This is "measured time × modeled power" and must be labeled
     so.
  2. Per-operation energy (pJ/FLOP, pJ/B) in the AttAcc style (survey §3.1)
     — avoids idle-power choices but omits static power, which dominates
     during the long PuD phases (survey §2.2 item 4).
  Mixing measured time with assumed power is a disclosed estimate, not a
  measurement; precedent for measured host power exists only where RAPL/NVML
  were available (SIMDRAM, MIMDRAM, Proteus, PrIM §1.1).
- The energy ratio PuD/processor is already insensitive to host power (~4×
  across 25/75–100/300 W, results §8); the measured time enters only through
  `T_active`.

### 2.6 Can the hybrid mislead?

- Toward PuD (Inferred): today the baseline has zero compute (H §7); adding
  measured baseline compute under `sum` raises its time (results §8: speedup
  0.221 → 0.294 for llama3.1-8b with the assumed rate) and favors PuD; under
  `max` it changes nothing because the baseline is memory-bound by ≫ 10× (§4.1).
  Using `sum` for the baseline would be an unfair inflation.
- Against PuD: measuring a slow FP8 decode or an unvectorized accumulation
  inflates PuD's host phases; a strict-phase `sum` also forbids the overlap a
  real implementation would use.
- Hidden coupling: a modern core's compute rate makes all host compute
  negligible, so the result then rests entirely on the memory model — the
  report must say that, rather than present "measured host" as validating
  the end-to-end number.
- Pre-emptive bounds: report (a) compute = 0, (b) measured rate, (c) 0.25×
  measured, each under `max` and `sum`, for PuD and baseline; show the best
  `(d,u)` is unchanged (it already is across 256–4096 adds/ns, results §8).

### 2.7 Claims

The hybrid **can** support:

- "Host compute times are calibrated by measuring the host kernels on a
  32-core AMD EPYC 9335 (Zen 5) with AVX-512, in cache, multi-threaded; DRAM
  time and energy are simulated." (with §2.3/§2.4 reporting).
- "Host compute is not the bottleneck of either system; conclusions hold
  under 0.25×–4× of the measured rate and under both composition rules."
- A fairer processor-only baseline (non-zero, optimized compute).

It **cannot** support:

- Measured end-to-end time or energy of any system (the memory system,
  the host–DRAM pairing, the PuD substrate and the composition are modeled).
- Measured host energy or power on this machine (RAPL unavailable).
- Claims about cache/coherence effects, host–PuD contention, or OS/driver
  overheads of a real PuD host (not modeled; H open issues).
- Any statement that the result "validates" the analytical host model of
  another CPU.

## 3. Feasibility on this machine (Verified (machine), 2026-11-24)

### 3.1 CPU, memory, toolchain

- `lscpu`: AMD EPYC 9335 32-Core Processor, family 26 model 2 (Zen 5), 1
  socket, 32 cores × 2 threads = 64 CPUs, 1 NUMA node; L1d 48 KiB/core, L2
  1 MiB/core, L3 128 MiB (4 × 32 MiB); max 4,420.9 MHz, min 1,500 MHz,
  "Frequency boost: enabled". Board Supermicro H13SSL-NT (sysfs DMI).
- Vendor (Supermicro CPU table via search, not the AMD datasheet): base 3.0
  GHz, boost 4.4 GHz, TDP 210 W, 12 channels DDR5-6400. To verify before
  citing.
- SIMD flags: avx2, fma, avx512f/dq/cd/bw/vl, avx512ifma, avx512_vbmi,
  avx512_vbmi2, avx512_vnni, avx_vnni, avx512_bf16, avx512_bitalg,
  avx512_vpopcntdq, gfni, vaes, vpclmulqdq, avx512_vp2intersect. No FP8
  conversion ISA (no AVX10.2/AMX flags).
- Container: cgroup v2 root (`0::/`), `cpu.max = max 100000`, cpuset `0-63`,
  `nr_throttled 0`; no `hypervisor` flag, `/proc/stat` steal 0; uid 1003
  with passwordless `sudo`, but empty effective capabilities and a bounding
  set without `CAP_SYS_ADMIN`, `CAP_PERFMON`, `CAP_SYS_RAWIO`; SMT on.
- Memory: 251 GiB total (`free -g`), 7 GiB swap fully used; THP `madvise`.
  DIMM/channel population not visible (no `/sys/firmware/dmi`, no EDAC
  `mc0`, no `dmidecode`).
- Frequency: `acpi-cpufreq`, governor `ondemand`, P-states 3.0/2.2/1.5 GHz
  (`scaling_max_freq` = `bios_limit` = 3.0 GHz), `cpb` = 1. `scaling_cur_freq`
  reads ~1.49 GHz on all sampled CPUs even under load, i.e. it does not
  report boost.
- Toolchain: gcc 13.3.0 and clang 18.1.3 (both accept `-march=znver4`, neither
  `znver5`). numpy 2.5.2 (project venv) linked to scipy-openblas 0.3.34
  (`DYNAMIC_ARCH`, runtime core `SkylakeX`); no system BLAS/MKL/BLIS/oneDNN
  libraries in `ldconfig`; no PyTorch.

### 3.2 Counters and energy

- `perf` binary absent; `kernel.perf_event_paranoid = 4`. PMUs listed in
  `/sys/bus/event_source/devices`: `cpu`, `power` (event `energy-pkg`,
  `event=0x02`, scale 2.328e-10 J), `msr`, `ibs_*`, … A test
  `perf_event_open` for `power/energy-pkg` (CPU-wide) and for `cycles`
  (per-thread) returned "Permission denied" as the user and under `sudo`.
- `/sys/class/powercap` holds only `dtpm` (no RAPL zones); `/dev/cpu`
  absent; hwmon exposes only NVMe and NIC temperatures.
- Conclusion: no hardware counters and no energy measurement from inside
  this container. Enabling them needs host-side changes (container
  capabilities or `perf_event_paranoid`), which this investigation did not
  attempt.

### 3.3 Timing noise (quick probe, single thread)

Probe: AVX-512 FP32 sum of a 16 KiB L1-resident array, 16 passes (65,536
adds) per sample, 3,000 samples, `CLOCK_MONOTONIC_RAW`, gcc `-O2
-march=znver4`; a dependent-add loop estimates frequency. Load during the
probe ≈ 4.2 (4 sweep workers at 100%).

| Placement | eff. GHz | min ns | median ns | p95 ns | max ns | CV |
| --- | --- | --- | --- | --- | --- | --- |
| pinned CPU 0 | 4.41 | 508 | 520 | 520 | 660 | 0.75% |
| pinned CPU 47, run 1 | 3.63→4.43 | 508 | 520 | 520 | 5,180 | 16.4% |
| pinned CPU 47, run 2 | 4.43 | 508 | 520 | 520 | 660 | 0.95% |
| unpinned | 4.14→4.41 | 508 | 520 | 520 | 4,600 | 14.3% |

- Medians are reproducible to the timer granularity (~1–2%); tails reach
  10× from rare interruptions, and the first ~0.1 s after start runs below
  full boost (ramp). Hence: pin, warm up ≥ 0.5 s, use medians.
- The probe gives ≈ 126 FP32 adds/ns on one core in L1 (≈ 28.6 adds/cycle at
  4.4 GHz vs. a 2 × 16-lane FADD peak of 32). This is **not** the defined
  kernel (no FP8 decode, no store, single core, L1) and must not be used as a
  parameter; it shows only that the 1,024 adds/ns/socket assumption (H §10)
  is within an order of magnitude of what a 32-core Zen 5 can reach.
- Multi-thread scaling, all-core frequency, and sensitivity to the
  concurrent sweep were not measured (to avoid disturbing the running sweep).

## 4. Proposed protocol (Proposal)

### 4.1 Kernel sizes (per socket per decode step, `C_sys = 8`, 128 instances)

Counts from H §10 / W §7 formulas (Inferred arithmetic):

| Shape | `d` | Score adds | Context adds | PS bytes read (each of Score, Context) | Softmax elements | Baseline Score MACs (= Context) | K+V bytes | QKV / proj MACs |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt3-6.7b | 1 / 4 / 8 | 33.3 / 8.1 / 3.9 M | 33.5 / 8.4 / 4.2 M | 32 / 8 / 4 MiB | 0.26 M | 34 M | 64 MiB | 0.20 / 0.07 G |
| llama3.1-8b | 1 / 4 / 8 | 133 / 32.5 / 15.7 M | 134 / 33.5 / 16.7 M | 128 / 32 / 16 MiB | 1.05 M | 134 M | 64 MiB | 0.40 / 0.27 G |
| llama3.1-70b | 1 / 4 / 8 | 266 / 65 / 31.5 M | 268 / 67 / 33.4 M | 256 / 64 / 32 MiB | 2.10 M | 268 M | 64 MiB | 1.34 / 1.07 G |

The baseline MACs need ≥ 1 byte of K/V per MAC per query group; at
`8 × 19.2 GB/s` the 64 MiB take ~0.44 ms, while an INT8 VNNI socket executes
268 M MACs in tens of µs (Inferred from ISA throughput; to be measured): the
baseline is memory-bound under `max`.

### 4.2 Kernels and variants

1. `acc_ps(fmt, d, n_out)`: decode + FP32 add of `128/d` (Score) or `L/d`
   (Context) one-byte partial sums per output; `fmt ∈ {E4M3, E5M2, INT8}`;
   `d ∈` the swept values.
2. `softmax_q(L, fmt)`: scale, max, exp, sum, normalize, quantize to `fmt`,
   per `(instance, query)` row of length `L = 2048`.
3. `gemv_w(B, K, N, wfmt)`: projections (QKV, output) with one-byte weights.
4. `base_score(G, L, fmt)` / `base_context(G, L, fmt)`: processor-only dot
   products (`G×128` by `128×L`, and `G×L` by `L×128`), best kernel
   (VNNI/BF16 or oneDNN if installed), plus a naive reference.

Each in two variants: **in-cache** (blocks ≤ 512 KiB/core, repeated to the
full logical count — this is the composed number) and **streaming** (full
socket data in DRAM — diagnostic only). Thread counts 1 and 32 (one per
physical core, pinned `taskset`/`pthread_setaffinity`), plus 8 (one CCD) to
expose L3/frequency scaling.

### 4.3 Statistics and reporting

- ≥ 0.5 s warm-up; ≥ 30 process launches × ≥ 100 timed repetitions each;
  median, bootstrap 95% CI of the median, min, p95; effective GHz per run;
  machine load (`/proc/loadavg`) per run; runs repeated with the simulation
  sweep stopped. Report compiler, flags, source hash, and the probe of §3.
- Acceptance: in-cache time per element flat (±5%) across block sizes within
  L2; kernel throughput as a fraction of the stated port peak.

### 4.4 Mapping to model parameters

| Measurement | Parameter | Change needed |
| --- | --- | --- |
| `acc_ps` 32-thread rate (adds/ns/socket), per format | `host_accumulate_rate` | Value only; per-format values would need a format-keyed parameter (new) |
| `softmax_q` rate (elements/ns/socket) | `host_elementwise_rate` (exists, default 0) | Value only |
| `gemv_w` in-cache time | none (kept memory-bound) | Report `C/M` ratio; add a `max` term only if `C > M` ever |
| `base_*` rate (MACs/ns/socket) | `baseline_compute` (exists: `accumulate_rate`) | New mode, e.g. `baseline_compute = "measured"` with its own rate parameter |
| Composition | none today (strict `sum`) | New option: `host_overlap = "sum" \| "max"` applied per (memory phase, compute phase) pair, for both systems |

Each measured value enters `HOST_DEFAULTS` with a new label (e.g. `[M]`
measured, with machine/date/source hash), distinct from `[A]`.

### 4.5 Sensitivity to include

- Rate × {0, 0.25, 1, 4} of measured, for accumulation, softmax, baseline.
- Composition `sum` vs `max`, for PuD and baseline, crossed with the above.
- Host power `P_idle/P_active` over the existing grid plus TDP-anchored
  values (210 W active, Vendor).
- Formats E4M3 / E5M2 / INT8 (decode cost differs).

### 4.6 Decisions the user must make before implementation

1. Adopt measured host rates at all, or keep them `[A]` and use the
   measurement only as a sanity bound.
2. Composition rule for PuD host accumulation (`sum` kept, `max` added) and
   for the baseline (`max` default?), and whether to report both.
3. Baseline kernel quality bar (library vs. hand-written AVX-512).
4. Whether the measured host is declared as the modeled host (EPYC 9335 +
   simulated DDR4) in the paper.
5. Power source (two-state with TDP anchor vs. per-op).

## 5. Sources

- Local (`Papers/`): SIMDRAM arXiv 2105.12839v2; MIMDRAM arXiv 2402.19080v2;
  PipeDRAM (Oliveira et al. 2026); PAGE (`3770743.3803970.pdf`); PRADA (Shin
  et al. 2024); PrIM (Gómez-Luna et al. 2022); FCDRAM; SiMRA.
- Web (PDF text read): Ambit MICRO'17 (people.inf.ethz.ch/omutlu/pub/
  ambit-bulk-bitwise-dram_micro17.pdf; arXiv 1610.09603 now serves a
  different article); pLUTo arXiv 2104.07699; Proteus arXiv 2501.17466v2;
  DaPPA arXiv 2310.10168 (v3 differs materially from v1, quotes from v3);
  DAMOV arXiv 2105.03725; AttAcc DOI 10.1145/3620665.3640422; NeuPIMs arXiv
  2403.00579; Newton MICRO'20; IANUS arXiv 2410.15008; PIM-GPT arXiv
  2310.09385; CENT arXiv 2502.07578; PAPI arXiv 2502.15470; RecNMP arXiv
  1912.12953; Accelerometer ASPLOS'20; TensorDIMM arXiv 1908.03072; Boroumand
  et al. ASPLOS'18; GenZ arXiv 2406.01698; LLMCompass arXiv 2312.03134; UPMEM
  ML training arXiv 2207.07886.
- Not read (Unverified): Samsung HBM-PIM ISCA'21, gem5-Aladdin, AMD EPYC 9335
  datasheet (TDP/boost/channels taken from a Supermicro CPU table via search).
- Machine probes: `lscpu`, `/sys/fs/cgroup/*`, `/proc/stat`, `/sys/class/
  powercap`, `/sys/bus/event_source/devices/power`, a `perf_event_open` test
  program and the timing probe of §3.3 (scratch only, not in the repository).

## 6. Independent review (2026-11-24)

Fresh-context review written from a PIM-methodology reviewer's view. Sections
0–5 above are left unchanged. Where this section disagrees with them, this
section says so.

### 6.1 Verdict

**Accept with required changes (§6.4).** The framing ("calibrate the
host-compute parameters; every DRAM byte stays simulated") is the right one.
As written, though, the protocol measures a best-case throughput and composes
it with the simulator as if it were the phase's cost. The verdict also leans
on precedents that are weaker than §1.3 states. The measurement cannot change
the paper's main conclusion: PuD is slower at `k = 1`, and that holds at every
host rate from 0 up to 4× (results §8). So it is worth doing only in the
reduced scope of §6.4. What would change a reviewer's view is the composition
semantics and the break-even analysis, not a fourth significant digit on
`host_accumulate_rate`.

### 6.2 Precedent spot-check (PDF text re-extracted for this review)

| Claim in §1 | Result | Evidence |
| --- | --- | --- |
| SIMDRAM §6: AVX-512 CPU, `sys/time.h`, RAPL, GPU time excludes init/transfer, five runs with warm-up | **Confirmed** (p.11) | "In all our evaluations, the CPU code is optimized to leverage AVX-512 instructions"; "We report the average of five runs for each CPU/GPU data point, each with a warmup phase to avoid cold cache effects." **Omitted by §1.1:** the real Skylake baseline runs on its own "DDR4-2400, 4 channels" (Table 2), so the CPU number is a whole-machine measurement that includes real memory time. That is the opposite of this proposal, where the baseline's memory is simulated. Do not call our baseline "real-machine" in the SAFARI sense. Note also that SIMDRAM reports the *mean*. |
| MIMDRAM §7: same protocol; apps run end to end | **Confirmed** (p.11) | "the CPU code is optimized to leverage AVX-512 instructions"; "execute each application end-to-end in our evaluations". The real CPU has "DDR4-2133, 4 channels" (Table 2). The PuD system's non-offloaded code runs on the *simulated* gem5 core, not measured. |
| PipeDRAM §5: CPU/GPU numbers reused from a prior artifact | **Confirmed** (§5 p.10; App. A.3.2) | "These CPU and GPU measurements are not collected in this work; instead, we obtain them from the publicly available open-source artifact of prior work"; "CPU RAPL and GPU measurements are immutable paper inputs and are not remeasured". "Accepted at MICRO/ISCA-tier" is **Inferred**: the PDF is arXiv 2609.30998v2 and thanks "the anonymous reviewers of MICRO 2026". **Relevant and missed:** PipeDRAM simulates PuD on "DDR5-5200, 1 channel" and compares it with a CPU measured on DDR4-2133, a mixed-generation pairing in the published record. |
| RecNMP: real-system + cycle-level simulation, weighted speedup | **Confirmed, but the framing is overstated** (§IV p.8, §V.C p.10) | "Our experimental setup combines real-system evaluations with cycle-level memory simulations"; "we calculate the total speedup by weighting the speedup of both SLS and non-SLS operators". However, the measured machine is "an 18-core Intel Skylake with DDR4 memory" and "The DRAM simulation used standard DDR4 timing from a Micron datasheet". The measured and simulated memory systems are of the same kind, and the measured operators include their own memory behaviour. This is not an isolated compute cost moved onto a different memory system. |
| Accelerometer: analytical model, micro-benchmarked parameters, ≤ 3.7% error | **Confirmed, but the analogy is overstated** (§4 p.11; abstract) | "micro-benchmarks that measure execution time on the host and the accelerator". However, the parameters are measured *on the system being modeled*, and the model is validated by production A/B tests ("two identical servers ... that differ only in terms of whether they accelerate the kernel"). The proposal has neither: a different machine and no validation. Accelerometer supports "measured parameters in an analytical model". It does not support "parameters from machine X in a model of machine Y". |
| TensorDIMM: hybrid simulation + prototype, simulated time not added to measured | **Confirmed** (§5 p.9) | "hybrid evaluation methodology that utilizes both cycle-level simulation and a proof-of-concept prototype". **Missed lesson:** the emulator was chosen *to match the target bandwidth* ("900 GB/sec vs. 819.2 GB/sec"). They matched the memory system. They did not compose across a mismatch. |
| SiMRA §8: measured primitive costs composed analytically | **Confirmed** (p.11) | "We analytically model the execution time of the arithmetic and logic microbenchmarks using the highest throughput values". |
| PRADA "No" (no hybrid) | **Not refuted, but ambiguous** (§6.3 p.7) | "Vector ADD and GEMV time in application level is measured using PrIM benchmark suite". This most likely means the workloads were taken from PrIM. Whether anything was timed on real UPMEM hardware is not stated. Keep it labeled "unclear", not "No". |
| "No PuD paper sums a measured host time with a simulated PuD time" | **Not refuted** within the papers checked (SIMDRAM §7.3 real-world kernels are normalized ratios against the real CPU; MIMDRAM/PipeDRAM likewise). This is an absence-of-evidence claim over ~25 papers. Phrase it as "we are not aware of", never "no prior work". |

Net effect on §1.3: every accepted hybrid that was checked either measured on
a memory system of the same kind (RecNMP, TensorDIMM) or validated the model
on the target system (Accelerometer). The proposal is a new combination:
compute measured on one machine, memory modeled on another, and no
validation. The in-cache isolation argument has to carry that gap, so it must
be stronger than in §2.1 (see §6.3, items 1–2).

### 6.3 Holes in the logic

1. **"In-cache compute time" is a lower bound, not "the" compute cost.** The
   accumulation and baseline kernels touch each byte once, with
   arithmetic intensity of about 1 add per byte. Their real core-side cost
   includes L3→L2→L1 fills, prefetcher training, a TLB miss and page walk per
   page, and store traffic for the outputs. Repeating one L2-resident block
   removes all of these, and it also makes the prefetcher and TLB perfect. It
   measures the peak FADD and permute rate.
   - The steady-state loop also hides per-invocation cost. A real host phase
     is one call of 65–522 µs: 32-thread wake-up, a barrier, cold L1/L2, and
     frequency ramp (§3.3 already shows a ~0.1 s ramp).
   - **Disagreement with §0.1, §2.1 and §4.2.** The streaming variant is not
     "diagnostic only". The real DDR5 is at least ~2.6× faster than the
     simulated 8 × 19.2 GB/s. A streaming time on the real machine is
     therefore an *upper* bound on core-side cost that includes the hierarchy.
     Under `max` it cannot double count, because it only competes with the
     larger simulated `M`. Only under `sum` must the in-cache number be used.
   - So the honest bracket is `C_lo` (in-cache, at invocation size) and
     `C_hi` (streaming, cold, at invocation size).
2. **`max`/`sum` brackets only the composition of modeled quantities, not the
   truth.**
   - *Above `sum`* (not modeled), the truth can exceed `sum` because of:
     - cache flushes and invalidation of host-written replicas and PuD
       result rows (coherence, which Ambit and SIMDRAM discuss);
     - uncacheable or write-combining mapping of PuD rows, if used. Reads
       would then lose prefetch and MLP, and `M` itself would be wrong;
     - the host's ability to keep 16 instances × 8 channels of RD bursts
       queued. The simulator assumes the frontend always has requests ready;
     - OS and driver costs.
   - *Below `max`*: any cross-phase pipelining, such as round `g+1` PuD
     overlapping round `g` readback, changes the DRAM timeline itself. Neither
     rule bounds it.
   - *`max` is only valid* for pairs whose compute side touches no simulated
     DRAM bytes. That holds for accumulation versus `rd_*_ps`. It does not
     hold for the analytical QKV/projection weight streams, which would
     contend with PuD and RD traffic on the same DDR4 channel.
   - Accumulate-on-arrival also leaves a tail, the compute on the last
     arriving chunk. The lower composition is `max(C, M) + tail`.
   - State all of this in the paper. Do not call the pair "bounds" without
     the qualifier.
3. **Zen 5 + DDR4-2400 biases toward PuD, in a known direction.**
   - A fast host shrinks PuD's host-side overheads (accumulation, softmax).
     It barely helps the baseline, which is memory-bound under `max`.
   - So the pairing helps PuD. That is harmless for the negative headline,
     because a slower host makes PuD worse. It is not harmless for the one
     positive result, the F16 GEMV at 1.10–1.14× (results §1.3), which must
     be shown at the slow end.
   - A 0.25×–4× sweep answers rate uncertainty but not the reviewer's real
     question: at what host rate does any conclusion flip? Report the
     **break-even rates** instead or in addition (§6.4 R8). Then the
     measurement is one marked point on an axis the conclusions do not
     depend on.
   - The claim that 0.25× "covers older/smaller sockets" (§2.1) is
     **Unverified**. No DDR4-era socket was measured.
4. **`C_sys = 8` scaling is consistent but needs stating.** The modeled host
   is 32 Zen 5 cores on 8 DDR4 channels, i.e., 4 cores per channel, which no
   product has. It is internally consistent (H §1/§10: socket rate, all
   slices concurrent). Do not scale `rate_socket` by core count or by the
   real machine's 12 channels.
   - The real risk is shared-L3 and turbo interference from other tenants on
     the same CCDs (4 × 8 cores, 32 MiB each). That makes "quiesced" a
     requirement, not a "repeat when possible" (§4.3).
5. **The FP8 kernel boundary is consistent with the model but moves real
   work out of the measured box.**
   - Excluding vertical↔horizontal conversion is consistent with the [U]
     ideal-transposition assumption.
   - **Disagreement with §2.2's reason.** In a commodity-DRAM PRADA-style
     system with no transposition unit, the CPU is the likely transposer for
     three things: the Score/Context input replicas, the S matrix, and the
     partial sums.
   - Measuring "decode + add" while excluding transposition attaches a
     "measured" label to the cheap part of the host's job. Required:
     disclose it explicitly.
   - Recommended: measure a CPU bit-matrix transpose as a sensitivity only,
     and keep the ideal default. GFNI `vgf2p8affineqb` 8×8 bit transposes are
     available here.
6. **Baseline fairness: §2.7 "a fairer processor-only baseline" is
   overstated.** Under `max`, the measured baseline compute is hidden (§2.6),
   so the baseline is unchanged from today's zero-compute one. A critic would
   demand three things:
   - (i) the best one-byte kernels: INT8 VNNI `vpdpbusd` and FP8→BF16
     `vdpbf16ps`;
   - (ii) evidence that `max` is justified, i.e., that the baseline kernel,
     *streaming on the real machine*, reaches most of that machine's
     measured read bandwidth. If it is memory-bound on DDR5, it is
     memory-bound on the simulated DDR4;
   - (iii) FP32 BLAS only as a kernel-quality reference. FP32 K/V would be
     4× the bytes, which is a different workload, not a stronger baseline.
7. **Measured time × assumed power.** This is defensible only as "modeled
   energy using a measured duration".
   - TDP (210 W, Vendor) is a sustained-package design limit, not a measured
     active power. It must not be presented as the EPYC's power during the
     phase.
   - The paper must not claim measured host energy, host power, or host
     energy efficiency, or that the energy ratio was measured.
   - The measured `C` enters `E_host` only through `T_active`, and `T_active`
     is dominated by transfer phases. So the measurement barely changes
     energy (results §8: the ratio stays ~4× across the power grid).
8. **Low-value items in §4.2.** The `gemv_w` in-cache measurement shows only
   that `C ≪ M` by more than 100×. An ISA-peak bound shows the same without
   any measurement. Drop it, or keep it as one line.

### 6.4 Required changes (reject without them)

- **R1 Invocation-granularity measurement.**
  - Each composed number is one host phase's per-socket work, at the model's
    count for that step (e.g. Score accumulation of one step: 3.9–266 M
    adds, §4.1).
  - Run on 32 pinned physical-core threads. Identify SMT siblings from
    `topology/thread_siblings_list`.
  - Include thread dispatch and barrier time.
  - Lay out fresh per-instance buffers as the model delivers them. The
    repeated-block throughput is reported only as a peak.
- **R2 Two-sided compute bracket.**
  - Measure `C_lo` (operands resident in cache) and `C_hi` (operands cold
    and streaming, working set ≫ 128 MiB L3). Report the huge-page/THP
    setting.
  - Compose `max(C_hi, M)` and `C_lo + M`, plus compute = 0.
  - Apply this to both systems and both rules, under the §6.3.2 validity
    conditions (no simulated DRAM bytes on the compute side; tail included).
- **R3 Quiesced machine.**
  - No composed number may come from a run with other jobs running. Today
    the sweep runs 4 workers.
  - Record `/proc/loadavg` and `/proc/stat` before and after each launch.
    Reject a launch if non-benchmark load exceeds a pre-stated threshold.
  - Disclose that BIOS power, cTDP and turbo settings are neither
    observable nor controlled.
- **R4 Frequency under the real load.**
  - Report effective frequency per thread *during* the 32-thread AVX-512
    run. Use a calibrated dependent-op probe on each thread, interleaved
    with the timed blocks. A single-core probe before the run is not enough.
  - Confirm 512-bit code generation in the disassembly. gcc 13 has no
    `znver5`, and the `znver4` tuning may choose 256-bit vectors; state
    `-mprefer-vector-width`.
  - Set and report FTZ/DAZ.
  - Report a 256-bit versus 512-bit comparison, so that any AVX-512
    frequency effect on Zen 5 is measured rather than assumed (Unverified
    either way).
- **R5 Correctness and anti-dead-code.**
  - Validate every kernel against a numpy reference on the same inputs:
    bit-exact for ordered sums, tolerance for reassociated sums.
  - Consume all outputs, so the compiler cannot remove the work.
  - Use input values drawn from the distributions of the run formats,
    including the E4M3 saturation range. Use no denormal inputs unless the
    model produces them.
- **R6 Baseline kernels and evidence for `max`.**
  - Use INT8 VNNI and FP8→BF16 kernels, each with a naive reference and its
    fraction of port peak.
  - Add a streaming run showing that the kernel reaches ≥ a pre-stated
    fraction (e.g. 80%) of the real machine's measured STREAM-style read
    bandwidth. That run justifies `max` for the baseline.
  - If no VNNI kernel reaches that fraction, `max` cannot be claimed for the
    baseline.
- **R7 Pre-specified statistics and raw data.**
  - Fix the reported statistic before measuring: median of per-launch
    medians over ≥ 30 launches, with a bootstrap 95% CI.
  - Keep every raw sample. Do not discard outliers; summarize them (p95,
    max).
  - Commit the kernel source, build command, flags, raw CSV, machine probe
    output and source hash with the data. That makes each `[M]` value
    traceable to a file.
- **R8 Break-even analysis.**
  - For accumulation, softmax and baseline compute, report the rate at which
    (a) the best `(d,u)` changes, (b) PuD/proc moves by 5%, and (c) any
    PuD-faster point flips. Report each under both rules.
  - Present the measured rate as one marked point on that axis. This is the
    real answer to the mixed-era objection.
- **R9 Wording and disclosure in the paper.** Use this form: "Host compute
  rates are calibrated from in-cache and streaming micro-benchmarks on a
  32-core AMD EPYC 9335 (Zen 5) at [f] GHz all-core. The modeled host is
  this core complex attached to the simulated 8-channel DDR4-2400 memory, a
  hypothetical pairing. All DRAM time and energy are simulated. Host energy
  is modeled as measured duration × assumed power."
  - List the exclusions: transposition (ideal), coherence/flush, PuD-row
    mapping, host request-issue limits, and OS costs.
  - Never write "measured end-to-end", "real-system baseline", or "validated
    host model".
  - Report the PuD-faster GEMV point (F16) at the slow end of the rate axis.

### 6.5 Nice-to-have

- N1: CPU software-transposition sensitivity (GFNI 8×8 bit transpose) for
  inputs, S and partial sums, reported beside the ideal default.
- N2: accumulate-on-arrival and cross-phase-pipelined PuD schedules, as
  modeling sensitivities. These need a user decision (H §6 strict phases),
  and their payoff likely exceeds that of the rate measurement itself.
- N3: if any DDR4-era AVX-512 server (Skylake-SP/Cascade Lake) is
  accessible, measure the same kernels there to anchor the slow end with
  data instead of "0.25×".
- N4: a 64-thread (SMT) run as an upper rate; 1- and 8-thread runs as
  scaling diagnostics only.
- N5: drop the `gemv_w` measurement in favor of an ISA-peak bound (§6.3.8).
- N6: ask the machine owner for `perf_event_paranoid ≤ 1` or `CAP_PERFMON`
  for one session. That would give cycle and cache-miss counters to
  demonstrate "in cache", and `energy-pkg` as a sanity number (not a
  result).
- N7: per-operation energy (pJ/op) as a second host-energy model beside the
  two-state model.

### 6.6 What the results can and cannot support

- **Can:** "host compute is not the bottleneck at any rate ≥ [break-even]";
  "the `k = 1` negative result holds from zero host compute up to the
  calibrated rate and beyond, under both compositions"; "the host rate used
  is within [x]× of a measured modern 32-core socket".
- **Cannot:** measured time or energy for either system; that a real
  Zen 5 + DDR4 PuD host would achieve these times; that host accumulation is
  hidden in a real system (that needs the `max` schedule, which is
  modeled); any PuD-faster claim that holds only at the measured fast-host
  rate.
- **Remaining risks after R1–R9:**
  - The unmodeled system costs in §6.3.2 lie outside both rules and probably
    dominate any error in the compute rate.
  - The measurements come from a shared, uncontrolled machine, so
    reproducibility is limited to "same container class, quiesced".
  - The precedent gap (§6.2 net effect) remains a disclosed novelty, not a
    precedent-backed practice.

## 7. Measurement results (2026-11-24)

Stage 1 only (measurement). Nothing here changes `host_model.py` or any
decision. Sources, flags, raw data and the full tables are in
[`experiments/host_kernels/`](../../../../experiments/host_kernels/README.md)
(`data/tables.md`, `data/summary.csv`, raw `data/samples.csv.xz`,
`data/launches.csv`). Every value below is **Verified (machine)** from those
files unless labeled otherwise; "rate" = model work / measured phase time,
per socket.

### 7.1 Conditions

- **Machine:** AMD EPYC 9335 (Zen 5), 32 physical cores pinned (CPUs 0–31,
  one per core; SMT siblings 32–63 idle), 4 CCDs × 8. Probe:
  `data/machine_probe.txt`. BIOS power, cTDP, turbo and C-state settings,
  DIMM population and memory speed are **neither observable nor controlled**
  from the container.
- **Load (R3):** gate fixed in advance at 0.75 CPU-equivalents of
  non-benchmark use (`/proc/stat` busy minus the benchmark's own CPU time),
  checked over a 2 s pre-window and over each launch. 151 launches between
  09:27 and 09:46 UTC; 150 accepted (30 per unit), 1 rejected (launch 34,
  1.02) and excluded. Over all launches, pre-window ≤ 0.45, accepted
  during-launch ≤ 0.75. The during-launch value is a difference of two
  CPU-time counters and is noisy (−0.89 to +1.02 observed), so it is an
  approximate check; the pre-window value is exact to jiffy resolution. The other agent's simulation sweep was not running
  during this window. `/proc/loadavg` (logged) is dominated by the
  benchmark itself (1.4–21.5).
- **Frequency (R4):** a per-thread dependent-`add` probe after every
  dispatch, calibrated at 4.41 GHz on one idle core (machine max 4.42 GHz;
  the FP32-add probe then gives exactly 32.0 lanes/cycle). 32-thread median
  over threads and repetitions: in-cache (`lo`) phases 3.44–4.38 GHz, cold
  (`hi`) 4.12–4.41 GHz, register-heavy peaks 3.13–4.07 GHz (VNNI lowest).
  The all-core frequency therefore depends on the kernel and is ≈ 3.4–3.9 GHz
  for the dense AVX-512 phases. The probe runs right after the timed
  interval, not inside it (Inferred to reflect the kernel's frequency because
  it follows within ~10 µs).
- **Build:** gcc 13.3.0 `-O3 -march=znver4 -mtune=znver4`, `-DVW=512
  -mprefer-vector-width=512` (and a 256-bit build `-DVW=256
  -mprefer-vector-width=256`), explicit intrinsics; zmm (resp. ymm) code in
  every kernel confirmed in `data/disasm_summary.txt`; source SHA-256 in
  `data/build_info.txt`. FTZ/DAZ set (MXCSR 0x9fc0). THP `madvise`, not
  requested: 4 KiB pages.
- **Correctness (R5):** every kernel and format at both widths matches the
  NumPy reference built from `tools/pud_du_generator/replay.py`
  (`data/check_hk512.txt`, `check_hk256.txt`): INT8 folds and dot products
  bit-exact; FP8 folds within FP32 reassociation tolerance (E4M3 also
  bit-equal to the W §8 ascending order); softmax codes 100% equal to
  `encode_run_format(host_softmax(x))`; transposition bit-exact.
- **Statistic (R7):** median of per-launch medians over 30 launches, bootstrap
  95% CI over launches; all samples kept.

### 7.2 Measured rates vs. today's assumed values

Phase = one decode step's work for one socket (128 instances), 32 threads,
512-bit, dispatch + barrier included. Best `k = 1` point `(1,4)`; ranges over
the three shapes.

| Model parameter (today) | Format | `C_lo` rate (in cache) | `C_hi` rate (cold, this DRAM) | L2-block peak |
| --- | --- | --- | --- | --- |
| `host_accumulate_rate` = 1024 adds/ns `[A]` — Score | E4M3 / E5M2 | 634–750 | 141–148 | 749 / 828 |
| | INT8 | 1,264–2,045 | 141–149 | 2,337 |
| — Context | E4M3 / E5M2 | 650–796 | 151–168 | 852 / 860 |
| | INT8 | 1,456–2,457 | 157–168 | 3,344 |
| `host_elementwise_rate` = 0 (softmax off) | all | 17–83 elements/ns (15.4–25.9 µs per phase) | 13–22 elements/ns (20–95 µs) | 138–165 |
| `baseline_compute` = none (0) — Score `q·K` | INT8 (VNNI) | 1,431–6,509 MACs/ns (23–41 µs) | 142–772 (memory-bound) | 9,671 |
| | E4M3 / E5M2 (BF16) | 789–3,876 (42–70 µs) | 141–778 | 3,485 / 3,368 |
| — Context `S·V` | INT8 (VNNI) | 1,499–7,767 (22–35 µs) | 152–1,170 | 12,373 |
| | E4M3 / E5M2 (BF16) | 753–3,675 (43–74 µs) | 148–1,135 | 3,156 / 3,351 |
| transposition (ideal, 0 s) | V→H | 499–897 B/ns (gpt3, 70b) | 47–48 B/ns | 1,595 B/ns |

Example (llama3.1-8b, `(1,4)`, E4M3): today's model charges 130 + 131 µs of
Score + Context accumulation; measured `C_lo` = 182 + 172 µs (0.73× / 0.78×
the assumed rate), `C_hi` = 905 + 805 µs. INT8: `C_lo` = 73 + 63 µs. The
smaller `(4,8)`/`(8,4)` phases reach lower rates (189–733 FP8, 207–1,813
INT8) because the fixed dispatch cost (below) is a larger share. Full table
per kernel × format × shape × `(d,u)`: `data/tables.md`.

### 7.3 Further results

- **Dispatch + barrier** of one phase (empty kernel, 32 threads): 15.0 µs
  with sleeping workers (futex wake), 2.1 µs with spinning workers. This is
  most of the softmax phase (15–26 µs) and 26–75% of `C_lo` of the
  `(4,8)`/`(8,4)` accumulation phases. The model has no per-phase constant; a rate
  alone cannot represent it.
- **Fused `host_softmax` phase** (accumulate + softmax in one dispatch),
  `C_lo`: E4M3 54 / 189 / 370 µs (gpt3 / 8b / 70b), INT8 28 / 79 / 144 µs —
  about the sum of the two kernels minus one dispatch.
- **Instruction peaks** (32 threads, register-only, measured): `vpdpbusd`
  14,620 MACs/ns (1.88 zmm/cycle/core at 3.79 GHz), `vdpbf16ps` 7,427
  MACs/ns (1.83/cycle), `vaddps` 3,751 adds/ns (1.80/cycle), `vpaddd` 5,869
  lanes/ns (2.83/cycle). Fractions (L2-block peak / instruction peak): INT8
  Score 66%, INT8 Context 85% of `vpdpbusd`; FP8 Score/Context 42–47% of
  `vdpbf16ps` (bound by the in-kernel FP8→BF16 decode); FP8 accumulation
  20–23% of `vaddps` (decode-bound), INT8 accumulation 40–57% of `vpaddd`.
  Naive scalar loops are 31–92× slower than the optimized `C_lo`.
- **Streaming (R6):** measured read bandwidth of this machine **165.3 GB/s**
  (32 threads, 2 GiB, AVX-512 loads; 16 threads already saturate it). With
  1 GiB of cold K or V (4,096 instances, outputs consumed in an L2 window)
  the baseline kernels reach 162–166 GB/s (Score, 98–101%) and 149–150 GB/s
  (Context, 90–91%) — above the pre-stated 80%, so the baseline dot products
  are memory-bound on this machine. At phase size with cold, rotating
  outputs, Score reaches 96–142 GB/s: the write-allocate traffic of the
  FP32 score output then competes for bandwidth.
- **Thread scaling** (llama3.1-8b, E4M3 accumulation, `lo`): 30 / 226 / 731
  adds/ns at 1 / 8 / 32 threads (frequency 4.41 / 4.21 / 3.68 GHz); 32
  threads give 24× one thread. 64 threads (SMT, N4) are slower in-cache
  (663) except for L2-block peaks (860).
- **256- vs 512-bit (R4):** the 256-bit build is 0.4–0.9× the 512-bit rate
  in cache and equal (0.98–1.01×) cold; it runs up to 0.4 GHz higher. No
  AVX-512 penalty outweighs the width on this core.
- **Weight GEMVs (N5, bound only, Inferred arithmetic):** compute at the
  measured instruction peak vs. the model's memory term
  `bytes/(C_sys·eta·BW)`: `C/M = B·130.6/peak` = 0.14 (INT8, `B = 16`) and
  0.28 (BF16 peak, `B = 16`); 0.04 / 0.07 for `B = 4`. With the measured FP8
  decode efficiency (~45% of the BF16 peak) `C/M` ≈ 0.6 for `B = 16`. §2.2's
  and §6.3.8's "≥ 100×" do not hold for `B = 16`; the GEMVs stay
  memory-bound, but not by orders of magnitude.

### 7.4 Requirements status

| Req. | Status |
| --- | --- |
| R1 | Met: phase size per socket, 32 pinned physical cores, dispatch + barrier inside the interval, distinct per-instance buffers; peaks reported separately. Limitation: for phase inputs > 96 MiB (llama3.1-8b/70b at `d = 1`), `C_lo` cycles each thread's instances through a private 3 MiB window (marked `*` in the tables), because the full phase does not fit in cache. |
| R2 | Met: `C_lo` and `C_hi` (≥ 1 GiB rotating pool, ≥ 8× L3) for every phase; THP reported. |
| R3 | Met: pre-stated gate, every launch logged, one rejection excluded; BIOS settings disclosed as not observable. |
| R4 | Met: per-thread frequency of every repetition, disassembly, flags, FTZ/DAZ, 256 vs 512. The probe follows the timed interval rather than running inside it. |
| R5 | Met (see §7.1). |
| R6 | Met: VNNI and FP8→BF16 kernels with naive references and fractions of a *measured* instruction peak (not a datasheet port count); streaming ≥ 80% of measured read bandwidth. |
| R7 | Met: 30 accepted launches per unit, median of per-launch medians with bootstrap CI, raw samples, sources, flags, probe and hashes committed. |

Deviations from §4 (Proposal): 50 timed repetitions per launch (§4.3 said
≥ 100; R7 sets no count; 1- and 8-thread units use 15 / 30); the §4.3
acceptance test "time per element flat within ±5% across block sizes" was
not run (no size sweep); N1 measures vertical→horizontal only (the H→V
direction for replica writes is not measured); FP8 folds are reassociated
SIMD sums, not the W §8 ascending order (bit-equal for E4M3 on these inputs,
rounding-level differences for E5M2).

### 7.5 Surprises and caveats

1. **This machine's DRAM is not much faster than the simulated memory.**
   Measured read bandwidth is 165 GB/s, vs. 153.6 GB/s simulated peak
   (8 × 19.2) and 130.6 GB/s at `eta_mem = 0.85`. §6.3.1's premise "the real
   DDR5 is at least ~2.6× faster" is false here (the DIMM population is not
   visible). Every `C_hi` of a byte-per-operation kernel is therefore this
   machine's own memory time (e.g. the 128 MiB llama3.1-8b Score read-back:
   `C_hi` 905 µs vs. the simulated read-back of the same bytes), so `C_hi + M`
   would double-count and `max(C_hi, M)` ≈ `M`. `C_hi` is an upper bound on
   core-side cost only in that sense.
2. **Dispatch cost (15 µs per phase with sleeping workers)** is comparable to
   the softmax and small accumulation phases; it is outside today's
   rate-only model.
3. **FP8 accumulation is decode-bound** at 0.6–0.8× the assumed 1,024 adds/ns
   (in cache); INT8 is 1.2–2.4× faster than assumed. The format-keyed
   parameter of §4.4 matters (factor ~3 between FP8 and INT8).
4. **L0 E5M2 Context partial sums contain 0.7% inf/NaN codes** (from the
   repository's own PuD arithmetic tables), so almost every E5M2 Context fold
   of a 2,048-chunk row is NaN. It does not change timing (E5M2 = E4M3
   times), but it is a functional property of L0 E5M2 worth knowing.
5. The `lo` transposition of the 128 MiB llama3.1-8b read-back is not cache
   resident (its 3 MiB input + 3 MiB output windows exceed the CCD's L3) and
   should not be used as `C_lo` (137 B/ns); the gpt3 and 70b values and the
   L2-block peak bound it. `vpaddd` at 8 threads (652 lanes/ns, below 8× the
   1-thread value) is unexplained; it is a diagnostic only.
6. Unverified: why `C_lo` rates fall short of the L2-block peak for the
   largest phases beyond L3 bandwidth (no counters); the all-core frequency
   under other tenants' load (not measured by design).
