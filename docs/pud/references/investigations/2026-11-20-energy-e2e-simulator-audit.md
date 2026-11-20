# Energy and end-to-end (host + PuD) simulator audit

Status: Investigation snapshot, 2026-11-20. Not a decision.

Source baseline: `bf97dd28d2cd849bd3aa074c8db6c4189d5b0501`
(`merge: integrate multistandard PuD substrate, GEMV/GEMM, docs and performance`).
Only the untracked `hypo_gemm.sh` differed from HEAD. No source or existing
document was modified; nothing was rebuilt or rerun. Paths below are relative
to the repository root; `src/` means `src/ramulator/`.

Purpose: identify what the current code offers as attachment points for
(1) energy accounting (total energy, FLOPS/J, average and peak power) and
(2) an end-to-end PuD attention layer co-simulated with a host processor,
including currently ignored operand load and result readout. Bit transposition
on the host is assumed ideal (zero cost) by the user's request.

Labels:

- **Verified**: read directly in the current source/docs at the cited line.
- **Inferred**: follows from verified code, but was not exercised.
- **Unknown**: not determinable from this repository.
- **Decision**: an open modeling question for the user; alternatives are
  listed, none is chosen.

---

## A. Execution pipeline map

```text
tools/pud_{gemv,gemm}_generator (Python)        layout.json + PUD_TRACE 2 file
  -> experiments/pud_gemv_baseline.py | experiments/pud_gemm.py
     (build Ramulator config, run, parse stats + CmdTraceRecorder CSV)
  -> ramulator.Simulation.run()                  src/python/bindings.cpp:49-72
       frontend.tick() ; memory_system.tick()    (clock_ratio interleave)
  -> PuDTrace frontend                           src/frontend/impl/memory_trace/pud_trace.cpp
  -> GenericDRAM memory system                   src/memory_system/impl/generic_dram_system.cpp:100-163
  -> per-Channel controller (GenericDDR / GDDR7 / HBM34)
       admission  try_send_pud_request           src/controller/pud_execution.cpp:74-100
       allocation protect_pending_pud_compute    src/controller/pud_execution.cpp:34-53
       selection  pick_pud_aware_candidate       src/controller/pud_execution.cpp:251-317
       issue      issue_pud_aware_candidate      src/controller/pud_execution.cpp:136-249
  -> DRAMDevice                                  src/dram/device.cpp:150-235
       issue_pud_command (PuD) / issue_command (ordinary, REF, prep PRE)
  -> retire -> delayed completion (terminal PRE + recovery) -> stats + callback
                                                 src/controller/controller_base.cpp:536-584, 743-780
  -> stats: Simulation.get_stats()               src/python/bindings.cpp:83-90
```

What each component knows (Verified unless noted):

| Component | Operation identity | Footprint | Rows activated | Issue cycle | Command type |
| --- | --- | --- | --- | --- | --- |
| Generator layout JSON | logical op counts, per-output input/constant/result rows, chain/band ownership (`tools/pud_gemm_generator/generator.py:66-121`) | mat_begin/sink per domain | implied by primitive sequence | no | physical opcode only in trace |
| PUD_TRACE file | physical primitive (`RowCopy`, `MAJ3`, …, `LC-MOV`, `GB-MOV`) + CHAIN id (`pud_trace.cpp:107-161`) | explicit mat endpoints and rows per request | operand count | no | no (sequence fixed by type) |
| PuDTrace frontend | chain id; sets `source_id = 0` for every request (`pud_trace.cpp:165`) | via `Request::pud_locations` | — | submission/completion timestamps per chain (`pud_trace.cpp:166-181, 230-233`) | no |
| Request | `type_id` (`src/base/request.h:92-105`) | `pud_locations->operands[i].location` = bank, subarray, local_row, `MatRange`, optional group, `cell_count` (`src/dram/pud_location.h:102-173`) | `occurrence_index` (cursor) + `occurrence_issue_history` (`request.h:129-130`) | history entries | `command`, `final_command` |
| `PuDOccurrence` | action role `PuDCommand` (`src/dram/pud_binding.h:12-16`), operand index, role, terminal (`src/controller/pud_sequence.h:41-52`) | via `locations` | index within sequence | — | binding command id |
| `PuDExecutionContext` | Device phase only (`Closed/ChargeSharing/Sensed/Recovering/Movement*`, `src/dram/device.h:51-66`) | immutable locations | no shadow state (`device.h:42`) | no | no |
| Controller | per-type accepted/completed counts, latency sum (`src/controller/controller_base.cpp:226-260`) | protected contexts list `m_protected_pud` (`controller_base.h:161-165`) | — | `m_clk` | — |

