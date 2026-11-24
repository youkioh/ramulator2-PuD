Status: Proposed

Question

How does the simulator account DRAM energy and power for conventional and
PuD commands, including `k`-subarray PuD activation, background, refresh, and
I/O, and how are total energy, FLOPS/J, average power, and peak power defined,
sourced, and validated for the DDR4 attention evaluation?

Decision

Labels: **[U]** = core choice 2A selected by the user on 2026-11-20 (or on
the date given with the label);
**[P]** = delegated derived decision for batch review; **[A]** = default value
that is a modeling assumption, configurable.

**1. Architecture and scope** (audit D2, D6; tools §6 items 1, 9, 10)

- [U] An opt-in controller plugin `PuDEnergy` (`IControllerPlugin`) observes
  `on_issue` and `post_schedule`. It never changes scheduling; with the plugin
  absent, outputs are byte-identical to today, and with it present the issued
  command stream is identical.
- [U] Peak power is reported only. PuD activations stay exempt from
  `tRRD`/`tFAW`; no power-budget throttle is added.
- [P] Standard scope: DDR4 (`DDR4_PuD`, `DDR4_PuD_Movement`). The plugin
  rejects any other standard unless every constant is supplied explicitly
  (no GDDR7/HBM3 defaults exist). Upstream Ayna/`IPowerModel` is not merged.
- [P] Energy domains, each reported separately: DRAM core dynamic
  (conventional, PuD), DRAM I/O, DRAM background, DRAM refresh; host energy
  is defined by the [e2e decision](pud-e2e-attention-host-model.md). Totals are
  reported with and without background+refresh (the latter is the
  prior-art-comparable subset), and with and without host energy.
- [U] An offline script reproduces (a) the plugin's dynamic event energy from
  command counts (exact oracle) and (b) prior-art count-based totals
  (CACTI-constant style).

**2. Constants** (audit D1, D2; tools §6 items 4, 8; source: tools report §8.2)

Default preset `DDR4_8Gb_x8_2400_MicronRevH` [A]: Micron 8Gb DDR4 datasheet
Rev. L, Table 152, die Rev. H, x8, DDR4-2400, **datasheet maximum limits**:

| Parameter | Default | Parameter | Default |
| --- | --- | --- | --- |
| `vdd` | 1.2 V | `vpp` | 2.5 V |
| `idd0` | 55 mA | `ipp0` | 3 mA |
| `idd2n` | 39 mA | `idd3n` | 47 mA |
| `ipp3n` | 4.5 mA | `idd4r` | 147 mA |
| `idd4w` | 181 mA | `idd5r` | 49 mA |
| `ipp5r` | 5.5 mA | `idd7` | 228 mA |
| `ipp7` | 16 mA | `chips` | from placement profile (8) |

Further parameters: `wordline_increment = 0.22` [A] (Ambit DDR3 rule);
`n_energy_fraction = 0.88` [U, 2026-11-24; value remains an assumption,
configurable] (`N` energy back-calculated from PRADA Figure 9, NAND − AND
estimator in this model's COPY = 1.22E convention; tools report §9; replaces
the earlier 0.504 SALP-split default, so e2e `MODEL_VERSION` is `phase5-2`);
`oc_energy_fraction = 0.0` [A] (no source for offset cancellation);
`salp_periphery_fraction = 0.496` [A] (SALP §6.3);
`io_energy_pj_per_bit = 11.3` [A] (PipeDRAM artifact DDR4 `E_IO = 5.79 nJ`
per 64 B; provenance Unknown, sensitivity range 5.5–11.3).
Every constant and every derived value is written to the output record with an
`assumption` flag.

Derived per chip, with timing from the active spec (`tCK`, `nRAS`, `nRP`,
`nRC`, `nBL`, `nREFI`); DDR4-2400R values in parentheses:

```text
E_ACT  = VDD*(IDD0-IDD3N)*tRAS                       (0.3119 nJ)
E_PRE  = VDD*(IDD0-IDD2N)*tRP                        (0.2559 nJ)
E      = E_ACT + E_PRE                               (0.5678 nJ)
E_RD   = VDD*(IDD4R-IDD3N)*nBL*tCK                   (0.3998 nJ / BL8)
E_WR   = VDD*(IDD4W-IDD3N)*nBL*tCK                   (0.5358 nJ / BL8)
E_REF  = VDD*(IDD5R-IDD2N)*tREFI                     (93.6 nJ / REF)
P_PRE_STBY = VDD*IDD2N                               (46.8 mW)
P_ACT_STBY = VDD*IDD3N + VPP*IPP3N                   (67.65 mW)
P_SALP_EXTRA = (IDD3N-IDD2N)*VDD/banks_per_rank      (0.6 mW per extra open subarray)
E_IO   = io_energy_pj_per_bit * 512 bits             (5.79 nJ per DIMM burst)
```

The VPP part of ACT (`VPP*(IPP0*tRC - IPP3N*(tRAS+tRP))`) is negative for
these limits and is clamped to 0, as the tools report recommends.

**3. Per-command energy table** (audit D1; tools §6 item 3)

The key is the issued command identity (PRADA phase command). Energy is per
chip, multiplied by `chips` (all chips act in lockstep for every command on
this path) and by the `k` factor of §4:

| Command | Category | Energy per chip | Interval for power |
| --- | --- | --- | --- |
| `ACT` | `conventional_act` | `E_ACT` | `nRAS` |
| `PREpb`, `PREab` (conventional) | `conventional_pre` | `E_PRE` per closed Bank | `nRP` |
| `RD` / `WR` | `rd` / `wr` (+`io`) | `E_RD` / `E_WR` (+`E_IO`/chips) | `nBL` |
| `RDA` / `WRA` | as RD/WR plus `conventional_pre` | `E_RD`/`E_WR` + `E_PRE` | `nBL`, then `nRP` |
| `REFab` | `ref` | `E_REF` | `nRFC` |
| `ACT_PUD`, `ACT_PUD_OC` | `pud_wordline` | `0.22*E` (+ `oc*E` for `_OC`) | `nPUD_ACT` / `nPUD_ACT_OC` |
| `ACT_PUD_S`, `ACT_PUD_S_OC` | `pud_sense` | `E_ACT` (+ `oc*E` for `_OC`) | `nPUD_ACT_S` / `nPUD_ACT_S_OC` |
| `N` | `pud_n` | `0.88*E` | `nPUD_N` |
| `PREpb` terminal of a PuD request | `pud_pre` | `E_PRE` | `nRP` |
| `ACT_MOV`, `RD_MOV`, `WR_MOV` | `unmodelled` | 0, counted | — |

A `PREpb` is a PuD terminal iff the request is a PuD type and the pre-issue
`occurrence_index >= 1`; a preparatory `PREpb` (index 0, ordinary path) is
conventional. `PREab` charges `E_PRE` once per Bank it closes.

Resulting primitive totals per chip (`k = 1`): RowCopy with `n` destinations
`E*(1 + 0.22n)` (0.693 nJ for one), MAJ3 `1.44E` (0.818), MAJ5 `1.88E`
(1.067), NOT `E + 0.88E = 1.88E` (1.067), NOT_COPY `2.10E` (1.192). This is
the tools report §8.3 rule (one sense + precharge = `E`; each extra raised
wordline `+0.22E`) with `N = 0.88E` from tools §9.

**4. `k`-subarray scaling** (PAGE D6; tools §8.3)

- [U] Primary: every PuD command of a request with `k` subarrays costs
  `E_cmd*(0.496 + 0.504*k)`. Upper bound: `E_cmd*k`. Both totals are
  accumulated in the same run and reported (`*_primary`, `*_upper`). The
  factor applies uniformly to every PuD command, `N` included.
- [P] Background adds `P_SALP_EXTRA*(k-1)` per chip while a `k`-set context
  is open.

