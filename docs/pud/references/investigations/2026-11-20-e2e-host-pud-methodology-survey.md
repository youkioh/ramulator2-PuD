# End-to-end host + PuD methodology survey (attention layer)

Investigation date: 2026-11-20. Repository baseline: `bf97dd2`
(`merge: integrate multistandard PuD substrate, GEMV/GEMM, docs and performance`).

This is an exploratory investigation snapshot. Nothing here is an Accepted
project decision. It surveys how host-processor time/energy is modeled and
combined with a cycle-level DRAM/PIM simulator, documents the two public
attention-PIM simulators in depth, and lays out a design space plus a
recommendation **for the user to decide**.

Evidence labels:

- **Verified (code)**: read in a cloned public repository at the cited commit
  and file:line.
- **Verified (paper)**: read in the paper text (section cited) during this
  investigation.
- **Verified (repo)**: current source or documents of this repository.
- **Recollection**: from prior knowledge of the literature, not re-read
  during this investigation. Must be checked before being cited in a paper.
- **Inferred**: my reasoning from verified material.
- **Unknown**: could not be established.

Clones (untrusted, read only; nothing was built or run) are under the session
scratchpad `clones-e2e/`:

| Repository | Commit | License |
| --- | --- | --- |
| `scale-snu/attacc_simulator` (AttAcc, ASPLOS'24) | `c600051` | MIT (SCAL, SNU) |
| `casys-kaist/NeuPIMs` (ASPLOS'24) | `f299af3` | none at repo root; bundled `extern/NewtonSim` is DRAMsim3-derived (UMD license) |
| `casys-kaist/LLMServingSim` | `4c7f0ad` | MIT (CASYS, KAIST) |
| `PSAL-POSTECH/ONNXim` (NPU simulator used by NeuPIMs) | `8599bee` | MIT (POSTECH) |
| `Yufeng98/CENT` (ASPLOS'25) | shallow HEAD | MIT (U. Michigan) |
| `CMU-SAFARI/MIMDRAM` (HPCA'24) | shallow HEAD | MIT |
| `SAITPublic/PIMSimulator` (Samsung HBM-PIM) | shallow HEAD | not inspected further |

Not found publicly under the names tried: IANUS, PAPI simulator, TransPIM.

## 1. Target-system context (skim only)

- **Verified (repo)**: the October deck (`PPT/PuD_2610미팅_발표본.pdf`)
  draws a generic "Processor / Shared LLC / Memory controller / Cores" host
  (p.2–3), not specifically a GPU. Its workloads are the attention score
  operation of GPT-3 6.7B (MHA, L=2048, batch 4) and Llama 3.1 8B (GQA,
  L=2048, batch 16) on a DDR4-2400R DIMM with 8Gb x8 chips (p.26, p.52).
- **Verified (repo)**: the deck's current "processor-side latency" is
  *processor–memory data movement / theoretical memory bandwidth, excluding
  processor-side computation* (p.26). That is already an analytical
  bandwidth-roofline host model. The deck reports a 536 µs PuD GEMM kernel
  that excludes data placement and final accumulation (p.52–53) and compares
  against a 19.2 GB/s DIMM bound of 153.6 GFLOPS at 8 FLOP/B (p.54).
- **Verified (repo)**: the deck's Figure (p.9) labels the attention
  boundary transfers explicitly: Q/K/V produced by the processor go to PuD,
  and the context output returns to the processor; QKV generation and
  projection stay on the processor.
- **Verified (repo)**: the GPU programming model
  (`docs/pud/references/gpu-pud-gemv-programming-model.md`) assumes a GPU
  host, an explicit `duplicate_x_*` GPU kernel, and a memory-controller-side
  transposition unit whose latency is not assigned. It states that GPU launch,
  x duplication, transposition, readout/conversion and GPU final combination
  are **outside** the current timing boundary (section "Baseline placement and
  physical trace contract", last paragraphs). The Accepted
  `mimdram-execution-and-timing.md` decision likewise places host readout,
  conversion, and remaining arithmetic outside substrate timing (≈ line 105–129).
- **Inferred**: host type is therefore *not yet fixed* (CPU-like DDR4 host in
  the deck; GPU host in the programming model). This is the first input
  needed from the user (§6).

## 2. How the field evaluates host + PIM systems

### 2.1 Summary table

| Work | Host compute model | Host↔PIM transfer | Composition | Host energy | DRAM/PIM energy | Metric |
| --- | --- | --- | --- | --- | --- | --- |
| **AttAcc** (ASPLOS'24) | Analytical roofline with tiling-derived traffic, 0.8×peak FLOPS, 0.85×peak BW, SM-occupancy derate; ACT/NORM fitted to real A100 measurements (Verified code) | Analytical NVLink/PCIe bandwidth (+ fitted NVLink latency for all-reduce) (Verified code) | Sequential sum of per-layer times; heuristic overlap for "pipeline" and "FF-parallel" options (Verified code) | Per-byte / per-FLOP dynamic energy only (register/L1/L2/HBM/ALU/link pJ); **no static/idle power** (Verified code) | Per-bit FGDRAM path energies × traffic counts derived from Ramulator2 command counts; no background power (Verified code) | tokens/s, latency; energy per token (Verified code) |
| **NeuPIMs** (ASPLOS'24) | Cycle-level NPU (ONNXim systolic + vector units) (Verified paper §8.1, code) | Real memory requests through the shared DRAMsim3-PIM channels (Verified code) | Unified multi-clock-domain cycle co-simulation (Verified code) | **Not modeled**; power reported for memory only (Verified paper Table 5) | DRAMsim3 Micron IDD model; PIM all-bank command = 4× READ; dual-row-buffer background (Verified paper, NewtonSim code) | throughput; average memory power; energy "translated" from power × speedup (Verified paper) |
| **LLMServingSim** (current) | Per-hardware latency tables profiled on real GPUs with a vLLM layerwise profiler (Verified README) | ASTRA-Sim analytical network; PIM attention latency from a linear fit (Verified code) | Event-driven system/serving simulation | Power-state model: idle + standby + active per device, plus base node power (Verified code) | per-bit DRAM energy + PIM active power over PIM latency (Verified code) | TTFT/TPOT, throughput, energy, power time series |
| **CENT** (ASPLOS'25) | GPU baseline **measured** on real GPUs with vLLM; power from nvidia-smi logs (Verified code `gpu/`) | PCIe/CXL energy per bit; CXL latency in simulator | PIM-only system (GPU-free); RISC-V/accelerator latencies analytical | GPU measured board power | Command-count × IDD-derived power × timing; ACT/PRE/RD/WR/PIM/standby, plus synthesized SRAM/logic static and dynamic (Verified code) | latency, throughput, tokens/J, TCO |
| **PAPI** (ASPLOS'25) | Simulator "based on Ramulator2 and AttAcc"; GPU modeling not described (Verified paper §7.1) | PCIe/CXL for Attn-PIM, NVLink for FC-PIM (Verified paper §6.3) | Not stated as a formula; communication reported as 28.2% of decode time (Verified paper §7.4) | Unknown | DRAM access / transfer / compute split (Verified paper §6.1) | speedup, energy efficiency normalized to A100+AttAcc |
| **MIMDRAM** (HPCA'24) | Simulated gem5 x86 host for PuD; real Skylake (AVX-512) and real A100 baselines (Verified paper §7) | Not stated in §7 whether transposition/transfer is in reported results (Verified paper) | Kernel-level comparison; GPU kernel time excludes data initialization and transfer (Verified paper §7) | CPU via Intel RAPL; GPU via NVML (Verified paper §7) | CACTI; +22% energy per extra simultaneously activated row (Verified paper §7) | throughput, energy efficiency |
| **SIMDRAM** (ASPLOS'21) | gem5 host; real CPU/GPU baselines | Transposition unit described; cost accounting per paper | Kernel-level | measured (Recollection) | CACTI-based (Recollection) | throughput, energy efficiency |
| **Samsung HBM-PIM / AiM / AiMX, LPDDR-PIM** | Real silicon/FPGA systems measured (Recollection) | Real system | Real execution | Measured board power (Recollection) | Measured | latency, energy |
| **IANUS** (HPCA'24), **TransPIM** (HPCA'22) | In-house simulators (Recollection); TransPIM re-implemented by NeuPIMs on DRAMsim3 (Verified paper NeuPIMs §8) | — | — | — | — | — |
| Analytical LLM perf tools (LLMCompass ISCA'24, GenZ, LLM-Viewer, Vidur) | Roofline / tile-level analytical, validated against real GPUs (Recollection) | analytical | analytical | TDP- or op-based (Recollection) | — | — |

### 2.2 Observations

1. **Verified/Inferred**: The dominant pattern for *attention-offload PIM*
   papers (AttAcc, PAPI, IANUS-style) is **analytical host model +
   cycle-level PIM simulation, stitched per layer**. Fully cycle-coupled host
   simulation (NeuPIMs) is used when the host is a custom NPU that shares the
   PIM's memory channels.
2. **Verified**: GPU *baselines* are usually measured on real hardware
   (MIMDRAM, NeuPIMs GPU-only, CENT) even when the proposed system is
   simulated; AttAcc instead models the GPU baseline with the same analytical
   model as the proposed GPU portion (consistent, but not hardware-measured).
3. **Verified**: Energy accounting is frequently partial. AttAcc counts only
   dynamic per-access energies (no idle/static power for GPU or DRAM).
   NeuPIMs reports memory power only and converts it to energy via speedup.
   LLMServingSim and CENT are the examples with explicit idle/standby/static
   terms.
4. **Inferred**: For a slow PuD kernel (the deck's 536 µs GEMM) the
   "who pays static power while waiting" choice can dominate the system energy
   result, because a host idling for hundreds of µs at tens of W far exceeds
   DRAM dynamic energy. This must be an explicit, reported assumption.
5. **Verified (paper)**: MIMDRAM's GPU kernel time excludes data
   initialization and transfer; the user's current request (include
   store/readout) is stricter than this precedent.

## 3. AttAcc and NeuPIMs in depth

### 3.1 AttAcc simulator

Architecture (**Verified code**):

- Python top level (`main.py`, `src/system.py`, `src/devices.py`,
  `src/model.py`, `src/config.py`) plus a patched Ramulator2
  (`pim_ramulator_src/`: `HBM3-PIM.cpp`, `hbm3_pim_controller.cpp`,
  `pim_scheduler.cpp`, `PIM_DRAM_system.cpp`, `pim_loadstore_trace.cpp`,
  patches against upstream Ramulator2 base/request/controller/frontend).
- Model graph: `Transformer.build` emits per-decoder layer lists. In
  generation, with attention on PIM, the order is `qkv`(FC, GPU) →
  `comm_x2g`(GPU→PIM, `batch × 3·hdim/tp`) → `score` → `softmax` → `context`
  → `comm_x2g`(PIM→GPU, `dhead × heads·batch`) → `proj` → `comm_g2g` → norm →
  FFN (`src/model.py:172–193`). Prefill sends K,V
  (`batch·lin × 2·hdim/tp`, `src/model.py:107–110`).
- GPU/CPU model `xPU` (`src/devices.py`): exhaustive L1/L2 tile search to
  estimate off-chip/L2/L1/register traffic (`_get_optimal_tile`, ≈ lines
  267–333); compute time = FLOPs / (peak × 0.8 × SM-occupancy derate)
  (`_compute_time`, ≈ 360–382); memory time = off-chip bytes / (peak BW × 0.85
  × derate) (`_mem_time`, ≈ 384–421); time = max(compute, memory)
  (`_exec_time`). ACT and NORM use linear fits from real A100 data
  (≈ 393–405). NVLink all-reduce uses a fitted `6060 ns + 0.009 ns/B` model
  (≈ 457–467). Utilization caps: `SCALING_FACTOR` (`src/config.py:3–5`).
- PIM device (`src/devices.py`, class `PIM`): the whole attention
  (score+softmax+context) time comes from one Ramulator2 run attached to the
  `score` layer; `context` returns 0 (`get_time_and_energy`, ≈ 559–579).
  Softmax is analytical. Host↔PIM transfer is analytical
  `traffic / (interface_bw/2)` (`_io_time_energy`, ≈ 526–534).
- Ramulator2 coupling (`src/ramulator_wrapper.py`): Python generates a PIM
  command trace (`trace_gen/gen_trace_attacc_*.py`), writes a YAML, runs the
  `ramulator2` binary as a subprocess, parses `memory_system_cycles` and
  command counts (MAC, softmax, MVGB, MVSB, WRGB), caches results in a CSV
  (`ramulator.out`) keyed by (L, heads/HBM, dhead, dbyte, pim_type, power
  constraint) (lines 93–155, 220–269). Time = cycles × 0.769 ns (hard-coded
  tCK, line 23). One HBM's trace is simulated and scaled by `num_hbm`
  (lines 157–215).
- Power constraint: modeled by stretching `nCCDAB/nCCDSB` in the HBM3-PIM
  timing presets (`pim_ramulator_src/HBM3-PIM.cpp:45–46, 374`; README
  "Modeling AttAcc with a Power Constraint").

Energy model (**Verified code**, `src/config.py:7–69`):

- GPU (pJ/byte): reg 0.0675; L1 0.16×8; L2 0.3×8; ALU 0.32 pJ/FLOP-pair;
  off-chip HBM (0.11+0.44+1.01+1.23+0.5+0.3)×8; NVLink 1.3×8. Sources cited in
  comments: FGDRAM (MICRO'17) for HBM path components, an arXiv cache-energy
  paper, an IEEE paper for link energy.
- PIM: cell ACT/PRE 0.11 pJ/b, cell RD 0.44 pJ/b, plus path segments up to
  where the PE sits (bank / BG / buffer die); SRAM 0.0034; ALU 0.32; I/O
  per-segment list; interface 10.4 pJ/B.
- Energy = Σ traffic × pJ/B + FLOPs/2 × ALU (`_get_energy`, ≈ 437–452; PIM
  ≈ 559–579). **No GPU static/idle power, no DRAM background/refresh energy.**
  CPU energy table is all zeros (TODO).
- Composition: `System.simulate` sums layer times sequentially
  (`src/system.py:224–257`); `_pipeline` (lines 110–167) and `_ff_parallel`
  (169–187) are closed-form overlap heuristics, not scheduled timelines.
- Output: throughput = batch / per-token generation latency
  (`src/system.py:437–440`); energy per token reported as nJ.

Reusable for us (**Inferred**):

- License MIT: code and constants can be reused with attribution.
- The *pattern* (Python driver → generate trace → run Ramulator2 → parse
  cycles/command counts → cache by shape → analytical host model) maps
  directly onto our existing Python generators
  (`tools/pud_gemv_generator/`) and the `PuDTrace` frontend.
- The GPU roofline-with-tiling class is a ready baseline model, including
  the 0.8/0.85 utilization caps, which are citable as "following AttAcc".
- Its per-bit DRAM path constants are HBM-specific; for DDR4 they are not
  directly applicable (Inferred).
- Not reusable: its PIM command semantics (MAC/WRGB etc. are near-bank
  logic, not PuD); its energy model omits idle/static terms we likely need.

### 3.2 NeuPIMs simulator

Architecture (**Verified code + paper §8.1**):

- C++ cycle-level simulator: ONNXim-derived NPU cores (systolic WS
  128×128 ×8 plus vector units; `configs/systolic_ws_128x128_dev.json`) +
  in-house PIM simulator "NewtonSim" built on **DRAMsim3** (not Ramulator2)
  (`extern/NewtonSim`, `configs/memory_configs/neupims.json` →
  `HBM2_8Gb_x128_dualpim.ini`) + booksim/simple interconnect.
- `Simulator::cycle()` advances core, DRAM, and interconnect clock domains
  by a min-time mask (`src/Simulator.cc:113–183, 284–296`); NPU memory
  requests are pushed into the same DRAM/PIM channels
  (`src/Simulator.cc:221–239`). This is true event/cycle co-simulation with
  natural NPU-vs-PIM channel contention.
- Orca-style iteration-level batching scheduler; sub-batch interleaving
  overlaps NPU GEMM of one sub-batch with PIM GEMV of the other.

Energy model (**Verified**):

- No energy/power code in `src/` (grep for energy/power found none).
- NewtonSim inherits DRAMsim3 IDD-based energy and adds PIM terms:
  `gact_energy_inc = 4 × act`, `comp_energy_inc = 4 × read`
  ("newton paper said 4x power"), PIM background equal to active standby
  (`extern/NewtonSim/src/configuration.cc:256–267`); IDD values in the
  `.ini` `[power]` section (lines 41–51).
- Paper Table 5 reports **memory** average power only (364.1 mW NPU-only
  HBM vs 634.8 mW NeuPIMs) and states a 25% energy reduction derived from
  1.8× power and 2.4× speedup (paper "Power overhead"). NPU energy is not
  reported. (Verified paper.)

Reusable for us (**Inferred**): the architecture is the reference example
of the high-fidelity "shared channel, unified clock" option, but it is
DRAMsim3-based and NPU-specific; porting its scheduler would be a large
effort. Its license status at the repo root is unclear (no LICENSE file
found), so code reuse needs checking; its *method* is citable.

### 3.3 LLMServingSim power model (useful precedent for system energy)

**Verified code** (`serving/core/power_model.py:4–130`):

- Base (always-on) power per node: base node + NPU idle × count + CPU
  idle-plus-utilization + DRAM idle × DIMMs + link/NIC/storage idle
  (lines 18–27). Charged as `base_power × total_time` (123–130).
- Incremental energies: NPU `(active − idle) × latency` (73–83),
  NPU `(standby − idle)` for a bounded standby window after activity
  (54–70), DRAM `pJ/bit × bytes` (87–93), PIM
  `(pim_active − idle) × latency` (95–99), link `pJ/bit × bytes` (102–108).
- Example constants (`configs/cluster/single_node_pim_instance.json:27–60`):
  RTX PRO 6000 idle 35 W / standby 300 W / active 600 W; DRAM DIMM idle
  2.0 W, 6.0 pJ/bit. PIM latency is a linear fit per DRAM type
  (`serving/core/pim_model.py:123–175`).

This is the cleanest public template for the power-state energy approach
(§4.4). Its constants are configuration values, not validated sources
(Inferred).

### 3.4 CENT power calculator (command-count DRAM energy precedent)

**Verified code** (`cent_simulation/cent_power_calculator.py:60–253`):
per-command energy = IDD-derived power × command count × tRC/tBL/tCCDL,
plus ACT/PRE standby × cycles in state, DQ 5.5 pJ/b, PCIe 4.4 pJ/b, and
synthesized SRAM/logic static+dynamic power. GPU baselines are measured with
vLLM and nvidia-smi logs (`gpu/run_1_gpu_measure_power.sh`,
`gpu/parse_power_logs.py`). This is the closest public example of turning
Ramulator-style command counts into DRAM energy with background terms.

## 4. Design space for this simulator

Repository facts relevant to every option:

- **Verified (repo)**: the controller already arbitrates PuD candidates
  against ordinary Read/Write candidates by age
  (`src/ramulator/controller/pud_execution.cpp:293–310`), so mixed traffic
  is schedulable at controller level.
- **Verified (repo)**: the `PuDTrace` frontend accepts only `RowCopy`,
  `MAJ3`, `MAJ5`, `NOT`, `NOT_COPY`, `LC-MOV`, `GB-MOV`
  (`src/ramulator/frontend/impl/memory_trace/pud_trace.cpp:107–111`); it has
  no READ/WRITE opcode and no cross-chain dependency.
- **Verified (repo)**: no energy/power model exists in `src/` (grep found
  only unrelated hits); a `command_counter` controller plugin exists
  (`src/ramulator/controller/plugin/impl/command_counter.cpp`) that could
  feed a post-processed energy model.
- **Verified (repo)**: the Accepted decisions put mixed ordinary/PuD
  functional coherence and host/cache coherence out of scope
  (`mimdram-execution-and-timing.md` ≈ line 898).

### 4.1 Host compute model

| Option | Fidelity | Effort | Defensibility | Notes |
| --- | --- | --- | --- | --- |
| H1 Analytical roofline: `t = max(FLOPs/(η_c·P), bytes/(η_m·BW)) + t_launch` | Medium for memory-bound attention ops (softmax, reductions, GEMV); weak for small kernels | Low | High if η and launch overhead are cited (AttAcc 0.8/0.85) or calibrated | Matches the deck's existing method; trivially parameterized per GPU/CPU |
| H2 Measured profiles on a real GPU (per-op latency/power tables, nvidia-smi/NVML, RAPL) | High for the *host* parts | Medium (needs hardware access, but only once per op shape) | Very high (MIMDRAM, CENT, NeuPIMs baselines) | Cannot model a host whose DRAM is the PuD DRAM (e.g., DDR4 GPU does not exist); measured memory time reflects HBM/GDDR, not our DIMM |
| H3 External cycle-level host (gem5, Accel-Sim+AccelWattch, ONNXim) | High, and can share the DRAM model | High | High but expensive | Only justified if host↔PuD channel contention at fine grain is a research claim |

**Inferred**: In this project the host-side ops are mostly memory-bound
(softmax over scores, final partial-sum reduction, format conversion), so the
memory term dominates; H1 with a bandwidth derived from the same DRAM
configuration is consistent with how the deck already computes the baseline.

### 4.2 Data load / readout

| Option | What it captures | Effort | Notes |
| --- | --- | --- | --- |
| D1 Analytical: `t = bytes/(η·BW)`, `E = bytes × pJ/B` | Peak-bandwidth bound only | Very low | Ignores bank conflicts with in-flight PuD, row misses, refresh, write-to-read turnarounds |
| D2 Real WRITE/READ requests through Ramulator2 on the same channel as PuD | Bus/bank contention with PuD, tWR/tWTR, row-buffer behavior, real DRAM command counts for energy | Medium: frontend must emit ordinary requests plus dependencies (load → PuD chain → readout); address mapping from bit-slice rows to ordinary addresses | Natural seam for transposition: ideal = same byte count, zero added latency; non-ideal = a transposition stage (latency, extra traffic) inserted before the WRITE |
| D3 Hybrid: D2 in a separate Ramulator2 run (no overlap with PuD), result stitched analytically | DRAM timing of the transfer itself, no contention | Low–medium | Reasonable first step if phases are strictly sequential |

Open modeling questions for D2 (**must be decided by the user**): how the
ideal transposition maps a host byte stream onto bit-slice rows (which rows
and columns each WRITE burst touches across the x8 chips of a DIMM rank);
whether duplicated inputs (`duplicate_x`) are written by the host as full
copies (deck p.14: input-reuse factor u sets this traffic) or replicated
in-DRAM by RowCopy; whether readout of partial sums uses ordinary READs
at row granularity.

### 4.3 Composition

| Option | Fidelity | Effort | Notes |
| --- | --- | --- | --- |
| C1 Phase-level analytical stitching: `T = Σ phases` (load → PuD → readout → host ops), each phase simulated or computed independently | Low–medium; no overlap or contention | Low | AttAcc-style; easy to report breakdowns; matches "ideal transposition" cleanly |
| C2 Stitching with closed-form overlap (e.g., per-head pipelining: host softmax of head h overlaps PuD of head h+1) | Medium | Low | AttAcc `_pipeline` is a precedent, but heuristic |
| C3 Unified event-driven task graph inside or around Ramulator2: nodes = {host op, WRITE stream, PuD chain, READ stream}, edges = data dependences; host nodes advance an analytical clock, DRAM nodes run in the simulator | High; captures overlap and contention | Medium–high; needs a frontend with cross-chain dependencies and host-op nodes | Generalizes the existing `CHAIN` concept; the place to add a transposition node later |
| C4 Full cycle co-simulation with a host simulator (NeuPIMs-style) | Highest | Very high | Not needed unless host microarchitecture matters |

### 4.4 Energy

A per-component power-state model is the common denominator of the more
complete precedents (LLMServingSim, CENT):

```text
E_total = Σ_c [ P_idle,c · T_total ]                          # static/base
        + Σ_c Σ_intervals (P_active,c − P_idle,c) · t_active   # host busy
        + E_DRAM,dyn(command counts)                           # ACT/PRE/RD/WR/REF
        + E_PuD,dyn(multi-row ACT, RowCopy, LC/GB moves)       # PuD commands
        + E_DRAM,bg(state residency)                           # act/pre standby
        + E_io(bytes)                                          # DQ / link
```

- Average power = `E_total / T_total`; peak power = max over time windows of
  the per-interval sum (needs C2/C3 to know which components are active
  simultaneously; under C1 peak power is max over phases).
- **Inferred**: the host-waiting term `P_host,idle × T_PuD` is the most
  sensitive assumption (see §2.2 item 4). Precedents differ: AttAcc ignores
  it; LLMServingSim charges idle always plus active increments; NeuPIMs
  omits the NPU entirely.
- DRAM/PuD per-command energies are the subject of other investigations
  (prior PuD energy models, DRAM energy tools); this report only requires
  that the simulator export command counts and state residencies per
  component, which the `command_counter` plugin partially provides.

### 4.5 Metrics

Common in the surveyed work (**Verified** for AttAcc, NeuPIMs, CENT, PAPI):
attention-layer or per-token latency, tokens/s (throughput), energy per
token (J/token) or tokens/J, average power, GFLOPS and GFLOPS/W for kernels.
Recommended to also report a per-phase time/energy breakdown (load, PuD,
readout, host) so that the ideal-transposition assumption is visible.

## 5. Recommendation (for the user to decide)

**Recommendation, not a decision.** A staged path:

- **Stage 1 — analytical stitching around simulated PuD (C1 + H1 + D1,
  power-state energy).** Per attention layer and decode step: phases =
  {host Q/K/V placement writes, PuD score GEMM (existing simulator), result
  readout, host softmax/reduction/remaining ops, PuD context if offloaded}.
  Host ops and transfers use a parameterized roofline on the configured
  memory (bytes/η·BW, η cited from AttAcc or calibrated). Transposition is
  an explicit phase with cost 0 (ideal) so it can later be non-zero. Energy
  via the §4.4 equation with host idle/active power as inputs and DRAM/PuD
  dynamic energy from command counts (pending the energy-model decision).
  Low effort, mostly Python post-processing, fully reproducible, and
  immediately reports the deck's ignored costs.
- **Stage 2 — transfers through Ramulator2 (D3 then D2).** Emit
  ordinary WRITE/READ requests for placement and readout, first in
  separate runs (no contention), then interleaved in the same run as PuD
  chains with explicit dependencies. Requires decisions on bit-slice ↔
  address mapping, duplication, and frontend dependency semantics.
- **Stage 3 — event-driven layer task graph (C3).** A frontend that
  executes a DAG of host-op nodes (analytical durations) and DRAM nodes
  (PuD chains, WRITE/READ streams), giving overlap (per-head/per-layer
  pipelining), contention, and time-resolved power (peak power). Non-ideal
  transposition becomes a node type.
- **Optional high-fidelity checks**: calibrate H1 against measured GPU
  profiles (H2) for the host ops actually used; cycle-level host only if a
  claim depends on it.

Trade-off summary: Stage 1 is defensible for an initial paper result if
all assumptions (η, idle power, ideal transposition, no overlap) are stated;
Stages 2–3 are needed if the paper claims anything about contention between
PuD and host traffic on the same channel or about overlap.

## 6. Inputs needed from the user

1. **Host type and model**: CPU (deck) or GPU (programming model); exact
   part (e.g., A100/H100/RTX, or a CPU SKU); peak FLOPS per data type, TDP,
   idle and active power, kernel-launch overhead.
2. **Memory system of the host**: is the PuD DRAM the host's only main
   memory (DDR4 DIMM, deck) or a separate PuD-capable device (GDDR7/HBM3
   attached to a GPU)? Number of channels/ranks; effective-bandwidth η.
3. **Host behavior during PuD**: idle-wait (charged idle power), clock-gated,
   or doing independent work (overlap); who pays DRAM background power.
4. **Baseline definition**: processor-only attention with the same memory
   (deck p.26 style), real GPU with HBM, or both; whether baseline host
   compute is included (deck currently excludes it).
5. **Workload parameters**: model(s) (GPT-3 6.7B MHA, Llama 3.1 8B GQA),
   batch, sequence length(s), prefill vs decode, which of score/softmax/
   context are offloaded, number of layers simulated vs scaled.
6. **Data residency**: is the K/V cache assumed resident in PuD layout
   (written once at generation, incremental per token) or reloaded each
   step? Is Q duplication done by host writes or in-DRAM copies?
7. **Transposition seam**: confirm ideal = zero latency and zero extra
   energy, with byte traffic still counted; what non-ideal parameters to
   plan for (transposition-unit throughput, location).
8. **Energy-model scope**: whether host energy is in scope at all (vs
   memory-only like NeuPIMs), and which DRAM/PuD energy source to adopt
   (pending the parallel DRAM-energy investigations).
9. **Metrics** to report: per-token latency, tokens/s, J/token, average and
   peak power, per-phase breakdown.

## 7. Sources

- AttAcc simulator: https://github.com/scale-snu/attacc_simulator ; paper
  DOI 10.1145/3620665.3640422 (not re-read; facts above are from code).
- NeuPIMs: https://github.com/casys-kaist/NeuPIMs ; paper arXiv 2403.00579
  (§8.1 Methodology, Table 5 and "Power overhead" read).
- LLMServingSim: https://github.com/casys-kaist/LLMServingSim
- ONNXim: https://github.com/PSAL-POSTECH/ONNXim
- CENT: https://github.com/Yufeng98/CENT
- PAPI: arXiv 2502.15470 (§6.1, §6.3, §7.1, §7.4 read via HTML).
- MIMDRAM: arXiv 2402.19080 v2 (§7 Methodology read via HTML);
  https://github.com/CMU-SAFARI/MIMDRAM
- Repository: `PPT/PuD_2610미팅_발표본.pdf` (text extracted),
  `docs/pud/references/gpu-pud-gemv-programming-model.md`,
  `docs/pud/decisions/mimdram-execution-and-timing.md`, source files cited.
