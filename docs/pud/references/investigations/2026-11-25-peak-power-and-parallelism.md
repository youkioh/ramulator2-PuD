# Peak power and parallelism (Banks, `k`) in DDR4 PuD

Date: 2026-11-25. Investigation snapshot, not a decision. Model authority:
[energy/power model](../../decisions/pud-energy-power-model.md) (E; §4 `k`
scaling, §6 windows/envelopes), [PRADA commands and timing](../../decisions/pud-prada-commands-and-timing.md)
(PuD activations exempt from `tRRD`/`tFAW`). Scripts and data:
`experiments/pud_peak_power/` (`data/*.csv`).

Labels: **Verified** (read in the cited primary source), **Measured** (our
simulator, reproducible with the scripts), **Inferred** (my derivation),
**Unverified** (secondary source or snippet only, or not found).

## 0. Direct answers

1. **How peak is computed.** Each issued command's energy (E §3) is spread
   evenly over its interval starting at the issue cycle. Background is a
   per-cycle constant. Peak is the largest sliding-window mean over `W` = 26 CK
   (`tFAW`), 55 CK (`tRC`) or 1,201 CK (1 µs) (E §6). The offline
   reconstruction (`windows.py`) reproduces every plugin peak exactly. At
   `k = 1` the reported 4.3 W/DIMM peak falls in a **WR transfer phase** (I/O
   1.74 W + WR array 1.29 W + ACT/PRE 0.74 W + background 0.54 W). The
   **PuD-phase peak is 2.67 W** (2.13 W dynamic): 1.06x the IDD7 envelope
   and 1.94x the tFAW envelope (§2.1).
2. **Real constraints.** A commodity chip encodes its activation-current
   limit only as the external `tRRD_S/L` and `tFAW`. These exist because many
   concurrent ACTs droop the internal supply and the internal regulators and
   pumps are sized for them (Newton §III-D). No datasheet number bounds
   multi-row or multi-subarray activation. IDD values are time averages.
   Refresh uses internal sequencing outside `tFAW`. The DIMM has no
   regulator of its own in DDR4. The system-level limits are thermal and
   average-power limits (§1).
3. **SALP / `k`.** Under the primary rule `0.496+0.504k`, one `k`-command
   costs 1.50x / 2.51x / 4.53x / 8.56x the energy at `k` = 2/4/8/16. Single-Bank
   peak follows that rule exactly. One `k`-command activates `k` subarrays in
   the same instant. That is a burst `tFAW` would forbid for `k > 4`
   ordinary ACTs, and the literature does not quantify what it costs
   electrically (§1.2, §2.3).
4. **Bank-level parallelism vs peak.** The two are strongly correlated.
   PuD-phase dynamic peak grows almost linearly up to 4 Banks (187 → 733 mW).
   It then flattens (1.29 W at 8, 2.14 W at 16 Banks). The cause is the shared
   command bus (1 command/CK; 26 commands per `tFAW` window; utilization 0.77
   at 16 Banks): it serializes and interleaves the Banks' commands (§2.2). At
   equal simultaneously-active subarrays (`Banks x k` = 16), `k` gives a
   **lower** peak than Banks under the primary rule (2.19 vs 2.68 W total).
   Under the linear upper bound it gives a **higher** one (3.57 vs 2.68 W).
   `k` also avoids the bus cap (281 vs 252 subarray-primitives/µs).

## 1. Evidence: what bounds DRAM peak power

### 1.1 Constraint taxonomy

| Level | Constraint | Kind | Value (8Gb x8 DDR4-2400) / statement | Status |
| --- | --- | --- | --- | --- |
| chip | `tRRD_S`, `tRRD_L` | timing that encodes activation current | max(4CK, 3.3 ns) = 4 CK; max(4CK, 4.9 ns) = 6 CK (Micron Table 161, pp.356–357) | Verified |
| chip | `tFAW` (1KB page) | timing that encodes activation current | max(20CK, 21 ns) = 26 CK; "applies across different bank groups" (pp.140–141). The datasheet gives no reason | Verified |
| chip | why `tFAW` exists | hard electrical limit (internal) | "Many concurrent ACT command operations cause severe internal voltage drop"; "To reduce tFAW, the internal LDO ... and the DC-DC pump driver strength must be increased"; "higher die area" (Newton, MICRO 2020, §III-D). HiRA §5.2: four per `tFAW` keeps activations "within the power budget of a DRAM rank". Bhati et al. TC 2016 §4.1: ACTs "follow tRRD and tFAW to meet DRAM power constraints". Proteus §5.5: protects "the DRAM reference voltage" | Verified; JEDEC JESD79-4 wording Unverified (paywalled) |
| chip | IDD0 / IDD4R/W / IDD7 / IPP | time-averaged currents, not peaks | IDD0 "one bank active at a time"; IDD4 "all banks open, RD/WR cycling"; IDD7 bank-interleaved ACT+RDA at the `nRRD`/`nFAW`-limited rate ("two times interleaved cycling through banks") (Table 136, pp.314–317; pattern Table 145, p.326). Rev H x8-2400: IDD0 55, IDD3N 47, IDD4W 181, IDD7 228, IPP7 16 mA (Table 152) | Verified |
| chip | VPP rail | hard electrical limit (wordline supply) | 2.5 V −125/+250 mV, "DRAM activating power supply", AC noise ±120 mV (p.1, p.27, Table 78). DDR4 takes VPP from outside the chip. Why (charge-pump efficiency) | rail Verified; reason Unverified (patent snippet) |
| chip | internal power network / IR drop | hard electrical limit | Droop causes recovery delays (Newton §III-D). No source in `Papers/` links IR drop to sensing margin. PRADA §5.6 discusses charge-sharing margin, not IR drop | Verified (Newton); sensing-margin link Unverified |
| chip | refresh | internal sequencing outside `tFAW` | `tRFC1` 350 ns; 8,192 REF/64 ms (pp.20, 147) → 8 rows/Bank x 16 Banks = 128 rows per REF. Auto-refresh activates "faster than the tRRD ... and tFAW ... constraints, since ... power surge are exactly known" (Bhati §4.1). The datasheet has no IDD5B; IDD5R is a REF-every-`nREFI` average | Verified; rows per REF Inferred |
| chip | what refresh implies | Inferred | About 128 activations per 350 ns ≈ 2x the external `tFAW` rate (4 per 21 ns ≈ 67 per 350 ns). The power network carries more than `tFAW` when the vendor schedules it. How many rows are open *simultaneously* is not disclosed | Inferred |
| DIMM | rails | supply | VDD 1.2 V, VPP 2.5 V, VDDSPD; VDD/VDDQ merged in the module (p.313). DDR4 modules have no on-module regulator; DDR5 moves it onto the module (PMIC, JESD301) | VDDQ merge Verified; rest Unverified (snippets) |
| DIMM | power calculation | average method | Micron TN-40-07: sum of background, activate, R/W, I/O, refresh averages, including VPP | Unverified (download blocked) |
| system | thermal | thermal/average limit | `TC` 0–85 °C; 85–95 °C needs 2x refresh (`tREFI` 3.9 µs) (Table 77, p.262). The memory controller throttles bandwidth from DIMM sensors (Intel CLTT/OLTT) | datasheet Verified; Intel Unverified (snippet) |