**5. Background and residency** (audit D3; tools §6 item 6)

- A Bank is *open* from an ordinary `ACT` until its `PREpb`/`PREab`/`RDA`/`WRA`
  closes it, and from the first occurrence (index 0) of a PuD request until
  that request's terminal `PREpb` issue.
- The rank is in active standby while any Bank is open and in precharged
  standby otherwise. Background energy integrates `chips*P_ACT_STBY` or
  `chips*P_PRE_STBY` over cycles, plus §4's SALP term. It is reported as
  `background_active`, `background_precharged`, `background_salp_extra`.
- Refresh energy is the `ref` category; background continues during refresh.
  Power-down and self-refresh are not modeled.

**6. Average and peak power** (audit D4; tools §6 item 7; scale-down §4.5)

- Average power = total energy / simulated time, per DIMM.
- Each event's energy is spread uniformly over its §3 interval starting at its
  issue cycle; background is piecewise constant. Peak power is the maximum
  over **sliding** windows of `W` cycles of (energy in window)/(W*tCK),
  computed exactly by a per-cycle rate difference array.
- [U] Windows: `W = nFAW` (26 CK), `nRC` (55 CK), and 1 us
  (`ceil(1e6 ps / tCK_ps)`, 1,201 CK). Configurable list `peak_windows_ck`.
- Reported per DIMM, total (dynamic + background + refresh) and dynamic-only,
  for primary and upper `k` scaling, each with its window start cycle.
  Per-chip values equal per-DIMM / `chips` on this path.
- [U] Reference envelopes reported beside the peaks:
  tFAW envelope `chips*(4*E/tFAW + P_ACT_STBY)` (0.84 + 0.54 W/DIMM) and IDD7
  envelope `chips*(VDD*IDD7 + VPP*IPP7)` (2.51 W/DIMM).
- An optional window trace (`trace_path`, window `trace_window_ck`, default
  the 1 us window) records per fixed window: start cycle, `dynamic_nj`,
  `dynamic_upper_nj`, `background_nj`, `refresh_nj`, `io_nj`, `commands`. The
  e2e runner uses it for phase attribution and per-phase bus utilization.

**7. Efficiency metrics** (audit D5; tools §6 item 2)

- FLOPs are logical matmul FLOPs `2*M*K*N`: attention core = Score
  `2*G*128*L` + Context `2*G*L*128` per instance; layer = core + QKV
  generation + output projection (formulas in the e2e decision). Softmax,
  scaling, and partial-sum accumulation are not counted.
- FLOPS/J = FLOPs / energy of the same boundary. INT8 runs report the same
  quantity labeled OPS/J.
- Per-channel and system values follow the scale-down rule of the e2e
  decision.

**8. Output record** (plugin `path`, JSON)

```text
schema "pud-energy", schema_version 1, standard, preset, tck_ps, cycles, chips,
constants {name: {value, unit, assumption}}, derived {name: value},
command_counts {command: {k: count}},
energy_nj {category: value}            # primary k scaling
energy_upper_nj {category: value}      # linear k scaling
totals_nj {dynamic, io, background, refresh, total, total_upper,
           dynamic_comparable}         # comparable = dynamic without io
residency_cycles {active_standby, precharged_standby}
average_power_mw {total, total_upper}
peak_power_mw {window_name: {window_ck, total, total_upper, dynamic,
               dynamic_upper, start_cycle}}
envelopes_mw {tfaw, idd7}
```

Categories: `conventional_act`, `conventional_pre`, `rd`, `wr`, `io`, `ref`,
`pud_wordline`, `pud_sense`, `pud_n`, `pud_pre`, `background_active`,
`background_precharged`, `background_salp_extra`; `unmodelled_commands` is a
count.

**9. Validation and cross-check**

- Oracle: from `command_counts` and `constants`, the offline script recomputes
  every dynamic category exactly (floating-point tolerance only).
