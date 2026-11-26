Status: Proposed

Question

How is one decode-step attention layer evaluated end to end with a CPU host on
one DDR4 DIMM: which host↔DRAM transfers are simulated and how, how host
computation, transposition, and phase composition are modeled, what the
measurement boundary and baselines are, how energy of the host enters, and how
one simulated 1-rank channel scales to the target system?

Decision

Labels: **[U]** = user-fixed fact or core choice 3A (2026-11-20);
**[P]** = delegated derived decision for batch review; **[A]** = default value
that is a modeling assumption, configurable; **[AttAcc]** = a formula or
constant taken from the AttAcc simulator source (§5).

**1. System and scale-down rule** (scale-down §7 items 1–8)

- [U] Host: CPU, costed per AttAcc (§5; [U] 2026-11-26, which replaces the
  2026-11-20 "non-PuD operations are memory-bound" rule: under AttAcc's
  `max(compute, memory)` a large-batch weight layer can be compute-bound). Memory: one channel with
  one DDR4-2400R DIMM, 8Gb x8, 1 rank (`DDR4_PuD_Movement`,
  `MIMDRAM_DDR4_8Gb_x8_v1` placement).
- [P] Target system: `C_sys` channels, each with one 1-rank DIMM
  (`C_sys = 8` [A], an 8-channel DDR4 server socket). [U] (2026-11-25) One 1-rank
  DIMM per channel is reaffirmed; 2 DIMMs, 2 ranks or `C_sys = 12` are not
  evaluated. 2 ranks or 2 DIMMs per
  channel are not claimed (condition C1); validation V3 is not run.
- [P] Work slice: instances are (request, KV head) of one layer. The
  simulated channel holds `H_kv/C_sys` KV heads x all `B` requests:
  `n_inst = B*H_kv/C_sys` = 16 for all three shapes of the
  [workload decision](pud-fullrow-salp-du-workload.md). Instances never span
  channels; all cross-instance reductions are on the host.
- [P] (2026-11-25) Batch and capacity, §1a.
- [U] Host static power share per channel is `1/C_sys`; host active power is
  shared the same way because the host processes all slices concurrently.
- Scaling rules stated in every report: latency per step = channel latency;
  throughput, FLOPs, and power scale by `C_sys`; FLOPS/J and per-DIMM power
  are per channel. System peak power = `C_sys` x DIMM peak + host active
  power (lockstep upper bound). Conditions C1–C7 of the scale-down report are
  adopted as stated assumptions.
- [P] Command-bus utilization (issued commands / cycles) is reported overall
  and per phase in every result; utilization > 0.7 is flagged as outside the
  per-bank-independence regime.

**1a. Batch from capacity and the comparison rule** ([P], 2026-11-25)

- The fixed W §9 batch (16 instances per channel) holds one layer of a
  small batch; with every layer resident it uses 1/32–1/80 of what the
  model's KV caches need. Results now also run at the capacity-derived batch
  `B = B_max(shape, d, u)` of [W §10a](pud-fullrow-salp-du-workload.md)
  (`n_inst = B*H_kv/C_sys`; load label `Cap`, run as the fixed batch
  `B<B>`). The other layers' KV caches are resident and idle: they cost
  capacity, not time. Background and refresh already cover the whole DIMM.
- Weights: [U] (2026-11-25) model weights live in separate memory; the
  PuD DIMMs hold KV caches only. The §5 weight phases are kept unchanged as
  the analytical model of reading them (AttAcc's memory term
  `bytes/(0.85*BW_peak)`, §5, and the offline DRAM energy
  `host_traffic_dram_analytical`),
  i.e. the separate memory is modeled as DDR4-2400-class bandwidth and energy
  per slice, identically for both systems; the weights take no capacity in
  the PuD DIMMs.
