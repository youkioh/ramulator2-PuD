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
  packed GEMV placement/fusion, and shared-K GEMM.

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
  circuit-change-free full-row PRADA path, PAGE-style `k`-subarray sets, and
  d/u Score/Context layouts.
- [pud-energy-power-model](decisions/pud-energy-power-model.md) — `PuDEnergy`
  plugin, DDR4 IDD constants, `k` scaling, background/refresh, peak power.
- [pud-e2e-attention-host-model](decisions/pud-e2e-attention-host-model.md) —
  `PUD_TRACE 3` phases and host RD/WR, analytical CPU host (calibrated host
  compute rates, `sum`/`max` composition, §10), measurement boundary,
  baselines, scale-down rule.

## References (`references/`)

Technical source material. Not project decisions.

- [pud-primitives](references/pud-primitives.md) — PuD primitive overview.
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
  (Phase-5 sweep, regenerated with the calibrated host model: `k = 1` vs
  PAGE `k`, (d,u) decomposition, energy, peak power, host-rate break-even,
  validations; data and scripts in `experiments/pud_e2e_results/`)
- [host-compute measurement methodology](references/investigations/2026-11-24-host-compute-measurement-methodology.md)
  (2026-11-24: precedent, soundness review, and the stage-1 host-kernel
  measurement on the EPYC 9335; data in `experiments/host_kernels/`)
- [peak power and parallelism](references/investigations/2026-11-25-peak-power-and-parallelism.md)
  (2026-11-25: DRAM peak-power constraint taxonomy, PuD literature
  assumptions, peak decomposition, peak vs Banks and `k`, cost of an opt-in
  nRRD/nFAW activation window; follow-up: PRADA ref. [27], silicon-PIM power
  handling, BLP vs SALP limits reported separately, why SALP looks cheaper;
  third pass: activation-rate mechanism (VPP / array supply), PRADA tested
  per rail, HBM, per-rail ACT-equivalent token budget; fourth pass
  (2026-11-26): exhaustive PuD-literature and artifact survey of activation
  power treatment, taxonomy, per-wordline model tested, revised reference;
  fifth pass: PuD compute under-utilisation over Banks x `k` with tFAW off
  vs on (one subarray-primitive = one ACT, `k` > 4 not allowed), metric
  definitions and cross-check, alternative accountings;
  data, scripts and figures in `experiments/pud_peak_power/`)

## Plans (`plans/`)

No active plan. The most recent completed plan is
[pud-energy-e2e-implementation-plan](plans/completed/pud-energy-e2e-implementation-plan.md)
— energy plugin, `k`-subarray substrate, `PUD_TRACE 3`, d/u generator, and the
e2e attention experiments (Phases 1–5).

Completed plans are historical records in
[`plans/completed/`](plans/completed/); source code takes precedence over
their status statements.
