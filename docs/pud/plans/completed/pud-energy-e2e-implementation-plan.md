# Energy and end-to-end attention: implementation plan

Status: Completed (2026-11-20). Branch: `feature/pud-energy-e2e`. Phases 1–5
are done; Phase 5 results are in the
[e2e attention results report](../../references/investigations/2026-11-20-e2e-attention-energy-results.md)
(scripts and data in `experiments/pud_e2e_results/`). Phase-5 refinements
(fair v3 burst admission fix, sensitivity seams, load definitions) are
recorded in [pud-e2e-attention-host-model](../../decisions/pud-e2e-attention-host-model.md)
§10. This plan is a historical artifact; source code and the decisions take
precedence over its statements.

## Authority and context recovery

Read in this order; this plan repeats only the contracts needed to implement
and test.

1. [`AGENTS.md`](../../../../AGENTS.md) working rules.
2. Proposed decisions (delegated by the user on 2026-11-20; implement them as
   written, record any deviation as a question, do not silently change them):
   - [pud-fullrow-salp-du-workload](../../decisions/pud-fullrow-salp-du-workload.md)
     — full-row PRADA path, `k` subarray sets, d/u layouts (**W**).
   - [pud-energy-power-model](../../decisions/pud-energy-power-model.md) —
     `PuDEnergy` plugin, constants, peak power (**E**).
   - [pud-e2e-attention-host-model](../../decisions/pud-e2e-attention-host-model.md)
     — `PUD_TRACE 3`, host model, phases, baselines, scale-down (**H**).
3. Accepted decisions they build on (unchanged):
   [pud-prada-commands-and-timing](../../decisions/pud-prada-commands-and-timing.md),
   [mimdram-execution-and-timing](../../decisions/mimdram-execution-and-timing.md),
   [mimdram-geometry-and-placement](../../decisions/mimdram-geometry-and-placement.md),
   [pud-operation-physical-lowering](../../decisions/pud-operation-physical-lowering.md),
   [pud-multistandard-substrate](../../decisions/pud-multistandard-substrate.md).
4. Background only when needed: the eight `2026-11-20-*` reports in
   [`references/investigations/`](../../references/investigations/).

Build: `./build.sh` (or `cd build && cmake .. && make -j`). Python component
wrappers are generated from `RAMULATOR_PARSE_PARAM`: run
`python -m ramulator codegen` after adding C++ parameters or components; on a
merge conflict in generated files, rerun codegen instead of hand-merging.

## Global gates

**G-ID (byte-identical defaults).** Any Phase that changes shared C++ code or
shared generators must show that, with new features at defaults, existing
outputs are byte-identical to a pre-change build:

1. Before changing code, copy `python/`, `experiments/`, `tools/`, and
   `libramulator.so` to a scratch directory; run the baseline from there with
   `LD_LIBRARY_PATH` pointing at it (the extension's RUNPATH otherwise loads
   the worktree library and silently changes the "baseline").
2. Matrix: GEMV targets `DDR4`, `DDR4-packed`, `GDDR7`, `HBM3` x
   `MIMDRAM-InterMatFirst`/`-IntraMatFirst` x `int8`/`fp8-e4m3` x
   `(M=64,N=128)` and `(M=16,N=516)` (N=516 fails on GDDR7/HBM3 by design);
   GEMM `python -m experiments.pud_gemm --profile MIMDRAM-IntraMatFirst-int8`.
3. Compare trace, `layout.json`, `commands.csv.ch*`, `chains.csv`,
   `stats.json` byte for byte, ignoring only `simulation_wall_seconds`,
   `trace_generation_seconds`, and output paths.
4. Full suites `pytest tests tools` (about 31 min; 3,736 passed at `2ff33ca`).

**Verification tiers.** Work unit: focused new tests + directly affected
regressions + local diff review. Phase exit: full Phase diff review, Phase
regressions, `git diff --check`, plus the gate listed for the Phase.

## Dependencies and parallel worktrees

