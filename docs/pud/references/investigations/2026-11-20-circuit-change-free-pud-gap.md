# Circuit-change-free PuD GEMV/GEMM: slide layouts, reusable substrate, and gaps

Status: Investigation snapshot, 2026-11-20. Not a decision.

Source baseline: `bf97dd2` (`merge: integrate multistandard PuD substrate,
GEMV/GEMM, docs and performance`). No source or existing document was
modified. Generators were executed read-only (in-memory) to confirm request
ranges; nothing was rebuilt.

Context (user decisions of 2026-11-20, relayed by the coordinator): drop
MIMDRAM mat-level parallelism and first expose the problems of PuD GEMV/GEMM
**without DRAM circuit changes**; SALP will be used in the PAGE (DAC 2026)
same-offset multi-subarray form (covered by another investigation); target is
one attention layer end to end with a CPU host on one DDR4-2400R 8Gb x8 1-rank
DIMM, KV cache resident in PuD memory, ideal transposition (zero cost, no R/W
amplification); energy will be added.

Builds on, and does not repeat:
[`2026-11-20-e2e-attention-requirements-from-slides.md`](2026-11-20-e2e-attention-requirements-from-slides.md)
(slide requirements) and
[`2026-11-20-energy-e2e-simulator-audit.md`](2026-11-20-energy-e2e-simulator-audit.md)
(pipeline map, ignored costs, seams; gap IDs E*/H*/D* below refer to it).

Sources read for this report:

- **O10** = `PPT/PuD_2610미팅_발표본.pdf` (54 pp.), read in full with figures.
- **PRADA** = `Papers/Shin et al. - 2024 - A Processing-using-Memory Architecture
  for Commodity DRAM ...pdf` (ICCAD 2024), read in full.
- **S9** and **FP** decks were **not re-read** here (PDF page rendering is
  unavailable in this container; the whole-file read of O10 consumed the
  budget). Statements about them come from the requirements report above and
  are marked "(via requirements report)".

Labels: **Verified** (read at the cited slide/line, or observed by running the
generator), **Inferred** (follows from verified facts, not exercised),
**Unknown** (not determinable from the repository or sources), **Decision**
(open modeling question; alternatives listed, none chosen).

---

## 1. What "without DRAM circuit changes" can mean for this simulator

### 1.1 The PRADA baseline is itself a control/command change

- **Verified (PRADA p.1, p.3–4).** PRADA "slightly modifies the signal
  control and command of DRAM without introducing any additional circuits":
  it splits ACT into `A` (WL only) and `A_s` (WL + sensing) for Sequential Row
  Activation, adds a NOT command `N` built from two new BLSA states (separate
  BL precharge, BL–BLbar charge share), and Fig. 4 labels the precharge unit
  "Modified PU" with separate `EQ_SBL` control. It requires no designated
  rows, no DCCs, no custom row decoder (p.4 §4.2, p.8 §8).
- **Verified (PRADA p.6 §5.6).** PRADA argues PuD activations are free of
  `tRRD`/`tFAW` because they carry no RD/WR; the simulator already accepts
  this (`docs/pud/decisions/pud-prada-commands-and-timing.md:121,173,204`).
- **Verified (O10 p.4, p.39).** The project substrate is "PRADA and MIMDRAM
  primitives"; the research priority is "PuD offloading on commodity DRAM …
  latency reduction achievable without additional circuits and the circuits
  required for further performance gains".
- **Inferred.** "Circuit-change-free" in the project sense most plausibly
  means *PRADA's level*: new command encodings and BLSA/PU control timing are
  allowed; added datapaths, muxes, decoders, mat-select latches are not. This
  is not stated as a project decision anywhere. → **Decision C0** (§7).

### 1.2 What a commodity rank forces

- **Verified (profile).** The DDR4 placement profile is 8 chips × 16 mats ×
  512 cells = 65,536 bitlines per Bank/subarray row
  (`src/ramulator/dram/pud_location_ddr4.cpp:36-57`); logical mats 0..127
  span all eight chips.
