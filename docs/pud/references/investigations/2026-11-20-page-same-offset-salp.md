# PAGE (DAC'26) same-offset multi-subarray activation and its relation to SALP

This investigation records what the PAGE paper (DAC 2026) proposes for
"mat-level parallelism", how it relates to subarray-level parallelism (SALP)
and real-chip multi-row/multi-subarray activation studies, and what this
simulator would need in order to model it. It was written because the project
is reconsidering SALP (2026-11-20) for GEMV/GEMM "without DRAM circuit
changes". It does **not** adopt PAGE, choose a parallelism degree, a timing
rule, or an energy/power model; those remain project decisions (section 6).

Labels:

- **Verified (paper)**: stated in the cited paper section, figure, or page.
- **Verified (code/doc)**: read in the cited source file or project document.
- **Inferred**: follows from verified facts plus reasoning that is given.
- **Unknown**: not stated in any source inspected.

## 0. Sources inspected

All PDFs are in `Papers/` at the repository root. Page numbers are the PDF
page index (1-based).

| Paper | File in `Papers/` | Obtained |
|---|---|---|
| **PAGE**: He, Byun, Lee, Lim, Ji, Choi, Kim, Seo, "PAGE: Processing-Using-DRAM Architecture-Circuits Co-Optimization for Efficient Acceleration of General Matrix-Vector Multiplication", DAC'26 (Cornell Tech + SK hynix America), 7 pages | `3770743.3803970.pdf` (user-supplied ACM DL PDF) | Full text and figures read |
| SALP: Kim et al., ISCA'12 | `Kim et al. - 2012 - SALP ... (ISCA12).pdf` | Downloaded (author page) |
| SiMRA: Yüksel et al., DSN'24 | `Yuksel et al. - 2024 - SiMRA ... (DSN24, arXiv 2405.06081).pdf` | Downloaded (arXiv) |
| FCDRAM: Yüksel et al., HPCA'24 | `Yuksel et al. - 2024 - FCDRAM ... (HPCA24, arXiv 2402.18736).pdf` | Downloaded (arXiv) |
| HiRA: Yağlıkçı et al., MICRO'22 | `Yaglikci et al. - 2022 - HiRA ... (MICRO22, arXiv 2209.10198).pdf` | Downloaded (arXiv) |
| MIMDRAM: Oliveira et al., HPCA'24 | `2402.19080v2.pdf` | User-supplied |
| PRADA: Shin et al., ICCAD'24 | `Shin et al. - 2024 - ...pdf` | User-supplied |

No public code artifact for PAGE was found (web search on 2026-11-20 for the
title, "DAC 2026", and the technique returned nothing; the paper itself names
no repository). PAGE states that "the details of power model and mat size are
not disclosed" for confidentiality (§5.1, p.5).

## 1. PAGE: what it is

**Verified (paper).** PAGE is a GEMV-only PuD design for LLM decoding. The
host xPU runs GEMM and non-linear ops; GEMV is offloaded; "only activation and
output vectors move between xPU and DRAM" (§4, p.3, Fig. 3). It has four
optimizations (Abstract, p.1; Fig. 3, p.3):

1. mat-level parallelism that activates multiple consecutive mats (§4.1);
2. AP-based row copy (§4.2);
3. inversion-enabled sense amplifier, I-SA (§4.3);
4. adaptive adder-tree accumulation (§4.4).

It also changes the GEMV data mapping: weights are stored in the array and
input activations are **not** stored in the array. They sit in a per-bank
"global activation buffer" and drive the local wordline decoder (§4.1, p.3,
Fig. 4(a)). That is part of the same §4.1 mechanism (section 1.2 below).

Its baseline (§3, pp.2–3) is a "no hardware modification" COTS PuD scheme
(AAP row copy + AP MAJ, NOT via cross-subarray copies between two subarrays),
validated on an FPGA + SK hynix DIMM with DRAM Bender (§5.1, p.5, Fig. 9).
Sections 4.1–4.4 are the circuit-modified design, evaluated with TSMC 16 nm
circuit simulation and a gem5-based in-house simulator (§5.1, p.5).