Separation: the *hard* limits (supply droop, VPP noise, regulator and pump
drive) have no published number. The only enforceable encoding is
`tRRD`/`tFAW`, and it applies to external ACTs. The published *currents* are
averages. *Thermal* limits act on µs–ms averages. A sub-100 ns peak model
can therefore only be compared with envelopes derived from averages (E §6),
not with a specified limit.

### 1.2 What the PuD literature assumes

- **PRADA §5.6, p.6 (Verified, exact):** "In general, when sequentially
  activating 4 or more rows, the limitations of tFAW should be considered.
  However, as ORGR [27] argues, tRRD and tFAW are external and internal power
  network constraints considering the situation where Read and Write commands
  are applied after the ACT command and there is data in/out. Therefore,
  activations that occur during a series of computations during PIM operation
  is free from these timing constraints because it does not accompany Read and
  Write commands."
  - The claim: `tRRD`/`tFAW` budget power for ACT+RD/WR+I/O, so ACTs without
    data transfer are exempt.
  - It gives no measurement.
  - Ref. [27] is Mathew et al., MEMSYS 2017. Its support for the claim is
    examined in §5 (follow-up): it is a stretch.
  - It contradicts the reasons in Newton, HiRA and Bhati, which attribute
    `tFAW` to activation current itself.
- **Ambit** (arXiv ext. §7), **SIMDRAM** §7.2, **MIMDRAM** p.11,
  **PipeDRAM** p.10:
  - All use CACTI + 22% per extra wordline.
  - None models `tFAW` or peak power (Verified by text search).
  - SIMDRAM: throughput "and power consumption increase proportionally to
    the number of banks".
  - PipeDRAM p.15 says Proteus-style multi-subarray operation is
    "constrained by the DRAM power-delivery limits, e.g., tFAW".
- **Proteus** §5.5 (Verified, arXiv HTML):
  - SALP "is limited by the tFAW".
  - It argues the limit likely does not bind, citing targeted `tFAW`
    reductions (Newton, Samsung ISCA 2021).
- **PAGE** (Verified):
  - §4.1: "Mat-level parallelism could increase the current load on DRAM
    core power supply. To relieve the overhead and achieve an adjustable
    trade-off between performance and power, activating 1/2/4/8/16 mats can
    be configured".
  - §5.3: "both power and throughput scale almost linearly according to our
    customized DRAM power model". The model is undisclosed (§5.1).
  - It lists no `tRRD`/`tFAW` (Table 1).
- **SALP** (Verified):
  - §5.3: MASA "must still obey timing constraints such as tFAW and tRRD that
    limit the rate at which ACTIVATEs are issued to the entire DRAM chip".
    The [PAGE investigation](2026-11-20-page-same-offset-salp.md) cites this
    as §5.4.
  - §6.2: each extra local row buffer "consumes at most 0.56mW additional
    static power" (DDR3, IDD3N−IDD2N over 8 Banks).
  - §6.3: SA_SEL is 49.6% of ACTIVATE.
  - No peak analysis.
- **SiMRA** §4, Fig. 5 (Verified):
  - Average power on one module for 2–32 simultaneously activated rows in one
    subarray (two subarrays at most 48 rows). 32 rows draw 21.19% less than REF.
  - It is not a peak measurement, not multi-Bank, and not `k`-subarray.
- **FCDRAM:** no power measurement (Verified).
- **HiRA** §5.2:
  - Counts each hidden activation toward `tFAW` (Verified).
- **ComputeDRAM/RowClone:** not checked.

### 1.3 Bank parallelism as power-limited; PIM products

- **Newton / SK hynix AiM:**
  - Gangs four ACTs "within tFAW constraints" and evaluates an aggressive
    `tFAW` variant (Newton §III-D, §V-B; Verified).
  - GDDR6-AiM has ACT4/ACT16 (four or sixteen Banks in parallel; Hot Chips 34
    poster p.7; Verified).
  - Its electrical provision for ACT16 is Unverified.
- **Samsung HBM-PIM:**
  - All-Bank mode uses half the Banks, because pairs of Banks share a PIM
    block (PipePIM p.11; Verified).
  - PipePIM p.1: "digital PIMs based on conventional DRAMs cannot activate
    all banks in parallel due to the power budget". It gives an all-Bank
    activation time `tFAW(N/4−1)+tRCD+tRRD((N−1) mod 4)` (Verified).
  - The ISSCC/ISCA 2021 handling of `tFAW` is Unverified.
- **UPMEM:**
  - ~1.2 W per 4Gb+8-DPU chip; server ~700 W vs ~300 W (Hot Chips 31 p.5–6;
    Verified).
  - PrIM TDP estimate 1.2 W per chip (Table 4; Verified) → ~19 W per
    128-DPU DIMM (Inferred).
- **AXDIMM, power-aware DRAM scheduling literature:** not found / not
  searched (Unverified).

Summary: digital-PIM products treat parallel Bank activation as power-limited
and engineer for it. Every PuD simulator surveyed (including PRADA and PAGE)
leaves PuD activations unconstrained, and none reports peak power.

## 2. Measurements (Measured; DDR4-2400R, one 8-chip rank, Micron Rev H maxima)

Envelopes per DIMM (E §6): tFAW 1.380 W (0.839 dynamic + 0.541 active
background), IDD7 2.509 W. `windows.py` reproduces the plugin's 12 peaks per
run exactly (all runs below). The opt-in code (§2.4) leaves defaults
byte-identical: re-simulating the kept e2e traces (`k` = 1, 4, 16) gives
identical `energy.json`, `stats.json` and command traces.

### 2.1 Where the reported peak comes from (B1)

Run: gpt3-6.7b, F1 (16 instances), FP8 E4M3 l0, `(d,u) = (1,1)`, `k = 1`.
It is the published grid row (same cache key `37b816fc70950c40`, 4305.39 mW).

Worked example, overall tFAW peak: window starting at cycle 482,561, in
`wr_score_input_0`.
- Issued inside it: 4 ACT, 1 PRE, 7 WR.
- The data bus is saturated: one WR every `nBL` = 4 CK, so the window holds
  6.5 bursts of energy.
- Energy per component in the window (21.66 ns, per DIMM):

| Component | Energy | Power |
| --- | ---: | ---: |
| I/O (6.5 x 5.79 nJ) | 37.6 nJ | 1.736 W |
| WR array (6.5 x 8 x 0.536 nJ) | 27.9 nJ | 1.286 W |
| ACT/PRE (`tFAW`-limited ACTs and their tails) | 16.1 nJ | 0.741 W |
| active background | 11.7 nJ | 0.541 W |
| Total | 93.2 nJ | 4.305 W |

Without I/O this conventional peak is 2.57 W, 1.02x the IDD7 envelope. The
IDD-based model therefore reproduces the datasheet's own worst case for
conventional traffic. Peaks by phase scope (a window counts toward a scope
only when it lies wholly inside phases of that kind):

| `k` | window | overall total (phase) | PuD-phase total / dyn | transfer-phase total / dyn |
| ---: | --- | --- | --- | --- |
| 1 | tFAW | 4305 (WR) | **2671 / 2130** | 4305 / 3764 |
| 1 | tRC | 4247 (WR) | 2546 / 2005 | 4247 / 3706 |
| 1 | 1 µs | 3660 (WR) | 2303 / 1753 | 3660 / 3119 |
| 2 | tFAW | 4297 (WR); upper 4775 (PuD) | 3742 / 3133 | 4297 / 3755 |
| 4 | tFAW | 5991 (PuD) | 5991 / 5282 | 4326 / 3785 |
| 8 | tFAW | 6696 (PuD) | 6696 / 5987 | 4183 / 3642 |
| 16 | tFAW | 7107 (PuD) | 7107 / 6278 | 3862 / 3321 |

