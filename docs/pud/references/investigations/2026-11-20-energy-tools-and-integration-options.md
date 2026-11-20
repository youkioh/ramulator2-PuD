# DRAM energy tools and Ramulator2 integration options for PuD

Investigation date: 2026-11-20. Source baseline: `main` at `bf97dd2`
(`merge: integrate multistandard PuD substrate, GEMV/GEMM, docs and performance`).
Upstream reference: `upstream/main` at `c6c7a5d` (not merged into this fork).

This is an investigation snapshot, not a project decision. It surveys what
the repository already provides for DRAM energy/power, which external tools
exist, what each target metric requires, where per-PuD-command energy could
defensibly come from, and candidate integration architectures. Every modeling
choice below is listed as an **open decision** for the user. It does not cover
how prior PuD simulators (PipeDRAM, MIMDRAM, SIMDRAM, …) compute energy
internally; that is a separate investigation.

Evidence labels:

- **Verified**: read in source code or the cited text during this investigation.
- **Inferred**: follows from verified facts, or comes from general literature
  knowledge that was not re-read during this investigation.
- **Unknown**: not established; needs a source or a user decision.

External clones (read-only, untrusted, not built) are under
`/tmp/claude-1003/-workspaces-ramulator2-PuD/08214556-b47a-4eb5-9bdb-9ccd1875070f/scratchpad/clones-energy/`.
The paths below that start with `clones-energy/` are relative to that directory.

---

## 1. What this repository already has

### 1.1 No energy or power model in the current tree

- **Verified.** `src/`, `python/ramulator/` and `tests/` contain no energy,
  power, IDD, VDD or DRAMPower code. Every `grep -iE "power|energy|idd|vdd"`
  hit is unrelated (for example "power-of-two" in
  `src/ramulator/memory_system/channel_mapper/impl/cache_line_interleave.cpp:24-27`).
  No DRAM standard (DDR4, DDR4_PuD, DDR4_PuD_Movement, GDDR7, GDDR7_PuD,
  HBM3, HBM3_PuD, …) declares voltages or currents.
- **Verified (history).** The older Ramulator2 layout had a DRAMPower-style
  model. Commit `16eba15` (2024-05-23, "Add DRAMPower, proper RFM support…")
  added `src/dram/lambdas/power.h`, per-standard `voltage_presets` /
  `current_presets` (DDR4: VDD/VPP and IDD0, IDD2N, IDD3N, IDD4R, IDD4W,
  IDD5B, IPP*) and `drampower_enable`. The upstream refactor commit `38c51d4`
  (2026-06-27, "Added GDDR7 and LPDDR6…") removed it. Both commits are
  ancestors of `main`. The removed DDR4 formula (`git show 38c51d4^:src/dram/impl/DDR4.cpp`,
  `process_rank_energy`) was:
  - background: `(VDD·IDD3N + VPP·IPP3N)·active_cycles·tCK` plus
    `(VDD·IDD2N + VPP·IPP2N)·idle_cycles·tCK`, per rank;
  - `E_ACT = (VDD·(IDD0−IDD3N) + VPP·(IPP0−IPP3N))·nRAS·tCK` per ACT,
    `E_PRE = (…IDD0−IDD2N…)·nRP·tCK`, `E_RD/WR = (…IDD4R/W−IDD3N…)·nBL·tCK`,
    `E_REF = (VDD·IDD5B + VPP·IPP5B)·nRFC·tCK`;
  - counters were per rank, incremented only by ACT/PRE/RD/WR/REF/VRR lambdas.
    It reported only total energies, with no peak or time-resolved output.
    It predates PuD, so it had no awareness of PuD commands.

### 1.2 Upstream Ramulator2 now ships an HBM power plugin (Ayna), not merged here