- **Inferred.** A DDR4 rank broadcasts every ACT/PRE to all eight chips, so a
  commodity PuD command necessarily acts on the **whole rank row** of one
  Bank/subarray, i.e. `MatRange{0,127}` = `FULL_MAT`. Any narrower range
  (a single chip's 16 mats, or a sub-chip range) requires MIMDRAM
  fine-grained mat selection and, across chips, per-chip command targeting;
  both are circuit/interface changes.
- **Verified (MIMDRAM reference).** GB-MOV adds a 2:1 mux per global-SA set
  ("the hardware modification that creates the inter-mat path",
  `docs/pud/references/mimdram-inter-column-data-movement.md:437-441`).
  LC-MOV uses the existing local column-select/HFF path, and MIMDRAM "states
  that no additional hardware modification is required for the intra-mat
  interconnect" (`…:287-290`, O10 p.44), but it relies on keeping the HFF
  enable high across `PRE` (`…:332-334`) and on mat selection to target a
  range (`…:298-299`). The coordinator's statement that LC needs a circuit
  change is therefore **not** what the cited source says for LC on a full
  range. → **Decision C1** (§7).

Consequence (Inferred): under C0 = "PRADA level" and C1 = "no LC/GB",
a circuit-change-free kernel is a sequence of full-rank-row PRADA primitives
(RowCopy / MAJ3 / MAJ5 / NOT / NOT_COPY) per Bank/subarray, plus ordinary
host RD/WR. Any reduction **across bitlines** must be done by the host.

---

## 2. Layouts in the slides

### 2.1 The non-MIMDRAM "d/u" family (O10 Background + Motivation)

All of these use only same-column, row-wise operations (no MOV appears in the
figures or in the O10 p.27–28 breakdown categories).

- **Placement rule (O10 p.11, Verified).** Operands and destination must be
  in the same columns of the same subarray; an element is stored in
  bitslice-vector (BV) form, one INT4 element = 4 rows, one FP8 element = an
  "FP8 slot" of 8 rows in one bitline.
- **Temporary rows (O10 p.12, Verified).** Subarray = operand rows + result
  rows + temporary rows, the latter split into PuD-operation temporaries
  (ADD/MUL), PuD-macro temporaries (e.g. GEMV), and "zero and one" constants
  used by MAJ3/MAJ5.
- **Reduction degree d (O10 p.13, Verified).** FP8 dot product
  `[1,4]×[4,1]`:
  - d=1: 4 columns × 8×2 rows (q slot above k slot); 4 partial sums
    (products) go "To processor".
  - d=2: 2 columns × 8×4 rows; column 0 stacks q0,q1 / k0,k1, column 1
    stacks q2,q3 / k2,k3; 2 partial sums.
  - d=4: 1 column × 8×8 rows (q0..q3 over k0..k3); 1 partial sum.
  - Generally (Inferred): each column holds d consecutive elements of q and
    of each key; a length-K dot product uses K/d columns and returns **K/d
    partial sums** to the host.
- **Input reuse u (O10 p.14, Verified).** FP8 GEMV `[1,4]×[4,2]`:
  u = number of keys stacked in the same columns under one q copy.
  (d,u)=(1,1): q replicated per key (8 columns, `q0..q3 q0..q3` over
  `k0..k7`). (1,2): 4 columns, q row, k0..k3 row, k4..k7 row. (2,1): q stacks
  replicated twice. (2,2): 2 columns, **8·d(u+1) = 8×6 rows**; q is written
  "From processor" once per column group.
- **Throughput-oriented execution (O10 p.15, Verified).** Many dot products
  are placed side by side to fill a subarray: two key heads `[1,4]×[4,2048]`
  in 2048 columns × 8×12 rows (each column: Q stack + two keys, i.e.
  d=4, u=2, 12 slots); columns 0..1023 key head 0 with Q0, 1024..2047 key head
  1 with Q1/Q2 copies.
- **Computation order (O10 p.19, p.25, Verified).** For (2,2) the PuD
  computes the dot products for keys k0..k3 then reuses the same q for
  k4..k7; "Output data movement" is drawn after each step. "The number of PuD
  ADDs per dot product increases with reduction degree"; "the number of
  sequentially processed dot products … increases with input reuse".
  Inferred per q copy: `u·d` MULs and `u·(d-1)` ADDs, each a full-row
  operation over all columns at once.
- **GEMM (O10 p.22, Verified).** `[2,4]×[4,2]`: the second query is a
  **separate input data movement into the same q rows** after the first
  query's dot products; K is reused; outputs are moved for each query.
  Inferred: GQA GEMM = G sequential GEMVs over a resident K, with per-query Q
  (re)write and per-query partial-sum readout.
- **Row budget (O10 p.20, Verified).** 512-row subarray: Q/K 58 FP8 slots
  (464 rows), GEMV partial sum 1 FP8 slot, GEMV temporary 2 FP8 slots, ADD
  temporaries 22 rows, zero/one 2 rows → `d(u+1) ≤ 58`.
  With 44 ADD temporaries: 55 slots (O10 p.33).
- **Data movement (O10 p.21, p.23, Verified numbers; Inferred formula).**
  Every cell equals `G·(1/u + 1/d)` of the processor-only K bytes
  (e.g. GEMV d=4,u=8 → 0.375; GEMM G=4 d=4,u=8 → 1.50; d=1,u=1 → 2.00/8.00).
  Input term = Q replicas `G·L·K/u` bytes; output term = partial sums
  `G·L·K/d` FP8 values; resident K is not counted.
- **Results (O10 p.26–28, Verified).** Points (d,u) = (4,8) and (8,4); bars
  = input data initialization, PuD MUL, PuD ADD, processor-side reduction;
  PuD side "measured with a Ramulator2-based PuD simulator", processor side
  analytical. **Unknown:** how these d/u PuD numbers were produced — the
  repository has no d/u generator (§3, §4).

### 2.2 MIMDRAM-dependent layouts (O10 backup p.44–51; S9/FP via requirements report)

- O10 p.46: MIMDRAM places different queries in separate MAT ranges, which
  duplicates K by group size (mat-level parallelism; dropped by the user).
- O10 p.47–48: dot-product packing, 4 × 128-column slices per 512-column MAT,
  Q replicated four times per MAT.
- O10 p.49–50: element-wise MUL, then **LC-MOV + FP8 ADD** reduce 128
  products to four partial sums per slice; the processor accumulates the
  four partial sums.
- O10 p.51: Llama 3.1 8B: 2 chips × 16 banks × 16 MATs × 4 keys per query.
- S9/FP (via requirements report): MAT-range layouts, LC/GB reduction, the
  Llama 70B `[8,128]` chip-h ↔ query-h layout implemented today.

### 2.3 Other ideas in O10

- **Extra temporary rows (O10 p.29–33).** Retaining several copies of an
  input and **multi-destination RowCopy** (`A_s*(X)-A(Y)-A(Z)-P`, also PRADA
  p.4) cut DRAM commands ≥20%; UINT2 MUL 8→16 temporary rows: RowCopy
  commands 44→26, total 88→70, 1,620→1,116 cycles. Cost: 58→55 FP8 slots.
- **MAJ5 / 5RA (O10 p.40).** MAJ5 reduces commands [PRADA]; its use shapes
  the temporary-row techniques.
- **Scaled numeric format (O10 p.37–38).** MXINT8: one 8-bit shared exponent
  per 32 INT8 elements; dot product = exponent multiplication + INT8
  element-wise multiplication + "reduction with INT8" + final multiplication.
- **SALP (O10 p.36, p.54).** Ideal 64-subarray linear scaling; out of scope
  here (PAGE investigation).

---

## 3. Classification of current code and decisions

(a) circuit-change-free, reusable as is; (b) MIMDRAM-specific, bypass;
(c) ambiguous / needs a decision. All rows Verified at the cited lines unless
marked.

| Feature | Class | Evidence |
| --- | --- | --- |
| PRADA command set `ACT_PUD_OC/ACT_PUD/ACT_PUD_S/ACT_PUD_S_OC/N/PREpb`, five primitive sequences | (a) given C0 | `src/ramulator/controller/pud_sequence.cpp:34-51`; `docs/pud/references/pud-primitives.md:25-89`; PRADA Tables 1–2 |
| PRADA-derived phase timing, per-destination RowCopy increment, width-independent compute cost | (a) | `docs/pud/decisions/pud-prada-commands-and-timing.md`; `mimdram-execution-and-timing.md:41-46` |
| PuD activations exempt from `tRRD`/`tFAW` | (a) per PRADA p.6, but (c) for peak power / SALP | `pud-prada-commands-and-timing.md:121,173,204` |
| `FULL_MAT` construction token → `MatRange{0, logical_mats-1}` | (a) | `src/ramulator/dram/pud_location.h:61-64,200`; `pud_location.cpp:109`; `ddr4-pud-unified-substrate.md:38-74` |
| `PUD_TRACE 2` grammar with explicit `first last` mat endpoints; `0 127` is the full DDR4 row | (a) | `src/ramulator/frontend/impl/memory_trace/pud_trace.cpp:141-161` |
| CHAIN dependency model (one outstanding request per chain) | (a), but lacks host RD/WR records (H1) | `pud_trace.cpp:205-244` |
| Controller PuD admission/first-fit/terminal recovery; Bank-level parallelism across Banks | (a) | `src/ramulator/controller/pud_execution.cpp:34-317`; `controller_base.cpp:536-584` |
| Same-subarray **concurrent execution on disjoint mat footprints** | (b) — never exercised if every request is full-row (Inferred) | `mimdram-execution-and-timing.md:24-25,182-195` |
| No PuD in another subarray of a busy Bank (no-SALP) | (a) today; to be replaced by the PAGE decision | `mimdram-execution-and-timing.md:184-186` |
| Operation lowering (`PhysicalRowLayout`, `lower_to_physical`, minimal temporary-row coloring), INT8/FP8-E4M3/FP8-E5M2 ADD/MUL (also INT4/UINT4/FP4 single-op) | (a) — layout-agnostic local-row mapping | `tools/pud_operation_generator/lowering.py:76,566-665,683`; `README.md:9-30`; requirements: E4M3 ADD 22 temp rows / 1,331 primitives, MUL 12 / 318 (run of `operation_requirements()`) — matches S9 p.37 and O10 p.20 |
| Physical replay (`execute_physical`) and FP8 scalar references | (a) | `tools/pud_operation_generator/physical_replay.py:34,131`; `tools/pud_gemv_generator/validation.py:4-8` |
| Constant rows precolored, initialization left to a higher layer | (a) but e2e must account initialization | `pud-operation-physical-lowering.md:40-46` |
| Fixed minimal temporary-row allocation (no "more temporaries" knob, no generated multi-destination RowCopy policy) | (c) — O10 p.29–33 idea not expressible | `lowering.py:624-648` |
| LC-MOV request type, ranged LC over all mats | (c) — Decision C1 | `pud_sequence.cpp` LC sequence `ACT_MOV,RD_MOV,PREpb,ACT_MOV,WR_MOV,PREpb` (audit §A); `pud_gemv_generator/generator.py:244-260` |
| GB-MOV, directed chip-local `gb_successor` topology, GB fold | (b) | `pud_location.h:137-138`; `src/ramulator/controller/pud_request_validation.cpp:57-61,117-119`; `generator.py:294-304` |
| HFF width H=4 grouping, `burst_to_group`/`bit_to_slot` | (a) as burst↔bitline mapping for host RD/WR; (b) as movement width | `pud_location_ddr4.cpp:53-55` |
| GEMV baselines `MIMDRAM-InterMatFirst` / `-IntraMatFirst` (horizontal element-per-bitline layout, MatRange slots, LC/GB trees) | (b) | `tools/pud_gemv_generator/generator.py:12-15,262-321`; `pud-gemv-gemm-workload.md:139-180` |
| Legacy DDR4 GEMV placement (K-mat range slots in one chip) | (b) | `generator.py:108-128`; `pud-gemv-gemm-workload.md:211-244` |
| Packed GEMV (chip-local 16-mat paths, `_group_placement`, `_fuse_group` per chip) | (b) — sub-row ranges, one command per chip path | `generator.py:28-44,47-105,161-166`; `pud-gemv-gemm-workload.md:246-327` |
| Length domain `N % H == 0` | (b) (movement artifact) | `generator.py:140-141`; `pud-gemv-gemm-workload.md:182-191` |
| Shared-K GEMM: cross-chip fusion to `MatRange 0..127`, 16 Bank CHAINs, two row bands | compute (a); LC reduction (c); fixed Llama-70B shape (c) | `tools/pud_gemm_generator/generator.py:34-120`; `_relocate` rejects GB `:22-23` |
| Measurement boundary "after placement/replication, excludes loading/readout/host fold", `NoRefresh` | to be superseded for e2e | `pud-gemv-gemm-workload.md:369-376`; `experiments/pud_gemm.py:107-108` |
| `rows_per_subarray = 1024` in DDR4 profile vs O10 p.20/p.52 512-row MAT | (c) — Decision L5 | `pud_location_ddr4.cpp:51`; `mimdram-geometry-and-placement.md:143-164` |
| Placement profile name/identity `MIMDRAM_DDR4_8Gb_x8_v1` | (a) geometry reusable; naming only | `tools/pud_gemv_generator/targets.py:9-13` |

---

## 4. Can the simulator run a full-row-only GEMV/GEMM today?

- **Verified: no profile, flag or generator produces a full-row-only,
  movement-free GEMV/GEMM.** `PROFILES` contains only the six MIMDRAM
  baseline×format names (`generator.py:12-15`); there is no LC/GB disable
  switch.
- **`hypo_gemm.sh` (Verified).** Runs `experiments.pud_gemm` for the fixed
  `Q[8,128] × K[128,2048]` DDR4-packed GEMM with
  `MIMDRAM-{InterMatFirst,IntraMatFirst}-{int8,fp8-e4m3,fp8-e5m2}`. Generating
  one Bank fixture (`_generate(..., banks=(0,), local_outputs=64)`): **every
  request, compute and LC, uses `MatRange 0..127`** (full rank row); no
  GB-MOV. FP8-E4M3 per Bank: RowCopy 9,556, MAJ3 3,138, MAJ5 392, NOT 468,
  NOT_COPY 392, LC-MOV 1,984 (15,930 requests). The InterMatFirst and
  IntraMatFirst INT8 traces are **byte-identical** (3,668 requests), as the
  decision predicts (`pud-gemv-gemm-workload.md:365-367`). So the two
  "profiles" in `hypo_gemm.sh` exercise the same workload; the only
  non-PRADA element is the full-range LC-MOV reduction tree
  128→64→32→16→8→4.
  Inferred: if C1 accepts full-range LC as circuit-change-free, the existing
  GEMM already runs without mat-level parallelism or GB; otherwise it is the
  closest existing artifact but not compliant.
- **`hypo_gemv.sh` (Verified).** Runs `experiments/pud_gemv_baseline.py`
  for targets DDR4-packed, GDDR7, HBM3 × the selected baseline(s) × three
  formats × paired (M,N). On DDR4-packed (M=64): N=4 → only MUL, but in a
  1-mat range (`fused_range_widths` = 1); N=128 → 16-mat chip-local ranges +
  992 LC-MOV; N=2048 → 16-mat ranges, 16,256 LC-MOV and 1,536 GB-MOV. All
  DDR4-packed GEMV runs use sub-row (chip-local) MatRanges → mat selection and
  per-chip commands → (b). GDDR7/HBM3 are outside the current DDR4 scope.
- **Inferred: the C++ substrate needs no change** to execute full-row
  requests (explicit `0 127` endpoints already parse and resolve; compute
  timing is width-independent). Disjoint-range concurrency is simply never
  triggered.

---

## 5. Reduction without inter-column movement

### 5.1 What the slides choose

**Verified (O10 p.13–14, p.19–23).** Reduce *within a column* first, by
stacking `d` elements of each vector vertically (d(u+1) FP8 slots per column)
and using full-row MUL and ADD; return the remaining `K/d` partial sums per
dot product to the host, which accumulates them ("processor-side reduction",
O10 p.27–28). Increase `u` to amortize host-written Q replicas. Capacity
couples them: `d(u+1) ≤ 58` (512-row subarray). Inferred: horizontal (d=1)
without LC = the current GEMM layout minus its LC tree, i.e. read back all
128 products per output.

### 5.2 Volumes (Inferred from the O10 formula; ideal transposition, FP8 partial sums)

Per KV-head instance, Score `[G,128]×[128,L]`, K bytes `128·L`:

| Quantity | Formula | Llama 3.1 8B, L=2048, G=4, (d,u)=(4,8) |
| --- | --- | --- |
| Q written (replicas) | `G·128·L/u` B | 128 KiB |
| Partial sums read | `G·128·L/d` B | 256 KiB |
| Host adds (Score) | `G·L·(128/d − 1)` | 253,952 |
| Bitlines used | `128·L/(d·u)` | 8,192 (1/8 of a rank row) |
| Full-row ops per query | `u·d` MUL + `u·(d−1)` ADD | 32 MUL + 24 ADD |
| Normalized movement | `G(1/u+1/d)` | 1.50 |

Inferred: one rank row (65,536 bitlines) holds 8 such instances; 8 KV heads ×
batch 16 = 128 instances ≈ 16 subarray row-sets per layer, which maps
naturally onto 16 Banks (or onto PAGE subarray groups).

Inferred burst mapping: with the profile's group mapping one 64 B burst
carries one bit of one Group (4 positions) in all 128 mats
(`pud_location_ddr4.cpp:53-55`), so a BV slot spanning whole Groups across
all mats costs exactly `bytes/64` bursts — no amplification arises if the
layout fills whole Groups, consistent with the user's ideal-transposition
assumption.

### 5.3 Context `S×V` (not in any slide)

**Verified absent** in all decks (requirements report §2.1) and in code.
Inferred shape: `[G,L]×[L,128]` per KV head; reduction over `L`. The same d/u
idea applies with roles swapped: each column stacks `d` consecutive tokens of
`s` and of `u` V-channels; partial sums `G·128·L/d`, S replicas `G·L·128/u`,
same `G(1/u+1/d)` normalization. Differences that need decisions: S is
rewritten in full every step (softmax renormalizes), S precision (FP8? which
variant), V append places one token into slot `t mod d` of `128/u·…` columns,
and the tail when `L mod d ≠ 0` (zeroed S is only safe if unused V slots hold
finite values; FP8 NaN×0 = NaN).

### 5.4 What a generator would need (summary; details in §6)

A new layout family (vertical d/u stacking, full-row only), a Score
GEMV/GEMM driver (G sequential queries over resident K), a Context driver,
partial-sum slot management that interleaves with host readout, FP8 handling
through the existing lowering, and layout metadata describing every host
WR/RD and host add.

---

## 6. Gap list for a circuit-change-free workload path

Size: S < 150 lines, M 150–500, L > 500 (Python/C++ incl. tests; rough).

| # | Component | Plugs into | Size | Depends on | Kind |
| --- | --- | --- | --- | --- | --- |
| F1 | d/u vertical-stack layout allocator (slot rows for Q/K or S/V, partial-sum, macro temporaries, ADD temporaries, constants) per Bank/subarray row-set | `PhysicalRowLayout`, `operation_requirements()` (`lowering.py:76`, `requirements.py`) | M | L1–L5, C0 | Decision then mechanical |
| F2 | Score GEMV/GEMM driver: per query, `u·d` MUL + `u·(d−1)` ADD at `MatRange 0..127`; G queries sequential | `lower_to_physical`, `PUD_TRACE 2` writer (`generator.py:368-398`) | M | F1, L6, F4 | mechanical after decisions |
| F3 | Context `S×V` driver | same as F2 | M | F1, L7 | Decision then mechanical |
| F4 | Partial-sum slot lifetime vs host readout (1 slot per O10 p.20 forces RD between the `u` steps and between queries) | CHAIN ordering + host RD records (audit H1) | S–M | L6, H1/D7 | Decision |
| F5 | Layout metadata: per-step WR set (Q/S replicas, new K/V append, constants), RD set (partial sums), host-add counts, FLOP numerator `2·G·128·L` | layout JSON schema (new, like GEMM schema v1) | S | F1–F3 | mechanical |
| F6 | Functional replay for full-row d/u traces (FP8 references, host fold order) | `execute_physical`, `scalar_operations` (`pud_gemv_generator/validation.py:12,69`) | M | F2/F3, L8 | mechanical (fold order is a Decision) |
| F7 | Full-row-only guard: generator assertion (all requests `0..127`, no LC/GB); optional runner/C++ rejection of sub-row ranges | generator; `pud_request_validation.cpp` | S | C0, C1 | mechanical; C++ enforcement needs approval |
| F8 | Runner + script (`experiments/…`, `hypo_*`-style) reporting PuD phase latency, request/command counts, peak inflight, per-step volumes | `experiments/pud_gemm.py` pattern | S–M | F2/F3 | mechanical |
| F9 | KV-cache residency/capacity map (heads × batch × layers × L onto Banks/subarrays/column ranges; append position) | new placement function; `LocationResolver` capacity | M | L4, L5, PAGE decision | Decision |
| F10 | Precision/format extensions: FP8 partial sums reuse existing profiles; MXINT8 needs wider INT accumulation (INT16/INT32 ADD lowering) and exponent handling | `tools/pud_operation_generator` builders | M–L | L8, L9 | Decision |
| F11 | Optional "extra temporary rows"/multi-destination RowCopy policy in lowering (O10 p.29–33) | `allocate_physical_rows` (`lowering.py:566-665`) | M | L10 | Decision; affects capacity `d(u+1)` |
| F12 | Measurement boundary for e2e (include load/readout; refresh on?) | runner; supersedes `pud-gemv-gemm-workload.md:369-376` for this path | S | audit D8/D10/D11 | Decision |

Dependencies with the other workstreams:

- **(i) SALP / PAGE same-offset activation.** Inferred: the d/u layout uses
  the same local-row roles in every subarray, so it satisfies a same-offset
  constraint naturally; F1 must keep role→local-row offsets identical across
  a PAGE group, and F2/F3 would emit one request per group instead of per
  subarray. Needs the PAGE request/footprint representation (subarray set)
  and conflict rules that replace `mimdram-execution-and-timing.md:184-186`.
  Host writes/reads remain per-subarray rows (ordinary WR/RD do not use
  PAGE). Constants and Q/S replicas must exist in every participating
  subarray (more host writes or in-subarray RowCopy from a host-written
  copy — RowCopy cannot cross subarrays). F9 depends on the group size.
- **(ii) Host READ/WRITE traffic.** F4/F5 feed audit gaps H1–H3/D7/D8:
  a frontend mixing ordinary RD/WR with PuD CHAINs, `inverse`/burst mapping
  exposure, and phase ordering. Under the accepted Bank-scope protection
  (`mimdram-execution-and-timing.md:214-219`), readout of a Bank waits for
  its PuD work; other Banks can overlap (pipelining is Decision D10).
- **(iii) Energy plugin.** Full-row-only requests make per-command energy
  simpler (always 65,536 bitlines/row; `cell_count` constant), but PAGE
  multiplies activated subarrays per command; FLOPS/J numerator comes from F5;
  peak power interacts with the `tRRD/tFAW` exemption (audit E1–E8, D1–D6).

---

## 7. Decision questions (none chosen)

- **C0 Circuit-change boundary.** Is PRADA's level (new `A`/`A_s`
  split, `N` command, modified PU control; PRADA p.1, p.3–4) the
  "no circuit change" baseline? Alternatives: (a) yes, PRADA as is (current
  substrate); (b) stricter commodity (ComputeDRAM-like timing violation
  only; no `N`, NOT via stored complements — PRADA p.8 reports 40–53% lower
  throughput), which needs a different primitive library.