Values in mW; dyn = dynamic. Banks used: 16, 16, 16, 8, 4 for `k` = 1..16.

- At `k = 1` the PuD-phase tFAW window (cycle 1,547,253, `pud_context_0`)
  holds 12 ACT_PUD, 5 ACT_PUD_OC, 1 ACT_PUD_S, 1 ACT_PUD_S_OC, 5 PRE in
  26 CK: 2.13 W PuD dynamic + 0.54 W background.
- The earlier report's "PuD peak 4.3–4.8 W at `k = 1`" is a transfer peak,
  as is the baseline's 3.9 W.
- From `k = 4` the PuD phase dominates.
- Refresh preparation (`PREab` closing 16 Banks, plus REF) gives a 2.69 W
  tFAW window during host phases. Spreading PRE energy over `tRP` makes a
  16-Bank `PREab` worth 1.51 W.

### 2.2 Peak vs active Banks at `k = 1` (B2)

Synthetic setup:
- The 318-primitive Score program of one e2e row-set, 4 repetitions per Bank.
- NoRefresh, e2e controller configuration.
- Banks taken BankGroup-first.
- Throughput is in subarray-primitives/µs.

| Banks | time µs | throughput | bus util | avg W | tFAW total / dyn W | tRC W | 1 µs W | PuD ACT* per tFAW (max) | sensing ACTs per tFAW (max / mean) |
| ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: | --- |
| 1 | 72.4 | 17.6 | 0.054 | 0.61 | 0.73 / 0.19 | 0.67 | 0.62 | 4 | 1 / 0.38 |
| 2 | 72.4 | 35.2 | 0.107 | 0.73 | 0.91 / 0.37 | 0.83 | 0.75 | 8 | 2 / 0.76 |
| 4 | 72.4 | 70.3 | 0.214 | 0.96 | 1.27 / 0.73 | 1.17 | 0.99 | 16 | 4 / 1.52 |
| 8 | 72.7 | 140.0 | 0.427 | 1.44 | 1.83 / 1.29 | 1.73 | 1.49 | 25 | 8 / 3.03 |
| 16 | 80.7 | 252.4 | 0.769 | 2.17 | 2.68 / 2.14 | 2.55 | 2.29 | 26 | 16 / 5.47 |

- Dynamic tFAW peak per Bank: 187, 185, 183, 161, 134 mW.
- Throughput is linear up to 8 Banks. At 16 Banks it is 0.90x linear, because
  the bus is 0.77 utilized and saturates in bursts (26 commands per 26-CK
  window).
- The peak is sublinear from 8 Banks: 0.72x linear at 16. The bus interleaves
  the Banks' bursty per-request patterns, which smooths the per-window sum.
- The 16-Bank synthetic peak (2.68 W) matches the e2e PuD-phase peak (2.67 W).

### 2.3 Peak vs `k`, and the Banks x `k` surface (B3)

One Bank, by `k`:

| `k` | 1 | 2 | 4 | 8 | 16 |
| --- | ---: | ---: | ---: | ---: | ---: |
| tFAW dyn W (primary) | 0.187 | 0.281 | 0.469 | 0.846 | 1.599 |
| ratio to `k = 1` | 1 | 1.50 | 2.51 | 4.53 | 8.56 |
| tFAW total W, primary / upper | 0.73 / 0.73 | 0.82 / 0.92 | 1.02 / 1.29 | 1.41 / 2.05 | 2.19 / 3.57 |

- The ratios equal `0.496+0.504k` exactly.
- Under the upper bound the dynamic peak is ≈ `k` x (15.8x at 16).
- Background adds `(k−1)` x 4.8 mW per DIMM.

Equal simultaneously-active subarrays (`Banks x k`):

| `Banks x k` | config | throughput | tFAW total, primary | tFAW total, upper |
| ---: | --- | ---: | ---: | ---: |
| 16 | 1x16 | 281.3 | 2.19 | 3.57 |
| 16 | 2x8 | 281.3 | 2.28 | 3.55 |
| 16 | 4x4 | 281.3 | 2.44 | 3.53 |
| 16 | 8x2 | 279.9 | 2.51 | 3.14 |
| 16 | 16x1 | 252.4 | 2.68 | 2.68 |
| 64 | 4x16 | 1125 | 7.11 | 12.56 |
| 64 | 8x8 | 1120 | 6.56 | 11.03 |
| 64 | 16x4 | 1009 | 6.12 | 9.31 |

Power in W. 4x16 and 16x4 reproduce the e2e `k = 16` and `k = 4` PuD peaks.

Why the surface differs (Inferred from the model):
- A `k`-command puts all `k` subarrays' energy into that one command's
  interval.
- `N` Banks' commands are serialized 1 CK apart on the command bus. They
  occupy at most 26 slots per tFAW window and are interleaved with other
  Banks' low-energy gaps.
- So at equal subarray count:
  - **Primary rule:** `k` is cheaper, because the 49.6% periphery is paid
    once per command.
  - **Linear upper bound:** `k` is costlier, because it keeps the
    single-Bank burst shape and loses Bank interleaving.
- Physically, the `k`-command is a simultaneous `k`-subarray activation.
  JEDEC `tFAW` would forbid that burst for `k > 4` ordinary ACTs. No source
  quantifies its current (§1.2).

### 2.4 The cost of an activation-current constraint (B4)

**(a) Opt-in experiment.**
- How the exemption is implemented:
  - The DDR4 ACT→ACT `nRRD`/`nFAW` timing constraints list only `ACT`.
  - `DDR4PuDBinding::publish_shared_timing` publishes PuD commands only at
    Channel level.
- So the constraint is added as a separate device-level ledger, not as a
  change to the timing tables. Controller parameter
  `pud_activation_window`:
  - `exempt` (default; unchanged).
  - `sense` / `all`: each sensing / every `ACT_PUD*` compute command counts
    as one ACT.
  - `sense_k` / `all_k`: it counts as `k` ACTs.
- Rules of the ledger:
  - Conventional ACTs share it.
  - `nRRD_S`/`nRRD_L` apply between different Banks.
  - At most 4 units are in flight per `nFAW`. A command with more than 4
    units needs an empty window and releases its units 4 per `nFAW`.
  - `N`, PRE and movement are not counted.
- Tests: `tests/unit_tests/test_pud_activation_window.py`.

Throughput at 16 Banks (subarray-primitives/µs; ratio to `exempt`):

| `k` | exempt | sense | sense_k | all | all_k |
| ---: | ---: | --- | --- | --- | --- |
| 1 | 252.4 | 183.3 (0.73) | 183.3 (0.73) | 71.5 (0.28) | 71.5 (0.28) |
| 4 | 1009 | 733 (0.73) | 184.7 (0.18) | 286 (0.28) | 71.5 (0.07) |
| 16 | 4038 | 2932 (0.73) | 184.7 (0.05) | 1144 (0.28) | 71.5 (0.02) |

By Banks at `k = 1`:
- `sense`: costs nothing up to 8 Banks (0.99), then 0.73 at 16.
- `all`: 0.94, 0.87, 0.50, 0.28 at 2, 4, 8, 16 Banks.

