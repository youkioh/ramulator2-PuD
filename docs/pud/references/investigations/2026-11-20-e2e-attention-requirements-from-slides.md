# E2E PuD Attention and Energy — Requirements Extracted from Meeting Slides

Status: Working analysis (investigation snapshot, 2026-11-20)

- Source: the three decks in `PPT/` (read in full, figures included):
  - **S9** = `PPT/PuD_2609미팅_발표본.pdf` (Monthly Meeting 2026.09.29, 77 pp.)
  - **FP** = `PPT/PUD_2609미팅_FP연산_GEMM성능.pdf` ("PuD FP 연산 및 GEMM 성능 관련 자료", 2026.10.11, 40 pp.)
  - **O10** = `PPT/PuD_2610미팅_발표본.pdf` (Monthly Meeting 2026.10.29, 54 pp.)
- Citations use `deck p.N` (PDF page = slide number).
- The user states O10's motivation/hypotheses have since been revised, but the
  overall logic is similar. Treat O10 as approximately current, not exact.
- Anything not read directly from a slide is marked **Inferred**. Nothing here
  is an accepted project decision; alternatives and gaps are inputs to later
  Decision Gates.
- Simulator status statements come from `docs/pud/README.md`,
  `docs/pud/decisions/pud-gemv-gemm-workload.md`,
  `docs/pud/references/gpu-pud-gemv-programming-model.md`, and a grep of
  `src/ramulator` (no source code was read in depth).

---

## 1. Research story

### 1.1 Project framing

- Project title (all decks, p.1): **"Energy-Efficient PuD 기반 AI 연산 기술 개발
  및 응용 발굴"** (Development of energy-efficient PuD-based AI computation
  technology and discovery of applications). PI: 고려대학교 오윤호 교수;
  KU ComSys with SK hynix.
- Motivation (S9 p.2 = O10 p.2): frequent processor↔main-memory data movement
  is the bottleneck for LLM inference and vector search; the figure labels the
  cost as "Latency ↑, Energy ↑". The processor drawn is a generic multi-core
  (Core×3, Shared LLC, Memory controller) attached to "Main memory".
- PuD = computation inside DRAM arrays using cells and sense amplifiers
  (S9 p.3, O10 p.3, FP p.2).
- Milestones (O10 p.41): Jul–Aug preparation; Sep simulation framework; Oct
  hypothesis validation (O10 marks "Current progress" between Oct and Nov);
  **Nov: detailed problem analysis / key insights; Dec: solution design and
  initial development.** S9 p.56 Oct plan explicitly included "Building a
  GPU-PuD simulation framework and exploring PuD-offloadable operations".

### 1.2 Target workload

- LLM **decode phase** (low arithmetic intensity) (S9 p.8), attention layer of
  each decoder (S9 p.7, O10 p.7).
- Offloaded operations: **Score (Q×Kᵀ)** and **Context (S×V)** (O10 p.8,
  p.9; S9 p.9–10).