- [U] (2026-11-25) llama3.1-70b is excluded from the evaluation for now.
- Comparison rule: PuD and processor-only are compared at **equal batch**
  (the processor-only baseline at the PuD point's `B`). Separately, each
  system is also reported at its **own capacity-limited batch**: the
  processor-only horizontal layout stores only K+V (no layout overhead), so
  it holds `B_proc = floor(DIMM bytes / (layers * 2*128*L)) * C_sys / H_kv`
  (gpt3 128, llama3.1-8b 512), more than any PuD layout. Throughput is
  `B / T_step` (one layer-step); the per-step latency is the channel latency.
- Rejected: deriving `B` from the processor-only capacity for both systems
  (PuD would not fit), and charging the idle layers' residency to the step
  (it has no time or dynamic-energy cost in this model).

**2. Simulated host↔DRAM traffic** (audit D7, D8; survey §6 items 6–7)

- [U] Host writes and reads are ordinary WRITE/READ requests through
  Ramulator2 on the same channel as PuD commands.
- Simulated per decode step, per instance (bytes for `b = 8`):

| Transfer | Direction | Bytes |
| --- | --- | --- |
| new K append | WR | 128 |
| new V append | WR | 128 |
| Score input replica, per query | WR | `128*L/u_s` |
| Score partial sums, per query | RD | `128*L/d_s` |
| Context input (S) replica, per query | WR | `128*L/u_c` |
| Context partial sums, per query | RD | `128*L/d_c` |

- Not simulated: resident KV history and constant rows (setup, untimed);
  QKV-generation outputs reach DRAM only as the WR transfers above.
- [U] Transposition is ideal: zero time, zero energy, and no read/write
  amplification. [P] Burst rule: each transfer group (one instance-row range
  of one operand in one phase) costs `ceil(useful_bytes/64)` bursts, placed on
  the touched rows in ascending order. Contiguous replica and partial-sum
  ranges are exact by the burst-major enumeration. The scattered KV appends
  touch several rows (`8*d_s` for K, `8*u_c` for V) but are charged 2 bursts
  each per instance (ideal volume); the
  row-granular alternative is kept as a generator option
  (`transfer_granularity = "ideal" | "row_burst"`, default `ideal`) for
  sensitivity.
- Seam: every transfer phase is preceded by a `transpose` phase of duration 0
  that records the transposed bytes; a later non-ideal model gives it a
  duration and traffic without changing the phase structure.

**3. Trace interface** (audit D7, H1) — `PUD_TRACE 3`

The existing PuDTrace frontend accepts a third version. `PUD_TRACE` and
`PUD_TRACE 2` parse and behave exactly as today.

```text
PUD_TRACE 3
PROFILE <name>
BANK_LEVELS <levels...>
BANK_SIZES <sizes...>
PHASE <id> <label>             # id: integers 0,1,2,... consecutive; label: one token
HOST <cycles>                  # optional, at most once per PHASE, cycles >= 0
CHAIN <id>                     # chain scope is the current PHASE
<RowCopy|MAJ3|MAJ5|NOT|NOT_COPY> <ctx...> <first_mat> <last_mat> <k> <row>...
WR <ctx...> <row> <first_burst> <count>
RD <ctx...> <row> <first_burst> <count>
```

- `<ctx...>` is the Bank hierarchy prefix as in version 2; `<row>` is the
  Bank row of the first subarray of the set; `<k>` is the subarray count.
  `LC-MOV`/`GB-MOV` are rejected in version 3. `latency_chain_ids` must be
  empty for version 3.
- Phases execute strictly in order. Phase 0 starts at cycle 0. Phase `p+1`
  starts on the tick after phase `p` completes; a phase completes when every
  request of its chains has completed and at least `HOST` cycles have elapsed
  since its start. A phase with no chains and `HOST n` lasts `n` cycles.
- Within a phase, chains follow version-2 rules (one outstanding PuD request
  per chain, chain order, one send attempt per channel per tick). A WR/RD
  record expands to `count` requests for bursts `first_burst ..
  first_burst+count-1` of `(ctx, row)`, which may all be outstanding together;
  the chain moves past the record when all have completed.
- A WR/RD request is `Request(addr, Write|Read)` with
  `size_bytes = tx_bytes`, where `addr` is the physical byte of the burst's
  first cell obtained through `LocationResolver::inverse`, aligned to
  `burst_bytes`.
- New frontend statistics: `phase_ids`, `phase_start_cycles`,
  `phase_end_cycles`, `host_reads_completed`, `host_writes_completed`.

**4. Write completion** (audit H4)

- [P] Controller parameter `write_completion_delay` (bool, default `false`).
  When `true`, a retired WRITE completes at `retire + WL + BL` through the
  pending queue, like reads. Default behavior is unchanged; e2e runs set it to
  `true`.
- `WL + BL` is each spec's own write-data end (its WR->PRE expression less
  `nWR`): `nCWL + nBL` for DDR3/4/5 (incl. PuD/VRR/RFM variants), GDDR6 and
  HBM1-4 (incl. HBM3_PuD); `nWL + nBL` for GDDR7/GDDR7_PuD; `nCWL + nBL_min`
  for LPDDR5. LPDDR6 rejects the flag at construction (its write recovery
  starts at `nWL + nBL_max` while reads and WCK use `nBL_min`, so the burst
  term is not unambiguous); so does any standard without one such pair.