- **Verified.** `upstream/main` commit `c6c7a5d` (2026-10-09, "integrate Ayna
  HBM power model (CMU-SAFARI/HBM-Power@318d3d1) (#281)") adds:
  - `src/ramulator/power/i_power_model.h`: `IPowerModel` with
    `energy_pJ()` and `domain_energy_pJ(int)`, queryable at runtime, for
    example by a power-aware scheduler;
  - `src/ramulator/power/ayna.cpp` (702 lines): class `Ayna : IControllerPlugin, IPowerModel`
    (`ayna.cpp:46`). `on_issue` (`:166`) queues each command at its completion
    tick. `post_schedule` (`:176`) applies the queued commands in completion
    order to per-bank and per-pseudo-channel state. `update_stats` (`:190-203`)
    reports energy per channel and pseudo-channel, plus
    `avg_power_mW = E_total / duration`;
  - `src/ramulator/power/hbm/*`: DRAMPower-derived HBM2 and HBM3 formulas
    (BSD-3, `hbm/LICENSE`). `calculation.cpp:61` uses
    `I_theta = (IDD0·(tRP+tRAS) − IBeta·tRP)/tRAS`, and `:112` uses
    `E_act = VDD·(I_theta−I_1)·tRAS·N_act`. Active background is charged per
    open bank between IDD3N1 and IDD3N16. The model also covers refresh,
    a data-pattern read/write model and per-bank variation factors;
  - `DRAMDevice::register_node_extension<T>()` and `NodeExtension` slots on
    `DRAMNode` (`device.h` +8, `node.h` +41 lines). These attach feature-owned
    per-node state.
  - Python `ramulator.power.ayna_power()`, with measured HBM2-1200 currents
    and HBM3/HBM4 currents scaled from Ayna's HBM3E characterization.
- **Verified limitations (for us).**
  - Characterizations are looked up by `standards[spec.standard_name]`
    (`ayna.cpp:286`), so `HBM3_PuD` (`python/ramulator/dram/hbm3_pud.py:15`)
    would not match without a mapping.
  - Only ACT/PREpb/PREab/RD/WR/RDA/WRA/REFab have roles (`ayna.cpp:371+`).
    Every other command goes to `count_unmodelled` and adds no energy
    (`:169`), so all `ACT_PUD*`, `N`, `ACT_MOV`, `RD_MOV` and `WR_MOV` would
    contribute zero energy. They also would not update the bank-state machine,
    so background energy would treat PuD-busy banks as precharged.
  - It reports average power only. Peak or windowed power is not reported.
  - It covers HBM only. No DDR4 or GDDR7 support.
- **Verified.** The fork's merge-base with upstream is `b30320b` (2026-08-04).
  The 24 upstream commits after it include `c6c7a5d`.

### 1.3 Hooks this fork already offers to an energy model

- **Verified.** `IControllerPlugin` has `pre_schedule`, `on_issue(const Request&)`
  and `post_schedule` (`src/ramulator/controller/plugin/i_controller_plugin.h:20-29`).
  `Implementation` adds `update_stats`, `finalize` and `reset_stats`
  (`src/ramulator/base/base.h:73-79`).
- **Verified.** PuD compute and movement occurrences do reach plugins. The
  PuD-aware issue path calls `p->on_issue(issued)` with a pre-issue copy of
  the Request (`src/ramulator/controller/pud_execution.cpp:200-217`). This
  path is shared by the generic DDR controller (`impl/generic_ddr_controller.cpp:80`)
  and the HBM slot path (`impl/hbm_controller_base.cpp:55`). Ordinary HBM
  slot issue notifies plugins at `hbm_controller_base.cpp:92-95`.
- **Verified.** The issued Request copy carries `command`, `occurrence_index`,
  `pud_locations` and `type_id` (`src/ramulator/base/request.h:107-130`).
  `describe_pud_occurrence(req, idx, spec)` (`controller/pud_sequence.h:41-72`,
  used at `controller_base.cpp:474-478`) returns the occurrence's command,
  role and paired location, including its MatRange.
  `RequestLocations::mat_footprint()` returns `MatSegment{chip, first_local_mat, last_local_mat}`
  (`request.h:48-58`, `dram/pud_location.h:57-68`).
  **Inferred:** a plugin can therefore count activated mats (and chips) per
  PuD occurrence without changing Device code. The exact per-occurrence
  MatRange extraction for movement endpoints still needs to be checked when
  the plugin is written.
- **Verified.** Existing plugins:
  - `CommandCounter` (`controller/plugin/impl/command_counter.cpp:43-48`)
    counts named commands per channel. It records no mat widths.
  - `CmdTraceRecorder` (`cmd_trace_recorder.cpp:52`) writes clock, command,
    addr_vec, type and source per command, in CSV or binary. It records no
    MatRange or operand rows.
- **Verified.** Controller stats include request counts per PuD type
  (`controller_base.cpp:235-251`) but no per-command, per-mat or bank-active-time
  statistics.
- **Verified, and relevant to peak power.** PuD activations are excluded from
  nRRD/nFAW history (`dram/device.cpp:167-168`). The Accepted decision
  `pud-prada-commands-and-timing.md` records this as a modeling assumption
  and lists vendor validation of the exclusion from activation-current
  limits as an open issue. **Inferred:** the simulator places no
  power-delivery bound on concurrent PuD activations, so simulated PuD
  concurrency, and therefore peak power, is unconstrained by design.
- **Verified.** Current PuD command identities: DDR4_PuD
  `ACT, PREpb, PREab, RD, WR, RDA, WRA, REFab, ACT_PUD, ACT_PUD_OC, ACT_PUD_S, ACT_PUD_S_OC, N`
  (`dram/impl/DDR4_PuD.cpp:33`). DDR4_PuD_Movement, GDDR7_PuD and HBM3_PuD
  add `ACT_MOV, RD_MOV, WR_MOV` (`DDR4_PuD_Movement.cpp:36-55`,
  `GDDR7_PuD.cpp:41-65`; HBM3_PuD likewise). These are PRADA-style phase
  commands (A, A*, A_S, A_S*, N), not AAP/AP macro-commands. Any energy table
  must therefore be keyed on these phases or on request-level primitives,
  which is itself an open decision (§6).

---

## 2. External tool survey

| Tool | Input | Output | Standards | License / status | Library API | PuD extensibility |
|---|---|---|---|---|---|---|
| **DRAMPower** (tukl-msd), README says 6.3.1 | timestamped command stream (library `doCoreInterfaceCommand`) or CSV trace (CLI), optional data or toggle rates | core energy per bank and type (E_act, E_pre, E_bg_act/pre, E_RD/WR, refresh), interface/IO energy, `getWindowStats(t)` cumulative stats | DDR4, DDR5, LPDDR4, LPDDR5, LPDDR6, HBM2 (`src/DRAMPower/DRAMPower/standards/`); **no HBM3, no GDDR** | BSD-3 (`LICENSE.txt`); active (last commit 2026-08-19) | good: CMake FetchContent, C++ library | poor: fixed `enum class CmdType` (`command/CmdType.h:15-40`); per-standard core handlers switch on it (`standards/ddr4/DDR4Core.cpp:12-54`); one-row-per-bank state machine; no notion of mats or multiple rows |
| **Ayna / HBM-Power** (CMU-SAFARI, MICRO 2026) | DRAMPower-style command trace | per-pseudo-channel energy, average power; data-pattern and bank-variation aware | HBM2 (measured on 36 real chips), HBM3/HBM3E, HBM4 (scaled) | BSD-3; active (2026-10-14); fork of DRAMPower 5.4.1 (`docs/reference/changes-from-drampower.md`) | already ported into upstream Ramulator2 as a controller plugin (§1.2) | same limits as DRAMPower: PuD commands unmodelled |
| **VAMPIRE** (CMU-SAFARI, SIGMETRICS 2018) | DDR3 command trace with optional data | energy from measured, data-dependent, variation-aware currents | DDR3 only (`README.md`, "trace of DDR3 DRAM commands") | MIT; unmaintained (last commit 2019-03-01) | standalone executable | none for PuD; useful only as evidence that data-dependence matters |
| **DRAMsim3 power** (UMD) | in-simulator counters | per-rank energy by type, `average_power`, epoch statistics (`src/simple_stats.cc:60-75`) | DDR3/4, LPDDR4, GDDR5/5X/6, HBM/HBM2 configs | MIT; unmaintained (2021-04-05) | embedded in DRAMsim3, not a library | trivially extendable formula; same IDD idea as §1.1. `act_energy_inc = VDD·(IDD0·tRC − (IDD3N·tRAS + IDD2N·tRP))·devices` (`src/configuration.cc:203-204`). GDDR6/HBM2 IDD values in `configs/*.ini` have no stated provenance (**Unknown**). |
| **CACTI 7 / CACTI-3DD / CACTI-IO** (HP Labs) | circuit and technology parameters (node, page size, Ndwl/Ndbl, …) | per-access energies (activate, read, write, precharge), timing, area; TSV (3D) and off-chip IO models | generic commodity DRAM (`dram.cfg`, `ddr3.cfg`, `lpddr.cfg`, `3DDRAM_Samsung3D8Gb_extened.cfg`) | HP BSD-style; unmaintained (2017-06-19) | offline tool; not trace-driven | **the only surveyed tool that decomposes ACT into wordline/bitline/sense-amp parts**. In the 3D path, `activate_energy = RAS bus + (bitline + sense amp)·Ndwl` and precharge = `(bitline + BL-precharge/EQ driver)·Ndwl` (`uca.cc:543-558`). It can be re-parameterized for k wordlines, bitline charge sharing and a subset of mats, but it is not validated for those cases |
| **Rambus DRAM power model** (Vogelsang, MICRO 2010) | circuit and floorplan spreadsheet | per-operation energies | DDR2/3-era generic, later scaled | **Unknown** current public availability | spreadsheet | used by RowClone and Ambit (§4). FGDRAM/HPCA'17 (NVIDIA) built HBM/GDDR models on it |
| **Micron system-power calculators** (TN-41-01 DDR3, TN-40-07 DDR4; **Inferred**, not re-read) | IDD datasheet values and a usage profile (%ACT rate, %RD/WR, %idle) | average power per component | per Micron part | free spreadsheets | none | no command trace, no time resolution; these are the basis of the IDD decomposition DRAMPower uses |
| **gem5 DRAM power** | gem5 DRAM controller feeds libDRAMPower | per-rank energy per stats epoch | per gem5 DRAM interface | BSD | embedded | **Verified in MIMDRAM's gem5 fork:** `aapBank()` (`clones-energy/MIMDRAM/gem5/src/mem/dram_ctrl.cc:1076-1160`) issues no `powerlib.doCommand`, while ordinary ACT does (`:946`). gem5's DRAMPower statistics therefore omit PuD AAPs entirely |

Notes.

- **Verified.** DRAMPower's time resolution is cumulative. `getWindowStats(timestamp)`
  (`standards/ddr4/DDR4.h:54`) returns stats up to a timestamp. **Inferred:**
  windowed or peak power is possible by sampling at window boundaries and
  differencing, but only for commands DRAMPower understands.
- **Inferred.** None of the tools models GDDR7. For GDDR7 there is no
  public IDD source in this repository or in any surveyed tool, which is a
  data gap for every option (§6).
- **Verified (Ayna README).** Ayna's integration with "Ramulator 2.1" is the
  upstream plugin in §1.2. It is the most recent and best-validated HBM source
  and is already shaped as a Ramulator2 controller plugin.

---

## 3. What each target metric requires

Let `E = Σ_cmd N_cmd·E_cmd + Σ_state P_state·T_state (+ E_refresh + E_IO)`.

| Metric | Minimal requirement | Offline from existing stats? |
|---|---|---|
| Total energy | per-command counts, PuD counts weighted by activated rows and mats, plus background `P_bg × T_sim` | **Partly.** CommandCounter gives counts, but not mat widths. Background needs bank-active time, which no stat reports; it can be bracketed with all-active (IDD3N) and all-precharged (IDD2N) bounds. A small new stat (mat-weighted counts) would make it exact for event energy. |
| Energy efficiency (ops/J, FLOPS/J) | total energy and an operation count from the workload (GEMV/GEMM MACs, bit-serial op count) | **Yes**, once total energy exists. The definition of a "FLOP" for integer bit-serial GEMV/GEMM is an open decision. |
| Average power | `E / T_sim` (T from the memory-system cycle count) | **Yes**, with the same background caveat. |
| Peak power | energy per time window: concurrent ACT/PuD activations across banks, mats and chips within a window, plus background | **No.** It needs command timestamps with mat widths, binned in-simulator or by post-processing a trace enriched with mat widths. The current `CmdTraceRecorder` lacks MatRange (§1.3). |

Peak-power specifics (**Inferred**):

- IDD values are averages over IDD test loops (for example IDD0 over tRC).
  Per-cycle "instantaneous" power from an IDD model is not physically
  meaningful. Peak power must be defined over a window W. W ≈ tFAW (the JEDEC
  power-delivery window) or tRC are natural choices; 100 ns to 1 µs suits
  thermal or regulator studies. The choice of W is an open decision.
- Distributing each command's energy uniformly over its active interval
  (for example tRAS for ACT, the PRADA phase interval for `ACT_PUD_S*`)
  before binning avoids artefacts at bin edges.
- Supply limits (the VPP charge pump that boosts wordlines; the VDD
  delivery network) motivate tFAW/tRRD. Multi-row activation raises more
  wordlines per command, so VPP load per command grows with the number of
  rows. Because PuD ACTs bypass nFAW here (§1.3), a peak-power metric would
  report how far PuD concurrency exceeds conventional limits. Whether that
  should become a scheduling constraint is a separate open timing decision
  (it already appears in `pud-prada-commands-and-timing.md`).
- Reporting granularity (per chip, per rank or channel, per device or stack)
  matters. A MIMDRAM-style MatRange activates mats on specific chips
  (`MatSegment.chip`). Per-chip peak and per-channel peak can therefore differ.

---

## 4. Sources for per-PuD-command energy

### 4.1 Published numbers (verified in this investigation unless marked)

| Source | Number | Method |
|---|---|---|
| Ambit (Seshadri et al., MICRO 2017; arXiv:1905.09822 §7) | "activation energy increases by **22%** for each additional wordline raised"; DRAM+channel energy (nJ/KB), DDR3 → Ambit: not 93.7 → 1.6 (59.5×), and/or 137.9 → 3.2 (43.9×), nand/nor 137.9 → 4.0 (35.1×), xor/xnor 137.9 → 5.5 (25.1×) | "Rambus power model", DDR3-1333 |
| SIMDRAM (Hajinazar et al., ASPLOS 2021; arXiv:2105.12839) | reuses the +22%/extra row rule; CACTI for DRAM energy; 257× (CPU) and 31× (GPU) energy efficiency, 2.6× over Ambit | CACTI + Ambit rule; CPU via RAPL, GPU via nvml |
| MIMDRAM (Oliveira et al., HPCA 2024; arXiv:2402.19080) | "We use CACTI to evaluate MIMDRAM and SIMDRAM energy"; +22% per extra simultaneous row; 14.3× SIMDRAM, 30.6× CPU and 6.8× GPU energy efficiency (perf/W). **No per-command energy for mat-level activation, GB-MOV or LC-MOV appears in the read text.** | CACTI + Ambit rule |
| RowClone (Seshadri et al., MICRO 2013; arXiv:1805.03502 Table 1) | 4 KB copy: baseline 3.6 µJ; FPM 0.04 µJ (74.4×); inter-bank PSM 1.1 µJ (3.2×); intra-bank PSM 2.5 µJ (1.5×) | DRAM + channel energy only; the read text does not name the model (**Inferred:** the Rambus model, as in Ambit) |
| FGDRAM (O'Connor et al., MICRO 2017, Table 3) | HBM2 **row activation 909 pJ** (1 KB row, 16 mats; **Inferred** ≈ 57 pJ per mat); pre-GSA data movement 1.51 pJ/b; post-GSA 1.17 pJ/b; I/O 0.80 pJ/b (50% toggle); ≈ 3.97 pJ/bit per access; average activation 1.21 pJ/bit | floorplan model based on Vogelsang/Rambus |
| Yüksel et al., "Simultaneous Many-Row Activation in Off-the-Shelf DRAM Chips", DSN 2024 (arXiv:2405.06081 §4) | measured: **32-row simultaneous activation power is 21.19% lower than REF power** (REF is the most power-hungry standard operation); one DDR4 module; absolute values only in Fig. 5 | real-chip measurement (DRAM Bender) |
| PULSAR (arXiv:2312.02880) | no energy numbers; SPICE using the Rambus 55 nm model scaled to 22 nm, applied to bitline deviation only | SPICE |
| FCDRAM (arXiv:2402.18736) | no energy or power evaluation in the read text | — |
| Ayna (MICRO 2026) | measured HBM2-1200 IDDs (e.g. IDD0 28.544 mA, IDD3N1 12.394 mA, IDD4R 202.769 mA, IDD5B 66.331 mA per pseudo-channel; upstream `python/ramulator/power/ayna.py`) | 36 real HBM2 chips |
| PRADA (Shin et al., ICCAD 2024; the timing source of this repo's PuD commands) | **Unknown.** The repository references contain no PRADA energy numbers | — |

### 4.2 Derivation approaches (all candidates; none is decided)

1. **IDD0 decomposition per conventional ACT+PRE** (DRAMPower/DRAMsim3
   style), then scaled per PuD command:
   `E_ACT+PRE = VDD·(IDD0·tRC − IDD3N·tRAS − IDD2N·tRP) (+ VPP·IPP terms)`.
   Datasheet-based and citable for DDR4 and HBM3 (via Ayna). It does not
   model multi-row effects.
2. **Ambit/SIMDRAM/MIMDRAM rule**: `E(k rows) = E_ACT·(1 + 0.22·(k−1))`.
   This is the de-facto standard in this paper line, so reviewers will
   recognize it. It is DDR3-era and not re-derived for DDR4, HBM3 or GDDR7.
   It says nothing about mat subsets or `N`.
3. **Mat-proportional scaling for MIMDRAM-style partial activation**:
   `E ≈ E_periph + (E_ACT − E_periph)·(mats_active / mats_per_row)`. Here
   `E_periph` (row decoder, RAS bus) does not scale with mats. CACTI's split
   (`uca.cc:549-550`: RAS bus vs `(bitline+SA)·Ndwl`) or FGDRAM's
   ≈57 pJ/mat (HBM2) can parameterize it. **Inferred** as plausible; this is
   a modeling choice.
4. **CACTI re-parameterization** for k wordlines, charge sharing on k cells,
   and a subset of mats. This is more physical than a flat 22%, but CACTI is
   not validated for multi-row activation, and MIMDRAM already uses it.
5. **SPICE** (Rambus 55 nm model as in PULSAR, or PTM) for TRA/A_S/N phases.
   This is the most defensible for novel phases such as PRADA `N`
   (BL/BL-bar precharge, charge sharing, sensing), but it takes the most
   effort and needs circuit expertise.
6. **Measurement-anchored sanity bound**: the DSN 2024 result (32-row
   activation draws less power than REF) gives an upper-bound check on
   whatever per-row scaling is chosen.

Movement commands (`ACT_MOV/RD_MOV/WR_MOV`, LC/GB): no PuD-specific energy
source was found. **Inferred** candidates are the FGDRAM pre-GSA data
movement energy per bit (HBM2) and CACTI's subarray-out-driver and bus
energies. This is an open decision.

---

## 5. Integration architectures

### A. Offline analytical model on simulator outputs

Python post-processing of `CommandCounter` CSVs, simulated cycles and
workload operation counts, using a per-standard parameter table
(`E_cmd`, `P_bg`).

- Metrics: total energy, ops/J and average power. **No peak power.**
  Background is bracketed or approximated.
- Small gaps: mat-weighted PuD counts (CommandCounter has no MatRange);
  bank-active time.
- Effort: low (days). Multi-standard: easy (tables only). Maintainability:
  high; no C++ change, or one small counter extension.
- Paper defensibility: acceptable for first-order energy efficiency, which
  matches what SIMDRAM/MIMDRAM report. It is weak for any power claim.

### B. In-simulator PuD-aware energy plugin (own energy table)

A new `IControllerPlugin` (with `IPowerModel` if upstream's interface is
merged), structured like upstream `Ayna`:

- `on_issue` records `{tick, command, chip/mat width, rows}`, using
  `describe_pud_occurrence` for PuD occurrences (§1.3);
- `post_schedule` advances per-bank state (closed/open/PuD-busy) and
  accumulates event energy;
- background is integrated from bank state;
- energy is binned into windows of W cycles, with a running maximum for peak
  power (optionally a sliding window and per-chip or per-channel scope);
- stats report energy by category (conventional ACT/PRE/RD/WR/REF, PuD by
  command, movement, background), average power, peak power over W, and an
  optional power-trace CSV;
- per-standard parameter sets cover DDR4 (datasheet IDD/IPP), HBM3 (Ayna
  currents) and GDDR7 (source unknown), plus a PuD energy table keyed by
  command (or request primitive) and mat count.

- Metrics: all four. Fidelity: as good as the energy table; the conventional
  part can match DRAMPower/Ayna formulas.
- Effort: moderate (≈ 600–1000 lines of C++ plus Python config and tests).
  Multi-standard: yes. Maintainability: good. It uses the stable plugin
  interface already exercised by the PuD issue path; no Device changes are
  needed. Optionally merge upstream's 50-line `NodeExtension` API from
  `c6c7a5d`.
- Paper defensibility: good if the conventional-command subset is validated
  against DRAMPower (DDR4) or Ayna (HBM3) on a non-PuD workload and the PuD
  table is sourced (§4).

### C. Command trace → extended DRAMPower (or Ayna) offline

Enrich `CmdTraceRecorder` with mat width and rows. Fork DRAMPower 6.x or Ayna
and add PuD `CmdType`s plus handlers in each standard core.

- Metrics: all four, with peak via `getWindowStats` sampling.
- Fit problems (**Verified**): no GDDR at all; no HBM3 in mainline DRAMPower
  (only in the Ayna fork); fixed CmdType enum and per-standard handlers;
  one-open-row bank model with no mats.
- Effort: high. It means forking an external tool and keeping it in sync.
  Traces are large for GEMM. The PuD energy itself still comes from a
  project table, so DRAMPower adds no evidence for PuD commands.
- Defensibility: the "DRAMPower" name helps for conventional commands only.

### D. Hybrid: plugin for PuD and background, upstream Ayna or DRAMPower for conventional commands

Merge upstream Ayna for HBM conventional commands (and optionally link the
DRAMPower library for DDR4). Add a PuD plugin that charges PuD event energy
and feeds the library proxy ACT/PRE intervals, so the library's background
state sees PuD-busy banks.

- Pros: a citable model for conventional traffic.
- Cons: two state machines that must agree. Proxy commands distort the
  library's ACT counts unless subtracted. GDDR7 is still uncovered. Peak
  still needs plugin-side binning.
- Effort: highest. Defensibility: highest for the conventional share, the
  same for the PuD share.

### Recommendation (for the user to decide; not a decision)

**B, delivered after a quick A**, and used to validate B:

1. A gives first-order energy-efficiency numbers immediately and serves as
   the oracle for B's totals.
2. B is the only option that delivers peak power for all three standards
   without forking external tools. It fits the existing, already-PuD-aware
   plugin hook, and its architecture mirrors what upstream Ramulator2 itself
   chose for Ayna.
3. For defensibility, B's conventional formulas should reproduce DRAMPower
   (DDR4) and Ayna (HBM3) on non-PuD traces. B can use their equations, both
   BSD-3, with attribution. The PuD table should cite §4 sources.
4. Merging upstream `c6c7a5d` (or only its `NodeExtension` and `IPowerModel`
   pieces) is optional and independent. It gives HBM3 conventional energy
   for free, but `HBM3_PuD` would need a characterization mapping and PuD
   commands would still be unmodelled.

---

## 6. Open decisions (for the user)

1. **Energy scope:** DRAM core only, core plus I/O/interface, or also the
   controller/host side; and whether refresh energy is included.
2. **Efficiency metric:** what counts as an operation or "FLOP" for integer
   bit-serial GEMV/GEMM (MACs, element ops, bit ops); normalization per
   channel, device or system.
3. **Energy-table key:** per PRADA phase command (`ACT_PUD*`, `N`) or per
   request-level primitive (RowCopy/TRA/5RA/NOT) calibrated to a published
   aggregate.
4. **Per-PuD-command energy source** (§4.2 options 1–6), per standard,
   including mat-subset scaling and the energy of `N`.
5. **Movement energy** (`ACT_MOV/RD_MOV/WR_MOV`, LC/GB): source and formula.
6. **Background accounting** while a bank or mat range is PuD-busy (counts
   as an active bank? a fraction by mats?).
7. **Peak-power definition:** window W, sliding or fixed, and scope (chip,
   channel or device). Whether peak should become a scheduling constraint
   is linked to the existing open nFAW/activation-current issue in
   `pud-prada-commands-and-timing.md`.
8. **GDDR7 currents:** no source in the repository or in any surveyed tool.
   Needs a user-supplied datasheet, vendor data, or an explicit
   scaling assumption.
9. Whether to merge upstream `c6c7a5d` (Ayna plus `NodeExtension`/`IPowerModel`).
10. Architecture choice (A/B/C/D).

## 7. Sources consulted

- Repository: files cited inline; `git show 38c51d4^`, `git show c6c7a5d`.
- Clones (shallow, read-only): DRAMPower `a2068bc`, HBM-Power `61aada9`,
  VAMPIRE `012b079`, DRAMsim3 `2981759`, CACTI `1ffd8df`, MIMDRAM `23495f1`,
  DRAM-Bender (not used).
- Papers (text read via arXiv/ar5iv or PDF text extraction): Ambit
  arXiv:1905.09822; SIMDRAM arXiv:2105.12839; MIMDRAM arXiv:2402.19080;
  FCDRAM arXiv:2402.18736; RowClone arXiv:1805.03502; PULSAR arXiv:2312.02880;
  Yüksel et al. DSN 2024 arXiv:2405.06081; FGDRAM MICRO 2017 (NVIDIA PDF).
  The Chatterjee HPCA 2017 GDDR5 energy breakdown was not extracted
  (**Unknown**). The Vogelsang MICRO 2010 and Micron TN numbers were not
  re-read (**Inferred**).

---

## 8. Addendum (same day): DDR4 + PAGE-style SALP scope, concrete constants

The scope was updated after §§1–7 were written:

- MIMDRAM mat-level parallelism is dropped. The new focus is PuD without
  DRAM circuit changes, full-row operations, a single DDR4-2400 DIMM and a
  CPU host.
- PAGE-style SALP is added: same-offset rows activated simultaneously in
  several subarrays. Energy as a function of the number of simultaneously
  activated subarrays, and the resulting peak power, are now first-class
  requirements.
- The user delegated the choice of energy sources ("find it however you can").

Mat-fraction scaling (§4.2 option 3) is therefore secondary.

This section gives concrete candidate constants. They remain a
**recommendation**, not a decision. Paper texts were read from
`/workspaces/ramulator2-PuD/Papers/` (PDF text extracted with pypdf). The
Micron datasheet was downloaded into that folder as
`Micron_8Gb_DDR4_SDRAM_datasheet.pdf` (8Gb x4/x8/x16 DDR4, Rev. L 9/17).

### 8.1 What the newly supplied papers say about energy (Verified)

- **PAGE** (He et al., DAC'26, `3770743.3803970.pdf`):
  - Method: "Energy is analyzed based on gem5 output trace using the
    modified DRAMPower with customized power model for PUD … For
    confidentiality reasons, the details of power model and mat size are not
    disclosed." The evaluation is §5.1, Table 1: DDR4-based, 16 banks/chip,
    tRAS 32 ns, tRP 14 ns, an SK hynix DIMM on an FPGA.
  - "Activating multiple rows of SAs has only a minor impact on energy
    efficiency, as both power and throughput scale almost linearly."
  - "Mat-level parallelism could increase the current load on DRAM core power
    supply … activating 1/2/4/8/16 mats can be configured" (§4.1).
  - **No constants are usable** from PAGE. Its qualitative claim is linear
    power scaling with activated "rows of mats".
- **PRADA** (Shin et al., ICCAD'24): no energy model or constants are
  disclosed. It uses an "in-house simulator" (§6.3) and only reports relative
  energy (e.g. 8-bit ADD −63%/−21% vs Ambit/SIMDRAM). Its SPICE work
  (sub-20 nm vendor technology) reports only latency (tOC = 5 ns,
  tN = 35 ns). §5.6 argues that PuD activations are free from tRRD/tFAW
  because they carry no RD/WR, citing ORGR. This is the source of the
  repository's nFAW exclusion and a direct reason to *measure* peak power
  rather than assume it is bounded.
- **SIMDRAM** (§6), **MIMDRAM** (§7) and **PipeDRAM** (§6): "We use CACTI …,
  where we take into account that each additional simultaneous row
  activation increases energy consumption by 22%." None publishes per-command
  constants in the text.
- **PipeDRAM artifact** (`clones-energy/PipeDRAM`, `3844b6b`, 2026-10-30;
  "Analytical DRAM latency/energy model with fixed submitted parameters"):
  - `pud_simulator/presets.py:37-38`: `e_AAP = e_AP = 0.871 nJ`
    ("full-row activation", 8 KB row, DDR4-2400).
  - `pud_simulator/config.py:44-45`: SIMDRAM-table defaults
    `e_AAP = 2.21 nJ`, `e_AP = 1.52 nJ ("+22% for TRA")`.
  - `e_LISA = 57.6 nJ` (LISA DDR3 90 nJ × (1.2/1.5)²).
  - `plotting/plot_transposition_reuse.py:94`: DDR4-2400
    `E_ACT_PRE = 10.74 nJ`, `E_COL_RD = 4.50`, `E_COL_WR = 3.99`,
    `E_IO = 5.79 nJ` per cache-line access.
  - Provenance of these constants is **Unknown**: no derivation is given.
    The two parameter sets are mutually inconsistent: e_AP < e_AAP in one
    set, e_AP = e_AAP in the other. Do not adopt them as authority.
    They are useful only as an order-of-magnitude cross-check.
- **SALP** (Kim et al., ISCA'12, PDF in `Papers/`), the key source for
  multi-subarray scaling:
  - §6.3: the "subarray core's power is the sum of the wordline and
    row-buffer power during activation". The non-core part of an ACT is
    49.6% of ACT power, estimated with the Rambus model and the Micron
    calculator.
  - §6.2: each extra activated subarray adds at most
    `(IDD3N − IDD2N)·VDD / #banks` of static power.
  - §5.3: MASA "must still obey timing constraints such as tFAW and tRRD".
- **HiRA** (MICRO'22, §5.2): each activation inside a HiRA operation counts
  toward tFAW, "to ensure … within the power budget of a DRAM rank".
- **SiMRA** (DSN'24, §4, Fig. 5): power was measured on one module, on a
  40–60 mW axis, for 2–32 simultaneously activated rows. It is compared with
  ACT+PRE, RD, WR and REF loops. 32-row activation power is 21.19% below REF.
  VPP was the varied rail. Absolute per-command values are in the figure
  only (extended version cited).

### 8.2 Concrete DDR4-2400 baseline constants (recommended source: Micron 8Gb datasheet IDD limits)

The repository configuration is `DDR4_8Gb_x8` + `DDR4_2400R`
(`python/ramulator/dram/ddr4.py:171,191`; nRC 55, nRAS 39, nRP 16, tCK 0.833 ns,
nFAW 26 (x8), nRFC = ceil(360 ns/tCK), nREFI 9364; `ddr4.py:126-158`).

Recommended source: Micron 8Gb DDR4 datasheet, Table 152 (Die Rev. H, the
newest non-preliminary die in the document), x8, DDR4-2400, VDD 1.2 V,
VPP 2.5 V. **Verified values:** IDD0 55, IPP0 3, IDD2N 39, IDD3N 47,
IPP3N 4.5, IDD4R 147, IDD4W 181, IDD5R 49 (REF every nREFI), IPP5R 5.5,
IDD7 228, IPP7 16 mA.

For comparison, Table 147 (Die Rev. A, DDR4-2400) gives IDD0 60, IDD2N 50,
IDD3N 55, IDD4R x4 145. These match the old Ramulator2 `Default` preset
(§1.1) for IDD0/IDD2N/IDD3N/IDD4R/IPP0/IPP3N. That provenance is
**Inferred**; IDD5B 362 in the old preset does not appear in this datasheet.

Derived per x8 chip (DRAMsim3/DRAMPower IDD decomposition,
`DRAMsim3/src/configuration.cc:203-213`). The arithmetic is mine, from the
verified inputs:

| Quantity | Formula | Rev. H value | Rev. A value |
|---|---|---|---|
| `E_ACT+PRE` (one 1 KB row/chip, VDD) | `VDD·(IDD0·tRC − IDD3N·tRAS − IDD2N·tRP)` | **0.568 nJ/chip** → **4.54 nJ per 8 KB DIMM row** (8 chips) | 0.355 nJ/chip (2.84 nJ/row) |
| VPP part of ACT | `VPP·(IPP0·tRC − IPP3N·(tRAS+tRP))` | negative (IPP3N > IPP0 in max limits) → set to 0 | 0 |
| `E_RD` / `E_WR` per BL8 burst, per chip | `VDD·(IDD4R/W − IDD3N)·nBL·tCK` | 0.400 / 0.536 nJ | 0.380 / 0.420 nJ |
| Precharged / active background | `VDD·IDD2N`; `VDD·IDD3N + VPP·IPP3N` | 46.8 / 67.7 mW/chip (0.37 / 0.54 W/DIMM) | 60.0 / 73.5 mW/chip |
| Refresh, per REF (per tREFI) | `VDD·(IDD5R − IDD2N)·tREFI` | 93.6 nJ/chip | 131 nJ/chip |
| Datasheet activity envelope | `VDD·IDD7 + VPP·IPP7` (bank-interleaved RD at the tRRD/tFAW-limited ACT rate) | 314 mW/chip → **2.51 W/DIMM** | 284 mW/chip |
| tFAW activation-power envelope | `4·E_ACT / tFAW` (tFAW = 26·tCK = 21.66 ns) | 105 mW/chip → **0.84 W/DIMM** above background | — |

Caveats (**Verified** facts, **Inferred** consequences):

- These are datasheet *maximum limits* rather than typical currents.
  VAMPIRE (SIGMETRICS'18) showed real currents are often much lower and vary
  by vendor. Values also differ by die revision: the Rev. A to Rev. H spread
  for E_ACT is 1.6×.
- The decomposition cannot attribute VPP (wordline-pump) energy to ACT,
  because IPP3N ≥ IPP0 in the limits.
- I/O and termination energy is not included (DRAMPower's interface model or
  Micron TN-40-07 would be needed). The TN-40-07 PDF download failed (bot
  wall), so it is **not** in `Papers/`.
- Cross-checks: the FGDRAM HBM2 activation is 909 pJ per 1 KB row (§4.1),
  and PipeDRAM's artifact uses 0.871 nJ per "full-row activation". Both are
  the same order of magnitude as 0.57 nJ per 1 KB chip-row.

### 8.3 Candidate PuD energy formulas for the repo's commands (recommendation; decision required)

The commands are PRADA phases (§1.3). The proposed rule is literature-standard
and keeps each assumption explicit:

- One sensing event with its precharge costs one `E_ACT+PRE`.
- Each additional raised wordline adds `0.22·E_ACT+PRE` (Ambit/SIMDRAM/
  MIMDRAM/PipeDRAM rule).
- `ACT_PUD_OC` / `ACT_PUD` raise wordlines without sensing.
- `ACT_PUD_S` / `ACT_PUD_S_OC` sense.
- `N` (BL/BL-bar precharge, charge sharing, re-sensing) is an extra
  sense-and-precharge on the subarray core only.

With `E = 0.568 nJ/chip` (×8 per DIMM-wide full row):

| Primitive (PRADA sequence) | Rule | E per chip | E per 8 KB DIMM row |
|---|---|---|---|
| RowCopy (A_S*, A, P) | 1 sense, 2 wordlines: 1.22·E | 0.693 nJ | 5.54 nJ |
| TRA / MAJ3 (A*, A, A_S, P) | 1 sense, 3 wordlines: 1.44·E | 0.818 nJ | 6.54 nJ |
| 5RA / MAJ5 | 1 sense, 5 wordlines: 1.88·E | 1.067 nJ | 8.54 nJ |
| NOT (A_S*, N, P) | 1 sense + N. Option (a): N = subarray core only, 0.504·E (SALP split) → 1.504·E. Option (b), conservative: N = full E → 2·E | 0.854 / 1.136 nJ | 6.83 / 9.08 nJ |
| Each extra RowCopy destination | +0.22·E | +0.125 nJ | +1.0 nJ |

Offset cancellation (tOC) energy, the energy of `N`'s internal phases, and the
validity of 22% for sub-20 nm DDR4 have **no source**. They are gaps (§8.5).
Per-phase attribution matters only for time-resolved power. For that, charge
each primitive's energy over its phase intervals: wordline increments at the
`ACT_PUD*` issue, and the sense/precharge share at `ACT_PUD_S*`, `N` and `PRE`.

**SALP / PAGE-style k-subarray simultaneous activation** (same offset rows
in k subarrays of one bank, one command), two candidates:

- (S1) **SALP periphery/core split** (Kim et al. ISCA'12 §6.3):
  `E(k) = E_prim·(0.496 + 0.504·k)`. The row decoder, global wires and
  control are shared; the wordline and local row buffer scale with k.
  Rev. H full-row ACT+PRE per chip gives k = 2/4/8/16/32 →
  0.85/1.43/2.57/4.86/9.44 nJ.
- (S2) **Linear** `E(k) = k·E_prim` (an upper bound; consistent with PAGE's
  "power and throughput scale almost linearly"). k = 32 → 18.2 nJ/chip.

Background adds `(IDD3N − IDD2N)·VDD/16 = 0.6 mW` per extra open subarray
row buffer per chip (SALP §6.2 method on Rev. H values). This is negligible
next to the dynamic terms.

**Recommendation:** use S1 as the primary model and S2 as a sensitivity
upper bound. Report both, because neither is measured for DDR4 PuD.

### 8.4 Peak power: concrete recommendation

- Bin energy in a window **W = tFAW = 26 CK (21.66 ns)**. This is the JEDEC
  window that encodes the rank's activation power budget. Also report
  W = tRC (55 CK) and W = 1 µs, the regulator and thermal scale.
  Report per DIMM (rank) and per chip. With full-row operation all 8 chips
  act in lockstep, so per chip = per DIMM / 8.
- Report two reference envelopes alongside the peak:
  1. the **tFAW envelope**: 4·E_ACT per tFAW ≈ 0.84 W/DIMM dynamic, plus
     0.54 W active background;
  2. the **IDD7 envelope**: about 2.5 W/DIMM.
  The SiMRA observation (32-row activation < REF power) is a measured sanity
  anchor.
- **Inferred:** k-subarray SALP PuD across 16 banks without nFAW
  participation can exceed the tFAW envelope by large factors. For example,
  one TRA with k = 8 in 4 banks within one tFAW gives
  ≈ 4·(0.496 + 0.504·8)·0.818 nJ / 21.66 ns ≈ 0.68 W/chip, about 6.5× the
  per-chip tFAW envelope.
  Whether peak power must also *constrain* scheduling remains the existing
  open nFAW/activation-current question (`pud-prada-commands-and-timing.md`
  open issues). Measuring it first is decision-neutral.

### 8.5 What is still missing (no source found)

1. A DDR4 (sub-20 nm) re-derivation of the +22%/wordline rule. All sources
   trace back to Ambit's DDR3-1333 Rambus-model analysis.
2. The energy of PRADA's `N` and of offset cancellation (A*, A_S*). PRADA
   discloses no energy model.
3. Measured or modeled energy for k-subarray simultaneous activation in
   DDR4. SALP's 49.6% split is DDR3-era, 55 nm, Rambus model. PAGE's model
   is confidential.
4. Wordline-pump (VPP/IPP) energy per raised wordline. Datasheet limits
   cannot isolate it. SiMRA's measured Fig. 5 (absolute mW) or its extended
   version would be the best available source if its numbers can be read.
5. Typical (not max) DDR4 currents for the specific SK hynix/Micron parts
   used by PAGE/SiMRA, and I/O energy (Micron TN-40-07, not retrieved).

### 8.6 Effect on the architecture recommendation

The recommendation in §5 is unchanged and strengthened. Peak power now needs
per-command timestamps × k (subarrays) × rows, binned at tFAW scale. Only
option B, the in-simulator plugin, delivers that. For DDR4-only scope, option
C's DRAMPower DDR4 standard could cross-check the conventional part. It
still cannot express k-subarray PuD commands without forking it
(`CmdType.h:15-40`).

Two things change with the new scope:

- The plugin's PuD energy key is `(primitive or phase, k subarrays, raised
  rows)`, not MatRange width.
- §6 open decisions 4 (PuD energy source) and 7 (peak window) can be
  pre-filled with the §8.2–8.4 proposals for user approval.
