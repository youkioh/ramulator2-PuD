# Energy, power, and end-to-end methodology in prior PuD simulators

This investigation records how the public processing-using-DRAM (PuD)
simulators and papers from the SAFARI group model energy, power, and
end-to-end host+PuD performance. It was written to inform a future energy
model for this simulator. It does **not** select an energy model, constants,
or a host-evaluation method; those remain project decisions (see section 8).

Labels:

- **Verified (code)**: read directly in the cited source file and line.
- **Verified (paper)**: stated in the cited paper section.
- **Inferred**: follows from verified facts plus arithmetic or reading
  across files. The reasoning is given.
- **Unknown**: not determinable from the public code or paper.

## 0. Sources inspected

All repositories were shallow-cloned on 2026-11-20 and read without running
their build scripts. Citations use `repo@short-commit:path:line`.

| Artifact | Repo @ commit (date) | Paper text used |
|---|---|---|
| PipeDRAM (MICRO'26) | `CMU-SAFARI/PipeDRAM@3844b6b` (2026-10-30), MIT | arXiv:2609.30998 |
| Proteus (ICS'25) | `CMU-SAFARI/Proteus@30abc72` (2026-04-01). No LICENSE file; README badge says MIT | arXiv:2501.17466v2 |
| MIMDRAM (HPCA'24) | `CMU-SAFARI/MIMDRAM@23495f1` (2025-09-12), MIT (gem5 fork + LLVM pass) | arXiv:2402.19080 |
| SIMDRAM (ASPLOS'21) | no standalone public repo. Its gem5 model lives in the MIMDRAM repo (PipeDRAM paper, footnote 5) | arXiv:2105.12839 (full version) |
| Ambit (MICRO'17) | no public code | arXiv:1905.09822 (book chapter) |
| pLUTo (MICRO'22) | `CMU-SAFARI/pLUTo@74c2e3a` (2023-01-12), MIT | arXiv:2104.07699 |
| DaPPA (ICCD'26) | `CMU-SAFARI/DaPPA@044d322` (2026-10-26), MIT | README only |
| PiDRAM (TACO'22) | `CMU-SAFARI/PiDRAM@9a48d2a`, FPGA prototype (Rocket + DDR3) | not used: no energy model in repo |
| FCDRAM (HPCA'24) / SiMRA-DRAM (DSN'24) | `CMU-SAFARI/FCDRAM@e23e62b`, `CMU-SAFARI/SiMRA-DRAM@a51abfa`, characterization on real chips | arXiv:2402.18736, arXiv:2405.06081 |
| Ayna HBM power model (MICRO'26) | `CMU-SAFARI/HBM-Power@61aada9`, BSD-3. Also upstream `CMU-SAFARI/ramulator2@7bead6c` `src/ramulator/power/` | arXiv:2610.14244 (grep only) |

GitHub searches for other public PuD simulators ("processing-using-dram",
"in-dram computing simulator", "bulk bitwise dram simulator") turned up no
other relevant public PuD energy model. Non-SAFARI PuD works (DRISA, ELP2IM,
etc.) have no public code that I found. **Unknown** whether private
simulators exist.

## 1. PipeDRAM (primary target)

### 1.1 What the simulator is

- **Verified (code).** `pud_simulator/` is described as an *"Analytical
  performance and energy simulator"* (`PipeDRAM@3844b6b:pud_simulator/README.md:3`).
  The top-level README also calls it *"an analytical simulator that executes each
  PUD primitive (AAP/AP) of a uProgram individually"* (`README.md`, "Contents").
- **Verified (code).** It walks a primitive list and adds a constant latency
  and energy per primitive (`pud_simulator/simulator.py:120-144`). It has no
  clock, no command queue, no bank/rank state machine, and no DRAM timing
  constraint other than the fixed `t_AAP`/`t_AP` constants.
  PipeDRAM pipelining is modeled in closed form from a DDG
  (`pipedram_simulator.py:150-165`: `II = max_dep + carry transfer`, fill +
  per-batch time).
- **Verified (paper), mismatch with the code.** §5 says *"We implement
  PipeDRAM using an in-house cycle-level simulator ... rigorously validated
  against the gem5 implementations of SIMDRAM and MIMDRAM"*. Table 2 lists
  *"Main Memory: DDR5-5200"*. The public code uses DDR4-2400 constants
  (`config.py:14-15`, `bbop_manager.h:53-61`) and no cycle loop. Footnote 5
  says they built *"a cycle-level, per-PUD primitive simulator that reuses the
  identical DRAM timing and energy parameters as SIMDRAM/MIMDRAM/Proteus, so
  the only difference from prior work is the execution model"*.
  **Inferred:** "cycle-level" in the paper means a primitive-granularity
  schedule, not a DRAM-command-level cycle simulation.

### 1.2 Energy constants and formulas

| Item | Value | Where | Stated provenance |
|---|---|---|---|
| `e_AAP` | 0.871 nJ per full-row (8 KB) AAP | `presets.py:37`, `bbop_manager.h:38` (`AAP_ENERGY`) | none in PipeDRAM. Traced to pLUTo below |
| `e_AP` | 0.871 nJ (same as AAP) | `presets.py:38` | none |
| `simdram_config()` defaults | `e_AAP=2.21`, `e_AP=1.52` nJ, comment *"+22% for TRA"* | `config.py:43-45` | comment says "Table 2 of ASPLOS'21". **Verified (paper):** SIMDRAM Table 2 has no energy values. Not used by the paper presets |
| `e_LISA` | 57.6 nJ per full-row LISA hop = DDR3 90 nJ × (1.2/1.5)² | `config.py:51-57`, `presets.py:50` | LISA HPCA'16, scaled by V² |
| `e_LISA_mat` | `e_LISA / num_mats_per_subarray` (= 57.6/128) | `config.py:150-157` | assumed linear scaling with activated fraction |
| microbenchmark transposition | 8.44 pJ/bit | `presets.py:39`, used in `simulator.py:204-224` | none |
| application transposition, per 64 B cache line (CL) | ACT+PRE 10.74 nJ, RD column 4.50, WR column 3.99, I/O 5.79 nJ (8 x8 devices) | `bbop_manager.h:71-86` | *"Micron 4Gb x8, from ramulator-pim memspec ... DRAMPower formulas"*. IDD values are listed in the comments |
| L3 energy for transposition | hit 0.945 nJ/CL, miss 1.904 nJ/CL | `bbop_manager.h:88-90` | *"CACTI, 22nm, 16 MB, 16-way"* |
| host flush | 80 ns per CL (latency only, no energy) | `bbop_manager.h:91-93` | *"Conservative estimate"* |

Formulas (all **Verified (code)**):

- SIMDRAM pass energy = Σ over primitives of (`e_AAP` or `e_AP`).
  Compute energy = passes × subarrays × banks × pass energy
  (`simulator.py:116-151`).
- PipeDRAM pass energy = Σ `e_prim × (1/num_mats_per_subarray)`, i.e. 1/128 of a
  row per primitive (`pipedram_simulator.py:166-171`). Carry transfers add
  `(n−1) × avg_mat_energy` for direct mode, or `(n−1) × (2·e_LISA_mat +
  avg_mat_energy)` for hierarchical mode (`pipedram_simulator.py:173-184`).
  Pipelining changes latency only: *"PipeDRAM-Seq and PipeDRAM-Pipe have
  identical energy"* (paper §6.2; `bbop_manager.c:1088`).
- Proteus pass energy = Σ full-row `e_prim` + `(n−1) × e_LISA`
  (`proteus_simulator.py:132-141`).
- Energy efficiency = `num_elements / total_energy_nj`, reported as
  "GOPS/W" (`simulator.py:168-169`, `pipedram_simulator.py:217-218`).
- Application level: per-bbop energy = table[bit-precision] × ⌈size/SIMD
  width⌉ (`bbop_manager.c:996-1000`). The tables are generated from the
  Python simulators (`tools/generate_tables.py`). Check: entry 32 of
  `energy_simdram_adder` = 223.847 = 257 primitives × 0.871
  (`bbop_manager.c:77-82`), so each primitive costs exactly 0.871 nJ.
- Transposition, worst case, per CL = N_bits × (L3 miss + DRAM RD + L3 miss +
  DRAM WR) (`bbop_manager.c:2557-2567`). The common case uses an LLC-hit fraction
  = min(1, 16 MB / input bytes) (`bbop_manager.c:2568-2600`). The total is
  multiplied by `overflow_factor` = ⌈data/rank capacity⌉ (`bbop_manager.c:2580-2590`).
  The summary rows add transposition energy to SIMDRAM/MIMDRAM/Proteus but
  not to PipeDRAM (`bbop_manager.c:2660-2700`; `pipedram_simulator.py:207-213`).

**Multi-row (TRA) energy.** **Verified (paper)**, §5: *"each additional
simultaneous row activation increases energy consumption by 22%"*.
**Verified (code):** no 22% factor appears anywhere in the PipeDRAM, Proteus, or
DaPPA public code paths used for the paper results. AP and AAP both cost
0.871 nJ, and Proteus multiplies primitive counts by `AAP_ENERGY` everywhere
(`Proteus@30abc72:util/bbop_manager.c:266-300, 516-536`).
**Inferred:** the 22% is either already inside the unexplained 0.871 for AP
(pLUTo's AP is 0.664 nJ. 0.664 × 1.22 = 0.81, which does not match), or it
is not applied. **Unknown** which.

**Reductions are free.** **Verified (code):** `bbop_op_red()`
(`bbop_manager.c:1879-1940`) computes the value on the CPU (unless
`BBOP_SKIP_COMPUTE`) and records only footprint and dependency information. It
never adds latency or energy to any system's statistics. The MIMDRAM-overlap
analysis treats reductions only as a barrier that uses all 128 mats
(`bbop_manager.c:2256-2311`). GEMM/2mm use `bbop_op_red` for every dot
product (`workloads/2mm/2mm.c:201-220`). So in the published artifact the
vector-reduction cost of GEMM-like kernels is zero for every PuD system.
**Unknown** whether the paper figures were produced with this same code.
The repository's validation claims they match within 1e-9
(`docs/REPRODUCIBILITY.md`).

### 1.3 What is not modeled

All **Verified (code)** by absence in `pud_simulator/` and `bbop_manager.*`:

- No background, standby, or idle power. No refresh energy. No
  command/address bus energy for issuing PuD commands. No control-unit or
  peripheral energy (the control unit and MABM appear only in area analysis:
  paper §6.5 "Area Analysis", `area/`).
- No time dimension in energy: total energy is a sum. Peak power and average
  power are not computed.
- No power constraint (tFAW/tRRD/charge pump) on concurrently active
  subarrays or mats. 32 subarrays × 16 banks are assumed to run fully in
  parallel (`bbop_manager.h:35-36`, `lookup_latency` divides by both,
  `bbop_manager.c:990-994`). **Verified (paper)**, §7: PipeDRAM criticizes
  Proteus because it *"requires simultaneously operating multiple subarrays in a
  bank (constrained by the DRAM power-delivery limits, e.g., tFAW)"*, but does
  not model that constraint itself.
- The 0.028 ns SALP ACT penalty is mentioned in the paper (§5) but appears only
  through the chosen `t_AAP` constant. **Unknown** how it is applied.

### 1.4 Host side and end-to-end

- **CPU/GPU baselines: real-machine measurements copied from the Proteus
  artifact.** **Verified (paper)**, §5: *"These CPU and GPU measurements are not
  collected in this work; instead, we obtain them from the publicly available
  open-source artifact of prior work [339 = Proteus]."*
  **Verified (code):** `reference/results/cpu_gpu_results.csv` is identical in
  content to `Proteus@30abc72:results/cpu_gpu_results.csv`, first rows
  checked. `docs/REPRODUCIBILITY.md:19-21` calls these
  *"CPU (RAPL) and GPU measurements"*.
- CPU energy uses RAPL package domain 0 only:
  `/sys/class/powercap/intel-rapl:0/energy_uj`, polled every 10 s
  (`workloads/util/timer.h:50-95`). No DRAM RAPL domain.
- Several CPU baselines were **extrapolated**, not measured at paper scale:
  `reference/results/baseline/summary.csv` has a `method` column with
  "extrapolated" for 2mm/3mm/covariance. `workloads/2mm/extrapolate.sh` regresses
  from N = 4000/8000/12000 to N = 32000.
- GPU energy measured at EXTRALARGE size and multiplied by 512 for O(n³)
  kernels (`plotting/plot_energy_efficiency.py:91-116`).
- **The PuD side has no host model.** Each PuD system's application time and
  energy is Σ bbop costs (+ transposition for vertical-layout systems). There is
  no CPU time or energy for non-offloaded code, loop control, bbop issue, or
  scalar reduction (`bbop_manager.c` summary rows. The application main
  only times the kernel when `RUN_BASELINE` is set, `2mm.c:275-296`).
  Table 2 lists *"one out-of-order core @ 4 GHz (only for instruction
  offloading)"*. **Inferred:** the host contributes neither time nor energy in
  the public artifact.
- Transposition (H↔V) cost model: per-CL row activations (N × tRC per bank,
  N × tBURST bus), CLFLUSH latency, L3 energy, DRAMPower-derived DRAM energy.
  Operands are counted at the kernel boundary via `bbop_register_input/output`
  (`bbop_manager.c:2501-2650`, `bbop_manager.h:205-233`).

### 1.5 Metrics and stated justification

- Fig. 10: execution time and energy normalized to SIMDRAM-ideal. Fig. 11:
  CPU-normalized perf/W = `CPU_energy / System_energy`
  (`plot_energy_efficiency.py:3-6, 166`). **Inferred:** for a fixed workload,
  perf/W = (1/T)/(E/T) = 1/E, so this is purely an energy ratio.
- **Justification (Verified, paper):** footnote 5 (identical parameters to
  prior work keep comparisons *"apples-to-apples"*), and footnote 6: perf/W is
  used because *"it simultaneously captures the impact of data movement on an
  application's performance and energy [MIMDRAM]"*. §2 motivates
  activation-count energy with *"DRAM row activations dominate both latency and
  energy consumption"*. **No validation of the energy model is claimed.** The
  validation claim in §5 concerns performance against gem5 SIMDRAM/MIMDRAM.

## 2. Proteus (ICS'25)

- **Verified (code).** The README calls the model *"an automated analytical
  model (see util/bbop_manager.*)"* driven by results from the gem5 SIMDRAM/MIMDRAM
  simulator. Energy = primitive-count closed forms × `AAP_ENERGY` = 0.871 nJ ×
  ⌈size/65536⌉ (`Proteus@30abc72:util/bbop_manager.h:37-38`,
  `bbop_manager.c:266-300, 516-536`). Some adder/multiplier counts are fitted
  polynomials (e.g. `8.1075*bit_precision`, `bbop_manager.c:290`).
- **Verified (paper)**, §6: *"in-house cycle-level simulator ... (i) is
  cycle-level accurate with regard to DRAM commands and (ii) accounts for the
  data movement cost of cache line eviction on a per-cycle basis"*. Same CACTI
  7.0 + 22% statement. The public code is the analytical bbop model only.
  **Unknown:** the cycle-level simulator is not in the repo.
- **Power constraint.** **Verified (code):** a `daftpum_tfaw_enabled` variant
  removes subarray parallelism when bit precision ≥ 4
  (`bbop_manager.c:167-185, 1285`). **Verified (paper)**, footnote 9: the main
  results assume *"The column/address (C/A) bus allows the simultaneously
  activation of up to 84 DRAM subarrays (tRAS/tCK = 32 ns/0.38 ns = 84)"*. This
  is a command-bandwidth bound, not a power bound.
- Host baselines, **Verified (paper)** §6: real Intel Comet Lake (RAPL), real A100
  (nvml). GPU time *"excludes data initialization/transfer time"*.
- §5.2.4: the "Pareto analysis" that populates Proteus' cost-model LUTs is
  itself *"an analytical cost model"* whose outputs are GOPs/s and
  throughput/Watt.

## 3. MIMDRAM (HPCA'24) and the SIMDRAM gem5 model

- **Verified (paper)**, MIMDRAM §7: gem5 implementation; *"We use CACTI [260] to
  evaluate MIMDRAM and SIMDRAM energy consumption, where we take into account
  that each additional simultaneous row activation increases energy consumption
  by 22% [Ambit, SIMDRAM]"*. CPU energy via RAPL, GPU via nvml, GPU time excludes
  transfer. Metrics: CPU-normalized perf/W (§8.1, Fig. 9b), plus system
  throughput / fairness for multiprogrammed mixes (§8.2).
- **Verified (code): gem5 DRAMPower does not capture PuD energy correctly.**
  In `MIMDRAM@23495f1:gem5/src/mem/dram_ctrl.cc`:
  - `apBank()` (lines 1069-1073) calls `activateBank()`, which logs **one**
    ordinary `MemCommand::ACT` to DRAMPower (line 946), and then a PRE. A TRA
    is therefore costed as a single-row ACT.
  - `aapBank()` (lines 1076-1139) updates bank timing and calls
    `prechargeBank()`. It **never** calls `powerlib.doCommand(ACT)`. Only the
    PRE reaches DRAMPower (line 1050).
  - Row ops are expanded into fixed AAP/AP sequences (lines 1161-1214). The
    full-row, single-bank model has no mat granularity (PipeDRAM footnote 5
    confirms this: *"executes a vertical-layout bit-serial µProgram at full-row
    granularity"*).
  - gem5's DRAMPower stats (act/pre/read/write/refresh/actBack/preBack
    energy, `averagePower`, `dram_ctrl.hh:291-308`) exist and include
    background and refresh. **Inferred:** because AAP ACTs are missing, these
    stats were not the source of the published PuD energy. The paper says
    CACTI was used.
- Microworkloads (`microworkloads/*-plus.c`) and the LLVM pass contain no energy
  code (grep).
- **Unknown:** whether MIMDRAM's reported PuD energy includes the host core's
  energy during the gem5 run, background DRAM energy, or transposition energy.
  The paper does not say. Since gem5 runs the application end-to-end on one
  core (§7, *"execute each application end-to-end"*), MIMDRAM's *timing* does
  include host execution. The *energy* methodology covers only CACTI-based
  PuD energy.

## 4. SIMDRAM (ASPLOS'21) and Ambit (MICRO'17), origin of the conventions

- **Verified (paper)**, SIMDRAM §7.2: *"We use CACTI [102] to evaluate SIMDRAM's
  energy consumption. Prior work [131] shows that each additional simultaneous
  row activation increases energy consumption by 22%."* Metric: throughput per
  Watt, normalized to CPU. §6: CPU via `sys/time.h` + RAPL, GPU via cudaEvents +
  nvml, GPU kernel time excluding transfer, average of five runs.
- SIMDRAM §7.7: transposition overhead is evaluated for **latency** only,
  worst-case, with transposition of later subarrays overlapped with compute.
  The §7.3 application results *"already include the data transposition
  overhead"* (latency).
- SIMDRAM §7.5 (vs. DualityCache) quotes *"energy per bit to perform computation
  in DRAM (13.3 nJ/bit [Micron DDR3 power note, ...])"*. **Unknown** derivation.
- **Verified (paper)**, Ambit chapter §7: *"We estimate energy for DDR3-1333
  using the Rambus power model ... Our energy numbers include only the DRAM and
  channel energy, and not the energy consumed by the processor ... the
  activation energy increases by 22% for each additional wordline raised."*
  Table 4: Ambit energy per KB is 1.6 (not), 3.2 (and/or), 4.0 (nand/nor), and
  5.5 (xor/xnor) nJ/KB, against 93.7 to 137.9 nJ/KB for DDR3 copy through the
  controller.
- **Inferred:** the "+22% per extra row" factor used by every later SAFARI PuD
  paper comes from one DDR3-1333 Rambus-model analysis (Ambit, 2017). No later
  paper re-derives it for DDR4/DDR5/HBM.

## 5. pLUTo (MICRO'22): origin of 0.871 nJ

- **Verified (code)** `pLUTo@74c2e3a:pluto_sim/memory_models.py:161-173` (DDR4,
  8 KB row): ACT 0.207, PRE 0.458, AP 0.664, **AAP 0.871**, READ 7.26, WRITE 7.54,
  NOT/SHIFT 1.74, AND/OR 3.48, XOR 5.68 nJ. The HMC model uses identical
  energies (lines 199-211).
- **Inferred (arithmetic):** AAP = 2·ACT + PRE = 0.872. AP = ACT + PRE = 0.665.
  NOT = 2·AAP = 1.74. AND = 4·AAP = 3.48. **These are plain sums with no
  multi-row (TRA) surcharge.** This is the most likely origin of the
  `AAP_ENERGY 0.871` used in Proteus and PipeDRAM. The value 0.871 appears in
  no SAFARI PuD repository other than these three.
- **Verified (paper)**, pLUTo §7 "Energy and Area": *"We evaluate the energy
  consumption ... using CACTI 7 DDR4 and HMC models. These models supply the
  energy consumption of each memory command ... we extrapolate pLUTo's energy
  consumption"*. The artifact appendix calls it *"a custom Python-based
  analytical timing and energy model"*.
- Energy composition (`pluto_sim.py:128-154`): Σ per-instruction (command
  energy × rows). **Host reductions** are costed as time = bytes / cpu_clock / 4
  and energy = time × `cpu_tdp`, where `cpu_tdp = 105/12` W per core
  (`memory_models.py:158`, `pluto_sim.py:111-112, 146-148`). This is the only
  prior PuD artifact that charges any host energy.
- **Power constraint modeled as a timing throttle.** `activation_limit = 4` per
  `tXAW = 13.328 ns` (`pluto_sim.py:18-19, 54-95`). §8.7 sweeps tFAW over 0%,
  50%, and 100% of nominal: ~10% and ~20% slowdown. Default results use
  *"unthrottled rate of row activations (tFAW = 0s)"* (Table 3).
  pLUTo §5 justifies relaxing it by citing vendor tFAW mitigation.
- Circuit validation uses LTSpice (`spice/`). The SPICE results are used for
  functional and timing feasibility, not energy. **Unknown:** whether any
  energy was taken from SPICE.
- Baselines: real Xeon Gold 5118 and RTX 3080 Ti, HLS FPGA, simulated HMC PnM
  (`baselines/*.csv`).

## 6. Other SAFARI artifacts

- **DaPPA**, **Verified (code):** the SIMDRAM backend emits a harness for the
  Proteus `bbop_manager` cost model, *"extended with bbop_register_input() and
  bbop_register_output() to account for the horizontal-to-vertical data
  transposition"*. `run.sh` reports **latency only** (SIMDRAM_64 ms)
  (`DaPPA@044d322:integrations/simdram/README.md`). Relevant to GEMM: its
  `GROUP` lowering picks output-stationary (outputs across lanes, G sequential
  MACs) or reduction-in-lane, *"whichever is cheaper"*.
- **PiDRAM**: real FPGA end-to-end system (RowClone/D-RaNGe on DDR3). The repo
  contains no energy model (README grep).
- **SiMRA-DRAM (DSN'24)**, **Verified (paper)** §4, Obs. 5: power was
  *measured* on one real DDR4 module for 2- to 32-row simultaneous activation
  against RD/WR/ACT+PRE/REF. *"The power consumption of simultaneously activating
  32 rows is 21.19% smaller than ... REF"*. Fig. 5 values range from about 40 to
  60 mW. The method is in an extended version. No power data is in the repo
  (searched). FCDRAM (HPCA'24) reports no power or energy measurements (grep).
- **Ayna / HBM-Power (MICRO'26)**, **Verified (code):** a DRAMPower-derived,
  trace/command-driven HBM2/HBM3/HBM4 power model built from 36 real HBM2 chips.
  It is integrated in upstream Ramulator 2.1 as a controller plugin
  (`ramulator2@7bead6c:src/ramulator/power/ayna.cpp:1-50`, BSD-3). It reports
  energy per channel and pseudo-channel and average power. It *"models all-bank
  refresh only"* (upstream `README.md` §4.6). It has no PuD/multi-row
  commands. **Verified:** this repository (`ramulator2-PuD/src`) contains no
  energy, DRAMPower, or IDD code today (grep).

## 7. Assessment

### 7.1 Is the standard practice purely analytical?

Yes, for energy, in every public artifact inspected. **Verified (code)** for
PipeDRAM, Proteus, pLUTo, and DaPPA. **Verified (code + paper)** for MIMDRAM:
event-driven DRAMPower exists in its gem5, but it misses AAP activations, and
the paper says CACTI. The common recipe is:

1. Per-command energy constants from CACTI (DDR4 8 KB row: ACT 0.207, PRE
   0.458 nJ, so AAP 0.871 nJ). Some cost transfers are V²-scaled from older
   LISA/RowClone numbers.
2. +22% per additional simultaneously raised row, cited from Ambit's DDR3
   Rambus-model analysis. It is cited in every paper but not visibly applied in
   the PipeDRAM or Proteus code.
3. Fine-grained activation scales energy linearly with the activated fraction
   of the row (MIMDRAM, PipeDRAM: ×1/128 per mat).
4. Total energy = Σ(command count × constant) × number of SIMD batches ×
   participating subarrays and banks. No time-dependent term.
5. Host↔PuD data movement is charged only as transposition. That cost is
   per-cache-line ACT/RD/WR/PRE/I/O energy (DRAMPower formulas on Micron DDR4
   IDDs) + CACTI L3 energy, and only for vertical-layout designs.
6. CPU/GPU baselines are real-machine RAPL (package) and nvml/kernel-only
   measurements. They are sometimes reused across papers and extrapolated in
   size.
7. Metric: CPU-normalized perf/W, which for a fixed workload equals an energy
   ratio. Also raw energy normalized to a PuD baseline.

Performance is likewise mostly analytical in the public artifacts. Only the
older gem5 SIMDRAM/MIMDRAM model is cycle-level, and the newer papers say they
validated their analytical models' performance against it.

### 7.2 Why the papers consider it sufficient (stated or implied)

- **Verified (paper):** the comparison is relative. All PuD designs share the
  same constants, so *"the only difference from prior work is the execution
  model"* (PipeDRAM fn. 5).
- **Verified (paper):** row activations dominate PuD latency and energy (PipeDRAM
  §2). Ambit explicitly scopes energy to *"only the DRAM and channel energy"*.
- **Inferred:** the reported gains (10× to 1000× vs. CPU) are large next to the
  omitted terms (background, refresh, control logic, host). None of the
  papers quantifies the omitted terms, and none claims energy validation.

### 7.3 Known weaknesses (relevant to us)

- **Background/standby and refresh energy are omitted.** PuD runs are long
  (milliseconds to hours in Fig. 10 data), so time-proportional energy can
  matter. This is especially true when comparing designs with large latency
  differences (pipelining changes latency but, in these models, "identical
  energy"). **Inferred.**
- **TRA/multi-row surcharge.** It comes from a single DDR3 estimate, is
  uncharacterized for DDR4/DDR5/GDDR7/HBM3, and is applied inconsistently
  between paper text and code. SiMRA real-chip measurements (§6) are the only
  empirical multi-row power data, and they are power, not energy per operation.
- **Linear 1/128 mat scaling** ignores the shared row-decoder, wordline-driver,
  global-sense, and peripheral components of activation energy. **Inferred.**
- **No peak power / power-delivery limit.** tFAW is either ignored, relaxed
  (pLUTo default, Proteus 84-subarray C/A bound), or a side sweep.
  PipeDRAM/Proteus assume 32 to 64 subarrays × 16 banks active concurrently.
- **Host side.** There is no host energy for the PuD runs (except pLUTo's
  TDP×time for reductions). PipeDRAM charges zero for reductions. RAPL package
  excludes DRAM. GPU numbers exclude transfers. The CPU numbers reach the PuD
  runs only as the normalization baseline. This is not an end-to-end energy
  accounting.
- **Provenance.** 0.871 nJ is undocumented in the PipeDRAM/Proteus sources
  (traced here to pLUTo's CACTI numbers). The `simdram_config` 2.21/1.52 nJ
  constants have no source. PipeDRAM's microbenchmark (8.44 pJ/bit) and
  application (~81 pJ/bit round trip) transposition constants differ by about
  10×.

### 7.4 What is reusable

| Piece | Reuse | License |
|---|---|---|
| CACTI-7 DDR4 per-command energies (ACT 0.207, PRE 0.458 nJ per 8 KB row) | as a DDR4 PuD starting point that matches prior work. Provenance should be stated as "CACTI 7 via pLUTo" | pLUTo MIT |
| "+22% per additional row" convention | for apples-to-apples comparison with SAFARI papers. It should be labeled as a DDR3-derived assumption | paper fact |
| Activated-fraction scaling (mat-level ×1/mats) | formula only | PipeDRAM MIT |
| LISA hop 57.6 nJ (V²-scaled) | if inter-subarray moves are modeled | PipeDRAM MIT |
| Transposition per-CL energies (DRAMPower formulas on Micron DDR4 x8 IDDs) and CACTI L3 energies | for host↔PuD layout conversion costs | PipeDRAM MIT |
| tFAW-style activation throttle (pLUTo) | as a sensitivity knob. Ramulator2 already enforces tFAW for standard ACTs | pLUTo MIT |
| Published CPU/GPU RAPL/nvml results for 12 PolyBench/Rodinia/Phoenix apps | only for those apps. Not applicable to attention/GEMV | Proteus/PipeDRAM CSVs |
| Ayna HBM power plugin in upstream Ramulator 2.1 | event-driven HBM2/3/4 standard-command energy, background, and refresh. It would need extending for PuD commands, and porting, because the upstream code layout differs from this repo | BSD-3 |
| DRAMPower (gem5's `ext/drampower`, upstream) | event-driven standard-command and background energy | BSD-3 |

**Inferred:** because this simulator already issues PuD commands cycle by cycle,
the prior work's analytical formula (count × constant) can be reproduced
exactly as event-driven accounting at command issue. That accounting is a
strict superset: the same totals, plus a time axis for average/peak power and
background/refresh terms. Whether to add the terms prior work omits is a
project decision (section 8). Adding them makes results non-comparable to
SAFARI numbers unless reported separately.

## 8. Open questions (not resolved here)

1. Which per-command PuD energy source to use per standard (DDR4: CACTI via
   pLUTo? DRAMPower IDD-derived?). GDDR7 and HBM3 have **no** PuD energy
   constants in any prior artifact.
2. Whether and how to apply the multi-row surcharge (22% per row, SiMRA-style
   measured power, or a parameter), and to which primitives (AP/TRA, multi-row
   AAP).
3. Whether to include background, standby, and refresh energy, and whether to
   report a "prior-work-comparable" subset separately.
4. Definition of peak power (window length, per chip/rank/channel) and whether
   to enforce a power-delivery limit beyond existing tFAW/tRRD.
5. Host model for end-to-end attention evaluation: real-machine measurement as
   prior work does, an analytical host (pLUTo-style TDP×time), or a simulated
   host. Also whether host-issued control, transposition/layout conversion, and
   result read-back are charged.
6. Whether PipeDRAM's zero-cost reduction is a defect to avoid. Our GEMV/GEMM
   reduction path must be costed explicitly either way.
7. Provenance of 0.871 nJ for AP in PipeDRAM (equal to AAP), and whether the
   paper figures used a 22% factor not in the public code. Resolving this
   needs the authors.
