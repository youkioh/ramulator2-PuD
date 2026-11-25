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
that is a modeling assumption, configurable; **[M]** = default value derived
from the stage-1 host-kernel measurement (`experiments/host_kernels/`,
2026-11-24), with its derivation rule (§10 "Host-compute calibration").

**1. System and scale-down rule** (scale-down §7 items 1–8)

- [U] Host: CPU; non-PuD operations are memory-bound. Memory: one channel with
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
  the analytical model of reading them (time `bytes/(eta_mem*BW_peak)` per
  channel slice and the offline DRAM energy `host_traffic_dram_analytical`),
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

**5. Host computation model** (audit D9; survey §6 items 1, 3)

- [U] Analytical, memory-bound for the host operations' extra DRAM bytes
  (compute terms for the in-cache work: §10 "Host-compute calibration"):
  `t_op = extra_dram_bytes / (eta_mem * BW_peak)`, with
  `BW_peak = 19.2 GB/s` (DDR4-2400, 64-bit) and `eta_mem = 0.85` [A]
  (AttAcc off-chip efficiency precedent; the plan's calibration run reports
  Ramulator's achieved streaming efficiency beside it). Results are inserted
  as `HOST` cycles (`ceil(t_op/tCK)`).
- Host operations and their extra DRAM bytes per channel slice
  (`h = H_kv/C_sys` KV heads, weights `w_bytes = 1` [A], activations 1 B):

| Operation | Extra DRAM bytes | Notes |
| --- | --- | --- |
| QKV generation | `h*d_model*(G+2)*128*w_bytes + B*d_model` | weight slice + input |
| Score accumulation, scale, softmax | 0 | operates on read-back data |
| Context accumulation | 0 | operates on read-back data |
| Output projection | `h*G*128*d_model*w_bytes` | per-slice partial |

- [P] Compute terms (accumulation, scale + softmax, processor-only dot
  products, one dispatch per host phase, optional GEMV compute bound) are
  defined in §10 "Host-compute calibration"; the phase-5 terms
  `host_accumulate_rate` / `host_elementwise_rate` are replaced by it.
- [P] The DRAM energy of these analytical bytes is added offline as category
  `host_traffic_dram_analytical = bytes/64*(chips*E_RD + E_IO) +
  bytes/8192*chips*E` (streaming: one ACT+PRE per 8 KiB row; constants from
  the plugin record). It is part of layer totals, not of attention-core
  totals, and is applied identically to the baselines.
- The cross-slice sum of projection partials (`B*d_model` values per channel)
  is excluded and its byte size reported. Residual, norm, and FFN are outside
  the layer boundary.

**6. Composition and measurement boundary** (audit D10, F12)

- [U] One simulation run per decode step; phases are sequential with global
  barriers and no overlap across phases. Within a phase all instances proceed
  concurrently subject to the simulator.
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
  the step latency: host phases as §5; transfers `bytes/(eta_mem*BW_peak)`;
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
  host model (incl. dispatch, softmax and the same composition rule), same
  energy model; its Score/Context dot products are charged at measured
  optimised-kernel rates by default (§10 "Host-compute calibration").

**8. Host energy and metrics** (survey §6 items 8–9)

- [U] `E_host = [P_idle*T_step + (P_active - P_idle)*T_active] / C_sys`,
  `T_active` = host phases + transfer phases (+ non-ideal transpose phases;
  the host drives transfers; it is idle only during PuD phases; in the
  processor-only baseline it is active throughout). Defaults `P_idle = 50 W`
  [A], `P_active = 150 W` [A]. Every result is reported with and without
  `E_host`. With calibrated host rates this is modeled energy = modeled
  duration x assumed power, not a measured host energy.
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

*Composer, host model, metrics, runner (Phase 4, 2026-11-20):*

- *Host accumulation term* (deviation-free addition to §5). §5 charges score
  and context accumulation 0 extra DRAM bytes, which is kept (the read-back
  bytes are simulated as RD and are not counted twice). With only the
  memory-bound term, accumulation would cost zero time, which hides the
  `k`/`(d,u)` trade-off the sweep studies (a smaller `d` means more partial
  sums to add). A compute term is therefore added: per step,
  `t_acc = host_adds * C_sys / host_accumulate_rate`, with `host_adds` the W
  §12 counts (`G*L*(128/d_s-1)` Score and `G*128*(L/d_c-1)` Context adds per
  instance) and `host_accumulate_rate = 1024` adds/ns per socket **[A]**
  (32 cores x 2 GHz x one 16-lane FP32 add per cycle, FP8 decode not
  separately charged; 0 disables the term). Score accumulation is part of
  `host_softmax`, Context accumulation of `host_proj`; both are reported as
  the separate latency category `host_accumulation` (the other host time is
  `host_compute`). The processor-only baseline keeps §7 (memory-bound, no
  compute); `baseline_compute = "accumulate_rate"` charges its Score and
  Context MACs (`n_inst*G*L*128` each) at the same rate for sensitivity. The
  default asymmetry is conservative for PuD.
- *Host phase cycles.* Each component (`qkv_weights`, `score_accumulation`,
  `softmax_elementwise`, `context_accumulation`, `projection_weights`) is
  converted with `ceil(t/tCK)` separately; a phase's HOST cycles are their sum,
  so the breakdown splits exactly. Weight bytes use the shape's own
  `G = H_q/H_kv` (matching the manifest's layer FLOPs); accumulation and
  softmax counts use the simulated layout, so scaled-down runs keep full-size
  weight phases. All parameters, defaults, labels, and sources are one table
  (`tools/pud_du_generator/host_model.py` `HOST_DEFAULTS`) exported into every
  result; `C_sys` is the same value that sets `n_inst`.
- *Host energy.* `T_active` = cycles of host, WR and RD phases (transposes are
  0); processor-only: the whole step.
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
  result also reports simulated transfer time and `bytes/BW_peak` over it
  (achieved streaming efficiency).
- *Predictor (§6a).* Per distinct `(opcode, operand count, k)` of the
  programs, one request alone on row-set 0 without refresh gives its latency
  (phase end) and issued-command count, cached in `<root>/primitive_costs.json`.
  A PuD phase is `max(max row-sets per Bank x program latency, row-sets x
  program commands x 1 CK)`. `predict_candidates` ranks every feasible
  `(d,u)` (with `(d_c,u_c) = (d_s,u_s)`) for the Phase-5 selection.
- *Processor-only simulated baseline (§7).* K then V in a horizontal layout,
  V starting at the next 8 KiB row; row `r` of the stream is flat Bank
  `r mod 16`, Bank row `r div 16` (consecutive rows interleave Banks); each
  row is one whole-row RD record; the K/V append is 2 bursts per instance and
  tensor at token `L-1`. Same host model, energy model, refresh and
  `write_completion_delay`. It does not depend on `(d,u)`, `k`, format or
  arithmetic variant and is cached once per shape and host/energy
  configuration. `--baseline simulated` also reports the analytical one.
- *Prior-art total.* Request counts `(type, k, destinations)` come from the
  programs (equal to parsing the trace); the CACTI total is reported beside
  the plugin's PuD dynamic and `dynamic_comparable` energies.
- *Result and cache.* `tools/pud_du_generator/e2e.py` `compose`, runner
  `experiments/pud_e2e_attention.py`. Result `pud-e2e-result` v1 per run
  directory `<root>/<shape>-<format>-<variant>-du<d>x<u>-k<k>-<key>` with
  `result.json` and a one-row `result.csv`; the key hashes the complete
  configuration (shape dims, sizes, format, `(d_s,u_s,d_c,u_c)`, `k`, ideal
  flag, arithmetic variant, transfer granularity, refresh, host and energy
  parameters, trace window, baseline/predictor options, model version). The
  trace is deleted after a run unless kept; stats, manifest, energy record
  and window trace stay.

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

*Host-compute calibration (stage 2, 2026-11-24; [P], delegated by the user):*

Source: the stage-1 measurement on the machine's AMD EPYC 9335 (Zen 5, 32
pinned physical cores, 512-bit, dispatch + barrier inside every timed phase),
[methodology report](../references/investigations/2026-11-24-host-compute-measurement-methodology.md)
§4, §6 (review R1–R9), §7, and `experiments/host_kernels/` (`data/summary.csv`).
The modeled host is this core complex attached to the simulated 8-channel
DDR4-2400 memory, a hypothetical pairing; the measured values are a
calibration of the analytical host model, not a measured host time.
`MODEL_VERSION phase5-3`.

- *Cost per term.* `t = host_dispatch_ns` once per host phase (3 per step
  in both systems; a non-ideal transpose phase is a host phase too) plus
  `work*C_sys/rate` per compute term, rates per socket, each multiplied by
  `host_rate_scale` (default 1; 0 = compute 0). Defaults `[M]` from the
  in-cache (`C_lo`) measurements; values and derivation in
  `experiments/host_kernels/derive_params.py`, checked by a unit test:
  - dispatch: empty 32-thread phase, sleeping workers 15.0 µs (spinning
    2.11 µs, option).
  - accumulation and softmax: one rate per (term, format), the least-squares
    fit of `t - dispatch = work/rate` over all measured shapes and `(d,u)`:
    Score 779 / 781 / 2,250, Context 842 / 835 / 2,880 adds/ns (E4M3 / E5M2 /
    INT8), softmax 201 / 199 / 209 elements/ns. Residual of the composed
    phase time: within ±16% (±7 µs) at every measured phase except
    Score `(8,4)`: −12% to −48% (up to −26 µs, INT8 llama3.1-70b), where the
    per-tile fold/store cost at `u = 4`, `128/d = 16` chunks is not
    proportional to the adds. A per-shape table was rejected: it cannot cover
    the unmeasured `(d,u)` the grids sweep, and the fit misstates no best
    point (all at `d <= 2`) by more than a few µs. A conservative
    (minimum) rate was rejected: it overcharges the `d = 1` best points by up
    to 2.9x.
  - processor-only dot products (`baseline_compute = "measured"`, default):
    one rate per (term, format, `G`) at the measured shape of that `G`
    (`G = 1` gpt3-6.7b, 4 llama3.1-8b, 8 llama3.1-70b),
    `rate = work/(t - dispatch)`; INT8 `vpdpbusd`, FP8 decode to BF16 +
    `vdpbf16ps`. A single rate per format was rejected: it misstates
    `G = 1` by about 2x (−47%), and at 256 instances that is ~0.6 ms of the
    GPT-3 baseline. An unmeasured `G` uses the next measured `G` above it.
    Options: `"naive"` (scalar loops, llama3.1-8b only, E4M3 value for both
    FP8 formats) and `"none"` (phase-5 behaviour, memory-bound only).
  - `C_hi` (operands cold from the measuring machine's own DRAM, 141–168
    adds/ns) is exported as a diagnostic only and is never composed with
    simulated memory time: that machine's read bandwidth (165 GB/s) is close
    to the simulated 153.6 GB/s peak, so `C_hi` already contains real memory
    time (methodology §7.5 item 1).
- *Composition* `host_overlap` (applied identically to both systems):
  - `"sum"` (default): every host term after the phase that delivers its
    data, consistent with the strict phases of §6.
  - `"max"`: only the accumulation terms (PuD) and the dot products
    (processor-only) may overlap the RD phases that deliver their operands
    (`rd_<kind>_ps_*`, resp. `rd_k`/`rd_v`); their compute touches no other
    simulated DRAM bytes. The phase then contains
    `max(C - tail, M) + tail`, charged after the RD phases as
    `max(0, C - tail - M) + tail`, with `M` = the simulated RD duration and
    `tail` = the work in the last record of every Bank chain of the final
    RD phase (it cannot start before it arrives). This is the review's
    `max(C, M) + tail` with `C` read as the overlappable compute; the literal
    form charges the tail twice when `C > M` and can exceed `sum`. Dispatch,
    softmax, the weight GEMVs (their analytical weight stream would contend
    with simulated traffic) and transposition stay serial. The composer
    simulates with full overlap first and re-simulates with the simulated
    `M` until the injected HOST cycles are consistent (an RD phase precedes
    the host phase it feeds, so this converges).
  - Neither rule bounds the truth: coherence/flush of PuD rows, PuD-row
    memory mapping, host request-issue limits, OS costs (above `sum`) and
    cross-phase pipelining (below `max`) are not modeled.
- *Weight GEMVs.* The memory term (§5) stays. `gemv_compute_bound = "on"`
  (default off, sensitivity) adds `MACs*C_sys/peak` with the register-only
  instruction peaks (`vpdpbusd` 14,600 MACs/ns for INT8 runs, `vdpbf16ps`
  7,430 for FP8 runs) — a lower bound on compute, not a measurement —
  composed with the memory term by `host_overlap`.
- *Transposition.* Ideal (0) stays the default ([U]). Sensitivity
  `transposition = "cpu_v2h"` charges each read-back transpose phase one
  dispatch plus `bytes*C_sys/518 B/ns` (V→H GFNI kernel, fit over gpt3 and
  llama3.1-70b; the llama3.1-8b run was not cache-resident). The H→V
  direction of the replica writes was not measured and stays 0.
- *Host power* stays parametric ([A]). A 210 W active-power point is a
  sensitivity anchor only: it is the published TDP from a Supermicro table,
  not verified on the AMD datasheet, and a package design limit, not a
  measured active power.
- *Not charged* (disclosed): host-side dispatch/barrier of the WR/RD transfer
  phases (`1 + 4G` per PuD step, 3 per processor-only step), cache effects
  between phases, and every item of the `sum`/`max` exclusion list above.
- *Parameters.* Every new value is a `HOST_DEFAULTS` entry with value, unit,
  label and source, exported into every result (`--host-param`).
  `host_model.legacy_overrides(fmt)` (accumulation 1,024 adds/ns, softmax
  0, dispatch 0, baseline `none`, `sum`) reproduces the phase-5 host cycles
  exactly (unit test). The processor-only baseline's cache key now includes
  the format.
- *Break-even analysis* (review R8): `experiments/pud_e2e_results/breakeven.py`
  recomposes the host phases of every simulated grid point under modified
  rates while keeping the simulated non-host phases (exact for the host
  phases; refresh-alignment shifts are checked against re-simulated points).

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
- Treating softmax and accumulation as zero extra traffic follows the
  user-fixed memory-bound host and avoids double-counting the read-back bytes.
- A single 1-rank channel scales exactly by channel count in the model,
  whereas extra ranks share the command bus (scale-down §3.4). `1/C_sys`
  avoids both the pessimistic full-host and the optimistic no-host extremes,
  and both host-on and host-off numbers are reported.
- Opt-in write completion fixes phase-end timing without changing any
  existing output.
- Host power defaults are generic server-socket magnitudes; they are
  parameters because RAPL is not readable on the measuring machine.
- Host-compute calibration: a measured in-cache rate per term removes an
  assumed parameter without importing the measuring machine's memory system
  (every DRAM byte stays simulated or analytical). The per-phase dispatch
  constant is needed because a rate alone cannot represent the 15 µs fixed
  cost of each short host phase. `sum` is the default because it is the
  composition the strict phases imply; `max` is the accumulate-on-arrival
  alternative a reviewer asks for, restricted to the terms for which it is
  legitimate. A measured optimised baseline compute replaces the zero-compute
  baseline, which was a strawman; the naive variant shows the kernel-quality
  sensitivity.

Evidence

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

- Host power, `C_sys`, `eta_mem` and weight precision are assumptions. The
  separate weight memory is modeled with the DDR4 channel's bandwidth and
  energy constants; its actual technology is not decided. The host compute rates are calibrated on one machine
  (shared, BIOS power settings not observable) and paired with a simulated
  memory system it does not have; no DDR4-era socket was measured, so the
  slow end of the rate axis is a sensitivity, not data.
- `host_overlap = "max"` overlaps only accumulation / dot products with
  their own RD phases; cross-phase pipelining is not modeled.
- The per-tile cost of the Score fold at small `128/d` (e.g. `(8,4)`) is
  under-represented by one rate per format (up to −26 µs per phase).
- Host-op DRAM traffic (weights) is analytical: it is absent from the
  simulated timeline (no contention, background stays precharged during host
  phases), and its energy is the offline `host_traffic_dram_analytical`
  estimate.
- Phase pipelining across instances or layers is not modeled.
- Non-ideal transposition (DTU, amplification) is a seam only.