- **C1 Full-range LC-MOV.** MIMDRAM says the intra-mat LC path needs no
  added hardware but HFF-enable retention across `PRE` and range targeting.
  Alternatives: (a) exclude LC entirely (pure d/u; host reduces K/d partial
  sums); (b) allow LC only over the full rank row (current GEMM becomes
  compliant); (c) treat LC as a "circuit-required" variant reported
  separately (O10 p.39 "circuits required for further gains").
- **L1 Layout family scope.** Implement only the O10 d/u vertical family,
  or also the horizontal d=1 "current GEMM minus LC" baseline for
  comparison?
- **L2 (d,u) selection.** Sweep (as O10 p.21/23), fix (4,8)/(8,4) as in
  O10 p.27–28, or derive from capacity per shape?
- **L3 Row budget per column.** Adopt O10 p.20 (1 partial-sum slot,
  2 macro temporary slots, 22 ADD temporaries, 2 constants) or derive from
  the lowering per format (E5M2: 17, INT8: 6 ADD temporaries; MUL needs
  fewer) as the GEMM decision does (`pud-gemv-gemm-workload.md:424-430`)?
  Serial accumulation (2 temp slots) vs tree?
- **L4 Mapping of dot products to bitlines/rows.** Column ordering of the
  K/d column groups across Groups/mats/chips, and how heads × batch fill a
  rank row (O10 p.15 packs heads side by side).