What the `k`-weighted modes do:
- They cap the total subarray-activation rate: `sense_k` at 184.7 and
  `all_k` at 71.5, whatever the Banks and `k`.
- So `k` and Banks become interchangeable and buy nothing past the cap.
- The `all_k` cap (71.5) equals the analytic tFAW-envelope cap of (b)
  (70.3).

Peaks under the ledger:
- 16 Banks, `k = 1`:
  - `sense`: 2.48 W (0.99x IDD7).
  - `all`: 2.10 W (1.52x the tFAW envelope).
  - `all_k`: ≤ 1.73 W everywhere.
- Counting commands never reaches the tFAW envelope. `N` (0.88E, 43 CK) and
  the terminal PREs are uncounted, and spread tails overlap. Bounding power
  needs an energy (token) budget, not an ACT count (Inferred).

**(b) Analytic envelope caps** (from the exempt grid; `data/limits-mixed.csv`):

| Envelope | `k` rule | admissible max `Banks x k` | best throughput | vs 16x1 exempt (252) |
| --- | --- | ---: | ---: | ---: |
| tFAW 1.38 W | primary or upper | 4 (1x4, 2x2, 4x1) | 70.3 | 0.28 |
| IDD7 2.51 W | primary | 16 (1x16 … 8x2; not 16x1) | 281 | 1.11 |
| IDD7 2.51 W | upper | 8 | 140.6 | 0.56 |

Note: the current `k = 1`, 16-Bank PuD phase (2.68 W) already exceeds the IDD7
envelope by 7%.

### 2.5 The trade-off under a fixed peak budget (B5)

Under a fixed peak budget, Banks and `k` compete for the same resource:
simultaneously active subarrays per tFAW window.
- **Primary rule:** `k` is the cheaper source (one periphery per command, no
  bus cap). The best point is few Banks with large `k`.
- **Linear rule:** Banks are cheaper (bus interleaving smooths the peak).

Extrapolation (labelled):
- Method:
  - Scale the published F16 gpt3-6.7b best points by the synthetic
    throughput ratio.
  - PuD-phase time scales as 1/throughput.
  - Other phases are unchanged.
  - `(d,u)` is not re-optimized.
- Published points:
  - `k = 4`, `(4,4)`, 16 Banks: 7.31 ms; PuD 2.70 ms.
  - `k = 16`, 4 Banks: 7.08 ms; PuD 2.46 ms.
  - `k = 1`, `(1,16)`: 12.43 ms; PuD 2.69 ms.
- IDD7 budget, primary rule (cap 281):
  - `k = 4` PuD time 2.70 → 9.7 ms; step ≈ 14.3 ms.
  - `k = 16` (4x16 → `Banks x k` ≤ 16) 2.46 → 9.8 ms; step ≈ 14.5 ms.
  - `k = 1` at 8 Banks (cap 140) 2.69 → 4.8 ms; step ≈ 14.6 ms.
- Consequences:
  - The `k` gain of 1.76–1.81x at 256 instances shrinks to ≈ 1.0x.
  - The GEMV case (1.21–1.25x faster than processor-only) falls to ≈ 0.6x,
    i.e. slower.
  - This is an extrapolation. A re-optimized `(d,u)` could recover part of it.
- tFAW envelope: PuD phases would run ≈ 14x slower at `k = 4`. PuD attention
  would be far slower than processor-only.
- At the W §9 load (F1), `k` gains ≤ 2% anyway, and the binding PuD-phase
  peak at `k = 1` (2.67 W) is only 6% over IDD7. A budget hurts mostly where
  `k` was the winner.

## 3. Assumptions and open questions

- Energy constants are datasheet maxima (E §2). The I/O constant has Unknown
  provenance and dominates the transfer peak. The PuD-phase peaks do not
  depend on it.
- The spreading intervals (E §6) set the window peaks at tFAW scale. A
  current-waveform model (inrush at sense-amp enable) would give higher
  sub-tFAW peaks. No source supplies the waveform.
- The envelopes are averages turned into windows, not limits. No primary
  source gives an allowed peak for PuD multi-row or `k`-subarray activation.
  PRADA's exemption rests on an argument, not a measurement. Newton, HiRA,
  Bhati and PipePIM attribute `tFAW` to activation current.
- Synthetic traces use one program, NoRefresh and identical Banks. The e2e
  cross-check matches (§2.1–2.3), but other programs have other burst shapes.
- What would settle it: a vendor current spec or a measurement on a real chip
  (SiMRA-style, but multi-Bank, as peak current) of simultaneous PuD
  activations across Banks and across subarrays.

## 4. Recommendation (alternatives; not a decision)

The accepted state (exempt, peak reported only; E §1, PRADA decision) is
unchanged. Options for the open activation-current issue:

1. **Keep the exemption and report both phase-scoped peaks.** Report the
   PuD-phase peak beside the overall peak, so transfer I/O peaks are not
   attributed to PuD. Cheapest; leaves the feasibility question open.
2. **Report-only budget sensitivity.** Publish results with the analytic
   envelope caps of §2.4(b) as bounds (IDD7 primary: `Banks x k` ≤ 16).
   No model change; makes the dependence of the `k` findings on the
   unresolved limit explicit.
3. **Enforced count-based limit** (`pud_activation_window = sense|sense_k`).
   Uses JEDEC semantics. Does not bound power to an envelope (N/PRE
   uncounted), and the `k` weighting is a guess.
4. **Enforced energy-token budget** (new scheduler rule: windowed energy ≤
   budget). The faithful way to enforce a power cap. It needs a budget value
   that no source gives, and a shared scheduler change with an audit.

I recommend 1+2 now. Option 3 or 4 should wait for vendor or measured
evidence on simultaneous PuD activation current.

---

# Follow-up (2026-11-25, second pass)

Four further questions from the user. BLP and SALP are reported separately
throughout. Sources marked Verified were read in the primary document. The
author copy of [27] counts as primary.

## Follow-up direct answers