```text
            +-- P1 substrate (WT-A, serial: 1.1 -> 1.2 -> 1.3) --+
start ------+-- P2 WU2.1 plugin core, WU2.3 offline tool (WT-B) -+--> WU2.2 (k scaling) --+
            +-- P3 WU3.1, WU3.2 d/u generator (WT-C) ------------+--> WU3.3 (integration) -+--> P4 --> P5
```

- Run in parallel, separate `git worktree`s branched from
  `feature/pud-energy-e2e`: **WT-A** (Phase 1), **WT-B** (WU2.1 + WU2.3),
  **WT-C** (WU3.1 + WU3.2). File sets are disjoint except generated Python
  wrappers (`python/ramulator/controller_plugin/__init__.py`, frontend and
  controller wrappers) and `src/ramulator/controller/CMakeLists.txt` (one added
  line). Merge order: WT-A first, then WT-B, then WT-C; rerun codegen after
  each merge.
- Serial after WT-A merges: WU2.2 (needs `subarray_count`), WU3.3 (needs
  `PUD_TRACE 3`). Phase 4 needs Phases 1–3; Phase 5 needs Phase 4.

---

## Phase 1 — Subarray sets, `PUD_TRACE 3`, write completion

**Invariant.** With every new parameter at its default and version-1/2 traces,
all outputs are byte-identical (G-ID). A version-3 trace executes its phases
strictly in order, its WR/RD records as ordinary requests to the addressed
bursts, and its `k`-set requests as single lockstep requests under the
set-based conflict rule.

### WU1.1 `k`-set location, validation, conflicts, timing seam (C++)

Contract (W §3–5):

- `PuD::LayoutRegion::subarray_count` (int, default 1) in
  `src/ramulator/dram/pud_location.h`; a `compute_footprint(ExternalRow,
  MatRange, int subarray_count)` overload in `pud_location.cpp`; `cell_count`
  multiplied by `k`. The existing overloads keep `k = 1`.
- Validation (`src/ramulator/controller/pud_request_validation.cpp`): `k`
  power of two; `subarray % k == 0`; `subarray + k <= rows_per_bank /
  rows_per_subarray`; all operands share `(bank, subarray, k)`; `k > 1` only for
  RowCopy/MAJ3/MAJ5/NOT/NOT_COPY and the full mat range; `k <= cap`, where
  cap = `pud_subarray_set_max` (permitted 1, 2, 4, 8, 16; default 1), or
  subarrays per Bank when `pud_subarray_set_ideal = true` (default false).
- Conflicts (`src/ramulator/base/request.cpp`,
  `RequestLocations::conflicts`): same Bank and equal `(subarray, k)` -> the
  existing mat intersection; same Bank otherwise -> conflict.
- Timing: controller parameter `pud_salp_local_edge_penalty` (int CK, default
  0) is added to every invocation-local PuD edge checked for a request with
  `k > 1` (`check_pud_local_timing` path in `src/ramulator/dram/device.cpp`).
- Parameters are parsed in `ControllerBase::init_base` (or the PuD-capable
  controllers) and forwarded where validation and timing read them.

Tests (new `tests/unit_tests/test_pud_subarray_sets.py`; extend the
`_located_request` descriptor of `_ramulator_test` with `subarray_count`):
every rejection case above; the conflict matrix (same/different Bank x
equal/overlapping/disjoint/different sets x same/disjoint mats); a `k = 2`
MAJ3 has the `k = 1` latency (66 CK) with penalty 0 and `66 + p*e` with penalty
`p` over its `e` local edges; the ideal flag admits 32 and 64.

### WU1.2 `PUD_TRACE 3` in the PuDTrace frontend

Contract: H §3 exactly (grammar, phase semantics, WR/RD expansion, address via
`LocationResolver::inverse` of the burst's first cell aligned to
`burst_bytes`, rejection of LC/GB and of `latency_chain_ids` in v3, new
statistics). Implement in
`src/ramulator/frontend/impl/memory_trace/pud_trace.cpp`; the version-1/2 code
path must stay byte-for-byte equivalent in behavior.