- **L5 Subarray rows.** Keep the profile's 1,024 rows/subarray (consistent
  with 64 subarrays × 1,024 = 65,536 rows/bank and PRADA Fig. 1) or use
  O10's 512 (inconsistent with 64 subarrays/bank for 8Gb x8, O10 p.20, p.52,
  p.54)? Changing the profile would alter the frozen DDR4 baselines; a new
  profile variant would not.
- **L6 GEMM and readout scheduling.** G queries sequential with Q rewrite
  (O10 p.22) vs multiple Q stacks resident (more slots, smaller u); one
  partial-sum slot with interleaved readout vs `u` result slots read once.
- **L7 Context layout.** V layout and append rule, S precision/format,
  S replication by host writes, tail handling when `L mod d ≠ 0`.
- **L8 Arithmetic/precision.** Keep the Accepted "every visible result in
  input format" rule (FP8 partial sums; INT8 low-8-bit wrap,
  `pud-gemv-gemm-workload.md:360-365`) or allow wider accumulators; host fold
  order for validation.
- **L9 MXINT8 / scaled formats.** In scope for this step or later?
  Requires wider INT accumulation and block-exponent handling.
- **L10 Extra temporary rows.** Model O10 p.29–33 multi-copy policy now,
  or leave the minimal-coloring lowering?