Command sequences per request type are fixed in
`src/controller/pud_sequence.cpp:34-51,77-150` (e.g. MAJ3 = `ACT_PUD_OC,
ACT_PUD, ACT_PUD_S, PREpb`; LC-MOV = `ACT_MOV, RD_MOV, PREpb, ACT_MOV, WR_MOV,
PREpb`; GB-MOV = `ACT_MOV, ACT_MOV, RD_MOV, WR_MOV, PREpb`). Command ids are
resolved per standard through `PuDBinding::command`
(`src/dram/pud_binding_ddr4.cpp:6-19`).

---

## B. Energy attachment points

### B.1 No existing energy/power code

- **Verified.** A grep of `src/` and `python/ramulator/dram/` for
  `power|energy|IDD|VDD|current|voltage|DRAMPower` finds only comments about
  "activation-current" timing exclusions (`src/dram/device.cpp:168`,
  `src/dram/pud_binding_ddr4.cpp:59`, `python/ramulator/dram/gddr7_pud.py:4`).
  No standard (conventional or PuD) carries IDD/VDD presets; `ext/` contains
  only `fmt`, `nanobind`, `yaml-cpp`. No DRAMPower or other power library is
  linked or wired for any standard.
- **Verified.** No Python tool or experiment computes FLOPS, OPS, energy or
  power (grep of `tools/`, `experiments/`, `python/ramulator`).