**5. Host computation model: AttAcc's formulation** ([U] 2026-11-26)

- [U] "Do it the AttAcc way": every host operation is costed with the
  analytical device model of the AttAcc simulator
  (github.com/scale-snu/attacc_simulator, commit `c600051`, MIT License,
  © 2024 SCAL, Seoul National University), following its source as closely
  as possible. The formulas are re-implemented with attribution in
  `tools/pud_du_generator/host_model.py`; the repository is not vendored. A
  unit test pins the port to values computed by AttAcc's own `xPU` code.
- The host is AttAcc's CPU device (`xPU` with `DeviceType.CPU`, the device
  AttAcc uses for attention-on-CPU). Each host operation is one AttAcc layer,
  evaluated per socket (all `C_sys` channel slices at once, as AttAcc
  evaluates per device); a slice's time is the socket time (§1).

| AttAcc source (`src/`, c600051) | Ours (`host_model.py`) |
| --- | --- |
| `devices.py:194-206` `_exec_time`: layer time = `max(compute, max(mem_off, mem_L2))` | `layer_cost` |
| `devices.py:131-153` `_compute_time`: `FLOPs / (FLOPS_PER_DEVICE * MAX_COMPUTE_UTIL * int(2/dbyte))`; SM occupancy only for GPU (`:135-144`) | `compute_ns` |
| `devices.py:155-192` `_mem_time`, CPU branch `:190-192`: `off_bytes / (OFF_MEM_BW * MAX_OFF_MEM_BW_UTIL)`, `l2_bytes / L2_MEM_BW` | `socket_memory_ns`; `L2_MEM_BW = inf` (`config.py:104`), so `mem_L2 = 0` |
| `devices.py:32-104` L1/L2 tile search; `:116-126` FC/MATMUL off-chip traffic of the L2 tile | `_optimal_tile`, `gemm_traffic` (line-by-line port) |
| `devices.py:109-114` SOFTMAX/ACT/NORM traffic = tensor sizes | `elementwise_layer`, `softmax_layer` |
| `model.py:36-58` FLOPs (FC/MATMUL `2mnk`, SOFTMAX `5mn`), `:60-81` sizes, `:20-25` `dbyte` (W8A8 = 1) | same |
| `model.py:172-197` decode layers `qkv`, `score`, `softmax`, `context`, `proj` | §5 table below |
| `config.py:3-5` `MAX_COMPUTE_UTIL = 0.8`, `MAX_OFF_MEM_BW_UTIL = 0.85` | `max_compute_util`, `max_off_mem_bw_util` [AttAcc] |
| `system.py:240-258` layers of a decode block summed serially | host phase cycles = sum of its layers' `ceil(t/tCK)` |

- Host layers (per socket; `B` batch, `n` = `n_inst*C_sys` instances, `G`
  queries per KV head, one byte per element):