Tests (new `tests/unit_tests/test_pud_trace_v3.py`): every grammar error;
phase `p+1` first submission is after phase `p` end; a HOST-only phase lasts
exactly `n` cycles; a phase with `HOST n` and short traffic lasts `n`; a WR
record of `count = 128` issues 128 WR commands whose `addr_vec`
(CmdTraceRecorder) equals `(ctx, row, burst)`; RD likewise; a v3 compute line
with `k = 1` produces the same command trace as the equivalent v2 line;
`k = 2` is rejected unless `pud_subarray_set_max >= 2`.

### WU1.3 Write completion and refresh with phases

Contract: `write_completion_delay` (bool, default false) in `ControllerBase`;
when true, Write retirement sets `depart = m_clk + nCWL + nBL` and completes
through `m_pending` (H §4).

Tests: default write completion unchanged (existing tests); with the flag a
WR-only phase ends `nCWL + nBL` later than without it; a v3 trace with
`AllBank` refresh, PuD phases, and RD/WR phases completes, with REFab never
issued while a PuD context of that rank is live (use the existing
`test_pud_conflicts.py` refresh fixture pattern).

**Phase-1 exit:** G-ID full (matrix + full suites), `git diff --check`, and a
fresh-context audit of the conflict, phase-scheduling, and completion changes
(shared controller/frontend semantics).

---

## Phase 2 — `PuDEnergy` plugin and offline energy tool

**Invariant.** The plugin is observation-only (the CmdTraceRecorder output is
identical with and without it), its derived constants equal E §2, its dynamic
categories equal the offline oracle, and its sliding-window peaks are exact on
hand-computed traces.

### WU2.1 Plugin core, `k = 1` (parallel, WT-B)

Contract: E §1–§3, §5, §6, §8. New
`src/ramulator/controller/plugin/impl/pud_energy.cpp`, registered as
`PuDEnergy` (`IControllerPlugin`), listed in
`src/ramulator/controller/CMakeLists.txt`. Parameters: every E §2 constant
(names as in the table), `preset` (default `DDR4_8Gb_x8_2400_MicronRevH`),
`wordline_increment`, `n_energy_fraction`, `oc_energy_fraction`,
`salp_periphery_fraction`, `io_energy_pj_per_bit`, `peak_windows_ck`
(default empty = `[nFAW, nRC, 1 us]`), `path` (required JSON output),
`trace_path` (optional), `trace_window_ck` (default the 1 us window).

Implementation rules: resolve command ids and per-id energy, category, and
interval once in `setup` (no string lookups or allocation per issue);
residency and power by event deltas on a per-cycle rate difference array with
sliding-window sums updated in `post_schedule` (O(1) per tick per window);
read `k` through one helper that returns 1 until WU2.2; reject non-DDR4
standards unless all constants are given.

Tests (new `tests/energy/test_pud_energy.py`): derived values
`E_ACT 0.3119`, `E_PRE 0.2559`, `E_RD 0.3998`, `E_WR 0.5358` nJ, `E_REF 93.6`
nJ, `P_PRE_STBY 46.8`, `P_ACT_STBY 67.65` mW (relative 1e-3); single-request
energies x 8 chips for RowCopy (1 and 2 destinations), MAJ3, MAJ5, NOT,
NOT_COPY; background residency for an isolated MAJ3 and an RD stream;
sliding peak of one isolated `ACT` and of two overlapping commands against
hand computation; CmdTraceRecorder CSV identical with and without the plugin on
the GEMM fixture `tools.pud_gemm_generator.generator._generate(profile,
banks=(0, 1))`.

### WU2.2 `k` scaling (after Phase 1 merge)