- **L11 Workload shapes.** Llama 3.1 8B `[4,128]` (O10 p.45–52) and/or
  GPT-3 6.7B MHA GEMV and/or the implemented Llama 70B `[8,128]`.

---

## 8. Existing documents that would need a scope note or supersession (not edited)

| Document (lines) | Why |
| --- | --- |
| `docs/pud/decisions/pud-gemv-gemm-workload.md:139-145` | "Exactly two active evaluation baselines … no generic GEMV profile" — a third (d/u) family contradicts it |
| `…pud-gemv-gemm-workload.md:19-20, 237-238, 326, 401-402` | no-SALP statements (PAGE) |
| `…pud-gemv-gemm-workload.md:352-376` | fixed `[8,128]` GEMM shape; measurement boundary excludes loading/readout; NoRefresh |
| `docs/pud/decisions/mimdram-execution-and-timing.md:21-28, 182-195` | hybrid mat-scoped boundary and same-subarray disjoint-footprint concurrency: substrate capability unused by the circuit-change-free path |
| `…mimdram-execution-and-timing.md:105-130` | completion boundary "four residuals per domain" is MIMDRAM-path specific; d/u returns K/d partial sums |
| `…mimdram-execution-and-timing.md:184-186` | no-SALP rule, to be replaced by the PAGE decision |
| `docs/pud/decisions/mimdram-geometry-and-placement.md:143-164` | 1,024 local rows/subarray vs O10's 512 (L5) |
| `docs/pud/decisions/pud-multistandard-substrate.md:28, 140, 235, 474` | no-SALP and "no energy" scope statements |
| `docs/pud/decisions/pud-prada-commands-and-timing.md:121, 173, 204` | `tRRD/tFAW` exemption: still valid per PRADA p.6, but relevant to peak power and PAGE |
| `docs/pud/decisions/pud-operation-physical-lowering.md:40-46` | constant initialization left to a higher layer; e2e must cost it |
| `docs/pud/ddr4-pud-user-guide.md` (GEMV/GEMM sections) | describes only MIMDRAM baselines and the preplaced boundary |
| `docs/pud/README.md` | index must list this investigation (and the other 2026-11-20 snapshots) |

`ddr4-pud-unified-substrate.md` (`FULL_MAT`) and the lowering decision's
row-mapping rules remain applicable unchanged (Inferred).

---

## Evidence boundary

Verified statements cite O10 slides, PRADA pages, source/doc lines at
`bf97dd2`, or in-memory generator runs (GEMM one-Bank fixture; packed GEMV
M=64, N∈{4,128,2048}). S9/FP content is second-hand from the requirements
report. How the O10 d/u PuD timings were produced, whether LC-MOV's HFF
retention counts as a circuit change, and PAGE's physical constraints are
Unknown from this repository.