| Phase | Layer (AttAcc type) | `m, n, k, numOp` | Memory term |
| --- | --- | --- | --- |
| `host_qkv` | `qkv` (FC) | `B, (H_q+2H_kv)*128, d_model, 1` | analytical (§1a weights memory) |
| `host_softmax` | PuD: `score_accumulation` (elementwise) | `adds` FLOPs; in = partial sums, out = `n*G*L` B | in: simulated RD; out: analytical |
| | proc.: `score` (MATMUL) | `G, L, 128, n` | K: simulated `rd_k`; Q, output: analytical |
| | `softmax` (SOFTMAX) | `1, L, 1, n*G` | analytical (`2*n*G*L` B) |
| `host_proj` | PuD: `context_accumulation` (elementwise) | `adds` FLOPs; out = `n*G*128` B | in: simulated RD; out: analytical |
| | proc.: `context` (MATMUL) | `G, 128, L, n` | V: simulated `rd_v`; S, output: analytical |
| | `proj` (FC) | `B, d_model, H_q*128, 1` | analytical |

- [P] *Simulated memory term.* Bytes moved between the host and the PuD
  DIMMs (replica and append writes, partial-sum read-back, the baseline's
  K/V) are simulated in Ramulator2 (§2), not costed by AttAcc's analytical
  term. For a layer that reads such bytes, the simulated RD duration `T_sim`
  takes the place of their share of AttAcc's `bytes/(0.85*BW)`, so the layer
  costs `max(compute, T_sim + T_rest)` (`T_rest` = its analytical bytes /
  `(0.85*BW)`); the RD phases already contain `T_sim`, so the host phase is
  charged `max(compute - T_sim, T_rest)`. Same rule for both systems; nothing
  is charged twice. The composer re-simulates until the injected HOST cycles
  match the simulated RD durations (an RD phase precedes the host phase it
  feeds, so this converges). Rejected alternative: charge the simulated RD as
  a separate additive transfer (like AttAcc's inter-device `X2G` layer,
  `devices.py:240-246`) and the layer only `max(compute, T_rest)`; AttAcc
  counts a device's reads of its own memory in the layer's memory term, which
  is what the host's reads of the DIMMs are.