Contract: E §4 (primary `0.496 + 0.504k`, upper `k`, both accumulated;
`P_SALP_EXTRA*(k-1)` per chip while the context is open). Tests: a v3 `k = 4`
MAJ3 equals `(0.496 + 0.504*4)` x the `k = 1` energy (primary) and `4x`
(upper); SALP background term over the context lifetime.

### WU2.3 Offline oracle and prior-art tool (parallel, WT-B)

Contract: E §9. New `tools/pud_energy/` with `oracle.py` (recompute every
dynamic category from a plugin JSON record), `prior_art.py` (CACTI-constant
totals per E §9 from command counts by request type; request counts come from
the e2e manifest or controller stats), and `analytical.py`
(`host_traffic_dram_analytical`, H §5). Tests on synthetic JSON records;
after WU2.1, oracle equality on the plugin's own record of the GEMM fixture.

**Phase-2 exit:** focused tests; G-ID matrix subset (GEMM int8 and GEMV
`DDR4` M=64,N=128 both profiles, plugin absent) because only new files and one
registration line change; `git diff --check`.

---

## Phase 3 — d/u Score/Context generator

**Invariant.** For small shapes, generated full-row request streams, replayed
physically and folded by the host order of W §8, reproduce a scalar reference
bit-exactly; every layout invariant of W §7 holds; manifest transfer bytes
equal the formulas of H §2.

### WU3.1 Layout and placement (parallel, WT-C)

New package `tools/pud_du_generator/` (`layout.py`). Contract: W §7, §9, §10:
feasibility and rejection rules, row budget, fixed local-row order, burst-major
bitline enumeration, row-set assignment, KV-append positions, transfer groups
with `(ctx, row, first_burst, count)` per H §2 burst rule (`ideal` and
`row_burst`). Tests: FP8 E4M3 `(4,8)` = 744 rows; `N_col`, replica and
partial-sum bytes for the three shapes; every contiguous transfer is
`bytes/64` bursts; rejections (row budget, divisibility, set index > 64/k,
`d_s*u_s != d_c*u_c`).

### WU3.2 Operation streams and functional replay (parallel, WT-C)

Contract: W §7 accumulation and lowering, W §8 arithmetic. Per row-set and
query, emit lowered primitives with a lowering cache keyed like
`tools/pud_gemv_generator/generator.py` `arithmetic()`. Replay with
`tools.pud_operation_generator.physical_replay.execute_physical` treating each
bitline independently; reference from
`tools.pud_gemv_generator.validation.scalar_operations`. Tests: INT8 and
FP8 E4M3, `L in {16, 32}`, `G = 2`, `n_inst = 2`,
`(d,u) in {(1,1), (2,2), (4,2), (2,4)}`, Score and Context, bit-exact after
host fold; same-offset rows identical across a `k = 2` set.

### WU3.3 `PUD_TRACE 3` writer, manifest, simulator integration (after Phase 1)

Contract: H §3 text; manifest JSON `schema "pud-du-e2e", schema_version 1`
with: shape, format, `(d_s,u_s,d_c,u_c)`, `k`, variant label (W §1),
`n_inst`, row budget, row-sets, per phase `{id, label, kind (host|transpose|
wr|rd|pud), bytes, bursts, requests by type, host_cycles}`, FLOPs (core,
layer), excluded bytes (projection gather). One CHAIN per Bank per phase.
Tests: a small trace runs to completion; controller request counts per type
equal the manifest; phase labels and order match H §6.

**Phase-3 exit:** focused tests, `pytest tools`, `git diff --check`
(no shared code changed, so no G-ID).

---

## Phase 4 — E2E composer, host model, runner, metrics

**Invariant.** One command produces a complete result record for a small
attention layer in which the phases follow H §6, simulated latency is at
least the phase-sum cross-check's transfer and PuD terms, and every reported
metric equals an independent recomputation from the raw stats.

### WU4.1 Composer and host model

