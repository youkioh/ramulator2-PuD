# PuD documentation index

Entry point for the Processing-using-DRAM (PuD) extension of Ramulator2.
This page only maps documents; each linked document is the authority for its
own content. Working rules for the documents live in
[AGENTS.md](../../AGENTS.md#project-documents).

## Where to start

1. [DDR4 PuD user guide](ddr4-pud-user-guide.md) — how to configure and run
   the canonical PuD substrate.
2. [Adding PuD primitives](adding-pud-primitives.md) — development playbook
   for adding new primitives.
3. The current decisions below, grouped by modeling boundary.

## Current decisions (`decisions/`)

These are current project authority. Historical decisions are in
[`decisions/superseded/`](decisions/superseded/); each points to its successor.

### DDR4 substrate, commands, and timing

- [ddr4-pud-unified-substrate](decisions/ddr4-pud-unified-substrate.md) —
  canonical public DDR4 PuD execution model, `FULL_MAT`/`MatRange` selection,
  and `DDR4_PuD` standard reuse and isolation.
- [pud-prada-commands-and-timing](decisions/pud-prada-commands-and-timing.md) —
  `ACT_PUD*` and `N` command identities, request-level primitives, and the
  DDR4 PRADA timing derivation, bus occupancy, and activation-window rules.

### MIMDRAM geometry, execution, and timing

- [mimdram-geometry-and-placement](decisions/mimdram-geometry-and-placement.md) —
  address/CellID contract, DDR4 x8 placement profile, footprints, movement
  payload, and compute effects.
- [mimdram-execution-and-timing](decisions/mimdram-execution-and-timing.md) —
  experiment boundary, request boundary, footprint conflicts, lifecycle and
  maintenance, no finite control-engine capacity, LC/GB sequences, target
  transport, timing graphs, and movement statistics.

### Operation lowering and workloads

- [pud-operation-physical-lowering](decisions/pud-operation-physical-lowering.md) —
  lowering symbolic primitive traces to physical local rows.
- [pud-gemv-gemm-workload](decisions/pud-gemv-gemm-workload.md) — reduction
  over the directed GB topology, GEMV baselines and length domain, legacy and
  packed GEMV placement/fusion, shared-K GEMM, and the fused dot-product
  operation (INT32/FP32 result).

### Multistandard (DDR4 / GDDR7 / HBM3)

- [pud-multistandard-substrate](decisions/pud-multistandard-substrate.md) —
  common substrate architecture, GDDR7/HBM3 bindings, and common trace and
  frontend admission.

## Proposed decisions (pending user review)

Delegated by the user on 2026-11-20 (core choices 1A, 2A, 3A) and recorded as
`Status: Proposed` for batch review. They govern the energy and end-to-end
attention work; the Accepted decisions above remain authority for existing
paths (each affected one carries a dated scope note).

- [pud-fullrow-salp-du-workload](decisions/pud-fullrow-salp-du-workload.md) —
  circuit-change-free full-row PRADA path, PAGE-style `k`-subarray sets,
  d/u Score/Context layouts, and (§10a) the 512-row r512 geometry with split
  Score/Context subarrays and the whole-DRAM KV capacity model.
- [pud-energy-power-model](decisions/pud-energy-power-model.md) — `PuDEnergy`
  plugin, DDR4 IDD constants, `k` scaling, background/refresh, peak power.
- [pud-e2e-attention-host-model](decisions/pud-e2e-attention-host-model.md) —
  `PUD_TRACE 3` phases and host RD/WR, CPU host costed with AttAcc's layer
  formulation (§5), measurement boundary, baselines, scale-down rule.

## References (`references/`)

Technical source material. Not project decisions.

- [pud-primitives](references/pud-primitives.md) — PuD primitive overview.
- [pud-fused-dot-baseline-generation](references/pud-fused-dot-baseline-generation.md) —
  how the baseline primitive sequence of the fused dot product is generated
  (SIMDRAM Step 1/2, Amarù et al. Algorithm 1, PRADA MAJ5), with graphs,
  sequences, and measured results (Korean).
- [ddr4-pud-timing-reference](references/ddr4-pud-timing-reference.md) — DDR4 PuD timing.
- [mimdram-geometry](references/mimdram-geometry.md) — MIMDRAM geometry.
- [mimdram-inter-column-data-movement](references/mimdram-inter-column-data-movement.md) — MIMDRAM LC/GB movement.
- [mimdram-data-mapping-and-vector-reduction](references/mimdram-data-mapping-and-vector-reduction.md) — MIMDRAM data mapping and reduction.
- [gddr7-pud-modeling-reference](references/gddr7-pud-modeling-reference.md) — GDDR7 evidence and alternatives.
- [hbm3-pud-modeling-reference](references/hbm3-pud-modeling-reference.md) — HBM3 evidence and alternatives.
- [gpu-pud-gemv-programming-model](references/gpu-pud-gemv-programming-model.md)
  and its [`.cu` specification](references/gpu-pud-gemv-programming-model.cu) —
  project GPU-PuD GEMV programming model.

Dated investigations and audits are in
[`references/investigations/`](references/investigations/). The 2026-11-20
energy and end-to-end snapshots are:

- [slides requirements](references/investigations/2026-11-20-e2e-attention-requirements-from-slides.md)
- [energy/e2e simulator audit](references/investigations/2026-11-20-energy-e2e-simulator-audit.md)
- [host+PuD methodology survey](references/investigations/2026-11-20-e2e-host-pud-methodology-survey.md)
- [energy in prior PuD simulators](references/investigations/2026-11-20-energy-prior-pud-simulators.md)
- [energy tools and integration options](references/investigations/2026-11-20-energy-tools-and-integration-options.md)
- [PAGE same-offset SALP](references/investigations/2026-11-20-page-same-offset-salp.md)
- [scale-down validity](references/investigations/2026-11-20-scale-down-validity.md)
- [circuit-change-free PuD gap](references/investigations/2026-11-20-circuit-change-free-pud-gap.md)
- [corrected FP8 arithmetic cost](references/investigations/2026-11-20-fp8-corrected-arithmetic-cost.md)
  (opt-in corrected FP8 ADD/MUL levels; exploration, not a decision)
- [e2e attention latency/energy results](references/investigations/2026-11-20-e2e-attention-energy-results.md)
  (headline §11: gpt3-6.7b and llama3.1-8b at the capacity-derived batch on
  the 512-row geometry, weights in separate memory: capacity, `k` gain,
  PuD vs processor-only under the AttAcc host model, SALP/host/format
  sensitivities, K/V placement; §5–§10: the slides-batch, 1,024-row lighter-load regime;
  data and scripts in `experiments/pud_e2e_results/`)
- [host-compute measurement methodology](references/investigations/2026-11-24-host-compute-measurement-methodology.md)
  (2026-11-24: precedent, soundness review, and the host-kernel measurements
  on the EPYC 9335, incl. the 2026-11-26 headline-size unit; no longer a
  model input, a supporting check; data in `experiments/host_kernels/`)

## Plans (`plans/`)

No active plan. The most recent completed plan is
[pud-energy-e2e-implementation-plan](plans/completed/pud-energy-e2e-implementation-plan.md)
— energy plugin, `k`-subarray substrate, `PUD_TRACE 3`, d/u generator, and the
e2e attention experiments (Phases 1–5).

Completed plans are historical records in
[`plans/completed/`](plans/completed/); source code takes precedence over
their status statements.