- CPU device parameters (AttAcc's `make_xpu_config` keys, `config.py:72-149`):

| AttAcc key | Value | Label / source |
| --- | --- | --- |
| `FLOPS_PER_DEVICE` (16-bit) | 12.288 TFLOPS | [A] EPYC 9335: 32 cores x 3.0 GHz base (vendor table, not the AMD datasheet) x 128 FLOP/cycle (2 x 512-bit `vdpbf16ps`) |
| `OFF_MEM_BW_PER_DEVICE` | `C_sys` x 19.2 GB/s = 153.6 GB/s | [P] the simulated DDR4-2400 channels (§1) |
| `L2_MEM_BW_PER_DEVICE` | inf | as AttAcc's A100a CPU entry (`config.py:104`) |
| `NUM_CORE` | 32 | [A] EPYC 9335; used only by AttAcc's tile search (`devices.py:62-70`) |
| `L1_CAP_PER_CORE` / `L2_CAP_PER_DEVICE` | 48 KiB / 128 MiB | [A] EPYC 9335 L1d / L3 (lscpu); AttAcc's A100a CPU entry also puts the L3 size here (`config.py:107`) |
| data type | W8A8 (`dbyte = 1`) | [A] one-byte weights and activations |

- Not applicable to a CPU host (GPU-only in AttAcc, dropped, not replaced):
  SM-occupancy scaling of compute and bandwidth (`devices.py:135-144,
  179-186`; AttAcc's CPU branch omits it too), the A100-fitted ACT/NORM
  linear terms (`:164-176`; our layer boundary has no ACT/NORM), the NVLink
  latency fit (`:228-238`), and the PIM pipeline/parallel-FF heuristics
  behind flags (`system.py:110-187`).
- Where AttAcc's code could not be followed literally:
  - partial-sum accumulation has no AttAcc layer (AttAcc's PIM returns
    finished dot products); it is costed by AttAcc's elementwise rule
    (traffic = input + output tensors, one FLOP per add);
  - GQA: AttAcc's decode layers use `m = 1` per head (`model.py:179-189`,
    `gqa_size` unused); ours use `m = G` queries sharing one K/V;
  - AttAcc doubles the 16-bit peak for one-byte data (`devices.py:147`).
    This is kept, although Zen 5 has no FP8 arithmetic (INT8 VNNI is 2x
    BF16; FP8 must be decoded).
- Analytical host traffic (weights, activations, softmax and accumulation
  intermediates) is modeled as DDR4-2400-class traffic outside the simulated
  DIMMs: time by AttAcc's memory term, DRAM energy offline as category
  `host_traffic_dram_analytical = bytes/64*(chips*E_RD + E_IO) +
  bytes/8192*chips*E` (constants from the plugin record), part of layer
  totals, identical in both systems.
- The cross-slice sum of projection partials (`B*d_model` values per
  channel) is excluded and its byte size reported. Residual, norm, and FFN
  are outside the layer boundary.
- Supporting check only (not a model input): the kernel measurements of the
  [methodology report](../references/investigations/2026-11-24-host-compute-measurement-methodology.md)
  and `experiments/host_kernels/` show that the accumulation, softmax and
  processor-only dot-product kernels' measured compute is below their memory
  term at the modeled bandwidth (memory-bound), as this model also finds.

**6. Composition and measurement boundary** (audit D10, F12)

- [U] One simulation run per decode step; phases are sequential with global
  barriers and no overlap across phases (AttAcc's serial layer sum). Within a
  phase all instances proceed concurrently subject to the simulator. A host
  layer overlaps only its own memory term (§5).
- Phase list (`G` rounds each for Score and Context):

```text
host_qkv(HOST) -> transpose -> wr_kv_append
-> for g: transpose -> wr_score_input[g] -> pud_score[g] -> rd_score_ps[g] -> transpose
-> host_softmax(HOST)
-> for g: transpose -> wr_context_input[g] -> pud_context[g] -> rd_context_ps[g] -> transpose
-> host_proj(HOST)
```

- Boundary: from the start of `host_qkv` to the end of `host_proj`. Latency
  breakdown categories: host compute, write transfer, PuD Score, PuD Context,
  read transfer, transpose (0).
- [U] Refresh on: `AllBank` refresh for every e2e and baseline run
  (`NoRefresh` only for validation V5).
- [U] Cross-check: the phase-sum analytical latency
  `T_cross = host phases + sum(transfer bytes)/BW_peak + simulated PuD phases`
  is reported beside the simulated latency.

**6a. `(d,u)` selection predictor** (gap L2)

- [P] For every feasible `(d,u)` and `k`, an analytical predictor estimates
  the step latency: host phases as §5; transfers `bytes/(0.85*BW_peak)`;
  each PuD phase `max(max over Banks of sum of primitive latencies of its
  row-sets, total commands * 1 CK)`, with per-request-type latencies measured
  once by single-request simulation. For each (shape, format, `k`), the named
  points `(4,8)`, `(8,4)` and the three lowest-predicted other points are
  simulated. The predictor is reported beside the simulation, not used as a
  result.

**7. Baselines** (survey §6 item 4)

- Processor-only, analytical (O10 p.26 style): `(K + V read + K/V append
  bytes + host weight bytes)/BW_peak`, no compute.
- Processor-only, simulated: the same v3 phase structure with
  `host_qkv -> wr_kv_append -> rd_k -> host_softmax -> rd_v -> host_proj`;
  K and V are streamed as RD of whole rows of a horizontal layout (consecutive
  bursts of consecutive rows, Banks interleaved by the address mapping). Same
  host model: its Score/Context are AttAcc MATMUL layers whose K/V traffic is
  the simulated stream (§5), same energy model.

**8. Host energy and metrics** (survey §6 items 8–9)

- [U] `E_host = [P_idle*T_step + (P_active - P_idle)*T_active] / C_sys`,
  `T_active` = host phases + transfer phases (+ non-ideal transpose phases;
  the host drives transfers; it is idle only during PuD phases; in the
  processor-only baseline it is active throughout). Defaults `P_idle = 50 W`
  [A], `P_active = 150 W` [A]. Every result is reported with and without
  `E_host`. AttAcc has no usable CPU energy: its `ENERGY_TABLE['CPU']` is all
  zeros ("TODO", `config.py:27-33`) and its CPU I/O path sets energy 0 ("we
  ignore CPU energy", `devices.py:240-246`), so this two-state model stays.
- Metrics per run: step latency and phase breakdown; layer throughput
  `B/T_step` tokens/s; GFLOPS (system); FLOPs per
  [energy decision §7](pud-energy-power-model.md) with
  QKV `2*B*d_model*(H_q+2*H_kv)*128` and projection
  `2*B*H_q*128*d_model` per layer (per channel: divide by `C_sys`);
  energy breakdown (DRAM categories, host); FLOPS/J for attention core and
  layer; average power per DIMM and system; peak power per DIMM and system;
  bus utilization; variant label and every `[A]` value used.
- Per-phase energy is attributed from the plugin window trace by phase
  start/end cycles (window-granularity error at boundaries, reported).

**9. Relation to Accepted decisions**

- The Accepted GEMV/GEMM measurement boundary (in-memory phase only,
  NoRefresh) stays authority for the MIMDRAM workloads; this decision governs
  the d/u e2e path only.

**10. Implementation notes / refinements** ([P], Phase 1, 2026-11-20)

- Cycles: phase start/end statistics are memory cycles. Phase 0 starts at 0;
  the end of phase `p` is the cycle at which its last request completed (or
  `start + HOST`, if later), and phase `p+1` starts at that same cycle number:
  its first requests are submitted on the frontend tick after the completing
  callback and are accepted with `arrive = end(p)`, exactly as a v2 chain
  successor. Phase durations therefore add, and the controller `cycles`
  statistic equals the last phase end. Version 3 requires equal frontend and
  memory clock ratios.
- Admission: WR/RD bursts share the version-2 budget of one send attempt per
  Channel per tick with PuD chains. After each accepted burst the chain
  re-enters the back of the ready queue (round-robin with other chains).
- Statistics: `physical_requests_submitted/completed` and
  `physical_command_occurrences_completed` count PuD requests only;
  `host_reads_completed`/`host_writes_completed` count WR/RD bursts;
  `physical_requests_peak_inflight` counts both.
- Grammar details: `CHAIN` selection does not carry across `PHASE`; `PHASE`,
  `HOST`, `WR`, `RD` are not version-1/2 keywords; blank lines are rejected as
  in version 2; a trace with no `PHASE` finishes at cycle 0. Each burst address
  is checked at parse time to map back to `(ctx, row, burst)`.
- `write_completion_delay` (every `ControllerBase` controller of a supported
  standard, §4; `ControllerBase::retire_request`)
  delays only retired WRITEs; a write coalesced into an already buffered write
  still completes at send, as before.

*Writer, manifest, runner (WU3.3, 2026-11-20):*

- Writer (`tools/pud_du_generator/trace.py`): phases in the §6 order of
  `DuWorkload.phases`; per phase one `CHAIN` per Bank with content, the
  `CHAIN` id is the flat Bank, chains in ascending flat Bank. A PuD phase
  chain holds the Bank's row-sets in row-set order; a WR/RD chain holds the
  transfer records in group (instance) order.
- HOST seam: `host_cycles` (a `{phase label or id: cycles}` mapping, default
  0 for every phase) is the only input through which the WU4.1 composer sets
  durations. Host phases always carry a `HOST` line (`HOST 0` by default);
  other phases, including the zero-duration transpose phases, get one only
  when given nonzero cycles.
- Manifest `pud-du-e2e` v1 = `DuWorkload.summary()` plus `shape` (with
  `overrides` for scaled-down `L`/`G`), `c_sys`, per-phase `host_cycles` and
  `chains`, `flops {core, layer}` (layer only for a named shape; its core term
  follows the simulated layout), `excluded_bytes.projection_gather =
  B*d_model` (one-byte values), `expected` (exact PuD request counts by type,
  host reads/writes, phase count), and `trace {bytes, lines}`.
- Configuration: §6 settings plus `pud_subarray_set_max = 16` for every run
  (no effect on `k = 1` requests) or `pud_subarray_set_ideal = true` for an
  ideal-flag layout; `pud_buffer_size` keeps its default (32); `PuDEnergy` and
  `CmdTraceRecorder` are optional. The runner (`simulate.run`, CLI
  `python -m tools.pud_du_generator`) rejects any mismatch between the
  manifest and controller/frontend counts or phase statistics and writes a
  per-run record `pud-du-sim` v1 that the WU4.2 runner wraps.

*Composer, metrics, runner (Phase 4, 2026-11-20; host parts superseded by §5):*

- *Host phase cycles.* Each host layer is converted with `ceil(t/tCK)`
  separately; a phase's HOST cycles are their sum. Weight layers use the
  shape's own dimensions; accumulation and softmax counts use the simulated
  layout. All parameters are one table (`host_model.py` `HOST_DEFAULTS`)
  exported into every result.
- *Host energy.* `T_active` = cycles of host, WR and RD phases; processor-only:
  the whole step.
- *Energy scopes.* `core` = the plugin's total DRAM energy of the simulated
  step (dynamic incl. I/O, background, refresh; background accrues during
  host phases too); `layer` = `core + host_traffic_dram_analytical`;
  `*_with_host` add `E_host`; `*_upper` use the linear `k` scaling. FLOPS/J is
  reported for each of the eight. System average power =
  `C_sys*(layer + E_host)/T_step` (and without host); system peak per window =
  `C_sys*DIMM peak + P_active`; DIMM peaks are compared with both envelopes as
  ratios.
- *Per-phase attribution and bus utilization.* The window trace uses
  `trace_window_ck = 256` **[P]**; a window with `start_cycle s` and `n`
  cycles covers ticks `[s-1, s-1+n)` and is prorated onto phases by overlap;
  the commands of windows straddling a phase edge are reported as the
  attribution uncertainty. Bus utilization = every issued command the plugin
  counts (REFab included) / cycles, overall and per phase; flagged when the
  overall or any phase value exceeds 0.7.
- *Cross-check.* Transfer bytes are the useful simulated WR/RD bytes; the
  result also reports simulated transfer time and `bytes/BW_peak` over it.
- *Predictor (§6a).* Per distinct `(opcode, operand count, k)` of the
  programs, one request alone on row-set 0 without refresh gives its latency
  and issued-command count, cached in `<root>/primitive_costs.json`. A PuD
  phase is `max(max row-sets per Bank x program latency, row-sets x program
  commands x 1 CK)`.
- *Processor-only simulated baseline (§7).* K then V in a horizontal layout,
  V starting at the next 8 KiB row; row `r` of the stream is flat Bank
  `r mod 16`, Bank row `r div 16`; each row is one whole-row RD record; the
  K/V append is 2 bursts per instance and tensor at token `L-1`. Cached once
  per shape, format and host/energy configuration.
- *Prior-art total.* Request counts come from the programs; the CACTI total is
  reported beside the plugin's PuD dynamic and `dynamic_comparable` energies.
- *Result and cache.* `tools/pud_du_generator/e2e.py` `compose`, runner
  `experiments/pud_e2e_attention.py`. Result `pud-e2e-result` v1 per run
  directory; the key hashes the complete configuration and `MODEL_VERSION`
  (`attacc-1` since the AttAcc host model).

*Validation and sweep (Phase 5, 2026-11-20):*

- *Fair burst admission (frontend fix).* A rejected WR/RD burst send now
  keeps its chain's turn (front of the ready order) instead of re-entering
  the back. Before, with a full controller queue the retry rotation
  phase-locked to the 4-CK service period: with two Bank chains one chain won
  every freed slot, the other starved, and the survivor's same-Bank-group RDs
  ran at `nCCDL` (a 1 MiB two-Bank whole-row stream took 5.17 CK/burst instead
  of 4.18). This realizes the "round-robin per accepted burst" of the
  admission rule above; version-1/2 paths and PuD requests are unchanged.
  `MODEL_VERSION` `phase5-1` invalidates earlier cached results.
- *Record order stays instance order* (writer rule above). With few Banks the
  instance-major order reopens every 8 KiB row once per instance, and the
  per-record completion barrier exposes the row switch; Phase 5 quantifies it
  with the opt-in `transfer_order = "row"` (records of a Bank chain sorted by
  Bank row and burst) and reports it as a sensitivity, not as the default.
- *Sensitivity seams.* `make_config(transfer_order=..., controller=...)`
  (runner `--transfer-order`, `--salp-penalty`); `controller` admits only
  `pud_salp_local_edge_penalty`. Both enter a configuration only when they
  differ from the default, so default cache keys are unchanged.
- *Loads.* Heavier resident loads than the W §9 slice are modeled as a larger
  batch (`B x n`, so `n_inst x n`) with full-size weight phases, or a longer
  `L`; the sweep driver is `experiments/pud_e2e_results/sweep.py`.

*Host model history.* phase5-1/2: memory-bound host with an assumed
accumulation rate; phase5-3/4 (2026-11-24/26): rates calibrated from kernel
measurements, a per-phase dispatch constant and `sum`/`max` composition
options. Replaced on 2026-11-26 by §5 ([U]); the earlier models are in git
history and in the methodology report.

Rationale

- Simulated transfers capture Bank-scope blocking, row-buffer behavior,
  turnarounds, refresh, and real command counts for energy, which an
  analytical transfer model misses (survey §4.2 D2). The analytical number is
  kept as a cross-check, so the effect of simulation is visible.
- Extending PuDTrace keeps one dependency scheduler, as the multistandard
  decision requires. Rejected: a new frontend (duplicate scheduler), separate
  runs stitched offline (breaks refresh and background continuity), gem5
  (no PuD ingress, high cost).
- Strict phases match the user's choice and keep the breakdown unambiguous;
  pipelining is a later research lever.
- Following AttAcc's published formulation (§5) gives a host model with a
  citable source, one per-layer rule and two constants, instead of
  project-specific calibration; it is applied identically to both systems.
- A single 1-rank channel scales exactly by channel count in the model,
  whereas extra ranks share the command bus (scale-down §3.4). `1/C_sys`
  avoids both the pessimistic full-host and the optimistic no-host extremes,
  and both host-on and host-off numbers are reported.
- Opt-in write completion fixes phase-end timing without changing any
  existing output.
- Host power defaults are generic server-socket magnitudes; AttAcc has no
  CPU energy to follow.

Evidence

- AttAcc source: github.com/scale-snu/attacc_simulator `c600051`, files and
  lines as cited in §5 (read 2026-11-26).
- Pipeline, seams, write-completion TODO, refresh status, and decision list
  D7–D11: [audit](../references/investigations/2026-11-20-energy-e2e-simulator-audit.md)
  §C, §D, §F.
- Host-model and composition options, AttAcc 0.85 efficiency, power-state
  energy precedent: [methodology survey](../references/investigations/2026-11-20-e2e-host-pud-methodology-survey.md)
  §2–§5.
- Scale-down conditions, bus saturation, capacity, host static attribution:
  [scale-down report](../references/investigations/2026-11-20-scale-down-validity.md)
  §3–§5.
- Operation split and baselines in the slides:
  [slides report](../references/investigations/2026-11-20-e2e-attention-requirements-from-slides.md)
  §2, §3.
- AllBank refresh with DDR4 PuD is exercised by existing tests
  (`tests/controller_scheduling/GenericDDRController/test_pud_conflicts.py`,
  `test_pud_allocation.py`).

Open issues

- Host power, `C_sys`, the CPU peak FLOPS and cache sizes, and weight
  precision are assumptions. The separate weight memory is modeled with the
  DDR4 channel's bandwidth and energy constants; its technology is not
  decided.
- The modeled host is an EPYC 9335-class core complex on simulated
  DDR4-2400, a hypothetical pairing. AttAcc's one-byte 2x compute rule does
  not match FP8 on this CPU (§5).
- Host-op DRAM traffic other than the PuD-DIMM transfers is analytical: absent
  from the simulated timeline (no contention), energy offline.
- Phase pipelining across instances or layers is not modeled (AttAcc's
  pipeline heuristics are PIM-specific and off by default).
- Non-ideal transposition (DTU, amplification) is a seam only.