`tools/pud_du_generator/e2e.py`. Contract: H §1 (`C_sys`, `n_inst`), H §5
(host operation bytes and `HOST` cycles, `eta_mem = 0.85`, `BW_peak = 19.2
GB/s`, `w_bytes = 1`, optional `host_elementwise_rate` default 0), H §6 phase
list, H §6a predictor (per-type primitive latencies measured once by
single-request simulation and cached in the manifest), H §7 processor-only
baselines (analytical and simulated v3 trace). All `[A]` defaults live in one
config dict exported into every manifest.

### WU4.2 Runner

`experiments/pud_e2e_attention.py` (pattern: `experiments/pud_gemm.py`).
Options: `--shape {gpt3-6.7b,llama3.1-8b,llama3.1-70b}`, `--format`,
`--du d_s,u_s[,d_c,u_c]`, `--k`, `--ideal-salp`, `--baseline
{none,analytical,simulated}`, `--no-refresh`, `--transfer-granularity`,
`--out`. Configuration: `GenericDDR`, `DDR4_PuD_Movement` 8Gb x8 2400R rank 1,
`MIMDRAM_DDR4_8Gb_x8_v1`, FRFCFS, Open row policy, RoBaRaCoCh,
`AllBank` refresh (unless `--no-refresh`), `write_completion_delay = true`,
`pud_subarray_set_max = 16` (ideal flag when requested), `PuDEnergy` with
`trace_path`. Result JSON `schema "pud-e2e-result", schema_version 1`:
manifest echo, assumptions, step latency and per-phase breakdown, phase-sum
cross-check, predictor estimate, energy breakdown (plugin categories,
`host_traffic_dram_analytical`, host), FLOPS/J (core and layer; with/without
host; primary/upper `k`), average power (DIMM, system), peak power per window
(DIMM, system) with envelopes, bus utilization (overall, per phase), prior-art
comparable energy, system scaling per H §1.

### WU4.3 Metric and smoke tests

Metric formulas tested on synthetic stats; a smoke run with `L = 64`, `G = 2`,
`n_inst = 2`, `(2,2)`, `k in {1, 2}` in `tests/e2e/` (new) checks phase order,
latency >= cross-check terms, energy oracle equality, and bus utilization in
[0, 1].

**Phase-4 exit:** focused tests, `pytest tools tests/e2e tests/energy`,
G-ID matrix subset (GEMM int8, GEMV `DDR4` M=64,N=128), `git diff --check`.

---

## Phase 5 — Validation, slide-shape sweep, result report

**Invariant.** Every reported number is reproducible from a committed command
line, and every assumption and validation outcome is stated next to it.

- **WU5.1 Calibrations.** Per-type primitive latencies (single request);
  streaming efficiency: v3 RD and WR streams of 1 MiB vs 19.2 GB/s (reported
  beside `eta_mem`); conventional-only energy vs the closed form.
- **WU5.2 Cheap validations** (scale-down §5): V1 row-set weak scaling
  (Score phase with 1, 2, 4, 8, 16 row-sets; time and bus utilization); V4
  `n_inst in {8, 16, 32}` linearity; V5 refresh on vs off for one e2e run;
  V6 bus utilization in every result. V2 (multi-channel) is argued by
  construction (the DDR4 binding fixes one channel), V3 and V7 are not run.
- **WU5.3 Sweep.** Three shapes x `k in {1, 2, 4, 8, 16}` (plus `k = 64`
  ideal, labeled) x `(d,u)` set of H §6a x FP8 E4M3; INT8 at the named points;
  both baselines per shape. Expect minutes per run; run in the background with
  bounded parallelism.
- **WU5.4 Report.** `docs/pud/references/investigations/<date>-e2e-attention-results.md`
  (index it in `docs/pud/README.md`): latency breakdown, energy breakdown,
  FLOPS/J, average and peak power against envelopes, bus utilization,
  baseline comparison, validation outcomes, assumption list. Raw JSON stays
  under `build/pud-e2e/` (not committed). Mark the plan completed and move it
  to `plans/completed/`.

**Phase-5 exit:** `pytest tests tools`, `git diff --check`.