- Prior-art comparable totals (offline, PuD only, no background/refresh/I/O):
  CACTI 7 DDR4 8 KB-row constants via pLUTo, `ACT 0.207`, `PRE 0.458` nJ per
  DIMM row; RowCopy(`n` dst) `(1+n)*ACT + PRE`; MAJ3 `(ACT+PRE)*1.44`; MAJ5
  `(ACT+PRE)*1.88`; NOT `2*ACT + PRE`; NOT_COPY `3*ACT + PRE`; `k` scaling
  linear. Reported beside the plugin's `dynamic_comparable`.
- Sanity checks reported, not enforced: the conventional-only stream matches
  the closed-form IDD totals; peak versus envelopes; the SiMRA observation
  (32-row activation below REF power) as a direction check.

**10. Implementation refinements** ([P], WU2.1/WU2.3, 2026-11-20)

- Output files are per channel, as `CmdTraceRecorder`: `<path>.ch<N>` and
  `<trace_path>.ch<N>`.
- Constant parameters default to a negative "take from `preset`" sentinel;
  `preset = "none"` requires every current/voltage explicitly. `chips`
  defaults to `channel_width / dq` (8, equal to the placement profile). Plain
  `DDR4` is accepted with the preset (same part, conventional baseline).
  Python float parameters reach C++ through `std::to_string` (6 decimals), so
  units are chosen to keep values >= 1e-3 (V, mA, pJ/bit).
- `command_counts` keys are command roles: `PREpb` (conventional, incl. the
  preparatory PRE of a PuD request), `PREpb_PUD` (PuD terminal), `PREpb_MOV`,
  `other`; `pre_all_closed_banks` records the Banks closed by `PREab`. These
  make the §9 oracle exact.
- The `PREpb` occurrences of LC/GB movement are `unmodelled` (0 energy,
  counted), consistent with movement being unmodelled.