- **Verified.** Accepted decisions explicitly leave energy unselected:
  `docs/pud/decisions/pud-multistandard-substrate.md:474` ("No energy, SALP or
  functional payload simulation is selected"), and
  `docs/pud/references/pud-primitives.md:108` lists energy values as a separate
  simulator modeling decision.

### B.2 Command issue sites (every place a command reaches the Device)

| Site | Path | Plugins notified? |
| --- | --- | --- |
| `issue_pud_aware_candidate` | `src/controller/pud_execution.cpp:195-217`: allocated compute → `issue_pud_compute` (`controller_base.cpp:474-478`); movement → `issue_pud_movement` (`controller_base.cpp:499-509`); everything else (RD/WR/ACT/PRE, preparatory PRE, priority REF/PREab) → `m_device.issue_command` | yes, `p->on_issue(issued)` at `pud_execution.cpp:213-217` |
| GenericDDR tick | `src/controller/impl/generic_ddr_controller.cpp:59-87` (one command/tick) | via the above |
| HBM/GDDR7 dual-bus slots | `src/controller/impl/hbm_controller_base.cpp:45-58` (PuD-capable path uses the same common issue), conventional path `:91-97` | yes |
| GDDR7 internal RCK start/stop | `src/controller/impl/gddr7_controller.cpp:192-215` | yes (`:209-212`) |
| Device PuD dispatch | `src/dram/device.cpp:150-194` (timing publish, resource occupancy, phase transition, cursor advance) | — (below controller) |
| Device ordinary issue | `src/dram/device.cpp:227-235` | — |

Completion sites:

- Terminal PRE retirement and recovery deadline:
  `controller_base.cpp:572-578`; deadline = terminal PRE issue + `nRP`
  (DDR4, `pud_binding_ddr4.cpp:48-52`) or + `command_cycles(PRE) - 1 + nRP`
  (GDDR7 `pud_binding_gddr7.cpp:29-33`, HBM3 `pud_binding_hbm3.cpp:23-27`).
- Delayed completion, release, per-type statistics, callback:
  `controller_base.cpp:743-780`.
- Read completion `depart = m_clk + read_latency` (`controller_base.cpp:559-563`);
  **Write completes at WR issue**, with an explicit TODO for `nCWL+nBL`
  (`controller_base.cpp:564-571`).

### B.3 Plugin / observer interfaces

- **Verified.** `IControllerPlugin` has three hooks: `pre_schedule()`,
  `on_issue(const Request&)`, `post_schedule()`
  (`src/controller/plugin/i_controller_plugin.h:20-29`). Plugins are created as
  an optional child list of each controller (`controller_base.cpp:177-178`) and
  can `cast_parent<ControllerBase>()` to reach `m_clk`, `m_device.m_spec`,
  `m_channel_id` (e.g. `src/controller/plugin/impl/command_counter.cpp:34-41`,
  `cmd_trace_recorder.cpp:107-161`). They can register stats and implement
  `finalize()/reset_stats()`.
- **Verified.** For PuD issue, the plugin receives a **pre-issue copy** of the
  Request (`pud_execution.cpp:200-213`), so `req.occurrence_index` identifies
  the occurrence being issued, `req.command` its command id, and
  `req.pud_locations->operands[...]` its resolved region. For ordinary/maintenance
  commands it receives the live Request after `issue_command`.
- **Verified.** No completion hook exists for plugins. Completion is only
  observable through `Request::callback` (owned by the frontend) or the
  controller's aggregate counters.
- **Verified.** No memory-system-level plugin or cross-Channel observer exists;
  each controller owns its own plugin instances (`generic_dram_system.cpp:37-45`;
  GDDR7 uses 4 and HBM3 16 controllers, `tools/pud_gemv_generator/targets.py:14-25`).
- Existing plugins usable as templates: `CommandCounter` (counts by command name,
  writes CSV; `command_counter.cpp:25-69`), `CmdTraceRecorder` (per-command
  `clock,command,addr_vec...,type,source` text/binary, per channel;
  `cmd_trace_recorder.cpp:98-203`), `LiveTraceStreamer`, and validation hooks
  (`src/controller/plugin/controller_validation_hook.h`).

### B.4 Statistics emitted today

**Verified** (`controller_base.cpp:190-264`, `pud_trace.cpp:52-60`,
`generic_dram_system.cpp:68-90`, `gddr7_controller.cpp:85-86`):

- Controller: `cycles`; row hit/miss/conflict (ordinary only); read/write/
  maintenance request counts; queue-length integrals and averages incl.
  `pud_queue_len`; read latency; per compute type (`rowcopy, maj3, maj5, not,
  not_copy`) accepted/completed counts and latency sums; per movement type
  (`lcmov, gbmov`) the same plus `pud_<type>_moved_bits`; read/write throughput
  in MB/s (ordinary only). GDDR7 adds RCKSTRT/RCKSTOP counts.
- Memory system: total request counts per type.
- PuDTrace: submitted/completed physical requests, completed command
  occurrences, peak in-flight requests, and per-chain
  first-submit/checkpoint/final cycles.
- Experiment runners: per-command issued counts parsed from the
  CmdTraceRecorder CSV (`experiments/pud_gemm.py:60-67`,
  `pud_gemv_baseline.py` around `:225`), modeled `pud_in_memory_phase_ns`
  (`pud_gemm.py:90-106`).

Not emitted anywhere (**Verified by absence**): per-command counts inside
Ramulator stats (only via plugin/CSV), per-mat or per-bank activity, rows
activated per command, bank/rank state residency (active vs. precharged
standby time), idle cycles, any time-resolved activity profile.

### B.5 Time-resolved concurrency (needed for peak power)

- **Verified.** No time series of concurrent activations exists. The closest
  artifacts are (i) `CmdTraceRecorder`, which records clock, command, bank
  hierarchy, row and column, but **not** mat range, group or request identity
  (`docs/pud/ddr4-pud-user-guide.md:430-443`; `source` is always 0 from
  PuDTrace, `pud_trace.cpp:165`); and (ii) the controller's live
  `m_protected_pud` list and each context's phase (`controller_base.h:161-165`,
  `device.h:51-66`).