### 1.1 Terminology: PAGE "mat" vs. "row of mats" vs. subarray

- **Verified (paper).** PAGE Fig. 1(c) (p.1) draws a bank as a 2-D grid of
  mats. A "Global WL Decoder" on the left drives each horizontal row of mats.
  Each row of mats has its own SA stripe and a DEC per mat.
- **Verified (paper).** The text says the conventional global WL decoder
  "activates only one **row of mat** out of the entire DRAM bank" (§4.1,
  p.3). The evaluation says "16 **rows of mats** across 16 banks" and
  "activating multiple **rows of SAs**" (§5.3.2, p.6). The activation buffer
  stores "activation vectors for up to 16 **rows of mats**" (§5.2.1, p.5).
- **Verified (paper, SALP).** SALP defines a subarray as a "row of tiles"
  (tiles = mats) that share global wordlines, a local row buffer, and a
  subarray row decoder, and are activated in lockstep (SALP §2.3, pp.3–4,
  Fig. 5, footnote 4).
- **Inferred.** PAGE's "activate 2^mode consecutive mats" means activating
  2^mode consecutive **rows of mats**, i.e., 2^mode consecutive **subarrays**
  (in SALP's terms) of one bank, at the same local row address. The user's
  reading (that PAGE's "mat-level parallelism" is a form of subarray-level
  parallelism) is consistent with PAGE's own wording in §4.1, §5.2.1 and
  §5.3.2. The abstract's "multiple consecutive mats" and the label "Top Mat
  Decoder" (Fig. 4(b)) use "mat" loosely. It is **not** MIMDRAM-style mat
  selection *within* one subarray. The exception is the input-mapping
  mechanism in 1.2, which may be per mat (see Unknown there).

### 1.2 Mechanism of same-offset multi-subarray activation (§4.1, p.3; Fig. 4(b))

- **Verified (paper).** The row decoder is changed into a "hierarchical ACT
  decoder" (Fig. 3) with a **Top Mat Decoder** and per-mat **Local WL
  Decoders** (Fig. 4).
- **Verified (paper).** Inputs to the top mat decoder: `Addr_top` and
  `Mode<2:0>`. Output: `Mat_EN<i> = 1 if i ∈ [Addr_top, Addr_top + 2^Mode)`
  (Fig. 4(b)). "Instead of enabling only one mat based on mat address
  Addr_top, the proposed top mat decoder activates 2^mode consecutive mats
  (mode ∈ {0,1,2,3,4}), and the local decoders of 2^mode consecutive mats
  will activate the same row (Addr_local)" (§4.1, p.3).
- **Verified (paper).** Data-layout constraint: "The GEMV weight matrix will
  be evenly mapped to activated mats to ensure Addr_local can be shared for
  all local WL decoders" (§4.1, p.3).
- **Verified (paper).** Input-driven row choice: each local WL decoder gets a
  2:1 address mux between `Addr_local` (a weight row) and `Addr_0` (a zero
  row), selected by bit `A<i>` from the global activation buffer. If
  `A<i>=1` the weight row is copied into a compute row, otherwise the zero
  row is copied. This implements the bit-wise AND of input bit and weight
  as one row copy (§4.1, p.3; Fig. 4(a)).
- **Verified (paper).** The activation buffer is part of the DRAM address
  space and is written with standard write commands (§4.1, p.3, citing AiM).
  It is 8 Kb per bank, "for up to 16 rows of mats" (§5.2.1, p.5).
- **Verified (paper).** Hardware cost: the hierarchical WL decoder is 35,831
  µm² in TSMC 16 nm, **1.4 % over the conventional one-hot decoder**, from
  "the additional enable logic in the top-level decoder and the address
  multiplexer in the local decoders"; the activation buffer is 2,172 µm²
  (§5.2.1, p.5).
- **Inferred.** Because each local decoder may choose `Addr_local` or
  `Addr_0` from its own activation bit, the row opened in each activated
  mat/subarray is "same offset" only in the sense of the shared
  `Addr_local`/`Addr_0` pair; the actual row differs per decoder with the
  data. Plain same-offset activation (no activation buffer) would be the
  special case where all decoders select `Addr_local`.
- **Unknown.** (a) Whether `A<i>` is per mat (column slice) or per row of
  mats (subarray). Fig. 4(a) draws one local decoder per mat, but the text
  does not say how input index *i* maps to mats/subarrays. (b) How `Mode` and
  `Addr_top` are delivered (new command, address bits, mode register). (c)
  Mat size and number of subarrays per bank (withheld, §5.1, p.5).
- **Unknown.** Whether `Addr_top` must be aligned to 2^mode. Fig. 4(b) gives
  only the range formula.

### 1.3 What circuit changes PAGE needs

**Verified (paper).** PAGE describes its changes as "minor modifications to
mat peripherals and DRAM command sequences" (§4, p.3). Mat-level parallelism
is "a minor modification to the DRAM row-decoder design" (§4.1, p.3).

| PAGE feature | DRAM change | Source |
|---|---|---|
| Mat-level (multi-subarray) parallelism | **Yes**: top-mat-decoder enable logic, 1.4 % decoder area | §4.1 p.3, §5.2.1 p.5 |
| Input broadcast via WL (activation buffer) | **Yes**: 8 Kb buffer per bank + address mux in each local decoder | §4.1 p.3, §5.2.1 p.5 |
| AP-based row copy (PRE* precharges dst cell to VDD/2) | Fig. 5 says "Without Modification" and §4.2 says it uses "the existing pre-charge circuit ... without circuit modification"; the Conclusion says "minor control-signal modifications" (p.6) | §4.2 p.3–4, Fig. 5, §6 |
| I-SA (NOT in one AP) | **Yes**: a new SA design with switches SW1–SW4 (same 9-transistor count as a conventional SA, 2 fewer than PRADA's m-SA) | §4.3 p.4, Fig. 6 |
| Adaptive adder-tree accumulation | No (command-level only) | §4.4 p.4 |

**Inferred (important for the current research step).** PAGE's
same-offset multi-subarray activation is **not** a no-circuit-change
technique. On a stock decoder, the global WL decoder enables exactly one row
of mats per ACT (PAGE's own statement, §4.1). PAGE adds enable logic to raise
2^mode of them at once. If the project's constraint is "no DRAM circuit
changes", adopting PAGE-style SALP is a departure from that constraint, though
a smaller one (decoder enable logic) than MIMDRAM's mat isolation plus
LC/GB movement. This is a decision for the user (section 6, D0).

### 1.4 Command sequence and timing

- **Verified (paper).** All PuD work is expressed as AP (ACT–PRE with short
  t1/t2, MAJ) and AAP (ACT–PRE(tRPV)–ACT, row copy) sequences (§3, p.2,
  Fig. 2(a)(b)). PAGE replaces AAP copies by an AP copy (PRE* then
  ACT–PRE–ACT, Fig. 5(b)).
- **Verified (paper).** Table 1 (p.5) timing: tRAS_short = 6 ns (first ACT of
  AAP only), tRAS = 32 ns, tRP = 14 ns, tRPV = 1.5 ns. Single DDR4 x8 chip,
  16 banks, bank = 32768 rows × 8192 columns.
- **Verified (paper).** The MAC latency in APs for PAGE (without mat
  parallelism) is `d × {n + 5n(n−1) + 5(2n + Σ_{k=1}^{log2 d} k·2^{−k})}`
  (§4.5, p.5). Addition is `n × 5 AP` (§4.5).
- **Unknown.** PAGE gives **no** separate timing for a multi-subarray AP/AAP.
  Nothing in §4.1 or Table 1 says that tRAS, t1/t2, tRP, or tRPV change with
  `mode`. **Inferred:** the evaluation treats a 2^mode-subarray AP as having
  the same latency as a single-subarray AP. Speedup then comes only from
  parallel width (Fig. 10).
- **Verified (paper).** No tFAW, tRRD, or activation-window rule is discussed
  anywhere in PAGE.

### 1.5 Degree of parallelism and limits

- **Verified (paper).** `mode ∈ {0..4}` → 1, 2, 4, 8, 16 subarrays per bank
  per activation, "configured ... by changing mode" (§4.1, p.3). Evaluated as
  PAGE-1M … PAGE-16M (Fig. 10, p.6).
- **Verified (paper).** Stated reasons to limit it:
  - power: "Mat-level parallelism could increase the current load on DRAM
    core power supply. To relieve the overhead and achieve an adjustable
    trade-off between performance and power, activating 1/2/4/8/16 mats can
    be configured" (§4.1, p.3);
  - output offload: "the parallelism is constrained by the output offloading
    time, which is limited by the DRAM I/O bandwidth"; "the latency could
    increase when the matrix size cannot fully occupy 16 rows of mats across
    16 banks, as activating more mats generates more partial sums that
    require additional offloading. This implies to use higher parallelism
    only for large matrices" (§5.3.2, p.6).
- **Inferred.** Each activated subarray computes a separate partial sum in its
  own rows. PAGE does not move data between subarrays for the reduction; the
  partial sums are offloaded over I/O (§5.3.2). This is why output offload
  grows with mode. How the host reduces them is **Unknown**.
- **Unknown.** Whether all 16 banks run PAGE-16M simultaneously with no
  rank-level limit. "16 rows of mats across 16 banks" (§5.3.2) suggests all
  banks are used, but no inter-bank power or tFAW rule is stated.

### 1.6 Energy and power treatment

- **Verified (paper).** Energy: "based on gem5 output trace using the modified
  DRAMPower with customized power model for PUD ... the details of power
  model and mat size are not disclosed" (§5.1, p.5).
- **Verified (paper).** "Activating multiple rows of SAs has only a minor
  impact on energy efficiency, as both power and throughput scale almost
  linearly according to our customized DRAM power model" (§5.3.2, p.6).
- **Verified (paper).** Results: up to 14.2× latency and 3.1× energy
  improvement over the SoTA PuD design (PRADA) (Abstract; §5.3.2; §6).
  Without mat parallelism: 1.9×/2.0× latency/energy vs. PRADA; 3.9–5.5×
  latency and 2.6–3.1× energy end-to-end; 2–16 mat parallelism: 7.0–14.2×
  latency (§5.3.2, p.6, Fig. 10).
- **Verified (paper).** No peak power, IDD, charge-pump (VPP), tFAW, or
  thermal number is given for multi-subarray activation. The only power
  statement is the qualitative "current load on DRAM core power supply"
  (§4.1).
- **Inferred.** "Power ... scales almost linearly" means per-activation
  energy ≈ 2^mode × single-subarray activation energy, and instantaneous
  array power ≈ 2^mode × as well. Energy per useful op is roughly constant;
  peak power is not. So peak-power limits, not energy, are what bound the
  mode.
- **Unknown.** The absolute per-activation energy, the VPP pump capacity, and
  any measured or simulated peak current for PAGE-kM.

### 1.7 Evaluation methodology

- **Verified (paper).** Baseline COTS scheme measured on an FPGA + SK hynix
  DIMM (DRAM Bender); simulator vs. measurement latency error < 1.6 %; zero
  errors in 1,000 functional tests (§5.1, p.5).
- **Verified (paper).** PAGE circuits: TSMC 16 nm "as a proxy for 1y-nm DRAM
  node", Cadence Virtuoso, 10K Monte Carlo; decoder synthesized with Design
  Compiler at 1 GHz (§5.1–5.2, p.5).
- **Verified (paper).** System level: gem5-based in-house simulator. PAGE and
  prior designs "are emulated using the gem5 simulator by reducing the
  baseline PUD's AP and AAP commands accordingly" (§5.1, p.5). **Inferred:**
  this is a command-count model, not a cycle-accurate model of
  multi-subarray decoder behavior.
- **Verified (paper).** Workloads: GEMV 4096×16384 and 8192×32768, INT4 and
  INT8; end-to-end latency includes input loading and output offloading
  (§5.3.2, Fig. 10). Baselines: "PUD BL" (§3 baseline), SIMDRAM, PRADA. Bit-wise
  ops NOT/COPY/AND/1-bit ADD (Fig. 12).

## 2. Prior art

### 2.1 SALP (Kim et al., ISCA'12)

- **Verified (paper).** In a conventional bank, "only one row can be activated
  ... within each bank at a time" because the **global row-address latch** is
  shared by all subarrays. Also, only one subarray's local row buffer can drive
  the global bitlines at a time (SALP §2.3, p.4, Fig. 6).
- **Verified (paper).** SALP-1 needs no DRAM change (it overlaps the precharge
  of one subarray with the activation of another). SALP-2 adds a per-subarray
  row-address latch. MASA adds a per-subarray "designated" bit and an SA_SEL
  command so several subarrays can stay activated (§4–5, pp.5–7).
  SALP-2/MASA area: 0.15 % (64 latches × 40-bit pre-decoded address, 55 nm)
  (§6.1, p.8).
- **Verified (paper).** MASA power: each extra activated local row buffer
  costs ≤ 0.56 mW static (from IDD3N − IDD2N, DDR3), and SA_SEL dynamic power
  = ACT power minus subarray-core power (§6.2–6.3, p.8). "It must still obey
  timing constraints such as tFAW and tRRD" (§5.4, p.7).
- **Inferred (difference from PAGE).** SALP activates different rows in
  different subarrays at different times, independently addressed, one ACT
  per subarray. PAGE raises the same local row in 2^mode subarrays with one
  command, in lockstep. PAGE needs no per-subarray address latch. It needs
  decoder enable logic, a shared local address, and no global-bitline
  arbitration, because PuD does not read the local row buffers out during
  compute. The power profile also differs: PAGE has 2^mode SA stripes
  switching at the same instant; SALP's are staggered by at least the command
  spacing.

### 2.2 MIMDRAM mat-level parallelism (HPCA'24)

- **Verified (doc).** In this project, MIMDRAM "mats" are column slices
  *within* one subarray, selected with `FULL_MAT`/`MatRange`
  (`docs/pud/decisions/mimdram-geometry-and-placement.md`; see section 4).
  The user decided on 2026-11-20 to drop this because it needs DRAM circuit
  changes.
- **Verified (paper).** MIMDRAM §8.4 (p.14, Fig. 14) separately evaluates
  "SALP and BLP" for PuD by assuming 1–64 subarrays per bank and 1–16 banks
  computing; with 64 subarrays × 16 banks it reports 13.2× CPU performance. No
  power or tFAW limit on this scaling appears in §8.4.
- **Inferred.** PAGE's "mat" axis is the orthogonal (row-of-mats) direction
  to MIMDRAM's. The slides' "ideal 64× SALP" follows the MIMDRAM §8.4 style of
  idealized linear scaling.

### 2.3 Real-chip multi-row and multi-subarray activation

- **Verified (paper, SiMRA DSN'24).** Up to 32 rows **in the same subarray**
  can be activated with ACT→PRE→ACT and reduced timing in COTS DDR4 (SK hynix,
  Micron; Samsung showed no successful PuD) (§3–4, pp.4–6). Measured power for
  2–32-row activation on one module: 32-row activation draws 21.19 % less than
  REF, the most power-hungry standard op (Observation 5, Fig. 5, p.6).
  Hypothesis: the hierarchical row decoder (global WL decoder selects the
  subarray from the upper 7 row-address bits; a latched local WL predecoder
  selects rows from the lower 9 bits) leaves several predecoded lines latched
  when PRE is cut short (§7.1, p.9, Fig. 13).
- **Verified (paper, FCDRAM HPCA'24).** COTS SK hynix chips can activate
  multiple rows in **two neighboring subarrays** (N:N or N:2N, up to 16:32)
  with ACT RF→PRE→ACT RL. Coverage of each pattern is low (e.g., 16:16 at
  24.35 % average coverage). Samsung showed only sequential two-row
  activation; Micron showed neither (§4.3, p.6, Observations 1–2). The rows
  activated are determined by the two addresses and the decoder, not chosen
  freely.
- **Verified (paper, HiRA MICRO'22).** Two rows in different subarrays of the
  same bank that do not share bitlines/SAs can be activated in quick
  succession on unmodified chips (56 tested SK hynix chips; 32 % of row pairs)
  (Abstract, p.1). HiRA counts **each** activation toward tFAW "thereby
  ensuring that the row activations are performed within the power budget"
  (§5.2, p.10).
- **Verified (paper, PRADA ICCAD'24).** PRADA argues that tRRD/tFAW guard the
  external and internal power network for ACTs followed by RD/WR, and treats
  PuD activations without RD/WR as "free from these timing constraints"
  (§5.6, p.6). That is PRADA's argument, not a measurement.
- **Inferred (answer to "do off-the-shelf chips do this?").** No source
  inspected shows a COTS chip activating the same local row in K > 2
  arbitrary or consecutive subarrays from a single command. The closest
  COTS behaviors are (a) many rows in one subarray (SiMRA), (b) rows in two
  neighboring subarrays with address-dependent, partial coverage (FCDRAM),
  and (c) two sequential ACTs in non-adjacent subarrays (HiRA). PAGE itself
  says the stock global WL decoder opens one row of mats (§4.1). PAGE-style
  K-subarray broadcast therefore needs a decoder change.
- **Unknown.** Measured power for simultaneously activating K subarrays (K
  SA stripes) on any chip. SiMRA's power data are for one subarray (one SA
  stripe, more cells) and do not transfer to K stripes. HiRA covers only two
  sequential ACTs within tFAW.

## 3. Summary of PAGE vs. SALP variants

| | SALP-1/2/MASA | FCDRAM neighbor | PAGE mat-level |
|---|---|---|---|
| Subarrays opened | 1 per ACT, several over time | 2 adjacent | 2^mode ≤ 16 consecutive |
| Row in each | independent | address/decoder-determined | same `Addr_local` (or `Addr_0` per activation bit) |
| Commands | 1 ACT per subarray (+SA_SEL) | ACT–PRE–ACT | one AP/AAP + configured `mode` |
| DRAM change | none / latch / latch+bit | none (SK hynix only, partial coverage) | decoder enable logic (+1.4 % decoder), activation buffer, I-SA |
| Power data | ≤ 0.56 mW static per extra open subarray; tFAW obeyed | none | "scales almost linearly" (undisclosed model) |

## 4. How the simulator represents subarrays today

All items **Verified (code/doc)** unless marked.

- **Geometry.** A subarray is a contiguous row band:
  `DRAMGeometry::rows_per_subarray` and `subarray_id(row) = row /
  rows_per_subarray` (`src/ramulator/dram/dram_spec.h:35-40`). Values:
  DDR4_PuD 1024 (`python/ramulator/dram/ddr4_pud.py:71`), GDDR7_PuD 512
  (`gddr7_pud.py:31`), HBM3_PuD 512 (`hbm3_pud.py:28`). With the placement
  profiles in `src/ramulator/dram/pud_location_ddr4.cpp:40-105` this gives
  64 (DDR4), 32 (GDDR7), and 16 (HBM3) subarrays per bank (**Inferred**:
  rows/bank ÷ rows/subarray). The contiguous mapping is recorded as a
  simulator assumption, not a vendor decode
  (`docs/pud/decisions/mimdram-geometry-and-placement.md:114,143,164`).
- **Mats.** These are column slices within a subarray: DDR4 has 8 chips × 16
  mats × 512 cells (`pud_location_ddr4.cpp:40-57`). The logical mat is
  `16*Chip + Mat`. Requests select them with `MatRange` or `FULL_MAT`
  (`src/ramulator/dram/pud_location.h:58-61,100-106,199-200`). This is the
  MIMDRAM axis the user is dropping, and it is orthogonal to PAGE's
  row-of-mats axis.
- **Request interface.** Each operand's `LayoutRegion` holds exactly one
  `{bank, subarray, local_row, MatRange, optional Group}`
  (`pud_location.h:100-106`). Validation rejects multi-subarray requests:
  "PuD operands must share Bank and subarray context"
  (`src/ramulator/controller/pud_request_validation.cpp:96-97`).
- **Footprint and conflicts.** `RequestLocations::conflicts`
  (`src/ramulator/base/request.cpp:43-55`) treats two requests in the same bank
  but different subarrays as an unconditional conflict ("Subarrays are capacity
  units, not independently executable resources."). Inside one subarray it is
  chip/mat-range intersection. The device side
  (`device.cpp` `conflicts_with_protected_pud`) also blocks ordinary commands
  to a bank with a live protected PuD context.
- **Timing.** `ACT_PUD`, `ACT_PUD_OC`, `ACT_PUD_S`, `ACT_PUD_S_OC`, `N` with
  PRADA phase edges per invocation
  (`docs/pud/decisions/pud-prada-commands-and-timing.md`). "PuD activations do
  not participate in `tRRD` or `tFAW`" (same file, l.121), and the code
  agrees: "PuD ACTs enter neither activation-current history"
  (`src/ramulator/dram/device.cpp:167-168`). Vendor validation of this
  exclusion is a recorded open issue. GDDR7/HBM3 inherit it
  (`pud-multistandard-substrate.md`).
- **SALP status.** Explicitly excluded:
  - `mimdram-execution-and-timing.md:184-187` says "Do not start PuD work in a
    different subarray of the same Bank until all protected contexts there,
    including recovery, drain; SALP is not implicit in distinct CellIDs."
  - The same file lists "SALP-style cross-subarray execution" as out of scope.
  - `pud-gemv-gemm-workload.md:236-238` says "SALP for the open-bitline
    organization is undecided and excluded."
  - The original rationale (superseded `pud-gemv-output-placement.md:37`) was
    to isolate mat-level MIMD by leaving out bank- and subarray-level
    parallelism. The exclusion was a scope choice, not a finding that SALP is
    infeasible.
- **Workloads.** The GEMV generator orders placement bank→bankgroup→mat
  slot→chip→subarray→band, and its docstring says "subarrays add no SALP"
  (`tools/pud_gemv_generator/generator.py:108-128`). The GEMM generator uses
  `subarray=0` with two row bands (`tools/pud_gemm_generator/generator.py:72-88`).
- **Energy/power.** The source has no energy or power model. The 2026-11-20
  energy investigations
  (`2026-11-20-energy-tools-and-integration-options.md`,
  `2026-11-20-energy-e2e-simulator-audit.md`) note two points. First, because
  PuD ACTs bypass nFAW, peak power is unconstrained by design. Second, whether
  a power window should constrain scheduling is an open decision.

## 5. What modeling PAGE-style same-offset multi-subarray activation would need

### 5.1 Mechanical work (no modeling choice, once decisions in 6 are made)

- Request/location: carry a subarray set for one request, e.g.
  `{first_subarray, count}` or a mask, next to the existing `local_row`.
  Validation must change at `pud_request_validation.cpp:96-97`, and
  `LayoutRegion` must change in `pud_location.h`.
- Footprint/conflict: make the footprint a (subarray set × mat set) region
  and replace the unconditional different-subarray conflict at
  `request.cpp:46` with set intersection. Then update
  `conflicts_with_protected_pud` the same way.
- Physical row resolution: a resolver that expands one `local_row` into K
  physical rows (`1024*s + local_row`), and the matching functional and
  statistics accounting (activations, rows raised, subarrays raised).
- Generators: GEMV/GEMM placement that partitions weights evenly across the K
  subarrays at the same local rows (PAGE §4.1 constraint). Per-subarray partial
  sums are reduced afterwards, either offloaded as in PAGE §5.3.2 or by
  another path.
- Config: a per-standard maximum K and a parameter for the selected mode.
- Decision documents: a new or updated canonical decision that supersedes the
  "SALP excluded" texts listed in section 4.

### 5.2 Fidelity limits already visible

- PAGE gives no multi-subarray timing, no power numbers, and no mat or
  subarray size (§5.1). Any constant chosen for K-subarray timing or energy is
  a project assumption, not PAGE evidence.
- The simulator's commands follow PRADA (DDR4 PRADA-style `ACT_PUD*`/`N`).
  PAGE's own primitives (AP-copy with PRE*, I-SA NOT, activation-buffer
  AND-by-copy) are different circuit proposals. Adopting the parallelism axis
  does not imply adopting those.

## 6. Decision questions for the user (not resolved here)

- **D0. Circuit-change boundary.** PAGE's multi-subarray activation needs a
  row-decoder change (§1.3). Options:
  - (a) Accept "decoder enable logic only" as an allowed minimal change, and
    keep sense amps and mats unchanged.
  - (b) Allow only what COTS chips demonstrably do: one subarray, or the
    FCDRAM two-neighbor case with its partial coverage.
  - (c) Keep SALP as an idealized upper bound, labelled as needing circuit
    changes.
- **D1. What "SALP" means in the model.**
  - (a) PAGE lockstep: one command opens the same local row in K subarrays.
  - (b) Classic SALP/MASA: independent per-subarray ACTs that overlap in time.
  - (c) Both.
  - (a) is one request with a subarray set. (b) means relaxing the
    same-bank/different-subarray conflict rule and choosing per-subarray
    latches.
- **D2. Subarray-set shape and K.** Options: power-of-two consecutive
  (PAGE: `[top, top+2^mode)`, K ≤ 16), an arbitrary mask, or all subarrays
  (the "ideal 64×"). Also decide whether `top` must be aligned, and the
  per-standard maximum K: DDR4 has 64, GDDR7 32, HBM3 16 subarrays/bank in the
  current profiles.
- **D3. Input broadcast.** Options: model only uniform same-offset activation,
  or also PAGE's per-decoder `Addr_local`/`Addr_0` selection driven by an
  activation buffer. The latter is a second circuit change and a new
  request/data path.
- **D4. Timing of a K-subarray activation.** Options:
  - (a) identical to K = 1, which is what PAGE effectively assumes;
  - (b) an additive or multiplicative penalty on PRADA phase edges (for
    example a longer sense or charge-sharing time from VPP/VARY droop);
  - (c) a parameterized penalty with value supplied later.
  No source gives a value.
- **D5. Power-window rule.** Options:
  - (a) keep PuD ACTs out of tFAW, as today and as PRADA argues;
  - (b) count a K-subarray activation as K ACTs, or as weight `w(K, rows
    raised)`, in a rolling window (HiRA counts each ACT);
  - (c) a separate PuD power/current budget per bank/rank;
  - (d) report-only peak power with no scheduling constraint.
  This couples to the open energy-model decisions.
- **D6. Energy scaling.** Options:
  - (a) linear in K, as PAGE states for its model;
  - (b) linear in SA stripes plus a per-wordline term, e.g. the prior-work
    +22 % per extra wordline cited in the energy investigation;
  - (c) parameterized.
  Decide also whether static power for multiple open subarrays (SALP §6.2
  style) is counted.
- **D7. Cross-subarray reduction.** Options: offload per-subarray partial sums
  to the host (PAGE), keep them for a later in-DRAM path, or forbid modes
  whose partial-sum offload outweighs the gain. This affects the GEMV/GEMM
  workload decision.
- **D8. Interaction with mats.** With MIMDRAM mats dropped, decide whether
  requests become whole-subarray-row (all mats, all chips) only, or whether
  `MatRange` survives as a placement concept.

## 7. What the user may still need to supply

- PAGE's undisclosed details cannot be recovered from the paper: mat size,
  subarrays per bank, power model, how `Mode`/`Addr_top` are encoded in
  commands, and the granularity of `A<i>`. If the project needs them, the only
  source would be the authors (SK hynix co-authors).
- Any vendor or measured data on peak current or VPP for K-subarray
  activation, if D4–D6 are to be evidence-based rather than parameterized.