1. **PRADA's [27]** is Mathew et al., MEMSYS 2017 ("ORGR").
   - It *asserts*, without a citation or a measurement, that tRRD/tFAW budget
     "many ranks" doing Read/Write. It measured only retention and average
     IDD5 on one DDR3 module. It still keeps a reduced tRRD.
   - PRADA's "free from these timing constraints" for multi-row PuD ACTs is a
     **stretch**.
   - JEDEC and Micron give no rationale for tRRD/tFAW. The sources that do
     (Shevgoor MICRO'13, Newton, Bhati with Jacob as co-author) tie them to
     the **activation itself**: charge pumps, VPP, internal regulators (§5).
2. **Silicon / commercial PIM** never exempts ACTs for lack of data transfer
   (§6):
   - Newton gangs 4 ACTs within tFAW; its "aggressive tFAW" needs stronger
     LDO and pump drivers.
   - HBM-PIM keeps baseline timings at "+5.4%" power.
   - PipePIM keeps tFAW and skews activations.
   - UPMEM is ~1.2 W per chip.
   - AiM's ACT16 power provision is in closed sources, not read.
3. **Power limits, BLP and SALP separately** (§7). Throughput is in
   subarray-prim/µs. BLP (`k = 1`; unconstrained 16 Banks = 252):
   - tFAW envelope: **≤ 4 Banks** (−72%).
   - IDD7 envelope: **≤ 8 Banks** (−45%).
   - Count rule, one per sensing ACT: −27%.
   - Count rule, one per ACT_PUD*: −72%.

   SALP (1 Bank; unconstrained `k = 16` = 281):
   - tFAW envelope: **`k ≤ 4`** (−75%) under every rule.
   - IDD7 envelope: **`k ≤ 16`** (0%) primary, but **`k ≤ 8`** (−50%) linear.
   - Count rules: free when counted per command; −35% or −75% when weighted
     by `k`.

   What is restricted:
   - Peak envelopes cap the degree (number of computing Banks, or `k`).
   - Count rules cap the activation-command rate.

   Marginal tFAW-peak cost:
   - BLP: +130 to +183 mW per extra Bank.
   - SALP: +98 mW (primary) or +189 mW (linear) per extra subarray.
4. **"SALP is cheaper" is mostly the `k`-rule assumption** (§8):
   - SALP §6.3's 49.6% is the power of a *separate SA_SEL command*, relative
     to an ACTIVATE, from a DDR3 55 nm model. It is not a sharing fraction
     for one command activating `k` subarrays. The plugin also applies it to
     PRE, `ACT_PUD` and `N`. PAGE reports power ∝ throughput.
   - At degree 16, equal work:
     - Primary rule: SALP −37% energy per unit, −18% peak.
     - Linear rule: −2% energy (all of it timing/background), but **+33%
       peak**. The lockstep burst is not spread by the command bus.
   - Defensible range at `k = 16`: 0.82–1.0x linear energy. The default
     0.535x is an unsupported optimistic bound.

## 5. PRADA's tRRD/tFAW argument and its reference [27] (follow-up item 1)

### 5.1 The citation

PRADA §5.6 ("Sensing Voltage Compensation", p.6) is quoted exactly in §1.2.
It cites only [27]. PRADA's reference list (p.9, Verified) gives:

> "Deepak M Mathew, Éder F Zulian, Matthias Jung, Kira Kraft, Christian Weis,
> Bruce Jacob, and Norbert Wehn. 2017. Using Run-Time Reverse-Engineering to
> Optimize DRAM Refresh. In Proceedings of the International Symposium on
> Memory Systems. 115–124."

- DOI 10.1145/3132402.3132419.
- "ORGR" is that paper's scheme, *Optimized Row Granular Refresh*.
- Read from the author copy (user.eng.umd.edu/~blj/papers/memsys2017.pdf).
  The ACM DL copy is closed (403).

### 5.2 What [27] claims and measures (Verified; proceedings pages)

The claims:
- p.116: "tRRD and tFAW can be reduced for Refresh operation since they are
  partially external and internal power network constraints, in order to
  reduce the peak power when many ranks perform a normal Read/Write operation
  in parallel, and because a Read/Write operation which would normally follow
  an Activate command will not be performed."
- p.119 (§4): "reducing multiple DRAM timing parameters: tRRD, tRAS, tRP, and
  ignoring tFAW (by setting it to tFAW = 4 · tRRD) … They serve to reduce the
  peak power when many ranks perform a normal Read/Write operation in
  parallel, and they are unnecessary here because a Read/Write operation …
  will not be performed."

Physical mechanism:
- The only one argued concerns tRAS, not tRRD/tFAW (p.120): "a RD does not
  follow an ACT, and therefore there is no voltage drop in the bitline".
- p.117 notes "voltage regulators, charge pumps and other peripherals are
  shared between the different banks", but does not connect this to tFAW.

ORGR keeps a reduced tRRD: `t*RRD = 3.75 ns`, with `t*RAS`/`t*RP` reduced
(p.120).

What was measured (p.121, Table 2):
- Retention bit-flip tests on one 2 GB DDR3 SO-DIMM (4 Gb x16, one vendor).
- Time-averaged IDD5 with a multimeter: ORGR 742 mA vs RGR 407 mA and
  auto-refresh 468 mA at 400 MHz.
- No peak current, no supply droop, no VPP measurement.

### 5.3 Verdict on PRADA's reading: a stretch, not supported by evidence

- **What PRADA reproduces.** PRADA reproduces [27]'s assertion almost
  verbatim, but drops "partially".
- **What [27] gives for it.** [27] gives neither a citation nor a
  measurement for that assertion. It frames tFAW around "many ranks …
  in parallel", whereas tFAW is a per-rank activate window. It keeps a
  reduced tRRD and issues ordinary single-row ACTs.
- **How far PRADA goes beyond [27].** It goes two steps further:
  - "free from these timing constraints" (no tRRD, no tFAW);
  - applied to multi-row activations (TRA and more), which draw more
    wordline/VPP current per command.
- **Direct sources say the opposite:**
  - Bhati et al. (IEEE TC 65(1), §4.1, p.9; Jacob is a co-author of [27]):
    external refresh ACTs "need to follow tRRD and tFAW to meet DRAM power
    constraints".
  - Shevgoor et al. (MICRO 2013, p.6): "In 2D DRAM chips, the charge pump
    violations typically happen before IR-drop violations. Hence, a larger
    focus is placed on Activates. Activates consume more charge and dissipate
    higher average power than Column Rd/Wr … This is why timing constraints
    (tFAW, tRRD) in 2D DRAM chips refer to the rate at which Activates can be
    performed", and "the charge pumps on a single die are only provisioned to
    handle at most 4 simultaneous activates".
  - Newton §III-D (quoted in §1.1): concurrent ACTs cause the internal
    voltage drop. Shortening tFAW needs stronger LDO and pump drivers.

### 5.4 What tRRD/tFAW are for: JEDEC and vendor wording

- **JESD79-4 (Sept 2012, mirrored copy; Verified).**
  - VPP is the "DRAM Activating Power Supply: 2.5V" (p.6).
  - tFAW is defined only as "Four activate window" (p.78, Fig. 58).
  - The rationale is not stated.
- **Micron 8Gb DDR4 datasheet.**
  - tFAW is "Another timing restriction for consecutive ACTIVATE commands"
    (pp.140–141), with no rationale.
  - IDD values "are measured as time-averaged currents" (p.312).
  - Rev A x8-2400 (pp.328–329) shows the ACT-rate dependence of VPP:
    - IPP0 3 mA (one-bank ACT loop, also the IPP value for IDD4R reads);
    - IPP7 15 mA (bank-interleaved ACTs at the nRRD/nFAW rate).
  - So VPP current rises about 5x with the ACT rate, not with burst reads
    (Inferred).
- **Micron TN-41-01 (DDR3 power, Rev. B, p.5; Verified).** "Following an
  ACT command, the device uses a significant amount of current to decode the
  command/address and then transfer the data from the DRAM array to the sense
  amplifiers". Its Fig. 3 labels an "IDD0 Peak". It does not mention tFAW.
- **Data-path side.**
  - Shevgoor p.4/6 for **3D stacks**: "Column Rd/Wr instantaneous current
    (IDD4R/IDD4W) is 3x the instantaneous current for Activates (IDD0)".
    The same paper says that for 2D DRAM the ACT/charge-pump limit binds
    first.
  - [27]'s uncited assertion.
- **Answer to the physical question.** For 2D DDR4 the primary and vendor
  sources tie tRRD/tFAW to the **activation itself**: charge pumps / VPP
  wordline supply and internal regulators under concurrent ACTs. None ties
  them to the data path.

**Unverified:**
- Jacob/Ng/Wang "Memory Systems" and Keeth "DRAM Circuit Design": no text
  obtained.
- D. Wang's 2005 dissertation §4.4.2 "tFAW": core.ac.uk 403, DRUM 401.
- Micron TN-40-07 and TN-40-03: block page / 404.
- Samsung DDR4 device-operation PDF: 404.

## 6. How silicon / commercial PIM handles power limits (follow-up item 2)

| Device | Concurrency | tFAW/tRRD | Power numbers | Circuit justification | Silicon |
| --- | --- | --- | --- | --- | --- |
| SK hynix Newton (MICRO 2020) | 4 ACTs ganged per command; all-Bank COMP | kept, but an "aggressive tFAW" variant | COMP "about 4x as much power as Ideal Non-PIM"; "2.8x more power on average" | stronger LDO and DC-DC pump drivers, "higher die area"; power parameters "proprietary" | no (simulation; circuit-level tFAW estimates) |
| SK hynix GDDR6-AiM (ISSCC'22 / Hot Chips 34) | ACT4 / ACT16: "Activate four/sixteen banks in parallel"; MAC on 1/4/16 Banks | not stated in sources read | none in slides | not stated in sources read | yes (samples run at 2 Gb/s/pin on an FPGA board) |
| Samsung HBM-PIM (Hot Chips 33; ISSCC'21; ISCA'21) | PIM unit shared by an even/odd Bank pair; AB mode = half the Banks | "Maintain the same … timing parameters as baseline Aquabolt"; "PIM units do not impact standard DRAM timing parameters" | "only 5.4% higher power compared to the HBM" | I/O and PHY power fall | yes (fabricated, unmodified host controller) |
| Samsung AXDIMM (Hot Chips 33; IEEE Micro'22) | rank-level processing in a buffer FPGA; DRAM unmodified | not stated | −42.6% energy (2-rank); 31.6% memory energy saving | DRAM untouched | FPGA prototype |
| UPMEM (Hot Chips 31; PrIM) | 8 DPUs per chip, 1 per Bank; DRAM accessed by DPU DMA | not stated | "~1cm2 die – ~1,2W"; server ~700 W vs ~300 W; PrIM TDP estimate 1.2 W/chip | "added to an otherwise mostly unmodified DRAM chip" | yes (product) |
| PipePIM (IEEE TCAD 2024) | ≤ 2 activated subarrays (MASA) | HBM2 tRRD 4–6 ns, tFAW 16–20 ns kept; all-Bank activation costs `tFAW(N/4−1)+…` | none | "skew the activation timing" to avoid "high peak power" | no (Ramulator) |

Exact quotes (Verified):
- **Newton §III-D, p.377:** "row activations would be constrained by the
  usual four-activation timing window (tFAW) for power reasons … Newton
  addresses this problem by ganging four activations using one command within
  tFAW constraints".
- **Newton p.378:** "Newton's tFAW delays are based on the circuit-level
  estimates".
- **Newton §III-F:** `tNewton = max(tRRD,tFAW)*(n/4−1)+tACT+col*tCCD`.
- **HBM-PIM:** Hot Chips 33 slides 8, 9 and 15 as tabulated.
- **AiM:** Hot Chips 34 poster slides 7 and 21.
- **PipePIM:** p.1 digital PIMs "cannot activate all banks in parallel due to
  the power budget … must issue activation commands sequentially"; p.5
  activating many subarrays at once leads to "high peak power. To mitigate
  this, we skew the activation timing".

Net finding:
- None of the primary sources read exempts ACTs from tFAW because no data is
  transferred.
- Newton relaxes tFAW only with stronger regulators and pumps (area cost).
- HBM-PIM keeps the baseline timings.
- PipePIM keeps tFAW and skews activations.

**Unverified (closed sources not read):**
- AiM ISSCC'22 paper (DOI 10.1109/ISSCC42614.2022.9731711).
- AESPA (MICRO'23): a search summary says AiM activation is not
  tFAW-constrained thanks to per-Bank reservoir capacitors; not read.
- HBM-PIM ISSCC'21 / ISCA'21 full texts, so no primary text on power
  bumps / PDN.
- UPMEM SDK power documentation.

### 6.1 Product budgets mapped onto one DDR4 DIMM (mapping assumptions, not facts)

Two budgets can be mapped onto our DIMM:
- **HBM-PIM's "+5.4% over the base device."** Applied to the IDD7 envelope
  (the datasheet's conventional maximum): 2.64 W. Admits the same degrees as
  IDD7 (§7.3).
- **UPMEM's ~1.2 W per chip x 8 chips = 9.6 W.** This is DRAM plus DPU logic
  TDP, so it is a generous ceiling for DRAM-only PuD. It admits every
  single-axis point. Mixed: best 1,125 (4x16, 8x8; primary) or 1,009 (16x4;
  linear).

Newton's "4x / 2.8x conventional" is relative to an undisclosed baseline and
needs stronger regulators. I do not map it.

## 7. Power limits for BLP and SALP, reported separately (follow-up item 3)

Definitions:
- **BLP degree** = number of concurrently computing Banks at `k = 1`.
- **SALP degree** = `k` at one Bank.
- Workload: the same synthetic program as §2.2 (318-primitive Score row-set
  x 4 repetitions per Bank, NoRefresh).
- Work unit: one *subarray-primitive* (one primitive applied to one
  subarray). It is the same unit for both axes, so per-unit energy is
  comparable.

Three `k` energy rules are always labelled:
- **primary:** plugin default, `E*(0.496+0.504k)` on every PuD command.
- **linear:** plugin upper bound, `E*k`.
- **sense-shared:** an offline sensitivity rule from `windows.py`. The
  0.496 share applies only to the `E_ACT` of sensing ACTs (`ACT_PUD_S*`);
  every other PuD command costs `E*k`. See §8 for why.

At `k = 1` all rules coincide, so BLP has one value.

Data: `data/synth-grid.csv`, `data/limits-separate.csv`,
`data/limits-mixed.csv`, `data/blp-vs-salp-factors.csv`.

### 7.1 BLP (`k = 1`; Banks 1 → 16)

| Banks | throughput (subarray-prim/µs) | time µs | dyn nJ/subarray-prim | total nJ/subarray-prim | avg W | peak tFAW total / dyn W | peak tRC total / dyn W | peak 1 µs total / dyn W |
| ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- |
| 1 | 17.6 | 72.4 | 6.44 | 34.86 | 0.61 | 0.73 / 0.19 | 0.67 / 0.17 | 0.62 / 0.12 |
| 2 | 35.2 | 72.4 | 6.44 | 20.72 | 0.73 | 0.91 / 0.37 | 0.83 / 0.34 | 0.75 / 0.24 |
| 4 | 70.3 | 72.4 | 6.44 | 13.65 | 0.96 | 1.27 / 0.73 | 1.17 / 0.67 | 0.99 / 0.48 |
| 8 | 140.0 | 72.7 | 6.44 | 10.30 | 1.44 | 1.83 / 1.29 | 1.73 / 1.19 | 1.49 / 0.95 |
| 16 | 252.4 | 80.7 | 6.44 | 8.58 | 2.17 | 2.68 / 2.14 | 2.55 / 2.01 | 2.29 / 1.75 |

- Dynamic energy per unit is constant: every Bank pays the full per-command
  `E` (§8.3).
- Total energy per unit falls only because the rank's background is
  amortized over more work.
- **Marginal cost per extra Bank** (tFAW total peak): +183 mW per Bank up to
  4 Banks; +130 mW per Bank averaged over 1 → 16.
- **Marginal dynamic energy:** +6.44 nJ per extra Bank-primitive.
- Extra background: none, while the rank is already active.

### 7.2 SALP (one Bank; `k` 1 → 16)

Throughput is 17.6, 35.2, 70.3, 140.6, 281.3 subarray-prim/µs (time 72.4 µs
for every `k`).

| `k` | dyn nJ/unit primary / linear / sense | total nJ/unit primary / linear / sense | avg W p / l / s | peak tFAW total W p / l / s | peak tRC W p / l / s | peak 1 µs W p / l / s |
| ---: | --- | --- | --- | --- | --- | --- |
| 1 | 6.44 / 6.44 / 6.44 | 34.86 / 34.86 / 34.86 | 0.61 / 0.61 / 0.61 | 0.73 / 0.73 / 0.73 | 0.67 / 0.67 / 0.67 | 0.62 / 0.62 / 0.62 |
| 2 | 4.84 / 6.44 / 5.82 | 19.16 / 20.75 / 20.13 | 0.67 / 0.73 / 0.71 | 0.82 / 0.92 / 0.92 | 0.75 / 0.83 / 0.83 | 0.69 / 0.75 / 0.73 |
| 4 | 4.04 / 6.44 / 5.51 | 11.30 / 13.70 / 12.77 | 0.79 / 0.96 / 0.90 | 1.02 / 1.29 / 1.29 | 0.92 / 1.17 / 1.17 | 0.82 / 1.00 / 0.94 |
| 8 | 3.64 / 6.44 / 5.35 | 7.38 / 10.17 / 9.09 | 1.04 / 1.43 / 1.28 | 1.41 / 2.05 / 2.05 | 1.27 / 1.86 / 1.86 | 1.07 / 1.49 / 1.36 |
| 16 | 3.44 / 6.44 / 5.28 | 5.41 / 8.41 / 7.25 | 1.52 / 2.36 / 2.04 | 2.19 / 3.57 / 3.57 | 1.98 / 3.23 / 3.23 | 1.59 / 2.49 / 2.21 |

- **Marginal cost per extra subarray in the `k`-set** (tFAW total peak,
  averaged 1 → 16): primary +98 mW; linear +189 mW; sense-shared +189 mW.
  The peak window holds no sensing ACT, so sense-shared equals linear there.
- **Marginal dynamic energy per extra subarray-primitive:** primary 3.24 nJ;
  linear 6.44 nJ; sense-shared 5.20 nJ.
- Static cost of the extra open subarray: 4.8 mW per DIMM.

### 7.3 Limits on each axis

Peak caps are on the tFAW-window total. Count rules are the opt-in
`pud_activation_window`.

BLP (`k = 1`). The cap is the number of concurrently computing Banks;
unconstrained = 16 Banks, 252.4. All three `k` rules give the same BLP
result.

| limit | max Banks | throughput | lost |
| --- | ---: | ---: | ---: |
| tFAW envelope 1.38 W | 4 | 70.3 | 72% |
| IDD7 envelope 2.51 W | 8 | 140.0 | 45% |
| count `sense` / `sense_k` (1 per sensing ACT) | rate-limited | 183.3 | 27% |
| count `all` / `all_k` (1 per ACT_PUD*) | rate-limited | 71.5 | 72% |

SALP (1 Bank). The cap is `k`; unconstrained = `k = 16`, 281.3.

| limit | rule | max `k` | throughput | lost |
| --- | --- | ---: | ---: | ---: |
| tFAW envelope | primary / linear / sense | 4 / 4 / 4 | 70.3 | 75% |
| IDD7 envelope | primary | 16 | 281.3 | 0% |
| IDD7 envelope | linear / sense | 8 / 8 | 140.6 | 50% |
| count `sense`, `all` (command counted once) | — | 16 | 281.3 | 0% |
| count `sense_k` (k units per sensing ACT) | — | rate-limited | 181.7 | 35% |
| count `all_k` (k units per ACT_PUD*) | — | rate-limited | 71.6 | 75% |

What each limit restricts:
- Peak envelopes restrict the **degree**: Banks for BLP, `k` for SALP.
- Count rules restrict the **activation command rate**:
  - Per-command counting does not touch SALP (one Bank never issues more
    than 1 sensing ACT per tFAW).
  - It throttles BLP from 8 Banks up.
  - `k`-weighted counting caps both axes at the same subarray-activation
    rate (≈ 182 or ≈ 72).
- Under the linear rule the two axes reach the same throughput at every peak
  cap (70 at tFAW, 140 at IDD7). Under the primary rule SALP reaches 2x more
  at IDD7.

**Mixed operating points** (stated separately; `data/limits-mixed.csv`):
- tFAW envelope: best 70.3 (1x4, 2x2, 4x1) for every rule.
- IDD7 envelope, primary: best 281 (1x16, 2x8, 4x4, 8x2).
- IDD7 envelope, linear or sense-shared: best 140.6 (1x8, 2x4, 4x2, 8x1).
- A mix never beats the better single axis here.

Product budgets of §6 mapped onto this DIMM: see §6.1.

### 7.4 Which published conclusions depend on what

- **Latency.** These need *no* power limit (the accepted exemption); they
  do not depend on the energy rule:
  - `k` gains of 1.70–1.81x at 256 instances;
  - the GEMV 1.21–1.25x faster than processor-only;
  - "k buys ≤ 2% at F1".
  - Under the IDD7 envelope, F16 `k = 4` (16 Banks) is not admissible. With
    the linear rule the admissible PuD throughput is 140, versus 1,009 for
    the published 16x4 point.
  - The §2.5 extrapolation then puts every `k` at ≈ 14.3–14.6 ms (primary
    cap) or longer (linear cap 140: ≈ 7.31 − 2.70 + 2.70·1009/140.6 ≈ 24 ms
    for the `k = 4` point; Inferred).
- **Energy / FLOPS/J at `k > 1`.** These depend on the `k` rule, from the
  published CSVs (gpt3-6.7b, best latency points):
  - F16 `k = 16` layer+host 10.57 GFLOPS/J primary vs 9.96 linear;
    processor-only 6.99.
  - F4 `k = 4..8` 6.19–6.22 primary vs 6.06 linear; processor-only 5.90.
  - The ranking survives the linear rule: host energy dominates and PuD
    dynamic is a small share. Margins shrink by 6% (F16) and 2–3% (F4).
- **Peak power at `k > 1`.** The published values are primary (7.1 W at
  `k = 16`); linear gives 12.6 W.
- Any statement that SALP is cheaper or lower-power than BLP rests on the
  primary rule (§8).

## 8. Why SALP looks cheaper than BLP, and whether that is physical (follow-up item 4)

### 8.1 What SALP's 49.6% actually is (Verified, SALP ISCA 2012 §6.3, p.8)

> "To switch between multiple activated subarrays, MASA issues additional
> SA SEL commands. Although SA SEL is the same as ACTIVATE from the memory
> controller's perspective (Section 5.3), internally, SA SEL does not involve
> the subarray core, i.e., a subarray's cells. Therefore, we estimate the
> dynamic power of SA SEL by subtracting the subarray core's power from the
> dynamic power of ACTIVATE, where the subarray core's power is the sum of the
> wordline and row-buffer power during activation [46]. Based on our analysis
> using DRAM modeling tools [31, 46, 63], we estimate the power consumption of
> SA SEL to be 49.6% of ACTIVATE."

- Quantity: the dynamic power of a **separate SA_SEL command**, which
  switches the designated subarray, as a fraction of ACTIVATE.
- It is ACTIVATE only: not PRE, not a wordline increment, not an inversion.
- Model: Rambus DRAM power model plus Micron DDR3 calculator [31, 46, 63],
  DDR3 2Gb at 55 nm (SALP §6.1).
- So 50.4% is wordline + row-buffer (subarray core) power. 49.6% is
  everything else in an ACTIVATE.
- SALP never activates `k` subarrays with one command. In MASA every
  subarray is activated by its own ACTIVATE and selected by its own SA_SEL.
- SALP §6.2 is separate: "each activated local row-buffer consumes at most
  0.56mW additional static power". That is the IDD3N−IDD2N difference over
  8 Banks. It is the source of our `P_SALP_EXTRA`, and it is applied
  consistently.

Our use is an extrapolation. One lockstep `k`-command pays the 49.6% once,
and each extra subarray pays only the 50.4% core. That is the "shared
periphery" reading. It holds only if *all* non-core ACTIVATE power (row
predecode, global/master wordline path, bank control, command and address
path) is shared, and *none* of it scales with `k`. SALP states neither.

The plugin also applies the same factor to every PuD command:
- `ACT_PUD`: 0.22E, itself an extra-wordline (core) increment from Ambit.
- `N`.
- The terminal PRE: bitline equalization, subarray-local.

SALP's split gives no basis for sharing in those.

### 8.2 PAGE's same-offset architecture (Verified, PAGE §4.1 p.4, §5.3 p.6)

Shared and per-mat parts:
- Shared: the global (top) WL decoder, and one row address. The "top mat
  decoder activates 2^mode consecutive mats ... and the local decoders of
  2^mode consecutive mats will activate the same row (Addr_local)",
  "Addr_local can be shared for all local WL decoders".
- Per mat: the local WL decoder, wordline, bitlines and SAs.

PAGE warns that "Mat-level parallelism could increase the current load on
DRAM core power supply".

Its result: "Activating multiple rows of SAs has only a minor impact on
energy efficiency, as both power and throughput scale almost linearly
according to our customized DRAM power model". Power ∝ throughput means
energy per subarray-operation is ≈ constant, i.e. near the **linear** rule.
- The primary rule instead gives 0.535x the energy per unit at `k = 16`
  (−46.5%). That is not "a minor impact".
- PAGE's model is undisclosed (§5.1), so this is a qualitative bound.

### 8.3 Is BLP charged full `E` per Bank by construction? (Verified from the datasheet definitions + model code)

- `E_ACT = VDD*(IDD0−IDD3N)*tRAS` and `E_PRE = VDD*(IDD0−IDD2N)*tRP` (E §2).
- IDD0 is "cycling with one bank active at a time" (Micron Table 136).
- So `E` is everything the chip draws for one activate–precharge above
  standby: command/address decode, row-address path, bank control, wordline,
  sensing, restore, precharge.
- The datasheet does not split it into chip-global, per-Bank and
  per-subarray parts.
- Chip-global *static* periphery sits in IDD3N/IDD2N, which the model
  charges once per rank (background).
- Every BLP Bank receives its own ACT command, so it pays its own decode.
  Charging full `E` per Bank is consistent with the IDD0 definition.
- Measured: BLP dynamic energy per unit is 6.44 nJ at every degree (§7.1).
- SALP's discount is not a correction of BLP over-charging. It is an
  additional assumption that one command serves `k` subarrays.
- Caveat: the VPP part of `E_ACT` is clamped to 0, because the datasheet
  maxima give a negative difference (E §2). Wordline-pump energy is
  therefore absent for both axes equally.

### 8.4 Measured decomposition (degree 16: BLP 16x1 vs SALP 1x16; equal work 20,352 subarray-primitives)

| cause | energy Δ nJ/unit (SALP − BLP) primary / linear / sense | tFAW peak Δ mW (SALP − BLP) primary / linear / sense |
| --- | --- | --- |
| `k` energy rule (one command shares the 0.496) | −2.99 / 0 / −1.16 | −1390 / 0 / 0 |
| timing / residency: shorter time (no bus contention: 72.4 vs 80.7 µs) and one-Bank idle gaps | −0.37 (all rules) | — |
| SALP extra-subarray static (15 x 0.6 mW x 8 chips) | +0.19 (all rules) | +53 / +36 / +36 (background in the window) |
| burst shape: the single-Bank burst x `k` in one command vs 16 Banks interleaved by the bus | 0 | +849 (all rules) |
| **total** | **−3.17 / −0.18 / −1.34** (BLP 8.58 nJ) | **−488 / +885 / +885** (BLP 2,681 mW) |

At degree 8, where the bus is not contended, the energy deltas are
−2.93 / −0.13 / −1.22 nJ and the peak deltas −419 / +222 / +222 mW (BLP
10.30 nJ, 1,830 mW). Source: `data/blp-vs-salp-factors.csv`.

Command counts:
- BLP issues 16x the commands for the same work. That shows up as time (bus
  0.77) and as peak smoothing.
- It does not show up as energy except through the `k` rule. Each BLP
  command is a full `E`; each SALP command is `E*(rule)`.

### 8.5 Verdict

- **"SALP is cheaper in energy" is almost entirely the `k`-rule assumption.**
  - Primary rule: −37% per unit.
  - Linear rule: only −2%, all of it timing/background.
  - Sense-shared rule: −16%.
- **"SALP has lower peak" holds only under the primary rule** (−18% at
  degree 16).
  - Under the linear or sense-shared rule, SALP's peak is **33% higher**
    than BLP's at the same work and throughput.
  - The cause: a lockstep command concentrates `k` subarrays' energy in one
    command, while the bus spreads BLP's commands. This is a timing effect
    that holds regardless of the energy rule.
- **Physics supported by a source:**
  - SALP §6.3 supports that ≈ 50% of *a separate ACTIVATE* is outside the
    subarray core.
  - PAGE §4.1 supports a shared global decoder and row address for
    same-offset activation.
  - PAGE §5.3 supports near-linear power and throughput, i.e. small sharing.
- **Our modelling assumptions:**
  - All 49.6% of `E` is shared across `k` in one command.
  - It applies to PRE, `ACT_PUD` and `N` as well.
  - A DDR3 55 nm split transfers to DDR4 8Gb.
- **The 0.496 split is misapplied in two ways:**
  - to commands other than a sensing ACTIVATE;
  - as a fully shared fraction, a reading PAGE's "almost linear" result
    argues against.
- **Defensible range.** Per subarray-primitive at `k = 16`, between the
  sense-shared rule (0.82x linear: dyn 5.28 vs 6.44 nJ) and linear (1.0x).
  PAGE points to the upper end. The primary 0.535x is an optimistic bound
  without a source for `k`-command sharing.
- **Recommendation (not a decision; defaults unchanged):**
  - Report `k` results under the linear rule as the reference, with the
    sense-shared rule as the optimistic sensitivity.
  - Or restrict the plugin's 0.496 sharing to `ACT_PUD_S*` and add an
    `n`/`pre` sharing parameter defaulting to 0.
  - The latter changes E §4 and needs user approval.