- Residency: every controller-sequenced request, movement included, keeps
  its Bank open from its occurrence-0 issue through its terminal occurrence
  issue (LC-MOV's internal PRE->ACT gap counts as open). State changes apply
  from the issue cycle. With several ranks, residency cycles are summed over
  ranks.
- Category energies are computed from counts at finalize (not summed per
  event), so plugin and oracle use the same arithmetic.
- "dynamic" includes `io` and excludes `ref`; peak `dynamic` likewise.
  Additional output fields: `derived` entries carry `{value, unit,
  assumption}` and include the timing values used and
  `E_ACT_VPP_unclamped`; `totals_nj.dynamic_upper`,
  `dynamic_comparable_upper`; `residency_cycles.salp_extra_subarray_cycles`;
  per window a start cycle per series and `full_window`. A run shorter than a
  window reports its whole-run average with `full_window: false`.
- The window trace is CSV (`start_cycle, cycles, dynamic_nj,
  dynamic_upper_nj, background_nj, refresh_nj, io_nj, commands`), uses the
  same spread energy as the peaks, ends with a partial window, and omits
  event tails past the last simulated cycle.
- Prior-art tool: requests keyed `(type, k, destinations)`, read from a
  `PUD_TRACE` (versions 1–3) or from controller statistics (RowCopy
  destination counts must then be supplied).
- `k` (WU2.2): the plugin reads `origin.subarray_count` of the request's
  first operand (validation requires all operands to share it); requests
  without PuD locations have `k = 1`. The record reports
  `subarray_count_source: "request_operands"`.
- The `k` key of `command_counts` is the `k` that scales the command: PuD
  phase roles (`ACT_PUD*`, `N`, `PREpb_PUD`) are counted under the request's
  `k`; every other role (conventional, the preparatory `PREpb` of a `k`-set
  request, movement, `other`) under `k = 1`, and is never `k`-scaled.
- The §4 SALP term covers each `k`-set context from its first PuD occurrence
  issue to its terminal `PREpb` issue (the preparatory `PREpb` is a
  prerequisite, not an occurrence, as for §5 residency); overlapping contexts
  add their `k-1`. Peak windows include the primary/upper `k` scaling of
  dynamic energy and the SALP term in both total series.

Rationale

- An in-simulator plugin is the only surveyed option that yields peak power
  with `k` and rows from issue timestamps, and it uses the existing PuD-aware
  `on_issue` hook (tools §5 B). Rejected: offline-only (no peak power),
  extended DRAMPower (fixed command enum, one-row Bank model, still needs a
  project PuD table), and the hybrid (two state machines).
- Micron datasheet limits are citable and per part; they are upper bounds,
  which biases energy conservatively for both PuD and baseline. CACTI
  constants are kept only as the prior-art comparison.
- A per-command table keyed by phase command charges energy when the physical
  phase happens and reproduces the literature primitive totals exactly, so no
  request-level bookkeeping is needed.
- Uniform `k` scaling is the user's formula; the linear upper bound brackets
  PAGE's "almost linear" statement.
- Rank-level active/precharged residency is the DRAMPower convention.
  Counting PuD-busy Banks as open corrects the fact that PuD commands do not
  change conventional Bank state (audit B.5).
- Sliding windows avoid the up-to-2x underestimate of fixed bins at
  `tFAW` scale; the difference array keeps the cost O(1) per tick and per
  event.
- Movement energy is left unmodelled with a count because LC/GB are not on
  the evaluated path and no source exists.

Evidence

- Constants, formulas, envelopes, and `k` candidates:
  [tools report](../references/investigations/2026-11-20-energy-tools-and-integration-options.md)
  §1.1, §3, §4, §5, §8.2–8.5.
- Prior-art practice (CACTI, +22%, no background, no peak):
  [prior simulators report](../references/investigations/2026-11-20-energy-prior-pud-simulators.md)
  §1–§7.
- Hook availability, information at issue, and hot-path hazards:
  [audit](../references/investigations/2026-11-20-energy-e2e-simulator-audit.md)
  §B.
- PAGE power statements: [PAGE investigation](../references/investigations/2026-11-20-page-same-offset-salp.md)
  §1.6.
- `N` energy bounded from PRADA's own Figure 9 (energy/throughput bars) and
  Figure 8 (SPICE NOT waveform), with an `n_energy_fraction` sensitivity run:
  [tools report](../references/investigations/2026-11-20-energy-tools-and-integration-options.md)
  §9 (2026-11-24).

Open issues

- The +22% rule is DDR3-era and not re-derived for sub-20 nm DDR4;
  offset-cancellation energy has no source. PRADA's Figure 9 is roughly
  consistent with it (implied increment about 0.12–0.16, tools §9.2).
- `N` energy has no direct source. The 0.88 default (§2) is a
  back-calculation from PRADA's undisclosed simulator accounting, not a
  measurement: its figures imply `N ≈ 0.89–0.94 E` in this model's
  COPY = 1.22E convention (0.59–0.94 over fits; bitline physics 0.43–1.0);
  tools §9. Sensitivity range 0.6–1.0 (1.0 = conservative bound);
  confidence low to moderate. The effect on the attention results is
  second-order (0.504 → 0.88: PuD dynamic +1.8–2.1%, DRAM total
  +0.24–0.40%, tFAW peak unchanged at the two measured points). The Phase-5
  [results report](../references/investigations/2026-11-20-e2e-attention-energy-results.md)
  still uses 0.504 (dated note there: over the whole sweep PuD dynamic
  +1.6–3.2%, DRAM total +0.06–2.4%).
- `k`-subarray energy for DDR4 is unmeasured; the SALP 49.6% split is DDR3,
  55 nm.
- Datasheet maxima, not typical currents; VPP wordline-pump energy cannot be
  isolated from the limits.
- I/O energy provenance is Unknown (Micron TN-40-07 not retrieved).
- Whether peak power should constrain scheduling remains the open
  activation-current issue of
  [pud-prada-commands-and-timing](pud-prada-commands-and-timing.md).
- GDDR7/HBM3 constants are not provided.