- Attention variants: **MHA** and **GQA** (O10 p.7, figure: MHA "KV head
  0..63"; GQA "KV head 0..7" with Q0..Q7 per KV head).
- Models / shapes appearing in slides:
  | Model | Variant | GEMV/GEMM shape (score, one KV head) | Lseq | Batch | Source |
  | --- | --- | --- | --- | --- | --- |
  | GPT-3 6.7B | MHA | GEMV [1,128]×[128,2048] | 2048 | 4 | O10 p.21, p.26 |
  | Llama 3.1 8B | GQA (group 4) | GEMM [4,128]×[128,2048] | 2048 | 16 | O10 p.23, p.26, p.45, p.52 |
  | Llama 3.1 70B | GQA (group 8) | GEMM [8,128]×[128,2048] | 2048 | — | S9 p.34, FP p.29, p.38 |
- Data formats: **FP8 E4M3** (primary), **FP8 E5M2**, **INT8** (S9 p.34–37,
  O10 p.27–28). Arithmetic intensity is quoted "in FP8 format" (O10 p.8).
  Future direction: scaled numeric formats, **MXINT8** (8-bit shared exponent
  per 32 INT8 elements) [Rouhani et al., arXiv 2023] (O10 p.37–38). FP8 E4M3
  arithmetic follows PRADA [Shin et al., ICCAD 2024] (FP p.6). UINT2 MUL
  appears as a microbenchmark (O10 p.32).

### 1.3 Target system

- **S9 (September): GPU host.** "Attention in GPU-PuD Systems" (S9 p.10);
  hypothesis "Data transposition overhead due to data sharing between GPU and
  PuD" (S9 p.4); "Evaluating attention offloading in a GPU–PuD system
  requires integration with a GPU simulator" (S9 p.46); problem definition "In
  GPU-PuD systems, …" (S9 p.23–24).
- **O10 (October): generic "processor".** All GPU wording is replaced by
  "processor" (O10 p.9 legend "Processor to PuD / PuD to Processor"; O10
  p.17, p.26). The figure is a CPU-like processor with a DDR4 DIMM.
  **Inferred:** the host has been generalized (or moved toward CPU); the
  current host identity is undecided in the slides.
- Memory under evaluation: **DDR4-2400R DIMM, 8Gb x8 chips, 1 rank, 8
  chips/rank, 16 banks/chip, 16 MATs/subarray, MAT 512 rows × 512 columns**
  (O10 p.26, p.52; FP p.38; S9 p.34 "1 channel"). The simulator also has
  GDDR7-28000-PAM3 and HBM3-6400 PuD timing (S9 p.53–54, O10 p.4).
- Placement of PuD memory relative to processor: the PuD memory **is the
  processor's main memory / the memory that stores the KV cache** — "PuD can
  improve GEMM throughput by computing directly in the DRAM arrays that store
  the KV cache" (S9 p.9). The DIMM hangs off the processor's memory controller
  (S9 p.3, O10 p.3). The DTU sits between LLC and memory controller (S9 p.12).
- PuD substrate: PRADA compute primitives + MIMDRAM data-movement primitives
  (S9 p.45, O10 p.4). Research priority: commodity DRAM, quantify gains
  achievable "without additional circuits and the circuits required for
  further performance gains"; on-die ECC conflict is future work (O10 p.39).

### 1.4 Motivation logic and hypotheses (O10, approximately current)

1. Attention score/context are memory-bound: **MHA 2 FLOP/Byte, GQA 8–16
   FLOP/Byte in FP8**; batching does not raise attention intensity because
   each request has its own KV cache (O10 p.8; S9 p.9 gives "e.g., 16
   FLOP/byte").
2. Offloading requires processor and PuD to **share GEMV/GEMM inputs and
   outputs** (O10 p.9).
3. **Problem definition (O10 p.17):** "Offloading attention to PuD increases
   LLM inference latency due to limited processor-memory data movement
   reduction and PuD-side processing latency."
4. **Data-movement limit (O10 p.18–23):** layouts are parameterized by
   reduction degree *d* (partial sums reduced in PuD) and input reuse *u*
   (times PuD reuses an input vector). Subarray row capacity bounds
   `d(u+1) ≤ 58` FP8 slots (O10 p.20). Best GEMV (MHA) data movement is 0.38×
   of processor-only, i.e., **≤62% reduction** (O10 p.21). GQA GEMM moves
   **≥1.5× (≥50% more)** than processor-only (O10 p.23).
   **Inferred:** every table cell equals `G·(1/u + 1/d)` normalized to the
   processor reading K once (G = queries per KV head: 1 for MHA, 4 for the
   Llama 8B GEMM). Resident K is not counted as movement.
5. **PuD-side latency (O10 p.24–28):** PuD GEMV takes **≥1.06×** and PuD GEMM
   **≥4.26×** processor-only time; PuD-side processing is ≥65% of execution
   time. ADD count grows with *d*; sequential dot products grow with *u*
   (O10 p.25).
6. **FP arithmetic overhead (S9 p.28–37):** FP ADD needs ≥2.68× the primitives
   and ≥1.8× the temporary rows of INT ADD (proof S9 p.59–64). Reduction is
   81.5% (INT8) and 97.6% (FP8 avg) of GEMM kernel time (S9 p.36).
7. **Command reduction through more temporary rows (S9 p.38–43, O10
   p.29–33):** doubling temporary rows cuts DRAM commands per PuD operation by
   ≥20% (multi-destination RowCopy), at a capacity cost (58→55 FP8 slots,
   −5.2%).
8. **Direction (O10 p.35–40):** GQA GEMM needs ">20–30% operation latency
   reduction to outperform processor-only" (O10 p.35); candidate levers are
   SALP (prior work 6.12× PuD throughput [Oliveira et al., HPCA 2024], O10
   p.36), scaled numeric formats (O10 p.37–38), and 5RA/MAJ5 algorithms
   (O10 p.40).
- Earlier (S9) hypotheses, partly superseded by O10: input-duplication
  overhead (K duplicated per MAT range by group size; Q duplicated into extra
  MAT ranges), TPOT growing with sequence length (S9 p.24–27), and data
  transposition overhead (S9 p.4, p.11–12, p.20).

### 1.5 Claims the final evaluation must support (Inferred from 1.4)

- Whether (and when) PuD attention offloading beats processor-only execution
  in **end-to-end latency/throughput** once host↔PuD data movement and
  host-side work are counted.
- The breakdown of the e2e time into input data initialization, PuD
  MUL/ADD/movement, output readout, and processor-side reduction (the O10
  p.27–28 bar categories).
- That the proposed solution (December) reduces PuD-side latency and/or data
  movement enough to win, and **is energy-efficient** (project title). No
  slide yet states an energy claim or number.

---

## 2. What "end-to-end PuD-based attention layer" means in the slides

### 2.1 Operation split (O10 p.9; S9 p.10)

| Step | Where | Data crossing the host/PuD boundary |
| --- | --- | --- |
| QKV generation (Input × Weight 0/1/2) | Processor | Q, K, V written **Processor → PuD** (blue) |
| Score = Q×Kᵀ (per KV head) | **PuD** | Score partial sums **PuD → Processor** (pink) |
| Final accumulation of partial sums | Processor (O10 p.49, S9 p.29: "processor accumulates the four partial sums") | — |
| Softmax | Processor | S (softmax output) written **Processor → PuD** (blue) |
| Context = S×V | **PuD** | Context partial sums **PuD → Processor** (pink) |
| Projection (Weight 3) | Processor | — |

- Attention-score scaling (1/√d), masking, and RoPE are **not mentioned** in
  any slide. **Inferred:** they belong to processor-side steps, but this is
  unconfirmed.
- Only **Score** has a worked PuD layout and measurements (O10 p.13–15,
  p.45–54; FP p.29–40). **Context (S×V) has no layout, layout constraint,
  or result in any slide.**

### 2.2 Data residency and per-step dataflow

- **K/V cache resident in PuD DRAM** (S9 p.9). Per decode step, only the
  **newly generated K vector** is written. With the MIMDRAM strategy, it is
  duplicated across participating MAT ranges before the kernel "if the ranges
  have sufficient capacity" (S9 p.25).
- **Q** is written each step. In the MIMDRAM GEMM layout, Q is replicated four
  times per MAT (dot-product packing, O10 p.48, FP p.32) and placed per chip
  (FP p.36, O10 p.51). If keys overflow a MAT range, Q is copied into extra
  ranges ("input duplication latency", S9 p.27).
- In the d/u layout family (O10 p.14, p.19), the input vector is written "from
  processor" in `8·d·(u+1)` rows. The O10 bars include "Input data
  initialization" (O10 p.27–28).
- **Outputs read back:** partial sums, not final scores. Four partial sums per
  dot product in the MIMDRAM layout (4 HFFs/MAT in DDR4, S9 p.30). 128/d
  partial sums per dot product in the d/u layout (O10 p.13).
- **S** is written back for Context (O10 p.9). Its PuD layout and duplication
  are unspecified.

### 2.3 Where transposition occurs

- PuD needs **bitslice vector (BV)** format (bits of one element in one
  column) (S9 p.11, FP p.3). Every Processor→PuD write (Q, new K, new V, S) and
  every PuD→Processor read (score/context partial sums) crosses a
  horizontal↔vertical conversion.
- Prior-work mechanism: **DTU** between LLC and memory controller, with a data
  transpose buffer and fetch/store unit [Hajinazar et al., ASPLOS 2021]
  (S9 p.12). One LLC request becomes multiple DRAM requests.
- **Read/write amplification** (S9 p.19–20): one RD fetches 32 B as 8 bits
  from each of 32 MATs (GDDR5/HBM2 [Chatterjee et al., HPCA 2017]). A BV slice
  confined to a 2-MAT range needs **16 RD commands to fetch 32 B**.
  Amplification grows as fewer MATs hold a BV.
- User direction (not in slides): assume an **ideal, zero-overhead
  transposition**. Whether "ideal" also removes the S9 p.20 R/W amplification
  is undecided (§7 Q4).

---

## 3. Metrics, baselines, comparisons

| Metric | Where used |
| --- | --- |
| PuD kernel execution time (µs), excluding data placement and final host accumulation | S9 p.34, FP p.38–39, O10 p.52–53 |
| Normalized execution time vs processor-only, with breakdown (input init / PuD MUL / PuD ADD / processor-side reduction) | O10 p.27–28 |
| Breakdown Inter-MAT MOV / Intra-MAT MOV / ADD / MUL | S9 p.36 |
| Data movement normalized to processor-only | O10 p.21, p.23 |
| Throughput in GFLOPS (FLOPs = 2·M·K·N) | FP p.39–40, O10 p.53–54 |
| Per-op latency, # primitives, # DRAM commands, temp rows, cycles | S9 p.37, p.42; O10 p.32 |
| TPOT (time per output token) vs sequence length | S9 p.24 (claim only, no data) |
| FLOP/Byte arithmetic intensity | S9 p.9, O10 p.8, p.54; FP p.40 |

- **Baselines/comparisons in slides:**
  - **Processor-only execution**, modeled analytically as data movement ÷
    theoretical memory bandwidth, excluding processor computation (O10 p.26).
    The roofline form is 19.2 GB/s × AI (O10 p.54, FP p.40).
  - INT8 vs FP8 E5M2 vs FP8 E4M3 (S9 p.35, O10 p.27–28).
  - Layout points (d,u) = (4,8) and (8,4) (O10 p.27–28).
  - 8 vs 16 temporary rows (O10 p.32).
  - SALP-scaled PuD vs processor (O10 p.54, FP p.40).
  - Prior work quoted: MIMDRAM SALP 6.12× (O10 p.36); MAJ5 benefit
    [Shin et al., ICCAD 2024] (O10 p.40).
- **Not present:** GPU-only measured baseline, other PIM (e.g., HBM-PIM/AiM,
  near-bank PIM) baselines, tokens/s, energy, FLOPS/J, power. **Inferred:**
  the e2e work adds tokens/s or TPOT and attention-layer latency, plus
  FLOPS/J, average power, and peak power (the user's request, not the slides).

---

## 4. Numbers that constrain the model

**Workload/dimensions**
- Head dim 128; Lseq 2048; GPT-3 6.7B batch 4; Llama 3.1 8B batch 16 (O10 p.26).
- GEMV [1,128]×[128,2048] (O10 p.21); GEMM [4,128]×[128,2048] (O10 p.23,
  p.45, p.52); GEMM [8,128]×[128,2048] (S9 p.34, FP p.29, p.38).
- GEMM FLOPs: 2,097,152 (O10 p.53); 4,194,304 (FP p.39).
- AI: MHA 2 FLOP/B; GQA 8–16 FLOP/B (O10 p.8); 8 FLOP/B for the Llama 8B score
  GEMM (O10 p.54); 16 FLOP/B for the 70B score GEMM (FP p.40).

**DRAM organization / layout**
- DDR4-2400R, 8Gb x8, 1 rank, 8 chips, 16 banks, 16 MATs/subarray,
  512×512 MAT (O10 p.52; FP p.38). The S9 p.16 figure shows MAT 0..31 per
  subarray (illustrative). 64 subarrays/bank (O10 p.11, p.54).
- MAT range concept (S9 p.16–17); 4 HFFs per MAT (DDR4) → 4-bit LC/GB-MOV
  (S9 p.30, FP p.34).
- One RD fetches 32 B, 8 bits/MAT (GDDR5/HBM2) (S9 p.19).
- Subarray 512 rows: 58 FP8 slots for Q/K, 1 FP8 slot GEMV partial sum,
  2 FP8 slots GEMV temp, 22 ADD temp rows, 2 constant rows;
  `d(u+1) ≤ 58` (O10 p.20). With 44 ADD temp rows: 55 slots (O10 p.33).
  S9 p.43 per-MAT variant: 448 rows = 56 FP8 BVs → 426 rows = 53 BVs.
- Llama 8B layout: 2 chips × 16 banks × 16 MATs × 4 keys = 2048 keys per query;
  each chip handles one query and 1,024 keys, 64 keys/bank (O10 p.51).
- Llama 70B layout: chip h ↔ query h; 16 banks × 16 MATs × 8 keys = 2048 keys
  per chip, 128 keys/bank (FP p.35–36). 75% MAT column idle without packing
  (128/512) → 4 dot products per MAT (FP p.31–32).

**Timing**
- PRADA circuit latencies: tOC 5.000 ns, tCS 4.000 ns, tSR 23.992 ns,
  tN 35.000 ns (S9 p.50).
- DDR4-2400R tCK 0.833 ns. Primitive latencies: RowCopy 61 cyc / 50.813 ns,
  TRA 66 / 54.978, 5RA 76 / 63.308, NOT 99 / 82.467, LC-MOV 130 / 108.29,
  GB-MOV 75 / 62.475 (S9 p.52). Multi-destination RowCopy 55.0 ns vs
  2×50.8 = 101.6 ns (S9 p.40–41).
- `T_LC-MOV = 2(tRAS+tRP)+tRELOC+tWR`; `T_GB-MOV = tRAS+tRELOC+tWR+tRP`
  (S9 p.51).
- GDDR7-28000-PAM3, CK4 = 0.571 ns: A* 16, A 8, A_S* 58, A_S 50, N 62 (S9 p.53).
- HBM3-6400, tCK 0.625 ns, tick 0.3125 ns: A* 29, A 13, A_S* 106, A_S 90,
  N 112 ticks (S9 p.54).

**Operation costs**
- ADD latency/primitives/commands/temp rows: INT8 2.574 µs / 41 / 180 / 5;
  E5M2 57.294 / 1,045 / 3,572 / 17; E4M3 72.354 / 1,331 / 4,511 / 22
  (S9 p.37). FP ADD ≥2.68× primitives, ≥1.8× temp rows (S9 p.28, p.62, p.64).
- E5M2 3.5×, E4M3 4.3× INT8 GEMM time (S9 p.35).
- UINT2 MUL 8→16 temp rows: RowCopy cmds 44→26, total 88→70,
  1,620→1,116 cycles (−31.1%) (O10 p.32).

**Results**
- Llama 70B [8,128]×[128,2048] E4M3: **1,071 µs, 3.916 GFLOPS**. Ideal SALP
  ×64 subarrays × 2 ranks: **501.25 GFLOPS** vs processor **307.2 GFLOPS**
  (19.2 GB/s × 16) (FP p.39–40).
- Llama 8B [4,128]×[128,2048] E4M3: **536 µs, 3.91 GFLOPS**. Ideal SALP ×64:
  **250.4 GFLOPS** vs processor **153.6 GFLOPS** (19.2 GB/s × 8) (O10 p.53–54).
- Normalized-to-processor execution (O10 p.27–28, read from bars,
  approximate): GEMV ~1.7 (E4M3, d4u8), ~1.07 (INT8), ~1.87 (E4M3, d8u4),
  ~1.08 (INT8). GEMM ~6.8, ~4.3, ~7.4, ~4.3. The stated minima are 1.06× and
  4.26×.

**Citations**: PRADA [Shin et al., ICCAD 2024]; MIMDRAM [Oliveira et al.,
HPCA 2024]; SALP [Kim et al., ISCA 2012]; DTU/SIMDRAM [Hajinazar et al.,
ASPLOS 2021]; MAT interleaving [Chatterjee et al., HPCA 2017]; MX
[Rouhani et al., arXiv 2023]; linear scan [Poletto et al., TOPLAS 1999].

---

## 5. What the slides imply about energy and power

- **Energy is in the project title** and in the motivation figure ("Energy ↑"
  from data movement, S9 p.2 / O10 p.2). That is the only energy content.
- **No slide gives any energy, power, peak-power, thermal, IDD, pJ/bit, GPU
  wattage, or FLOPS/J number**, and no energy methodology.
- **Peak power is not a stated motivation.** Power-limited parallelism (e.g.,
  tFAW/activation-window limits on multi-row activation, or a DIMM power
  budget limiting SALP/bank concurrency) is not discussed. The SALP projections
  assume ideal linear scaling (O10 p.54, FP p.40).
  **Inferred:** multi-row activations (TRA/5RA/SRA) and SALP raise per-command
  and concurrent activation power. Peak/average power could become the
  constraint that limits the 64× SALP scaling, so peak power is a plausible
  future argument, but it is not one the slides make.
- **Inferred:** the energy story would be "fewer off-chip bytes (I/O energy)
  vs. many more in-array activations (PuD command energy)". The 0.38× GEMV vs
  ≥1.5× GQA GEMM data-movement results (O10 p.21, p.23) and the 4–7× latency
  overheads cut in opposite directions for energy.

---

## 6. Simulator capabilities needed

### 6.1 Already modeled (per current docs)

- DDR4 PuD substrate (PRADA `ACT_PUD*`/`N`, MIMDRAM LC-MOV/GB-MOV) with
  derived timing, command-bus contention, bank concurrency; GDDR7 and HBM3
  bindings (README; multistandard decision).
- Operation lowering for INT8, FP8 E4M3, FP8 E5M2 ADD/MUL (and other formats
  at single-op level) with temp-row allocation (lowering decision).
- GEMV (two MIMDRAM baselines, packed placement) and **shared-K GEMM
  `Q[8,128]×K[128,2048]` on DDR4** with chip h ↔ query h, 128 outputs per
  chip-bank, two row bands, 4 residuals/output. This matches the **FP-deck
  Llama 70B layout** (gemv-gemm decision).
- Measurement boundary: **PuD in-memory phase latency only**, starting
  *after* all input placement/replication, excluding input loading,
  replication, readout, and host folding. Uses NoRefresh (gemv-gemm decision,
  "Shared-K GEMM: logical contract").
- Request/command counts and controller cycles.

### 6.2 Gaps vs. the slides' own PuD analysis

- **The d/u layout family (O10 p.13–23, p.27–28) is not modeled.** It stacks
  vector elements vertically in one column (8·d·(u+1) rows) and reduces
  across rows with no LC-MOV. The current generator implements the MIMDRAM
  horizontal layout with LC/GB reduction (decision). **Inferred:** the O10
  breakdown categories (no MOV bar) come from a different, possibly external
  or analytical, path; confirm with the user.
- **Llama 3.1 8B [4,128] layout** (2 chips per query, 64 keys/bank, 4
  keys/MAT; O10 p.51) is not the implemented GEMM shape. GEMM generalization
  is an open issue in the decision.
- **SALP** is explicitly excluded (decision), but the slides' "PuD wins"
  projections depend on ideal 64× SALP (O10 p.54, FP p.40).
- **Context (S×V) kernel and V layout**: not modeled, not specified in slides.
- MHA GEMV at G=1 (GPT-3 6.7B) exists as GEMV M=2048, N=128 (decision), but
  not with the O10 d/u layouts.

### 6.3 Missing — PuD-side data movement for e2e

- **Input store into BV rows:** per-step writes of Q, new K, new V, and S as
  ordinary WR traffic (or a modeled DTU write path) into the PuD layout,
  including Q replication (×4 per MAT, per chip, per extra range) and new-K
  duplication across MAT ranges (S9 p.25, p.27). The choice between host
  writes and in-DRAM RowCopy/LC/GB replication is open.
- **Result readout:** RD of residual/partial-sum rows (4 per output for MIMDRAM
  DDR4, 128/d for d/u) back to the host.
- **Mixing ordinary RD/WR with PuD requests** in one controller and timeline,
  with ordering/dependency between host writes, PuD kernels, and host reads.
  **Inferred:** PuDTrace has CHAIN-local ordering only, with no inter-chain
  or host-phase dependencies (decision Evidence).
- **Capacity mapping** of full KV caches (all layers × KV heads × batch ×
  Lseq) onto channels/ranks/banks/subarrays, plus the per-step append
  position as Lseq grows.
- **Ideal transposition model:** zero-latency horizontal↔vertical
  conversion, with an explicit choice about R/W amplification (S9 p.20).
- Refresh: e2e timescales (ms per token) likely need refresh enabled.
  NoRefresh is the current GEMM setting.

### 6.4 Missing — host side

- A host model for QKV generation, final partial-sum accumulation, softmax
  (+ scale/mask), projection, and the processor-only baseline. O10 uses an
  analytical model (bytes ÷ theoretical BW, no compute) (O10 p.26). A
  simulated version would need either Ramulator traffic (RD/WR streams through
  the same memory system) plus a compute-time model, or the S9 p.46 GPU
  simulator integration.
- A decode-step / layer loop and phase scheduling (serialized vs. overlapped
  host and PuD phases, batch interleaving across requests/heads/banks).
- A processor-only attention baseline at simulated, not theoretical,
  bandwidth for the same shapes.

### 6.5 Missing — energy and power

- **No energy/power model exists.** Docs say energy is out of scope
  (multistandard decision line ~474; execution decision line ~69). A grep of
  `src/ramulator/dram/impl/DDR4*.cpp` found no power/energy code.
- Needed:
  - per-command energy for standard DDR4/GDDR7/HBM3 commands (IDD-based,
    DRAMPower-style) and for PuD commands (`ACT_PUD*` multi-row/SRA with or
    without sensing/OC, `N`, LC-MOV, GB-MOV);
  - background/refresh energy;
  - I/O energy per transferred bit;
  - host compute and data-movement energy;
  - transposition energy (zero under the ideal assumption?);
  - a time-binned power trace for **average and peak power**;
  - FLOPS/J = useful FLOPs (2·M·K·N) ÷ total energy.
- **No source values for any of these are in the slides or the repo
  references.**

---

## 7. Questions only the user can answer (prioritized)

1. **Host identity and fidelity.** Is the host a CPU (O10 wording/figure) or a
   GPU (S9, "GPU simulator integration" p.46)? Should host time stay analytical
   (O10 p.26: bytes ÷ theoretical BW, no compute) or be simulated (traffic
   through Ramulator plus a compute model)?
2. **Memory system for e2e.** Is it a single DDR4-2400R 1-rank DIMM as in the
   slides, or multiple channels/ranks (FP p.40 assumes two ranks)? Are
   GDDR7/HBM3 targets in scope for the e2e/energy results?
3. **Which PuD layout family is authoritative?** The O10 d/u column-stacked
   layouts (not implemented) or the MIMDRAM LC/GB layout (implemented,
   Llama 70B shape)? Which models/shapes (GPT-3 6.7B MHA, Llama 3.1 8B G=4
   batch 16, Llama 3.1 70B G=8)?
4. **"Ideal transposition" scope.** Zero latency only, or also no R/W
   amplification (S9 p.20) and zero energy? Does it apply both to writes
   (Q/K/V/S) and to reads (partial sums)?
5. **Context (S×V) in PuD.** How are V and S laid out (reduction runs over
   Lseq), and where do softmax scaling/masking happen? The slides only define
   Score.
6. **Replication and what counts in e2e.** Are Q/K duplication done by host
   writes or in-DRAM copies? Is the new-K/V append per step included? Is the
   e2e unit one attention layer per decode step, a whole decoder, or the full
   model (tokens/s, TPOT)?
7. **Energy sources.** Which references or numbers provide PuD command energy
   (PRADA/MIMDRAM papers, SK hynix data, DRAMPower IDD) and host energy? How
   is peak power defined (time window), and is peak power meant as a
   constraint (e.g., on SALP/bank concurrency) or only a reported metric?
8. **SALP.** Stay excluded, or model it (the slides' "PuD can win" argument
   rests on ideal 64× SALP)?