- **Inferred.** A per-command event record that also captures
  `pud_locations` mat range and `cell_count` for the issued operand is cheaply
  derivable inside `on_issue` (all fields are on the pre-issue Request). With
  issue clock and the binding's local timing values (e.g. `nPUD_*`, `nRP`) an
  activation interval per command can be reconstructed online (event-driven
  +/- deltas) or offline.
- **Verified.** Conventional `DRAMNode` Bank state is not changed by PuD
  commands (`device.cpp:162-171`: "No conventional Bank/Rank state is closed
  here"; PuD ACTs enter no activation-current history). A background-power
  model that derives "bank active" from conventional state would therefore
  see PuD-busy banks as closed. **Inferred**: PuD activity residency must
  be taken from PuD contexts/events, not from `DRAMNode::m_state`.
- **Verified (relevant to peak power).** PuD activations are excluded from
  `tRRD`/`tFAW` (`docs/pud/decisions/pud-prada-commands-and-timing.md:121,
  203-204`; carried to GDDR7/HBM3, `pud-multistandard-substrate.md:168, 282`).
  The only limits on concurrency are footprint conflicts, command bus
  occupancy, local timing and the 32-entry `pud_buffer_size`
  (`docs/pud/ddr4-pud-user-guide.md:41-48`). Peak power reported by an
  observer would therefore reflect a schedule that has no power-delivery
  constraint.

### B.6 Information available at the issue site for per-command PuD energy

| Needed quantity | Available at `on_issue`? | Source |
| --- | --- | --- |
| command id / role | yes | `req.command`; role via `describe_pud_occurrence` (`pud_sequence.h:72`) or command-id compare |
| issue cycle, tick duration | yes | `m_ctrl->m_clk`; `spec.tick_duration_ps` (`src/dram/dram_spec.h:107`) |
| bank / subarray / local row | yes | `PairedOperand.location.origin` (`pud_location.h:102-107`) |
| mat range, chips spanned, cells | yes | `origin.mats`, `cell_count` (`pud_location.h:161-168`); `resolver->segment_range` (`:211`) |
| number of rows simultaneously raised | **derived**, not stored | position in the fixed sequence: `occurrence_index` + type (MAJ3 → 3, MAJ5 → 5, RowCopy → 1 + destinations so far). **Inferred**; the physical meaning (whether all earlier rows remain connected) is a modeling question |
| LC/GB payload width | yes | `cell_count` of operand 0 = moved bits (`src/controller/pud_request_validation.cpp:205-212`); `hffs_per_mat` per profile (`src/dram/pud_location_ddr4.cpp:50,74,100`) |
| precharge (terminal PRE) | yes | `PuDOccurrence.terminal`; recovery length from binding |
| refresh / RFM / PREab | yes | ordinary path, `req.command` + `bank_targets` |
| ordinary RD/WR burst size | yes | `spec.get_tx_bytes()` (`dram_spec.h:189`) |
| request identity (for per-primitive / per-logical-op attribution) | partially | `type_id`; no logical-op or layer tag reaches the simulator |

### B.7 Performance sensitivity

From the project's performance notes (memory `pud-simulator-performance-state`):
the large wins came from removing per-cycle revalidation and making
protected-context scans cheap; remaining hotspots include
`PuDBinding::command` string lookups (`pud_binding_ddr4.cpp:8-16`, called via
`make_occurrence`, `pud_sequence.cpp:20-30`). Optimizations must keep outputs
byte-identical (memory `pud-perf-verification-recipe`).

- **Verified.** The common issue path already copies the full Request for every
  PuD command (`pud_execution.cpp:200-207`); a `const Request&` plugin adds
  only a virtual call.
- **Verified (scale).** Existing GEMM results show ~0.3–0.95 M issued commands
  over ~0.4–1.3 M ticks (e.g.
  `build/pud-gemm/run-RCQxfUhI/MIMDRAM-IntraMatFirst-fp8-e4m3/...result.json`:
  949,472 commands, 1,285,787 ticks). Per-command O(1) work is cheap.
- **Hot-path hazards (Inferred):** calling `describe_pud_occurrence` per issue
  (string-keyed command lookup), allocating per event, scanning
  `m_protected_pud` or all banks in `pre/post_schedule` every tick, or keeping a
  per-tick dense time series. Prefer precomputed command-id → energy tables,
  event-driven interval accounting, and an opt-in plugin so default outputs
  remain byte-identical.

---

## C. What time is modeled vs. ignored

| Item | Status | Evidence |
| --- | --- | --- |
| PuD primitive command sequences, PRADA phase timing, LC/GB movement edges | modeled | `python/ramulator/dram/pud.py:24-33`; bindings' `movement_timing` |
| Terminal recovery (`nRP`) | modeled, included in completion | `controller_base.cpp:572-578`; `experiments/pud_gemm.py:91-92` |
| Command-bus occupancy of PuD commands | modeled (DDR4: one bus, `command_cycles`; GDDR7/HBM3: row/column bus) | `device.cpp:206-225`; `pud_binding_ddr4.cpp:53-56`; `pud_binding_gddr7.cpp:34-39`; `pud_binding_hbm3.cpp:28-33` |
| Physical target delivery of mat range (T-A abstraction) | **ignored** ("omitted, not physically zero") | `docs/pud/ddr4-pud-user-guide.md:469-473`; `pud_location.h:33-34` |
| Operand placement / initial data write, Q/K replication | **ignored**; measurement starts after placement | `docs/pud/decisions/pud-gemv-gemm-workload.md:369-374`; `docs/pud/ddr4-pud-user-guide.md:424-426`; `pud_gemm.py:107-108` (`inputs_preplaced_and_replicated=True`, `loading_readout_host_folding_timed=False`) |
| Result readout and host fold (residuals) | **ignored** | `pud-gemv-gemm-workload.md:335-337, 369-374`; user guide `:373-377` |
| Constant-row initialization | **ignored**; constants precolored, initialization left to a higher layer | `docs/pud/decisions/pud-operation-physical-lowering.md:40-46` |
| Refresh | DDR4 runs use `NoRefresh`; GDDR7/HBM3 use `AllBank` REF | `targets.py:11,18,24`; `pud-gemv-gemm-workload.md:341-344`; refresh mid-PuD unsupported (`pud-prada-commands-and-timing.md:132-134`) |
| Mode switches (MRS, PuD-mode entry) | not modeled; no such commands in DDR4/HBM3 lists | `python/ramulator/dram/ddr4.py:22`, `hbm3.py:24-29` |
| Power-down / self-refresh | not modeled (no PDE/SRE commands) | same |
| Host issue latency | none beyond PuDTrace's one send attempt per Channel per frontend tick and one outstanding request per chain | `pud_trace.cpp:205-244`; user guide `:365-371` |
| Finite control-engine (bbop) throughput | explicitly not modeled | user guide `:41-48` |
| Functional data | **not modeled in C++**; Ramulator is value-free; Python replay validates functionally | user guide `:416, 490-491`; `tools/pud_gemm_generator/validation.py:163-181` |

How a run starts (**Verified**): PuDTrace loads all requests at setup and
enqueues every chain head as ready (`pud_trace.cpp:63-203`); controller cycle 0
is the start; operands are assumed already resident at their layout rows.

Throughput/FLOPS (**Verified**): no FLOPS/OPS is computed. The reported metric
is `pud_in_memory_phase_ns = max(final chain completion cycle) * tCK_ps / 1000`
(`experiments/pud_gemm.py:90-106`; GEMV non-DDR4 path
`pud_gemv_baseline.py` around `:207-225`). Logical work counts needed for a
FLOPS numerator exist in the layout (`logical_scalar_mul_calls`,
`logical_pud_scalar_add_calls`, `host_add_calls`;
`tools/pud_gemm_generator/generator.py:113-115`).

---

## D. Host-integration surface

### D.1 Frontends

**Verified** (`src/frontend/impl/`):

- `PuDTrace` — PuD-only physical request stream; opcodes limited to the seven
  PuD types (`pud_trace.cpp:107-111`); one outstanding request per CHAIN;
  dependency is CHAIN order only.
- `ReadWriteTrace`, `LoadStoreTrace`, `LatencyThroughputTrace` — ordinary
  Read/Write traces.
- `SimpleO3`, `bhO3` — trace-driven simple cores with LLC issuing ordinary
  Read/Write.
- `External` — used by the gem5 wrapper (`python/ramulator/gem5.py:55,83`);
  `receive_external_requests(type_id, addr, …)` builds `Request(addr, type)`
  (`src/frontend/impl/external.cpp:28-36`). Such a Request has no
  `pud_locations`, so a PuD type from gem5 is rejected at
  `generic_dram_system.cpp:101-103`. The gem5-side code is not in this
  repository (**Unknown** beyond the Python wrapper).

No frontend mixes PuD requests with ordinary Read/Write, and none models host
computation time.

### D.2 Can ordinary READ/WRITE share the memory system with PuD today?

- **Verified: yes, at the controller level.** With a resolver installed,
  ordinary requests are resolved against the same placement
  (`controller_base.cpp:306-314`, `generic_dram_system.cpp:126-130`) and enter
  the normal read/write buffers. Scheduling arbitrates PuD vs. ordinary by age
  after active/priority work (`pud_execution.cpp:293-314`). Existing tests
  exercise the interaction (e.g.
  `tests/controller_scheduling/GenericDDRController/test_pud_conflicts.py:224,
  335, 385`).
- Conflict rules (**Verified**): any ordinary command whose target Bank holds a
  live protected PuD context is blocked (`device.cpp:32-43`); ordinary active
  work and conventional close/recovery must drain before PuD allocation or
  movement acquisition (`controller_base.cpp:419-440, 480-490`;
  `docs/pud/decisions/mimdram-execution-and-timing.md:215-229`); no SALP, so a
  host access to another subarray of a busy Bank waits. Other Banks proceed in
  parallel, subject to shared bus/timing.
- Ordinary data-bus timing is through standard column constraints (e.g.
  `nBL`, `nCCDS/L`, `nWTR`, `python/ramulator/dram/ddr4.py:43-74`). Writes
  complete at issue (`controller_base.cpp:564-571`), so the final write's
  `nCWL+nBL` is not in its completion time.

### D.3 Seams for host→DRAM load and DRAM→host readout

- **(i) Traffic generation.** The layout already records per-output
  `input_rows`, `constant_rows`, `result_rows`, residual positions and
  bank/chip/mat context (`tools/pud_gemm_generator/generator.py:86-100`). The
  C++ resolver can map a `CellID` back to a physical byte (`inverse`,
  `pud_location.h:194`), but Python exposes only profile constants
  (`src/python/bindings.cpp:105-139`). **Inferred natural seams:**
  (a) extend the PuDTrace grammar/frontend with ordinary `RD`/`WR`
  (row, column-burst) records in the same CHAIN dependency model, sending
  `Request(addr, Read/Write)` with `size_bytes = tx_bytes` through the same
  `memory_system->send`; (b) a new frontend that composes phases (load
  stream → PuD chains → readout stream) with explicit barriers; or
  (c) run phases as separate simulations and add times (no overlap,
  simplest). Under the ideal-transposition assumption, a whole mat-row load is
  a sequence of full-row bursts (**Inferred**: for the DDR4 x8 profile, an 8 KiB
  rank row = 128 × 64 B bursts; to be confirmed against the profile's
  burst/group mapping, `pud_location_ddr4.cpp:36-57`).
- **(ii) Host-processor composition.** No host compute model exists in the PuD
  path. **Inferred seams:** (a) analytical host phases inserted as timed
  delays/barriers in a mixed frontend (e.g. a `HOST <cycles>` record gating a
  CHAIN); (b) offline composition in the Python runner using PuD timestamps
  already exported per chain; (c) an external simulator (gem5) driving the
  `External` frontend — requires a new PuD-capable ingress API, since
  `receive_external_requests` carries no PuD locations.

---

## E. Multi-standard differences that matter

| Aspect | DDR4 (`DDR4_PuD_Movement`) | GDDR7 (`GDDR7_PuD`) | HBM3 (`HBM3_PuD`) |
| --- | --- | --- | --- |
| Controller / channels in runners | `GenericDDR`, 1 ch, 1 cmd/tick | `GDDR7`, 4 ch, row+column bus per tick | `HBM34`, 16 ch × 2 PC, row/column slots, column on rising edge |
| Evidence | `targets.py:9-13`, `generic_ddr_controller.cpp:59-87` | `targets.py:14-19`, `gddr7_controller.cpp:108-119` | `targets.py:20-25`, `hbm34_controller.cpp:72-90` |
| Tick unit | CK (833 ps) | CK4 (571 ps) | half-CK |
| Command-bus resources | one shared bus (`pud_binding_ddr4.cpp:53-56`) | row/column (`pud_binding_gddr7.cpp:34-39`) | row/column (`pud_binding_hbm3.cpp:28-33`) |
| PuD command cycles | DDR4 defaults | 2 for ACT_PUD*/MOV, 1 for N (`gddr7_pud.py:27-30`) | per `hbm3_pud.py:23` |
| Recovery | `+nRP` | `+cycles(PRE)-1+nRP`, nPPD publish | same + per-PC nPPD |
| Placement profile | 8 chips × 16 mats × 512 cells, H=4, 1024 rows/subarray (`pud_location_ddr4.cpp:36-57`) | 1 chip × 32 mats, H=8, 512 rows/subarray (`:60-80`) | 1 32-bit slice × 16 mats, H=16, 512 rows/subarray (`:83-101`) |
| Refresh in runners | NoRefresh | AllBank | AllBank |
| Extra commands | — | RCKSTRT/RCKSTOP (`gddr7_controller.cpp:192-233`) | RFM (zero in eval) |

**Inferred implications:** per-command energy tables must be per standard and
per tick unit; "chips" means different physical things (DDR4 = 8 devices in a
rank, HBM3 = one pseudo-slice, `pud_location_ddr4.cpp:85`), so per-mat scaling
must use profile geometry; system-level peak power for GDDR7/HBM3 needs
aggregation across 4/16 controller instances that currently share no observer
and whose clocks are aligned only by the common tick loop.

---

## F. Gap list

### F.1 Energy accounting

| # | Gap | Kind |
| --- | --- | --- |
| E1 | Opt-in controller plugin counting issued commands by id (and by PuD role) with per-occurrence payload (mat count, `cell_count`, rows-raised index), registered as stats; precomputed id tables to avoid string lookups | mechanical |
| E2 | Extended command recorder with mat range, group, cell count, request type and a request sequence id (CmdTraceRecorder lacks these, user guide `:440-443`) | mechanical |
| E3 | Per-command energy parameters for PuD commands (ACT_PUD, ACT_PUD_OC, ACT_PUD_S, ACT_PUD_S_OC, N, PREpb-after-PuD, ACT_MOV, RD_MOV, WR_MOV) | **Decision D1** |
| E4 | Conventional DRAM energy (ACT/PRE/RD/WR/REF, background) for DDR4/GDDR7/HBM3 | **Decision D2** |
| E5 | Background/standby energy and residency: which state counts as "active" during PuD | **Decision D3** |
| E6 | Event-driven activity interval accounting for average and peak power; window size; cross-channel aggregation | mechanical once D4 decided |
| E7 | FLOPS numerator: which logical ops count (layout counts exist) | **Decision D5** |
| E8 | Whether peak-power results should feed back as a scheduling constraint | **Decision D6** |
| E9 | Byte-identical default outputs; plugin disabled by default | mechanical (perf recipe) |

### F.2 End-to-end host + PuD

| # | Gap | Kind |
| --- | --- | --- |
| H1 | Frontend able to issue ordinary RD/WR and PuD requests with dependencies (extend PuDTrace or new frontend) | mechanical once D7 decided |
| H2 | Generator output of load/readout traffic from layout rows (incl. replication of Q/K, constants) | **Decision D8** |
| H3 | Python access to `LocationResolver::inverse` / burst mapping | mechanical |
| H4 | Write completion includes `nCWL+nBL` (TODO at `controller_base.cpp:565-567`) | mechanical, but changes ordinary behavior → needs user approval |
| H5 | Host compute model for softmax/scaling and host fold | **Decision D9** |
| H6 | Overlap policy between load, PuD and readout phases (Bank-scope blocking applies) | **Decision D10** |
| H7 | Refresh policy for e2e runs (DDR4 currently NoRefresh) | **Decision D11** |
| H8 | Command/target-delivery cost of PuD commands (T-A) | existing accepted omission; reopen only if user wants |

### F.3 Decision questions (alternatives only; none chosen)

- **D1 PuD per-command energy model.** What energy does each PuD command
  cost and how does it scale? Alternatives: (a) per-command constants derived
  from a conventional ACT/PRE energy times a multiplier per simultaneously
  raised row (Ambit/SIMDRAM-style); (b) charge-based model per activated
  bitline × `cell_count` × rows raised; (c) values taken from a cited PuD
  paper per standard; (d) external tool (e.g. DRAMPower/CACTI-derived) with
  PuD extensions. Also: does energy scale with selected mat range
  (MatRange-proportional) or with the full row?
- **D2 Conventional energy source.** (a) integrate DRAMPower (DDR4 supported;
  GDDR7/HBM3 coverage uncertain); (b) IDD/VDD-based Micron-style formulas
  per standard with project-chosen presets; (c) per-command energy constants
  from literature.
- **D3 Background power during PuD.** (a) treat Banks with a protected PuD
  context as active standby; (b) attribute background only by conventional
  state (PuD-busy banks look precharged — `device.cpp:162-171`); (c) a
  separate PuD-mode background term.
- **D4 Peak-power definition.** (a) max over a sliding window of W ns
  (choose W, e.g. tFAW-like or 1 µs); (b) per-tick instantaneous from
  modeled activation intervals; (c) max per-command-burst energy / duration;
  plus scope: per device, per Channel, or whole system.
- **D5 FLOPS numerator.** (a) logical MACs of the attention layer
  (2·M·N·K); (b) only PuD-executed logical MUL/ADD (layout counts);
  (c) include host-side ops (fold, softmax); and FP8/INT8 counted as
  "FLOPS" vs. "OPS".
- **D6 Power-delivery constraint.** Keep PuD activations exempt from
  tRRD/tFAW (current Accepted rule) and only report peak power, or add a
  PuD activation-window/power budget that throttles the schedule.
- **D7 Host-traffic interface.** (a) extend PUD_TRACE with RD/WR/HOST
  records in CHAINs; (b) new composed frontend with phase barriers;
  (c) separate simulations summed; (d) gem5/External with new PuD ingress.
- **D8 Data-load content.** What must be written/read: inputs only, inputs
  + replicated copies (Q per output slice, K across chips), constant rows,
  residual readout only vs. final outputs; per-row granularity (full row vs.
  only used mats); is replication done by host writes or by in-DRAM RowCopy?
- **D9 Host-processor model for non-PuD parts.** (a) analytical
  (roofline/throughput constant per op); (b) existing SimpleO3/bhO3 trace cores;
  (c) external simulator (gem5/GPU model); and whether host ops overlap
  with PuD.
- **D10 Overlap/scheduling.** Strict phases (load → compute → readout) vs.
  pipelined per bank/band (allowed by Bank-scope conflicts, other banks
  continue) vs. layer-level double buffering.
- **D11 Refresh in e2e/energy runs.** Keep NoRefresh for DDR4, or enable
  AllBank for all standards (refresh energy and blocking then appear).

---

## Evidence boundary

All Verified statements come from the cited source/doc lines at the baseline
above. Physical energy behavior of PuD commands, DRAMPower coverage of GDDR7/
HBM3, and gem5-side integration code are **Unknown** from this repository and
are covered by other investigations.
